"""Phase 17 kill test: the parts that could be wrong without crashing."""

import numpy as np
import pandas as pd
import pytest
from scripts import ec_fair_value_test as t


def _spot(start="2016-03-10", end="2024-12-26", drift=0.0):
    days = pd.date_range(start, end, freq="W-THU")
    rng = np.random.default_rng(1)
    return pd.Series(2000 * np.exp(np.cumsum(rng.normal(drift, 0.03, len(days)))), index=days)


def _market():
    """Two contracts on weekdays of 2024: X settles 2024-04-29, Y on 2024-08-26."""
    sessions = pd.bdate_range("2024-01-01", "2024-10-31")
    rng = np.random.default_rng(3)
    walk = 1500 * np.exp(np.cumsum(rng.normal(0, 0.02, (len(sessions), 2)), axis=0))
    settle = pd.DataFrame(walk, index=sessions, columns=["X", "Y"])
    last = pd.Series({"X": pd.Timestamp("2024-04-29"), "Y": pd.Timestamp("2024-08-26")})
    for c, d in last.items():
        settle.loc[settle.index > d, c] = np.nan
    z = pd.Series(0.5, index=pd.date_range("2023-01-01", "2024-12-29", freq="W-SUN"))
    return settle, settle.notna() * 1000.0, last, z


@pytest.mark.parametrize(
    ("text", "day"),
    [
        ("18- Jul-24", "2024-07-18"),
        ("02-Aug 24", "2024-08-02"),
        ("30-Apr26", "2026-04-30"),
        ("24-Sep-2026", "2026-09-24"),
        ("3-Dec-26", "2026-12-03"),
    ],
)
def test_parse_date_reads_every_spelling_in_the_chart(text, day):
    assert t.parse_date(text) == pd.Timestamp(day)


def test_parse_date_refuses_what_it_cannot_read():
    with pytest.raises(ValueError):
        t.parse_date("week 12")


def test_parse_spot_strips_currency_and_refuses_disorder():
    raw = pd.DataFrame(
        {"date_text": ["15-Nov-17", "22-Nov-17"], "usd_per_feu": ["$1,230.15", 1300]}
    )
    assert t.parse_spot(raw).tolist() == [1230.15, 1300.0]
    with pytest.raises(ValueError):
        t.parse_spot(raw.iloc[::-1])


def test_scale_uses_the_three_thursdays_before_the_last_monday():
    settle, _, last, _ = _market()
    spot = _spot()
    scale = t.scale_table(settle, last, spot)
    want = settle.at[pd.Timestamp("2024-04-29"), "X"] / spot["2024-04-11":"2024-04-25"].mean()
    assert scale[pd.Timestamp("2024-04-29")] == pytest.approx(want)


def test_season_momentum_recovers_a_planted_momentum():
    days = pd.date_range("2016-03-10", "2023-07-27", freq="W-THU")
    rng = np.random.default_rng(5)
    step = np.zeros(len(days))
    for i in range(1, len(days)):
        step[i] = 0.8 * step[i - 1] + rng.normal(0, 0.02)
    trending = pd.Series(1000 * np.exp(np.cumsum(step)), index=days)
    noise = pd.Series(1000 * np.exp(np.cumsum(rng.normal(0, 0.02, len(days)))), index=days)
    day = pd.Timestamp("2024-06-07")
    assert t.season_momentum(trending, 6, day)[1] > 0.3
    assert abs(t.season_momentum(noise, 6, day)[1]) < 0.3


def test_season_momentum_ignores_spot_after_the_fit_window():
    spot = t.thursdays(_spot())
    later = spot.copy()
    later[later.index > t.FIT_END] *= 5
    day = pd.Timestamp("2024-06-07")
    assert t.season_momentum(spot, 8, day) == t.season_momentum(later, 8, day)


def test_red_sea_is_positive_when_ships_return_to_suez():
    days = pd.date_range("2019-01-01", "2024-12-31")
    rng = np.random.default_rng(7)
    d = pd.DataFrame(
        {
            "Suez Canal": rng.poisson(20, len(days)).astype(float),
            "Cape of Good Hope": rng.poisson(20, len(days)).astype(float),
        },
        index=days,
    )
    d.loc["2024-12-01":, "Suez Canal"] += 20
    z = t.red_sea(d)
    assert z.iloc[-1] > 3
    assert (z.index.dayofweek == 6).all()


def test_build_starts_after_the_first_settlement_and_respects_the_window():
    settle, volume, last, z = _market()
    table = t.build(settle, volume, last, _spot(), z)
    assert set(table["contract"]) == {"Y"}
    left = [settle.index.get_loc(last["Y"]) - settle.index.get_loc(d) for d in table["day"]]
    assert min(left) >= t.NEAR and max(left) <= t.FAR
    assert (table["day"].dt.dayofweek == 4).all()
    assert t.build(settle, volume * 0.4, last, _spot(), z).empty


def test_build_positions_do_not_change_when_the_future_does():
    settle, volume, last, z = _market()
    spot, cut = _spot(), pd.Timestamp("2024-06-28")
    a = t.build(settle, volume, last, spot, z)
    s2, spot2, z2 = settle.copy(), spot.copy(), z.copy()
    s2[s2.index > cut] *= 2
    spot2[spot2.index >= cut] *= 3
    z2[z2.index > cut - pd.Timedelta(days=5)] = -2.0
    b = t.build(s2, volume, last, spot2, z2)
    cols = ["day", "contract", "futures", "fair_A", "fair_B", "A", "B", "C"]
    early = a["day"] <= cut
    assert early.sum() > 2
    pd.testing.assert_frame_equal(a.loc[early, cols], b.loc[early, cols])
    assert not np.allclose(a.loc[~early, "C"], b.loc[~early, "C"])


def test_build_buys_when_the_fair_value_is_above_the_futures_price():
    settle, volume, last, z = _market()
    table = t.build(settle, volume, last, _spot(), z)
    for rule in ("A", "B"):
        gap = np.log(table[f"fair_{rule}"] / table["futures"])
        assert np.allclose(table[rule], (gap / 0.20).clip(-1, 1))
        assert (np.sign(table[rule]) == np.sign(gap)).all()
    assert (table["C"] == -0.5).all()  # ships back in Suez (z = 0.5): short


def test_book_fills_the_next_session_and_charges_both_sides():
    sessions = pd.bdate_range("2024-06-03", "2024-06-28")
    settle = pd.DataFrame({"Y": 100.0}, index=sessions)
    settle.loc["2024-06-10":, "Y"] = 110.0  # the fill session: this jump is not earned
    settle.loc["2024-06-12":, "Y"] = 121.0  # earned
    table = pd.DataFrame({"day": [pd.Timestamp("2024-06-07")], "contract": ["Y"], "A": [1.0]})
    net = t.book(table, "A", settle, cost=0.01)
    assert net["Y"].sum() == pytest.approx(0.10 - 0.02)
    assert net.index[0] == pd.Timestamp("2024-06-10")
    assert net.index[-1] == pd.Timestamp("2024-06-17")


def test_book_splits_equally_and_short_gains_when_price_falls():
    sessions = pd.bdate_range("2024-06-03", "2024-06-28")
    settle = pd.DataFrame({"X": 100.0, "Y": 100.0}, index=sessions)
    settle.loc["2024-06-12":, "X"] = 90.0
    day = pd.Timestamp("2024-06-07")
    table = pd.DataFrame({"day": [day, day], "contract": ["X", "Y"], "A": [-1.0, 1.0]})
    assert t.book(table, "A", settle, cost=0.0).sum().to_dict() == pytest.approx(
        {"X": 0.05, "Y": 0}
    )


def test_book_refuses_a_held_contract_without_a_settlement():
    sessions = pd.bdate_range("2024-06-03", "2024-06-28")
    settle = pd.DataFrame({"Y": 100.0}, index=sessions)
    settle.loc["2024-06-12", "Y"] = np.nan
    table = pd.DataFrame({"day": [pd.Timestamp("2024-06-07")], "contract": ["Y"], "A": [1.0]})
    with pytest.raises(ValueError):
        t.book(table, "A", settle)


GOOD = {"net": 0.4, "sharpe": 1.4, "halves": (0.2, 0.2), "without_best": 0.2}


def test_verdict_follows_each_locked_condition():
    better, worse = (0.15, 0.20), (0.21, 0.20)
    assert t.verdict(GOOD, 0.05, better) == "SURVIVES"
    assert t.verdict(GOOD, 0.05, None) == "SURVIVES"
    assert t.verdict(GOOD, 0.05, worse) == "KILLED"
    assert t.verdict({**GOOD, "net": 0.0}, 0.05, better) == "KILLED"
    for change in ({"sharpe": 0.4}, {"halves": (0.5, -0.1)}, {"without_best": -0.01}):
        assert t.verdict({**GOOD, **change}, 0.05, better) == "INCONCLUSIVE"
    assert t.verdict(GOOD, 0.10, better) == "INCONCLUSIVE"
