"""The chance that a vessel reaches the target its ETA is for (docs/eta/ROADMAP.md, E5).

An ETA answers "when, if it goes there". Most guessed ports are never reached, so the time
alone misleads. This module gives each served ETA a probability that **the vessel is seen
arriving at that target before the call's deadline** (`eta_ledger.expires_after_h`: twice the
predicted time, at least 24 h of grace). An arrival our AIS does not hear counts as none, so at
ports we hear badly the figure is below the true chance.

It is not the destination predictor's `prob`. That one is trained on voyages that did arrive
and sums to 1 over a ship's shortlist, so it assumes the right port is on the list.

**Model**: a ridge logistic regression on facts known at issue, fitted on settled ledger calls.
Walked forward it was better calibrated than LightGBM, which overstated passages. What carries it
is whether the crew's reported port agrees with the target: guessed ports were reached 59% of the
time when it did and 3% when the crew reported somewhere else (2026-11-09 to 12-13).

**Frozen, like the gate**: the fit is a committed file (`app/static/eta_arrival_prob.json`),
rewritten only by `python -m analytics.eta_arrival_prob`, so a nightly run cannot move it.
Training and serving go through the same `features`, which reads only what was known at issue.

The probability is shown and logged (`p_arrive`). It never changes which ETA is served or
logged, so the locked test of `docs/eta/PREREG-gate.md` is not affected.

Known limit: the ledger logs the first call per lead bucket, so a ship that lingers in a bucket for
several nights is scored with a fit that saw only first calls.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from app.ports import call_kind_of

from analytics import eta_destinations, eta_gate, eta_ledger
from analytics.destination_resolver import _GAZETTEER, SAME_PORT_NM
from analytics.destination_resolver import resolve as resolve_destination
from analytics.eta_backtest import lead_bucket
from analytics.eta_labels import (
    _PORT_MIN_DWELL_H,
    _PORT_MIN_STOP_FIXES,
    _PORT_REACH_NM,
    _PORT_STOP_SOG_KN,
    _STOP_SPELL_GAP_H,
    read_ais,
)
from quant_lib.freight import haversine_nm_vec

log = logging.getLogger(__name__)

PROB_FILE = Path(__file__).resolve().parents[1] / "app" / "static" / "eta_arrival_prob.json"

KINDS = ("candidate", "passage", "reported_destination")
#: Ridge penalty on standardised features, and the weight (in calls) of the prior in target rates.
RIDGE = 3.0
SHRINK_CALLS = 20.0
#: Groups of ships for the target rates a call is trained on.
FOLDS = 10
#: Settled calls needed before a night is scored in the walk-forward.
MIN_TRAIN = 2000
#: Arrivals count as history only once a nightly pass could have mined them.
_MINED_LAG = pd.Timedelta(hours=6)
_TRACK_WINDOW = pd.Timedelta(hours=3)
#: A course needs this much movement over the track window.
_MIN_MOVE_NM = 1.0
_RATE_CLIP = (0.002, 0.998)

_CALL_COLS = [
    "mmsi",
    "issued_at",
    "target_id",
    "kind",
    "naive_h",
    "route_dist_nm",
    "gc_dist_nm",
    "target_lat",
    "target_lon",
]


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------


def _bearing(lat1, lon1, lat2, lon2) -> np.ndarray:
    """Initial great-circle bearing in degrees, elementwise."""
    p1, p2, dl = np.radians(lat1), np.radians(lat2), np.radians(lon2 - lon1)
    y = np.sin(dl) * np.cos(p2)
    x = np.cos(p1) * np.sin(p2) - np.sin(p1) * np.cos(p2) * np.cos(dl)
    return np.degrees(np.arctan2(y, x)) % 360.0


def _tracks(calls: pd.DataFrame, ais_query) -> pd.DataFrame:
    """First and last position and last reported destination over `_TRACK_WINDOW` before issue."""
    cols = ["mmsi", "issued_at", "lat", "lon", "lat0", "lon0", "reported"]
    frames = []
    for t, g in calls.groupby("issued_at"):
        df = ais_query(
            "SELECT mmsi, arg_max(lat, snapshot_ts) AS lat, arg_max(lon, snapshot_ts) AS lon, "
            "arg_min(lat, snapshot_ts) AS lat0, arg_min(lon, snapshot_ts) AS lon0, "
            "arg_max(destination, snapshot_ts) AS reported FROM ais_snapshots "
            "WHERE snapshot_ts BETWEEN ? AND ? AND mmsi IN (SELECT UNNEST(?::BIGINT[])) "
            "GROUP BY mmsi",
            [t - _TRACK_WINDOW, t, sorted({int(m) for m in g["mmsi"]})],
        )
        if df is not None and not df.empty:
            frames.append(df.assign(issued_at=t))
    return pd.concat(frames)[cols] if frames else pd.DataFrame(columns=cols)


def reported_relation(reported, lat, lon, target_lat, target_lon) -> list[str]:
    """'match', 'elsewhere' or 'none' per call: where the crew says it goes against the target."""
    seen: dict[tuple, object] = {}
    out = []
    for text, la, lo, tla, tlo in zip(reported, lat, lon, target_lat, target_lon, strict=True):
        if not isinstance(text, str) or not text.strip() or pd.isna(la) or pd.isna(lo):
            out.append("none")
            continue
        key = (text, round(la), round(lo))
        if key not in seen:
            seen[key] = resolve_destination(text, la, lo)
        port = seen[key]
        if port is None:
            out.append("none")
            continue
        d = haversine_nm_vec(np.array([tla]), np.array([tlo]), port.lat, port.lon)[0]
        out.append("match" if d <= SAME_PORT_NM else "elsewhere")
    return out


def _counts_before(arrivals: pd.DataFrame, keys: list[str], wanted, before) -> np.ndarray:
    """Arrivals per key strictly before each instant."""
    wanted = list(wanted)
    # One group per ship that ever arrived anywhere: keep only the ones asked about.
    for i, col in enumerate(keys):
        arrivals = arrivals[arrivals[col].isin({w[i] for w in wanted})]
    by = {k: np.sort(v.to_numpy()) for k, v in arrivals.groupby(keys)["arrival_ts"]}
    return np.array(
        [
            int(np.searchsorted(by[k], b)) if k in by else 0
            for k, b in zip(wanted, before, strict=True)
        ],
        dtype=float,
    )


def features(calls: pd.DataFrame, arrivals: pd.DataFrame, ais_query) -> pd.DataFrame:
    """What was known at issue about each call, one row per row of ``calls`` in the same order.

    ``calls``: `_CALL_COLS`, with ``issued_at`` in naive UTC. ``arrivals``: every mined arrival
    (mmsi, target_id, arrival_ts naive UTC); only those before issue are used.
    """
    d = calls[_CALL_COLS].reset_index(drop=True)
    d["issued_at"] = pd.to_datetime(d["issued_at"]).astype("datetime64[us]")
    tr = _tracks(d, ais_query)
    tr["issued_at"] = pd.to_datetime(tr["issued_at"]).astype("datetime64[us]")
    d = d.merge(tr.astype({"mmsi": "int64"}), on=["mmsi", "issued_at"], how="left")
    num = ["lat", "lon", "lat0", "lon0", "target_lat", "target_lon"]
    d[num] = d[num].astype(float)

    moved = haversine_nm_vec(
        d["lat0"].to_numpy(), d["lon0"].to_numpy(), d["lat"].to_numpy(), d["lon"].to_numpy()
    )
    course = _bearing(d["lat0"], d["lon0"], d["lat"], d["lon"])
    to_target = _bearing(d["lat"], d["lon"], d["target_lat"], d["target_lon"])
    off = np.abs(to_target - course) % 360.0
    off = np.where(moved >= _MIN_MOVE_NM, np.minimum(off, 360.0 - off), np.nan)

    arr = arrivals.assign(arrival_ts=pd.to_datetime(arrivals["arrival_ts"]))
    before = (d["issued_at"] - _MINED_LAG).to_numpy()
    pair = list(zip(d["mmsi"], d["target_id"], strict=True))
    month_ago = before - np.timedelta64(30, "D")
    return pd.DataFrame(
        {
            "kind": d["kind"],
            "target_id": d["target_id"],
            "relation": reported_relation(
                d["reported"], d["lat"], d["lon"], d["target_lat"], d["target_lon"]
            ),
            "naive_h": d["naive_h"].astype(float),
            "detour": d["route_dist_nm"].astype(float)
            / d["gc_dist_nm"].astype(float).clip(lower=1.0),
            "off_course": off,
            "visits_here": _counts_before(arr, ["mmsi", "target_id"], pair, before),
            "visits_all": _counts_before(arr, ["mmsi"], [(m,) for m in d["mmsi"]], before),
            "target_30d": _counts_before(arr, ["target_id"], [(t,) for t in d["target_id"]], before)
            - _counts_before(arr, ["target_id"], [(t,) for t in d["target_id"]], month_ago),
        }
    )


def design(f: pd.DataFrame, target_rate: np.ndarray) -> pd.DataFrame:
    """The regression's columns. ``target_rate``: share of past calls for this target reached."""
    lead = np.log1p(f["naive_h"].fillna(200.0).clip(0.0, 400.0))
    passage = (f["kind"] == "passage").astype(float)
    out = {f"kind_{k}": (f["kind"] == k).astype(float) for k in KINDS}
    for rel in ("match", "elsewhere"):
        hit = (f["relation"] == rel).astype(float)
        out[f"crew_{rel}"] = hit
        out[f"crew_{rel}_x_passage"] = hit * passage
        out[f"crew_{rel}_x_guess"] = hit * (f["kind"] == "candidate")
    rate = np.clip(np.asarray(target_rate, dtype=float), *_RATE_CLIP)
    out |= {
        "log_lead": lead,
        "log_lead_sq": lead**2,
        "log_lead_x_passage": lead * passage,
        "log_detour": np.log(f["detour"].fillna(1.0).clip(1.0, 10.0)),
        "off_course": f["off_course"].fillna(45.0) / 90.0,
        "no_course": f["off_course"].isna().astype(float),
        "log_visits_here": np.log1p(f["visits_here"]),
        "visit_share": f["visits_here"] / (f["visits_all"] + 2.0),
        "log_target_30d": np.log1p(f["target_30d"]),
        "logit_target_rate": np.log(rate / (1.0 - rate)),
    }
    return pd.DataFrame(out, index=f.index).astype(float)


# ---------------------------------------------------------------------------
# Fit and predict
# ---------------------------------------------------------------------------


def ridge_logit(x: np.ndarray, y: np.ndarray, penalty: float = RIDGE) -> np.ndarray:
    """Weights of a ridge logistic regression, intercept first and unpenalised (Newton)."""
    a = np.column_stack([np.ones(len(x)), x])
    r = np.eye(a.shape[1]) * penalty
    r[0, 0] = 0.0
    w = np.zeros(a.shape[1])
    for _ in range(100):
        p = 1.0 / (1.0 + np.exp(-a @ w))
        h = p * (1.0 - p) + 1e-9
        step = np.linalg.solve(a.T @ (a * h[:, None]) + r, a.T @ (y - p) - r @ w)
        w += step
        if np.abs(step).max() < 1e-8:
            return w
    raise RuntimeError("ridge_logit did not converge")


def _rates_from_other_ships(
    f: pd.DataFrame, y: pd.Series, vessel: np.ndarray, kind_rate: pd.Series
) -> np.ndarray:
    """Each call's target rate, from the calls of ships in the other `FOLDS` - 1 groups.

    Leaving out only the call itself would leak: an arrival then lowers its own rate, and the fit
    reads the outcome back from it.
    """
    fold = pd.factorize(np.asarray(vessel))[0] % FOLDS
    key = [f["kind"], f["target_id"]]
    total, n = (y.groupby(key).transform(how) for how in ("sum", "size"))
    own = y.groupby([*key, pd.Series(fold, index=f.index)])
    s, m = total - own.transform("sum"), n - own.transform("size")
    return ((s + SHRINK_CALLS * f["kind"].map(kind_rate)) / (m + SHRINK_CALLS)).to_numpy()


def fit(f: pd.DataFrame, y: np.ndarray, vessel: np.ndarray) -> dict:
    """Fit on settled calls: ``f`` from `features`, ``y`` 1 where ``vessel`` was seen arriving."""
    y = np.asarray(y, dtype=float)
    s = pd.Series(y, index=f.index)
    kind_rate = s.groupby(f["kind"]).mean()
    x = design(f, _rates_from_other_ships(f, s, vessel, kind_rate))
    mean, sd = x.mean(), x.std(ddof=0).replace(0.0, 1.0)
    w = ridge_logit(((x - mean) / sd).to_numpy(), y)
    g = s.groupby([f["kind"], f["target_id"]])
    shrunk = (g.sum() + SHRINK_CALLS * g.sum().index.get_level_values(0).map(kind_rate)) / (
        g.size() + SHRINK_CALLS
    )
    return {
        "columns": list(x.columns),
        "mean": mean.tolist(),
        "sd": sd.tolist(),
        "intercept": float(w[0]),
        "weights": w[1:].tolist(),
        "kind_rate": {str(k): float(v) for k, v in kind_rate.items()},
        "target_rate": {
            str(k): {str(t): round(float(v), 5) for (_, t), v in grp.items()}
            for k, grp in shrunk.groupby(level=0)
        },
    }


def predict(model: dict, f: pd.DataFrame) -> np.ndarray:
    """Probability of a seen arrival per row of ``f``."""
    overall = float(np.mean(list(model["kind_rate"].values())))
    rate = np.array(
        [
            model["target_rate"].get(k, {}).get(t, model["kind_rate"].get(k, overall))
            for k, t in zip(f["kind"], f["target_id"], strict=True)
        ],
        dtype=float,
    )
    x = design(f, rate)[model["columns"]].to_numpy()
    z = (x - np.array(model["mean"])) / np.array(model["sd"])
    return 1.0 / (1.0 + np.exp(-(model["intercept"] + z @ np.array(model["weights"]))))


# ---------------------------------------------------------------------------
# Serving
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def load_model(path: Path = PROB_FILE) -> dict:
    """The committed fit."""
    return json.loads(path.read_text())


def load_arrivals(conn: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Every mined arrival, ports, chokepoints and reported destinations alike."""
    eta_destinations.ensure_schema(conn)
    return conn.execute(eta_ledger._ALL_ARRIVALS).df()


def attach(
    conn: duckdb.DuckDBPyConnection, preds: pd.DataFrame, ais_query, model: dict | None = None
) -> pd.DataFrame:
    """``preds`` with `p_arrive` filled where an arrival could be seen, else left empty.

    Never raises: the probability is an addition, and losing it must not cost the ETAs.
    """
    out = preds.assign(p_arrive=np.nan, p_arrive_version=None)
    if preds.empty:
        return out
    try:
        model = model or load_model()
        seen = out["target_id"].astype(str).isin(eta_ledger.scorable_target_ids(conn)).to_numpy()
        if not seen.any():
            return out
        calls = pd.DataFrame(
            {
                "mmsi": out["mmsi"].astype("int64"),
                "issued_at": out["as_of"],
                "target_id": out["target_id"].astype(str),
                "kind": [call_kind_of(t) for t in out["target_type"]],
                "naive_h": out["eta_naive_h"],
                "route_dist_nm": out["route_dist_nm"],
                "gc_dist_nm": out["gc_dist_nm"],
                "target_lat": out["target_lat"],
                "target_lon": out["target_lon"],
            }
        )[seen]
        p = predict(model, features(calls, load_arrivals(conn), ais_query))
        out.loc[seen, "p_arrive"] = np.round(p, 4)
        out.loc[seen, "p_arrive_version"] = f"logit-{model['fitted_on']}"
        log.info("eta arrival prob: %d of %d ETAs, mean %.2f", seen.sum(), len(out), p.mean())
        return out
    except Exception as exc:  # noqa: BLE001 - see the docstring
        log.warning("eta arrival prob: skipped: %s", exc, exc_info=True)
        return preds.assign(p_arrive=np.nan, p_arrive_version=None)


# ---------------------------------------------------------------------------
# Settled calls and the walk-forward
# ---------------------------------------------------------------------------


def settled_calls(
    ledger_rows: pd.DataFrame, coords: dict[str, tuple[float, float]], scored_through: datetime
) -> pd.DataFrame:
    """Ledger calls whose deadline had passed at ``scored_through``, with the outcome in ``y``.

    Arrivals settle at once and misses only at the deadline, so taking every settled call would
    overstate the rate. Calls are kept or dropped on the deadline alone.
    """
    rows = []
    for r in ledger_rows.to_dict("records"):
        p, o = r["prediction"], r["outcome"] or {}
        issued = eta_ledger._utc(r["issued_at"])
        deadline = issued + timedelta(hours=float(p["expires_after_h"]))
        target = str(r["target"])
        if deadline >= eta_ledger._utc(scored_through) or not o or target not in coords:
            continue
        chain = p.get("model_p50_h")
        rows.append(
            {
                "mmsi": int(r["subject"]),
                "issued_at": issued.replace(tzinfo=None),
                "deadline": deadline.replace(tzinfo=None),
                "target_id": target,
                "kind": call_kind_of(p.get("target_type")),
                "naive_h": p.get("naive_h"),
                "chain_h": p["p50_h"] if chain is None else chain,
                "route_dist_nm": p.get("route_dist_nm"),
                "gc_dist_nm": p.get("gc_dist_nm"),
                "target_lat": coords[target][0],
                "target_lon": coords[target][1],
                "y": int(o.get("status") == "arrived"),
            }
        )
    return pd.DataFrame(rows)


def walk_forward(calls: pd.DataFrame, f: pd.DataFrame, min_train: int = MIN_TRAIN) -> pd.DataFrame:
    """Each issue night scored by a fit on calls whose deadline had passed before that night.

    Adds ``p`` and ``p_base``, the past arrival rate of the same kind and lead. Nights with fewer
    than ``min_train`` settled calls behind them are dropped.
    """
    lead = pd.Series(
        [lead_bucket(h) if np.isfinite(h) else "48h+" for h in f["naive_h"]], index=f.index
    )
    out = []
    for t, te in calls.groupby("issued_at"):
        past = (calls["deadline"] < t).to_numpy()
        if past.sum() < min_train:
            continue
        y = calls.loc[past, "y"]
        rates = y.groupby([f.loc[past, "kind"], lead[past]]).agg(["sum", "size"])
        at = pd.MultiIndex.from_arrays([f.loc[te.index, "kind"], lead[te.index]])
        cell = rates.reindex(at).fillna(0.0).to_numpy()
        base = (cell[:, 0] + SHRINK_CALLS * y.mean()) / (cell[:, 1] + SHRINK_CALLS)
        model = fit(f[past], y.to_numpy(), calls.loc[past, "mmsi"].to_numpy())
        out.append(te.assign(p=predict(model, f.loc[te.index]), p_base=base))
    return pd.concat(out) if out else calls.iloc[:0].assign(p=[], p_base=[])


_BINS = np.array([0.0, 0.05, 0.1, 0.2, 0.35, 0.5, 0.65, 0.8, 0.9, 1.0])


def reliability(p: np.ndarray, y: np.ndarray) -> list[dict]:
    """Stated probability against the share that arrived, by band of stated probability."""
    which = np.clip(np.digitize(p, _BINS[1:-1]), 0, len(_BINS) - 2)
    return [
        {
            "lo": float(_BINS[b]),
            "hi": float(_BINS[b + 1]),
            "n": int((which == b).sum()),
            "stated": round(float(p[which == b].mean()), 4),
            "arrived": round(float(y[which == b].mean()), 4),
        }
        for b in range(len(_BINS) - 1)
        if (which == b).any()
    ]


def _boot_by_vessel(value: np.ndarray, vessel: np.ndarray, n_boot: int = 4000) -> list[float]:
    """95% interval of a mean, resampling vessels."""
    g = pd.DataFrame({"v": vessel, "x": value}).groupby("v")["x"].agg(["sum", "size"]).to_numpy()
    rng = np.random.default_rng(eta_gate.SEED)
    pick = rng.integers(0, len(g), size=(n_boot, len(g)))
    m = g[pick, 0].sum(axis=1) / g[pick, 1].sum(axis=1)
    return [round(float(q), 4) for q in np.quantile(m, [0.025, 0.975])]


def score(oof: pd.DataFrame) -> dict:
    """Brier score against the baseline, calibration error and reliability for a set of calls."""
    p, b, y = (oof[c].to_numpy(dtype=float) for c in ("p", "p_base", "y"))
    diff = (p - y) ** 2 - (b - y) ** 2
    rel = reliability(p, y)
    return {
        "n": len(oof),
        "n_vessels": int(oof["mmsi"].nunique()),
        "arrival_rate": round(float(y.mean()), 4),
        "brier": round(float(((p - y) ** 2).mean()), 4),
        "brier_baseline": round(float(((b - y) ** 2).mean()), 4),
        "brier_diff_ci": _boot_by_vessel(diff, oof["mmsi"].to_numpy()),
        "calibration_error": round(
            sum(r["n"] * abs(r["stated"] - r["arrived"]) for r in rel) / len(oof), 4
        ),
        "reliability": rel,
    }


# ---------------------------------------------------------------------------
# Wrong port against wrong time
# ---------------------------------------------------------------------------

#: How long after issue the next port call is looked for.
NEXT_CALL_DAYS = 7


def port_stops(
    ais_query, mmsis: list[int], lo: datetime, hi: datetime, watched: pd.DataFrame
) -> pd.DataFrame:
    """Every port call of ``mmsis`` in [lo, hi), from received positions: mmsi, arrival_ts, lat, lon.

    The stop rule of `eta_arrivals`, without its rings. The mined tables cannot serve as truth here:
    they hold a reported port only for ships already called there, so 20% of next calls were missing
    and 5.5% were given to a later port (CHANGELOG 2026-12-22).
    A stop inside the ring of a ``watched`` port (lat, lon, reach_nm) takes that port's position;
    any other counts when a seaport is within `_PORT_REACH_NM`, which leaves out ships drifting.
    """
    days = pd.date_range(pd.Timestamp(lo).normalize(), hi, freq="D")
    fixes = [
        read_ais(
            ais_query,
            "SELECT mmsi, pos_ts, any_value(lat) AS lat, any_value(lon) AS lon, "
            "any_value(sog) AS sog FROM ais_snapshots WHERE snapshot_ts >= ? AND snapshot_ts < ? "
            "AND pos_ts IS NOT NULL AND mmsi IN (SELECT UNNEST(?::BIGINT[])) GROUP BY mmsi, pos_ts",
            [d.to_pydatetime(), (d + pd.Timedelta(days=1)).to_pydatetime(), mmsis],
        )
        for d in days
    ]
    # A silent ship's last position is repeated the next day.
    t = pd.concat(fixes).drop_duplicates(["mmsi", "pos_ts"])
    t = t.sort_values(["mmsi", "pos_ts"], ignore_index=True)
    slow = t["sog"] <= _PORT_STOP_SOG_KN  # a missing speed is not stopped
    silent = t["pos_ts"].diff() > pd.Timedelta(hours=_STOP_SPELL_GAP_H)
    new_spell = (t["mmsi"] != t["mmsi"].shift()) | ~slow.shift(fill_value=False) | silent
    s = (
        t[slow]
        .groupby(new_spell.cumsum()[slow])
        .agg(
            mmsi=("mmsi", "first"),
            arrival_ts=("pos_ts", "first"),
            last=("pos_ts", "last"),
            n=("pos_ts", "size"),
            lat=("lat", "median"),
            lon=("lon", "median"),
        )
    )
    long_enough = s["last"] - s["arrival_ts"] >= pd.Timedelta(hours=_PORT_MIN_DWELL_H)
    s = s[long_enough & (s["n"] >= _PORT_MIN_STOP_FIXES)]
    sea = pd.read_csv(_GAZETTEER).dropna(subset=["lat", "lon"])
    w_lat, w_lon, w_reach = (watched[c].to_numpy(float) for c in ("lat", "lon", "reach_nm"))
    s_lat, s_lon = sea["lat"].to_numpy(float), sea["lon"].to_numpy(float)
    rows = []
    for r in s.itertuples():
        lat, lon = float(r.lat), float(r.lon)
        dist = haversine_nm_vec(w_lat, w_lon, lat, lon)
        dist = np.where(dist <= w_reach, dist, np.inf)
        if len(dist) and np.isfinite(dist.min()):
            lat, lon = w_lat[dist.argmin()], w_lon[dist.argmin()]
        elif haversine_nm_vec(s_lat, s_lon, lat, lon).min() > _PORT_REACH_NM:
            continue
        rows.append((int(r.mmsi), r.arrival_ts, lat, lon))
    return pd.DataFrame(rows, columns=["mmsi", "arrival_ts", "lat", "lon"])


def next_port_call(oof: pd.DataFrame, stops: pd.DataFrame) -> pd.DataFrame:
    """Per (mmsi, issued_at) with port calls: the first of ``stops`` (`port_stops`) after issue."""
    nights = oof.loc[oof["kind"] != "passage", ["mmsi", "issued_at"]].drop_duplicates()
    by = {m: g.sort_values("arrival_ts") for m, g in stops.groupby("mmsi")}
    rows = []
    for r in nights.itertuples(index=False):
        g = by.get(r.mmsi)
        if g is None:
            continue
        lo = r.issued_at + eta_ledger.OBSERVABLE_LEAD
        hit = g[
            (g["arrival_ts"] >= lo)
            & (g["arrival_ts"] <= r.issued_at + timedelta(days=NEXT_CALL_DAYS))
        ]
        if hit.empty:
            continue
        first = hit.iloc[0]
        actual = (first["arrival_ts"] - r.issued_at).total_seconds() / 3600.0
        rows.append((r.mmsi, r.issued_at, first["lat"], first["lon"], actual))
    return pd.DataFrame(rows, columns=["mmsi", "issued_at", "true_lat", "true_lon", "actual_h"])


def end_to_end(oof: pd.DataFrame, stops: pd.DataFrame, position: pd.DataFrame) -> dict:
    """Error of the top port's ETA against the error had the port been known, same ship-nights.

    The pick is the port with the highest `p`, or, for comparison, the nearest one. The time is the
    one the gate serves. With the port known, it is the served time if that port was among the
    calls, else distance / speed to it. ``stops``: `port_stops`. ``position``: lat, lon, sog per
    (mmsi, issued_at).
    """
    kept = eta_gate.kept_cases(eta_gate.load_gate())
    calls = oof[oof["kind"] != "passage"].copy()
    naive = calls["naive_h"].astype(float).fillna(np.nan)
    use_chain = [
        eta_gate.source_of(k, h, kept) == eta_gate.CHAIN
        for k, h in zip(calls["kind"], naive, strict=True)
    ]
    calls["served_h"] = np.where(use_chain, calls["chain_h"].astype(float), naive)
    truth = next_port_call(oof, stops).merge(position, on=["mmsi", "issued_at"])
    d = calls.merge(truth, on=["mmsi", "issued_at"])
    d["right"] = (
        haversine_nm_vec(
            d["target_lat"].to_numpy(float),
            d["target_lon"].to_numpy(float),
            d["true_lat"].to_numpy(float),
            d["true_lon"].to_numpy(float),
        )
        <= SAME_PORT_NM
    )
    key = ["mmsi", "issued_at"]
    known = d[d["right"]].sort_values("p", ascending=False).drop_duplicates(key)
    known = known.set_index(key)["served_h"]
    out: dict = {
        "ship_nights": len(calls.drop_duplicates(key)),
        "ship_nights_with_a_port_call": len(d.drop_duplicates(key)),
        "true_port_listed": round(float(d.groupby(key)["right"].max().mean()), 4),
        "next_call_days": NEXT_CALL_DAYS,
    }
    for name, by, asc in (("likeliest", "p", False), ("nearest", "gc_dist_nm", True)):
        pick = d.sort_values(by, ascending=asc).drop_duplicates(key).set_index(key)
        gc = haversine_nm_vec(
            pick["lat"].to_numpy(float),
            pick["lon"].to_numpy(float),
            pick["true_lat"].to_numpy(float),
            pick["true_lon"].to_numpy(float),
        )
        fallback = pd.Series(gc / pick["sog"].clip(lower=1.0).to_numpy(), index=pick.index)
        known_h = known.reindex(pick.index).fillna(fallback)
        err = (pick["served_h"] - pick["actual_h"]).abs()
        err_known = (known_h - pick["actual_h"]).abs()
        right = pick["right"].to_numpy()
        vessel = pick.index.get_level_values(0).to_numpy()
        out[name] = {
            "right_port": round(float(right.mean()), 4),
            "right_port_ci": _boot_by_vessel(right.astype(float), vessel),
            "end_to_end_med_abs_err_h": round(float(err.median()), 2),
            "known_port_med_abs_err_h": round(float(err_known.median()), 2),
            "med_abs_err_when_right_h": round(float(err[right].median()), 2),
            "med_abs_err_when_wrong_h": round(float(err[~right].median()), 2),
            "right_and_within_6h": round(float((right & (err <= 6.0)).mean()), 4),
            "mean_err_cost_of_wrong_port_h": round(float((err - err_known).mean()), 2),
            "mean_err_cost_ci": _boot_by_vessel((err - err_known).to_numpy(), vessel),
        }
    return out


# ---------------------------------------------------------------------------
# Making the fit
# ---------------------------------------------------------------------------


def run(
    issued_before: datetime, fitted_on: str | None = None, end_to_end_only: bool = False
) -> dict:
    """Fit on the live ledger's calls issued before ``issued_before`` and write `PROB_FILE`.

    ``end_to_end_only`` rewrites that block alone, on the calls the committed fit was made on: the
    fit, which serving reads, and the walk-forward stay as they are.
    """
    from analytics.eta_labels import ANALYTICS_DB, _default_ais_query
    from analytics.eta_ledger_heard import OUT, SIGNAL_RULE_FROM

    committed = json.loads(PROB_FILE.read_text()) if end_to_end_only else {}
    if end_to_end_only:
        issued_before = datetime.fromisoformat(committed["calls_until"]) + timedelta(seconds=1)
    conn = duckdb.connect(str(ANALYTICS_DB), read_only=True)
    try:
        targets = conn.execute(
            "SELECT target_id, lat, lon, reach_nm, true AS is_port FROM eta_destination_targets "
            "UNION ALL SELECT target_id, lat, lon, reach_nm, target_type <> 'chokepoint' "
            "FROM eta_targets"
        ).df()
        arrivals = conn.execute(eta_ledger._ALL_ARRIVALS).df()
    finally:
        conn.close()
    coords = {str(r.target_id): (float(r.lat), float(r.lon)) for r in targets.itertuples()}
    heard = json.loads(OUT.read_text())["ledger_ids"]
    rows = eta_ledger._loader().load_scored("freight", since=SIGNAL_RULE_FROM, include_ids=heard)
    rows = rows[pd.to_datetime(rows["issued_at"], utc=True) < eta_ledger._utc(issued_before)]
    # The last pass settled calls up to the AIS data it had, a little before it ran.
    through = pd.Timestamp(rows["scored_at"].max()) - timedelta(hours=2)
    calls = settled_calls(rows, coords, through)
    f = features(calls, arrivals, _default_ais_query)
    log.info("%d settled calls, %d issue times", len(calls), calls["issued_at"].nunique())
    oof = walk_forward(calls, f)

    pos = _tracks(calls, _default_ais_query)[["mmsi", "issued_at", "lat", "lon"]]
    sog = (calls["gc_dist_nm"].astype(float) / calls["naive_h"].astype(float)).rename("sog")
    speed = calls[["mmsi", "issued_at"]].assign(sog=sog).groupby(["mmsi", "issued_at"]).median()
    pos = pos.merge(speed.reset_index(), on=["mmsi", "issued_at"])
    stops = port_stops(
        _default_ais_query,
        sorted({int(m) for m in oof["mmsi"]}),
        oof["issued_at"].min(),
        oof["issued_at"].max() + timedelta(days=NEXT_CALL_DAYS),
        targets[targets["is_port"]],
    )
    e2e = end_to_end(oof, stops, pos)
    if end_to_end_only:
        out = {**committed, "end_to_end": e2e}
    else:
        out = {
            "fitted_on": fitted_on or datetime.now(UTC).date().isoformat(),
            "calls_from": calls["issued_at"].min().isoformat(),
            "calls_until": calls["issued_at"].max().isoformat(),
            "n_calls": len(calls),
            **fit(f, calls["y"].to_numpy(), calls["mmsi"].to_numpy()),
            "walk_forward": {
                "nights_from": oof["issued_at"].min().isoformat(),
                "nights_until": oof["issued_at"].max().isoformat(),
                "all": score(oof),
                "by_kind": {k: score(g) for k, g in oof.groupby("kind")},
                "crew_agreement": [
                    {
                        "kind": str(k),
                        "relation": str(r),
                        "n": len(g),
                        "arrived": round(float(g.mean()), 4),
                    }
                    for (k, r), g in calls["y"].groupby([f["kind"], f["relation"]])
                ],
            },
            "end_to_end": e2e,
        }
    PROB_FILE.write_text(json.dumps(out, indent=1) + "\n")
    load_model.cache_clear()
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser(description="Fit the probability that a served target is reached")
    ap.add_argument(
        "--issued-before",
        type=datetime.fromisoformat,
        default=datetime.now(UTC).replace(tzinfo=None),
        help="use only calls issued before this UTC time (default: now)",
    )
    ap.add_argument(
        "--end-to-end-only",
        action="store_true",
        help="rewrite only the wrong-port score, on the committed fit's calls; the fit stays",
    )
    args = ap.parse_args()
    result = run(args.issued_before, end_to_end_only=args.end_to_end_only)
    print(json.dumps({k: result[k] for k in ("n_calls", "walk_forward", "end_to_end")}, indent=1))
    print({c: round(w, 2) for c, w in zip(result["columns"], result["weights"], strict=True)})
