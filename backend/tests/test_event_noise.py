"""Gap and loiter noise: what the detectors, the storage path, the cleanup and the API keep.

``ais_snapshots`` is the collector's in-memory vessel dict written every 10 minutes and never
pruned: a vessel that stops being heard is carried forward bit-identical until the collector
restarts and empties the dict. Before the fix ~99.5% of stored gaps were restart cohorts and a
loiter was stored once an hour per ongoing episode. Each test pins one rule and fails if that
rule is removed (see the comment on the behaviour it guards).
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from math import cos, radians

import duckdb
import pandas as pd
import pytest
from analytics import build, cleanup_noise
from analytics.detect import (
    CoverageIndex,
    _assess_gap,
    _gap_event,
    _Traces,
    ais_gap_events,
    chain_events,
    loitering_events,
    mark_fresh,
    merge_ongoing_events,
    merge_refired_gaps,
    reappeared_gap_updates,
)
from analytics.waiting_zones import at_known_waiting_area

T = datetime(2026, 6, 10, 12, 0, 0)  # "now" for every detector run below
_OPEN_SEA = (27.5, -91.0)  # us_gulf interior, far from any port or anchorage
_HOUSTON = (29.70, -94.97)  # us_gulf, Houston ship channel terminal (a known port target)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _verdicts(df: pd.DataFrame, as_of: datetime = T) -> dict[int, str]:
    """Per-vessel verdict of the gap rule, with the reason a vessel was rejected."""
    marked = mark_fresh(df)
    tr = _Traces(marked)
    index = CoverageIndex(marked)
    ns = int(pd.Timestamp(as_of).as_unit("ns").value)
    return {int(tr.mmsi[v]): _assess_gap(tr, v, ns, index)[1] for v in range(len(tr.mmsi))}


def _silent_vessel(fleet, mmsi=7001, **kw):
    """Heard 12 h heading east at 12 kn (last heard T-18h10m), then carried forward to T."""
    moving = fleet.moving(mmsi, T - timedelta(hours=30), 12, 26.0, 55.0, dlon=0.01, **kw)
    return fleet.carried_to(moving, T)


LAST_HEARD = T - timedelta(hours=30) + 71 * timedelta(minutes=10)
LAST_LON = 55.0 + 0.01 * 71
# where 6 h on the last leg (east, 12 kn) puts it
AHEAD_LON = LAST_LON + 12.0 * 6.0 / 60.0 / cos(radians(26.0))


def _crowds(fleet, here=True, ahead=True):
    parts = []
    if here:
        parts.append(fleet.crowd(8, LAST_HEARD, 19, 26.0, LAST_LON))
    if ahead:
        parts.append(fleet.crowd(8, LAST_HEARD, 19, 26.0, AHEAD_LON, first_mmsi=810_000_000))
    return parts


# ---------------------------------------------------------------------------
# gap: where would we expect to hear it
# ---------------------------------------------------------------------------


def test_gap_mid_coverage_silence_fires_from_the_last_heard_fix(fleet):
    """Others are heard around the vessel and ahead of it: its 18 h silence is a real gap.

    The event starts at the last *heard* fix, 18 h ago, although the collector kept writing
    the vessel's position until now. The old detector took the last row (10 minutes ago) as
    the last fix and saw no silence at all.
    """
    df = fleet.frame(_silent_vessel(fleet), *_crowds(fleet))
    (event,) = ais_gap_events(df, pd.Timestamp(T))
    assert event["mmsi"] == 7001
    assert event["start_ts"] == LAST_HEARD
    assert event["end_ts"] == event["start_ts"]  # open
    d = json.loads(event["details"])
    assert d["silence_hours"] == pytest.approx(18.2, abs=0.1)
    assert d["carried_hours"] == pytest.approx(18.2, abs=0.1)
    assert d["others_heard"] >= 5 and d["others_ahead"] >= 5


def test_gap_at_the_coverage_edge_is_not_a_gap(fleet):
    """Its old neighbourhood is alive but nobody is heard where it was heading: it sailed out.

    Drop the dead-reckoning check and this vessel fires, as 953 of the 1091 standing gaps in
    a real 48 h window did.
    """
    df = fleet.frame(_silent_vessel(fleet), *_crowds(fleet, ahead=False))
    assert ais_gap_events(df, pd.Timestamp(T)) == []
    assert _verdicts(df)[7001] == "left_coverage"


def test_gap_in_a_sparse_cell_is_not_a_gap(fleet):
    """Nobody else is heard anywhere near it: no evidence the receivers reach that spot."""
    df = fleet.frame(_silent_vessel(fleet))
    assert ais_gap_events(df, pd.Timestamp(T)) == []
    assert _verdicts(df)[7001] == "sparse_coverage"


def test_gap_of_a_marginally_heard_vessel_is_not_a_gap(fleet):
    """Heard on one snapshot in four before it went quiet: it was already at the edge."""
    v = _silent_vessel(fleet, heard_every=4)
    df = fleet.frame(v, *_crowds(fleet))
    assert _verdicts(df)[7001] == "intermittent"
    assert ais_gap_events(df, pd.Timestamp(T)) == []


def test_collector_restart_cohort_is_not_forty_gaps(fleet):
    """40 vessels vanish in one snapshot, nobody else is heard afterwards: a feed event.

    This is the stored-data shape: thousands of gaps sharing one start_ts equal to a
    collector restart. Each vessel was heard until the restart, so each looked like a
    10-hour silence to the old rule.
    """
    restart = T - timedelta(hours=10)
    vessels = [
        fleet.moving(
            7100 + i,
            restart - timedelta(hours=10),
            10,
            26.0 + 0.01 * (i % 10),
            55.0 + 0.2 * (i // 10),
        )
        for i in range(40)
    ]
    df = fleet.frame(*vessels)
    assert ais_gap_events(df, pd.Timestamp(T)) == []
    assert set(_verdicts(df).values()) == {"sparse_coverage"}


def test_collector_restart_does_not_hide_a_real_silence_from_the_cohort(fleet):
    """The same restart, but the area keeps being heard: those silences are the vessels'."""
    restart = T - timedelta(hours=10)
    start = restart - timedelta(hours=10)
    vessels = [fleet.moving(7100 + i, start, 10, 26.0 + 0.01 * (i % 3), 55.0) for i in range(3)]
    watchers = [
        fleet.crowd(8, start, 20, 26.0, 55.0 + 0.01 * 59),
        fleet.crowd(8, start, 20, 26.0, 55.0 + 0.01 * 59 + 1.335, first_mmsi=810_000_000),
    ]
    got = {e["mmsi"] for e in ais_gap_events(fleet.frame(*vessels, *watchers), pd.Timestamp(T))}
    assert got == {7100, 7101, 7102}


# ---------------------------------------------------------------------------
# gap: repeated silences merge, reappearance needs a fresh fix
# ---------------------------------------------------------------------------


def _stored_gap(event_id, start, end, lat=26.0, lon=55.7, mmsi=7001, details=None):
    return {
        "event_id": event_id,
        "mmsi": mmsi,
        "start_ts": start,
        "end_ts": end,
        "lat": lat,
        "lon": lon,
        "details": json.dumps(details if details is not None else {"silence_hours": 10.0}),
    }


def _new_gap(start, lat=26.05, lon=55.75, mmsi=7001):
    return _gap_event(
        {
            "mmsi": mmsi,
            "start_ts": start,
            "lat": lat,
            "lon": lon,
            "region": "hormuz",
            "kind": "tanker",
            "segment": "Aframax",
            "details": {"silence_hours": 7.0, "others_heard": 9},
        }
    )


def test_a_vessel_quiet_again_in_the_same_place_reopens_the_earlier_gap():
    """Heard for 8 h, quiet again 0.1 deg from where it was lost: one event, not two."""
    prior = pd.DataFrame(
        [_stored_gap("P", T - timedelta(hours=40), T - timedelta(hours=20))]
    )  # reappeared 20 h before now
    to_insert, reopened = merge_refired_gaps([_new_gap(T - timedelta(hours=12))], prior)
    assert to_insert == []
    (r,) = reopened
    assert r["event_id"] == "P"
    assert r["end_ts"] == T - timedelta(hours=40)  # open again: end_ts == start_ts
    d = json.loads(r["details"])
    assert d["interruptions"] == 1
    assert d["silent_since"] == (T - timedelta(hours=12)).isoformat()


def test_a_quiet_spell_two_degrees_away_is_a_new_gap():
    prior = pd.DataFrame([_stored_gap("P", T - timedelta(hours=40), T - timedelta(hours=20))])
    ev = _new_gap(T - timedelta(hours=12), lat=28.0)
    assert merge_refired_gaps([ev], prior) == ([ev], [])


def test_a_quiet_spell_after_more_than_a_day_of_being_heard_is_a_new_gap():
    prior = pd.DataFrame([_stored_gap("P", T - timedelta(hours=100), T - timedelta(hours=60))])
    ev = _new_gap(T - timedelta(hours=12))
    assert merge_refired_gaps([ev], prior) == ([ev], [])


def test_gap_then_sts_then_gap_stays_two_gaps_for_the_dark_voyage_rule():
    """Folding the second silence into the first would hide the gap -> STS -> gap pattern."""
    prior = pd.DataFrame([_stored_gap("P", T - timedelta(hours=40), T - timedelta(hours=20))])
    ev = _new_gap(T - timedelta(hours=12))
    sts = pd.DataFrame({"mmsi": [7001], "mmsi2": [7002], "start_ts": [T - timedelta(hours=16)]})
    assert merge_refired_gaps([ev], prior, covert=sts) == ([ev], [])
    assert merge_refired_gaps([ev], prior)[0] == []  # without the STS it would have merged


def test_a_silence_already_folded_in_is_not_counted_again_on_the_next_pass():
    """The folded silence has no row of its own, so every later pass re-detects it as new."""
    prior = pd.DataFrame([_stored_gap("P", T - timedelta(hours=40), T - timedelta(hours=20))])
    ev = _new_gap(T - timedelta(hours=12))
    (first,) = merge_refired_gaps([ev], prior)[1]
    stored = pd.DataFrame(
        [
            _stored_gap(
                "P", T - timedelta(hours=40), first["end_ts"], details=json.loads(first["details"])
            )
        ]
    )
    later = _new_gap(T - timedelta(hours=12))  # same silence, a day on
    to_insert, (again,) = merge_refired_gaps([later], stored)
    assert to_insert == []
    assert json.loads(again["details"])["interruptions"] == 1


def test_the_same_silence_seen_on_the_next_pass_is_a_plain_refresh():
    ev = _new_gap(T - timedelta(hours=12))
    prior = pd.DataFrame([_stored_gap(ev["event_id"], ev["start_ts"], ev["start_ts"])])
    to_insert, reopened = merge_refired_gaps([ev], prior)
    assert to_insert == [ev] and reopened == []


def test_carried_forward_rows_do_not_close_a_gap_but_a_fresh_fix_does():
    """Closing on 'any row after the gap start' would close every gap on the next pass."""
    start = T - timedelta(hours=20)
    gap = pd.DataFrame([_stored_gap("G", start, start, details={"silence_hours": 20.0})]).assign(
        mmsi=7001
    )
    frozen = pd.DataFrame(
        {
            "mmsi": 7001,
            "snapshot_ts": [start + timedelta(minutes=10 * i) for i in range(1, 30)],
            "lat": 26.0,
            "lon": 55.7,
        }
    )
    assert reappeared_gap_updates(gap, frozen) == []
    back = pd.concat(
        [
            frozen,
            pd.DataFrame(
                {
                    "mmsi": [7001],
                    "snapshot_ts": [T - timedelta(hours=2)],
                    "lat": [26.2],
                    "lon": [56.9],
                }
            ),
        ]
    )
    (u,) = reappeared_gap_updates(gap, back)
    assert u["event_id"] == "G"
    assert u["end_ts"] == T - timedelta(hours=2)
    assert json.loads(u["details"])["reappeared_lon"] == 56.9


def test_a_reopened_gap_closes_on_the_fix_after_the_new_silence_began():
    """A fresh fix from before ``silent_since`` belongs to the earlier spell."""
    start = T - timedelta(hours=40)
    gap = pd.DataFrame(
        [
            _stored_gap(
                "G", start, start, details={"silent_since": (T - timedelta(hours=12)).isoformat()}
            )
        ]
    )
    snaps = pd.DataFrame(
        {
            "mmsi": 7001,
            "snapshot_ts": [T - timedelta(hours=30), T - timedelta(hours=3)],
            "lat": [26.3, 26.4],
            "lon": [56.1, 56.2],
        }
    )
    (u,) = reappeared_gap_updates(gap, snaps)
    assert u["end_ts"] == T - timedelta(hours=3)


# ---------------------------------------------------------------------------
# loiter: waiting is not loitering
# ---------------------------------------------------------------------------


def _drifter(fleet, lat, lon, hours=14, **kw):
    return fleet.moving(
        7200,
        T - timedelta(hours=hours),
        hours,
        lat,
        lon,
        dlat=0.001,
        dlon=0.0,
        sog=0.3,
        region="us_gulf",
        **kw,
    )


def test_open_sea_drift_is_a_loiter_and_the_same_drift_at_a_port_is_not(fleet):
    """The reference points really are where the test says they are, then the behaviour."""
    assert not at_known_waiting_area(*_OPEN_SEA)[0]
    assert at_known_waiting_area(*_HOUSTON)[0]
    (sea,) = loitering_events(_drifter(fleet, *_OPEN_SEA))
    assert json.loads(sea["details"])["positions"] >= 3
    assert loitering_events(_drifter(fleet, *_HOUSTON)) == []


def test_waiting_area_reaches_past_the_arrival_radius_but_not_far():
    lat, lon = _HOUSTON
    assert at_known_waiting_area(lat + 0.3, lon)[0]  # 18 nm north: queueing for the channel
    assert not at_known_waiting_area(lat + 1.5, lon)[0]  # 90 nm north


def test_a_vessel_declaring_itself_moored_or_at_anchor_is_waiting_not_loitering(fleet):
    assert len(loitering_events(_drifter(fleet, *_OPEN_SEA, nav_status=0))) == 1
    assert loitering_events(_drifter(fleet, *_OPEN_SEA, nav_status=5)) == []
    assert loitering_events(_drifter(fleet, *_OPEN_SEA, nav_status=1)) == []


def test_a_vessel_the_collector_stopped_hearing_is_not_a_loiter(fleet):
    """One position repeated for 14 h is the carry-forward, not a vessel adrift."""
    frozen = fleet.moving(
        7200,
        T - timedelta(hours=14),
        14,
        *_OPEN_SEA,
        dlat=0.001,
        dlon=0.0,
        sog=0.3,
        region="us_gulf",
        heard_every=84,
    )
    assert frozen["lat"].nunique() == 1
    assert loitering_events(frozen) == []


# ---------------------------------------------------------------------------
# loiter: one ongoing episode is one event
# ---------------------------------------------------------------------------


def _loiter(event_id, start_h, end_h, lat=27.5, lon=-91.0, mmsi=7200):
    return {
        "event_id": event_id,
        "type": "loiter",
        "mmsi": mmsi,
        "mmsi2": None,
        "start_ts": T + timedelta(hours=start_h),
        "end_ts": T + timedelta(hours=end_h),
        "lat": lat,
        "lon": lon,
        "region": "us_gulf",
        "kind": "tanker",
        "segment": "Aframax",
        "details": json.dumps({"duration_hours": end_h - start_h, "mean_sog": 0.3, "fix_count": 5}),
    }


def test_hourly_redetections_of_one_episode_become_one_event():
    rows = [_loiter(f"r{h}", h, h + 48) for h in range(5)]
    upserts, deletes = merge_ongoing_events(rows)
    (merged,) = upserts
    assert merged["event_id"] == "r0"  # earliest id kept: storing it is an in-place replace
    assert merged["start_ts"] == T and merged["end_ts"] == T + timedelta(hours=52)
    assert json.loads(merged["details"])["duration_hours"] == 52.0
    assert deletes == {"r1", "r2", "r3", "r4"}


def test_other_vessels_later_episodes_and_distant_spots_stay_separate():
    rows = [
        _loiter("a", 0, 20),
        _loiter("b", 0, 20, mmsi=7201),  # other vessel
        _loiter("c", 23, 40),  # more than 2 h after a ended
        _loiter("d", 5, 30, lat=28.9),  # the same vessel 1.4 deg away
    ]
    chains = chain_events(rows)
    assert sorted(sorted(m["event_id"] for m in c) for c in chains) == [
        ["a"],
        ["b"],
        ["c"],
        ["d"],
    ]


def test_only_chains_with_a_new_row_are_rewritten_when_storing():
    stored = [_loiter("s1", 0, 30), _loiter("s2", 1, 31)]
    new = [_loiter("n1", 2, 32)]
    upserts, deletes = merge_ongoing_events(stored + new, new_ids={"n1"})
    assert [u["event_id"] for u in upserts] == ["s1"]
    assert "s2" in deletes and "s1" not in deletes
    upserts, deletes = merge_ongoing_events(stored, new_ids=set())
    assert upserts == [] and deletes == set()  # untouched until cleanup_noise runs


def _db():
    conn = duckdb.connect(":memory:")
    conn.execute(build._SCHEMA)
    return conn


def test_a_vessel_idling_for_days_leaves_one_stored_row_across_hourly_builds(fleet):
    """The batch job re-reads a sliding 48 h window: three passes, three clipped starts.

    Without the merge each pass stores a row under a new id (start_ts is the window's edge).
    """
    base = T - timedelta(hours=100)
    drift = fleet.moving(
        7200, base, 64, *_OPEN_SEA, dlat=0.0005, dlon=0.0, sog=0.3, region="us_gulf"
    )
    conn = _db()
    first_start = last_end = None
    for pass_h in (50, 56, 62):
        now = base + timedelta(hours=pass_h)
        window = drift[(drift.snapshot_ts > now - timedelta(hours=48)) & (drift.snapshot_ts <= now)]
        (ev,) = loitering_events(window)
        first_start = first_start or ev["start_ts"]
        last_end = ev["end_ts"]
        build._store_loiters(conn, [ev], now - timedelta(hours=48))
    rows = conn.execute("SELECT start_ts, end_ts, details FROM ais_events WHERE type='loiter'").df()
    assert len(rows) == 1
    assert rows.start_ts[0] == first_start and rows.end_ts[0] == last_end
    assert json.loads(rows.details[0])["merged"] == 3


def test_build_closes_a_gap_when_the_vessel_is_heard_even_with_no_new_gaps():
    """Closing used to run only when the pass detected a new gap."""
    conn = _db()
    start = T - timedelta(hours=20)
    build._insert_events(
        conn,
        [
            {
                **_new_gap(start, lat=26.0, lon=55.7),
                "details": json.dumps({"silence_hours": 20.0}),
            }
        ],
    )
    back = pd.DataFrame(
        {
            "mmsi": [7001],
            "snapshot_ts": [pd.Timestamp(T - timedelta(hours=1))],
            "lat": [26.4],
            "lon": [56.3],
        }
    )
    build._store_gaps(conn, back, [], T - timedelta(hours=48))
    (end,) = conn.execute("SELECT end_ts FROM ais_events WHERE type='gap'").fetchone()
    assert end == T - timedelta(hours=1)


# ---------------------------------------------------------------------------
# cleanup_noise: stored rows are re-judged by the same rules
# ---------------------------------------------------------------------------


def _ais_db(tmp_path, frame: pd.DataFrame):
    ais = duckdb.connect(str(tmp_path / "ais.duckdb"))
    ais.execute(
        "CREATE TABLE ais_snapshots (snapshot_ts TIMESTAMP, mmsi BIGINT, kind VARCHAR, "
        "segment VARCHAR, region VARCHAR, lat DOUBLE, lon DOUBLE, ship_type INTEGER, "
        "length_m DOUBLE, sog DOUBLE, nav_status INTEGER, draught DOUBLE, destination VARCHAR)"
    )
    f = frame.assign(ship_type=None, length_m=None)[
        [
            "snapshot_ts",
            "mmsi",
            "kind",
            "segment",
            "region",
            "lat",
            "lon",
            "ship_type",
            "length_m",
            "sog",
            "nav_status",
            "draught",
            "destination",
        ]
    ]
    ais.register("f", f)
    ais.execute("INSERT INTO ais_snapshots SELECT * FROM f")
    return ais


def test_cleanup_drops_stored_gaps_without_coverage_and_keeps_the_real_one(fleet, tmp_path):
    """A pre-fix row (start = the restart snapshot) is re-judged by the current rule."""
    restart = T - timedelta(hours=11)
    covered = fleet.moving(7001, T - timedelta(hours=30), 12, 26.0, 55.0, dlon=0.01)
    covered = fleet.carried_to(covered, restart)
    lonely = fleet.moving(7002, T - timedelta(hours=30), 12, 24.9, 58.0, dlon=0.0, dlat=0.0)
    lonely = lonely.assign(lat=lonely.lat + 0.01 * pd.Series(range(len(lonely))))
    lonely = fleet.carried_to(lonely, restart)
    frame = fleet.frame(covered, lonely, *_crowds(fleet))
    ais = _ais_db(tmp_path, frame)

    def stored(eid, mmsi, last):
        return {
            "event_id": eid,
            "mmsi": mmsi,
            "start_ts": last["snapshot_ts"].to_pydatetime(),
            "silence_hours": 11.0,
        }

    rows = [
        stored("cov", 7001, covered.iloc[-1]),
        stored("lonely", 7002, lonely.iloc[-1]),
        {"event_id": "nodata", "mmsi": 999, "start_ts": restart, "silence_hours": 11.0},
    ]
    events = pd.DataFrame(
        {
            "event_id": [r["event_id"] for r in rows],
            "mmsi": [r["mmsi"] for r in rows],
            "start_ts": [r["start_ts"] for r in rows],
            "details": [json.dumps({"silence_hours": r["silence_hours"]}) for r in rows],
        }
    )
    verdicts = cleanup_noise.judge_gaps(events, ais)
    assert verdicts["cov"] == "gap"
    assert verdicts["lonely"] == "sparse_coverage"
    assert "nodata" not in verdicts  # no snapshots: no evidence, never deleted
    assert cleanup_noise.noisy_gap_ids(events, ais) == {"lonely"}


def test_cleanup_merges_redetections_and_drops_the_port_wait(fleet, tmp_path):
    sea = fleet.moving(
        7200,
        T - timedelta(hours=60),
        60,
        *_OPEN_SEA,
        dlat=0.0005,
        dlon=0.0,
        sog=0.3,
        region="us_gulf",
    )
    port = fleet.moving(
        7300,
        T - timedelta(hours=60),
        60,
        *_HOUSTON,
        dlat=0.0005,
        dlon=0.0,
        sog=0.3,
        region="us_gulf",
    )
    ais = _ais_db(tmp_path, fleet.frame(sea, port))
    rows = []
    for k, h in enumerate((0, 1, 2)):
        rows.append(
            {**_loiter(f"sea{k}", -60 + h, -12 + h), "lat": _OPEN_SEA[0], "lon": _OPEN_SEA[1]}
        )
        rows.append(
            {
                **_loiter(f"port{k}", -60 + h, -12 + h, mmsi=7300),
                "lat": _HOUSTON[0],
                "lon": _HOUSTON[1],
            }
        )
    plan = cleanup_noise.plan_loiters(pd.DataFrame(rows), ais)
    assert plan.drop == {"sea1", "sea2", "port0", "port1", "port2"}
    (kept,) = plan.update
    assert kept["event_id"] == "sea0"
    assert kept["end_ts"] == T + timedelta(hours=-12 + 2)
    assert plan.verdicts["port"] == 3 and plan.verdicts["loiter"] == 3


# ---------------------------------------------------------------------------
# serving: the events endpoint hides stored noise until cleanup has run
# ---------------------------------------------------------------------------


@pytest.fixture
def noisy_event_client(analytics_client):
    now = datetime.now().replace(microsecond=0)
    conn = duckdb.connect(os.environ["ANALYTICS_DB"])
    restart = now - timedelta(hours=30)
    for i in range(25):  # a restart cohort: 25 old-style gaps sharing one start_ts
        conn.execute(
            "INSERT INTO ais_events VALUES (?, 'gap', ?, NULL, ?, ?, 26.0, 56.0, 'hormuz', "
            "'tanker', 'Aframax', ?)",
            [f"coh{i}", 2000 + i, restart, restart, json.dumps({"silence_hours": 9.0})],
        )
    cur = now - timedelta(hours=5)  # a gap the current detector wrote, even at a shared time
    for i in range(25):
        conn.execute(
            "INSERT INTO ais_events VALUES (?, 'gap', ?, NULL, ?, ?, 26.0, 56.0, 'hormuz', "
            "'tanker', 'Aframax', ?)",
            [f"cur{i}", 3000 + i, cur, cur, json.dumps({"silence_hours": 9.0, "others_heard": 7})],
        )
    for k in range(3):  # three hourly re-detections of one open-sea episode
        conn.execute(
            "INSERT INTO ais_events VALUES (?, 'loiter', 4000, NULL, ?, ?, ?, ?, 'us_gulf', "
            "'tanker', 'Aframax', ?)",
            [
                f"lo{k}",
                now - timedelta(hours=60 - k),
                now - timedelta(hours=12 - k),
                _OPEN_SEA[0],
                _OPEN_SEA[1],
                json.dumps({"duration_hours": 48.0, "mean_sog": 0.2, "fix_count": 99}),
            ],
        )
    conn.execute(
        "INSERT INTO ais_events VALUES ('loport', 'loiter', 4001, NULL, ?, ?, ?, ?, 'us_gulf', "
        "'tanker', 'Aframax', ?)",
        [
            now - timedelta(hours=30),
            now - timedelta(hours=10),
            _HOUSTON[0],
            _HOUSTON[1],
            json.dumps({"duration_hours": 20.0, "mean_sog": 0.2, "fix_count": 99}),
        ],
    )
    conn.close()
    return analytics_client


def test_events_endpoint_hides_restart_cohort_gaps_but_keeps_current_ones(noisy_event_client):
    body = noisy_event_client.get("/api/events?type=gap&days=3&limit=500").json()
    ids = {e["event_id"] for e in body["events"]}
    assert not any(i.startswith("coh") for i in ids)
    assert {f"cur{i}" for i in range(25)} <= ids
    assert "gap0000001" in ids  # an old-style row that is no cohort is not touched


def test_events_endpoint_merges_loiter_redetections_and_hides_port_waits(noisy_event_client):
    body = noisy_event_client.get("/api/events?type=loiter&days=5&limit=500").json()
    by_mmsi = {e["mmsi"]: e for e in body["events"]}
    assert 4001 not in by_mmsi  # waiting at Houston
    ev = by_mmsi[4000]
    assert [e["mmsi"] for e in body["events"]].count(4000) == 1
    assert ev["event_id"] == "lo0"
    assert ev["details"]["merged"] == 3
    assert 1002 in by_mmsi  # the seeded open-water loiter survives
