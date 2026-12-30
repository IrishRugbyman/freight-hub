"""Analytics: True ETA, predicted destination, accuracy scoreboard and upcoming arrivals."""

from __future__ import annotations

import json
import logging
import math
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import pandas as pd
from analytics.eta_backtest import lead_bucket
from analytics.eta_gate import VAGUE_FROM_H
from fastapi import APIRouter

from .. import db
from .. import runner_destination as _runner_destination
from .. import runner_eta as _runner_eta
from ..common import iso, str_or_none
from ..live import LIVE_HEARD, visible_cutoff
from ..ports import call_kind_of
from ..schemas import (
    ArrivalsResponse,
    ArrivalTarget,
    DestinationCandidate,
    DestinationResponse,
    EtaAccuracyResponse,
    EtaAccuracyRow,
    EtaArrivalProbResponse,
    EtaByTargetResponse,
    EtaByTargetRow,
    EtaDriftAlert,
    EtaGateResponse,
    EtaLedgerCell,
    EtaLedgerResponse,
    EtaLiveResponse,
    EtaLiveRow,
    EtaOotResponse,
    EtaPrediction,
    EtaResponse,
    EtaTrendPoint,
    EtaTrendResponse,
    UpcomingArrivalsResponse,
    UpcomingVessel,
)

router = APIRouter()
log = logging.getLogger(__name__)


@router.get("/api/analytics/eta", response_model=EtaResponse, tags=["analytics"])
def analytics_eta(mmsi: int):
    """True ETA for one vessel to every target it is resolvably heading toward.

    Serves the ETA and 80% range the analytics job precomputed into `eta_predictions`: one entry
    per strait or port ahead and one for the port the crew reports, soonest first. A port that is
    both comes once, as reported. Each entry carries distance / speed (`eta_naive_h`) and the
    method label.
    """
    preds = _runner_eta.vessel_predictions(mmsi)
    now_iso = datetime.now(UTC).replace(tzinfo=None, microsecond=0).isoformat()
    return EtaResponse(
        mmsi=int(mmsi),
        as_of=now_iso,
        n=len(preds),
        predictions=[
            EtaPrediction(**{k: p.get(k) for k in EtaPrediction.model_fields}) for p in preds
        ],
    )


@router.get("/api/analytics/destination", response_model=DestinationResponse, tags=["analytics"])
def analytics_destination(mmsi: int):
    """Predicted destination for one vessel: ranked candidate ports + probability.

    Serves the candidate shortlist the analytics job precomputed into
    `destination_predictions` (heuristic geometry+history score, or the LightGBM
    challenger where it has earned promotion over the heuristic on held-out
    accuracy). The AIS-reported destination is one candidate among several, never
    trusted blindly - `disagrees_with_reported` is True when the model's top pick
    is a *different* real port than what the crew reported, the reroute signal.
    """
    cands = _runner_destination.vessel_destination(mmsi)
    now_iso = datetime.now(UTC).replace(tzinfo=None, microsecond=0).isoformat()
    disagrees = (
        bool(cands) and not cands[0]["reported_match"] and any(c["reported_match"] for c in cands)
    )
    return DestinationResponse(
        mmsi=int(mmsi),
        as_of=now_iso,
        n=len(cands),
        disagrees_with_reported=disagrees,
        candidates=[
            DestinationCandidate(**{k: c.get(k) for k in DestinationCandidate.model_fields})
            for c in cands
        ],
    )


_ETA_LEAD_ORDER = ["0-6h", "6-12h", "12-24h", "24-48h", "48h+", "all"]
# Baseline-first model order so the scoreboard reads naive -> routed -> physics.
_ETA_MODEL_ORDER = ["naive", "naive+route", "physics_v1", "ml"]


@router.get("/api/analytics/eta-accuracy", response_model=EtaAccuracyResponse, tags=["analytics"])
def analytics_eta_accuracy(target_type: str = "all", lead_basis: str = "actual"):
    """Latest leakage-free backtest scoreboard: model error by lead bucket.

    Serves `eta_model_metrics` from the most recent scored run (True ETA Phases
    A-C), the credibility centerpiece: median |err|, bias, P90 |err| and interval
    coverage for each model (naive -> +route -> physics) across lead buckets.
    `target_type` filters to 'chokepoint' | 'port' | 'all'. `lead_basis` selects how
    the per-bucket rows are conditioned: 'actual' (true remaining time, the original
    framing) or 'predicted' (the model's own served ETA, what a user sees at decision
    time). The unconditional overall rows (lead_bucket='all') are returned regardless.
    """
    lead_basis = lead_basis if lead_basis in ("actual", "predicted") else "actual"
    # Each model's most recent scored run (the three baselines may carry slightly
    # different run_ts on older data, so a single global max() would drop some).
    try:
        df = db.query(
            "SELECT m.model, m.lead_bucket, m.target_type, m.lead_basis, m.n, m.med_abs_err_h, "
            "       m.bias_h, m.p90_abs_err_h, m.interval_coverage "
            "FROM eta_model_metrics m "
            "JOIN (SELECT model, max(run_ts) AS rt FROM eta_model_metrics GROUP BY model) latest "
            "  ON m.model = latest.model AND m.run_ts = latest.rt "
            "WHERE m.target_type = ? AND m.lead_basis IN ('all', ?)",
            [target_type, lead_basis],
            db=db.analytics_db_path(),
        )
    except duckdb.BinderException:
        # Live DB predates the lead_basis migration (next build adds it). Serve the
        # legacy by-actual scoreboard so the endpoint never 500s during that window.
        df = db.query(
            "SELECT m.model, m.lead_bucket, m.target_type, m.n, m.med_abs_err_h, "
            "       m.bias_h, m.p90_abs_err_h, m.interval_coverage "
            "FROM eta_model_metrics m "
            "JOIN (SELECT model, max(run_ts) AS rt FROM eta_model_metrics GROUP BY model) latest "
            "  ON m.model = latest.model AND m.run_ts = latest.rt "
            "WHERE m.target_type = ?",
            [target_type],
            db=db.analytics_db_path(),
        )
        if not df.empty:
            df["lead_basis"] = df["lead_bucket"].map(lambda b: "all" if b == "all" else "actual")
    if df.empty:
        return EtaAccuracyResponse(run_ts=None, models=[], lead_order=_ETA_LEAD_ORDER, rows=[])

    run_ts_df = db.query(
        "SELECT max(run_ts) AS rt FROM eta_model_metrics",
        db=db.analytics_db_path(),
    )
    run_ts = None
    if not run_ts_df.empty and run_ts_df.iloc[0]["rt"] is not None:
        rt = run_ts_df.iloc[0]["rt"]
        run_ts = rt.isoformat() if hasattr(rt, "isoformat") else str(rt)

    present = list(df["model"].unique())
    models = [m for m in _ETA_MODEL_ORDER if m in present] + [
        m for m in present if m not in _ETA_MODEL_ORDER
    ]

    def _num(v):
        return float(v) if v is not None and not pd.isna(v) else None

    rows = [
        EtaAccuracyRow(
            model=str(r["model"]),
            lead_bucket=str(r["lead_bucket"]),
            target_type=str(r["target_type"]),
            lead_basis=str(r.get("lead_basis", "actual")),
            n=int(r["n"]),
            med_abs_err_h=_num(r["med_abs_err_h"]),
            bias_h=_num(r["bias_h"]),
            p90_abs_err_h=_num(r["p90_abs_err_h"]),
            interval_coverage=_num(r["interval_coverage"]),
        )
        for r in df.to_dict("records")
    ]
    # Order rows by model then chronological lead bucket for a stable scoreboard.
    lead_rank = {b: i for i, b in enumerate(_ETA_LEAD_ORDER)}
    model_rank = {m: i for i, m in enumerate(models)}
    rows.sort(key=lambda x: (model_rank.get(x.model, 99), lead_rank.get(x.lead_bucket, 99)))

    return EtaAccuracyResponse(
        run_ts=run_ts,
        models=models,
        lead_order=_ETA_LEAD_ORDER,
        rows=rows,
        lead_basis=lead_basis,
        drift=_eta_drift_alerts(),
    )


def _eta_drift_alerts() -> list[EtaDriftAlert]:
    """Active drift alerts from the most recent run (True ETA Phase G).

    Returns an empty list if the monitoring table does not exist yet (older DBs)
    or the latest run was clean. Only the latest run's alerts are surfaced, so a
    transient past degradation that has since recovered does not linger.
    """
    try:
        drift_df = db.query(
            "SELECT run_ts, model, kind, severity, metric, reference, detail "
            "FROM eta_drift_alerts "
            "WHERE run_ts = (SELECT max(run_ts) FROM eta_drift_alerts) "
            "ORDER BY severity, kind",
            db=db.analytics_db_path(),
        )
    except Exception:
        return []
    out = []
    for r in drift_df.to_dict("records"):
        rt = r["run_ts"]
        out.append(
            EtaDriftAlert(
                run_ts=rt.isoformat() if hasattr(rt, "isoformat") else str(rt),
                model=str(r["model"]),
                kind=str(r["kind"]),
                severity=str(r["severity"]),
                metric=float(r["metric"]),
                reference=float(r["reference"]),
                detail=str(r["detail"]),
            )
        )
    return out


@router.get("/api/analytics/eta-trend", response_model=EtaTrendResponse, tags=["analytics"])
def analytics_eta_trend():
    """Accuracy trend: overall MAE for each model per run (choronological).

    Shows how the physics model's accuracy evolves as the sample set grows.
    Uses the ``all`` lead-bucket + ``all`` target-type aggregate row from
    ``eta_model_metrics``, so each run contributes one data point per model.
    Useful for visualizing the data flywheel building toward the ML unlock.
    """
    try:
        df = db.query(
            "SELECT run_ts, model, n, med_abs_err_h "
            "FROM eta_model_metrics "
            "WHERE lead_bucket = 'all' AND target_type = 'all' "
            "ORDER BY run_ts",
            db=db.analytics_db_path(),
        )
    except Exception:
        return EtaTrendResponse(points=[])
    if df.empty:
        return EtaTrendResponse(points=[])

    # Pivot: one row per run_ts with one column per model
    grouped = df.groupby("run_ts")
    points: list[EtaTrendPoint] = []
    for run_ts_val, g in grouped:
        by_model = g.set_index("model")

        # by_model is bound as a default rather than closed over: it is rebound
        # every iteration, and a closure that captured it by reference would read
        # whichever group happened to be current at call time. Correct today only
        # because every call happens inside the same iteration - which is exactly
        # the kind of accident that survives until someone defers the call.
        def _mae(model_name: str, by_model: pd.DataFrame = by_model) -> float | None:
            if model_name not in by_model.index:
                return None
            v = by_model.at[model_name, "med_abs_err_h"]
            try:
                return float(v) if v == v else None  # NaN -> None
            except (TypeError, ValueError):
                return None

        n_val = 0
        if "physics_v1" in by_model.index:
            n_val = int(by_model.at["physics_v1", "n"] or 0)
        elif "naive" in by_model.index:
            n_val = int(by_model.at["naive", "n"] or 0)

        rt_str = run_ts_val.isoformat() if hasattr(run_ts_val, "isoformat") else str(run_ts_val)
        points.append(
            EtaTrendPoint(
                run_ts=rt_str,
                naive_mae=_mae("naive"),
                route_mae=_mae("naive+route"),
                physics_mae=_mae("physics_v1"),
                n=n_val,
            )
        )
    return EtaTrendResponse(points=points)


@router.get("/api/analytics/eta-by-target", response_model=EtaByTargetResponse, tags=["analytics"])
def analytics_eta_by_target():
    """Per-target physics_v1 accuracy vs naive baseline.

    Reads ``eta_metrics_by_target`` (populated by the hourly analytics build once
    at least one scored run has landed). Returns physics_v1 rows enriched with the
    naive baseline MAE for the same target so the frontend can render the
    improvement delta. Rows sorted best -> worst by physics median absolute error.
    """
    try:
        df = db.query(
            "SELECT model, target_id, n, med_abs_err_h, bias_h, p90_abs_err_h, "
            "       mape, interval_coverage, run_ts "
            "FROM eta_metrics_by_target "
            "WHERE run_ts = (SELECT max(run_ts) FROM eta_metrics_by_target) "
            "ORDER BY model, target_id",
            db=db.analytics_db_path(),
        )
    except Exception:
        return EtaByTargetResponse(run_ts=None, rows=[])
    if df.empty:
        return EtaByTargetResponse(run_ts=None, rows=[])

    run_ts_val = df["run_ts"].iloc[0]
    run_ts_str = run_ts_val.isoformat() if hasattr(run_ts_val, "isoformat") else str(run_ts_val)

    try:
        targets_df = db.query(
            "SELECT target_id, name, target_type, is_canal FROM eta_targets",
            db=db.analytics_db_path(),
        )
        target_meta = {r["target_id"]: r for r in targets_df.to_dict("records")}
    except Exception:
        target_meta = {}

    naive_rows = df[df["model"] == "naive"].set_index("target_id")
    physics_rows = df[df["model"] == "physics_v1"]

    rows: list[EtaByTargetRow] = []
    for r in physics_rows.to_dict("records"):
        tid = str(r["target_id"])
        meta = target_meta.get(tid, {})
        naive_mae: float | None = None
        if tid in naive_rows.index:
            v = naive_rows.at[tid, "med_abs_err_h"]
            naive_mae = (
                float(v) if v is not None and not (isinstance(v, float) and math.isnan(v)) else None
            )

        def _float(x) -> float | None:
            try:
                v = float(x)
                return None if math.isnan(v) else v
            except (TypeError, ValueError):
                return None

        rows.append(
            EtaByTargetRow(
                target_id=tid,
                name=str(meta.get("name", tid.split(":")[-1])),
                target_type=str(meta.get("target_type", "port")),
                is_canal=bool(meta.get("is_canal", False)),
                n=int(r["n"]),
                med_abs_err_h=_float(r["med_abs_err_h"]),
                bias_h=_float(r["bias_h"]),
                p90_abs_err_h=_float(r["p90_abs_err_h"]),
                mape=_float(r["mape"]),
                interval_coverage=_float(r["interval_coverage"]),
                naive_med_abs_err_h=naive_mae,
            )
        )

    rows.sort(key=lambda x: x.med_abs_err_h if x.med_abs_err_h is not None else float("inf"))
    return EtaByTargetResponse(run_ts=run_ts_str, rows=rows)


@router.get(
    "/api/analytics/eta-upcoming", response_model=UpcomingArrivalsResponse, tags=["analytics"]
)
def analytics_eta_upcoming(
    horizon_h: int = 96, target_id: str | None = None, target_type: str = "all"
):
    """Predicted inbound vessels arriving within ``horizon_h`` hours.

    Reads live ``eta_predictions`` (updated hourly) and joins with ``eta_targets``
    for names, plus the live AIS feed for current position / SOG. Only includes
    vessels whose physics_v1 P50 ETA falls within the horizon.

    ``target_id`` filters to a single target (e.g. 'cp:suez'). ``target_type``
    filters by type ('chokepoint' | 'port' | 'all').
    """
    try:
        now_dt = datetime.now(UTC).replace(tzinfo=None)

        pred_df = db.query(
            "SELECT p.mmsi, p.target_id, p.as_of, p.route_dist_nm, "
            "       p.eta_low_h AS eta_p10_h, p.eta_p50_h, p.eta_high_h AS eta_p90_h, "
            "       (epoch(p.as_of) + p.eta_p50_h * 3600 - epoch(now()))::DOUBLE / 3600 "
            "           AS remaining_p50_h "
            "FROM eta_predictions p "
            "WHERE p.eta_p50_h IS NOT NULL "
            "  AND (epoch(p.as_of) + p.eta_p50_h * 3600 - epoch(now())) / 3600.0 >= 0.25 "
            "  AND epoch(p.as_of) + p.eta_p50_h * 3600 - epoch(now()) <= ? * 3600",
            [float(horizon_h)],
            db=db.analytics_db_path(),
        )
    except Exception:
        return UpcomingArrivalsResponse(
            as_of=datetime.now().isoformat(timespec="seconds"),
            horizon_h=horizon_h,
            target_id=target_id,
            total=0,
            rows=[],
        )

    if pred_df.empty:
        return UpcomingArrivalsResponse(
            as_of=datetime.now().isoformat(timespec="seconds"),
            horizon_h=horizon_h,
            target_id=target_id,
            total=0,
            rows=[],
        )

    # Join with target metadata
    try:
        targets_df = db.query(
            "SELECT target_id, name, target_type FROM eta_targets",
            db=db.analytics_db_path(),
        )
        target_meta = {r["target_id"]: r for r in targets_df.to_dict("records")}
    except Exception:
        target_meta = {}

    # Apply target_id / target_type filters
    if target_id:
        pred_df = pred_df[pred_df["target_id"] == target_id]
    if target_type != "all":
        valid_tids = {tid for tid, m in target_meta.items() if m.get("target_type") == target_type}
        pred_df = pred_df[pred_df["target_id"].isin(valid_tids)]

    # Join live AIS early to filter out Small segment before building rows
    try:
        stale_cutoff = now_dt - timedelta(hours=db.STALE_HOURS)
        _live_pre = db.query(
            "SELECT mmsi, segment FROM live_positions WHERE updated_ts >= ?",
            [stale_cutoff],
            db=db.db_path(),
        )
        if not _live_pre.empty:
            _small_mmsis = set(
                _live_pre[_live_pre["segment"] == "Small"]["mmsi"].dropna().astype(int).tolist()
            )
            if _small_mmsis:
                pred_df = pred_df[~pred_df["mmsi"].astype(int).isin(_small_mmsis)]
    except Exception:
        pass

    if pred_df.empty:
        return UpcomingArrivalsResponse(
            as_of=now_dt.isoformat(timespec="seconds"),
            horizon_h=horizon_h,
            target_id=target_id,
            total=0,
            rows=[],
        )

    # Join live AIS for vessel metadata + current position
    try:
        stale_cutoff = now_dt - timedelta(hours=db.STALE_HOURS)
        live_df = db.query(
            "SELECT mmsi, name, kind, segment, draught, lat, lon, sog "
            "FROM live_positions "
            "WHERE updated_ts >= ?",
            [stale_cutoff],
            db=db.db_path(),
        )
        live_meta: dict[int, dict] = {}
        for r in live_df.to_dict("records"):
            live_meta[int(r["mmsi"])] = {
                "name": r.get("name"),
                "kind": r.get("kind"),
                "segment": r.get("segment"),
                "draught": r.get("draught"),
                "lat": r.get("lat"),
                "lon": r.get("lon"),
                "sog": r.get("sog"),
            }
    except Exception:
        live_meta = {}

    rows: list[UpcomingVessel] = []
    for r in pred_df.to_dict("records"):
        mmsi = int(r["mmsi"])
        tid = str(r["target_id"])
        meta = target_meta.get(tid, {})
        ais = live_meta.get(mmsi, {})

        def _fn(x) -> float | None:
            try:
                v = float(x)
                return None if math.isnan(v) else v
            except (TypeError, ValueError):
                return None

        # Compute remaining hours for P10/P90 by offsetting P50 prediction width.
        # P10/P90 remaining = remaining_p50 +/- the original quantile width.
        # Clamp P10 to 0 (remaining can't be negative) but keep P90 unclamped
        # so callers can see the full uncertainty range.
        rem = _fn(r["remaining_p50_h"])
        p50_orig = _fn(r["eta_p50_h"])
        p10_orig = _fn(r["eta_p10_h"])
        p90_orig = _fn(r["eta_p90_h"])
        if rem is not None and p50_orig is not None:
            p10_rem = max(0.0, rem - (p50_orig - p10_orig)) if p10_orig is not None else None
            p90_rem = rem + (p90_orig - p50_orig) if p90_orig is not None else None
        else:
            p10_rem = None
            p90_rem = None

        # Derive laden from draught + segment-specific threshold (bool | None)
        seg_s = str_or_none(ais.get("segment")) or ""
        d_raw = ais.get("draught")
        d_f = float(d_raw) if d_raw is not None and str(d_raw) not in ("", "nan") else None
        from analytics.zones import DESIGN_DRAUGHT as _DD2

        design = float(_DD2.get(seg_s, 0) or 0)
        if d_f is not None and d_f > 0:
            if design > 0:
                laden_b: bool | None = (
                    True if d_f >= 0.80 * design else (False if d_f <= 0.65 * design else None)
                )
            else:
                laden_b = d_f > 5
        else:
            laden_b = None

        rows.append(
            UpcomingVessel(
                mmsi=mmsi,
                name=ais.get("name") or None,
                segment=seg_s or None,
                laden=laden_b,
                target_id=tid,
                target_name=str(meta.get("name", tid.split(":")[-1])),
                target_type=str(meta.get("target_type", "port")),
                remaining_h=rem if rem is not None else 0.0,
                eta_p10_h=p10_rem,
                eta_p90_h=p90_rem,
                route_dist_nm=_fn(r["route_dist_nm"]),
                sog=_fn(ais.get("sog")),
                lat=_fn(ais.get("lat")),
                lon=_fn(ais.get("lon")),
            )
        )

    # Sort by remaining hours ascending (soonest first)
    rows.sort(key=lambda v: v.remaining_h)

    return UpcomingArrivalsResponse(
        as_of=now_dt.isoformat(timespec="seconds"),
        horizon_h=horizon_h,
        target_id=target_id,
        total=len(rows),
        rows=rows,
    )


@router.get("/api/analytics/arrivals", response_model=ArrivalsResponse, tags=["analytics"])
def analytics_arrivals(days: int = 14, target_type: str = "all", top_n: int = 20):
    """Ground-truth arrival ranking: where vessels *actually* arrived, mined from AIS.

    Distinct from `/api/analytics/ports`, which ranks the free-text *stated*
    destination (garbage-in). This reads `eta_arrivals` (True ETA Phase A): per
    resolved chokepoint/port target, one closest-approach arrival per voyage
    episode, deduplicated. Returns the busiest targets over the window with their
    distinct-vessel count, laden share, dominant segment and last-seen arrival,
    plus window totals. `target_type` filters to 'chokepoint' | 'port' | 'all'.
    """
    days = max(1, min(90, days))
    top_n = max(1, min(100, top_n))
    if target_type not in ("all", "chokepoint", "port"):
        target_type = "all"
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days)
    _db = db.analytics_db_path()

    type_clause = "" if target_type == "all" else "AND t.target_type = ?"
    params: list = [cutoff]
    if target_type != "all":
        params.append(target_type)
    params.append(top_n)

    try:
        df = db.query(
            "SELECT a.target_id, t.name, t.target_type, t.is_canal, "
            "       COUNT(*) AS arrivals, "
            "       COUNT(DISTINCT a.mmsi) AS vessels, "
            "       AVG(CASE WHEN a.laden THEN 1.0 WHEN a.laden IS NOT NULL THEN 0.0 END) AS laden_share, "
            "       mode(a.segment) AS top_segment, "
            "       MAX(a.arrival_ts) AS last_arrival_ts "
            "FROM eta_arrivals a JOIN eta_targets t USING(target_id) "
            f"WHERE a.arrival_ts >= ? AND a.segment != 'Small' {type_clause} "
            "GROUP BY a.target_id, t.name, t.target_type, t.is_canal "
            "ORDER BY arrivals DESC, vessels DESC "
            "LIMIT ?",
            params,
            db=_db,
        )
    except Exception:
        # eta_arrivals/eta_targets absent on an older analytics DB
        df = pd.DataFrame()

    now_iso = datetime.now(UTC).replace(tzinfo=None, microsecond=0).isoformat()
    if df.empty:
        return ArrivalsResponse(
            as_of=now_iso,
            window_days=days,
            target_type=target_type,
            total_arrivals=0,
            total_vessels=0,
            rows=[],
        )

    def _share(v):
        return round(float(v), 3) if v is not None and not pd.isna(v) else None

    rows = [
        ArrivalTarget(
            target_id=str(r["target_id"]),
            name=str(r["name"]),
            target_type=str(r["target_type"]),
            is_canal=bool(r["is_canal"]),
            arrivals=int(r["arrivals"]),
            vessels=int(r["vessels"]),
            laden_share=_share(r["laden_share"]),
            top_segment=str_or_none(r["top_segment"]),
            last_arrival_ts=iso(r["last_arrival_ts"]),
        )
        for r in df.to_dict("records")
    ]

    # Window totals respect the same target_type filter but are NOT capped by top_n.
    tot_params: list = [cutoff]
    if target_type != "all":
        tot_params.append(target_type)
    tot = db.query(
        "SELECT COUNT(*) AS arrivals, COUNT(DISTINCT a.mmsi) AS vessels "
        "FROM eta_arrivals a JOIN eta_targets t USING(target_id) "
        f"WHERE a.arrival_ts >= ? {type_clause}",
        tot_params,
        db=_db,
    )
    total_arrivals = int(tot.iloc[0]["arrivals"]) if not tot.empty else 0
    total_vessels = int(tot.iloc[0]["vessels"]) if not tot.empty else 0

    return ArrivalsResponse(
        as_of=now_iso,
        window_days=days,
        target_type=target_type,
        total_arrivals=total_arrivals,
        total_vessels=total_vessels,
        rows=rows,
    )


# ---------------------------------------------------------------------------
# /eta page: live predictions, the live ledger score, the out-of-time result
# ---------------------------------------------------------------------------


def _fnum(x) -> float | None:
    """Float or None for a DuckDB value that may be NULL / NaN."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def _ts(x) -> str | None:
    if x is None or pd.isna(x):
        return None
    return x.isoformat() if hasattr(x, "isoformat") else str(x)


@router.get("/api/analytics/eta-live", response_model=EtaLiveResponse, tags=["analytics"])
def analytics_eta_live(
    limit: int = 200,
    horizon_h: int = 168,
    target_type: str = "all",
    method: str = "all",
    min_chance: float = 0.0,
):
    """The ETAs being served right now, soonest first, with the model that serves each.

    Reads `eta_predictions` (rewritten by the analytics job) and joins the live AIS feed for
    the vessel name. `method` is what serves the row: 'ml' for ports under 48 h
    (`analytics.eta_recent`), 'naive' (distance / speed) for straits. When that model has no
    estimate, the choice of `/api/analytics/eta-gate` stands, 'physics' included. A port both
    guessed from the course and reported by the crew is listed once, as reported. A row
    whose `eta_naive_h` is 48 h or more is too far out to publish as a time. Remaining hours are recomputed against the clock, so a prediction a
    few hours old still reads correctly. An ETA the ship can no longer make from where it was last
    heard is left out and counted in `n_out_of_reach` (`runner_eta.out_of_reach`), and the rows too
    far out for a time come last. `p_arrive` is the chance, stated at issue, that the
    vessel is seen arriving there (`/api/analytics/eta-arrival-prob`); `min_chance` above 0 keeps
    only the rows at or over it, so those without a chance go too. `limit` caps the rows (max 1000); `total` and
    `by_method` count every match.
    """
    now_dt = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    limit = max(1, min(int(limit), 1000))
    empty = EtaLiveResponse(
        as_of=now_dt.isoformat(), horizon_h=horizon_h, total=0, by_method={}, rows=[]
    )
    try:
        df = db.query(
            # p.*: naming a column the batch job has not created yet would blank the page.
            "SELECT p.*, "
            "       (epoch(p.as_of) + p.eta_p50_h * 3600 - epoch(now()))::DOUBLE / 3600 "
            "           AS remaining_p50_h "
            "FROM eta_predictions p "
            "WHERE p.eta_p50_h IS NOT NULL "
            "  AND (epoch(p.as_of) + p.eta_p50_h * 3600 - epoch(now())) / 3600.0 >= 0.25 "
            "  AND (epoch(p.as_of) + p.eta_p50_h * 3600 - epoch(now())) <= ? * 3600",
            [float(horizon_h)],
            db=db.analytics_db_path(),
        )
    except Exception:
        return empty
    if df.empty:
        return empty
    if target_type != "all":
        df = df[df["target_type"] == target_type]
    if method != "all":
        df = df[df["method"] == method]
    if min_chance > 0:
        df = df[df["p_arrive"] >= min_chance] if "p_arrive" in df.columns else df.iloc[:0]
    if df.empty:
        return empty
    # After the filters, so "Ports" keeps a port that the crew reports too.
    df = df[~_runner_eta.listed_twice(df)]

    live = db.query(
        f"SELECT mmsi, name, lat, lon, updated_ts FROM {LIVE_HEARD} WHERE updated_ts > ?",
        [visible_cutoff()],
    )
    names = (
        {}
        if live.empty
        else {int(m): str_or_none(n) for m, n in zip(live["mmsi"], live["name"], strict=True)}
    )
    late = _runner_eta.out_of_reach(df, live, _runner_eta.target_reach(), pd.Timestamp(now_dt))
    n_out_of_reach = int(late.sum())
    df = df[~late]

    observed, destinations = _runner_eta.observed_targets(), _runner_eta.observed_destinations()
    df = df.assign(vague=df["eta_naive_h"] >= VAGUE_FROM_H).sort_values(
        ["vague", "remaining_p50_h"]
    )
    by_method = {str(k): int(v) for k, v in df["method"].value_counts().items()}
    rows: list[EtaLiveRow] = []
    for r in df.head(limit).to_dict("records"):
        rem = float(r["remaining_p50_h"])
        p50, lo, hi = _fnum(r["eta_p50_h"]), _fnum(r["eta_low_h"]), _fnum(r["eta_high_h"])
        rows.append(
            EtaLiveRow(
                mmsi=int(r["mmsi"]),
                name=names.get(int(r["mmsi"])),
                segment=str_or_none(r["segment"]),
                target_id=str(r["target_id"]),
                target_name=str_or_none(r["target_name"]) or str(r["target_id"]),
                target_type=str(r["target_type"]),
                target_observed=_runner_eta.target_observed(
                    str(r["target_id"]), str(r["target_type"]), observed, destinations
                ),
                method=str(r["method"]),
                lead_bucket=lead_bucket(VAGUE_FROM_H if r["vague"] else rem),
                remaining_p50_h=round(rem, 2),
                # The band keeps the width it was issued with, around the clock-corrected P50.
                remaining_p10_h=round(max(0.0, rem - (p50 - lo)), 2)
                if p50 is not None and lo is not None
                else None,
                remaining_p90_h=round(rem + (hi - p50), 2)
                if p50 is not None and hi is not None
                else None,
                eta_arrival_ts=_ts(r["eta_arrival_ts"]),
                eta_naive_h=_fnum(r["eta_naive_h"]),
                p_arrive=_fnum(r.get("p_arrive")),
                issued_at=_ts(r["as_of"]) or now_dt.isoformat(),
            )
        )
    return EtaLiveResponse(
        as_of=now_dt.isoformat(),
        horizon_h=horizon_h,
        total=int(len(df)),
        n_out_of_reach=n_out_of_reach,
        by_method=by_method,
        rows=rows,
    )


# -- the live ledger -------------------------------------------------------

_LEDGER_PROJECT = "freight"
# The published record starts on 2026-11-09. Before that a port "arrival" was any closest
# approach inside the ring, so ships passing a port scored as arrivals, and calls were logged
# for targets outside AIS coverage. Since the moment below, a vessel must also have been heard
# within the hour to get an ETA. Calls issued between the two count only if they met that rule
# at issue: the committed list written by `analytics.eta_ledger_heard`, whose dates a test pins
# to this one. Every other row stays in the immutable ledger, uncounted.
_SIGNAL_RULE_FROM = datetime(2026, 12, 12, 11, 23, tzinfo=UTC)
_STATIC_HEARD = Path(__file__).resolve().parents[1] / "static" / "eta_ledger_heard.json"
_NOMINAL_COVERAGE = 0.80
# Arrivals a slice needs before its error figures are shown. Calls are hourly re-issues of
# a few thousand approaches, so a handful of arrivals say nothing about a median.
_LEDGER_MIN_N = 30
_LEDGER_TTL_S = 600.0
_ledger_cache: tuple[float, EtaLedgerResponse] | None = None
_LEAD_ORDER = ["0-6h", "6-12h", "12-24h", "24-48h", "48h+"]
_KIND_ORDER = ["reported_destination", "candidate", "passage"]


def _ledger():
    """The market-data ledger loader. One seam, so tests never reach the live database."""
    from loaders import ledger

    return ledger


def _ledger_cell(key: str, rows: list[dict], n_issued: int | None, n_expired: int) -> EtaLedgerCell:
    """Aggregate arrived ledger rows (abs/signed error, coverage, naive error) for one slice."""
    n = len(rows)
    ok = n >= _LEDGER_MIN_N
    naive = [r["naive_abs_err"] for r in rows if r["naive_abs_err"] is not None]
    cov = [r["covered"] for r in rows if r["covered"] is not None]

    def med(xs: list[float]) -> float | None:
        return round(float(pd.Series(xs).median()), 3) if xs else None

    settled = n + n_expired
    return EtaLedgerCell(
        key=key,
        n_issued=n_issued,
        n_arrived=n,
        n_expired=n_expired,
        arrival_rate=round(n / settled, 4) if settled else None,
        published=ok,
        med_abs_err_h=med([r["abs_err"] for r in rows]) if ok else None,
        bias_h=med([r["signed_err"] for r in rows]) if ok else None,
        naive_med_abs_err_h=med(naive) if len(naive) >= _LEDGER_MIN_N else None,
        interval_coverage=round(sum(cov) / len(cov), 3) if ok and cov else None,
    )


def _heard_calls() -> tuple[list[int], int]:
    """(ledger ids of the pre-rule calls that met the signal rule, how many did not)."""
    raw = json.loads(_STATIC_HEARD.read_text())
    ids = raw["ledger_ids"]
    return ids, int(raw["n_calls"]) - len(ids)


def summarise_ledger(
    counts: pd.DataFrame,
    scored: pd.DataFrame,
    type_counts: pd.DataFrame | None = None,
    n_excluded: int = 0,
) -> EtaLedgerResponse:
    """The ledger's live score from `ledger_counts` and `load_scored` frames (pure).

    Arrived calls carry a score; expired ones (`no_arrival`) are counted, never scored.
    Slices: what the call forecasts (`call_kind`), the lead bucket it was issued in, the
    target type, the serving model. ``type_counts`` (`ledger_counts_by_field` on
    `target_type`) gives the calls logged per kind. ``n_excluded``: calls left out because
    the vessel had not been heard within the hour when they were issued.
    """
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0).isoformat()
    has = not counts.empty
    n_issued = int(counts["n_logged"].sum()) if has else 0
    n_scored = int(counts["n_scored"].sum()) if has else 0
    n_expired_all = int(counts["n_expired"].sum()) if has else 0
    started = counts["first_issued_at"].min() if has else None

    recs: list[dict] = []
    expired: list[dict] = []
    for r in scored.to_dict("records") if not scored.empty else []:
        outcome, score, pred = r.get("outcome") or {}, r.get("score"), r.get("prediction") or {}
        base = {
            "lead": str(r["horizon"]),
            "model": str(r["model"]),
            "ttype": str(pred.get("target_type") or "unknown"),
            "kind": call_kind_of(pred.get("target_type")),
        }
        if outcome.get("status") == "arrived" and score:
            naive_h, actual_h = pred.get("naive_h"), outcome.get("actual_h")
            cov = score.get("covered")
            recs.append(
                {
                    **base,
                    "abs_err": float(score["abs_err_h"]),
                    "signed_err": float(score["signed_err_h"]),
                    "covered": None if cov is None else float(cov),
                    "naive_abs_err": abs(float(naive_h) - float(actual_h))
                    if naive_h is not None and actual_h is not None
                    else None,
                }
            )
        elif outcome.get("status") == "no_arrival":
            expired.append(base)

    def cells(field: str, order: list[str] | None, issued: dict[str, int] | None):
        keys = sorted({r[field] for r in recs} | {r[field] for r in expired} | set(issued or {}))
        if order:
            keys = [k for k in order if k in keys] + [k for k in keys if k not in order]
        return [
            _ledger_cell(
                k,
                [r for r in recs if r[field] == k],
                None if issued is None else issued.get(k, 0),
                sum(1 for e in expired if e[field] == k),
            )
            for k in keys
        ]

    def issued_by(col: str) -> dict[str, int]:
        if not has:
            return {}
        return {str(k): int(v) for k, v in counts.groupby(col)["n_logged"].sum().items()}

    issued_by_kind: dict[str, int] = {}
    if type_counts is not None and not type_counts.empty:
        for r in type_counts.to_dict("records"):
            kind = call_kind_of(r["value"])
            issued_by_kind[kind] = issued_by_kind.get(kind, 0) + int(r["n_logged"])

    return EtaLedgerResponse(
        available=True,
        as_of=now,
        started_at=_ts(started) if has else None,
        n_issued=n_issued,
        n_pending=max(0, n_issued - n_scored),
        n_arrived=max(0, n_scored - n_expired_all),
        n_expired=n_expired_all,
        n_excluded=n_excluded,
        signal_rule_from=_SIGNAL_RULE_FROM.replace(tzinfo=None).isoformat(),
        nominal_coverage=_NOMINAL_COVERAGE,
        min_n=_LEDGER_MIN_N,
        overall=_ledger_cell("all", recs, n_issued, n_expired_all) if n_issued else None,
        by_call_kind=cells("kind", _KIND_ORDER, issued_by_kind),
        by_lead=cells("lead", _LEAD_ORDER, issued_by("horizon")),
        by_target_type=cells("ttype", None, None),
        by_model=cells("model", None, issued_by("model")),
    )


@router.get("/api/analytics/eta-ledger", response_model=EtaLedgerResponse, tags=["analytics"])
def analytics_eta_ledger():
    """Live accuracy of every ETA the hub has issued, from the forecast ledger.

    The ledger (PG `market_data.forecast_ledger`, read through the market-data loader)
    logs each ETA before it can have arrived and scores it once the vessel gets there, so
    this is out-of-sample by construction and cannot be backfilled. Median error, bias
    and interval coverage are published per slice only from `min_n` arrivals on; a slice
    below that shows its counts and nothing else. Only calls whose vessel had been heard
    within the hour at issue count; `n_excluded` is how many did not. An unreadable ledger returns
    `available: false`, never an error. Cached for ten minutes: the ledger moves hourly.
    """
    global _ledger_cache
    now = time.monotonic()
    if _ledger_cache is not None and now - _ledger_cache[0] < _LEDGER_TTL_S:
        return _ledger_cache[1]
    try:
        ledger = _ledger()
        heard, n_excluded = _heard_calls()
        window = {"since": _SIGNAL_RULE_FROM, "include_ids": heard}
        counts = ledger.ledger_counts(_LEDGER_PROJECT, **window)
        scored = (
            ledger.load_scored(_LEDGER_PROJECT, **window) if not counts.empty else pd.DataFrame()
        )
        type_counts = (
            ledger.ledger_counts_by_field(_LEDGER_PROJECT, "target_type", **window)
            if not counts.empty
            else pd.DataFrame()
        )
        out = summarise_ledger(counts, scored, type_counts, n_excluded)
    except Exception:
        log.warning("eta-ledger: ledger unreadable", exc_info=True)
        return EtaLedgerResponse(
            available=False,
            as_of=datetime.now(UTC).replace(tzinfo=None, microsecond=0).isoformat(),
            started_at=None,
            n_issued=0,
            n_pending=0,
            n_arrived=0,
            n_expired=0,
            nominal_coverage=_NOMINAL_COVERAGE,
            min_n=_LEDGER_MIN_N,
            overall=None,
            by_lead=[],
            by_target_type=[],
            by_model=[],
        )
    _ledger_cache = (now, out)
    return out


# -- which estimate is served where ------------------------------------------

_STATIC_GATE = Path(__file__).resolve().parents[1] / "static" / "eta_gate.json"


@router.get("/api/analytics/eta-gate", response_model=EtaGateResponse, tags=["analytics"])
def analytics_eta_gate():
    """The dated decision on which estimate serves each case (`analytics.eta_gate`).

    The model is served only where it beat great-circle distance / current speed on live
    calls; every other case gets distance / speed. The figures are the ones it was decided on.
    """
    return EtaGateResponse(**json.loads(_STATIC_GATE.read_text()))


# -- the chance beside each ETA ----------------------------------------------

_STATIC_PROB = Path(__file__).resolve().parents[1] / "static" / "eta_arrival_prob.json"


@router.get(
    "/api/analytics/eta-arrival-prob", response_model=EtaArrivalProbResponse, tags=["analytics"]
)
def analytics_eta_arrival_prob():
    """How the chance of arrival was checked, and what a wrong port costs an ETA.

    From the committed fit (`analytics.eta_arrival_prob`): every figure is on nights the fit had
    not seen. "Arrived" means seen by AIS before the call's deadline.
    """
    return EtaArrivalProbResponse(**json.loads(_STATIC_PROB.read_text()))


# -- the out-of-time result --------------------------------------------------

_STATIC_OOT = Path(__file__).resolve().parents[1] / "static" / "eta_oot.json"


@router.get("/api/analytics/eta-oot", response_model=EtaOotResponse, tags=["analytics"])
def analytics_eta_oot():
    """The dated out-of-time validation of the ETA model (`analytics.eta_oot`).

    A research result, not a live score: the weekly-retrain pipeline trained on arrivals
    before a cutoff and scored once on arrivals after it, with the 2026-08/09 AIS outage
    excluded and counted. Served from the committed `app/static/eta_oot.json`; the file
    carries its own run date, cutoff and spans. Absent file gives `available: false`.
    """
    try:
        raw = json.loads(_STATIC_OOT.read_text())
    except (OSError, ValueError):
        return EtaOotResponse(
            available=False,
            label="No out-of-time result has been generated yet.",
            run_date=None,
            run_ts=None,
            cutoff=None,
            pipeline="analytics.eta_oot",
            train=None,
            test=None,
            outage=None,
            canal_staging_h={},
            champion_map={},
            demoted={},
            publish_floor=None,
            bootstrap=None,
            models=[],
            rows=[],
            comparisons=[],
            in_sample=None,
            notes=[],
        )
    raw.pop("kind", None)
    raw.pop("peak_rss_mb", None)
    raw.pop("wall_s", None)
    return EtaOotResponse(available=True, **raw)
