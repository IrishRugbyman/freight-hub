"""Out-of-time validation of the True ETA model (ROADMAP Phase 8).

The nightly scoreboard (``eta_model_metrics``) never had a clean out-of-time split:
the naive / route / physics rows are scored on a *random* 50% voyage split that is
interleaved in time with the voyages the interval was fitted on, and the ``ml`` row
is scored on the latest 25% of voyages by arrival, a window that moves every hour
and whose boundary is not tied to what the frozen model was trained on. This module
replaces both with one fixed, dated experiment:

1. Pick a cutoff. Everything that arrived before it is training data; everything
   that arrived on or after it is the test set, scored once, never fitted on.
2. Drop every sample whose track overlaps the 2026-08-06 to 2026-09-08 AIS outage
   (detected from the data, not hard-coded), and say how many that was.
3. Run the **same pipeline the weekly retrain runs** (``eta_ml.train_and_evaluate``)
   on the pre-cutoff samples only: 60/15/25 time-ordered voyage-grouped split,
   LightGBM quantile heads for both targets, split-conformal band, champion map
   decided on the pre-cutoff hold-out. Nothing is saved: ``persist`` is off and
   ``analytics/models/`` is never touched.
4. Score the test set with naive, naive+route, physics (interval fitted on the
   pre-cutoff samples) and the ML model, both as the scoreboard scores it
   (``ml_routed``: the default target in cells nothing was promoted in) and as it is
   *served* (``served``: ML only in promoted cells, physics elsewhere).
5. Write a small dated JSON the API serves (``app/static/eta_oot.json``).

Leakage controls beyond the split itself: the canal staging prior (Suez, Panama) is
re-measured from pre-cutoff transits only, and ``dest_queue_h`` is recomputed from it
for both halves; the stored column carries a figure measured over the whole history.

    ANALYTICS_DB=/path/to/freight_analytics.duckdb \\
        python -m analytics.eta_oot [--cutoff 2026-10-12] [--out PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import resource
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from analytics import eta_ml
from analytics.eta_backtest import _LEAD_LABELS, _metric_rows, lead_buckets
from analytics.eta_canal_queue import measure_canal_queue
from analytics.eta_labels import ANALYTICS_DB
from analytics.eta_physics import IntervalModel, vectorized_physics_p50
from analytics.eta_samples import _apply_dest_queue
from quant_lib.freight.eta import set_measured_staging

log = logging.getLogger(__name__)

DEFAULT_CUTOFF = "2026-10-12"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "app" / "static" / "eta_oot.json"

# A sample's features look back 6 h (trailing speed) and its label is only trusted
# once the arrival episode has closed, which the miner does after a 24 h silence
# (``eta_labels._CALL_GAP_H``). A sample is excluded when that whole window touches
# the outage, not only when its own fix does.
LOOKBACK_H = 6.0
LOOKAHEAD_H = 24.0
# An observation gap this long is an outage, not a quiet hour.
OUTAGE_MIN_GAP_H = 48.0

# A bucket is published only with at least this many samples AND this many distinct
# voyages. Samples are hourly fixes of one approach, so they are far from independent;
# the voyage count is the honest sample size.
MIN_SAMPLES = 1000
MIN_VOYAGES = 200

MODELS = ("naive", "naive+route", "physics_v1", "ml_routed", "served")
# (model, baseline) pairs whose median |err| difference gets a paired CI.
PAIRS = (
    ("served", "naive"),
    ("served", "physics_v1"),
    ("physics_v1", "naive"),
    ("ml_routed", "naive"),
)
N_BOOT = 200
_TTYPES = ("all", "chokepoint", "port")
_LEADS = ("all", *_LEAD_LABELS)


# ---------------------------------------------------------------------------
# Outage + split (pure)
# ---------------------------------------------------------------------------


def detect_outage(
    obs_hours: pd.Series, min_gap_h: float = OUTAGE_MIN_GAP_H
) -> tuple[pd.Timestamp, pd.Timestamp] | None:
    """The largest gap between consecutive observation times, if it exceeds ``min_gap_h``.

    ``obs_hours`` is any series of observation timestamps (distinct hours are enough).
    Returns ``(last observation before the gap, first observation after it)``, or None
    when the record has no gap that long.
    """
    ts = pd.Series(pd.to_datetime(obs_hours)).drop_duplicates().sort_values().reset_index(drop=True)
    if len(ts) < 2:
        return None
    gaps = ts.diff().dt.total_seconds() / 3600.0
    i = int(gaps.idxmax())
    if not gaps.iloc[i] > min_gap_h:
        return None
    return pd.Timestamp(ts.iloc[i - 1]), pd.Timestamp(ts.iloc[i])


def outage_overlap_mask(
    samples: pd.DataFrame,
    outage: tuple[pd.Timestamp, pd.Timestamp] | None,
    lookback_h: float = LOOKBACK_H,
    lookahead_h: float = LOOKAHEAD_H,
) -> np.ndarray:
    """True for samples whose track window ``[obs - lookback, arrival + lookahead]`` meets the outage."""
    if outage is None or samples.empty:
        return np.zeros(len(samples), dtype=bool)
    start, end = outage
    lo = samples["obs_ts"] - pd.Timedelta(hours=lookback_h)
    hi = samples["arrival_ts"] + pd.Timedelta(hours=lookahead_h)
    return ((lo < end) & (hi > start)).to_numpy()


def split_at_cutoff(
    samples: pd.DataFrame, cutoff: pd.Timestamp
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(train, test) by voyage arrival: strictly before the cutoff, and on or after it."""
    arrival = samples["arrival_ts"]
    return samples[arrival < cutoff], samples[arrival >= cutoff]


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def _interval_cols(interval: IntervalModel, p50: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Physics P10 / P90 from the residual-quantile interval (never below zero)."""
    lo_off, hi_off = interval.offsets_batch(p50)
    return np.maximum(0.0, p50 + lo_off), p50 + hi_off


def predictions(
    test: pd.DataFrame, model: eta_ml.ETAModel, interval: IntervalModel
) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """(p50, low, high) per model for every test row; NaN where a model has no estimate.

    ``ml_routed`` is what the nightly scoreboard calls ``ml``: each row takes the target
    its physics cell was promoted to, else the model's default target. ``served`` is what
    a user sees: ML only in promoted cells, physics (with its own interval) everywhere
    else.
    """
    n = len(test)
    nan = np.full(n, np.nan)
    sog = test["sog"].fillna(0.0).to_numpy(dtype=float)
    underway = (sog >= 1.0) & (sog > 0)
    gc = test["gc_dist_nm"].to_numpy(dtype=float)
    route = test["route_dist_nm"].to_numpy(dtype=float)
    route = np.where(np.isfinite(route), route, gc)
    with np.errstate(divide="ignore", invalid="ignore"):
        naive = np.where(underway, gc / sog, np.nan)
        routed = np.where(underway, route / sog, np.nan)

    phys = vectorized_physics_p50(test)
    p_lo, p_hi = _interval_cols(interval, phys)
    q = model.routed_quantiles(test, phys)

    cells = test["target_type"].astype(str) + "|" + pd.Series(lead_buckets(phys), index=test.index)
    promoted = cells.map({c: model.uses_ml(*c.split("|")) for c in cells.unique()}).to_numpy(
        dtype=bool
    )
    use_ml = promoted & np.isfinite(q[:, 1]) & np.isfinite(phys)
    return {
        "naive": (naive, nan, nan),
        "naive+route": (routed, nan, nan),
        "physics_v1": (phys, p_lo, p_hi),
        "ml_routed": (q[:, 1], q[:, 0], q[:, 2]),
        "served": (
            np.where(use_ml, q[:, 1], phys),
            np.where(use_ml, q[:, 0], p_lo),
            np.where(use_ml, q[:, 2], p_hi),
        ),
    }


def score_all(
    test: pd.DataFrame, preds: dict[str, tuple[np.ndarray, np.ndarray, np.ndarray]]
) -> tuple[dict[str, pd.DataFrame], int]:
    """Scored frame per model on the rows **every** model can score.

    Comparing models on different rows would flatter whichever drops the hard ones, so
    the common set is the intersection of finite P50s. Returns the frames and the number
    of test rows dropped for lack of a common estimate.
    """
    ok = np.ones(len(test), dtype=bool)
    for p50, _, _ in preds.values():
        ok &= np.isfinite(p50)
    common = test[ok]
    out = {}
    for name, (p50, lo, hi) in preds.items():
        out[name] = eta_ml._score_frame(common, p50[ok], lo[ok], hi[ok])
    return out, int((~ok).sum())


def _weighted_median(x_sorted: np.ndarray, w_sorted: np.ndarray) -> float:
    cs = np.cumsum(w_sorted)
    return float(x_sorted[min(int(np.searchsorted(cs, 0.5 * cs[-1])), x_sorted.size - 1)])


def voyage_bootstrap(
    abs_err: dict[str, np.ndarray],
    voyage: np.ndarray,
    pairs: tuple[tuple[str, str], ...] = PAIRS,
    n_boot: int = N_BOOT,
    seed: int = 0,
) -> dict:
    """Voyage-clustered bootstrap of the median |err| and of paired median differences.

    Whole voyages are resampled (multinomial weights over voyages), so the hourly
    fixes of one approach stay together and the interval is not the absurdly narrow one
    iid resampling of autocorrelated rows would give. All models share the same weights
    in a replicate, so a difference is a paired one. Returns
    ``{"med": {model: (lo, hi)}, "diff": {(a, b): (lo, hi)}}`` at 95%.
    """
    codes, inv = np.unique(voyage, return_inverse=True)
    n_v = codes.size
    rng = np.random.default_rng(seed)
    order = {m: np.argsort(e, kind="stable") for m, e in abs_err.items()}
    sorted_err = {m: abs_err[m][order[m]] for m in abs_err}
    reps = {m: np.empty(n_boot) for m in abs_err}
    for b in range(n_boot):
        w = rng.multinomial(n_v, np.full(n_v, 1.0 / n_v))[inv]
        for m in abs_err:
            reps[m][b] = _weighted_median(sorted_err[m], w[order[m]])

    def ci(x: np.ndarray) -> tuple[float, float]:
        return float(np.percentile(x, 2.5)), float(np.percentile(x, 97.5))

    return {
        "med": {m: ci(r) for m, r in reps.items()},
        "diff": {(a, b): ci(reps[a] - reps[b]) for a, b in pairs if a in reps and b in reps},
    }


def _bucket_col(scored: pd.DataFrame, basis: str) -> np.ndarray:
    col = scored["remaining_h"] if basis == "actual" else scored["pred_h"]
    return lead_buckets(col.to_numpy(dtype=float))


def _voyage_counts(scored: pd.DataFrame) -> dict[tuple[str, str, str], int]:
    """Distinct voyages and rows per (basis, lead, target_type), same grouping as ``_metric_rows``."""
    out: dict[tuple[str, str, str], int] = {}
    vid = scored["voyage_id"]
    ttype = scored["target_type"].astype(str)
    for tt in _TTYPES:
        m = np.ones(len(scored), dtype=bool) if tt == "all" else (ttype == tt).to_numpy()
        out[("all", "all", tt)] = int(vid[m].nunique())
        for basis in ("actual", "predicted"):
            b = _bucket_col(scored, basis)
            for lead in _LEAD_LABELS:
                g = m & (b == lead)
                out[(basis, lead, tt)] = int(vid[g].nunique()) if g.any() else 0
    return out


def _num(v) -> float | None:
    return None if v is None or not np.isfinite(v) else round(float(v), 4)


def build_rows(scored: dict[str, pd.DataFrame], run_ts: datetime) -> tuple[list[dict], list[dict]]:
    """The published table and the paired comparisons, with the publish floor applied.

    The common-row guarantee of ``score_all`` means every model has the same ``actual``
    buckets, so intervals on that basis are paired; the ``predicted`` basis (each model
    bucketed by its own served ETA) is point estimates only.
    """
    rows: list[dict] = []
    for model in MODELS:
        sc = scored[model]
        counts = _voyage_counts(sc)
        for r in _metric_rows(sc, model, run_ts):
            key = (r["lead_basis"], r["lead_bucket"], r["target_type"])
            n_v = counts.get(key, 0)
            ok = r["n"] >= MIN_SAMPLES and n_v >= MIN_VOYAGES
            rows.append(
                {
                    "model": model,
                    "lead_basis": r["lead_basis"],
                    "lead_bucket": r["lead_bucket"],
                    "target_type": r["target_type"],
                    "n": r["n"],
                    "n_voyages": n_v,
                    "published": ok,
                    "med_abs_err_h": _num(r["med_abs_err_h"]) if ok else None,
                    "bias_h": _num(r["bias_h"]) if ok else None,
                    "p90_abs_err_h": _num(r["p90_abs_err_h"]) if ok else None,
                    "interval_coverage": _num(r["interval_coverage"]) if ok else None,
                    "med_ci_lo": None,
                    "med_ci_hi": None,
                }
            )
    index = {(r["model"], r["lead_basis"], r["lead_bucket"], r["target_type"]): r for r in rows}

    base = scored[MODELS[0]]
    abs_err = {m: scored[m]["err_h"].abs().to_numpy() for m in MODELS}
    vid = base["voyage_id"].to_numpy()
    ttype = base["target_type"].astype(str).to_numpy()
    actual_b = _bucket_col(base, "actual")
    comparisons: list[dict] = []
    for tt in _TTYPES:
        for lead in _LEADS:
            mask = np.ones(len(base), dtype=bool)
            if tt != "all":
                mask &= ttype == tt
            if lead != "all":
                mask &= actual_b == lead
            basis = "all" if lead == "all" else "actual"
            ref = index[(MODELS[0], basis, lead, tt)] if mask.any() else None
            if ref is None or not ref["published"]:
                continue
            bs = voyage_bootstrap({m: e[mask] for m, e in abs_err.items()}, vid[mask])
            for m in MODELS:
                lo, hi = bs["med"][m]
                index[(m, basis, lead, tt)]["med_ci_lo"] = _num(lo)
                index[(m, basis, lead, tt)]["med_ci_hi"] = _num(hi)
            for (a, b), (lo, hi) in bs["diff"].items():
                ra, rb = index[(a, basis, lead, tt)], index[(b, basis, lead, tt)]
                comparisons.append(
                    {
                        "lead_bucket": lead,
                        "target_type": tt,
                        "model": a,
                        "baseline": b,
                        "n": ra["n"],
                        "n_voyages": ra["n_voyages"],
                        "delta_med_abs_err_h": _num(ra["med_abs_err_h"] - rb["med_abs_err_h"]),
                        "ci_lo": _num(lo),
                        "ci_hi": _num(hi),
                    }
                )
    return rows, comparisons


# ---------------------------------------------------------------------------
# Data + orchestration
# ---------------------------------------------------------------------------


def _iso(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%dT%H:%M:%S")


def _span(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"first_arrival": None, "last_arrival": None, "n_samples": 0, "n_voyages": 0}
    return {
        "first_arrival": _iso(df["arrival_ts"].min()),
        "last_arrival": _iso(df["arrival_ts"].max()),
        "n_samples": int(len(df)),
        "n_voyages": int(df["voyage_id"].nunique()),
    }


def _observation_hours(conn: duckdb.DuckDBPyConnection) -> pd.Series:
    return conn.execute(
        "SELECT DISTINCT date_trunc('hour', obs_ts) AS h FROM eta_samples ORDER BY h"
    ).df()["h"]


def _in_sample_scoreboard(conn: duckdb.DuckDBPyConnection) -> dict:
    """The live scoreboard rows (target_type all, actual-lead basis), for the side-by-side."""
    df = conn.execute(
        "SELECT m.model, m.lead_bucket, m.n, m.med_abs_err_h, m.bias_h, m.interval_coverage, "
        "       m.run_ts "
        "FROM eta_model_metrics m "
        "JOIN (SELECT model, max(run_ts) AS rt FROM eta_model_metrics GROUP BY model) l "
        "  ON m.model = l.model AND m.run_ts = l.rt "
        "WHERE m.target_type = 'all' AND m.lead_basis IN ('all', 'actual') "
        "ORDER BY m.model, m.lead_bucket"
    ).df()
    rows = [
        {
            "model": r["model"],
            "lead_bucket": r["lead_bucket"],
            "n": int(r["n"]),
            "med_abs_err_h": _num(r["med_abs_err_h"]),
            "bias_h": _num(r["bias_h"]),
            "interval_coverage": _num(r["interval_coverage"]),
        }
        for r in df.to_dict("records")
    ]
    return {
        "run_ts": _iso(df["run_ts"].max()) if not df.empty else None,
        "rows": rows,
    }


def run(
    cutoff: str = DEFAULT_CUTOFF,
    out: Path | None = DEFAULT_OUT,
    db_path: Path | None = None,
) -> dict:
    """Run the whole experiment against the analytics DB; write ``out`` unless it is None."""
    t0 = datetime.now(UTC)
    cut = pd.Timestamp(cutoff)
    conn = duckdb.connect(str(db_path or ANALYTICS_DB), read_only=True)
    try:
        outage = detect_outage(_observation_hours(conn))
        samples = eta_ml._load_samples(conn)
        canal = conn.execute(
            "SELECT target_id, voyage_id, is_canal, gc_dist_nm, sog, obs_ts, arrival_ts "
            "FROM eta_samples WHERE is_canal"
        ).df()
        in_sample = _in_sample_scoreboard(conn)
    finally:
        conn.close()
    if samples.empty:
        raise RuntimeError("eta_samples is empty; nothing to validate")
    if outage is None:
        raise RuntimeError("no AIS outage found in eta_samples; refusing to guess one")
    log.info("outage detected: %s to %s", outage[0], outage[1])

    total = _span(samples)
    drop = outage_overlap_mask(samples, outage)
    excluded = samples[drop]
    samples = samples[~drop].reset_index(drop=True)
    canal = canal[~outage_overlap_mask(canal, outage)]
    train, test = split_at_cutoff(samples, cut)
    del samples
    if test.empty or train.empty:
        raise RuntimeError(f"cutoff {cutoff} leaves an empty train or test set")
    if not test["arrival_ts"].min() > outage[1]:
        raise RuntimeError("test period is not entirely after the outage; move the cutoff later")

    # Canal staging from pre-cutoff transits only, then the feature recomputed for both halves.
    measured = measure_canal_queue(canal[canal["arrival_ts"] < cut])
    set_measured_staging(measured)
    del canal
    train = train.copy()
    test = test.copy()
    _apply_dest_queue(train)
    _apply_dest_queue(test)

    fit, cal, gate = eta_ml.time_voyage_split(train)
    spans = {"fit": _span(fit), "calibration": _span(cal), "gate_holdout": _span(gate)}
    del fit, cal, gate
    run_ts = t0.replace(tzinfo=None, microsecond=0)
    report = eta_ml.train_and_evaluate(None, persist=False, run_ts=run_ts, samples=train)
    model: eta_ml.ETAModel = report["model"]
    interval = IntervalModel().fit(train)
    train_span = _span(train)
    del train

    preds = predictions(test, model, interval)
    scored, n_dropped = score_all(test, preds)
    rows, comparisons = build_rows(scored, run_ts)
    test_span = _span(test)
    set_measured_staging(None)

    result = {
        "kind": "eta_oot",
        "label": (
            "Dated research result, not a live score. One out-of-time experiment: the weekly "
            "retrain pipeline trained on arrivals before the cutoff, scored once on arrivals "
            "after it. Re-run to refresh."
        ),
        "run_date": t0.strftime("%Y-%m-%d"),
        "run_ts": _iso(run_ts),
        "cutoff": _iso(cut),
        "pipeline": "analytics.eta_ml.train_and_evaluate (same code as freight-eta-retrain)",
        "train": {
            **train_span,
            "history_first_arrival": total["first_arrival"],
            "model_fit": spans,
        },
        "test": {**test_span, "n_scored": int(len(scored[MODELS[0]])), "n_dropped": n_dropped},
        "outage": {
            "start": _iso(outage[0]),
            "end": _iso(outage[1]),
            "detected_from": "largest gap between observations in eta_samples",
            "lookback_h": LOOKBACK_H,
            "lookahead_h": LOOKAHEAD_H,
            "excluded_samples": int(drop.sum()),
            "excluded_voyages": int(excluded["voyage_id"].nunique()),
            "excluded_before_outage": int((excluded["arrival_ts"] <= outage[0]).sum()),
            "excluded_after_outage": int((excluded["obs_ts"] >= outage[1]).sum()),
            "test_after_outage": True,
            "samples_before_exclusion": total["n_samples"],
        },
        "canal_staging_h": {k: round(v, 2) for k, v in measured.items()},
        "champion_map": report["champion_map"],
        "demoted": {k: round(float(v), 3) for k, v in report.get("demoted", {}).items()},
        "publish_floor": {"min_samples": MIN_SAMPLES, "min_voyages": MIN_VOYAGES},
        "bootstrap": {"resamples": N_BOOT, "unit": "voyage", "level": 0.95},
        "models": list(MODELS),
        "rows": rows,
        "comparisons": comparisons,
        "in_sample": in_sample,
        "notes": [
            "The ML row is computed like the nightly scoreboard's: the promoted target in promoted "
            "cells and the default target everywhere else. served is what a user sees: ML in "
            "promoted cells, physics elsewhere.",
            "All models are scored on the same rows, so their buckets and sample counts match.",
            "Samples are hourly fixes of an approach, so n overstates the evidence; the voyage "
            "count and the voyage-clustered interval are the honest sizes.",
            "Training reaches the end of the first three quarters of the pre-cutoff voyages, as "
            "the weekly retrain's production refit does; the last quarter is the promotion gate.",
        ],
        "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024),
        "wall_s": round((datetime.now(UTC) - t0).total_seconds()),
    }
    if out is not None:
        tmp = Path(f"{out}.tmp")
        tmp.write_text(json.dumps(result, indent=1) + "\n")
        os.replace(tmp, out)
        log.info("wrote %s", out)
    return result


def _print(result: dict) -> None:
    o = result["outage"]
    print(f"outage {o['start']} -> {o['end']}: excluded {o['excluded_samples']} samples")
    print(f"train {result['train']['first_arrival']} .. {result['train']['last_arrival']}")
    print(f"test  {result['test']['first_arrival']} .. {result['test']['last_arrival']}")
    for r in result["rows"]:
        if r["lead_basis"] in ("actual", "all") and r["target_type"] == "all":
            print(
                f"{r['model']:12s} {r['lead_bucket']:7s} n={r['n']:7d} v={r['n_voyages']:6d} "
                f"med={r['med_abs_err_h']} [{r['med_ci_lo']},{r['med_ci_hi']}] "
                f"bias={r['bias_h']} cov={r['interval_coverage']}"
            )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser(description="Out-of-time validation of the True ETA model")
    ap.add_argument("--cutoff", default=DEFAULT_CUTOFF, help="first test arrival (UTC date)")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--dry-run", action="store_true", help="print, do not write the JSON")
    args = ap.parse_args()
    _print(run(args.cutoff, None if args.dry_run else args.out))
