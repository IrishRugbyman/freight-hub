"""Phase 13 kill test: do barges bound above Kaub report shallower draughts when the Rhine is low?

Rule, fixed before any draught was compared with the river: ``docs/rhine/PREREG-barge-draught.md``.

Run: ``~/.local/bin/heavy .venv/bin/python -m scripts.rhine_barge_test``
"""

from __future__ import annotations

import hashlib
import json
import urllib.request
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from scipy import stats

BACKEND = Path(__file__).resolve().parents[1]
AIS_DB = BACKEND.parents[1] / "market-data/data/ais_positions.duckdb"
PREREG = BACKEND.parent / "docs/rhine/PREREG-barge-draught.md"
RWS_URL = (
    "https://ddapi20-waterwebservices.rijkswaterstaat.nl"
    "/ONLINEWAARNEMINGENSERVICES/OphalenWaarnemingen"
)
# Maritime identification digits: NL, BE, DE, LU, FR, CH
MIDS = (244, 245, 246, 205, 211, 218, 253, 226, 227, 228, 269)
UPPER = (
    r"MANNHEIM|DEMHG|LUDWIGSH|DELUH|KARLSRUHE|DEKAE|BASEL(?!L)|BASLE|CHBSL|BIRSFELD|WEIL AM|SPEYER|"
    r"WORMS|KEHL|STRASB|FRSXB|HEILBRONN|STUTTGART|HANAU|ASCHAFF|MULHOUSE|OTTMARS|FRANKFURT|GERNSHEIM|"
    r"GUSTAVSB|GINSHEIM|BREISACH|WIESBADEN|GERMERSH|MAINZ|W(?:OE|O|Ö)RTH|RHEINAU|OFFENBACH|"
    r"PLOCHINGEN|LAUTERBOURG|BINGEN"
)
LOWER = (
    r"DUISB|DEDUI|RUHRORT|KOELN|KOLN|COLOGNE|DECGN|NEUSS|DENSS|DUSSELD|DUESSELD|DEDUS|KREFELD|"
    r"EMMERICH|WESEL|WESSEL|LEVERK|GODORF|DORMAGEN|BONN|ANDERNACH|KOBLENZ|\bESSEN|GELSENK|DORTMUND|"
    r"MARL|BOTTROP|HAMM|LULSDORF|NIEHL|DINSLAKEN|WALSUM|ORSOY|UERDING"
)
TRIP_GAP_DAYS = 5
PERIODS = {"all": ("2026-06-10", "2026-12-16"), "to 4 Aug": ("2026-06-10", "2026-08-04")}
PERIODS["from 9 Sep"] = ("2026-09-09", "2026-12-16")


def destination_group(dest: pd.Series) -> pd.Series:
    """``upper`` (above Kaub), ``lower`` (Rhine and Ruhr below it) or ``other``."""
    return pd.Series(
        np.select(
            [dest.str.contains(UPPER), dest.str.contains(LOWER)], ["upper", "lower"], "other"
        ),
        index=dest.index,
    )


def build_trips(days: pd.DataFrame, key: str) -> pd.DataFrame:
    """Trips from daily rows (mmsi, d, draught, ``key``): a new key value or a long gap starts one.

    Keeps the largest draught of the last day.
    """
    x = days.groupby(["mmsi", "d", key], as_index=False).draught.max().sort_values(["mmsi", "d"])
    new = (
        (x.mmsi != x.mmsi.shift())
        | (x[key] != x[key].shift())
        | (x.d.diff().dt.days > TRIP_GAP_DAYS)
    )
    return x.groupby(new.cumsum()).last().reset_index(drop=True)


def slope_difference(
    y: np.ndarray, x: np.ndarray, vessel: np.ndarray, treated: np.ndarray, cluster: np.ndarray
) -> tuple[float, float, float, float]:
    """Slope of y on x within vessel, treated less control, with its cluster-robust error.

    Returns (difference, standard error, treated slope, control slope).
    """
    f = pd.DataFrame({"y": y, "x": x})
    f = f - f.groupby(vessel).transform("mean")
    design = np.column_stack([f.x * treated, f.x * ~treated])
    bread = np.linalg.inv(design.T @ design)
    beta = bread @ design.T @ f.y.to_numpy()
    score = design * (f.y.to_numpy() - design @ beta)[:, None]
    s = pd.DataFrame(score).groupby(cluster).sum().to_numpy()
    g = len(s)
    cov = bread @ (s.T @ s) @ bread * g / (g - 1)
    c = np.array([1.0, -1.0])
    return float(c @ beta), float(np.sqrt(c @ cov @ c)), float(beta[0]), float(beta[1])


def load_flow(first: str, last: str) -> pd.Series:
    """Measured Rhine flow at Lobith (m3/s), daily median on Dutch local days."""
    edges = [*pd.date_range(first, last, freq="15D"), pd.Timestamp(last) + pd.Timedelta("1D")]
    out = []
    for a, b in zip(edges, edges[1:], strict=False):
        body = {
            "Locatie": {"Code": "lobith.bovenrijn.tolkamer"},
            "AquoPlusWaarnemingMetadata": {
                "AquoMetadata": {"Compartiment": {"Code": "OW"}, "Grootheid": {"Code": "Q"}}
            },
            "Periode": {
                "Begindatumtijd": f"{a:%Y-%m-%d}T00:00:00.000+01:00",
                "Einddatumtijd": f"{b:%Y-%m-%d}T00:00:00.000+01:00",
            },
        }
        req = urllib.request.Request(
            RWS_URL, json.dumps(body).encode(), {"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            series = json.load(resp)["WaarnemingenLijst"]
        out += [
            (m["Tijdstip"], m["Meetwaarde"].get("Waarde_Numeriek"))
            for s in series
            if s["AquoMetadata"].get("ProcesType") == "meting"
            for m in s["MetingenLijst"]
        ]
    q = pd.DataFrame(out, columns=["t", "q"]).dropna()
    q = q[q.q.between(100, 20_000)]  # drops the service's missing-value codes
    day = pd.to_datetime(q.t, utc=True).dt.tz_convert("Europe/Amsterdam").dt.tz_localize(None)
    return q.groupby(day.dt.normalize()).q.median()


def load_barge_days() -> pd.DataFrame:
    """One row per barge, day, destination and draught in the ARA region."""
    with duckdb.connect() as con:
        con.execute("SET memory_limit='2GB'; SET threads=2")
        con.execute(f"ATTACH '{AIS_DB}' AS a (READ_ONLY)")
        df = con.execute(
            f"""WITH m AS (
                  SELECT mmsi FROM a.ais_snapshots WHERE mmsi // 1000000 IN {MIDS}
                  GROUP BY mmsi HAVING bool_and(region = 'ara') AND max(length_m) BETWEEN 60 AND 140)
                SELECT mmsi, CAST(snapshot_ts AS DATE) AS d, upper(trim(destination)) AS dest, draught,
                       any_value(kind) AS kind
                FROM a.ais_snapshots JOIN m USING (mmsi)
                WHERE destination IS NOT NULL AND trim(destination) <> ''
                  AND draught BETWEEN 0.5 AND 5
                  AND NOT CAST(snapshot_ts AS DATE) BETWEEN DATE '2026-08-05' AND DATE '2026-09-08'
                  AND CAST(snapshot_ts AS DATE) >= DATE '2026-06-10'
                GROUP BY ALL"""
        ).df()
    df["d"] = pd.to_datetime(df.d)
    return df


def effect(t: pd.DataFrame, flow: pd.Series, group: str) -> dict:
    """Extra draught (m) of ``group`` over the delta barges when flow doubles."""
    t = t[t.group.isin([group, "delta"])].assign(q=lambda f: f.d.map(flow)).dropna(subset=["q"])
    t = t[t.groupby("mmsi").d.transform("size") >= 2]
    week = t.d.dt.to_period("W").astype(str).to_numpy()
    d, se, up, ctl = slope_difference(
        t.draught.to_numpy(),
        np.log(t.q.to_numpy()),
        t.mmsi.to_numpy(),
        (t.group == group).to_numpy(),
        week,
    )
    k, g = np.log(2), len(set(week))
    hit = t[t.group == group]
    return {
        "effect_m": round(d * k, 3),
        "se": round(se * k, 3),
        "p": float(stats.t.sf(d / se, g - 1)),
        "group_m": round(up * k, 3),
        "delta_m": round(ctl * k, 3),
        "trips": len(hit),
        "barges": hit.mmsi.nunique(),
        "delta_trips": int((t.group == "delta").sum()),
        "weeks": g,
    }


def main() -> None:
    """Run the locked test and print every number the pre-registration asks for."""
    digest = hashlib.sha256(PREREG.read_bytes()).hexdigest()
    if digest != PREREG.with_suffix(".lock").read_text().split()[0]:
        raise SystemExit("pre-registration does not match its lock")
    flow = load_flow("2026-06-08", "2026-12-16")
    days = load_barge_days()
    days["group"] = destination_group(days.dest)
    rhine = set(days.loc[days.group != "other", "mmsi"])
    trips = pd.concat(
        [build_trips(days[days.group == g], "group") for g in ("upper", "lower")]
        + [build_trips(days[~days.mmsi.isin(rhine)], "dest").assign(group="delta")]
    )
    trips["kind"] = trips.mmsi.map(days.groupby("mmsi").kind.first())
    for name, (a, b) in PERIODS.items():
        print("UPPER", name, effect(trips[trips.d.between(a, b)], flow, "upper"))
    print("\nDeciding nothing:")
    print("lower Rhine and Ruhr", effect(trips, flow, "lower"))
    for kind in ("tanker", "bulk"):
        print(f"upper, {kind}", effect(trips[trips.kind == kind], flow, "upper"))
    own = trips.assign(q=trips.d.map(flow)).dropna(subset=["q"])
    key = [own.group, own.mmsi]
    own = own[own.groupby(key).d.transform("size") >= 2]
    key = [own.group, own.mmsi]
    own["change"] = own.draught - own.groupby(key).draught.transform("mean")
    band = pd.cut(own.q, [0, 600, 700, 900, 1200, 1600, 9999])
    print(
        own.groupby([band, "group"], observed=True).change.agg(["mean", "size"]).unstack().round(2)
    )
    still = own.groupby(["group", "mmsi"]).draught.nunique().eq(1).groupby("group").mean()
    print("share of barges that never change draught", still.round(2).to_dict())
    base = effect(trips, flow, "upper")["effect_m"]
    shifted = []
    for k in range(14, len(flow) - 13, 3):
        moved = pd.Series(np.roll(flow.to_numpy(), k), index=flow.index)
        shifted.append(effect(trips, moved, "upper")["effect_m"])
    print(
        f"shifted flow: {len(shifted)} shifts, range {min(shifted)} to {max(shifted)}, "
        f"{sum(s >= base for s in shifted)} as large as {base}"
    )


if __name__ == "__main__":
    main()
