"""Pure pieces of the LNG arrival kill test."""

import numpy as np
import pandas as pd
import pytest
from scripts.lng_arrival_test import calls_from_fixes, day_table, gas_day, shifted_shares


@pytest.mark.parametrize(
    ("utc", "day"),
    [
        ("2026-07-01 03:59", "2026-06-30"),  # 05:59 summer time
        ("2026-07-01 04:00", "2026-07-01"),
        ("2026-12-01 04:59", "2026-11-30"),  # 05:59 winter time
        ("2026-12-01 05:00", "2026-12-01"),
        ("2026-10-25 04:30", "2026-10-24"),  # autumn change day: 05:30 winter time
        ("2026-03-29 04:00", "2026-03-29"),  # spring change day: 06:00 summer time
    ],
)
def test_gas_day_starts_at_six_local(utc, day):
    got = gas_day(pd.Series([pd.Timestamp(utc)]), "Europe/Amsterdam")
    assert got.iloc[0] == pd.Timestamp(day)


def test_calls_split_on_long_silence_and_drop_short_stays():
    t = pd.Timestamp("2026-07-01")
    h = pd.Timedelta("1h")
    ts = [t, t + 10 * h, t + 20 * h, t + 60 * h, t + 67 * h, t]
    fixes = pd.DataFrame({"mmsi": [1, 1, 1, 1, 1, 2], "ts": ts})
    calls = calls_from_fixes(fixes)
    assert calls.mmsi.tolist() == [1, 1]
    assert calls.t0.tolist() == [t, t + 60 * h]


def test_day_table_compares_with_the_day_before_arrival():
    idx = pd.date_range("2026-07-01", periods=5)
    stock = pd.DataFrame(
        {"inventory_gwh": [100.0, 90, 150, 140, 130], "sendout_gwh": [10.0] * 5}, index=idx
    )
    got = day_table(stock)
    assert got.rise[idx[1]] and got.rise[idx[2]]
    assert not got.rise[idx[3]]
    assert got.receipt[idx[1]] == pytest.approx(150 - 100 + 20)
    assert got.known.tolist() == [False, True, True, True, False]


def test_day_table_missing_day_is_not_eligible():
    idx = pd.to_datetime(["2026-07-01", "2026-07-02", "2026-07-04", "2026-07-05", "2026-07-06"])
    stock = pd.DataFrame({"inventory_gwh": range(5), "sendout_gwh": 1.0}, index=idx)
    assert day_table(stock).known.sum() == 1


def test_shifted_shares_average_to_the_base_rate_and_wrap():
    hit = np.zeros(10, bool)
    hit[:3] = True
    got = shifted_shares([hit], [np.array([0, 9])], 4000, np.random.default_rng(0))
    assert got.mean() == pytest.approx(0.3, abs=0.02)
    assert set(np.unique(got)) == {0.0, 0.5, 1.0}
