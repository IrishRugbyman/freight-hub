"""What counts as an arrival at a port: a stop inside the ring, not a pass through it.

Found 2026-11-09: closest approach inside the ring was the only test, so a ship steaming
through the Dover lanes "arrived" at Dunkerque LNG and 83% of Le Havre arrivals were doing
over 8 kn. Expected timestamps below are worked out by hand from the fixtures.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import pytest
from analytics import eta_labels as el

T0 = datetime(2026, 6, 1, 0, 0, 0)
PORT = {"target_id": "port:x", "target_type": "port", "reach_nm": 15.0, "requires_stop": True}
GATE = {"target_id": "cp:x", "target_type": "chokepoint", "reach_nm": 30.0}


def _chunk(fixes: list[tuple]) -> pd.DataFrame:
    """Fixes as (minutes after T0, nm from the target, sog); the position wiggles with minutes."""
    return pd.DataFrame(
        {
            "mmsi": [1] * len(fixes),
            "snapshot_ts": [T0 + timedelta(minutes=m) for m, _, _ in fixes],
            "dist_nm": [d for _, d, _ in fixes],
            "lat": [50.0 + m * 1e-5 for m, _, _ in fixes],
            "lon": [1.0] * len(fixes),
            "sog": [s for _, _, s in fixes],
            "segment": ["VLCC"] * len(fixes),
            "draught": [18.0] * len(fixes),
        }
    )


def _mine(target: dict, *chunks: pd.DataFrame) -> list[dict]:
    miner = el._ArrivalMiner(target, {})
    for c in chunks:
        miner.feed(c)
    return miner.finish()


def _passing() -> list[tuple]:
    """A ship crossing the ring at 12 kn, every 30 min, closest (2 nm) at minute 60."""
    return [(0, 14.0, 12.0), (30, 8.0, 12.0), (60, 2.0, 12.0), (90, 8.0, 12.0), (120, 14.0, 12.0)]


def test_port_ship_passing_through_ring_is_not_an_arrival():
    assert _mine(PORT, _chunk(_passing())) == []


def test_chokepoint_ship_passing_through_ring_is_an_arrival_at_closest_approach():
    (row,) = _mine(GATE, _chunk(_passing()))
    assert row["arrival_ts"] == T0 + timedelta(minutes=60)


def test_port_stop_of_two_hours_is_an_arrival_dated_at_first_stopped_fix():
    fixes = [(0, 12.0, 8.0), (30, 5.0, 0.5), (90, 5.0, 0.3), (150, 4.0, 0.2), (210, 3.0, 0.1)]
    (row,) = _mine(PORT, _chunk(fixes))
    assert row["arrival_ts"] == T0 + timedelta(minutes=30)
    assert row["min_dist_nm"] == pytest.approx(3.0)


def test_port_stop_shorter_than_min_dwell_is_not_an_arrival():
    fixes = [(0, 12.0, 8.0), (30, 5.0, 0.5), (90, 5.0, 0.3), (120, 9.0, 9.0)]
    assert _mine(PORT, _chunk(fixes)) == []


def test_port_speed_exactly_at_threshold_counts_as_stopped():
    fixes = [(0, 5.0, el._PORT_STOP_SOG_KN), (120, 5.0, el._PORT_STOP_SOG_KN)]
    assert len(_mine(PORT, _chunk(fixes))) == 1


def test_port_stop_outside_reach_is_not_an_arrival():
    # Inside reach + margin (qualifying) and closest fix inside reach, but stopped only beyond it.
    fixes = [(0, 10.0, 12.0), (30, 20.0, 0.2), (150, 20.0, 0.2)]
    assert _mine(PORT, _chunk(fixes)) == []


def test_port_moving_fix_breaks_the_stopped_spell():
    # 60 min stopped, under way, 60 min stopped: neither spell reaches 2 h.
    fixes = [(0, 5.0, 0.2), (60, 5.0, 0.2), (90, 6.0, 7.0), (120, 5.0, 0.2), (180, 5.0, 0.2)]
    assert _mine(PORT, _chunk(fixes)) == []


def test_port_carried_forward_rows_do_not_make_a_stop():
    # Heard once, then the collector repeats the identical position for 5 h.
    df = _chunk([(0, 12.0, 8.0), (30, 5.0, 0.2)] + [(30 + 30 * i, 5.0, 0.2) for i in range(1, 11)])
    df.loc[1:, "lat"] = df.loc[1, "lat"]
    assert _mine(PORT, df) == []


def test_port_nan_speed_is_not_stopped():
    fixes = [(0, 5.0, float("nan")), (150, 5.0, float("nan"))]
    assert _mine(PORT, _chunk(fixes)) == []


def test_port_empty_chunk_yields_nothing():
    assert _mine(PORT, _chunk([(0, 5.0, 0.2)]).iloc[0:0]) == []


def test_port_stop_straddling_a_chunk_boundary_matches_one_chunk():
    fixes = [(0, 12.0, 8.0), (30, 5.0, 0.5), (90, 5.0, 0.3), (150, 4.0, 0.2), (210, 3.0, 0.1)]
    whole = _mine(PORT, _chunk(fixes))
    split = _mine(PORT, _chunk(fixes[:2]), _chunk(fixes[2:]))
    assert split == whole and len(split) == 1


def test_build_targets_every_port_requires_a_stop_and_no_chokepoint_does():
    targets = el.build_targets()
    assert {t["target_type"] for t in targets} == {"port", "chokepoint"}
    for t in targets:
        assert bool(t.get("requires_stop")) == (t["target_type"] == "port")
