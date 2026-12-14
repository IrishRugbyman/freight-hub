"""One chokepoint passage is one stored row, however many hourly passes saw it."""

from __future__ import annotations

from datetime import datetime, timedelta

import duckdb
import pandas as pd
import pytest
from analytics.build import _SCHEMA, _compact_transits_once, _store_transits
from analytics.detect import merge_transit_fragments, transit_episodes

T0 = datetime(2026, 11, 18, 15, 0)


def _frag(start_h, end_h, direction="northbound", mmsi=1, chokepoint="suez", laden=True):
    return {
        "mmsi": mmsi,
        "chokepoint": chokepoint,
        "entered_ts": T0 + timedelta(hours=start_h),
        "exited_ts": T0 + timedelta(hours=end_h),
        "direction": direction,
        "kind": "tanker",
        "segment": "Panamax",
        "laden": laden,
    }


@pytest.fixture
def conn():
    c = duckdb.connect()
    c.execute(_SCHEMA)
    yield c
    c.close()


def _stored(conn):
    return conn.execute(
        "SELECT entered_ts, exited_ts, direction FROM transit_events ORDER BY entered_ts"
    ).fetchall()


def test_merge_sliding_window_fragments_become_one_passage():
    out = merge_transit_fragments(pd.DataFrame([_frag(i, i + 6) for i in range(9)]))
    assert len(out) == 1
    assert out.entered_ts[0] == T0
    assert out.exited_ts[0] == T0 + timedelta(hours=14)


def test_merge_silence_beyond_gap_starts_new_passage():
    assert len(merge_transit_fragments(pd.DataFrame([_frag(0, 3), _frag(5.5, 8)]))) == 2


def test_merge_silence_of_exactly_the_gap_is_same_passage():
    assert len(merge_transit_fragments(pd.DataFrame([_frag(0, 3), _frag(5, 8)]))) == 1


def test_merge_return_trip_counts_as_second_passage():
    out = merge_transit_fragments(pd.DataFrame([_frag(0, 6), _frag(5, 11, "southbound")]))
    assert out.direction.tolist() == ["northbound", "southbound"]


def test_merge_short_fragment_inside_long_one_does_not_end_the_passage():
    # The running end is the furthest seen, not the previous row's.
    out = merge_transit_fragments(pd.DataFrame([_frag(0, 10), _frag(1, 2), _frag(9, 12)]))
    assert len(out) == 1
    assert out.exited_ts[0] == T0 + timedelta(hours=12)


def test_merge_keeps_vessels_and_chokepoints_apart():
    frags = [_frag(0, 6), _frag(0, 6, mmsi=2), _frag(0, 6, chokepoint="gibraltar")]
    assert len(merge_transit_fragments(pd.DataFrame(frags))) == 3


def test_merge_takes_laden_from_latest_fragment():
    out = merge_transit_fragments(pd.DataFrame([_frag(1, 7), _frag(0, 6, laden=False)]))
    assert bool(out.laden[0]) is True


def test_merge_empty_keeps_columns():
    assert "entered_ts" in merge_transit_fragments(pd.DataFrame()).columns


def test_store_hourly_passes_over_one_voyage_store_one_row(conn):
    """The real failure: the detector run hourly on a sliding window of one passage."""
    steps = range(6 * 14 + 1)
    fixes = pd.DataFrame(
        {
            "mmsi": 1,
            "snapshot_ts": [T0 + timedelta(minutes=10 * i) for i in steps],
            "lat": [29.5 + 0.015 * i for i in steps],
            "lon": 32.5,
            "draught": 11.0,
            "kind": "tanker",
            "segment": "Panamax",
            "region": "suez",
        }
    )
    for hour in range(4, 15):
        now = T0 + timedelta(hours=hour)
        seen = fixes[fixes.snapshot_ts.between(now - timedelta(hours=7), now)]
        _store_transits(conn, transit_episodes(seen))
    assert _stored(conn) == [(T0, T0 + timedelta(hours=14), "northbound")]


def test_store_same_pass_twice_is_idempotent(conn):
    _store_transits(conn, transits=[_frag(0, 6)])
    _store_transits(conn, transits=[_frag(0, 6)])
    assert len(_stored(conn)) == 1


def test_store_leaves_earlier_passage_and_other_vessels_alone(conn):
    _store_transits(conn, [_frag(-100, -90), _frag(0, 6, mmsi=2)])
    _store_transits(conn, [_frag(0, 6)])
    assert len(_stored(conn)) == 3


def test_compact_merges_stored_fragments_only_once(conn):
    rows = pd.DataFrame([_frag(i, i + 6) for i in range(9)])
    conn.register("rows", rows)
    conn.execute("INSERT INTO transit_events SELECT * FROM rows")
    _compact_transits_once(conn)
    assert _stored(conn) == [(T0, T0 + timedelta(hours=14), "northbound")]

    conn.execute("INSERT INTO transit_events SELECT * FROM rows WHERE entered_ts > ?", [T0])
    _compact_transits_once(conn)
    assert len(_stored(conn)) == 9  # marked done, so not merged again
