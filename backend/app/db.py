"""Read-only access to DuckDB files and PostgreSQL used by the freight API.

DuckDB files:
- ais_positions.duckdb    : owned by the AIS collector (market-data service). We open
  read-only and retry past the write lock (collector holds it several seconds per ~150s cycle).
- freight_analytics.duckdb: owned by the analytics batch job (analytics/build.py). Also
  opened read-only here; the batch job is the sole writer.

PostgreSQL (market_data):
- vessels table           : vessel master, written by the AIS collector and the Equasis
  crawler. pg_query() is the single read path for all vessel registry lookups.

DuckDB paths are env-overridable so tests can inject temp files without touching live data.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import duckdb

from .errors import PgUnavailable

log = logging.getLogger(__name__)

_DEFAULT_AIS_DB = "~/quant/market-data/data/ais_positions.duckdb"
_DEFAULT_ANALYTICS_DB = Path(__file__).resolve().parents[1] / "data" / "freight_analytics.duckdb"
_DEFAULT_REGISTRY_DB = Path(__file__).resolve().parents[1] / "data" / "vessel_registry.duckdb"
_DEFAULT_MST_DB = Path(__file__).resolve().parents[1] / "data" / "mst.duckdb"
_DEFAULT_PORT_LIST_DB = Path(__file__).resolve().parents[1] / "data" / "port_list.duckdb"
_DEFAULT_GFW_DB = Path(__file__).resolve().parents[1] / "data" / "gfw.duckdb"
_DEFAULT_ROUTES_SNAPSHOT = Path(__file__).resolve().parents[1] / "data" / "routes.json"

_PG_DSN = os.environ.get("DATABASE_URL", "postgresql:///market_data")

# Vessels not seen within STALE_HOURS are "dark" (shown grey). Beyond VISIBLE_HOURS they drop.
STALE_HOURS = float(os.environ.get("FREIGHT_STALE_HOURS", "3"))
VISIBLE_HOURS = float(os.environ.get("FREIGHT_VISIBLE_HOURS", "24"))


def db_path() -> Path:
    """Path to the collector's AIS DuckDB (overridable via AIS_POSITIONS_DB)."""
    return Path(os.environ.get("AIS_POSITIONS_DB", _DEFAULT_AIS_DB)).expanduser()


def analytics_db_path() -> Path:
    """Path to the analytics DuckDB (overridable via ANALYTICS_DB)."""
    return Path(os.environ.get("ANALYTICS_DB", str(_DEFAULT_ANALYTICS_DB)))


def registry_db_path() -> Path:
    """Path to the vessel registry DuckDB (overridable via REGISTRY_DB, kept for tests)."""
    return Path(os.environ.get("REGISTRY_DB", str(_DEFAULT_REGISTRY_DB)))


def mst_db_path() -> Path:
    """Path to the MyShipTracking DuckDB (overridable via MST_DB).

    Written solely by registry/crawl_mst.py; read read-only here for the
    /api/vessels/{mmsi}/myshiptracking endpoint.
    """
    return Path(os.environ.get("MST_DB", str(_DEFAULT_MST_DB)))


def port_list_db_path() -> Path:
    """Path to the next-port list's DuckDB (overridable via PORT_LIST_DB).

    Written nightly by ``analytics.port_list_nightly``.
    """
    return Path(os.environ.get("PORT_LIST_DB", str(_DEFAULT_PORT_LIST_DB)))


def gfw_db_path() -> Path:
    """Path to the Global Fishing Watch DuckDB (overridable via GFW_DB).

    Written nightly by ``registry.fetch_gfw``.
    """
    return Path(os.environ.get("GFW_DB", str(_DEFAULT_GFW_DB)))


def query(sql: str, params: list | None = None, retries: int = 30, db: Path | None = None):
    """Run a read-only query against the specified DuckDB, returning a DataFrame.

    Empty DataFrame if the DB or table is missing. Retries past the brief lock that
    the collector (or analytics job) holds during each write cycle.

    Args:
        sql: SQL with DuckDB-style ? positional parameters.
        params: Positional parameters for the query.
        retries: Number of lock-retry attempts before giving up.
        db: Path to the DuckDB file. Defaults to the AIS positions DB.
    """
    import pandas as pd

    path = db if db is not None else db_path()
    if not path.exists():
        return pd.DataFrame()
    for attempt in range(retries):
        try:
            conn = duckdb.connect(str(path), read_only=True)
            try:
                return conn.execute(sql, params or []).df()
            finally:
                conn.close()
        except duckdb.CatalogException:
            return pd.DataFrame()  # table not created yet
        except duckdb.IOException:
            if attempt == retries - 1:
                # Giving up on a locked file returns empty, which serves HTTP 200
                # with no rows - indistinguishable from "there is genuinely no
                # data". On 2026-09-09 a training job held the write lock for
                # minutes and /api/analytics/eta-accuracy served an empty
                # scoreboard the whole time, seen by neither UptimeRobot nor
                # Sentry. The retry budget stays (the collector's brief per-cycle
                # lock is normal and must not spam), but exhausting it is now
                # loud: it means a writer held the file for the full
                # retries*0.3s, which is a bug in that writer, not normal
                # contention.
                log.warning(
                    "duckdb read gave up after %.1fs waiting on a lock: %s - "
                    "returning an EMPTY result; a writer is holding %s",
                    retries * 0.3,
                    sql.split("\n")[0][:120],
                    path,
                )
                return pd.DataFrame()
            time.sleep(0.3)
    return pd.DataFrame()


def routes_snapshot_path() -> Path:
    """Path of the frozen route matrix (overridable via ROUTES_SNAPSHOT).

    Written by ``analytics.snapshot_routes``, served by ``/api/routes``.
    """
    return Path(os.environ.get("ROUTES_SNAPSHOT", str(_DEFAULT_ROUTES_SNAPSHOT)))


def pg_query(sql: str, params: list | None = None):
    """Run a read query against PostgreSQL market_data, returning a DataFrame.

    Uses %s positional parameters (psycopg2 style). For IN-list queries use
    = ANY(%s) with a Python list as the single parameter, e.g.:
        pg_query("SELECT ... WHERE imo = ANY(%s)", [[1, 2, 3]])

    An empty DataFrame means the query matched nothing. Failures raise, because an empty
    frame reads as "no high-risk vessels": before 2026-12-12 every error was swallowed.

    Raises:
        PgUnavailable: The server cannot be reached or dropped the connection. ``app.main``
            turns it into a 503.
        psycopg2.Error: Anything else (bad SQL, missing column), which is a bug: a 500.
    """
    import pandas as pd
    import psycopg2

    try:
        conn = psycopg2.connect(_PG_DSN)
        try:
            cur = conn.cursor()
            cur.execute(sql, params or [])
            cols = [d[0] for d in cur.description]
            rows = cur.fetchall()
            return pd.DataFrame(rows, columns=cols)
        finally:
            conn.close()
    except (psycopg2.OperationalError, psycopg2.InterfaceError) as exc:
        raise PgUnavailable(str(exc).strip()) from exc
