"""Reported-destination ground truth: which ports qualify, and what counts as a call there."""

from __future__ import annotations

from datetime import datetime, timedelta

import duckdb
import pandas as pd
import pytest
from analytics import eta_destinations as D
from analytics import eta_ledger as Ledger
from app.ports import call_kind_of

NOW = datetime(2026, 11, 9, 12, 0)
PORT = (51.9, 4.1)


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    D.ensure_schema(c)
    yield c
    c.close()


def _preds(target_id="dest:NLRTM", lat=PORT[0], lon=PORT[1]):
    return pd.DataFrame(
        [
            {
                "target_id": target_id,
                "target_name": "Rotterdam",
                "target_type": "destination",
                "target_lat": lat,
                "target_lon": lon,
            }
        ]
    )


def _cells_query(cells):
    def q(sql, params=None):
        return pd.DataFrame(cells, columns=["cell_lat", "cell_lon", "n"])

    return q


def _track(fixes):
    """Collector-shaped fixes: (hours from NOW - 48 h, lat, lon, sog)."""
    t0 = NOW - timedelta(hours=48)
    return pd.DataFrame(
        [
            {
                "mmsi": 111,
                "snapshot_ts": t0 + timedelta(hours=h),
                "lat": la,
                "lon": lo,
                "sog": s,
                "segment": "tanker",
                "draught": 10.0,
            }
            for h, la, lo, s in fixes
        ]
    )


def _ais(track):
    def q(sql, params=None):
        lo, hi = params
        return track[(track.snapshot_ts >= lo) & (track.snapshot_ts < hi)].copy()

    return q


def _calls(issued=NOW - timedelta(hours=40)):
    return pd.DataFrame([{"mmsi": 111, "target_id": "dest:NLRTM", "issued_at": issued}])


def _moored(start, hours, lat=PORT[0], lon=PORT[1]):
    """A fix every 30 min, each position slightly different so it reads as heard."""
    return [(start + i / 2, lat + i * 1e-4, lon, 0.2) for i in range(hours * 2 + 1)]


def test_stopped_vessels_near_counts_only_cells_inside_the_ring():
    cells = pd.DataFrame(
        {"cell_lat": [51.95, 53.05], "cell_lon": [4.05, 4.05], "n": [12, 40]},
    )
    assert D.stopped_vessels_near(cells, PORT[0], PORT[1], 15.0) == 12


def test_stopped_vessels_near_empty_grid_is_zero():
    empty = pd.DataFrame(columns=["cell_lat", "cell_lon", "n"])
    assert D.stopped_vessels_near(empty, PORT[0], PORT[1], 15.0) == 0


@pytest.mark.parametrize(
    ("n", "expected"), [(D.MIN_STOPPED_VESSELS, True), (D.MIN_STOPPED_VESSELS - 1, False)]
)
def test_refresh_targets_applies_the_stopped_vessel_floor(conn, n, expected):
    D.refresh_targets(conn, _preds(), _cells_query([(51.95, 4.05, n)]), NOW)
    assert ("dest:NLRTM" in D.observed_target_ids(conn)) is expected


def test_refresh_targets_rejudges_a_target_no_longer_served(conn):
    D.refresh_targets(conn, _preds(), _cells_query([(51.95, 4.05, 50)]), NOW)
    D.refresh_targets(conn, pd.DataFrame(), _cells_query([]), NOW)
    assert D.observed_target_ids(conn) == set()


def test_mine_open_calls_records_a_stop_of_two_hours(conn):
    D.refresh_targets(conn, _preds(), _cells_query([(51.95, 4.05, 50)]), NOW)
    approach = [(h, 52.1, 3.9, 11.0) for h in (8.0, 8.5)] + [(9.0, 51.95, 4.05, 6.0)]
    n = D.mine_open_calls(conn, _ais(_track(approach + _moored(10.0, 3))), _calls(), NOW)
    assert n == 1
    ts = conn.execute("SELECT arrival_ts FROM eta_destination_arrivals").fetchone()[0]
    assert ts == NOW - timedelta(hours=38)


def test_mine_open_calls_ignores_a_vessel_passing_through(conn):
    D.refresh_targets(conn, _preds(), _cells_query([(51.95, 4.05, 50)]), NOW)
    passing = [(h / 2, PORT[0], PORT[1] + h * 0.01, 12.0) for h in range(20)]
    assert D.mine_open_calls(conn, _ais(_track(passing)), _calls(), NOW) == 0


def test_mine_open_calls_ignores_a_stop_under_two_hours(conn):
    D.refresh_targets(conn, _preds(), _cells_query([(51.95, 4.05, 50)]), NOW)
    brief = [(10.0 + i / 2, PORT[0] + i * 1e-4, PORT[1], 0.2) for i in range(3)]
    assert D.mine_open_calls(conn, _ais(_track(brief)), _calls(), NOW) == 0


def test_mine_open_calls_ignores_an_unknown_target(conn):
    calls = pd.DataFrame([{"mmsi": 111, "target_id": "dest:XXXXX", "issued_at": NOW}])
    assert D.mine_open_calls(conn, _ais(_track(_moored(10.0, 3))), calls, NOW) == 0


def test_mine_open_calls_rerun_leaves_no_duplicate(conn):
    D.refresh_targets(conn, _preds(), _cells_query([(51.95, 4.05, 50)]), NOW)
    track = _track([(h, 52.1, 3.9, 11.0) for h in (8.0, 8.5)] + _moored(10.0, 3))
    D.mine_open_calls(conn, _ais(track), _calls(), NOW)
    D.mine_open_calls(conn, _ais(track), _calls(), NOW)
    assert conn.execute("SELECT count(*) FROM eta_destination_arrivals").fetchone()[0] == 1


@pytest.mark.parametrize(
    ("target_type", "kind"),
    [
        ("destination", "reported_destination"),
        ("port", "candidate"),
        ("chokepoint", "passage"),
        (None, "unknown"),
    ],
)
def test_call_kind_of(target_type, kind):
    assert call_kind_of(target_type) == kind


def _ledger_pred(target_id="dest:NLRTM", target_type="destination"):
    return pd.DataFrame(
        [
            {
                "mmsi": 111,
                "target_id": target_id,
                "target_type": target_type,
                "as_of": NOW,
                "eta_p50_h": 10.0,
                "eta_low_h": 8.0,
                "eta_high_h": 14.0,
                "eta_naive_h": 11.0,
                "method": "physics",
                "route_dist_nm": 100.0,
                "gc_dist_nm": 90.0,
            }
        ]
    )


def _ledger_conn(conn):
    conn.execute(
        "CREATE TABLE eta_targets (target_id VARCHAR); CREATE TABLE eta_arrivals "
        "(mmsi BIGINT, target_id VARCHAR, arrival_ts TIMESTAMP)"
    )
    return conn


def test_log_issued_etas_logs_an_observed_destination_with_its_kind(conn):
    _ledger_conn(conn)
    D.refresh_targets(conn, _preds(), _cells_query([(51.95, 4.05, 50)]), NOW)
    seen = []
    Ledger.log_issued_etas(conn, _ledger_pred(), log_forecasts=lambda r: seen.extend(r) or len(r))
    assert [r["prediction"]["call_kind"] for r in seen] == ["reported_destination"]


def test_log_issued_etas_skips_an_unobserved_destination(conn):
    _ledger_conn(conn)
    D.refresh_targets(conn, _preds(), _cells_query([(51.95, 4.05, 3)]), NOW)
    seen = []
    Ledger.log_issued_etas(conn, _ledger_pred(), log_forecasts=lambda r: seen.extend(r) or len(r))
    assert seen == []


class _Ledger:
    def __init__(self, pending):
        self._pending, self.updates = pending, []

    def pending(self, project, models):
        return self._pending

    def record_outcomes(self, updates):
        self.updates.extend(updates)


def test_run_scoring_scores_a_reported_destination_from_its_own_arrivals(conn):
    _ledger_conn(conn)
    D.refresh_targets(conn, _preds(), _cells_query([(51.95, 4.05, 50)]), NOW)
    issued = pd.Timestamp(NOW - timedelta(hours=40), tz="UTC")
    pend = pd.DataFrame(
        [
            {
                "ledger_id": 9,
                "issued_at": issued,
                "subject": "111",
                "target": "dest:NLRTM",
                "target_observable_after": issued + pd.Timedelta(minutes=5),
                "prediction": {
                    "p50_h": 2.0,
                    "low_h": 1.0,
                    "high_h": 3.0,
                    "expires_after_h": 26.0,
                    "target_type": "destination",
                },
            }
        ]
    )
    track = _track([(h, 52.1, 3.9, 11.0) for h in (8.0, 8.5)] + _moored(10.0, 3))
    ledger = _Ledger(pend)

    def ais(sql, params=None):
        if "max(snapshot_ts)" in sql:
            return pd.DataFrame({"hi": [NOW]})
        if "max(pos_ts)" in sql:
            return pd.DataFrame({"mmsi": [111], "heard_ts": [NOW]})
        return _ais(track)(sql, params)

    out = Ledger.run_scoring_in_conn(conn, ais, now=NOW, ledger=ledger)
    assert out["scored"] == 1
    assert ledger.updates[0]["outcome"]["actual_h"] == pytest.approx(2.0)
