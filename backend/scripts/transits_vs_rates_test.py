"""Phase 15 test: do PortWatch tanker transits help forecast the tanker indices four weeks ahead?

Rule, fixed before any transit was put next to a rate:
``docs/transits/PREREG-transits-vs-tanker-rates.md``.

Run: ``~/.local/bin/heavy .venv/bin/python -m scripts.transits_vs_rates_test`` (``--count`` prints
the number of weeks and no score).
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

from quant_lib.prereg import require_lock
from quant_lib.validation import clark_west, holm

PREREG = Path(__file__).resolve().parents[2] / "docs/transits/PREREG-transits-vs-tanker-rates.md"
INDICES = ("BDTI", "BCTI")
CLOSURE = pd.Timestamp("2026-02-28")
HORIZON, MIN_TRAIN, NW_LAGS, MAX_LATE_DAYS = 4, 104, 8, 6
WEEK = pd.Timedelta(days=7)


def recent_change(daily: pd.Series) -> pd.Series:
    """Mean of the last 28 days less the mean of the 91 days before those."""
    return daily.rolling(28).mean() - daily.rolling(91).mean().shift(28)


def build_signals(dwt: pd.DataFrame, red_sea: str = "Suez Canal") -> pd.DataFrame:
    """The two signals on each Sunday, from daily tanker deadweight per strait."""
    cape = dwt["Cape of Good Hope"].rolling(28).mean(), dwt["Cape of Good Hope"].rolling(91).mean()
    sea = dwt[red_sea].rolling(28).mean(), dwt[red_sea].rolling(91).mean()
    recent, before = (c / (c + s) for c, s in zip(cape, sea, strict=True))
    out = pd.DataFrame(
        {
            "gulf": recent_change(dwt["Strait of Hormuz"] / 1e6),
            "detour": recent - before.shift(28),
        }
    )
    return out[out.index.dayofweek == 6].dropna()


def first_fixing(rate: pd.Series, days: pd.DatetimeIndex) -> tuple[np.ndarray, np.ndarray]:
    """Value and date of the first fixing on or after each day; NaN, NaT if over 6 days late."""
    at = rate.index.searchsorted(days)
    ok = at < len(rate)
    at = np.minimum(at, len(rate) - 1)
    date = rate.index[at]
    ok &= (date - days).days <= MAX_LATE_DAYS
    return np.where(ok, rate.to_numpy()[at], np.nan), np.where(ok, date, np.datetime64("NaT"))


def build_weeks(
    signals: pd.DataFrame, rate: pd.Series, horizon: int = HORIZON, delay_weeks: int = 0
) -> pd.DataFrame:
    """One row per forecast Wednesday: target, its start and end dates, own moves, both signals."""
    wed = signals.index + pd.Timedelta(days=3) + delay_weeks * WEEK
    log = np.log(rate.astype(float))
    start, start_day = first_fixing(log, wed)
    end, end_day = first_fixing(log, wed + horizon * WEEK)
    out = signals.set_axis(wed).assign(
        y=end - start,
        start=start_day,
        end=end_day,
        own_1w=start - first_fixing(log, wed - WEEK)[0],
        own_4w=start - first_fixing(log, wed - 4 * WEEK)[0],
    )
    return out.dropna()


def walk_forward(weeks: pd.DataFrame, signal: str) -> pd.DataFrame:
    """Out-of-sample forecasts of both models, trained on weeks whose end rate was known."""
    own = np.column_stack([np.ones(len(weeks)), weeks.own_1w, weeks.own_4w])
    full = np.column_stack([own, weeks[signal]])
    y, start, end = weeks.y.to_numpy(), weeks.start.to_numpy(), weeks.end.to_numpy()
    rows = []
    for t in range(len(weeks)):
        past = end <= start[t]
        past[t:] = False
        if past.sum() < MIN_TRAIN:
            continue
        fit = [np.linalg.lstsq(x[past], y[past], rcond=None)[0] @ x[t] for x in (own, full)]
        rows.append((weeks.index[t], weeks.end.iloc[t], y[t], *fit))
    return pd.DataFrame(rows, columns=["wed", "end", "y", "own", "full"]).set_index("wed")


def gain(f: pd.DataFrame, lags: int = NW_LAGS) -> dict:
    """Share of squared error removed, against own moves and against no change, with Clark-West."""
    mse = {m: ((f.y - f[m]) ** 2).mean() for m in ("own", "full")}
    cw = clark_west(f.y, f.own, f.full, lags)
    return {
        "weeks": len(f),
        "vs_own": 1 - mse["full"] / mse["own"],
        "vs_no_change": 1 - mse["full"] / (f.y**2).mean(),
        "cw": cw.statistic,
        "p": cw.pvalue,
    }


def verdict(whole: dict, halves: list[dict], before: dict, p_holm: float) -> bool:
    """The locked pass rule for one signal and index."""
    return bool(
        p_holm < 0.05
        and whole["vs_own"] >= 0.02
        and whole["vs_no_change"] > 0
        and all(h["vs_own"] > 0 for h in halves)
        and before["vs_own"] > 0
        and before["p"] < 0.05
    )


def show(name: str, g: dict) -> None:
    """One result line."""
    print(
        f"{name:34} weeks {g['weeks']:3}  vs own moves {g['vs_own']:+7.2%}  "
        f"vs no change {g['vs_no_change']:+7.2%}  CW {g['cw']:+5.2f}  p {g['p']:.3f}"
    )


def main() -> None:
    """Run the locked test and print every number the pre-registration asks for."""
    from loaders import load_baltic_indices, load_portwatch_transits

    end = pd.Timestamp("2026-12-13").date()
    dwt = load_portwatch_transits("tanker", "capacity", end=end)
    rates = load_baltic_indices(INDICES, start=pd.Timestamp("2018-12-01").date())
    signals = build_signals(dwt)
    weeks = {i: build_weeks(signals, rates[i].dropna()) for i in INDICES}
    if "--count" in sys.argv:
        for i, w in weeks.items():
            print(i, len(w), "weeks,", w.index[0].date(), "to", w.index[-1].date())
        return
    require_lock(PREREG)

    runs = {(s, i): walk_forward(weeks[i], s) for s in signals for i in INDICES}
    whole = {k: gain(f) for k, f in runs.items()}
    adjusted = dict(zip(whole, holm([g["p"] for g in whole.values()]), strict=True))
    for (s, i), f in runs.items():
        half = len(f) // 2
        halves = [gain(f.iloc[:half]), gain(f.iloc[half:])]
        before = gain(f[f.end < CLOSURE])
        print(f"\n== {s} -> {i}: {f.index[0].date()} to {f.index[-1].date()}")
        show("all weeks", whole[s, i])
        show("first half", halves[0])
        show("second half", halves[1])
        show("before the Hormuz closure", before)
        ok = verdict(whole[s, i], halves, before, adjusted[s, i])
        print(f"Holm p {adjusted[s, i]:.3f}  ->  {'PASS' if ok else 'FAIL'}")

    print("\nDeciding nothing:")
    other = build_signals(dwt, "Bab el-Mandeb Strait")
    for s, i in runs:
        rate = rates[i].dropna()
        for h in (1, 2, 8):
            f = walk_forward(build_weeks(signals, rate, h), s)
            show(f"{s} {i}, {h} week(s)", gain(f, max(NW_LAGS, 2 * h)))
        show(
            f"{s} {i}, known a week later", gain(walk_forward(build_weeks(signals, rate, 4, 1), s))
        )
        if s == "detour":
            show(f"{s} {i}, Bab el-Mandeb", gain(walk_forward(build_weeks(other, rate), s)))
        w = weeks[i]
        show(f"{s} {i}, without 2020", gain(walk_forward(w[w.index.year != 2020], s)))
        x = np.column_stack([np.ones(len(w)), w.own_1w, w.own_4w, w[s]])
        slope = np.linalg.lstsq(x, w.y, rcond=None)[0][3] * w[s].std()
        print(f"{s} {i}: slope on all weeks {slope:+.2%} per standard deviation of the signal")
        shifted = []
        for k in range(26, len(w) - 25, 4):
            moved = w.assign(**{s: np.roll(w[s].to_numpy(), k)})
            shifted.append(gain(walk_forward(moved, s))["cw"])
        as_large = sum(c >= whole[s, i]["cw"] for c in shifted)
        print(f"{s} {i}: {as_large} of {len(shifted)} shifted signals do as well")


if __name__ == "__main__":
    main()
