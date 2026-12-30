"""ETA serving when the AIS feed is down: keep the last ETAs, reissue when it returns.

Also the one-hour signal rule replayed on past calls (`analytics.eta_ledger_heard`).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import duckdb
import pandas as pd
import pytest
from analytics import build, eta_serving
from analytics.destination_serving import DEST_PREDICTIONS_SCHEMA
from analytics.eta_ledger_heard import heard_call_ids

_NOW = datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def _ais(rows):
    """An ais_query over ais_snapshots rows of (snapshot_ts, mmsi, pos_ts)."""
    mem = duckdb.connect(":memory:")
    mem.execute("CREATE TABLE ais_snapshots (snapshot_ts TIMESTAMP, mmsi BIGINT, pos_ts TIMESTAMP)")
    if rows:
        mem.executemany("INSERT INTO ais_snapshots VALUES (?,?,?)", rows)
    return lambda sql, params=None: mem.execute(sql, params or []).df()


def _min(n: float) -> datetime:
    return _NOW - timedelta(minutes=n)


# ---------------------------------------------------------------------------
# is the feed live
# ---------------------------------------------------------------------------


def test_feed_is_live_counts_vessels_not_rows(monkeypatch):
    monkeypatch.setattr(eta_serving, "FEED_MIN_HEARD", 2)
    one_vessel = [(_min(m), 1, _min(m)) for m in (5, 15, 25)]
    assert eta_serving.feed_is_live(_ais(one_vessel), _NOW) is False
    assert eta_serving.feed_is_live(_ais([*one_vessel, (_min(5), 2, _min(6))]), _NOW) is True


def test_feed_is_live_ignores_restamped_old_positions(monkeypatch):
    # The collector re-stamps silent vessels at each write: a fresh snapshot, an old position.
    monkeypatch.setattr(eta_serving, "FEED_MIN_HEARD", 1)
    assert eta_serving.feed_is_live(_ais([(_min(5), 1, _min(61))]), _NOW) is False


def test_feed_is_live_false_on_an_empty_store():
    assert eta_serving.feed_is_live(_ais([]), _NOW) is False


# ---------------------------------------------------------------------------
# deferral and catch-up
# ---------------------------------------------------------------------------


@pytest.fixture
def conn():
    """An analytics DB with a 20 h old and a 60 h old prediction in both serving tables."""
    c = duckdb.connect(":memory:")
    c.execute("CREATE TABLE meta_watermark (key VARCHAR PRIMARY KEY, ts TIMESTAMP)")
    c.execute("INSERT INTO meta_watermark VALUES ('snapshots', ?)", [_NOW])
    c.execute(eta_serving.ETA_PREDICTIONS_SCHEMA)
    c.execute(DEST_PREDICTIONS_SCHEMA)
    for mmsi, age in ((1, 20), (2, 60)):
        at = _NOW - timedelta(hours=age)
        c.execute(
            "INSERT INTO eta_predictions (mmsi, target_id, as_of) VALUES (?, 'cp:suez', ?)",
            [mmsi, at],
        )
        c.execute(
            "INSERT INTO destination_predictions (mmsi, rank, target_id, as_of) "
            "VALUES (?, 1, 'cp:suez', ?)",
            [mmsi, at],
        )
    yield c
    c.close()


@pytest.fixture
def stages(monkeypatch):
    """Record which serving stages run, with the feed state under the test's control."""
    ran: list[str] = []
    state = {"live": False, "fail": False}

    def eta(conn, q, refresh=False):
        if state["fail"]:
            raise RuntimeError("scorer exploded")
        ran.append("refresh" if refresh else "eta")

    monkeypatch.setattr(eta_serving, "feed_is_live", lambda q: state["live"])
    monkeypatch.setattr(eta_serving, "run_in_conn", eta)
    monkeypatch.setattr(
        "analytics.destination_serving.run_in_conn", lambda conn, q: ran.append("dest")
    )
    return ran, state


def _mmsis(conn, table):
    return [r[0] for r in conn.execute(f"SELECT mmsi FROM {table} ORDER BY mmsi").fetchall()]


def test_silent_feed_keeps_recent_predictions_and_marks_the_deferral(conn, stages):
    ran, _ = stages
    build._run_serving_stages(conn)
    assert ran == []
    assert _mmsis(conn, "eta_predictions") == [1]  # 20 h old kept, 60 h old dropped
    assert _mmsis(conn, "destination_predictions") == [1]
    assert build._serving_deferred(conn)


def test_feed_back_runs_both_stages_and_clears_the_marker(conn, stages):
    ran, state = stages
    build._run_serving_stages(conn)
    build._run_serving_stages(conn)  # still silent: the marker survives a second look
    assert ran == [] and build._serving_deferred(conn)
    state["live"] = True
    build._run_serving_stages(conn)
    assert ran == ["eta", "dest"]
    assert not build._serving_deferred(conn)
    # The snapshot watermark shares the table and must not be touched.
    assert build._get_watermark(conn) == _NOW


def test_failed_scorer_keeps_the_marker_for_the_next_pass(conn, stages):
    _, state = stages
    build._run_serving_stages(conn)
    state.update(live=True, fail=True)
    build._run_serving_stages(conn)
    assert build._serving_deferred(conn)


@pytest.fixture
def live_db(tmp_path, monkeypatch):
    """An on-disk live analytics DB; returns (path, set_marker)."""
    live = tmp_path / "an.duckdb"
    monkeypatch.setattr(build, "ANALYTICS_DB", live)
    monkeypatch.setattr(build, "_ANALYTICS_NEW", tmp_path / "an.new.duckdb")
    c = duckdb.connect(str(live))
    c.execute("CREATE TABLE meta_watermark (key VARCHAR PRIMARY KEY, ts TIMESTAMP)")
    c.close()

    def set_marker():
        c = duckdb.connect(str(live))
        c.execute("INSERT INTO meta_watermark VALUES (?, ?)", [build._SERVING_DEFERRED_KEY, _NOW])
        c.close()

    return live, set_marker


def _marked(live) -> bool:
    c = duckdb.connect(str(live), read_only=True)
    try:
        return build._serving_deferred(c)
    finally:
        c.close()


def test_hourly_serving_refreshes_without_logging_on_an_ordinary_hour(live_db, stages):
    ran, state = stages
    state["live"] = True
    assert build.run_hourly_serving() is True
    assert ran == ["refresh", "dest"]


def test_hourly_serving_leaves_everything_alone_while_the_feed_is_down(
    live_db, stages, monkeypatch
):
    live, set_marker = live_db
    set_marker()
    monkeypatch.setattr(build, "_open_analytics_scratch", lambda: pytest.fail("copied the DB"))
    assert build.run_hourly_serving() is False
    assert stages[0] == [] and _marked(live)


def test_hourly_serving_issues_deferred_etas_once_then_refreshes(live_db, stages):
    live, set_marker = live_db
    set_marker()
    ran, state = stages
    state["live"] = True
    assert build.run_hourly_serving() is True
    assert ran == ["eta", "dest"] and not _marked(live)
    assert build.run_hourly_serving() is True
    assert ran == ["eta", "dest", "refresh", "dest"]


def test_hourly_serving_failed_scorer_leaves_the_live_database_untouched(live_db, stages):
    live, _ = live_db
    stages[1].update(live=True, fail=True)
    before = live.read_bytes()
    assert build.run_hourly_serving() is False
    assert live.read_bytes() == before
    assert not build._ANALYTICS_NEW.exists()


def test_hourly_serving_without_a_database(live_db, stages):
    live_db[0].unlink()
    stages[1]["live"] = True
    assert build.run_hourly_serving() is False
    assert stages[0] == []


# ---------------------------------------------------------------------------
# the rule replayed on past calls
# ---------------------------------------------------------------------------


def test_heard_call_ids_uses_only_what_was_known_at_issue():
    issued = pd.Timestamp(_NOW, tz="UTC") - pd.Timedelta(hours=10)
    at = issued.tz_localize(None).to_pydatetime()

    def ago(minutes):
        return at - timedelta(minutes=minutes)

    q = _ais(
        [
            (ago(5), 1, ago(7)),  # heard just before issue
            (ago(5), 2, ago(90)),  # listed, but silent for 90 min
            (ago(-10), 3, ago(-9)),  # first heard after issue
        ]
    )
    calls = pd.DataFrame(
        {"ledger_id": [30, 10, 20], "issued_at": [issued] * 3, "subject": ["1", "2", "3"]}
    )
    assert heard_call_ids(calls, q) == [30]
