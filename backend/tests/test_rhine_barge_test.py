"""Pure pieces of the Rhine barge kill test."""

import numpy as np
import pandas as pd
import pytest
from scripts.rhine_barge_test import build_trips, destination_group, slope_difference


@pytest.mark.parametrize(
    ("dest", "group"),
    [
        ("BASEL", "upper"),
        ("BASELRHEINHALLE", "upper"),
        ("GODORF  BASELL", "lower"),
        ("LUDWIGSHAFEN  BASF", "upper"),
        ("DUISBURG DEDUI", "lower"),
        ("TESSENDERLO", "other"),
        ("ESSEN  UTG", "lower"),
        ("ROTTERDAM BOTLEK", "other"),
    ],
)
def test_destination_group_reads_port_not_lookalike(dest, group):
    assert destination_group(pd.Series([dest])).iloc[0] == group


def test_build_trips_splits_on_gap_and_key_and_keeps_last_day_maximum():
    d = pd.to_datetime(["2026-07-01", "2026-07-02", "2026-07-02", "2026-07-20", "2026-07-21"])
    days = pd.DataFrame(
        {"mmsi": 1, "d": d, "draught": [3.5, 2.0, 2.5, 3.0, 1.5], "dest": ["A", "A", "A", "A", "B"]}
    )
    assert build_trips(days, "dest").draught.tolist() == [2.5, 3.0, 1.5]


def test_slope_difference_ignores_vessel_levels_and_recovers_slopes():
    rng = np.random.default_rng(0)
    vessel = np.repeat(np.arange(40), 10)
    treated = vessel < 20
    x = rng.normal(size=400)
    y = vessel * 5.0 + np.where(treated, 0.8, 0.1) * x + rng.normal(scale=0.05, size=400)
    diff, se, up, ctl = slope_difference(y, x, vessel, treated, np.tile(np.arange(10), 40))
    assert up == pytest.approx(0.8, abs=0.02)
    assert ctl == pytest.approx(0.1, abs=0.02)
    assert diff == pytest.approx(0.7, abs=0.03)
    assert 0 < se < 0.05


def test_slope_difference_error_grows_when_noise_is_shared_within_clusters():
    rng = np.random.default_rng(1)
    vessel, week = np.repeat(np.arange(30), 12), np.tile(np.arange(12), 30)
    treated = vessel < 15
    x = rng.normal(size=12)[week]
    shared = rng.normal(size=12)[week] * treated
    args = (x, vessel, treated)
    clustered = slope_difference(shared, *args, week)[1]
    naive = slope_difference(shared, *args, np.arange(360))[1]
    assert clustered > 2 * naive
