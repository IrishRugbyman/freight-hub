"""Pipeline network: routes, recorded status, disruption events and measured gas flows."""

from __future__ import annotations

import json
import logging
import math
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

import pandas as pd
from fastapi import APIRouter, HTTPException

from ..pipeline_catalogue import lost_capacity, merge_twins
from ..pipeline_geometry import chain_segments
from ..schemas import (
    PipelineEvent,
    PipelineFlowResponse,
    PipelineFlowSummary,
    PipelineSegment,
    PipelinesResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter()

# The registry changes about once a quarter, flows once a day.
_TTL_S = 3600.0
_RETRY_S = 60.0  # after a load with something missing
_pipelines_cache: dict[bool, tuple[float, PipelinesResponse]] = {}  # until, response

_MILES_TO_KM = 1.609344


def _missing(v) -> bool:
    return v is None or v is pd.NaT or (isinstance(v, float) and math.isnan(v))


def _float(v) -> float | None:
    return None if _missing(v) else round(float(v), 3)


def _str(v) -> str | None:
    return None if _missing(v) or v == "" else str(v)


def _segment(r: dict, events: list[PipelineEvent], flow, source: str) -> PipelineSegment:
    """One API row from a loader row; the fields a source does not have stay None."""
    raw = r.get("route_json")
    route = chain_segments(json.loads(raw)) if isinstance(raw, str) and raw else None
    ends = [_float(r.get(k)) for k in ("start_lat", "start_lon", "end_lat", "end_lon")]
    has_ends = None not in ends and ends[:2] != ends[2:]
    miles, km = _float(r.get("length_miles")), _float(r.get("length_km"))
    year = _float(r.get("in_service"))
    transit = r.get("transit_countries")
    state = _str(r.get("commercial_state"))
    return PipelineSegment(
        id=str(r["id"]),
        name=str(r["name"]),
        commodity=str(r["commodity"]),
        physical_state=str(r["physical_state"]),
        capacity_mbd=_float(r.get("capacity_mbd")),
        capacity_bcm_yr=_float(r.get("capacity_bcm_yr")),
        capacity_bcfd=_float(r.get("capacity_bcfd")),
        from_country=str(r["from_country"]),
        to_country=str(r["to_country"]),
        transit_countries=json.loads(transit) if isinstance(transit, str) and transit else [],
        start_lat=ends[0],
        start_lon=ends[1],
        end_lat=ends[2],
        end_lon=ends[3],
        disruption_description=_str(r.get("disruption_description")),
        disruption_event_type=_str(r.get("disruption_event_type")),
        disruption_since=_str(r.get("disruption_since")),
        operator=_str(r.get("operator")),
        length_km=km or (round(miles * _MILES_TO_KM) if miles else None),
        in_service=int(year) if year else None,
        commercial_state=None if state == "unknown" else state,
        last_evidence=_str(r.get("last_evidence_update")),
        owner=_str(r.get("owner")),
        length_miles=miles,
        states_served=_str(r.get("states_served")),
        data_source=source,
        geometry="route" if route else "straight" if has_ends else "none",
        route_coords=route or None,
        merged_ids=r.get("merged_ids", []),
        also_listed_as=r.get("also_listed_as", []),
        events=events,
        flow=flow,
    )


def _events_by_pipeline() -> dict[str, list[PipelineEvent]]:
    from loaders.worldmonitor import load_pipeline_disruptions

    out: dict[str, list[PipelineEvent]] = defaultdict(list)
    df = load_pipeline_disruptions(date(1900, 1, 1), date.today())
    for e in df.sort_values("start_date", ascending=False).to_dict("records"):
        out[e["asset_id"]].append(
            PipelineEvent(
                type=_str(e["event_type"]),
                start=str(e["start_date"]),
                end=_str(e["end_date"]),
                capacity_bcm_yr=_float(e["capacity_offline_bcm"]) or None,
                capacity_mbd=_float(e["capacity_offline_mbd"]) or None,
                description=_str(e["short_description"]),
            )
        )
    return out


def summarise_flows(df: pd.DataFrame) -> dict[str, dict]:
    """Per pipeline: latest reported day, its 7-day mean, and the same week 52 weeks earlier."""
    out = {}
    for pipeline_id, g in df.groupby("pipeline_id"):
        s = g.set_index("period_date")["net_gwh_d"]
        last = max(s.index)

        def week(end: date, s: pd.Series = s) -> float | None:
            days = s[(s.index > end - timedelta(days=7)) & (s.index <= end)]
            return None if days.empty else round(float(days.mean()), 1)

        out[pipeline_id] = {
            "latest_date": last.isoformat(),
            "week_gwh_d": week(last),
            "year_ago_gwh_d": week(last - timedelta(weeks=52)),
        }
    return out


def _flow_summaries() -> dict[str, PipelineFlowSummary]:
    from loaders.pipeline_flows import PIPELINE_METERS, load_pipeline_flows

    today = date.today()
    found = summarise_flows(load_pipeline_flows(today - timedelta(days=400), today))
    return {k: PipelineFlowSummary(where=PIPELINE_METERS[k].where, **v) for k, v in found.items()}


@router.get("/api/pipelines", response_model=PipelinesResponse)
def get_pipelines(disrupted_only: bool = True):
    """Pipelines for the map and the table; offline and reduced ones only by default.

    ``disrupted_only=false`` returns all: the World Monitor registry (CC-BY 4.0) with double
    records folded together, plus the US gas pipelines only RexTag lists. Routes, events and
    flows are extras: if one fails to load, the rest is served, the gap is logged and the next
    request after a minute tries again. Without the registry the answer is 503, never an empty
    list.
    """
    from loaders.worldmonitor import load_pipelines_for_map, load_rextag_us_only_pipelines

    now = time.monotonic()
    cached = _pipelines_cache.get(disrupted_only)
    if cached and now < cached[0]:
        return cached[1]

    try:
        df = load_pipelines_for_map(disrupted_only=disrupted_only)
        if df.empty:
            raise RuntimeError("the pipeline registry is empty")
    except Exception as exc:
        logger.exception("pipelines: registry not loaded")
        if cached:
            _pipelines_cache[disrupted_only] = (now + _RETRY_S, cached[1])
            return cached[1]
        raise HTTPException(503, "The pipeline registry cannot be read right now.") from exc

    routes_loaded = bool(df.attrs.get("routes_loaded", False))
    complete = routes_loaded
    extras: list[dict] = []
    for load in (_events_by_pipeline, _flow_summaries):
        try:
            extras.append(load())
        except Exception:
            logger.exception("pipelines: %s failed", load.__name__)
            extras.append({})
            complete = False
    events, flows = extras

    rows = [
        _segment(r, events.get(r["id"], []), flows.get(r["id"]), "worldmonitor")
        for r in merge_twins(df.to_dict("records"))
    ]
    if not disrupted_only:
        us = load_rextag_us_only_pipelines()
        complete = complete and not us.empty
        rows += [_segment(r, [], None, "rextag") for r in us.to_dict("records")]

    result = PipelinesResponse(
        as_of=datetime.now(UTC).isoformat(),
        disrupted_only=disrupted_only,
        routes_loaded=routes_loaded,
        total_offline=sum(1 for p in rows if p.physical_state == "offline"),
        total_reduced=sum(1 for p in rows if p.physical_state == "reduced"),
        lost_capacity=lost_capacity(rows),
        pipelines=rows,
    )
    _pipelines_cache[disrupted_only] = (now + (_TTL_S if complete else _RETRY_S), result)
    return result


@router.get("/api/pipelines/{pipeline_id}/flow", response_model=PipelineFlowResponse)
def get_pipeline_flow(pipeline_id: str):
    """Daily measured gas flow of one pipeline, all the history we hold (ENTSOG)."""
    from loaders.pipeline_flows import PIPELINE_METERS, load_pipeline_flows

    meter = PIPELINE_METERS.get(pipeline_id)
    if meter is None:
        raise HTTPException(404, "No border point measures this pipeline alone.")
    df = load_pipeline_flows(date(2000, 1, 1), date.today())
    df = df[df["pipeline_id"] == pipeline_id].sort_values("period_date")
    return PipelineFlowResponse(
        id=pipeline_id,
        where=meter.where,
        dates=[d.isoformat() for d in df["period_date"]],
        net_gwh_d=[round(float(v), 1) for v in df["net_gwh_d"]],
    )
