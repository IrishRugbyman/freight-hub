"""Equasis registry crawler.

Single writer of backend/data/vessel_registry.duckdb. Reads ais_positions.duckdb
read-only to discover candidate IMOs, then scrapes Equasis at a polite rate.

Run:
    cd backend
    python -m registry.crawl [--limit N] [--dry-run] [--sanctions-only]

Priority order per run:
  1. IMOs currently live that have never been fetched
  2. Rows with fetch_ok=false older than 7 days
  3. Rows older than 30 days (stale refresh)
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import random
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pandas as pd
import psycopg2
from app.db import analytics_db_path as _analytics_db_path
from app.db import query as _db_query
from app.equasis import EquasisAccountLocked, get_ship_info

from registry.ofac import SanctionsListError, fetch_sanctioned_imos
from registry.risk import OFAC_INDICATOR
from registry.risk import risk_score as _risk_score

_PG_DSN = os.environ.get("DATABASE_URL", "postgresql:///market_data")

logger = logging.getLogger(__name__)

_REGISTRY_DB = Path(__file__).resolve().parents[1] / "data" / "vessel_registry.duckdb"
_DEFAULT_AIS_DB = Path(
    os.environ.get("AIS_POSITIONS_DB", "~/quant/market-data/data/ais_positions.duckdb")
).expanduser()

# Equasis enforces a per-account consultation quota; exceeding it locks the
# account for 7 days. With a daily timer this cap keeps us comfortably under that
# quota (one fetch per ship now that the re-login-every-fetch bug is fixed).
_MAX_PER_RUN = 100
_SLEEP_MIN = 6.0
_SLEEP_MAX = 10.0
_RETRY_FAILED_DAYS = 7
_REFRESH_STALE_DAYS = 30

_SCHEMA = """
CREATE TABLE IF NOT EXISTS vessel_registry (
    imo BIGINT PRIMARY KEY,
    mmsi BIGINT,
    ship_name VARCHAR, flag VARCHAR, flag_code VARCHAR, call_sign VARCHAR,
    gross_tonnage INTEGER, dwt INTEGER,
    ship_type VARCHAR, year_built INTEGER, ship_status VARCHAR,
    owner VARCHAR, ism_manager VARCHAR, ship_manager VARCHAR,
    class_society VARCHAR, pi_club VARCHAR,
    detention_rate_pct DOUBLE, paris_mou VARCHAR, tokyo_mou VARCHAR, uscg_targeting VARCHAR,
    fetched_ts TIMESTAMP, fetch_ok BOOLEAN,
    risk_score INTEGER, risk_indicators VARCHAR,
    ofac_sanctioned BOOLEAN
)
"""

_MIGRATIONS = [
    "ALTER TABLE vessel_registry ADD COLUMN IF NOT EXISTS risk_score INTEGER",
    "ALTER TABLE vessel_registry ADD COLUMN IF NOT EXISTS risk_indicators VARCHAR",
    "ALTER TABLE vessel_registry ADD COLUMN IF NOT EXISTS ofac_sanctioned BOOLEAN",
    "ALTER TABLE vessel_registry ADD COLUMN IF NOT EXISTS mmsi BIGINT",
]


def _opens_minus_closes(col: str) -> str:
    return f"(length({col}) - length(replace({col}, '(', ''))) - (length({col}) - length(replace({col}, ')', '')))"


def repair_parser_damage(conn: duckdb.DuckDBPyConnection) -> dict[str, int]:
    """Undo two Equasis parser bugs in rows stored before they were fixed (2026-11-02).

    `strip("()")` ate the closing bracket of qualified flags and ship types
    ("Portugal (MAR", "Bunkering Tanker (LNG"), and some flags carried a stray trailing
    boolean ("Mozambique False"). Idempotent: once repaired, no row matches again.
    Runs here because the crawler is the file's sole writer.
    """
    fixed: dict[str, int] = {}
    for col in ("flag", "ship_type"):
        fixed[f"{col}_bracket"] = conn.execute(
            f"UPDATE vessel_registry SET {col} = {col} || ')' WHERE {_opens_minus_closes(col)} = 1"
        ).fetchone()[0]
    fixed["flag_bool"] = conn.execute(
        r"UPDATE vessel_registry SET flag = regexp_replace(flag, '\s+(false|true)$', '', 'i') "
        r"WHERE regexp_matches(flag, '\s(false|true)$', 'i')"
    ).fetchone()[0]
    if any(fixed.values()):
        logger.info("repaired stored parser damage: %s", fixed)
    return fixed


def _to_int(val) -> int | None:
    """Safe cast to int, returning None on failure or None input."""
    if val is None:
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def priority_order(
    live_imos: set[int],
    reg_df: pd.DataFrame,
    now: datetime,
    limit: int,
) -> list[int]:
    """Return up to limit IMOs in priority order (pure, no I/O).

    reg_df must have columns: imo (int), fetch_ok (bool), fetched_ts (datetime).
    """
    if reg_df.empty:
        return list(live_imos)[:limit]

    reg_by_imo: dict[int, tuple[bool, datetime]] = {}
    for row in reg_df.itertuples(index=False):
        imo = int(row.imo)
        ts = pd.Timestamp(row.fetched_ts).to_pydatetime()
        if ts.tzinfo is not None:
            ts = ts.replace(tzinfo=None)
        reg_by_imo[imo] = (bool(row.fetch_ok), ts)

    never_fetched = [imo for imo in live_imos if imo not in reg_by_imo]

    retry_failed = [
        imo
        for imo in live_imos
        if imo in reg_by_imo
        and not reg_by_imo[imo][0]
        and (now - reg_by_imo[imo][1]).total_seconds() > _RETRY_FAILED_DAYS * 86400
    ]

    stale = [
        imo
        for imo in live_imos
        if imo in reg_by_imo
        and reg_by_imo[imo][0]
        and (now - reg_by_imo[imo][1]).total_seconds() > _REFRESH_STALE_DAYS * 86400
    ]

    candidates = never_fetched + retry_failed + stale
    return candidates[:limit]


def run(
    ais_path: Path | None = None,
    reg_path: Path | None = None,
    limit: int = _MAX_PER_RUN,
    dry_run: bool = False,
) -> None:
    """One crawl pass: fetch Equasis particulars for up to ``limit`` IMOs in the live fleet.

    IMOs come from ``live_positions`` and are ordered by ``priority_order``. Stops the
    whole run on ``EquasisAccountLocked``. ``dry_run`` logs the plan without fetching.
    """
    ais_path = ais_path or _DEFAULT_AIS_DB
    reg_path = reg_path or _REGISTRY_DB

    # Discover candidate IMOs from the live fleet (read-only, with lock-retry via db.query)
    # IMO numbers are 7 digits: 1000000-9999999
    live_df = _db_query(
        "SELECT CAST(mmsi AS BIGINT) AS mmsi, CAST(imo AS BIGINT) AS imo "
        "FROM live_positions WHERE imo >= 1000000 AND imo <= 9999999",
        db=ais_path,
        retries=200,  # AIS collector holds lock <1s every ~90s; 200 retries = 60s budget
    )

    if live_df.empty:
        logger.info("No IMOs found in live_positions (DB locked or no data)")
        return

    imo_to_mmsi: dict[int, int] = dict(
        zip(live_df["imo"].astype(int), live_df["mmsi"].astype(int), strict=True)
    )
    live_imos: set[int] = set(imo_to_mmsi.keys())
    logger.info("Found %d distinct IMOs in live fleet", len(live_imos))

    # Open (or create) the registry DB - we are the sole writer
    reg_path.parent.mkdir(parents=True, exist_ok=True)
    reg_conn = duckdb.connect(str(reg_path))
    reg_conn.execute(_SCHEMA)
    for mig in _MIGRATIONS:
        # IF NOT EXISTS makes these idempotent; any other failure should surface.
        reg_conn.execute(mig)
    repair_parser_damage(reg_conn)

    try:
        reg_df = reg_conn.execute(
            "SELECT imo, fetch_ok, fetched_ts, owner FROM vessel_registry"
        ).df()
    except Exception:
        reg_df = pd.DataFrame()

    now = datetime.now(UTC).replace(tzinfo=None)
    candidates = priority_order(live_imos, reg_df, now, limit)
    logger.info(
        "Crawl plan: %d candidates (limit %d), dry_run=%s",
        len(candidates),
        limit,
        dry_run,
    )

    # Build single-vessel owner set from current registry state (approximation:
    # vessels fetched in this run are not yet counted, but score is refreshed next run)
    if not reg_df.empty and "owner" in reg_df.columns:
        owner_vc = reg_df.dropna(subset=["owner"])["owner"].value_counts()
        single_ship_owners: set[str] = set(owner_vc[owner_vc == 1].index.tolist())
    else:
        single_ship_owners = set()

    # Load 90-day AIS event counts per IMO from the analytics DB (graceful fallback)
    # Events are keyed by MMSI; reuse the imo_to_mmsi map already built above.
    event_counts_by_imo: dict[int, dict[str, int]] = {}
    try:
        mmsi_to_imo: dict[int, int] = {v: k for k, v in imo_to_mmsi.items()}
        cutoff_90 = now - timedelta(days=90)
        events_df = _db_query(
            "SELECT mmsi, type, COUNT(*) AS n FROM ais_events "
            "WHERE start_ts >= ? GROUP BY mmsi, type",
            [cutoff_90],
            db=_analytics_db_path(),
        )
        for ev_row in events_df.itertuples(index=False):
            imo = mmsi_to_imo.get(int(ev_row.mmsi))
            if imo:
                event_counts_by_imo.setdefault(imo, {})[str(ev_row.type)] = int(ev_row.n)
    except Exception as exc:
        logger.debug("Could not load event counts: %s", exc)

    # An unreadable list means unknown: the stored flags stay, the crawl goes on, and the
    # run fails at the end so that the alert goes out.
    sanctioned_imos: set[int] | None = None
    sanctions_error: SanctionsListError | None = None
    try:
        sanctioned_imos = fetch_sanctioned_imos()
    except SanctionsListError as exc:
        sanctions_error = exc
        logger.error("sanctions flags not refreshed: %s", exc)
    if sanctioned_imos and not dry_run:
        refresh_sanctions(reg_conn, sanctioned_imos)

    n_new = n_refreshed = n_failed = 0
    existing_imos = set(reg_df["imo"].astype(int).tolist()) if not reg_df.empty else set()

    n_locked_abort = False
    for imo in candidates:
        if dry_run:
            logger.info("DRY RUN: would fetch IMO %d", imo)
            continue

        try:
            data = get_ship_info(imo)
        except EquasisAccountLocked:
            # Stop immediately - hammering a locked account only prolongs the lock
            # and is exactly the abuse the project forbids. Remaining candidates
            # are left untouched (not marked failed) and retried next run.
            logger.error(
                "Equasis account LOCKED - aborting run after %d new / %d refreshed / %d failed",
                n_new,
                n_refreshed,
                n_failed,
            )
            n_locked_abort = True
            break
        # Require at least one meaningful field beyond imo/ship_name - Equasis error
        # pages can parse a "We're sorry..." ship_name but have no registry data
        _meaningful = {"flag", "owner", "class_society", "ship_type", "ism_manager"}
        fetch_ok = data is not None and bool(_meaningful & data.keys())

        if fetch_ok:
            is_sanctioned = None if sanctioned_imos is None else imo in sanctioned_imos
            score, indicators = _risk_score(
                imo=imo,
                ship_type=data.get("ship_type"),
                year_built=_to_int(data.get("year_built")),
                pi_club=data.get("pi_club"),
                class_society=data.get("class_society"),
                paris_mou=data.get("paris_mou"),
                tokyo_mou=data.get("tokyo_mou"),
                detention_rate_pct=data.get("detention_rate_pct"),
                event_counts=event_counts_by_imo.get(imo, {}),
                owner=data.get("owner"),
                single_ship_owner=bool(data.get("owner") and data["owner"] in single_ship_owners),
                ofac_sanctioned=bool(is_sanctioned),
            )
            mmsi = imo_to_mmsi.get(imo)
            _upsert(reg_conn, imo, mmsi, data, now, score, json.dumps(indicators), is_sanctioned)
            if imo in existing_imos:
                n_refreshed += 1
            else:
                n_new += 1
        else:
            _upsert_failed(reg_conn, imo, now)
            n_failed += 1

        sleep_s = random.uniform(_SLEEP_MIN, _SLEEP_MAX)
        time.sleep(sleep_s)

    if not dry_run:
        status = "ABORTED (account locked)" if n_locked_abort else "complete"
        logger.info(
            "Crawl %s: %d new, %d refreshed, %d failed (of %d candidates)",
            status,
            n_new,
            n_refreshed,
            n_failed,
            len(candidates),
        )

    reg_conn.close()
    if sanctions_error is not None:
        raise sanctions_error


def refresh_sanctions(reg_conn: duckdb.DuckDBPyConnection, sanctioned_imos: set[int]) -> int:
    """Set ``ofac_sanctioned`` on every known vessel, in the registry file and in PG.

    PG ``vessels`` is what the API reads. A listed vessel's stored score goes to 100 at once,
    and one taken off the list loses the score that the listing gave it until its next fetch.
    Returns the number of listed vessels in PG.
    """
    if not sanctioned_imos:
        raise ValueError("an empty sanctions list would mark every vessel as clear")
    imos = sorted(sanctioned_imos)
    reg_conn.execute(
        "UPDATE vessel_registry SET ofac_sanctioned = (imo IN (SELECT unnest(?::BIGINT[])))", [imos]
    )
    indicators = json.dumps([OFAC_INDICATOR])
    with contextlib.closing(psycopg2.connect(_PG_DSN)) as pg, pg, pg.cursor() as cur:
        cur.execute(
            "UPDATE vessels SET ofac_sanctioned = (imo = ANY(%s)) "
            "WHERE ofac_sanctioned IS DISTINCT FROM (imo = ANY(%s))",
            [imos, imos],
        )
        cur.execute(
            "UPDATE vessels SET risk_score = 100, risk_indicators = %s "
            "WHERE ofac_sanctioned AND fetch_ok AND risk_indicators IS DISTINCT FROM %s",
            [indicators, indicators],
        )
        cur.execute(
            "UPDATE vessels SET risk_score = NULL, risk_indicators = NULL "
            "WHERE NOT ofac_sanctioned AND risk_indicators = %s",
            [indicators],
        )
        cur.execute(
            "SELECT count(*), count(*) FILTER (WHERE fetch_ok) FROM vessels WHERE ofac_sanctioned"
        )
        known, in_registry = cur.fetchone()
    logger.info(
        "OFAC: %d listed vessels, %d known to us, %d in the registry", len(imos), known, in_registry
    )
    return known


def refresh_sanctions_only(reg_path: Path | None = None) -> int:
    """Refresh the sanctions flags without fetching anything from Equasis."""
    with contextlib.closing(duckdb.connect(str(reg_path or _REGISTRY_DB))) as reg_conn:
        return refresh_sanctions(reg_conn, fetch_sanctioned_imos())


def _upsert(
    conn: duckdb.DuckDBPyConnection,
    imo: int,
    mmsi: int | None,
    data: dict,
    now: datetime,
    risk_score_val: int | None = None,
    risk_indicators_json: str | None = None,
    ofac_sanctioned: bool | None = None,
) -> None:
    values = [
        imo,
        mmsi,
        data.get("ship_name"),
        data.get("flag"),
        data.get("flag_code"),
        data.get("call_sign"),
        _to_int(data.get("gross_tonnage")),
        _to_int(data.get("dwt")),
        data.get("ship_type"),
        _to_int(data.get("year_built")),
        data.get("ship_status"),
        data.get("owner"),
        data.get("ism_manager"),
        data.get("ship_manager"),
        data.get("class_society"),
        data.get("pi_club"),
        data.get("detention_rate_pct"),
        data.get("paris_mou"),
        data.get("tokyo_mou"),
        data.get("uscg_targeting"),
        now,
        True,
        risk_score_val,
        risk_indicators_json,
        ofac_sanctioned,
    ]

    # Write to DuckDB (vessel_registry.duckdb) - kept for legacy/test compat
    conn.execute(
        """
        INSERT OR REPLACE INTO vessel_registry (
            imo, mmsi, ship_name, flag, flag_code, call_sign,
            gross_tonnage, dwt, ship_type, year_built, ship_status,
            owner, ism_manager, ship_manager, class_society, pi_club,
            detention_rate_pct, paris_mou, tokyo_mou, uscg_targeting,
            fetched_ts, fetch_ok, risk_score, risk_indicators, ofac_sanctioned
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        values,
    )

    # Write to PG vessels (primary read path for the API)
    try:
        pg = psycopg2.connect(_PG_DSN)
        pg_cur = pg.cursor()
        pg_cur.execute(
            """
            INSERT INTO vessels (
                imo, mmsi, ship_name, flag, flag_code, call_sign,
                gross_tonnage, dwt, ship_type, year_built, ship_status,
                owner, ism_manager, ship_manager, class_society, pi_club,
                detention_rate_pct, paris_mou, tokyo_mou, uscg_targeting,
                fetched_ts, fetch_ok, risk_score, risk_indicators, ofac_sanctioned,
                updated_at
            ) VALUES (
                %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now()
            )
            ON CONFLICT (imo) DO UPDATE SET
                mmsi = COALESCE(EXCLUDED.mmsi, vessels.mmsi),
                ship_name = EXCLUDED.ship_name,
                flag = EXCLUDED.flag,
                flag_code = EXCLUDED.flag_code,
                call_sign = COALESCE(EXCLUDED.call_sign, vessels.call_sign),
                gross_tonnage = EXCLUDED.gross_tonnage,
                dwt = EXCLUDED.dwt,
                ship_type = EXCLUDED.ship_type,
                year_built = EXCLUDED.year_built,
                ship_status = EXCLUDED.ship_status,
                owner = EXCLUDED.owner,
                ism_manager = EXCLUDED.ism_manager,
                ship_manager = EXCLUDED.ship_manager,
                class_society = EXCLUDED.class_society,
                pi_club = EXCLUDED.pi_club,
                detention_rate_pct = EXCLUDED.detention_rate_pct,
                paris_mou = EXCLUDED.paris_mou,
                tokyo_mou = EXCLUDED.tokyo_mou,
                uscg_targeting = EXCLUDED.uscg_targeting,
                fetched_ts = EXCLUDED.fetched_ts,
                fetch_ok = EXCLUDED.fetch_ok,
                risk_score = EXCLUDED.risk_score,
                risk_indicators = EXCLUDED.risk_indicators,
                ofac_sanctioned = COALESCE(EXCLUDED.ofac_sanctioned, vessels.ofac_sanctioned),
                updated_at = now()
            """,
            values,
        )
        pg.commit()
        pg_cur.close()
        pg.close()
    except Exception as exc:
        logger.warning("PG vessels upsert failed for imo=%d: %s", imo, exc)


def _upsert_failed(conn: duckdb.DuckDBPyConnection, imo: int, now: datetime) -> None:
    """Record a failed lookup so we don't retry every run."""
    conn.execute(
        """
        INSERT OR REPLACE INTO vessel_registry (imo, fetched_ts, fetch_ok)
        VALUES (?, ?, false)
        """,
        [imo, now],
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(
        description="Fetch Equasis registry data for live fleet vessels"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=_MAX_PER_RUN,
        help=f"Max vessels to fetch per run (default {_MAX_PER_RUN})",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print candidates without fetching")
    parser.add_argument(
        "--sanctions-only", action="store_true", help="Refresh the OFAC flags, no Equasis fetch"
    )
    args = parser.parse_args()
    if args.sanctions_only:
        refresh_sanctions_only()
    else:
        run(limit=args.limit, dry_run=args.dry_run)
