"""The daily brief (``/brief``): what changed in 24 h, ranked by deviation from baseline.

Read-only. The brief is computed by the hourly batch (``analytics.brief``) into
``brief_runs`` / ``brief_items``; this endpoint only serves the newest run.
"""

from __future__ import annotations

import json
import math

from analytics import brief as _brief
from fastapi import APIRouter

from .. import db
from ..common import iso, str_or_none
from ..schemas import BriefCoverage, BriefItem, BriefParams, BriefResponse

router = APIRouter()


def _num(v) -> float | None:
    """A float, or None for NULL / NaN (DuckDB hands NULL doubles back as NaN)."""
    if v is None:
        return None
    f = float(v)
    return None if math.isnan(f) else f


def _details(raw) -> dict:
    try:
        d = json.loads(raw) if isinstance(raw, str) and raw else {}
    except ValueError:
        return {}
    return d if isinstance(d, dict) else {}


def _params() -> BriefParams:
    return BriefParams(
        window_hours=_brief.WINDOW_H,
        baseline_days=_brief.BASELINE_DAYS,
        min_baseline_days=_brief.MIN_BASELINE_DAYS,
        signal_z=_brief.SIGNAL_Z,
        cadence_min=_brief.CADENCE_MIN,
        vessels_min_ratio=_brief.VESSELS_MIN_RATIO,
        region_collapse_ratio=_brief.REGION_COLLAPSE_RATIO,
    )


@router.get("/api/brief", response_model=BriefResponse)
def daily_brief():
    """The latest daily brief, items ranked: signals by |z|, then normal, unjudged, suppressed.

    Items whose window was thinly heard are published as ``coverage`` with the reason, never
    as a move. Empty-but-valid (``available: false``) before the first brief exists.
    """
    path = db.analytics_db_path()
    run = db.query(_brief.LATEST_RUN_SQL, db=path)
    if run.empty:
        return BriefResponse(
            available=False,
            as_of=None,
            generated_at=None,
            window_start=None,
            window_end=None,
            coverage=None,
            n_signal=0,
            n_suppressed=0,
            params=_params(),
            items=[],
        )
    r = run.iloc[0]
    rows = db.query(_brief.ITEMS_SQL, [r["as_of"]], db=path)
    items = [
        BriefItem(
            rank=int(x["rank"]),
            kind=str(x["kind"]),
            key=str(x["key"]),
            label=str(x["label"]),
            unit=str(x["unit"]),
            value=_num(x["value"]),
            baseline_median=_num(x["baseline_median"]),
            baseline_sigma=_num(x["baseline_sigma"]),
            n_baseline=int(x["n_baseline"]),
            delta=_num(x["delta"]),
            z=_num(x["z"]),
            status=str(x["status"]),
            direction=str_or_none(x["direction"]),
            reason=str_or_none(x["reason"]),
            region_coverage=_num(x["cov_region"]),
            details=_details(x["details"]),
        )
        for x in rows.to_dict("records")
    ]
    return BriefResponse(
        available=True,
        as_of=iso(r["as_of"]),
        generated_at=iso(r["generated_ts"]),
        window_start=iso(r["window_start"]),
        window_end=iso(r["window_end"]),
        coverage=BriefCoverage(
            ok=bool(r["cov_ok"]),
            cadence=_num(r["cov_cadence"]),
            ratio=_num(r["cov_ratio"]),
            reason=str_or_none(r["cov_reason"]),
            usable_days=int(r["usable_days"]),
        ),
        n_signal=int(r["n_signal"]),
        n_suppressed=int(r["n_suppressed"]),
        params=_params(),
        items=items,
    )
