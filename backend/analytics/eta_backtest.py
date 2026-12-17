"""Phase A scoring harness: score any ETA function against real arrivals.

Replays the approach track of every mined `eta_arrival` (from `ais_snapshots`),
samples observation fixes at ~1h cadence up to 72h before arrival, and scores a
caller-supplied `eta_fn(obs) -> hours` against the *actual* remaining time. The
naive baseline (`great_circle_dist / SOG`) is scored here and its lead-bucket x
target-type table is written to `eta_model_metrics` (model='naive') - the
committed reference every later phase must beat.

Leakage control: each arrival is a `voyage_id` (stable hash of
mmsi+target+arrival_ts); `voyage_split` partitions on that id so no voyage ever
straddles a train/test boundary. Buckets are by *actual* remaining time, never
by the prediction.

    python -m analytics.eta_backtest          # rebuild + print the naive table
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from analytics.eta_labels import (
    ANALYTICS_DB,
    ETA_SCHEMA,
    _default_ais_query,
    read_ais,
)
from quant_lib.freight import haversine_nm_vec

log = logging.getLogger(__name__)

# Observation sampling.
_MAX_LEAD_H = 72.0  # ignore fixes more than this long before arrival
_SAMPLE_CADENCE_H = 1.0  # thin the approach track to ~1 fix per hour

#: Width, in days of arrival time, of one track-loading chunk. Peak memory in
#: `build_samples` scales with this rather than with the length of collected
#: history, which is what stopped the hourly job being OOM-killed. Lower it if
#: the box shrinks; raising it buys very little, since the per-chunk load is
#: already a single ordered range scan.
_TRACK_CHUNK_DAYS = float(os.environ.get("FREIGHT_ETA_TRACK_CHUNK_DAYS", "7"))
_MIN_SOG_KN = 1.0  # a sample must be underway for a kinematic ETA

# Lead buckets keyed to the roadmap's table (by ACTUAL remaining time).
_LEAD_EDGES = [0.0, 6.0, 12.0, 24.0, 48.0, np.inf]
_LEAD_LABELS = ["0-6h", "6-12h", "12-24h", "24-48h", "48h+"]


def _bearing_vec(lats, lons, lat0: float, lon0: float) -> np.ndarray:
    """Initial great-circle bearing (deg, 0-360) from each (lat,lon) to (lat0,lon0).

    Vectorised twin of `quant_lib.freight.initial_bearing` for the sample build.
    The `approach_bearing` feature: the heading a vessel must take to the target.
    """
    phi1 = np.radians(np.asarray(lats, dtype=float))
    phi2 = np.radians(lat0)
    dlon = np.radians(lon0 - np.asarray(lons, dtype=float))
    y = np.sin(dlon) * np.cos(phi2)
    x = np.cos(phi1) * np.sin(phi2) - np.sin(phi1) * np.cos(phi2) * np.cos(dlon)
    return (np.degrees(np.arctan2(y, x)) + 360.0) % 360.0


def lead_bucket(remaining_h: float) -> str:
    """Return the lead-time bucket label for a lead time (hours)."""
    for i in range(len(_LEAD_LABELS)):
        if _LEAD_EDGES[i] <= remaining_h < _LEAD_EDGES[i + 1]:
            return _LEAD_LABELS[i]
    return _LEAD_LABELS[-1]


def lead_buckets(values) -> np.ndarray:
    """Vectorized :func:`lead_bucket` over an array of hours.

    `np.digitize` against the inner edges [6, 12, 24, 48] maps each value to its
    bucket index; non-finite or negative inputs fall into bucket 0. Used to label
    a whole scored frame at once by either the actual remaining time or the model's
    own predicted lead (the two conditioning bases of the accuracy scoreboard).
    """
    arr = np.asarray(values, dtype=float)
    idx = np.digitize(np.nan_to_num(arr, nan=0.0), _LEAD_EDGES[1:-1])
    idx = np.clip(idx, 0, len(_LEAD_LABELS) - 1)
    return np.asarray(_LEAD_LABELS, dtype=object)[idx]


def voyage_id(mmsi: int, target_id: str, arrival_ts) -> int:
    """Stable 63-bit voyage id = hash(mmsi, target_id, arrival_ts)."""
    ts = arrival_ts.isoformat() if hasattr(arrival_ts, "isoformat") else str(arrival_ts)
    key = f"{mmsi}|{target_id}|{ts}".encode()
    return int.from_bytes(hashlib.sha1(key).digest()[:8], "big") & ((1 << 63) - 1)


# ---------------------------------------------------------------------------
# Baseline ETA function
# ---------------------------------------------------------------------------


def naive_eta_fn(obs: dict) -> float:
    """Naive kinematic ETA: great-circle distance / instantaneous SOG (hours)."""
    sog = obs.get("sog") or 0.0
    if sog < _MIN_SOG_KN:
        return float("nan")
    return obs["gc_dist_nm"] / sog


def route_eta_fn(obs: dict) -> float:
    """Routing baseline ETA: sea-route distance / instantaneous SOG (hours).

    Identical to `naive_eta_fn` except it uses the distance ships actually sail
    (Phase B `route_dist_nm`) instead of the straight line. Isolating the distance
    fix this way is the cleanest demonstration that routing alone shrinks the
    long-haul bias. Falls back to the great-circle distance if a row was never
    routed (so it can never score worse than naive for lack of a value)."""
    sog = obs.get("sog") or 0.0
    if sog < _MIN_SOG_KN:
        return float("nan")
    dist = obs.get("route_dist_nm")
    if dist is None or not np.isfinite(dist):
        dist = obs["gc_dist_nm"]
    return dist / sog


# ---------------------------------------------------------------------------
# Approach-sample reconstruction
# ---------------------------------------------------------------------------


def load_arrivals(conn: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Every mined arrival with its target's position and type, as the sample build reads it."""
    conn.execute(ETA_SCHEMA)
    arrivals = conn.execute(
        "SELECT a.mmsi, a.target_id, a.arrival_ts, a.approach_start_ts, a.segment, a.laden, "
        "       t.lat AS t_lat, t.lon AS t_lon, t.target_type, t.is_canal "
        "FROM eta_arrivals a JOIN eta_targets t USING (target_id)"
    ).df()
    arrivals["arrival_ts"] = pd.to_datetime(arrivals["arrival_ts"])
    arrivals["approach_start_ts"] = pd.to_datetime(arrivals["approach_start_ts"])
    return arrivals


def iter_sample_chunks(
    conn: duckdb.DuckDBPyConnection, ais_query, arrivals: pd.DataFrame | None = None
):
    """Yield the per-observation sample table one arrival chunk at a time.

    ``arrivals`` limits the build to those (rows of :func:`load_arrivals`); default all.

    The streaming primitive behind :func:`build_samples`. Each yielded frame holds
    the rows of one `_TRACK_CHUNK_DAYS` slice of arrivals and is never empty;
    concatenating them in order is exactly the old whole-table frame. The daily
    job consumes the chunks directly (enrich, persist, accumulate) so it never
    holds a second copy of the table next to the one it scores: the concat of
    ~7M rows plus the `copy()` in route enrichment was the 4.9 GB peak of stage 7c.
    """
    if arrivals is None:
        arrivals = load_arrivals(conn)
    if arrivals.empty:
        return

    for chunk in _arrival_chunks(arrivals):
        track_by_mmsi = _load_tracks(ais_query, chunk)
        if not track_by_mmsi:
            continue
        frame = _samples_for_chunk(chunk, track_by_mmsi)
        del track_by_mmsi  # the frames are the memory; do not hold two chunks
        if not frame.empty:
            yield frame


def build_samples(
    conn: duckdb.DuckDBPyConnection,
    ais_query,
) -> pd.DataFrame:
    """Reconstruct the per-observation sample table from mined arrivals.

    For each arrival, pull its mmsi's fixes in [approach_start - margin,
    arrival], keep those within ~the target's approach window, thin to ~1h, and
    emit one row per observation with the actual `remaining_h` label and the
    great-circle distance to the target.
    """
    frames = list(iter_sample_chunks(conn, ais_query))
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]


def _arrival_chunks(arrivals: pd.DataFrame):
    """Yield arrivals in contiguous `_TRACK_CHUNK_DAYS` slices of arrival time.

    Why this exists: every arrival needs only its own trailing `_MAX_LEAD_H`
    (72h) of track, but the loader used to take the *minimum* arrival time over
    the whole table as its lower bound and scan from there. That bound only ever
    moves backwards as history accumulates, so the scan grew by a day for every
    day the collector ran while the data actually used stayed at 72h per
    arrival. By 2026-08 it was pulling all 25.2M snapshot rows into pandas to
    use 72-hour slices of them, and the job was OOM-killed every hour against
    its 5 GB cgroup - the same ratchet shape as the 2026-08-05 watermark bug,
    in a different place.

    Chunking bounds peak memory by the chunk width rather than by the length of
    history, and the total scanned rows stay the same. Output is unchanged: each
    arrival still sees its complete 72h window, because the chunk's track load
    extends `_MAX_LEAD_H` before the chunk's earliest arrival.
    """
    if arrivals.empty:
        return
    span = pd.Timedelta(days=_TRACK_CHUNK_DAYS)
    lo = arrivals["arrival_ts"].min()
    end = arrivals["arrival_ts"].max()
    while lo <= end:
        hi = lo + span
        chunk = arrivals[(arrivals["arrival_ts"] >= lo) & (arrivals["arrival_ts"] < hi)]
        if not chunk.empty:
            yield chunk
        lo = hi


def _load_tracks(ais_query, chunk: pd.DataFrame) -> dict[int, pd.DataFrame]:
    """Fixes for this chunk's vessels over this chunk's window, keyed by mmsi.

    Both bounds are pushed into SQL. The mmsi filter used to run in pandas after
    the load, which meant every vessel's rows were materialised only to throw
    most of them away.
    """
    mmsis = chunk["mmsi"].astype("int64").unique().tolist()
    if not mmsis:
        return {}
    lo = (chunk["arrival_ts"].min() - pd.Timedelta(hours=_MAX_LEAD_H)).to_pydatetime()
    hi = chunk["arrival_ts"].max().to_pydatetime()
    # mmsis come from the DB as int64 and are cast again here, so the inlined
    # list cannot carry anything but digits. DuckDB has no list-parameter form
    # that works across both the real and the test query helpers.
    in_list = ",".join(str(int(m)) for m in mmsis)
    tracks = read_ais(
        ais_query,
        "SELECT mmsi, snapshot_ts, lat, lon, sog, draught FROM ais_snapshots "
        f"WHERE snapshot_ts >= ? AND snapshot_ts <= ? AND mmsi IN ({in_list}) "
        "ORDER BY mmsi, snapshot_ts",
        [lo, hi],
    )
    if tracks.empty:
        return {}
    tracks["snapshot_ts"] = pd.to_datetime(tracks["snapshot_ts"])
    return {int(m): g for m, g in tracks.groupby("mmsi", sort=False)}


def _samples_for_chunk(chunk: pd.DataFrame, track_by_mmsi: dict[int, pd.DataFrame]) -> pd.DataFrame:
    """Per-observation frame for one chunk of arrivals. Pure; no I/O.

    Columnar: each arrival contributes whole arrays, concatenated once at the end.
    The earlier version appended one dict per observation and read six values per
    row through `Series.iloc`, which was the hot loop of stage 7c (millions of
    scalar pandas lookups) and held a Python dict per row until the chunk ended.
    The columns, their order and dtypes are unchanged;
    `tests/test_eta_sample_streaming.py` pins that against the row-wise original.
    """
    cols: dict[str, list] = {c: [] for c in _SAMPLE_COLS}
    for mmsi, mgrp in chunk.groupby("mmsi", sort=False):
        track = track_by_mmsi.get(int(mmsi))
        if track is None or track.empty:
            continue
        for arr in mgrp.itertuples():
            window = track[
                (track["snapshot_ts"] >= arr.arrival_ts - pd.Timedelta(hours=_MAX_LEAD_H))
                & (track["snapshot_ts"] <= arr.arrival_ts)
            ]
            if window.empty:
                continue
            remaining_h = (
                arr.arrival_ts - window["snapshot_ts"]
            ).dt.total_seconds().to_numpy() / 3600.0
            # Trailing 6h median SOG at each fix (denoised speed feature). Computed
            # on the full window (time-ordered) before thinning so the trailing
            # window sees every fix, not just the kept ~hourly ones.
            trail_full = window.set_index("snapshot_ts")["sog"].rolling("6h").median().to_numpy()
            # Thin to ~1 fix per cadence bucket (keep first fix in each bucket).
            bucket = np.floor(remaining_h / _SAMPLE_CADENCE_H).astype(int)
            keep = np.concatenate(([True], np.diff(bucket) != 0))
            # A fix at or after the arrival instant carries no lead time.
            keep &= remaining_h > 0
            if not keep.any():
                continue
            w = window[keep]
            rem = remaining_h[keep]
            lat = w["lat"].to_numpy(dtype=float)
            lon = w["lon"].to_numpy(dtype=float)
            sog = w["sog"].to_numpy(dtype=float)
            n = len(w)
            cols["voyage_id"].append(
                np.full(n, voyage_id(arr.mmsi, arr.target_id, arr.arrival_ts), dtype=np.int64)
            )
            cols["mmsi"].append(np.full(n, int(arr.mmsi), dtype=np.int64))
            cols["target_id"].extend([arr.target_id] * n)
            cols["target_type"].extend([arr.target_type] * n)
            cols["is_canal"].extend([bool(arr.is_canal)] * n)
            cols["arrival_ts"].extend([arr.arrival_ts.to_pydatetime()] * n)
            cols["obs_ts"].append(w["snapshot_ts"].to_numpy().astype("datetime64[us]"))
            cols["obs_lat"].append(lat)
            cols["obs_lon"].append(lon)
            cols["remaining_h"].append(rem)
            cols["gc_dist_nm"].append(haversine_nm_vec(lat, lon, arr.t_lat, arr.t_lon))
            cols["sog"].append(np.where(np.isnan(sog), 0.0, sog))
            cols["sog_trail6h"].append(trail_full[keep])
            cols["draught"].append(w["draught"].to_numpy(dtype=float))
            cols["approach_bearing"].append(_bearing_vec(lat, lon, arr.t_lat, arr.t_lon))
            cols["segment"].extend([str(arr.segment) if pd.notna(arr.segment) else None] * n)
            cols["laden"].extend([bool(arr.laden) if pd.notna(arr.laden) else None] * n)
            cols["lead_bucket"].extend(lead_buckets(rem).tolist())
    if not cols["voyage_id"]:
        return pd.DataFrame()
    return pd.DataFrame(
        {c: (np.concatenate(v) if c in _ARRAY_COLS else v) for c, v in cols.items()}
    )


# Column order of the sample frame, and which columns are accumulated as arrays.
# The rest are per-arrival constants repeated as Python lists, so pandas infers
# their dtype exactly as it did from the old list of row dicts (bool vs object
# for `laden`, str for the labels, datetime64 for the timestamps).
_SAMPLE_COLS = [
    "voyage_id",
    "mmsi",
    "target_id",
    "target_type",
    "is_canal",
    "arrival_ts",
    "obs_ts",
    "obs_lat",
    "obs_lon",
    "remaining_h",
    "gc_dist_nm",
    "sog",
    "sog_trail6h",
    "draught",
    "approach_bearing",
    "segment",
    "laden",
    "lead_bucket",
]
_ARRAY_COLS = frozenset(
    {
        "voyage_id",
        "mmsi",
        "obs_ts",
        "obs_lat",
        "obs_lon",
        "remaining_h",
        "gc_dist_nm",
        "sog",
        "sog_trail6h",
        "draught",
        "approach_bearing",
    }
)


# ---------------------------------------------------------------------------
# Split + scoring
# ---------------------------------------------------------------------------


def voyage_split(samples: pd.DataFrame, test_frac: float = 1.0, seed: int = 0):
    """Partition samples by voyage_id (no voyage crosses the boundary).

    Returns (train, test). For the naive baseline there is nothing to fit, so the
    default scores the full set as 'test'; later phases use a real fraction.
    """
    if samples.empty or test_frac >= 1.0:
        return samples.iloc[0:0], samples
    vids = np.array(sorted(samples["voyage_id"].unique()))
    rng = np.random.default_rng(seed)
    rng.shuffle(vids)
    n_test = int(round(len(vids) * test_frac))
    test_ids = set(vids[:n_test].tolist())
    is_test = samples["voyage_id"].isin(test_ids)
    return samples[~is_test], samples[is_test]


def voyage_test_mask(samples: pd.DataFrame, test_frac: float, seed: int = 0) -> np.ndarray:
    """Boolean row mask of `voyage_split`'s test half, without materialising either half.

    A caller that holds a large frame can fit on ``samples[~mask]`` and score on
    ``samples[mask]`` one after the other, so only one half is ever copied at a time.
    Same voyages, same seed, same rows as `voyage_split`, which keeps its own copy of
    the draw so the test pinning the two together has an independent reference.
    """
    if samples.empty:
        return np.zeros(0, dtype=bool)
    if test_frac >= 1.0:
        return np.ones(len(samples), dtype=bool)
    vids = np.array(sorted(samples["voyage_id"].unique()))
    rng = np.random.default_rng(seed)
    rng.shuffle(vids)
    n_test = int(round(len(vids) * test_frac))
    test_ids = set(vids[:n_test].tolist())
    return samples["voyage_id"].isin(test_ids).to_numpy()


def _metric_rows(scored: pd.DataFrame, model: str, run_ts: datetime) -> list[dict]:
    """Aggregate signed/abs error into the lead-bucket x target-type table.

    Per-lead-bucket rows are emitted under two conditioning bases:
    ``lead_basis='actual'`` buckets by the true remaining time (the roadmap's
    original framing) and ``lead_basis='predicted'`` buckets by the model's own
    served ETA. The two disagree sharply at long lead because conditioning a
    signed-error mean on either variable induces a regression-to-the-mean gradient
    in opposite directions; serving both keeps that selection artifact visible
    rather than hiding it behind one scary -50h number. The unconditional
    (``lead_bucket='all'``) rollups are basis-independent and tagged ``'all'``.
    """
    out: list[dict] = []
    if scored.empty:
        return out

    scored = scored.assign(
        _lead_actual=lead_buckets(scored["remaining_h"].to_numpy(dtype=float)),
        _lead_pred=lead_buckets(scored["pred_h"].to_numpy(dtype=float)),
    )

    def agg(g: pd.DataFrame, lead: str, ttype: str, basis: str) -> dict:
        err = g["err_h"].to_numpy()
        abs_err = np.abs(err)
        actual = g["remaining_h"].to_numpy()
        mape = (
            float(np.median(abs_err[actual > 0] / actual[actual > 0]))
            if (actual > 0).any()
            else float("nan")
        )
        cov = g["covered"].dropna()
        return {
            "run_ts": run_ts,
            "model": model,
            "lead_bucket": lead,
            "target_type": ttype,
            "lead_basis": basis,
            "n": int(len(g)),
            "med_abs_err_h": float(np.median(abs_err)),
            "bias_h": float(np.median(err)),
            "mape": mape,
            "p90_abs_err_h": float(np.percentile(abs_err, 90)),
            "interval_coverage": float(cov.mean()) if not cov.empty else float("nan"),
        }

    # Unconditional rollups (basis-independent): per target type + overall.
    for ttype in ["chokepoint", "port"]:
        sub = scored[scored["target_type"] == ttype]
        if not sub.empty:
            out.append(agg(sub, "all", ttype, "all"))
    out.append(agg(scored, "all", "all", "all"))

    # Per-lead-bucket rows under each conditioning basis.
    for basis, col in (("actual", "_lead_actual"), ("predicted", "_lead_pred")):
        for ttype in ["chokepoint", "port"]:
            sub = scored[scored["target_type"] == ttype]
            for lead in _LEAD_LABELS:
                g = sub[sub[col] == lead]
                if not g.empty:
                    out.append(agg(g, lead, ttype, basis))
        for lead in _LEAD_LABELS:
            g = scored[scored[col] == lead]
            if not g.empty:
                out.append(agg(g, lead, "all", basis))
    return out


def _apply_eta_fn(samples: pd.DataFrame, eta_fn, has_interval: bool) -> pd.DataFrame:
    """Run eta_fn over every row of samples; return the scored frame.

    The returned frame has ``pred_h``, ``err_h``, and ``covered`` columns added.
    Rows where the model returned NaN are dropped (e.g. vessel not underway).
    This is extracted from ``score()`` so both aggregate and per-target metrics
    can share one ETA-function pass over the full sample set.
    """
    preds, lows, highs = [], [], []
    for obs in samples.to_dict("records"):
        res = eta_fn(obs)
        if isinstance(res, dict):
            preds.append(res.get("p50", float("nan")))
            lows.append(res.get("low", float("nan")))
            highs.append(res.get("high", float("nan")))
        else:
            preds.append(float(res))
            lows.append(float("nan"))
            highs.append(float("nan"))

    scored = samples.copy()
    scored["pred_h"] = preds
    scored["_lo"] = lows
    scored["_hi"] = highs
    scored = scored[np.isfinite(scored["pred_h"])].copy()
    if scored.empty:
        return scored
    scored["err_h"] = scored["pred_h"] - scored["remaining_h"]
    if has_interval:
        scored["covered"] = (
            (scored["remaining_h"] >= scored["_lo"]) & (scored["remaining_h"] <= scored["_hi"])
        ).astype(float)
    else:
        scored["covered"] = np.nan
    return scored


def score(
    samples: pd.DataFrame,
    eta_fn,
    model: str,
    run_ts: datetime | None = None,
    has_interval: bool = False,
) -> pd.DataFrame:
    """Score `eta_fn` over `samples`, return the metric table (not yet persisted).

    `eta_fn(obs) -> hours` (NaN to skip a sample, e.g. not underway). If
    `has_interval`, the harness expects `eta_low_h`/`eta_high_h` from eta_fn via
    a dict return; the naive baseline has no interval so coverage is NaN.
    """
    run_ts = run_ts or datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    if samples.empty:
        return pd.DataFrame()
    scored = _apply_eta_fn(samples, eta_fn, has_interval)
    if scored.empty:
        return pd.DataFrame()
    return pd.DataFrame(_metric_rows(scored, model, run_ts))


def _metric_rows_by_target(scored: pd.DataFrame, model: str, run_ts: datetime) -> list[dict]:
    """Compute per-target_id accuracy metrics from a pre-scored frame."""
    out: list[dict] = []
    if scored.empty or "target_id" not in scored.columns:
        return out
    for target_id, g in scored.groupby("target_id"):
        err = g["err_h"].to_numpy()
        abs_err = np.abs(err)
        actual = g["remaining_h"].to_numpy()
        mape = (
            float(np.median(abs_err[actual > 0] / actual[actual > 0]))
            if (actual > 0).any()
            else float("nan")
        )
        cov = g["covered"].dropna()
        out.append(
            {
                "run_ts": run_ts,
                "model": model,
                "target_id": str(target_id),
                "n": int(len(g)),
                "med_abs_err_h": float(np.median(abs_err)),
                "bias_h": float(np.median(err)),
                "mape": mape,
                "p90_abs_err_h": float(np.percentile(abs_err, 90)),
                "interval_coverage": float(cov.mean()) if not cov.empty else float("nan"),
            }
        )
    return out


_TARGET_METRICS_SCHEMA = """
CREATE TABLE IF NOT EXISTS eta_metrics_by_target (
    run_ts            TIMESTAMP,
    model             VARCHAR,
    target_id         VARCHAR,
    n                 INTEGER,
    med_abs_err_h     DOUBLE,
    bias_h            DOUBLE,
    mape              DOUBLE,
    p90_abs_err_h     DOUBLE,
    interval_coverage DOUBLE,
    PRIMARY KEY (run_ts, model, target_id)
);
"""


def score_by_target(
    samples: pd.DataFrame,
    eta_fn,
    model: str,
    run_ts: datetime | None = None,
    has_interval: bool = False,
) -> list[dict]:
    """Score eta_fn and return per-target metric rows (not yet persisted)."""
    run_ts = run_ts or datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    if samples.empty:
        return []
    scored = _apply_eta_fn(samples, eta_fn, has_interval)
    if scored.empty:
        return []
    return _metric_rows_by_target(scored, model, run_ts)


def write_metrics_by_target(conn: duckdb.DuckDBPyConnection, metrics: list[dict]) -> None:
    """Persist per-target metric rows into eta_metrics_by_target."""
    conn.execute(_TARGET_METRICS_SCHEMA)
    rows = [
        (
            r["run_ts"],
            r["model"],
            r["target_id"],
            r["n"],
            r["med_abs_err_h"],
            r["bias_h"],
            r["mape"],
            r["p90_abs_err_h"],
            r["interval_coverage"],
        )
        for r in metrics
    ]
    conn.executemany(
        "INSERT OR REPLACE INTO eta_metrics_by_target "
        "(run_ts, model, target_id, n, med_abs_err_h, bias_h, "
        " mape, p90_abs_err_h, interval_coverage) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )


# Columns `_metric_rows` / `_metric_rows_by_target` read from a scored frame, besides the
# pred_h / err_h / covered that scoring adds.
_METRIC_COLS = ("target_id", "target_type", "remaining_h")


def score_vectorized(
    samples: pd.DataFrame,
    model: str,
    run_ts: datetime,
    interval=None,  # eta_physics.IntervalModel | None
) -> tuple[pd.DataFrame, list[dict]]:
    """Score a model using vectorized numpy/pandas ops; return (agg, per_target).

    Equivalent to ``score() + score_by_target()`` but in a single data pass,
    avoiding the Python-loop overhead of ``_apply_eta_fn``. Handles the three
    built-in model keys: 'naive', 'naive+route', and 'physics_v1'.

    Returns a tuple of:
    - aggregate metric DataFrame (same schema as ``score()``)
    - per-target metric list (same schema as ``score_by_target()``)
    """
    if samples.empty:
        return pd.DataFrame(), []

    sog = samples["sog"].fillna(0.0).to_numpy(dtype=float)
    underway = sog >= _MIN_SOG_KN

    if model == "naive":
        gc = samples["gc_dist_nm"].to_numpy(dtype=float)
        pred_h = np.where(underway & (sog > 0), gc / sog, np.nan)
        has_interval = False

    elif model == "naive+route":
        route = samples["route_dist_nm"].to_numpy(dtype=float)
        gc = samples["gc_dist_nm"].to_numpy(dtype=float)
        dist = np.where(np.isfinite(route), route, gc)
        pred_h = np.where(underway & (sog > 0), dist / sog, np.nan)
        has_interval = False

    elif model == "physics_v1":
        from analytics.eta_physics import vectorized_physics_p50

        pred_h = vectorized_physics_p50(samples)
        has_interval = interval is not None and interval.fitted

    else:
        raise ValueError(f"score_vectorized: unknown model '{model}'")

    # Only the finite rows, and only the columns the metric tables read: copying the
    # whole frame first held a second full-width copy of the test half per model.
    finite = np.isfinite(pred_h)
    if not finite.any():
        return pd.DataFrame(), []
    keep_cols = [c for c in _METRIC_COLS if c in samples.columns]
    scored = samples.loc[finite, keep_cols].copy()
    scored["pred_h"] = pred_h[finite]

    scored["err_h"] = scored["pred_h"] - scored["remaining_h"]

    if has_interval:
        p50_np = scored["pred_h"].to_numpy(dtype=float)
        lo_off, hi_off = interval.offsets_batch(p50_np)
        scored["_lo"] = np.maximum(0.0, p50_np + lo_off)
        scored["_hi"] = p50_np + hi_off
        scored["covered"] = (
            (scored["remaining_h"] >= scored["_lo"]) & (scored["remaining_h"] <= scored["_hi"])
        ).astype(float)
    else:
        scored["covered"] = np.nan

    agg = pd.DataFrame(_metric_rows(scored, model, run_ts))
    per_tgt = _metric_rows_by_target(scored, model, run_ts)
    return agg, per_tgt


def _ensure_lead_basis(conn: duckdb.DuckDBPyConnection) -> None:
    """Migrate a pre-`lead_basis` eta_model_metrics table in place, once.

    The hourly build seeds its scratch DB by copying the live one forward, so a
    table created under the old schema keeps its old four-column PK and lacks
    ``lead_basis`` even after ``CREATE TABLE IF NOT EXISTS`` runs. Recreate it with
    the new PK, tagging existing rows: the unconditional rollups
    (``lead_bucket='all'``) become ``lead_basis='all'`` and every other historical
    row was bucketed by actual remaining time, so it becomes ``lead_basis='actual'``.
    History (69+ scored runs) is preserved verbatim.
    """
    cols = [d[0] for d in conn.execute("SELECT * FROM eta_model_metrics LIMIT 0").description]
    if "lead_basis" in cols:
        return
    conn.execute("ALTER TABLE eta_model_metrics RENAME TO _eta_model_metrics_legacy")
    conn.execute(
        """
        CREATE TABLE eta_model_metrics (
            run_ts TIMESTAMP, model VARCHAR, lead_bucket VARCHAR, target_type VARCHAR,
            lead_basis VARCHAR, n INTEGER, med_abs_err_h DOUBLE, bias_h DOUBLE,
            mape DOUBLE, p90_abs_err_h DOUBLE, interval_coverage DOUBLE,
            PRIMARY KEY (run_ts, model, lead_bucket, target_type, lead_basis)
        )
        """
    )
    conn.execute(
        "INSERT INTO eta_model_metrics "
        "SELECT run_ts, model, lead_bucket, target_type, "
        "  CASE WHEN lead_bucket = 'all' THEN 'all' ELSE 'actual' END AS lead_basis, "
        "  n, med_abs_err_h, bias_h, mape, p90_abs_err_h, interval_coverage "
        "FROM _eta_model_metrics_legacy"
    )
    conn.execute("DROP TABLE _eta_model_metrics_legacy")


def write_metrics(conn: duckdb.DuckDBPyConnection, metrics: pd.DataFrame) -> None:
    """Persist a metric table into eta_model_metrics (idempotent per run_ts)."""
    conn.execute(ETA_SCHEMA)
    _ensure_lead_basis(conn)
    for r in metrics.to_dict("records"):
        conn.execute(
            "INSERT OR REPLACE INTO eta_model_metrics "
            "(run_ts, model, lead_bucket, target_type, lead_basis, n, med_abs_err_h, "
            " bias_h, mape, p90_abs_err_h, interval_coverage) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                r["run_ts"],
                r["model"],
                r["lead_bucket"],
                r["target_type"],
                r.get("lead_basis", "actual"),
                r["n"],
                r["med_abs_err_h"],
                r["bias_h"],
                r["mape"],
                r["p90_abs_err_h"],
                r["interval_coverage"],
            ],
        )


# Committed reference artifact (the analytics DuckDB itself is gitignored).
_BASELINE_DIR = Path(__file__).resolve().parent / "baselines"


def export_baseline(metrics: pd.DataFrame, model: str) -> Path:
    """Write a model's metric table to a committed CSV reference artifact."""
    _BASELINE_DIR.mkdir(parents=True, exist_ok=True)
    path = _BASELINE_DIR / f"eta_{model}_baseline.csv"
    cols = [
        "model",
        "target_type",
        "lead_bucket",
        "n",
        "med_abs_err_h",
        "bias_h",
        "mape",
        "p90_abs_err_h",
        "interval_coverage",
    ]
    # The committed reference snapshot is the by-actual scoreboard (its original
    # framing); keep the predicted-basis rows out of the frozen CSV.
    if "lead_basis" in metrics.columns:
        metrics = metrics[metrics["lead_basis"].isin(["actual", "all"])]
    out = metrics[cols].copy()
    for c in ["med_abs_err_h", "bias_h", "mape", "p90_abs_err_h", "interval_coverage"]:
        out[c] = out[c].round(3)
    out.to_csv(path, index=False)
    log.info("wrote baseline artifact %s", path)
    return path


def _print_table(metrics: pd.DataFrame) -> None:
    if metrics.empty:
        print("(no samples - eta_arrivals empty? run analytics.eta_labels first)")
        return
    cols = [
        "model",
        "target_type",
        "lead_bucket",
        "n",
        "med_abs_err_h",
        "bias_h",
        "mape",
        "p90_abs_err_h",
    ]
    show = metrics[cols].copy()
    for c in ["med_abs_err_h", "bias_h", "mape", "p90_abs_err_h"]:
        show[c] = show[c].round(2)
    print(show.to_string(index=False))


def run() -> pd.DataFrame:
    """Standalone entry: rebuild the naive baseline table and persist it."""
    conn = duckdb.connect(str(ANALYTICS_DB))
    try:
        samples = build_samples(conn, _default_ais_query)
        log.info("built %d approach samples", len(samples))
        _, test = voyage_split(samples)  # naive: score the full set
        metrics = score(test, naive_eta_fn, model="naive")
        write_metrics(conn, metrics)
    finally:
        conn.close()
    if not metrics.empty:
        export_baseline(metrics, "naive")
    _print_table(metrics)
    return metrics


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    argparse.ArgumentParser(description="Score the naive ETA baseline").parse_args()
    run()
