"""Phase 14 kill test: do detected LNG arrivals show up in terminal stocks?

Rule, fixed before any stock was read: ``docs/lng/PREREG-arrivals-vs-stocks.md`` (hash beside it).

Run: ``~/.local/bin/heavy .venv/bin/python -m scripts.lng_arrival_test``. The defaults are the locked
test. ``--gate-lag 2 --from 2026-09-09`` is the analysis made after it (CHANGELOG 2026-12-16): Gate's
ALSI rows show a cargo about two days after the ship moors.
"""

from __future__ import annotations

import argparse
import hashlib
from datetime import date
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

BACKEND = Path(__file__).resolve().parents[1]
AIS_DB = BACKEND.parents[1] / "market-data/data/ais_positions.duckdb"
REGISTRY_DB = BACKEND / "data/vessel_registry.duckdb"
PREREG = BACKEND.parent / "docs/lng/PREREG-arrivals-vs-stocks.md"

# terminal -> (ALSI EIC, time zone, jetties)
TERMINALS = {
    "Gate": ("21W0000000000079", "Europe/Amsterdam", [(51.9710, 4.0765), (51.9680, 4.0790)]),
    "Zeebrugge": ("21W0000000001245", "Europe/Brussels", [(51.3530, 3.2145)]),
    "Dunkerque": ("21W0000000000451", "Europe/Paris", [(51.0387, 2.1882)]),
    "Huelva": ("21W0000000000370", "Europe/Madrid", [(37.1701, -6.9128)]),
}
DECIDING = ("Gate", "Zeebrugge")
FIRST_DAY = date(2026, 6, 11)
OUTAGE = (date(2026, 8, 5), date(2026, 9, 8))
MIN_LENGTH_M, MAX_SOG_KN, JETTY_M = 200, 1.0, 300
MIN_STAY, NEW_CALL_GAP = pd.Timedelta("6h"), pd.Timedelta("24h")
RECEIPT_GWH = 600
N_DRAWS, SEED = 10_000, 0


def gas_day(ts_utc: pd.Series, tz: str) -> pd.Series:
    """Gas day (06:00 to 06:00 local wall clock) of naive UTC timestamps, as naive midnights."""
    local = ts_utc.dt.tz_localize("UTC").dt.tz_convert(tz).dt.tz_localize(None)
    return (
        local.dt.normalize() - pd.to_timedelta((local.dt.hour < 6).astype(int), unit="D")
    ).astype("datetime64[ns]")


def calls_from_fixes(fixes: pd.DataFrame) -> pd.DataFrame:
    """Group stopped jetty fixes (mmsi, ts) into calls; a silence over 24 h starts a new one."""
    fixes = fixes.sort_values(["mmsi", "ts"])
    gap = fixes.groupby("mmsi").ts.diff()
    call = (gap.isna() | (gap > NEW_CALL_GAP)).cumsum()
    out = fixes.groupby(call).agg(mmsi=("mmsi", "first"), t0=("ts", "min"), t1=("ts", "max"))
    return out[out.t1 - out.t0 >= MIN_STAY].reset_index(drop=True)


def day_table(stock: pd.DataFrame) -> pd.DataFrame:
    """Per gas day: did stock rise by D+1 from D-1, and the receipt implied over D and D+1."""
    s = stock.reindex(pd.date_range(stock.index.min(), stock.index.max()))
    inv, send = s.inventory_gwh, s.sendout_gwh
    out = pd.DataFrame(index=s.index)
    out["known"] = inv.notna() & inv.shift(1).notna() & inv.shift(-1).notna()
    out["rise"] = np.maximum(inv, inv.shift(-1)) > inv.shift(1)
    out["receipt"] = inv.shift(-1) - inv.shift(1) + send + send.shift(-1)
    out["daily_receipt"] = inv.diff() + send
    return out


def shifted_shares(
    hits: list[np.ndarray], calls: list[np.ndarray], n: int, rng: np.random.Generator
) -> np.ndarray:
    """Pooled hit share when each terminal's calls move together by a random circular shift.

    ``hits[i]`` is one boolean per eligible day, ``calls[i]`` the positions of the calls in it.
    """
    total = np.zeros(n)
    for h, c in zip(hits, calls, strict=True):
        shift = rng.integers(0, len(h), size=n)
        total += h[(c[None, :] + shift[:, None]) % len(h)].sum(axis=1)
    return total / sum(len(c) for c in calls)


def load_calls(term: str) -> pd.DataFrame:
    """Calls at one terminal's jetties from the AIS store."""
    _, _, jetties = TERMINALS[term]
    with duckdb.connect() as con:
        con.execute("SET memory_limit='2GB'; SET threads=2")
        con.execute(f"ATTACH '{AIS_DB}' AS a (READ_ONLY)")
        con.execute(f"ATTACH '{REGISTRY_DB}' AS r (READ_ONLY)")
        dist = " OR ".join(
            f"sqrt(pow((s.lat-({la}))*111320,2)+pow((s.lon-({lo}))*111320*cos(radians({la})),2))<={JETTY_M}"
            for la, lo in jetties
        )
        fixes = con.execute(
            f"""SELECT DISTINCT s.mmsi, coalesce(s.pos_ts, s.snapshot_ts) AS ts
                FROM a.ais_snapshots s
                WHERE s.lat BETWEEN {jetties[0][0] - 0.02} AND {jetties[0][0] + 0.02}
                  AND s.kind = 'tanker' AND s.length_m >= {MIN_LENGTH_M} AND s.sog <= {MAX_SOG_KN}
                  AND ({dist})
                  AND s.mmsi NOT IN (SELECT mmsi FROM r.vessel_registry
                        WHERE mmsi IS NOT NULL AND ship_type NOT ILIKE '%LNG%')"""
        ).df()
    return calls_from_fixes(fixes)


def main() -> None:
    """Run the locked test and print every number the pre-registration asks for."""
    from loaders.gas import load_lng_regas_facility

    ap = argparse.ArgumentParser()
    ap.add_argument("--gate-lag", type=int, default=0, help="days Gate's stock rows are late")
    ap.add_argument("--from", dest="first", type=date.fromisoformat, default=FIRST_DAY)
    ap.add_argument("--to", dest="last", type=date.fromisoformat, default=date.max)
    args = ap.parse_args()
    if (args.gate_lag, args.first, args.last) != (0, FIRST_DAY, date.max):
        print("NOT THE LOCKED TEST:", vars(args))
    digest = hashlib.sha256(PREREG.read_bytes()).hexdigest()
    if digest != PREREG.with_suffix(".lock").read_text().split()[0]:
        raise SystemExit("pre-registration does not match its lock")
    stocks = load_lng_regas_facility(
        date(2026, 6, 1), date.today(), eics=[v[0] for v in TERMINALS.values()]
    )
    parts: dict[str, dict] = {}
    for term, (eic, tz, _) in TERMINALS.items():
        st = stocks[stocks.eic == eic].set_index("gas_day")[["inventory_gwh", "sendout_gwh"]]
        st.index = pd.to_datetime(st.index)
        if term == "Gate":
            st.index -= pd.Timedelta(days=args.gate_lag)
        days = day_table(st)
        d = days.index
        out = (d >= pd.Timestamp(OUTAGE[0])) & (d <= pd.Timestamp(OUTAGE[1]))
        inside = (d.date >= args.first) & (d.date <= args.last)
        days = days[days.known & inside & ~out]
        calls = load_calls(term)
        calls["day"] = gas_day(calls.t0, tz)
        pos = days.index.get_indexer(calls.day)
        parts[term] = {"days": days, "calls": calls[pos >= 0], "pos": pos[pos >= 0]}
        x = days.iloc[pos[pos >= 0]]
        print(
            f"{term:10s} calls {len(x):3d} (dropped {int((pos < 0).sum())}), eligible days {len(days)} | "
            f"rise: calls {x.rise.mean():.1%}, all days {days.rise.mean():.1%} | "
            f"receipt>={RECEIPT_GWH}: calls {(x.receipt >= RECEIPT_GWH).mean():.1%}, "
            f"all {(days.receipt >= RECEIPT_GWH).mean():.1%} | median receipt: calls "
            f"{x.receipt.median():.0f}, all {days.receipt.median():.0f} GWh"
        )
        no_call = ~days.index.isin(calls.day) & ~days.index.isin(calls.day + pd.Timedelta("1D"))
        print(
            f"           GWh received per call {days.daily_receipt.sum() / max(len(x), 1):.0f}; "
            f"days with no call that day or the day before: {no_call.sum()}, "
            f"mean receipt {days.daily_receipt[no_call].mean():.0f} GWh/day against "
            f"{days.daily_receipt[~no_call].mean():.0f}"
        )
    rng = np.random.default_rng(SEED)
    use = [parts[t] for t in DECIDING]
    pos = [p["pos"] for p in use]
    n = sum(map(len, pos))
    for name, hit in (
        ("rise (decides)", lambda t: t.rise.to_numpy(bool)),
        (f"receipt >= {RECEIPT_GWH} GWh", lambda t: (t.receipt >= RECEIPT_GWH).to_numpy()),
    ):
        hits = [hit(p["days"]) for p in use]
        a = sum(h[c].sum() for h, c in zip(hits, pos, strict=True)) / n
        b = sum(h.mean() * len(c) for h, c in zip(hits, pos, strict=True)) / n
        null = shifted_shares(hits, pos, N_DRAWS, rng)
        p = (1 + int((null >= a - 1e-12).sum())) / (N_DRAWS + 1)
        print(
            f"POOLED {name}: A {a:.1%}, B {b:.1%}, lift {100 * (a - b):.1f} pts, p {p:.4f}, n {n}"
        )
    for t in DECIDING:
        p = parts[t]
        wk = pd.DataFrame(
            {
                "calls": pd.Series(1, index=p["calls"].day).groupby(level=0).sum(),
                "gwh": p["days"].daily_receipt,
            }
        )
        wk = wk.loc[wk.gwh.notna()].fillna(0).resample("W").agg(["sum", "count"])
        wk = wk[wk[("gwh", "count")] == 7]
        r = wk[("calls", "sum")].corr(wk[("gwh", "sum")])
        print(f"{t}: {len(wk)} full weeks, calls against receipts r = {r:.2f}")


if __name__ == "__main__":
    main()
