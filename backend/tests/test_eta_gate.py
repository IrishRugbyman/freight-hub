"""The gate: which estimate is served, its interval, and how the decision is made."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from analytics import eta_gate as g

AS_OF = datetime(2026, 12, 13, 3, 20)
GATE = {
    "decided_on": "2026-12-13",
    "cases": [
        {"call_kind": "candidate", "lead": "12-24h", "served": "model"},
        {"call_kind": "passage", "lead": "0-6h", "served": "naive"},
    ],
}


def _pred(target_type="chokepoint", naive=4.0, p50=9.0, **kw) -> dict:
    return {
        "mmsi": 1,
        "target_id": "cp:x",
        "as_of": AS_OF,
        "eta_p50_h": p50,
        "eta_low_h": 1.0,
        "eta_high_h": 60.0,
        "eta_naive_h": naive,
        "method": "ml",
        "eta_arrival_ts": AS_OF + timedelta(hours=p50),
        "target_type": target_type,
        "ledger_model": "eta-ml-raw",
        "ledger_version": "v",
        "model_p50_h": None,
        "model_method": None,
    } | kw


def _calls(n, kind="passage", naive=4.0, chain=9.0, ratio=None, vessels=None) -> pd.DataFrame:
    t0 = datetime(2026, 12, 1, tzinfo=UTC)
    ratio = np.ones(n) if ratio is None else np.asarray(ratio, dtype=float)
    return pd.DataFrame(
        {
            "vessel": [str(i if vessels is None else i % vessels) for i in range(n)],
            "issued_at": [t0] * n,
            "arrival_ts": [t0 + timedelta(hours=i) for i in range(n)],
            "kind": kind,
            "lead": g.lead_bucket(naive),
            "naive_h": naive,
            "chain_h": chain,
            "actual_h": naive * ratio,
        }
    )


def test_a_retired_case_is_served_naive_and_keeps_what_the_model_said():
    r = g.apply(pd.DataFrame([_pred()]), _calls(0), GATE).iloc[0]
    assert (r.eta_p50_h, r.method) == (4.0, "naive")
    assert (r.model_p50_h, r.model_method) == (9.0, "ml")
    assert (r.ledger_model, r.ledger_version) == ("eta-naive", "gate-2026-12-13")
    assert r.eta_arrival_ts == AS_OF + timedelta(hours=4)


def test_a_kept_case_is_served_by_the_model():
    r = g.apply(pd.DataFrame([_pred("port", naive=15.0, p50=20.0)]), _calls(0), GATE).iloc[0]
    assert (r.eta_p50_h, r.method, r.ledger_model) == (20.0, "ml", "eta-ml-raw")
    # no live calls: the model's own band stands
    assert (r.eta_low_h, r.eta_high_h) == (1.0, 60.0)


def test_a_naive_call_without_calibration_has_no_band_rather_than_the_models():
    r = g.apply(pd.DataFrame([_pred()]), _calls(g.MIN_CALIBRATION - 1), GATE).iloc[0]
    assert math.isnan(r.eta_low_h) and math.isnan(r.eta_high_h)


@pytest.mark.parametrize(("naive", "served"), [(47.9, "naive"), (48.0, "ml"), (math.nan, "ml")])
def test_the_chain_stays_underneath_from_two_days_on_and_where_naive_is_unknown(naive, served):
    r = g.apply(pd.DataFrame([_pred("chokepoint", naive=naive, p50=70.0)]), _calls(0), GATE).iloc[0]
    assert r.method == served


def test_interval_is_the_80_percent_range_of_recent_arrivals_scaled_to_the_call():
    ratios = np.linspace(0.5, 1.5, 200)
    r = g.apply(pd.DataFrame([_pred(naive=2.0)]), _calls(200, ratio=ratios), GATE).iloc[0]
    assert r.eta_low_h == pytest.approx(2.0 * 0.6, abs=0.03)
    assert r.eta_high_h == pytest.approx(2.0 * 1.4, abs=0.03)


def test_interval_uses_only_the_last_window_of_arrivals():
    old, new = np.full(300, 5.0), np.full(g.WINDOW, 1.0)
    cal = g.Calibration(_calls(300 + g.WINDOW, ratio=np.r_[old, new]), set())
    assert cal.factors("passage", "0-6h") == (1.0, 1.0)


def test_a_thin_case_borrows_the_interval_of_its_lead():
    cal = g.Calibration(_calls(80, kind="candidate", ratio=np.full(80, 2.0)), set())
    assert cal.factors("passage", "0-6h") == (2.0, 2.0)
    assert cal.factors("passage", "6-12h") is None


def test_calibration_scores_the_estimate_that_is_served_not_the_other_one():
    calls = _calls(60, kind="candidate", naive=15.0, chain=30.0)  # arrived at 15 h
    assert g.Calibration(calls, {("candidate", "12-24h")}).factors("candidate", "12-24h") == (
        0.5,
        0.5,
    )
    assert g.Calibration(calls, set()).factors("candidate", "12-24h") == (1.0, 1.0)


def _case(calls) -> dict:
    (c,) = g.decide(calls, n_boot=500)
    return c


def _noisy(n, chain_err, naive_err, **kw) -> pd.DataFrame:
    rng = np.random.default_rng(1)
    d = _calls(n, **kw)
    d["actual_h"] = 10.0
    d["chain_h"] = 10 + chain_err * rng.uniform(0.5, 1.5, n)
    d["naive_h"] = 10 + naive_err * rng.uniform(0.5, 1.5, n)
    return d


def test_decide_keeps_the_model_where_it_is_clearly_better():
    assert _case(_noisy(60, 1, 3))["served"] == "model"


def test_decide_retires_the_model_where_it_is_worse_tied_or_unproven():
    assert _case(_noisy(60, 3, 1))["served"] == "naive"
    assert _case(_noisy(60, 2, 2))["served"] == "naive"
    assert _case(_noisy(g.MIN_ARRIVALS - 1, 1, 3))["served"] == "naive"


def test_decide_needs_the_typical_call_to_be_no_worse_not_just_the_average():
    d = _noisy(60, 1.2, 1.0)
    d.loc[:14, "naive_h"] = 60.0  # a quarter of naive's calls are wild
    c = _case(d)
    assert c["mean_diff_h"] < 0 and c["p_holm"] < 0.05
    assert c["served"] == "naive"


def test_decide_resamples_vessels_so_one_ships_repeats_are_not_evidence():
    many, few = _noisy(60, 2.0, 2.3), _noisy(60, 2.0, 2.3, vessels=2)
    assert _case(many)["n_vessels"] == 60
    assert _case(few)["n_vessels"] == 2


def test_decide_never_serves_a_time_from_two_days_on():
    assert _case(_noisy(60, 1, 30, naive=60.0))["served"] == "none"


def test_the_committed_decision_follows_from_its_own_figures():
    gate = g.load_gate()
    for c in gate["cases"]:
        wins = (
            c["p_holm"] is not None
            and c["p_holm"] < gate["alpha"]
            and c["mean_diff_h"] < 0
            and c["model_med_abs_err_h"] <= c["naive_med_abs_err_h"]
        )
        assert c["served"] == ("none" if c["lead"] == "48h+" else "model" if wins else "naive")


def test_gate_endpoint_serves_the_committed_decision(client):
    body = client.get("/api/analytics/eta-gate").json()
    assert body["decided_on"] == g.load_gate()["decided_on"]
    served = {(c["call_kind"], c["lead"]) for c in body["cases"] if c["served"] == "model"}
    assert served == g.kept_cases(g.load_gate())


def test_arrived_calls_reads_the_chain_from_either_side_of_the_gate():
    base = {"subject": "1", "issued_at": datetime(2026, 12, 1, tzinfo=UTC)}
    out = {"status": "arrived", "arrival_ts": "2026-12-01T05:00:00Z", "actual_h": 5.0}
    old = {"p50_h": 6.0, "naive_h": 4.0, "target_type": "port"}
    new = {"p50_h": 4.0, "naive_h": 4.0, "target_type": "port", "model_p50_h": 7.0}
    df = g.arrived_calls(
        pd.DataFrame(
            [
                base | {"prediction": old, "outcome": out},
                base | {"prediction": new, "outcome": out},
                base | {"prediction": new, "outcome": {"status": "no_arrival"}},
            ]
        )
    )
    assert df["chain_h"].tolist() == [6.0, 7.0]
    assert set(df["kind"]) == {"candidate"}
