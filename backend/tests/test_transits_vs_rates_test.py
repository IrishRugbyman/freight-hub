"""The Phase 15 test's arithmetic: signals, timing, no look-ahead, pass rule."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from scripts import transits_vs_rates_test as t


def _dwt(days: int = 1400) -> pd.DataFrame:
    rng = np.random.default_rng(0)
    idx = pd.date_range("2019-01-01", periods=days, freq="D")
    names = ["Strait of Hormuz", "Cape of Good Hope", "Suez Canal"]
    return pd.DataFrame(rng.uniform(5e5, 2e6, (days, 3)), index=idx, columns=names)


def _rate(days: int = 1400) -> pd.Series:
    rng = np.random.default_rng(1)
    idx = pd.bdate_range("2018-12-01", periods=days)
    return pd.Series(800 * np.exp(np.cumsum(rng.normal(0, 0.02, days))), index=idx)


def test_signals_compare_28_days_with_the_91_before():
    d = _dwt(150)
    d[:] = 1e6
    d.iloc[-28:, 0] = 3e6  # Hormuz triples
    d.iloc[-28:, 1] = 3e6  # Cape triples: its share goes from 1/2 to 3/4
    last = d.index[-1]
    d.index += pd.Timedelta(days=(6 - last.dayofweek) % 7)  # end on a Sunday
    s = t.build_signals(d).iloc[-1]

    assert s.gulf == pytest.approx(2.0)
    assert s.detour == pytest.approx(0.25)


def test_weeks_start_and_end_on_the_first_fixing_from_wednesday():
    rate = pd.Series(
        [100.0, 110.0, 120.0, 150.0, 999.0],
        index=pd.to_datetime(
            ["2024-01-03", "2024-01-24", "2024-02-01", "2024-02-28", "2024-03-27"]
        ),
    )
    sig = pd.DataFrame({"gulf": 1.0, "detour": 0.0}, index=pd.to_datetime(["2024-01-28"]))
    # Wednesday 31 January has no fixing: 1 February stands in, four weeks on is 28 February.
    w = t.build_weeks(sig, rate).iloc[0]

    assert (str(w.start.date()), str(w.end.date())) == ("2024-02-01", "2024-02-28")
    assert w.y == pytest.approx(np.log(150 / 120))
    assert w.own_1w == pytest.approx(np.log(120 / 110))
    assert w.own_4w == pytest.approx(np.log(120 / 100))


def test_weeks_without_a_fixing_in_time_are_dropped():
    rate = _rate(300)
    cut = rate[(rate.index < "2019-06-05") | (rate.index > "2019-06-12")]
    sig = pd.DataFrame({"gulf": 1.0, "detour": 0.0}, index=pd.to_datetime(["2019-06-02"]))

    assert len(t.build_weeks(sig, rate)) == 1
    assert t.build_weeks(sig, cut).empty


def test_forecasts_do_not_change_when_the_future_does():
    dwt, rate = _dwt(), _rate()
    cut = pd.Timestamp("2022-03-02")  # a Wednesday
    later, later_rate = dwt.copy(), rate.copy()
    later[later.index > cut - pd.Timedelta(days=3)] *= 3
    later_rate[later_rate.index > cut] *= 2
    a = t.walk_forward(t.build_weeks(t.build_signals(dwt), rate), "gulf")
    b = t.walk_forward(t.build_weeks(t.build_signals(later), later_rate), "gulf")

    assert cut in a.index and len(a.loc[:cut]) > 20
    pd.testing.assert_frame_equal(a.loc[:cut, ["own", "full"]], b.loc[:cut, ["own", "full"]])
    assert not np.allclose(a.loc[cut:, "full"].iloc[1:], b.loc[cut:, "full"].iloc[1:])


def test_a_planted_lead_is_found_and_noise_is_not():
    dwt = _dwt()
    rate = _rate()
    sig = t.build_signals(dwt)
    weeks = t.build_weeks(sig, rate)
    rng = np.random.default_rng(2)
    planted = weeks.assign(y=0.5 * weeks.gulf / weeks.gulf.std() + rng.normal(0, 1, len(weeks)))

    assert t.gain(t.walk_forward(planted, "gulf"))["p"] < 0.01
    assert t.gain(t.walk_forward(planted, "detour"))["p"] > 0.05


GOOD = {"weeks": 290, "vs_own": 0.05, "vs_no_change": 0.04, "cw": 3.0, "p": 0.001}


def test_verdict_passes_only_when_every_condition_holds():
    assert t.verdict(GOOD, [GOOD, GOOD], GOOD, 0.004)
    assert not t.verdict(GOOD, [GOOD, GOOD], GOOD, 0.06)
    assert not t.verdict({**GOOD, "vs_own": 0.019}, [GOOD, GOOD], GOOD, 0.004)
    assert not t.verdict({**GOOD, "vs_no_change": -0.01}, [GOOD, GOOD], GOOD, 0.004)
    assert not t.verdict(GOOD, [GOOD, {**GOOD, "vs_own": -0.01}], GOOD, 0.004)
    assert not t.verdict(GOOD, [GOOD, GOOD], {**GOOD, "p": 0.2}, 0.004)
