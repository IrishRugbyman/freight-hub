"""Nightly ETA labels and samples resume where they stopped; the tables must not change.

Until 2026-12-17 stages 7b and 7c re-read the whole AIS history every night (about 50
minutes, growing with every day recorded). They now carry on from a saved state. The
reference is the full build from an empty database, over the same fixes: after every
simulated night, the two must hold the same rows.

The world is random but seeded, and built around what could break a resume: ships that stay
in the ring for many days (approaches open over several nights), stops that straddle a
midnight, silences either side of 24 h, frozen positions, missing speeds and draughts, and
ships that are seen deeper later, which flips the laden flag of old arrivals.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
import pytest
from analytics import eta_backtest as bt
from analytics import eta_canal_queue as cq
from analytics import eta_labels as el
from analytics import eta_samples as es

from quant_lib.freight.eta import set_measured_staging

T0 = datetime(2026, 6, 1)
NIGHTS = [T0 + timedelta(days=d, hours=3, minutes=20) for d in (2, 3, 4, 7, 8, 13)]
TARGETS = [
    {
        "target_id": "test:port",
        "target_type": "port",
        "name": "port",
        "lat": 0.0,
        "lon": 0.0,
        "reach_nm": 15.0,
        "is_canal": False,
        "requires_stop": True,
    },
    {
        "target_id": "test:canal",
        "target_type": "chokepoint",
        "name": "canal",
        "lat": 0.0,
        "lon": 0.6,
        "reach_nm": 30.0,
        "is_canal": True,
    },
]
COLS = ["snapshot_ts", "mmsi", "lat", "lon", "sog", "segment", "draught"]


def _world(seed: int = 7) -> pd.DataFrame:
    """Forty ships drifting in and out of both rings for 13 days, one fix an hour."""
    rng = np.random.default_rng(seed)
    rows = []
    for mmsi in range(1, 41):
        home = rng.choice([0.0, 0.6])
        lon, depth = rng.uniform(-1, 1.6), rng.uniform(8, 14)
        stays = mmsi % 5 == 0  # laid up inside the ring from the first day to the last
        if stays:
            lon = home + 0.05
        moving, hour = True, int(rng.integers(0, 48))
        while hour < 13 * 24:
            if rng.random() < 0.03:  # silence, some just under and some over 24 h
                hour += int(rng.integers(20, 30))
            if rng.random() < 0.1:
                moving = not moving
            if moving and not stays:
                lon += rng.normal(0.25 * np.sign(home - lon), 0.2)
            if rng.random() < 0.01:
                depth += 4.0  # seen deeper: earlier arrivals may turn out to be in ballast
            jitter = 0.0 if rng.random() < 0.3 else rng.normal(0, 0.001)  # sometimes frozen
            sog = rng.uniform(5, 14) if moving and not stays else rng.uniform(0, 0.9)
            rows.append(
                (
                    T0 + timedelta(hours=hour),
                    mmsi,
                    0.02,
                    lon + jitter,
                    None if rng.random() < 0.05 else sog,
                    "VLCC" if mmsi % 3 else None,
                    None if rng.random() < 0.1 else depth,
                )
            )
            hour += 1
    return pd.DataFrame(rows, columns=COLS).astype({"sog": float, "draught": float})


@pytest.fixture(scope="module")
def ais(tmp_path_factory):
    conn = duckdb.connect(str(tmp_path_factory.mktemp("ais") / "ais.duckdb"))
    world = _world()  # noqa: F841 - read by name in the SQL below
    conn.execute("CREATE TABLE fixes AS SELECT * FROM world")
    yield conn
    conn.close()


@pytest.fixture(autouse=True)
def _staging(monkeypatch):
    monkeypatch.setattr(cq, "_MIN_TRANSITS", 1)
    monkeypatch.setattr(cq, "_MIN_INBAND_FIXES", 1)
    set_measured_staging({})
    yield
    set_measured_staging({})


def _as_of(ais, night: datetime, calls: list | None = None):
    """The query helper as the job would have had it that night: later fixes do not exist."""

    def q(sql, params=None):
        if calls is not None:
            calls.append((sql, params))
        view = f"(SELECT * FROM fixes WHERE snapshot_ts < TIMESTAMP '{night}') AS ais_snapshots"
        return ais.execute(sql.replace("FROM ais_snapshots", f"FROM {view}"), params or []).df()

    return q


def _db(path):
    conn = duckdb.connect(str(path))
    conn.execute(el.ETA_SCHEMA)
    for t in TARGETS:
        conn.execute(
            "INSERT INTO eta_targets VALUES (?,?,?,?,?,?,?)",
            [t[k] for k in ("target_id", "target_type", "name", "lat", "lon", "reach_nm")]
            + [t["is_canal"]],
        )
    return conn


def _arrivals(conn) -> pd.DataFrame:
    return conn.execute("SELECT * FROM eta_arrivals ORDER BY target_id, mmsi, arrival_ts").df()


def _samples(conn) -> pd.DataFrame:
    return conn.execute(
        "SELECT * FROM eta_samples ORDER BY target_id, mmsi, arrival_ts, obs_ts"
    ).df()


def _fresh(tmp_path, ais, night, samples: bool = False):
    """Both tables built from nothing, as of ``night``."""
    path = tmp_path / f"fresh_{night:%d}_{samples}.duckdb"
    path.unlink(missing_ok=True)
    conn = _db(path)
    el.mine_arrivals(conn, _as_of(ais, night), targets=TARGETS)
    out = _arrivals(conn)
    if samples:
        set_measured_staging({})
        es._stream_samples(conn, _as_of(ais, night))
        out = _samples(conn)
    conn.close()
    return out


def test_arrivals_mined_night_by_night_equal_a_full_mine(tmp_path, ais):
    conn = _db(tmp_path / "nightly.duckdb")
    for night in NIGHTS:
        el.mine_arrivals(conn, _as_of(ais, night), targets=TARGETS)
        pd.testing.assert_frame_equal(_arrivals(conn), _fresh(tmp_path, ais, night))


def test_the_world_exercises_what_could_break_a_resume(tmp_path, ais):
    first, last = (_fresh(tmp_path, ais, n) for n in (NIGHTS[2], NIGHTS[-1]))
    assert last.target_id.nunique() == 2 and len(last) > 60
    key = ["target_id", "mmsi", "approach_start_ts"]
    both = first.merge(last, on=key, suffixes=("", "_later"))
    assert (both.arrival_ts != both.arrival_ts_later).any(), "no open approach moved its arrival"
    same = both[both.arrival_ts == both.arrival_ts_later].dropna(subset=["laden", "laden_later"])
    assert (same.laden != same.laden_later).any(), "no old arrival changed its laden flag"
    last_fix = pd.Timestamp(NIGHTS[-1])
    assert (last_fix - last.approach_start_ts > pd.Timedelta(days=10)).any(), "no long stay"


def test_a_resumed_night_reads_only_the_days_it_has_not_seen(tmp_path, ais):
    conn = _db(tmp_path / "a.duckdb")
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[3]), targets=TARGETS)
    calls: list = []
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[4], calls), targets=TARGETS)
    reads = [p[4] for sql, p in calls if "asin" in sql]  # lower time bound of each ring read
    assert reads and min(reads) == NIGHTS[3].replace(hour=0, minute=0)


def test_running_twice_the_same_night_changes_nothing(tmp_path, ais):
    conn = _db(tmp_path / "a.duckdb")
    q = _as_of(ais, NIGHTS[3])
    el.mine_arrivals(conn, q, targets=TARGETS)
    once = _arrivals(conn)
    el.mine_arrivals(conn, q, targets=TARGETS)
    pd.testing.assert_frame_equal(_arrivals(conn), once)


def _mined_in_full(conn, ais, night) -> bool:
    calls: list = []
    el.mine_arrivals(conn, _as_of(ais, night, calls), targets=TARGETS)
    return min(p[4] for sql, p in calls if "asin" in sql) < T0 + timedelta(days=2)


def test_changed_rules_force_a_full_mine_and_equal_one(tmp_path, ais, monkeypatch):
    conn = _db(tmp_path / "a.duckdb")
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[3]), targets=TARGETS)
    monkeypatch.setattr(el, "_PORT_MIN_DWELL_H", 6.0)
    assert _mined_in_full(conn, ais, NIGHTS[4])
    pd.testing.assert_frame_equal(_arrivals(conn), _fresh(tmp_path, ais, NIGHTS[4]))


def test_the_full_switch_ignores_the_saved_state(tmp_path, ais):
    conn = _db(tmp_path / "a.duckdb")
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[3]), targets=TARGETS)
    calls: list = []
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[4], calls), targets=TARGETS, full=True)
    assert min(p[4] for sql, p in calls if "asin" in sql) < T0 + timedelta(days=2)
    pd.testing.assert_frame_equal(_arrivals(conn), _fresh(tmp_path, ais, NIGHTS[4]))


def test_the_job_passes_the_full_switch_to_both_stages(monkeypatch):
    from analytics import build

    seen = {}
    monkeypatch.setattr(el, "run_in_conn", lambda c, q, full=False: seen.update(labels=full))
    monkeypatch.setattr(es, "run_in_conn", lambda c, q, full=False: seen.update(samples=full))
    conn = duckdb.connect()  # the later stages find no tables there and are skipped
    for full in (True, False):
        build._run_derived_stages(conn, full)
        assert seen == {"labels": full, "samples": full}


def test_rewritten_history_forces_a_full_mine(tmp_path, ais):
    conn = _db(tmp_path / "a.duckdb")
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[3]), targets=TARGETS)
    conn.execute("UPDATE eta_mine_state SET history_rows = history_rows - 1")
    assert _mined_in_full(conn, ais, NIGHTS[4])


def test_an_unreadable_store_raises_and_keeps_what_was_mined(tmp_path, ais):
    conn = _db(tmp_path / "a.duckdb")
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[3]), targets=TARGETS)
    before = _arrivals(conn)
    good, n = _as_of(ais, NIGHTS[4]), 0

    def locked_midway(sql, params=None):
        nonlocal n
        n += "asin" in sql
        return pd.DataFrame() if n == 2 else good(sql, params)  # the second target's read

    with pytest.raises(el.AisUnreadableError):
        el.mine_arrivals(conn, locked_midway, targets=TARGETS)
    port = before.target_id == "test:canal"  # the target that failed keeps its rows
    after = _arrivals(conn)
    pd.testing.assert_frame_equal(
        after[after.target_id == "test:canal"].reset_index(drop=True),
        before[port].reset_index(drop=True),
    )
    el.mine_arrivals(conn, good, targets=TARGETS)  # and the next night repairs it
    pd.testing.assert_frame_equal(_arrivals(conn), _fresh(tmp_path, ais, NIGHTS[4]))


def test_a_lost_state_is_noticed_by_the_comparison(tmp_path, ais, monkeypatch):
    # The equality above must be able to fail: resume without the open approaches.
    conn = _db(tmp_path / "a.duckdb")
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[2]), targets=TARGETS)
    monkeypatch.setattr(el._ArrivalMiner, "load", lambda self, state: None)
    monkeypatch.setattr(el, "_rules_id", lambda t: "same")
    conn.execute("UPDATE eta_mine_state SET rules = 'same'")
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[3]), targets=TARGETS)
    got = _arrivals(conn)
    monkeypatch.undo()
    with pytest.raises(AssertionError):
        pd.testing.assert_frame_equal(got, _fresh(tmp_path, ais, NIGHTS[3]))


# ---------------------------------------------------------------------------
# Samples
# ---------------------------------------------------------------------------


def test_samples_built_night_by_night_equal_a_full_build(tmp_path, ais):
    conn = _db(tmp_path / "nightly.duckdb")
    for night in NIGHTS:
        q = _as_of(ais, night)
        el.mine_arrivals(conn, q, targets=TARGETS)
        frame = es._stream_samples(conn, q)
        want = _fresh(tmp_path, ais, night, samples=True)
        pd.testing.assert_frame_equal(_samples(conn), want)
        assert len(frame) == len(want)
        assert frame.remaining_h.sum() == pytest.approx(want.remaining_h.sum())


def test_a_night_builds_only_new_or_changed_arrivals(tmp_path, ais, monkeypatch):
    conn = _db(tmp_path / "a.duckdb")
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[3]), targets=TARGETS)
    es._stream_samples(conn, _as_of(ais, NIGHTS[3]))
    before = _arrivals(conn)
    seen, build = [], bt.iter_sample_chunks

    def spy(c, q, arrivals):
        seen.append(arrivals)
        return build(c, q, arrivals)

    monkeypatch.setattr(es.bt, "iter_sample_chunks", spy)
    el.mine_arrivals(conn, _as_of(ais, NIGHTS[4]), targets=TARGETS)
    es._stream_samples(conn, _as_of(ais, NIGHTS[4]))
    key = ["mmsi", "target_id", "arrival_ts"]
    built = seen[0].merge(before[key], on=key, how="left", indicator=True)
    assert len(built) and (built._merge == "left_only").all()
    assert len(built) < len(_arrivals(conn)) / 2


def test_samples_without_a_record_are_rebuilt(tmp_path, ais):
    # A run that died between writing samples and recording them, or the pre-2026-12-17 table.
    conn = _db(tmp_path / "a.duckdb")
    q = _as_of(ais, NIGHTS[3])
    el.mine_arrivals(conn, q, targets=TARGETS)
    es._stream_samples(conn, q)
    want = _samples(conn)
    conn.execute("DELETE FROM eta_samples_built WHERE mmsi % 2 = 0")
    conn.execute("UPDATE eta_samples SET gc_dist_nm = -1 WHERE mmsi % 2 = 0")
    es._stream_samples(conn, q)
    pd.testing.assert_frame_equal(_samples(conn), want)


def test_changed_sample_rules_rebuild_every_sample(tmp_path, ais, monkeypatch):
    conn = _db(tmp_path / "a.duckdb")
    q = _as_of(ais, NIGHTS[3])
    el.mine_arrivals(conn, q, targets=TARGETS)
    es._stream_samples(conn, q)
    n = len(_samples(conn))
    monkeypatch.setattr(bt, "_SAMPLE_CADENCE_H", 4.0)
    es._stream_samples(conn, q)
    assert len(_samples(conn)) < n / 2
