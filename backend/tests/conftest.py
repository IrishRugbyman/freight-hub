"""Pytest fixtures: a temporary ais_positions.duckdb seeded with known vessels,
wired into the app via the AIS_POSITIONS_DB env var, exposed as a TestClient.
Also includes fixtures that seed static JSON for the routes/dispersion endpoints.

PostgreSQL vessel registry:
Use setup_pg_vessels(monkeypatch, rows) to patch app.db.pg_query so that all
vessel-registry reads are served from a temporary PostgreSQL table (same connection,
shadows the real 'vessels' table via temp table precedence in search_path).
"""

from __future__ import annotations

import contextlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import psycopg2
import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def feed_health_dir(tmp_path_factory, monkeypatch):
    """An empty feed-check state, so that a real outage on this box does not reach the tests."""
    from loaders import run_health

    path = tmp_path_factory.mktemp("health")
    monkeypatch.setattr(run_health, "HEALTH_DIR", path)
    return path


_PG_DSN = "postgresql:///market_data"


def setup_pg_vessels(monkeypatch, rows: list[dict]) -> None:
    """Patch app.db.pg_query to serve registry reads from a per-test temp table.

    Creates a TEMP TABLE named 'vessels' in a dedicated psycopg2 session.
    Because PostgreSQL temp tables take precedence in the search_path, all
    queries that reference 'vessels' will hit the seeded temp table for the
    lifetime of this connection.  Monkeypatch restores pg_query at end of test.
    """
    import pandas as pd

    conn = psycopg2.connect(_PG_DSN)
    cur = conn.cursor()
    cur.execute("CREATE TEMP TABLE vessels (LIKE public.vessels)")

    for row in rows:
        if not row:
            continue
        cols = list(row.keys())
        vals = list(row.values())
        placeholders = ",".join(["%s"] * len(cols))
        col_str = ",".join(cols)
        cur.execute(f"INSERT INTO vessels ({col_str}) VALUES ({placeholders})", vals)

    conn.commit()

    def _patched(sql: str, params: list | None = None) -> pd.DataFrame:
        try:
            c = conn.cursor()
            c.execute(sql, params or [])
            if c.description is None:
                c.close()
                return pd.DataFrame()
            col_names = [d[0] for d in c.description]
            data = c.fetchall()
            c.close()
            return pd.DataFrame(data, columns=col_names)
        except Exception:
            # Like the real pg_query: a bad query is a failure, not an empty registry.
            with contextlib.suppress(Exception):
                conn.rollback()
            raise

    monkeypatch.setattr("app.db.pg_query", _patched)
    # Connection is closed when garbage-collected at end of test.


_SCHEMA = """
CREATE TABLE live_positions (
    mmsi BIGINT PRIMARY KEY, name VARCHAR, lat DOUBLE, lon DOUBLE,
    sog DOUBLE, cog DOUBLE, heading DOUBLE, destination VARCHAR,
    ship_type INTEGER, length_m DOUBLE, kind VARCHAR, segment VARCHAR,
    region VARCHAR, updated_ts TIMESTAMP,
    imo BIGINT, draught DOUBLE, nav_status INTEGER, eta VARCHAR
);
CREATE TABLE ais_snapshots (
    snapshot_ts TIMESTAMP, mmsi BIGINT,
    kind VARCHAR, segment VARCHAR, region VARCHAR,
    lat DOUBLE, lon DOUBLE, ship_type INTEGER, length_m DOUBLE,
    sog DOUBLE, nav_status INTEGER, draught DOUBLE, destination VARCHAR, pos_ts TIMESTAMP,
    PRIMARY KEY (snapshot_ts, mmsi)
);
"""

_NOW = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
_STALE = _NOW - timedelta(hours=5)

# mmsi, name, lat, lon, sog, cog, heading, dest, type, len, kind, segment, region, ts,
#   imo, draught, nav_status, eta
_SEED = [
    (
        1001,
        "CAPE A",
        1.2,
        103.6,
        12.0,
        90.0,
        91.0,
        "CNSHA",
        74,
        300,
        "bulk",
        "Capesize",
        "singapore_malacca",
        _NOW,
        None,
        None,
        0,
        None,
    ),
    (
        1002,
        "CAPE B",
        1.3,
        103.7,
        0.1,
        None,
        None,
        "SGSIN",
        74,
        290,
        "bulk",
        "Capesize",
        "singapore_malacca",
        _NOW,
        None,
        None,
        1,
        None,
    ),
    (
        1003,
        "VLCC A",
        26.0,
        56.2,
        14.0,
        270.0,
        271.0,
        "AEFJR",
        80,
        330,
        "tanker",
        "VLCC",
        "hormuz",
        _NOW,
        9876543,
        20.5,
        0,
        "06-20 06:00",
    ),
    (
        1004,
        "COASTER",
        51.0,
        1.5,
        8.0,
        45.0,
        None,
        None,
        70,
        100,
        "bulk",
        "Small",
        None,
        _NOW,
        None,
        None,
        None,
        None,
    ),
    (
        1005,
        "STALE CAPE",
        29.0,
        33.0,
        10.0,
        180.0,
        None,
        "EGPSD",
        74,
        280,
        "bulk",
        "Capesize",
        "suez",
        _STALE,
        None,
        None,
        None,
        None,
    ),
]


@pytest.fixture(autouse=True)
def _isolate_local_dbs(tmp_path, monkeypatch) -> None:
    """Point every DuckDB path and model directory at a missing location by default.

    The app falls back to the production files under data/ when these variables are
    unset, so a test that seeded only the AIS DB used to read whatever analytics,
    registry or MST database happened to exist on the machine (and passed or failed
    depending on it). Fixtures that need data set the variable again, after this runs.
    """
    missing = tmp_path / "_unseeded"
    for var in (
        "AIS_POSITIONS_DB",
        "ANALYTICS_DB",
        "REGISTRY_DB",
        "MST_DB",
        "PORT_LIST_DB",
        "GFW_DB",
    ):
        monkeypatch.setenv(var, str(missing / f"{var.lower()}.duckdb"))
    # Same for promoted ML artifacts: a model trained on this machine would otherwise
    # switch serving from the physics path to ML under the tests' feet.
    monkeypatch.setattr("analytics.eta_ml.MODEL_DIR", missing / "models")
    monkeypatch.setattr("analytics.destination_predict.MODEL_DIR", missing / "models")
    monkeypatch.setattr("analytics.port_list_nightly.MODEL_FILE", missing / "live.json")


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    db_file = tmp_path / "ais_positions.duckdb"
    conn = duckdb.connect(str(db_file))
    conn.execute(_SCHEMA)
    conn.executemany(
        "INSERT INTO live_positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", _SEED
    )
    conn.close()

    monkeypatch.setenv("AIS_POSITIONS_DB", str(db_file))
    from app.main import app

    return TestClient(app)


@pytest.fixture
def empty_client(tmp_path, monkeypatch) -> TestClient:
    """Client pointed at a non-existent DB (collector never ran)."""
    monkeypatch.setenv("AIS_POSITIONS_DB", str(tmp_path / "missing.duckdb"))
    from app.main import app

    return TestClient(app)


_SNAP_SEED = [
    # snapshot_ts, mmsi, kind, segment, region, lat, lon, ship_type, length_m, sog, nav_s, draught, dest
    (
        _NOW - timedelta(hours=2),
        1003,
        "tanker",
        "VLCC",
        "hormuz",
        25.9,
        56.1,
        80,
        330,
        14.0,
        0,
        20.0,
        "AEFJR",
    ),
    (
        _NOW - timedelta(hours=1),
        1003,
        "tanker",
        "VLCC",
        "hormuz",
        26.0,
        56.2,
        80,
        330,
        14.0,
        0,
        20.0,
        "AEFJR",
    ),
    (_NOW, 1003, "tanker", "VLCC", "hormuz", 26.1, 56.3, 80, 330, 14.0, 0, 20.0, "AEFJR"),
    # old snapshot outside 24h window
    (
        _NOW - timedelta(hours=30),
        1003,
        "tanker",
        "VLCC",
        "hormuz",
        25.5,
        55.8,
        80,
        330,
        12.0,
        0,
        20.0,
        "AEFJR",
    ),
]


@pytest.fixture
def client_with_snaps(tmp_path, monkeypatch) -> TestClient:
    db_file = tmp_path / "ais_positions.duckdb"
    conn = duckdb.connect(str(db_file))
    conn.execute(_SCHEMA)
    conn.executemany(
        "INSERT INTO live_positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", _SEED
    )
    conn.executemany(
        "INSERT INTO ais_snapshots (snapshot_ts, mmsi, kind, segment, region, lat, lon, ship_type, length_m, sog, nav_status, draught, destination) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        _SNAP_SEED,
    )
    conn.close()

    monkeypatch.setenv("AIS_POSITIONS_DB", str(db_file))
    from app.main import app

    return TestClient(app)


_ROUTES_FIXTURE = {
    "name": "test_routes",
    "as_of": "2026-01-01",
    "prices_as_of": "2025-12-31",
    "spots": {"WTI": 70.0},
    "routes": [
        {
            "id": "rt1",
            "origin": "Cushing",
            "destination": "Rotterdam",
            "product_class": "crude",
            "vessel_class": "VLCC",
            "voyage_days": 38,
            "description": "Cushing to Rotterdam VLCC",
            "origin_spot": 70.0,
            "origin_price": 70.0,
            "dest_spot": 72.0,
            "dest_fwd": 71.0,
            "fwd_curve_effect": -1.0,
            "freight": 1.5,
            "freight_base": 1.5,
            "freight_index": "BDTI",
            "port_cost": 0.2,
            "finance_cost": 0.1,
            "insurance_cost": 0.05,
            "total_cost": 1.85,
            "gross_margin": 1.0,
            "net_margin": 0.85,
            "net_margin_baseline": 0.5,
            "breakeven_freight": 0.65,
            "status": "open",
            "status_near": "open",
        }
    ],
    "n_open": 1,
    "n_closed": 0,
    "n_near": 0,
    "hist_series": [],
    "freight_indices": [
        {
            "series": "BDTI",
            "value": 1122.0,
            "baseline": 1122.0,
            "scale_factor": 1.0,
            "date": "2025-12-31",
        }
    ],
    "matrix": [],
    "matrix_origins": [],
    "matrix_destinations": [],
}

_DISPERSION_FIXTURE = {
    "name": "test_disp",
    "strategy": "mean_reversion",
    "stats": {
        "total_return": 40000.0,
        "ann_return": 4000.0,
        "ann_volatility": 5000.0,
        "sharpe": 0.76,
        "max_drawdown": -7000.0,
        "n_trades": 70,
        "hit_rate": 0.56,
        "n_years": 10.0,
    },
    "equity": [{"date": "2016-01-04", "value": 0.0}, {"date": "2026-01-01", "value": 40000.0}],
    "price_5tc": [{"date": "2016-01-04", "value": 5000.0}],
    "avg_dispersion": [{"date": "2016-01-04", "value": 1234.5}],
}

_ANALYTICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta_watermark (key VARCHAR PRIMARY KEY, ts TIMESTAMP);
CREATE TABLE IF NOT EXISTS transit_events (
    mmsi BIGINT, chokepoint VARCHAR, entered_ts TIMESTAMP, exited_ts TIMESTAMP,
    direction VARCHAR, kind VARCHAR, segment VARCHAR, laden BOOLEAN,
    PRIMARY KEY (mmsi, chokepoint, entered_ts)
);
CREATE TABLE IF NOT EXISTS anchored_episodes (
    mmsi BIGINT, zone VARCHAR, start_ts TIMESTAMP, end_ts TIMESTAMP,
    kind VARCHAR, segment VARCHAR,
    PRIMARY KEY (mmsi, zone, start_ts)
);
CREATE TABLE IF NOT EXISTS fleet_density (
    ts TIMESTAMP, region VARCHAR, kind VARCHAR, segment VARCHAR,
    laden_count INTEGER, ballast_count INTEGER, unknown_count INTEGER,
    PRIMARY KEY (ts, region, kind, segment)
);
CREATE TABLE IF NOT EXISTS vessel_state (
    mmsi BIGINT PRIMARY KEY, max_draught_seen DOUBLE, last_draught DOUBLE,
    laden VARCHAR, updated_ts TIMESTAMP
);
CREATE TABLE IF NOT EXISTS ais_events (
    event_id VARCHAR PRIMARY KEY, type VARCHAR,
    mmsi BIGINT, mmsi2 BIGINT,
    start_ts TIMESTAMP, end_ts TIMESTAMP,
    lat DOUBLE, lon DOUBLE,
    region VARCHAR, kind VARCHAR, segment VARCHAR, details VARCHAR
);
CREATE TABLE IF NOT EXISTS eta_targets (
    target_id TEXT PRIMARY KEY, target_type TEXT, name TEXT,
    lat DOUBLE, lon DOUBLE, reach_nm DOUBLE, is_canal BOOLEAN
);
CREATE TABLE IF NOT EXISTS eta_arrivals (
    mmsi BIGINT, target_id TEXT, arrival_ts TIMESTAMP,
    min_dist_nm DOUBLE, segment TEXT, laden BOOLEAN, approach_start_ts TIMESTAMP,
    PRIMARY KEY (mmsi, target_id, arrival_ts)
);
"""

_TRANSIT_SEED = [
    # mmsi, chokepoint, entered_ts, exited_ts, direction, kind, segment, laden
    (
        1003,
        "hormuz",
        _NOW - timedelta(hours=10),
        _NOW - timedelta(hours=8),
        "outbound",
        "tanker",
        "VLCC",
        True,
    ),
    (
        1001,
        "singapore_malacca",
        _NOW - timedelta(hours=5),
        _NOW - timedelta(hours=4),
        "eastbound",
        "bulk",
        "Capesize",
        False,
    ),
]

_ANCHOR_SEED = [
    # mmsi, zone, start_ts, end_ts, kind, segment
    (
        1002,
        "singapore_east",
        _NOW - timedelta(hours=6),
        _NOW - timedelta(hours=2),
        "bulk",
        "Capesize",
    ),
]

# The two density rows must share a calendar day (fleet-trend averages per day), and
# must stay recent (region-momentum reads a ~25h window). Spaced an hour apart, which
# spanned midnight whenever the suite ran between 00:00 and 02:00 UTC; the spacing now
# shrinks near midnight so both always fall on today.
_DENSITY_STEP = min(
    timedelta(hours=1),
    (_NOW - _NOW.replace(hour=0, minute=0, second=0)) / 3,
)
_DENSITY_SEED = [
    # ts, region, kind, segment, laden, ballast, unknown
    (_NOW - 2 * _DENSITY_STEP, "hormuz", "tanker", "VLCC", 2, 1, 0),
    (_NOW - _DENSITY_STEP, "hormuz", "tanker", "VLCC", 2, 0, 1),
]

_VESSEL_STATE_SEED = [
    # mmsi, max_draught_seen, last_draught, laden, updated_ts
    (1003, 22.0, 20.5, "laden", _NOW),
]

_EVENTS_SEED = [
    # event_id, type, mmsi, mmsi2, start_ts, end_ts, lat, lon, region, kind, segment, details
    (
        "gap0000001",
        "gap",
        1001,
        None,
        _NOW - timedelta(hours=20),
        _NOW - timedelta(hours=20),
        25.2,
        56.5,
        "hormuz",
        "tanker",
        "Aframax",
        '{"silence_hours":20,"last_sog":9.1}',
    ),
    (
        "loi0000001",
        "loiter",
        1002,
        None,
        _NOW - timedelta(hours=15),
        _NOW - timedelta(hours=3),
        3.0,
        103.0,  # open water off Singapore, outside every port waiting area
        "singapore_malacca",
        "bulk",
        "Capesize",
        '{"duration_hours":12,"mean_sog":0.3}',
    ),
    (
        "sts0000001",
        "sts",
        1003,
        1004,
        _NOW - timedelta(hours=3),
        _NOW - timedelta(hours=1),
        26.1,
        56.3,
        "hormuz",
        "tanker",
        "VLCC",
        '{"duration_hours":2,"co_location_fixes":12}',
    ),
]


_ETA_TARGETS_SEED = [
    # target_id, target_type, name, lat, lon, reach_nm, is_canal
    ("cp:suez", "chokepoint", "suez", 30.0, 32.5, 25.0, True),
    ("cp:singapore_malacca", "chokepoint", "singapore_malacca", 1.3, 103.8, 30.0, False),
    ("zone:rotterdam", "port", "rotterdam", 51.95, 4.1, 10.0, False),
]

_ETA_ARRIVALS_SEED = [
    # mmsi, target_id, arrival_ts, min_dist_nm, segment, laden, approach_start_ts
    (1001, "zone:rotterdam", _NOW - timedelta(days=1), 5.2, "VLCC", True, _NOW - timedelta(days=2)),
    (
        1002,
        "zone:rotterdam",
        _NOW - timedelta(days=3),
        4.8,
        "Suezmax",
        True,
        _NOW - timedelta(days=4),
    ),
    (
        1003,
        "zone:rotterdam",
        _NOW - timedelta(days=5),
        6.1,
        "VLCC",
        False,
        _NOW - timedelta(days=6),
    ),
    (1001, "cp:suez", _NOW - timedelta(days=2), 12.0, "VLCC", True, _NOW - timedelta(days=3)),
    (1004, "cp:suez", _NOW - timedelta(days=8), 14.0, "Aframax", True, _NOW - timedelta(days=9)),
    # Stale arrival (outside a 7-day window, inside the 14-day default)
    (
        1005,
        "cp:singapore_malacca",
        _NOW - timedelta(days=10),
        9.0,
        "Capesize",
        None,
        _NOW - timedelta(days=11),
    ),
]


@pytest.fixture
def analytics_client(tmp_path, monkeypatch) -> TestClient:
    """Client with both AIS DB and analytics DB seeded."""
    ais_file = tmp_path / "ais_positions.duckdb"
    ais_conn = duckdb.connect(str(ais_file))
    ais_conn.execute(_SCHEMA)
    ais_conn.executemany(
        "INSERT INTO live_positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", _SEED
    )
    ais_conn.executemany(
        "INSERT INTO ais_snapshots (snapshot_ts, mmsi, kind, segment, region, lat, lon, ship_type, length_m, sog, nav_status, draught, destination) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        _SNAP_SEED,
    )
    ais_conn.close()

    an_file = tmp_path / "freight_analytics.duckdb"
    an_conn = duckdb.connect(str(an_file))
    an_conn.execute(_ANALYTICS_SCHEMA)
    an_conn.executemany("INSERT INTO transit_events VALUES (?,?,?,?,?,?,?,?)", _TRANSIT_SEED)
    an_conn.executemany("INSERT INTO anchored_episodes VALUES (?,?,?,?,?,?)", _ANCHOR_SEED)
    an_conn.executemany("INSERT INTO fleet_density VALUES (?,?,?,?,?,?,?)", _DENSITY_SEED)
    an_conn.executemany("INSERT INTO vessel_state VALUES (?,?,?,?,?)", _VESSEL_STATE_SEED)
    an_conn.executemany("INSERT INTO ais_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", _EVENTS_SEED)
    an_conn.executemany("INSERT INTO eta_targets VALUES (?,?,?,?,?,?,?)", _ETA_TARGETS_SEED)
    an_conn.executemany("INSERT INTO eta_arrivals VALUES (?,?,?,?,?,?,?)", _ETA_ARRIVALS_SEED)
    an_conn.close()

    monkeypatch.setenv("AIS_POSITIONS_DB", str(ais_file))
    monkeypatch.setenv("ANALYTICS_DB", str(an_file))
    from app.main import app

    return TestClient(app)


_STATIC_DIR = Path(__file__).parent.parent / "app" / "static"


@pytest.fixture
def routes_snapshot(tmp_path, monkeypatch):
    """Point the API at a temp route-matrix snapshot holding a minimal fixture."""
    path = tmp_path / "routes.json"
    path.write_text(json.dumps(_ROUTES_FIXTURE))
    monkeypatch.setenv("ROUTES_SNAPSHOT", str(path))
    return path


@pytest.fixture
def static_dispersion_json():
    """Seed the dispersion static JSON with a minimal fixture, restore afterwards."""
    path = _STATIC_DIR / "dispersion_default.json"
    original = path.read_bytes() if path.exists() else None
    _STATIC_DIR.mkdir(exist_ok=True)
    path.write_text(json.dumps(_DISPERSION_FIXTURE))
    yield path
    if original is not None:
        path.write_bytes(original)
    else:
        path.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# AIS snapshot frames shaped the way the collector writes them
# ---------------------------------------------------------------------------


class FleetBuilder:
    """Builds ``ais_snapshots``-shaped frames for the gap / loiter detector tests.

    The collector writes its whole in-memory vessel dict every 10 minutes and never prunes
    it, so a vessel it stops hearing keeps its last position in every later snapshot
    (``carried_to``). A heard vessel's position differs between snapshots (``moving``).
    ``crowd`` places bystanders that are heard throughout, i.e. proof that the receivers work
    around a spot.
    """

    STEP = timedelta(minutes=10)

    def _frame(self, mmsi, times, lats, lons, sog, region, nav_status):
        import pandas as pd

        return pd.DataFrame(
            {
                "mmsi": mmsi,
                "snapshot_ts": pd.to_datetime(list(times)),
                "lat": lats,
                "lon": lons,
                "sog": sog,
                "nav_status": nav_status,
                "draught": 12.0,
                "kind": "tanker",
                "segment": "Aframax",
                "region": region,
                "destination": None,
            }
        )

    def moving(
        self,
        mmsi,
        start,
        hours,
        lat,
        lon,
        dlat=0.0,
        dlon=0.01,
        sog=12.0,
        region="hormuz",
        nav_status=0,
        heard_every=1,
    ):
        """A vessel heard every ``heard_every``-th snapshot; rows in between repeat the position."""
        n = int(hours * 6)
        k = [i // heard_every for i in range(n)]
        return self._frame(
            mmsi,
            [start + i * self.STEP for i in range(n)],
            [lat + dlat * j for j in k],
            [lon + dlon * j for j in k],
            sog,
            region,
            nav_status,
        )

    def carried_to(self, frame, until):
        """Extend a vessel's last row, bit-identical, every 10 min up to ``until``."""
        import pandas as pd

        last = frame.iloc[-1]
        times = []
        t = last["snapshot_ts"].to_pydatetime() + self.STEP
        while t <= until:
            times.append(t)
            t += self.STEP
        if not times:
            return frame
        tail = pd.DataFrame([last.to_dict()] * len(times))
        tail["snapshot_ts"] = pd.to_datetime(times)
        return pd.concat([frame, tail], ignore_index=True)

    def crowd(self, n, start, hours, lat, lon, region="hormuz", first_mmsi=800_000_000):
        """``n`` bystanders drifting around (lat, lon), heard in every snapshot."""
        import pandas as pd

        return pd.concat(
            [
                self.moving(
                    first_mmsi + i,
                    start,
                    hours,
                    lat + 0.01 * (i % 3),
                    lon + 0.01 * (i % 4),
                    dlon=0.002,
                    sog=0.0,
                    region=region,
                )
                for i in range(n)
            ],
            ignore_index=True,
        )

    @staticmethod
    def frame(*parts):
        import pandas as pd

        return pd.concat(parts, ignore_index=True)


class _NoLedger:
    """Stands in for `loaders.ledger` so no test ever writes the live forecast ledger."""

    def log_forecasts(self, rows):
        return 0

    def pending(self, *a, **k):
        import pandas as pd

        return pd.DataFrame()

    def record_outcomes(self, updates):
        return 0


@pytest.fixture(autouse=True)
def _no_live_registry_writes(monkeypatch) -> None:
    """The crawler writes to PG ``vessels``: point it at a database that does not exist.

    Two ``_upsert`` tests put "TEST VESSEL" on the live fleet page at every run of the suite,
    deploys included, until 2026-12-29.
    """
    monkeypatch.setattr("registry.crawl._PG_DSN", "dbname=freight_tests_never_write_here")


@pytest.fixture(autouse=True)
def _one_ship_feed(monkeypatch) -> None:
    """Seeded history is all of one feed, however few days ago the real one changed."""
    monkeypatch.setattr("app.common.FEED_SINCE", datetime(2026, 1, 1))


@pytest.fixture(autouse=True)
def _no_live_ledger(monkeypatch) -> None:
    """Route `analytics.eta_ledger` to a no-op ledger. Ledger tests inject their own."""
    monkeypatch.setattr("analytics.eta_ledger._loader", lambda: _NoLedger())


@pytest.fixture(autouse=True)
def single_threaded_lightgbm(request, monkeypatch):
    """Train LightGBM on one thread in the ETA and destination tests.

    The production params ask for every core (``num_threads: -1``). The fixtures here are a
    few hundred rows, so threads buy nothing, and on a box that is also running the
    collector, the API and a batch job, OpenMP workers waiting on each other turned a
    15 s module into 712 s. The thread count does not change the fit for this objective
    (see ``eta_ml.train_quantiles``), so the assertions are unaffected. Production
    ``LGB_PARAMS`` are patched in place per test and restored; nothing else reads them.
    ``FREIGHT_TEST_LGBM_THREADS=-1`` brings the production setting back.
    """
    threads = int(os.environ.get("FREIGHT_TEST_LGBM_THREADS", "1"))
    name = request.module.__name__
    if not name.startswith(("test_eta", "test_destination")):
        return
    from analytics import destination_predict, eta_ml

    monkeypatch.setitem(eta_ml.LGB_PARAMS, "num_threads", threads)
    monkeypatch.setitem(destination_predict.LGB_PARAMS, "num_threads", threads)


@pytest.fixture
def fleet() -> FleetBuilder:
    """Factory for collector-shaped snapshot frames (see ``FleetBuilder``)."""
    return FleetBuilder()
