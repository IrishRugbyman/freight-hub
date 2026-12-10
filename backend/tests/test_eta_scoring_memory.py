"""Phase 10.2: the copy-free split masks and the narrowed scoring frame change no result.

The oracles are independent of the code under test: the row-by-row `eta_fn` harness
(`_apply_eta_fn`, one Python call per observation, scored through `physics_p50` /
`make_physics_fn` rather than the vectorized path) for `score_vectorized`, and the
frame-returning `voyage_split` / `time_voyage_split` for the two masks.
"""

from __future__ import annotations

import logging
from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from analytics import eta_backtest as bt
from analytics import memtrace
from analytics.eta_ml import time_voyage_parts, time_voyage_split
from analytics.eta_physics import IntervalModel, make_physics_fn

_RUN_TS = datetime(2026, 1, 1)


def _samples(n: int = 600, n_voyages: int = 40, seed: int = 7) -> pd.DataFrame:
    """A scoring frame with every case the scorers branch on.

    Stopped fixes (sog under the underway gate, so no prediction), unrouted rows
    (route_dist_nm NaN, falls back to great circle), canal rows near the gate (queue
    term), NaN trailing speed, both target types, and labels as categoricals the way
    `_concat_columns` leaves them. No `service_speed` column, so the vectorized path
    derives it from segment/laden like the row path does.
    """
    rng = np.random.default_rng(seed)
    targets = ["chokepoint:suez", "chokepoint:dover", "port:rotterdam", "port:houston"]
    tid = rng.choice(targets, n)
    vid = rng.integers(0, n_voyages, n)
    gc = rng.uniform(5, 2500, n)
    route = gc * rng.uniform(1.0, 1.4, n)
    route[rng.random(n) < 0.15] = np.nan
    sog = rng.uniform(0, 16, n)
    sog[rng.random(n) < 0.1] = 0.2
    trail = rng.uniform(4, 15, n)
    trail[rng.random(n) < 0.2] = np.nan
    remaining = gc / rng.uniform(6, 14, n) + rng.normal(0, 3, n)
    return pd.DataFrame(
        {
            "voyage_id": [f"v{v:03d}" for v in vid],
            "arrival_ts": pd.Timestamp("2026-06-01") + pd.to_timedelta(vid * 7, unit="h"),
            "target_id": pd.Categorical(tid),
            "target_type": pd.Categorical(
                np.where(pd.Series(tid).str.startswith("port"), "port", "chokepoint"),
                categories=["chokepoint", "port"],
            ),
            "is_canal": pd.Series(tid).eq("chokepoint:suez").to_numpy(),
            "remaining_h": np.maximum(remaining, 0.1),
            "route_dist_nm": route,
            "gc_dist_nm": gc,
            "sog": sog,
            "sog_trail6h": trail,
            "segment": pd.Categorical(rng.choice(["crude", "product", "bulk"], n)),
            "laden": rng.choice([True, False], n),
        }
    )


def _row_loop(samples: pd.DataFrame, model: str, interval: IntervalModel | None):
    fns = {
        "naive": (bt.naive_eta_fn, False),
        "naive+route": (bt.route_eta_fn, False),
        "physics_v1": (make_physics_fn(interval), interval is not None),
    }
    fn, has_interval = fns[model]
    scored = bt._apply_eta_fn(samples, fn, has_interval)
    agg = pd.DataFrame(bt._metric_rows(scored, model, _RUN_TS))
    return agg, bt._metric_rows_by_target(scored, model, _RUN_TS)


@pytest.mark.parametrize("model", ["naive", "naive+route", "physics_v1"])
def test_score_vectorized_narrow_frame_matches_row_loop(model):
    samples = _samples()
    interval = IntervalModel().fit(samples) if model == "physics_v1" else None
    assert interval is None or interval.fitted

    agg, per_tgt = bt.score_vectorized(samples, model, _RUN_TS, interval=interval)
    ref_agg, ref_tgt = _row_loop(samples, model, interval)

    assert len(agg) == len(ref_agg) > 0
    pd.testing.assert_frame_equal(
        agg.reset_index(drop=True), ref_agg.reset_index(drop=True), check_exact=False, rtol=1e-9
    )
    if model == "physics_v1":
        # The interval is live in this case: a coverage strictly inside (0, 1) shows
        # the comparison above exercised it rather than two all-NaN columns.
        cov = agg.loc[agg["lead_bucket"] == "all", "interval_coverage"]
        assert ((cov > 0) & (cov < 1)).all()
    pd.testing.assert_frame_equal(
        pd.DataFrame(per_tgt), pd.DataFrame(ref_tgt), check_exact=False, rtol=1e-9
    )


def test_score_vectorized_no_finite_prediction_returns_empty():
    samples = _samples(n=20)
    samples["sog"] = 0.0
    agg, per_tgt = bt.score_vectorized(samples, "naive", _RUN_TS)
    assert agg.empty
    assert per_tgt == []


def test_voyage_test_mask_selects_voyage_split_test_rows():
    samples = _samples()
    train, test = bt.voyage_split(samples, test_frac=0.5, seed=0)
    mask = bt.voyage_test_mask(samples, test_frac=0.5, seed=0)
    assert 0 < mask.sum() < len(samples)
    assert samples.index[mask].equals(test.index)
    assert samples.index[~mask].equals(train.index)


def test_voyage_test_mask_full_fraction_and_empty():
    samples = _samples(n=10)
    assert bt.voyage_test_mask(samples, test_frac=1.0).all()
    assert bt.voyage_test_mask(samples.iloc[0:0], test_frac=0.5).size == 0


def test_time_voyage_parts_matches_time_voyage_split():
    samples = _samples()
    samples.loc[samples.index[:3], "voyage_id"] = None  # in no part of the old split
    train, calib, test = time_voyage_split(samples)
    parts = time_voyage_parts(samples)
    assert samples.index[parts == 0].equals(train.index)
    assert samples.index[parts == 1].equals(calib.index)
    assert samples.index[parts == 2].equals(test.index)
    assert (parts[:3] == -1).all()
    assert len(test) > 0 and len(calib) > 0


def test_time_voyage_parts_empty():
    assert time_voyage_parts(_samples().iloc[0:0]).size == 0


# --- memtrace -----------------------------------------------------------------


def test_parse_kib_reads_field_and_misses():
    text = "Name:\tpython\nVmHWM:\t  204800 kB\nVmRSS:\t  102400 kB\n"
    assert memtrace.parse_kib(text, "VmHWM") == 204800
    assert memtrace.parse_kib(text, "VmRSS") == 102400
    assert memtrace.parse_kib(text, "VmSwap") is None
    assert memtrace.parse_kib("VmHWM:\n", "VmHWM") is None


@pytest.mark.skipif(not memtrace.reset_peak(), reason="needs Linux /proc/self/clear_refs")
def test_stage_peak_survives_nested_stage_reset(caplog):
    log = logging.getLogger("memtrace-test")
    with caplog.at_level(logging.INFO, logger="memtrace-test"), memtrace.stage("outer", log):
        big = np.ones(64 * 1024 * 1024 // 8)  # 64 MB, touched
        del big
        with memtrace.stage("inner", log):
            pass

    lines = {r.getMessage().split(":")[0]: r.getMessage() for r in caplog.records}

    def peak(name: str) -> float:
        return float(lines[name].split("peak RSS ")[1].split(" MB")[0])

    def start(name: str) -> float:
        return float(lines[name].split("(start ")[1].split(" MB")[0])

    # The 64 MB block was freed before `inner` reset the kernel mark, so only the
    # fold keeps it in `outer`'s peak; `inner` itself never held it.
    assert peak("outer") >= start("outer") + 60
    assert peak("inner") < peak("outer") - 50


def test_stage_logs_when_block_raises(caplog):
    log = logging.getLogger("memtrace-test")
    with (
        caplog.at_level(logging.INFO, logger="memtrace-test"),
        pytest.raises(MemoryError),
        memtrace.stage("dies", log),
    ):
        raise MemoryError
    assert any(r.getMessage().startswith("dies: ") for r in caplog.records)
    assert memtrace._open == []
