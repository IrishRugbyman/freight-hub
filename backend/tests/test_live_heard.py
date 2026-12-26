"""Ship age is the time a ship was last heard, and a strait counts only where we hear it.

The collector re-stamps ``live_positions.updated_ts`` for every ship in memory at each write.
On 2026-12-23 the site read that as "reporting in the last 3 h" for 1,655 ships of 6,652 that
had been silent longer, and showed Hormuz as covered with zero ships.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import duckdb
import pytest
from conftest import _SCHEMA, setup_pg_vessels
from fastapi.testclient import TestClient

_NOW = datetime.min  # placeholder: _clock sets it for each test


@pytest.fixture(autouse=True)
def _clock(monkeypatch) -> None:
    """Read the clock when a test starts: read at import, it lags by the suite's run so far."""
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    monkeypatch.setitem(globals(), "_NOW", now)


def _h(hours: float) -> datetime:
    return _NOW - timedelta(hours=hours)


def _live(conn, mmsi: int, written: datetime, region: str = "gibraltar") -> None:
    conn.execute(
        "INSERT INTO live_positions VALUES (?,?,36.0,-5.5,12.0,90,90,'X',80,330,'tanker','VLCC',"
        "?,?,?,20.0,0,NULL)",
        [mmsi, f"SHIP {mmsi}", region, written, 9000000 + mmsi],
    )


def _snap(conn, mmsi: int, at: datetime, heard: datetime | None, region: str = "gibraltar") -> None:
    conn.execute(
        "INSERT INTO ais_snapshots (snapshot_ts, mmsi, kind, segment, region, lat, lon, sog, pos_ts) "
        "VALUES (?,?,'tanker','VLCC',?,36.0,-5.5,12.0,?)",
        [at, mmsi, region, heard],
    )


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Build a client from a function that fills the AIS store."""

    def build(fill) -> TestClient:
        path = tmp_path / "ais.duckdb"
        with duckdb.connect(str(path)) as conn:
            conn.execute(_SCHEMA)
            fill(conn)
        monkeypatch.setenv("AIS_POSITIONS_DB", str(path))
        monkeypatch.setenv("ANALYTICS_DB", str(tmp_path / "none.duckdb"))
        setup_pg_vessels(monkeypatch, [])
        from app.main import app

        return TestClient(app)

    return build


def _fleet(conn) -> None:
    for mmsi in (1, 2, 3, 4, 5):
        _live(conn, mmsi, _h(0))  # the collector stamps them all "now"
    _snap(conn, 1, _h(0.1), _h(0.2))  # heard
    _snap(conn, 2, _h(6), _h(6))  # silent for 5 h, carried forward since
    _snap(conn, 2, _h(0.1), _h(5))
    # 3: first heard after the last snapshot, so in none
    _snap(conn, 4, _h(0.1), None)  # its message carried no time
    _snap(conn, 5, _h(0.1), _h(30))  # silent for over a day


def test_counts_leave_out_ships_silent_for_longer_than_the_window(world):
    c = world(_fleet)
    assert c.get("/api/meta").json()["total_tracked"] == 3  # 1, 3, 4
    assert c.get("/api/health").json()["tracked"] == 3
    assert c.get("/api/analytics/market-summary").json()["total_fleet"] == 3
    by_region = {r["region"]: r for r in c.get("/api/chokepoints").json()}
    assert by_region["gibraltar"]["total"] == 3
    assert c.get("/api/analytics/speed").json()["total_vessels"] == 3


def test_map_shows_a_silent_ship_as_dark_with_its_true_age(world):
    ships = {v["mmsi"]: v for v in world(_fleet).get("/api/vessels").json()}
    assert set(ships) == {1, 2, 3, 4}  # 5 is past the 24 h limit
    assert ships[2]["stale"] is True
    assert ships[2]["age_minutes"] == pytest.approx(300, abs=2)
    assert ships[1]["stale"] is False


def test_ship_forgotten_at_a_collector_restart_keeps_its_last_heard_time(world):
    def fill(conn):
        _live(conn, 1, _h(0))
        _snap(conn, 1, _h(0.1), _h(0.1))
        _live(conn, 2, _h(2))  # not written since the restart 2 h ago
        _snap(conn, 2, _h(2), _h(7))  # and it was silent for 5 h by then

    c = world(fill)
    assert c.get("/api/meta").json()["total_tracked"] == 1
    ships = {v["mmsi"]: v for v in c.get("/api/vessels").json()}
    assert ships[2]["age_minutes"] == pytest.approx(420, abs=2)


def _straits(conn) -> None:
    for day in range(6):
        _snap(conn, 1, _h(24 * day + 0.1), _h(24 * day + 0.2))
        _snap(conn, 6, _h(24 * day + 0.1), _h(24 * day + 0.2), "suez")
        # one ship heard once, then repeated in every snapshot
        _snap(conn, 9, _h(24 * day + 0.1), _h(24 * 5 + 0.2), "hormuz")
    _live(conn, 1, _h(0))
    _live(conn, 6, _h(0), "suez")


def test_strait_where_one_ship_was_heard_once_is_not_covered(world):
    c = world(_straits)
    cov = {r["region"]: r["has_coverage"] for r in c.get("/api/chokepoints").json()}
    assert (cov["gibraltar"], cov["suez"], cov["hormuz"]) == (True, True, False)
    shown = [r["chokepoint"] for r in c.get("/api/analytics/chokepoint-status").json()["rows"]]
    assert "hormuz" not in shown  # zero ships there would read as no traffic
    assert "gibraltar" in shown and "suez" in shown


def _moved_feed(conn) -> None:
    for day in range(6):
        at = _h(24 * day + 0.1)
        # Suez: heard daily until the move two days ago, and still repeated in snapshots since
        _snap(conn, 6, at, at if day >= 2 else _h(24 * 2 + 0.1), "suez")
        _snap(conn, 1, at, at)  # Gibraltar: heard on both feeds
        if day < 2:
            _snap(conn, 7, at, at, "west_india")  # only on the new one


def _coverage(client) -> dict[str, bool]:
    return {r["region"]: r["has_coverage"] for r in client.get("/api/chokepoints").json()}


def test_coverage_counts_only_days_since_the_feed_moved(world, monkeypatch):
    monkeypatch.setattr("app.common.FEED_SINCE", _h(24 * 2))
    cov = _coverage(world(_moved_feed))
    assert (cov["suez"], cov["gibraltar"], cov["west_india"]) == (False, True, True)


def test_coverage_window_is_a_week_once_the_move_is_older(world):
    cov = _coverage(world(_moved_feed))
    assert (cov["suez"], cov["gibraltar"], cov["west_india"]) == (True, True, False)


@pytest.fixture
def suez_and_gibraltar(world, tmp_path, monkeypatch):
    c = world(_straits)
    path = tmp_path / "analytics.duckdb"
    with duckdb.connect(str(path)) as conn:
        conn.execute(
            "CREATE TABLE transit_events (mmsi BIGINT, chokepoint VARCHAR, entered_ts TIMESTAMP, "
            "exited_ts TIMESTAMP, direction VARCHAR, kind VARCHAR, segment VARCHAR, laden BOOLEAN)"
        )
        for cp in ("suez", "gibraltar"):
            conn.executemany(
                "INSERT INTO transit_events VALUES (?,?,?,?,'eastbound','tanker','VLCC',true)",
                [(m, cp, _h(1 + 12 * m), _h(12 * m)) for m in range(4)],
            )
    monkeypatch.setenv("ANALYTICS_DB", str(path))
    return c


@pytest.mark.parametrize(
    "path",
    ["chokepoint-congestion", "chokepoint-anomaly", "chokepoint-heatmap", "transit-rate-timeline"],
)
def test_suez_transits_are_not_published(suez_and_gibraltar, path):
    body = suez_and_gibraltar.get(f"/api/analytics/{path}").text
    assert "gibraltar" in body
    assert "suez" not in body


def test_suez_transits_say_they_are_withheld(suez_and_gibraltar):
    get = suez_and_gibraltar.get
    suez = get("/api/analytics/transits?chokepoint=suez").json()
    assert suez["withheld"] is True and suez["series"] == []
    gib = get("/api/analytics/transits?chokepoint=gibraltar").json()
    assert gib["withheld"] is False and sum(d["count"] for d in gib["series"]) == 4
    # m = 0 and 1 entered in the last 24 h, in each strait
    assert get("/api/analytics/market-summary").json()["transits_24h"] == 2


@pytest.mark.parametrize(("moved_h", "days"), [(24 * 30, 14), (24 * 8, 8), (20, 0)])
def test_congestion_compares_only_with_a_settled_feed(
    suez_and_gibraltar, monkeypatch, moved_h, days
):
    monkeypatch.setattr("app.common.FEED_SINCE", _h(moved_h))
    body = suez_and_gibraltar.get("/api/analytics/chokepoint-congestion").json()
    assert body["days_baseline"] == days
    (row,) = body["rows"]
    assert row["current_vessels"] == 1
    if days:  # three one-hour transits before the current window
        hours = 24 * days - 2
        assert row["baseline_avg_vessels"] == pytest.approx(3 / hours, abs=0.006)
    else:
        assert (row["baseline_avg_vessels"], row["congestion_factor"]) == (None, 1.0)
