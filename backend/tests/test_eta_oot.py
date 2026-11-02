"""Out-of-time validation (`analytics.eta_oot`): outage handling, the split, the bootstrap, the
publish floor. The training run itself is `eta_ml.train_and_evaluate`, covered in test_eta_ml.
"""

from __future__ import annotations

from datetime import datetime

import numpy as np
import pandas as pd
import pytest
from analytics import eta_oot

H = pd.Timedelta(hours=1)


# ---------------------------------------------------------------------------
# outage
# ---------------------------------------------------------------------------


def test_detect_outage_finds_the_one_long_gap():
    hours = pd.date_range("2026-08-01", "2026-08-05 13:00", freq="h").append(
        pd.date_range("2026-09-08 22:00", "2026-09-10", freq="h")
    )
    start, end = eta_oot.detect_outage(pd.Series(hours))
    assert start == pd.Timestamp("2026-08-05 13:00")
    assert end == pd.Timestamp("2026-09-08 22:00")


def test_detect_outage_none_when_the_record_is_continuous():
    assert (
        eta_oot.detect_outage(pd.Series(pd.date_range("2026-08-01", periods=100, freq="h"))) is None
    )


def test_detect_outage_ignores_a_gap_under_the_threshold():
    ts = pd.Series(pd.to_datetime(["2026-08-01 00:00", "2026-08-02 12:00", "2026-08-02 13:00"]))
    assert eta_oot.detect_outage(ts) is None  # 36 h < 48 h


_OUTAGE = (pd.Timestamp("2026-08-05 13:00"), pd.Timestamp("2026-09-08 22:00"))


def _frame(obs, arrival):
    return pd.DataFrame({"obs_ts": pd.to_datetime(obs), "arrival_ts": pd.to_datetime(arrival)})


def test_overlap_mask_excludes_by_lookahead_and_lookback_but_not_clear_samples():
    df = _frame(
        obs=[
            "2026-08-03 00:00",  # arrives 08-03 10:00; +24 h is 08-04 10:00, before the outage
            "2026-08-05 02:00",  # arrives 08-05 10:00; +24 h reaches into the outage
            "2026-09-08 23:00",  # first fix after the outage; 6 h look-back touches it
            "2026-09-09 05:00",  # look-back reaches 09-08 23:00: clear
            "2026-09-20 00:00",  # well after
        ],
        arrival=[
            "2026-08-03 10:00", "2026-08-05 10:00", "2026-09-09 03:00",
            "2026-09-09 15:00", "2026-09-20 06:00",
        ],
    )  # fmt: skip
    assert eta_oot.outage_overlap_mask(df, _OUTAGE).tolist() == [False, True, True, False, False]


def test_overlap_mask_no_outage_excludes_nothing():
    df = _frame(["2026-08-10 00:00"], ["2026-08-10 05:00"])
    assert not eta_oot.outage_overlap_mask(df, None).any()


def test_split_at_cutoff_is_strict_on_arrival():
    df = pd.DataFrame(
        {"arrival_ts": pd.to_datetime(["2026-10-11 23:59", "2026-10-12 00:00", "2026-10-13 00:00"])}
    )
    train, test = eta_oot.split_at_cutoff(df, pd.Timestamp("2026-10-12"))
    assert len(train) == 1 and len(test) == 2
    assert train["arrival_ts"].max() < test["arrival_ts"].min()


# ---------------------------------------------------------------------------
# bootstrap
# ---------------------------------------------------------------------------


def test_weighted_median_with_unit_weights_is_the_median():
    x = np.sort(np.array([5.0, 1.0, 9.0, 3.0, 7.0]))
    assert eta_oot._weighted_median(x, np.ones(5)) == np.median(x) == 5.0


def test_weighted_median_follows_the_weights():
    x = np.array([1.0, 2.0, 3.0])
    assert eta_oot._weighted_median(x, np.array([0.0, 0.0, 5.0])) == 3.0
    assert eta_oot._weighted_median(x, np.array([5.0, 0.0, 0.0])) == 1.0


def test_bootstrap_separates_a_clearly_better_model_and_brackets_the_median():
    rng = np.random.default_rng(1)
    n_v, per = 300, 6
    voyage = np.repeat(np.arange(n_v), per)
    base = rng.gamma(4.0, 2.0, n_v)[voyage] + rng.gamma(2.0, 0.5, n_v * per)
    err = {"good": base * 0.5, "bad": base}
    out = eta_oot.voyage_bootstrap(err, voyage, pairs=(("good", "bad"),), n_boot=120, seed=3)
    lo, hi = out["med"]["bad"]
    assert lo < np.median(err["bad"]) < hi
    d_lo, d_hi = out["diff"][("good", "bad")]
    assert d_hi < 0  # the whole interval says good has the lower error


def test_bootstrap_difference_straddles_zero_for_identical_models():
    voyage = np.repeat(np.arange(50), 4)
    e = np.random.default_rng(0).gamma(3.0, 1.0, 200)
    out = eta_oot.voyage_bootstrap({"a": e, "b": e.copy()}, voyage, pairs=(("a", "b"),), n_boot=50)
    assert out["diff"][("a", "b")] == (0.0, 0.0)


# ---------------------------------------------------------------------------
# table + publish floor
# ---------------------------------------------------------------------------


def _scored(n_voyages_port: int, n_voyages_choke: int, per: int = 8) -> dict[str, pd.DataFrame]:
    """The same rows for every model; errors scale with the model so the order is known."""
    rng = np.random.default_rng(7)
    vid = np.arange(n_voyages_port + n_voyages_choke)
    ttype = np.where(vid < n_voyages_port, "port", "chokepoint")
    df = pd.DataFrame(
        {
            "voyage_id": np.repeat(vid, per),
            "target_type": np.repeat(ttype, per),
            "remaining_h": rng.uniform(1.0, 60.0, len(vid) * per),
        }
    )
    scale = {"naive": 4.0, "naive+route": 3.0, "physics_v1": 2.0, "ml_routed": 1.5, "served": 1.0}
    out = {}
    for m, s in scale.items():
        d = df.copy()
        d["err_h"] = rng.normal(0.0, s, len(d))
        d["pred_h"] = d["remaining_h"] + d["err_h"]
        d["covered"] = np.nan if m.startswith("naive") else 1.0
        out[m] = d
    return out


def test_build_rows_withholds_buckets_below_the_floor_and_publishes_the_rest():
    big, small = eta_oot.MIN_VOYAGES + 100, 20
    rows, comps = eta_oot.build_rows(_scored(big, small), datetime(2026, 11, 2))
    by_key = {(r["model"], r["lead_basis"], r["lead_bucket"], r["target_type"]): r for r in rows}

    port_all = by_key[("served", "all", "all", "port")]
    assert port_all["published"] and port_all["med_abs_err_h"] is not None
    assert port_all["med_ci_lo"] <= port_all["med_abs_err_h"] <= port_all["med_ci_hi"]

    choke_all = by_key[("served", "all", "all", "chokepoint")]
    assert choke_all["n_voyages"] == small and not choke_all["published"]
    assert choke_all["med_abs_err_h"] is None and choke_all["interval_coverage"] is None
    # no comparison is offered for a withheld slice
    assert not [c for c in comps if c["target_type"] == "chokepoint" and c["lead_bucket"] == "all"]


def test_build_rows_orders_models_by_error_and_comparisons_agree():
    rows, comps = eta_oot.build_rows(_scored(400, 0), datetime(2026, 11, 2))
    med = {
        r["model"]: r["med_abs_err_h"]
        for r in rows
        if (r["lead_basis"], r["lead_bucket"], r["target_type"]) == ("all", "all", "all")
    }
    assert med["served"] < med["physics_v1"] < med["naive"]
    c = next(
        c for c in comps
        if (c["model"], c["baseline"], c["lead_bucket"], c["target_type"])
        == ("served", "naive", "all", "all")
    )  # fmt: skip
    assert c["delta_med_abs_err_h"] == pytest.approx(med["served"] - med["naive"], abs=1e-3)
    assert c["delta_med_abs_err_h"] < 0 and c["ci_hi"] < 0
