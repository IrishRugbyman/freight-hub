"""Which estimate is served in each case, and the interval around it.

The model chain (`eta_serving`: ML, else physics) is only worth serving where it beats the
one-line estimate anyone can make, great-circle distance / current speed. This module holds
that decision and applies it as the last step before ETAs are stored and logged.

**Case** = (call kind, lead). The lead is the one distance / speed gives, because it is known at
issue and does not depend on which model is being judged.

**Decision** (`decide`, run by hand, output committed as `app/static/eta_gate.json`). On live
ledger calls that arrived, the chain keeps a case only if all hold:

* at least `MIN_ARRIVALS` arrivals;
* the mean of |chain error| - |naive error| over the same calls is below zero, one-sided
  p < 0.05 from a bootstrap that resamples vessels, after Holm's correction over every case
  tested;
* its median error is not above naive's.

Every other case is served distance / speed. From `VAGUE_FROM_H` on neither estimate is good
enough to publish as a time (median error over a day), so the site shows "2+ days"; the chain's
number is kept underneath, for ordering and for the ledger.

The chain's own number is logged with every call (`model_p50_h`), so a retired case keeps being
compared and can return by the same test. The next test is fixed in advance in
`docs/eta/PREREG-gate.md`.

**Interval** (`Calibration`): the 10th and 90th percentiles of actual / served time over the last
`WINDOW` arrivals of the same case, known at issue. No model and no refit. It describes ships
that arrive: most long-lead calls end with no arrival seen, and no interval covers that.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
from app.ports import call_kind_of

from analytics import eta_ledger
from analytics.eta_backtest import lead_bucket

log = logging.getLogger(__name__)

GATE_FILE = Path(__file__).resolve().parents[1] / "app" / "static" / "eta_gate.json"

#: Lead from which no arrival time is published.
VAGUE_FROM_H = 48.0
MIN_ARRIVALS = 30
ALPHA = 0.05
N_BOOT = 10_000
SEED = 20261213

#: Interval: nominal 80%, from this many most recent arrivals, and the fewest that will do.
Q_LOW, Q_HIGH = 0.10, 0.90
WINDOW = 200
MIN_CALIBRATION = 50
#: Times are compared as ratios, so a ship about to arrive needs a floor (3 minutes).
_FLOOR_H = 0.05

CHAIN, NAIVE = "model", "naive"


# ---------------------------------------------------------------------------
# The decision in force
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def load_gate(path: Path = GATE_FILE) -> dict:
    """The committed decision."""
    return json.loads(path.read_text())


def kept_cases(gate: dict) -> set[tuple[str, str]]:
    """(call kind, lead bucket) pairs where the model chain is served."""
    return {(c["call_kind"], c["lead"]) for c in gate["cases"] if c["served"] == CHAIN}


def source_of(kind: str, naive_h: float, kept: set[tuple[str, str]]) -> str:
    """Which estimate a call uses: the chain in kept cases and from `VAGUE_FROM_H`, else naive.

    Without a usable naive value (no distance or speed) there is nothing to fall back to.
    """
    if not (math.isfinite(naive_h) and naive_h > 0) or naive_h >= VAGUE_FROM_H:
        return CHAIN
    return CHAIN if (kind, lead_bucket(naive_h)) in kept else NAIVE


# ---------------------------------------------------------------------------
# Live calls
# ---------------------------------------------------------------------------


def arrived_calls(scored: pd.DataFrame) -> pd.DataFrame:
    """Arrived ledger calls as one flat row each: what both estimates said, and the truth.

    ``scored``: a `loaders.ledger.load_scored` frame. Calls logged before the gate hold the
    chain's estimate in ``p50_h``; later ones hold it in ``model_p50_h``.
    """
    rows = []
    for r in scored.to_dict("records") if not scored.empty else []:
        pred, out = r["prediction"] or {}, r["outcome"] or {}
        if out.get("status") != "arrived" or not pred.get("naive_h"):
            continue
        chain = pred.get("model_p50_h")
        rows.append(
            {
                "vessel": str(r["subject"]),
                "issued_at": r["issued_at"],
                "arrival_ts": out["arrival_ts"],
                "kind": call_kind_of(pred.get("target_type")),
                "lead": lead_bucket(float(pred["naive_h"])),
                "naive_h": float(pred["naive_h"]),
                "chain_h": float(pred["p50_h"] if chain is None else chain),
                "actual_h": float(out["actual_h"]),
            }
        )
    cols = ["vessel", "issued_at", "arrival_ts", "kind", "lead", "naive_h", "chain_h", "actual_h"]
    df = pd.DataFrame(rows, columns=cols)
    df["issued_at"] = pd.to_datetime(df["issued_at"], utc=True)
    df["arrival_ts"] = pd.to_datetime(df["arrival_ts"], utc=True, format="ISO8601")
    return df


def load_arrived_calls() -> pd.DataFrame:
    """`arrived_calls` for the published record: vessel heard within the hour at issue."""
    from analytics.eta_ledger_heard import OUT, SIGNAL_RULE_FROM

    ledger = eta_ledger._loader()
    heard = json.loads(OUT.read_text())["ledger_ids"]
    return arrived_calls(ledger.load_scored("freight", since=SIGNAL_RULE_FROM, include_ids=heard))


# ---------------------------------------------------------------------------
# Intervals
# ---------------------------------------------------------------------------


class Calibration:
    """Rolling interval factors per case, from arrivals already seen."""

    def __init__(self, calls: pd.DataFrame, kept: set[tuple[str, str]]) -> None:
        """Compute the factors of every case with enough recent arrivals."""
        self._by_case: dict[tuple[str, str], tuple[float, float]] = {}
        self._by_lead: dict[str, tuple[float, float]] = {}
        if calls.empty:
            return
        served = np.where(
            [
                source_of(k, n, kept) == CHAIN
                for k, n in zip(calls["kind"], calls["naive_h"], strict=True)
            ],
            calls["chain_h"],
            calls["naive_h"],
        )
        ratio = calls["actual_h"].clip(lower=_FLOOR_H) / np.maximum(served, _FLOOR_H)
        d = calls.assign(ratio=ratio).sort_values("arrival_ts")
        for (kind, lead), g in d.groupby(["kind", "lead"]):
            if (f := _factors(g["ratio"])) is not None:
                self._by_case[(str(kind), str(lead))] = f
        for lead, g in d.groupby("lead"):
            if (f := _factors(g["ratio"])) is not None:
                self._by_lead[str(lead)] = f

    def factors(self, kind: str, lead: str) -> tuple[float, float] | None:
        """(low, high) multipliers of the served time: the case's, else its lead's, else None."""
        return self._by_case.get((kind, lead)) or self._by_lead.get(lead)


def _factors(ratio: pd.Series) -> tuple[float, float] | None:
    """Finite-sample 10% / 90% quantiles of the last `WINDOW` ratios, None if there are too few."""
    x = ratio.to_numpy(dtype=float)[-WINDOW:]
    n = len(x)
    if n < MIN_CALIBRATION:
        return None
    hi = min(1.0, math.ceil((n + 1) * Q_HIGH) / n)
    lo = max(0.0, math.floor((n + 1) * Q_LOW) / n)
    return (
        float(np.quantile(x, lo, method="inverted_cdf")),
        float(np.quantile(x, hi, method="inverted_cdf")),
    )


# ---------------------------------------------------------------------------
# Applying it
# ---------------------------------------------------------------------------


def apply(
    preds: pd.DataFrame,
    calls: pd.DataFrame | None = None,
    gate: dict | None = None,
) -> pd.DataFrame:
    """The chain's predictions with the gate's choice of estimate and interval.

    Without live calls to calibrate on (database down) a kept case falls back to the chain's
    own band and a naive one has no band: never a made-up one.
    """
    if preds.empty:
        return preds
    gate = gate or load_gate()
    kept = kept_cases(gate)
    if calls is None:
        try:
            calls = load_arrived_calls()
        except Exception as exc:  # noqa: BLE001 - the ledger must never break the batch job
            log.warning("eta gate: no live calls to calibrate on: %s", exc, exc_info=True)
            calls = arrived_calls(pd.DataFrame())
    cal = Calibration(calls, kept)

    rows = []
    for r in preds.to_dict("records"):
        naive = r["eta_naive_h"]
        naive = float(naive) if naive is not None and not pd.isna(naive) else math.nan
        kind = call_kind_of(r["target_type"])
        r["model_p50_h"], r["model_method"] = r["eta_p50_h"], r["method"]
        if source_of(kind, naive, kept) == NAIVE:
            r["eta_p50_h"], r["method"] = naive, NAIVE
            r["eta_low_h"], r["eta_high_h"] = math.nan, math.nan
            r["eta_arrival_ts"] = r["as_of"] + timedelta(hours=naive)
            r["ledger_model"], r["ledger_version"] = "eta-naive", f"gate-{gate['decided_on']}"
        lead = lead_bucket(naive) if math.isfinite(naive) else None
        f = cal.factors(kind, lead) if lead is not None else None
        if f is not None:
            base = max(float(r["eta_p50_h"]), _FLOOR_H)
            r["eta_low_h"], r["eta_high_h"] = round(base * f[0], 2), round(base * f[1], 2)
        rows.append(r)
    out = pd.DataFrame(rows, columns=preds.columns)
    log.info("eta gate: served %s", out["method"].value_counts().to_dict())
    return out


# ---------------------------------------------------------------------------
# Making the decision
# ---------------------------------------------------------------------------


def compare_case(g: pd.DataFrame, rng: np.random.Generator, n_boot: int = N_BOOT) -> dict:
    """Chain against naive on one case's calls: both medians, the paired mean and its p-value."""
    chain = (g["chain_h"] - g["actual_h"]).abs().to_numpy()
    naive = (g["naive_h"] - g["actual_h"]).abs().to_numpy()
    diff = chain - naive
    # Resampling vessels needs only each vessel's sum and count of differences.
    by = pd.DataFrame({"v": g["vessel"].to_numpy(), "d": diff}).groupby("v")["d"]
    total, count = by.sum().to_numpy(), by.count().to_numpy()
    pick = rng.integers(0, len(total), size=(n_boot, len(total)))
    boot = total[pick].sum(axis=1) / count[pick].sum(axis=1)
    return {
        "n": len(g),
        "n_vessels": len(total),
        "model_med_abs_err_h": round(float(np.median(chain)), 3),
        "naive_med_abs_err_h": round(float(np.median(naive)), 3),
        "mean_diff_h": round(float(diff.mean()), 3),
        "ci_lo": round(float(np.quantile(boot, 0.025)), 3),
        "ci_hi": round(float(np.quantile(boot, 0.975)), 3),
        "p": max(float((boot >= 0).mean()), 1.0 / n_boot),
    }


def decide(calls: pd.DataFrame, n_boot: int = N_BOOT, seed: int = SEED) -> list[dict]:
    """The decision for every case (pure). Cases from `VAGUE_FROM_H` on are reported as vague."""
    from quant_lib.validation import holm

    rng = np.random.default_rng(seed)
    vague = lead_bucket(VAGUE_FROM_H)
    cases: list[dict] = []
    for (kind, lead), g in calls.groupby(["kind", "lead"]):
        case = {"call_kind": str(kind), "lead": str(lead), "n": len(g), "p_holm": None}
        if len(g) >= MIN_ARRIVALS:
            case |= compare_case(g, rng, n_boot)
        cases.append(case)
    tested = [c for c in cases if "p" in c and c["lead"] != vague]
    for c, p in (
        zip(tested, np.asarray(holm([c["p"] for c in tested])), strict=True) if tested else []
    ):
        c["p_holm"] = round(float(p), 4)
    for c in cases:
        wins = (
            c["p_holm"] is not None
            and c["p_holm"] < ALPHA
            and c["mean_diff_h"] < 0
            and c["model_med_abs_err_h"] <= c["naive_med_abs_err_h"]
        )
        c["served"] = "none" if c["lead"] == vague else CHAIN if wins else NAIVE
    return cases


def run(decided_on: str | None = None) -> dict:
    """Decide from the live ledger and write `GATE_FILE`."""
    calls = load_arrived_calls()
    out = {
        "decided_on": decided_on or datetime.now(UTC).date().isoformat(),
        "calls_from": calls["issued_at"].min().isoformat(),
        "calls_until": calls["issued_at"].max().isoformat(),
        "n_calls": len(calls),
        "min_arrivals": MIN_ARRIVALS,
        "alpha": ALPHA,
        "vague_from_h": VAGUE_FROM_H,
        "cases": decide(calls),
    }
    GATE_FILE.write_text(json.dumps(out, indent=1) + "\n")
    load_gate.cache_clear()
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    argparse.ArgumentParser(description="Decide which ETA estimate serves each case").parse_args()
    for case in run()["cases"]:
        print(case)
