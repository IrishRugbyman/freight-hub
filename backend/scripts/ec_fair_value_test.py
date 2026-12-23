"""Phase 17 kill test: does a simple fair value beat the container freight futures curve?

Rules, fixed before any forecast or P&L was computed: ``docs/container/PREREG-ec-fair-value.md``.

Run: ``~/.local/bin/heavy .venv/bin/python -m scripts.ec_fair_value_test`` (``--count`` prints the
sample size and no result).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from quant_lib.prereg import require_lock, sha256_of
from quant_lib.validation import holm, sharpe
from quant_lib.validation.bootstrap import bootstrap_pvalue, stationary_bootstrap

ROOT = Path(__file__).resolve().parents[2]
PREREG = ROOT / "docs/container/PREREG-ec-fair-value.md"
SPOT = ROOT / "backend/data/container/wci_shanghai_rotterdam_20261223.csv"
BOARD_END, TRANSIT_END = pd.Timestamp("2026-12-23"), pd.Timestamp("2026-12-13")
FIT_END = pd.Timestamp("2023-07-31")
NEAR, FAR, MIN_VOLUME = 20, 60, 500
FULL_POSITION, COST = 0.20, 0.0015
BLOCK, DRAWS, SEED, YEAR = 20, 10_000, 42, 252
RULES = ("A", "B", "C")


def parse_date(text: str) -> pd.Timestamp:
    """Day, month name and year from the chart's loose spellings ("02-Aug 24", "24-Sep-2026")."""
    m = re.fullmatch(r"\s*(\d{1,2})[-\s]*([A-Za-z]{3})[a-z]*[-\s]*(\d{4}|\d{2})\s*", text)
    if m is None:
        raise ValueError(f"unreadable date {text!r}")
    year = m.group(3) if len(m.group(3)) == 4 else f"20{m.group(3)}"
    return pd.to_datetime(f"{m.group(1)} {m.group(2)} {year}", format="%d %b %Y")


def parse_spot(raw: pd.DataFrame) -> pd.Series:
    """Weekly spot by publication date."""
    value = raw["usd_per_feu"].astype(str).str.replace(r"[$,\s]", "", regex=True).astype(float)
    out = pd.Series(value.to_numpy(), index=pd.DatetimeIndex(map(parse_date, raw["date_text"])))
    if not out.index.is_monotonic_increasing or out.index.has_duplicates:
        raise ValueError("spot dates are not strictly increasing")
    return out


def thursdays(spot: pd.Series) -> pd.Series:
    """Spot on every Thursday: the latest value of the week to that day, else the week before's."""
    return spot.resample("W-THU").last().ffill(limit=1)


def scale_table(settle: pd.DataFrame, last_day: pd.Series, spot: pd.Series) -> pd.Series:
    """Final settlement over mean spot of the last three Thursdays, by last trading day."""
    grid = thursdays(spot)
    out = {
        day: settle.at[day, c] / grid[grid.index < day].iloc[-3:].mean()
        for c, day in last_day.items()
    }
    return pd.Series(out).sort_index()


def season_momentum(grid: pd.Series, h: int, day: pd.Timestamp) -> tuple[float, float]:
    """Season's median log change over h weeks from this time of year, and the momentum slope b."""
    log = np.log(grid[:FIT_END])
    target = np.log(grid[:FIT_END].rolling(3).mean()).shift(-h) if h >= 2 else log.shift(-h)
    y = (target - log).dropna()
    week = y.index.isocalendar().week.astype(int).clip(upper=52).to_numpy()

    def season(w: int) -> float:
        away = np.abs(week - w)
        return float(np.median(y.to_numpy()[np.minimum(away, 52 - away) <= 2]))

    by_week = {w: season(w) for w in range(1, 53)}
    m = (log - log.shift(4)).reindex(y.index)
    left = y - np.array([by_week[w] for w in week])
    ok = m.notna()
    b = float((m[ok] * left[ok]).sum() / (m[ok] ** 2).sum())
    return by_week[min(day.isocalendar().week, 52)], b


def red_sea(transits: pd.DataFrame) -> pd.Series:
    """z on each Sunday: change in the Suez share of container transits, over its past spread."""
    suez, cape = transits["Suez Canal"], transits["Cape of Good Hope"]
    recent = suez.rolling(28).mean() / (suez + cape).rolling(28).mean()
    before = (suez.rolling(91).mean() / (suez + cape).rolling(91).mean()).shift(28)
    x = (recent - before).dropna()
    x = x[x.index.dayofweek == 6]
    return (x / x.expanding(26).std()).dropna()


def decisions(sessions: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """The last session of each calendar week that has a session after it to fill in."""
    s = pd.Series(sessions, index=sessions)
    return pd.DatetimeIndex(s.groupby(sessions.to_period("W-SUN")).last()).difference(sessions[-1:])


def build(settle, volume, last_day, spot, z, scale_pick="median") -> pd.DataFrame:
    """One row per decision and eligible contract: futures, fair values, final, three positions."""
    sessions = settle.index
    place = {d: i for i, d in enumerate(sessions)}
    scales, liquid = scale_table(settle, last_day, spot), volume.rolling(5).mean()
    rows = []
    for day in decisions(sessions):
        known = scales[:day]
        if known.empty:
            continue
        scale = known.median() if scale_pick == "median" else known.iloc[-1]
        past = spot[spot.index < day]
        grid = thursdays(past)
        level = past.iloc[-1] * scale
        m = np.log(grid.iloc[-1] / grid.iloc[-5])
        z_now = z[: day - pd.Timedelta(days=5)].iloc[-1]
        for c, end in last_day.items():
            left = place[end] - place[day]
            if not NEAR <= left <= FAR or not liquid.at[day, c] >= MIN_VOLUME:
                continue
            final_thursday = end - pd.Timedelta(days=(end.dayofweek - 3) % 7 or 7)
            h = round((final_thursday - grid.index[-1]).days / 7)
            season, b = season_momentum(thursdays(spot[:FIT_END]), h, day)
            f = settle.at[day, c]
            fair = {"A": level, "B": level * np.exp(season + b * m)}
            pos = {r: np.clip(np.log(v / f) / FULL_POSITION, -1, 1) for r, v in fair.items()}
            rows.append(
                {
                    "day": day,
                    "contract": c,
                    "futures": f,
                    "final": settle.at[end, c],
                    "fair_A": fair["A"],
                    "fair_B": fair["B"],
                    "A": pos["A"],
                    "B": pos["B"],
                    "C": np.clip(-z_now, -1, 1),
                }
            )
    return pd.DataFrame(rows)


def book(table: pd.DataFrame, rule: str, settle: pd.DataFrame, cost=COST, delay=1) -> pd.DataFrame:
    """Daily net P&L by contract, as a share of the book, from the first fill to the last exit."""
    sessions = settle.index
    share = table.assign(p=table[rule] / table.groupby("day")[rule].transform("size"))
    want = share.pivot(index="day", columns="contract", values="p").fillna(0.0)
    days = decisions(sessions)
    want = want.reindex(days[days >= want.index[0]]).fillna(0.0)
    at = sessions.searchsorted(want.index) + delay
    want = want[at < len(sessions)].set_axis(sessions[at[at < len(sessions)]])
    held = want.reindex(sessions).ffill().fillna(0.0)
    returns = settle[held.columns].pct_change(fill_method=None)
    earning = held.shift(1).fillna(0.0)
    if (returns.isna() & (earning != 0)).any().any():
        raise ValueError("a held contract has no settlement")
    gross = (earning * returns).fillna(0.0)
    net = gross - cost * held.diff().abs().fillna(0.0)
    active = (earning != 0).any(axis=1).to_numpy().nonzero()[0]
    return net.iloc[active[0] - 1 : active[-1] + 1]


def score(net: pd.DataFrame) -> dict:
    """The numbers the verdict reads, from daily net P&L by contract."""
    total = net.sum(axis=1).to_numpy()
    half = len(total) // 2
    draws = stationary_bootstrap(total, np.mean, BLOCK, DRAWS, SEED)
    return {
        "sessions": len(total),
        "net": total.sum(),
        "sharpe": sharpe(total, YEAR),
        "p": bootstrap_pvalue(draws, total.mean()),
        "halves": (total[:half].sum(), total[half:].sum()),
        "without_best": total.sum() - net.sum().max(),
    }


def errors(table: pd.DataFrame, rule: str) -> tuple[float, float]:
    """Mean absolute log error of the fair value and of the futures, averaged by contract."""
    miss = pd.DataFrame(
        {
            "fair": np.log(table[f"fair_{rule}"] / table["final"]).abs(),
            "futures": np.log(table["futures"] / table["final"]).abs(),
        }
    )
    by = miss.groupby(table["contract"]).mean().mean()
    return float(by["fair"]), float(by["futures"])


def verdict(s: dict, p_holm: float, err: tuple[float, float] | None) -> str:
    """The locked rule: SURVIVES, KILLED or INCONCLUSIVE."""
    worse = err is not None and err[0] >= err[1]
    if s["net"] <= 0 or worse:
        return "KILLED"
    ok = p_holm < 0.10 and s["sharpe"] >= 0.5 and min(s["halves"]) > 0 and s["without_best"] > 0
    return "SURVIVES" if ok else "INCONCLUSIVE"


def show(name: str, s: dict) -> None:
    """One result line."""
    print(
        f"{name:34} net {s['net']:+7.1%}  Sharpe {s['sharpe']:+5.2f}  p {s['p']:.3f}  halves "
        f"{s['halves'][0]:+.1%} {s['halves'][1]:+.1%}  without best {s['without_best']:+.1%}"
    )


def main() -> None:
    """Run the locked test and print every number the pre-registration asks for."""
    from loaders import load_portwatch_transits
    from loaders.china_futures import load_china_futures

    board = load_china_futures("EC", end=BOARD_END.date())
    board["price_date"] = pd.to_datetime(board["price_date"])
    settle = board.pivot(index="price_date", columns="symbol", values="settle").astype(float)
    volume = board.pivot(index="price_date", columns="symbol", values="volume").astype(float)
    last_day = board.groupby("symbol")["price_date"].max()
    last_day = last_day[last_day < BOARD_END].sort_values()
    if sha256_of(SPOT) not in PREREG.read_text():
        raise SystemExit("the spot file is not the version the pre-registration lists")
    spot = parse_spot(pd.read_csv(SPOT))
    z = red_sea(load_portwatch_transits("container", "n", end=TRANSIT_END.date()))
    table = build(settle, volume, last_day, spot, z)
    print(
        f"{table['contract'].nunique()} contracts, {table['day'].nunique()} decisions, "
        f"{len(table)} rows, {table['day'].min().date()} to {table['day'].max().date()}"
    )
    if "--count" in sys.argv:
        print(table.groupby("contract").size().to_dict())
        return
    require_lock(PREREG)

    nets = {r: book(table, r, settle) for r in RULES}
    scores = {r: score(n) for r, n in nets.items()}
    adjusted = dict(zip(RULES, holm([scores[r]["p"] for r in RULES]), strict=True))
    for r in RULES:
        err = errors(table, r) if r != "C" else None
        print()
        show(f"== {r}, {scores[r]['sessions']} sessions", scores[r])
        if err:
            print(f"   mean absolute error: fair value {err[0]:.1%}, futures {err[1]:.1%}")
        print(f"   Holm p {adjusted[r]:.3f}  ->  {verdict(scores[r], adjusted[r], err)}")

    print("\nDeciding nothing:")
    newest = build(settle, volume, last_day, spot, z, scale_pick="newest")
    for r in RULES:
        show(f"{r}, costs doubled", score(book(table, r, settle, cost=2 * COST)))
        show(f"{r}, filled a session later", score(book(table, r, settle, delay=2)))
        if r != "C":
            show(f"{r}, newest scale", score(book(newest, r, settle)))
            print(f"   newest scale, mean absolute error {errors(newest, r)[0]:.1%}")
        print("   by contract:", nets[r].sum().map("{:+.1%}".format).to_dict())
    for name, side in (("always long", 1.0), ("always short", -1.0)):
        show(name, score(book(table.assign(x=side), "x", settle)))
    by_day = table.drop_duplicates("day").set_index("day")["C"]
    shifted = []
    for k in range(8, len(by_day) - 7):
        moved = pd.Series(np.roll(by_day.to_numpy(), k), index=by_day.index)
        shifted.append(
            sharpe(book(table.assign(x=table["day"].map(moved)), "x", settle).sum(axis=1), YEAR)
        )
    beat = sum(s >= scores["C"]["sharpe"] for s in shifted)
    print(f"C: {beat} of {len(shifted)} time-shifted signals do as well")


if __name__ == "__main__":
    main()
