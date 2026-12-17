"""Phase B of the True ETA build: the `eta_samples` training table.

Phase A mined ground-truth *arrivals* and scored a naive baseline by replaying
approach tracks in memory. Phase B turns those replays into a persisted,
feature-bearing table - one row per (approach, observation) - and adds the first
real feature: the sea-route distance a vessel must still sail (`route_dist_nm`),
alongside the great-circle distance kept as both baseline and feature.

Pipeline:

  1. `eta_backtest.build_samples` reconstructs the per-observation rows (label
     `remaining_h`, `gc_dist_nm`, `sog`, `voyage_id`, obs lat/lon, ...).
  2. `enrich_routes` adds `route_dist_nm` + `route_method` via the memoized
     `RouteCache` (snap each fix to a 0.25 deg cell, route once per cell/target).
  3. `persist_samples` writes the whole frame to `eta_samples`.
  4. `score_baselines` re-runs the harness for `model='naive'` and the new
     `model='naive+route'`, proving the distance fix on long-haul targets.

Phase C fills the still-NULL feature columns (`sog_trail6h`, `service_speed`,
`draught`, `dest_queue_h`, `approach_bearing`); the table is created with them now
so no schema migration is needed later. Sole writer is the analytics job.

    python -m analytics.eta_samples     # backfill eta_samples + re-score baselines
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import logging
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from analytics import eta_backtest as bt
from analytics import memtrace
from analytics.eta_labels import ANALYTICS_DB, _default_ais_query
from analytics.eta_physics import IntervalModel
from analytics.eta_routing import GRID_DEG as ROUTE_CACHE_GRID
from analytics.eta_routing import ROUTE_CACHE_SCHEMA, RouteCache
from quant_lib.freight import (
    DEFAULT_SERVICE_SPEED,
    SEGMENT_SERVICE_SPEED,
    haversine_nm,
    haversine_nm_vec,
)
from quant_lib.freight.eta import (
    _BALLAST_FACTOR,
    _LADEN_FACTOR,
    CANAL_STAGING_BAND_NM,
)

log = logging.getLogger(__name__)

# Full Phase-B+C column set. Phase B populates the distance/context columns; the
# feature columns left NULL here are filled in Phase C (created now to avoid a
# later ALTER). voyage_id is the train/test split unit (no voyage crosses it).
ETA_SAMPLES_SCHEMA = (
    ROUTE_CACHE_SCHEMA
    + """
CREATE TABLE IF NOT EXISTS eta_samples (
    voyage_id        BIGINT,
    mmsi             BIGINT,
    target_id        VARCHAR,
    arrival_ts       TIMESTAMP,
    obs_ts           TIMESTAMP,
    obs_lat          DOUBLE,
    obs_lon          DOUBLE,
    remaining_h      DOUBLE,           -- LABEL: hours from obs_ts to arrival_ts
    route_dist_nm    DOUBLE,           -- sea-route distance (Phase B)
    gc_dist_nm       DOUBLE,           -- great-circle (baseline + feature)
    route_method     VARCHAR,          -- 'searoute' | 'gc'
    sog              DOUBLE,           -- instantaneous SOG at obs
    sog_trail6h      DOUBLE,           -- Phase C: trailing median speed
    service_speed    DOUBLE,           -- Phase C: segment prior
    segment          VARCHAR,
    laden            BOOLEAN,
    draught          DOUBLE,           -- Phase C
    target_type      VARCHAR,
    is_canal         BOOLEAN,
    dest_queue_h     DOUBLE,           -- Phase C: expected anchorage wait
    approach_bearing DOUBLE,           -- Phase C
    lead_bucket      VARCHAR,
    PRIMARY KEY (mmsi, target_id, arrival_ts, obs_ts)
);

-- Arrivals whose samples are in eta_samples (or that gave none), and what they were built from.
CREATE TABLE IF NOT EXISTS eta_samples_built (
    mmsi             BIGINT,
    target_id        VARCHAR,
    arrival_ts       TIMESTAMP,
    segment          VARCHAR,
    laden            BOOLEAN,
    rules            VARCHAR,          -- `_sample_rules` of the target
    PRIMARY KEY (mmsi, target_id, arrival_ts)
);
"""
)

# Columns persisted to eta_samples (the order used by the INSERT below). Phase C
# adds the kinematic/context features (`sog_trail6h`, `service_speed`, `draught`,
# `dest_queue_h`, `approach_bearing`) the physics model and Phase-D ML consume.
_PERSIST_COLS = [
    "voyage_id",
    "mmsi",
    "target_id",
    "arrival_ts",
    "obs_ts",
    "obs_lat",
    "obs_lon",
    "remaining_h",
    "route_dist_nm",
    "gc_dist_nm",
    "route_method",
    "sog",
    "sog_trail6h",
    "service_speed",
    "draught",
    "dest_queue_h",
    "approach_bearing",
    "segment",
    "laden",
    "target_type",
    "is_canal",
    "lead_bucket",
]


def _add_physics_features(out: pd.DataFrame) -> None:
    """Populate the serve-time-safe Phase-C feature columns in place.

    `service_speed` (segment cruise prior, laden adjusted) and `dest_queue_h`
    (proximity-gated canal staging) are deterministic functions of columns already
    on the frame - no label leakage - so they are computed here in bulk rather
    than per-row in the scorer. `sog_trail6h`, `draught`, `approach_bearing` are
    carried from `build_samples`; ensure they exist for an empty/old frame.
    """
    for col in ("sog_trail6h", "draught", "approach_bearing"):
        if col not in out.columns:
            out[col] = np.nan

    out["service_speed"] = _service_speed(out["segment"], out["laden"])
    _apply_dest_queue(out)


def _service_speed(segment: pd.Series, laden: pd.Series) -> pd.Series:
    """Segment cruise speed, adjusted for laden or ballast where that is known."""
    factor = pd.Series(1.0, index=laden.index)  # unknown laden state -> no adjustment
    factor = factor.mask(laden == True, _LADEN_FACTOR)  # noqa: E712 - pandas mask needs ==
    factor = factor.mask(laden == False, _BALLAST_FACTOR)  # noqa: E712
    return segment.map(SEGMENT_SERVICE_SPEED).fillna(DEFAULT_SERVICE_SPEED) * factor


def _apply_dest_queue(out: pd.DataFrame) -> None:
    """(Re)compute the ``dest_queue_h`` feature from the installed canal staging.

    Reads `canal_staging_hours`, which returns the data-measured staging when
    installed (via `set_measured_staging`) and the nominal constant otherwise, so
    calling this after measurement refreshes the feature to the measured figure.
    Proximity-gated to the staging band; non-canal / out-of-band -> 0.
    """
    from quant_lib.freight.eta import canal_staging_hours

    dist = out["route_dist_nm"].where(np.isfinite(out["route_dist_nm"]), out["gc_dist_nm"])
    canal = out["is_canal"].fillna(False).astype(bool) & (dist <= CANAL_STAGING_BAND_NM)
    staging = out["target_id"].map(lambda t: canal_staging_hours(str(t)))
    out["dest_queue_h"] = np.where(canal, staging, 0.0)


def enrich_routes(
    conn: duckdb.DuckDBPyConnection,
    samples: pd.DataFrame,
    cache: RouteCache | None = None,
    pair_method: dict[tuple[str, str], str] | None = None,
) -> pd.DataFrame:
    """Add `route_dist_nm` + `route_method` to a samples frame (memoized).

    ``cache`` lets the streaming build share one `RouteCache` across chunks, so the
    on-disk cache is read once and a cell routed in an early chunk is a hit in the
    later ones; omitted, a fresh one is loaded for this call. ``pair_method`` is the
    streaming build's shared (cell, target) -> method map; see
    :func:`backfill_route_methods` for why it exists.

    One `RouteCache` for the whole frame: existing (cell, target) distances are
    served from `eta_route_cache`, only never-seen cells hit searoute, and the new
    ones are flushed back so the next run starts warmer.

    The cache stores the sea route from each grid-cell *centre* to the target, but
    a fix sits somewhere inside its cell. We apply a first-order snap correction so
    the per-fix distance tracks the fix, not the cell centre::

        route_dist = cell_route - gc(cell_centre -> target) + gc(fix -> target)

    This replaces the cell-centre's straight-line leg with the fix's own. At short
    range with open water the route is ~its great circle, the two gc terms cancel,
    and `route_dist -> gc(fix->target)` (so routing never adds snapping noise to the
    already-excellent 0-6 h naive estimate). At long range the gc terms are nearly
    equal while `cell_route` carries the cape/canal detour, so the full routing gain
    survives. Because `cell_route >= gc(cell->target)` (clamped at routing time), the
    result is provably never shorter than `gc(fix->target)`.

    Vectorized: instead of a Python loop over all N rows (N can be 1M+), we:
      1. Snap each fix to its grid cell (vectorized via pandas).
      2. Deduplicate to unique (from_cell, target_id) pairs - typically O(1000s).
      3. Call the cache/searoute once per unique pair.
      4. Merge the per-pair result back to all rows, then apply the fix-level
         snap correction vectorized via numpy. Reduces Python-loop iterations
         from 1M to the number of unique cell-target combos.
    """
    if samples.empty:
        samples = samples.copy()
        samples["route_dist_nm"] = pd.Series(dtype=float)
        samples["route_method"] = pd.Series(dtype=str)
        for col in ("sog_trail6h", "service_speed", "draught", "dest_queue_h", "approach_bearing"):
            samples[col] = pd.Series(dtype=float)
        return samples

    targets = {
        t[0]: {"target_id": t[0], "lat": float(t[1]), "lon": float(t[2])}
        for t in conn.execute("SELECT target_id, lat, lon FROM eta_targets").fetchall()
    }
    if cache is None:
        cache = RouteCache(conn)

    out = samples.copy()

    # Step 1: vectorized snap - assign each fix to its 0.25-degree grid cell.
    lats = out["obs_lat"].to_numpy(dtype=float)
    lons = out["obs_lon"].to_numpy(dtype=float)
    cell_lats = np.floor(lats / ROUTE_CACHE_GRID) * ROUTE_CACHE_GRID + ROUTE_CACHE_GRID / 2.0
    cell_lons = np.floor(lons / ROUTE_CACHE_GRID) * ROUTE_CACHE_GRID + ROUTE_CACHE_GRID / 2.0
    from_cells = np.array(
        [f"{clat:.3f},{clon:.3f}" for clat, clon in zip(cell_lats, cell_lons, strict=True)]
    )
    tids = out["target_id"].to_numpy(dtype=str)
    sogs = out["sog"].fillna(0.0).to_numpy(dtype=float)

    # Step 2: route each unique (cell, target) pair exactly once (typically ~5000 pairs).
    underway_mask = sogs >= bt._MIN_SOG_KN
    has_target_mask = np.isin(tids, list(targets))
    routable_mask = underway_mask & has_target_mask
    unique_pairs: dict[
        tuple[str, str], tuple[float, float, float]
    ] = {}  # -> (cell_lat, cell_lon, gc_cell)
    pair_route: dict[tuple[str, str], float] = {}
    if pair_method is None:
        pair_method = {}
    for fc, tid, clat, clon in zip(
        from_cells[routable_mask],
        tids[routable_mask],
        cell_lats[routable_mask],
        cell_lons[routable_mask],
        strict=True,
    ):
        key = (fc, tid)
        if key not in unique_pairs:
            tgt = targets[tid]
            gc_cell = haversine_nm(clat, clon, tgt["lat"], tgt["lon"])
            unique_pairs[key] = (clat, clon, gc_cell)

    for (fc, tid), (clat, clon, _gc_cell) in unique_pairs.items():
        tgt = targets[tid]
        cell_rt, method = cache.distance(float(clat), float(clon), tgt)
        pair_route[(fc, tid)] = cell_rt
        pair_method[(fc, tid)] = method
    cache.flush()
    log.info(
        "enrich_routes: %d unique pairs routed (%d cache misses)", len(unique_pairs), cache.misses
    )

    # Step 3: look up per-pair values for every row (one Python list comprehension each).
    cell_route_arr = np.array(
        [pair_route.get((fc, tid), np.nan) for fc, tid in zip(from_cells, tids, strict=True)],
        dtype=float,
    )
    gc_cell_arr = np.array(
        [
            unique_pairs.get((fc, tid), (0.0, 0.0, np.nan))[2]
            for fc, tid in zip(from_cells, tids, strict=True)
        ],
        dtype=float,
    )
    method_arr = [pair_method.get((fc, tid)) for fc, tid in zip(from_cells, tids, strict=True)]

    # Step 4: vectorized snap correction and gate logic.
    gc_fix = out["gc_dist_nm"].to_numpy(dtype=float)
    route_arr = np.full(len(out), np.nan)

    route_ok = routable_mask & np.isfinite(cell_route_arr) & np.isfinite(gc_cell_arr)
    route_arr[route_ok] = np.maximum(
        cell_route_arr[route_ok] - gc_cell_arr[route_ok] + gc_fix[route_ok],
        gc_fix[route_ok],
    )
    # Underway but unknown target (target added after this voyage) -> fall back to gc.
    no_target = underway_mask & ~has_target_mask
    route_arr[no_target] = gc_fix[no_target]
    for i in np.nonzero(no_target)[0]:
        method_arr[i] = "gc"

    out["route_dist_nm"] = route_arr
    # Explicit str dtype: pandas infers it from the values, so a chunk whose fixes
    # were all unrouted (all None) came out `object` and turned the concat of chunks
    # into `object`, unlike the whole-frame build. Pinning it keeps chunks uniform.
    out["route_method"] = pd.Series(method_arr, index=out.index, dtype="str")
    _add_physics_features(out)
    return out


def _backfill_route_methods(conn: duckdb.DuckDBPyConnection) -> None:
    """Give not-underway rows the method of their (cell, target) pair, in SQL.

    On the whole table, a row that was not routed (stopped, SOG below the underway
    gate) still carries the `route_method` of its (cell, target) pair whenever any
    underway row anywhere in the table routed that pair, with a NULL `route_dist_nm`,
    and NULL when none did. A chunk only sees its own rows, so the value is settled here
    from the persisted ones, old and new: a pair can gain its first routing row, or lose
    its last, in any run. The cell is the one `enrich_routes` snaps to.
    """
    g = float(ROUTE_CACHE_GRID)
    conn.execute(
        "WITH r AS (SELECT rowid AS rid, target_id, route_method AS method, "
        "                  sog >= ? AS underway, "
        f"                 floor(obs_lat / {g!r}) AS cy, floor(obs_lon / {g!r}) AS cx "
        "           FROM eta_samples), "
        "m AS (SELECT target_id, cy, cx, min(method) AS method FROM r WHERE underway GROUP BY ALL), "
        "d AS (SELECT r.rid, m.method FROM r LEFT JOIN m USING (target_id, cy, cx) "
        "      WHERE NOT r.underway AND r.method IS DISTINCT FROM m.method) "
        "UPDATE eta_samples SET route_method = d.method FROM d WHERE eta_samples.rowid = d.rid",
        [float(bt._MIN_SOG_KN)],
    )


def _refresh_dest_queue(conn: duckdb.DuckDBPyConnection) -> None:
    """Rewrite persisted ``dest_queue_h`` of canal rows with the installed staging.

    SQL twin of :func:`_apply_dest_queue`, run on the table after canal staging was
    measured (rows are written before it is known, one chunk at a time). Non-canal
    rows are 0.0 from the start and stay so.
    """
    from quant_lib.freight.eta import canal_staging_hours

    for (tid,) in conn.execute(
        "SELECT DISTINCT target_id FROM eta_samples WHERE is_canal"
    ).fetchall():
        conn.execute(
            "UPDATE eta_samples SET dest_queue_h = CASE WHEN "
            "(CASE WHEN route_dist_nm IS NOT NULL AND isfinite(route_dist_nm) "
            " THEN route_dist_nm ELSE gc_dist_nm END) <= ? THEN ? ELSE 0.0 END "
            "WHERE target_id = ? AND is_canal",
            [float(CANAL_STAGING_BAND_NM), float(canal_staging_hours(str(tid))), tid],
        )


def persist_samples(conn: duckdb.DuckDBPyConnection, samples: pd.DataFrame) -> int:
    """Replace `eta_samples` with the freshly built frame. Returns row count.

    Full rebuild (TRUNCATE then insert): like the arrival miner, a changed gate or
    re-mined arrival shifts the PK, so a wipe-and-reload avoids stale rows. The
    route cache is independent and is never cleared.
    """
    conn.execute(ETA_SAMPLES_SCHEMA)
    conn.execute("DELETE FROM eta_samples")
    conn.execute("DELETE FROM eta_samples_built")  # not built arrival by arrival
    if samples.empty:
        log.warning("no eta_samples to persist (eta_arrivals empty?)")
        return 0
    _insert_samples(conn, samples)
    n = conn.execute("SELECT count(*) FROM eta_samples").fetchone()[0]
    log.info("persisted %d eta_samples", n)
    return int(n)


def _insert_samples(conn: duckdb.DuckDBPyConnection, frame: pd.DataFrame) -> None:
    """Bulk-insert one frame (or chunk) into `eta_samples` without clearing it.

    Register the DataFrame as a virtual table and insert with one vectorized bulk
    copy. This is ~500x faster than executemany for 1M+ rows because DuckDB avoids
    Python round-trips per row.
    """
    conn.register("_samples_frame", frame[_PERSIST_COLS])
    try:
        conn.execute(
            "INSERT OR REPLACE INTO eta_samples ("
            + ", ".join(_PERSIST_COLS)
            + ") SELECT "
            + ", ".join(_PERSIST_COLS)
            + " FROM _samples_frame"
        )
    finally:
        conn.unregister("_samples_frame")


# Long-haul targets where great-circle most understates the voyage (cape rounding
# + canal transits). The Phase-B win must show up *here* most strongly.
_LONG_HAUL = ("cp:suez", "cp:singapore_malacca", "cp:cape_good_hope", "cp:bab_el_mandeb")


# Fraction of voyages held out for evaluation. physics_v1 needs a train split to
# fit its empirical interval, so all three models are scored on the SAME test half
# for a leakage-free, apples-to-apples comparison (no voyage spans the split).
_TEST_FRAC = 0.5
_SPLIT_SEED = 0


def score_baselines(
    conn: duckdb.DuckDBPyConnection,
    samples: pd.DataFrame,
    export_csv: bool = False,
) -> pd.DataFrame:
    """Score naive, naive+route and physics_v1 on one held-out test split.

    The physics interval is fit on the train half and evaluated on the test half;
    the two kinematic baselines have nothing to fit but are scored on the same test
    half so every model's metrics share an identical sample set. Persists all three
    metric sets to ``eta_model_metrics`` (the live scoreboard reads from there).
    Returns the combined table.

    ``export_csv`` controls whether the committed ``baselines/*.csv`` reference
    artifacts are rewritten. The hourly analytics job leaves them frozen
    (``export_csv=False``) so the batch process never mutates git-tracked files;
    only a deliberate standalone run (``python -m analytics.eta_samples``) refreshes
    the reference snapshot. A baseline that moved every hour would not be a baseline.
    """
    if samples.empty:
        return pd.DataFrame()
    # The split as a mask, each half copied only while it is used: holding train and
    # test beside `samples` was one more full copy of the scoring frame, and it stayed
    # alive through the ML scoring below.
    is_test = bt.voyage_test_mask(samples, test_frac=_TEST_FRAC, seed=_SPLIT_SEED)
    with memtrace.stage("7c.3 interval fit", log):
        interval = IntervalModel().fit(samples[~is_test])

    # One shared run_ts across all three models so the scoreboard's "latest run"
    # query returns them together (microsecond-truncated now() can land on
    # different seconds across the three score() calls otherwise).
    from datetime import UTC, datetime

    run_ts = datetime.now(UTC).replace(tzinfo=None, microsecond=0)

    # Vectorized path: single numpy pass per model instead of per-row Python loops.
    # Returns (agg_metrics_df, per_target_list) in one shot; ~100x faster on 500k+
    # test samples than the previous row-by-row scoring approach.
    with memtrace.stage("7c.4 baseline scoring", log):
        test = samples[is_test]
        naive, by_tgt_naive = bt.score_vectorized(test, "naive", run_ts)
        route, _ = bt.score_vectorized(test, "naive+route", run_ts)
        physics, by_tgt_physics = bt.score_vectorized(test, "physics_v1", run_ts, interval=interval)
        del test

    for metrics, name in ((naive, "naive"), (route, "naive+route"), (physics, "physics_v1")):
        if not metrics.empty:
            bt.write_metrics(conn, metrics)
            if export_csv:
                bt.export_baseline(metrics, name)

    for tgt_metrics in (by_tgt_naive, by_tgt_physics):
        if tgt_metrics:
            bt.write_metrics_by_target(conn, tgt_metrics)

    # Score the promoted ML champion (Phase D) on its own leakage-free time-based
    # hold-out, sharing this run_ts so the scoreboard surfaces it beside physics.
    # No-op when no ML artifact has been promoted (physics-only serving).
    from analytics.eta_ml import score_and_write_ml

    with memtrace.stage("7c.5 ml scoring", log):
        ml = score_and_write_ml(conn, samples, run_ts)

    return pd.concat([naive, route, physics, ml], ignore_index=True)


def _log_long_haul_improvement(conn: duckdb.DuckDBPyConnection, samples: pd.DataFrame) -> None:
    """Log the long-haul bias before/after routing - the Phase-B definition of done."""
    if samples.empty:
        return
    lh = samples[samples["target_id"].isin(_LONG_HAUL)]
    if lh.empty:
        log.info("no long-haul (Suez/Malacca/Cape/Bab) samples present yet to compare")
        return
    for lead in ["12-24h", "24-48h", "48h+"]:
        g = lh[lh["lead_bucket"] == lead]
        g = g[g["sog"] >= bt._MIN_SOG_KN]
        if g.empty:
            continue
        naive_err = (g["gc_dist_nm"] / g["sog"]) - g["remaining_h"]
        route_dist = g["route_dist_nm"].where(np.isfinite(g["route_dist_nm"]), g["gc_dist_nm"])
        route_err = (route_dist / g["sog"]) - g["remaining_h"]
        log.info(
            "long-haul %s (n=%d): bias naive %+.1fh -> naive+route %+.1fh | |err| %.1fh -> %.1fh",
            lead,
            len(g),
            naive_err.median(),
            route_err.median(),
            naive_err.abs().median(),
            route_err.abs().median(),
        )


def run_in_conn(
    conn: duckdb.DuckDBPyConnection, ais_query, export_csv: bool = False, full: bool = False
) -> pd.DataFrame:
    """Build + enrich + persist eta_samples and re-score baselines in one conn.

    Called by build.py against the scratch DB (shares the atomic swap) right after
    the Phase-A label mining, so samples reflect the freshly mined arrivals. The
    hourly build leaves ``export_csv=False`` so it never rewrites the committed
    ``baselines/*.csv`` reference snapshots; the standalone entry passes ``True``.
    """
    conn.execute(ETA_SAMPLES_SCHEMA)
    with memtrace.stage("7c.1 build + persist samples", log):
        samples = _stream_samples(conn, ais_query, full=full)
    metrics = score_baselines(conn, samples, export_csv=export_csv)
    _log_long_haul_improvement(conn, samples)
    return metrics


# Columns the scorers (baselines, physics interval, ML hold-out, long-haul log) read.
# The persisted-only columns (mmsi, obs_ts, obs_lat, obs_lon, route_method) go to the
# table and are not kept in memory.
_SCORE_COLS = [
    "voyage_id",
    "arrival_ts",
    "target_id",
    "target_type",
    "is_canal",
    "remaining_h",
    "route_dist_nm",
    "gc_dist_nm",
    "sog",
    "sog_trail6h",
    "service_speed",
    "draught",
    "dest_queue_h",
    "approach_bearing",
    "segment",
    "laden",
    "lead_bucket",
]
# Low-cardinality labels held as categoricals in the scoring frame (1-2 bytes a row
# instead of an 8-byte pointer to a Python str).
_CATEGORY_COLS = ("target_id", "target_type", "segment", "lead_bucket")


def _release_heap() -> None:
    """Hand freed heap back to the OS (glibc only; a no-op elsewhere).

    Building ~7M rows allocates millions of short-lived Python objects and track
    frames. They are freed, but glibc keeps the fragmented arenas, so resident memory
    stays several hundred MB above the live data into the scoring phase that follows.
    """
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


def _label_categories(conn: duckdb.DuckDBPyConnection) -> dict[str, list[str]]:
    """Every value the label columns can take, so chunks share one categorical dtype."""
    q = conn.execute
    return {
        "target_type": [r[0] for r in q("SELECT DISTINCT target_type FROM eta_targets").fetchall()],
        "segment": [
            r[0]
            for r in q(
                "SELECT DISTINCT segment FROM eta_arrivals WHERE segment IS NOT NULL"
            ).fetchall()
        ],
        "lead_bucket": list(bt._LEAD_LABELS),
    }


def _sample_rules(arrivals: pd.DataFrame) -> dict[str, str]:
    """Per target, a fingerprint of what its samples depend on besides arrival and track.

    As `eta_labels._rules_id`: the source of the functions that compute a row is hashed, so
    changing one rebuilds the samples instead of leaving old and new rows side by side.
    """
    constants = (bt._MAX_LEAD_H, bt._SAMPLE_CADENCE_H, bt._MIN_SOG_KN, ROUTE_CACHE_GRID)
    speeds = (SEGMENT_SERVICE_SPEED, DEFAULT_SERVICE_SPEED, _LADEN_FACTOR, _BALLAST_FACTOR)
    functions = (bt._samples_for_chunk, bt._bearing_vec, bt.lead_buckets, bt.voyage_id)
    functions += (bt._load_tracks, enrich_routes, _service_speed, haversine_nm, haversine_nm_vec)
    code = "".join(inspect.getsource(f) for f in functions)
    targets = arrivals.drop_duplicates("target_id")
    return {
        t.target_id: hashlib.sha256(
            f"{constants}{speeds}{t.t_lat}{t.t_lon}{t.target_type}{t.is_canal}{code}".encode()
        ).hexdigest()[:16]
        for t in targets.itertuples()
    }


_BUILT_KEY = "b.mmsi = n.mmsi AND b.target_id = n.target_id AND b.arrival_ts = n.arrival_ts"


def _drop_outdated(conn: duckdb.DuckDBPyConnection, arrivals: pd.DataFrame) -> pd.DataFrame:
    """Remove samples no longer backed by ``arrivals``; return the arrivals left to build.

    An arrival is rebuilt when it is new, or its segment or its target's rules changed. A
    changed laden flag (common: see `eta_labels._refresh_laden`) only touches two columns,
    so those are rewritten in place. Samples without a built record (a run that died half
    way, or the table from before this bookkeeping) go too, and are built again.
    """
    now = arrivals[["mmsi", "target_id", "arrival_ts"]].copy()
    now["segment"] = arrivals["segment"].astype("string")
    now["laden"] = arrivals["laden"].astype("boolean")
    now["rules"] = arrivals["target_id"].map(_sample_rules(arrivals))
    conn.register("_now", now)
    try:
        conn.execute(
            "DELETE FROM eta_samples_built b WHERE NOT EXISTS (SELECT 1 FROM _now n WHERE "
            f"{_BUILT_KEY} AND b.rules = n.rules AND b.segment IS NOT DISTINCT FROM n.segment)"
        )
        conn.execute(
            "DELETE FROM eta_samples b WHERE NOT EXISTS "
            f"(SELECT 1 FROM eta_samples_built n WHERE {_BUILT_KEY})"
        )
        flips = conn.execute(
            "SELECT n.mmsi, n.target_id, n.arrival_ts, n.segment, n.laden FROM _now n "
            f"JOIN eta_samples_built b ON {_BUILT_KEY} WHERE b.laden IS DISTINCT FROM n.laden"
        ).df()
        if not flips.empty:
            flips["laden"] = flips["laden"].astype("boolean")
            flips["service_speed"] = _service_speed(
                flips["segment"], flips["laden"].astype(object).where(flips["laden"].notna(), None)
            )
            conn.register("_flips", flips)
            on = _BUILT_KEY.replace("n.", "f.")
            conn.execute(
                "UPDATE eta_samples b SET laden = f.laden, service_speed = f.service_speed "
                f"FROM _flips f WHERE {on}"
            )
            conn.execute(f"UPDATE eta_samples_built b SET laden = f.laden FROM _flips f WHERE {on}")
            conn.unregister("_flips")
        todo = conn.execute(
            "SELECT n.* FROM _now n WHERE NOT EXISTS "
            f"(SELECT 1 FROM eta_samples_built b WHERE {_BUILT_KEY})"
        ).df()
    finally:
        conn.unregister("_now")
    log.info(
        "samples: %d arrivals to build, %d relabelled, %d unchanged",
        len(todo),
        len(flips),
        len(now) - len(todo) - len(flips),
    )
    keys = pd.MultiIndex.from_frame(todo[["mmsi", "target_id", "arrival_ts"]])
    mine = pd.MultiIndex.from_frame(arrivals[["mmsi", "target_id", "arrival_ts"]])
    return arrivals[mine.isin(keys)].assign(rules=now["rules"])


def _stream_samples(conn: duckdb.DuckDBPyConnection, ais_query, full: bool = False) -> pd.DataFrame:
    """Bring `eta_samples` up to date with `eta_arrivals`; return the scoring frame.

    A sample depends on its arrival and on the track before it, and neither changes once
    the arrival is final, so only arrivals that are new or changed are built
    (`_drop_outdated`); ``full`` builds all. They are built chunk by chunk (`iter_sample_chunks`),
    enriched against one shared route cache and written at once. Two columns depend on the
    whole table and are settled on the persisted rows afterwards: ``route_method`` of
    unrouted rows (`_backfill_route_methods`) and ``dest_queue_h`` of canal rows
    (`_refresh_dest_queue`, needs the measured canal staging).

    The returned frame is read back from the table: `_SCORE_COLS` of every row, with the
    label columns categorical.
    """
    from analytics import eta_canal_queue
    from quant_lib.freight.eta import set_measured_staging

    conn.execute(ETA_SAMPLES_SCHEMA)
    if full:
        conn.execute("DELETE FROM eta_samples_built")
    arrivals = bt.load_arrivals(conn)
    if arrivals.empty:
        conn.execute("DELETE FROM eta_samples")
        conn.execute("DELETE FROM eta_samples_built")
        todo = arrivals
    else:
        todo = _drop_outdated(conn, arrivals)
    del arrivals
    if not todo.empty:
        cache = RouteCache(conn)
        n_built = 0
        for raw in bt.iter_sample_chunks(conn, ais_query, todo):
            n_built += len(raw)
            _insert_samples(conn, enrich_routes(conn, raw, cache=cache))
            del raw
        built = todo[["mmsi", "target_id", "arrival_ts", "segment", "laden", "rules"]].astype(
            {"segment": "string", "laden": "boolean"}
        )
        conn.register("_built", built)
        try:
            conn.execute("INSERT OR REPLACE INTO eta_samples_built SELECT * FROM _built")
        finally:
            conn.unregister("_built")
        log.info("built %d approach samples", n_built)
        _release_heap()

    n = conn.execute("SELECT count(*) FROM eta_samples").fetchone()[0]
    if n == 0:
        log.warning("no eta_samples to persist (eta_arrivals empty?)")
        empty = enrich_routes(conn, pd.DataFrame())
        set_measured_staging(eta_canal_queue.run_in_conn(conn, empty))
        return empty

    _backfill_route_methods(conn)
    with memtrace.stage("7c.2 read scoring frame", log):
        samples = _read_scoring_frame(conn)
        _release_heap()

    # Measure the real per-canal staging ("canal queue") from the transit tracks and
    # install it process-wide, so the dest_queue_h feature, the physics queue term
    # (scoring below), and live serving all read the measured figure instead of the
    # nominal constant. Leakage-safe: mined from completed transits, never the fix being
    # predicted. Only canal rows enter the measurement.
    canal = samples[samples["is_canal"].fillna(False).astype(bool)]
    set_measured_staging(eta_canal_queue.run_in_conn(conn, canal))
    del canal
    _refresh_dest_queue(conn)
    _apply_dest_queue(samples)
    log.info("eta_samples holds %d rows", n)
    return samples


def _read_scoring_frame(conn: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """`_SCORE_COLS` of every persisted sample, read in blocks so labels never sit as text."""
    categories = _label_categories(conn)
    cur = conn.cursor()
    cur.execute(f"SELECT {', '.join(_SCORE_COLS)} FROM eta_samples")
    chunks: list[pd.DataFrame] = []
    while not (block := cur.fetch_df_chunk(100)).empty:
        for col, cats in categories.items():
            block[col] = pd.Categorical(block[col], categories=cats)
        laden = block["laden"].astype(object)  # True, False or None, as the scorers compare it
        block["laden"] = laden.where(laden.notna(), None)
        chunks.append(block)
    cur.close()
    return _concat_columns(chunks)


def _concat_columns(chunks: list[pd.DataFrame]) -> pd.DataFrame:
    """Concatenate chunk frames one column at a time, freeing each as it is joined.

    A plain `pd.concat(chunks)` holds every chunk and the result together (2x the
    frame). Column-wise, only one column is ever duplicated. Label columns become
    categoricals here. Consumes ``chunks`` (they are emptied).
    """
    data: dict[str, pd.Series] = {}
    for col in _SCORE_COLS:
        joined = pd.concat([c[col] for c in chunks], ignore_index=True)
        for c in chunks:
            del c[col]
        data[col] = joined.astype("category") if col == "target_id" else joined
    chunks.clear()
    return pd.DataFrame(data)


def run() -> pd.DataFrame:
    """Standalone entry: backfill eta_samples + baselines into the live DB.

    This is the deliberate path that refreshes the committed baseline CSV
    reference snapshots (``export_csv=True``), unlike the hourly batch job.
    """
    conn = duckdb.connect(str(ANALYTICS_DB))
    try:
        metrics = run_in_conn(conn, _default_ais_query, export_csv=True)
    finally:
        conn.close()
    _print_compare(metrics)
    return metrics


def _print_compare(metrics: pd.DataFrame) -> None:
    if metrics.empty:
        print("(no samples - eta_arrivals empty? run analytics.eta_labels first)")
        return
    cols = ["model", "target_type", "lead_bucket", "n", "med_abs_err_h", "bias_h", "p90_abs_err_h"]
    show = metrics[metrics["target_type"].isin(["chokepoint", "all"])][cols].copy()
    for c in ["med_abs_err_h", "bias_h", "p90_abs_err_h"]:
        show[c] = show[c].round(2)
    print(show.to_string(index=False))


# Committed reference artifact path reused from the harness.
_BASELINE_DIR = Path(bt.__file__).resolve().parent / "baselines"


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    argparse.ArgumentParser(
        description="Build eta_samples + re-score routing baseline"
    ).parse_args()
    run()
