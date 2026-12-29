"""Pipeline network: routes, recorded status, disruption events and measured gas flows."""

from __future__ import annotations

import gzip
import json
import logging
import math
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

import pandas as pd
from fastapi import APIRouter, HTTPException, Request, Response

from ..pipeline_catalogue import listing_order, lost_capacity, merge_twins
from ..pipeline_gem import attach, others, releases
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
# Kept as sent, compressed once: 5,400 rows are 4.6 MB of JSON.
_pipelines_cache: dict[bool, tuple[float, bytes]] = {}  # until, gzipped body


def _missing(v) -> bool:
    return v is None or v is pd.NaT or (isinstance(v, float) and math.isnan(v))


def _float(v) -> float | None:
    return None if _missing(v) else round(float(v), 3)


def _str(v) -> str | None:
    return None if _missing(v) or v == "" else str(v)


def _segment(r: dict, events: list[PipelineEvent], flow, source: str) -> PipelineSegment:
    """One API row from a joined row; the fields a source does not have stay None."""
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
        operator=_str(r.get("operator")),
        owner=_str(r.get("owner")),
        length_km=round(length) if (length := _float(r.get("length_km"))) else None,
        in_service=int(year) if year else None,
        commercial_state=None if state == "unknown" else state,
        states_served=_str(r.get("states_served")),
        data_source=source,
        status_source=r["status_source"],
        status_date=_str(r.get("status_date")),
        evidence_text=_str(r.get("evidence_text")),
        evidence_url=_str(r.get("evidence_url")),
        wiki_url=_str(r.get("wiki_url")),
        geometry=r["geometry"],
        route=r.get("route"),
        route_source=r.get("route_source"),
        site=r.get("site"),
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


def _gem_projects() -> dict[str, dict]:
    from loaders.gem_pipelines import load_gem_pipelines

    df = load_gem_pipelines()
    if df.empty:
        raise RuntimeError("gem_pipelines is empty")
    return {r["project_id"]: r for r in df.to_dict("records")}


def _send(request: Request, body: bytes) -> Response:
    headers = {"Vary": "Accept-Encoding"}
    if "gzip" in request.headers.get("accept-encoding", ""):
        headers["Content-Encoding"] = "gzip"
    else:
        body = gzip.decompress(body)
    return Response(body, media_type="application/json", headers=headers)


@router.get("/api/pipelines", response_model=PipelinesResponse)
def get_pipelines(request: Request, disrupted_only: bool = True):
    """Pipelines for the map and the table; offline and reduced ones only by default.

    ``disrupted_only=false`` returns all: the World Monitor registry (CC-BY 4.0) with double
    records folded together, the US gas pipelines only RexTag lists, and every other pipeline of
    Global Energy Monitor (CC BY 4.0), planned and cancelled ones included. Routes, events, flows
    and GEM are extras: if one fails to load, the rest is served, the gap is logged and the next
    request after a minute tries again. Without the registry the answer is 503, never an empty
    list.
    """
    from loaders.worldmonitor import load_pipelines_for_map, load_rextag_us_only_pipelines

    now = time.monotonic()
    cached = _pipelines_cache.get(disrupted_only)
    if cached and now < cached[0]:
        return _send(request, cached[1])

    try:
        df = load_pipelines_for_map(disrupted_only=disrupted_only)
        if df.empty:
            raise RuntimeError("the pipeline registry is empty")
    except Exception as exc:
        logger.exception("pipelines: registry not loaded")
        if cached:
            _pipelines_cache[disrupted_only] = (now + _RETRY_S, cached[1])
            return _send(request, cached[1])
        raise HTTPException(503, "The pipeline registry cannot be read right now.") from exc

    routes_loaded = bool(df.attrs.get("routes_loaded", False))
    complete = routes_loaded
    extras: list[dict] = []
    for load in (_events_by_pipeline, _flow_summaries, _gem_projects):
        try:
            extras.append(load())
        except Exception:
            logger.exception("pipelines: %s failed", load.__name__)
            extras.append({})
            complete = False
    events, flows, gem = extras

    records = [r | {"list": "worldmonitor"} for r in df.to_dict("records")]
    if not disrupted_only:
        us = load_rextag_us_only_pipelines()
        complete = complete and not us.empty
        records += [r | {"list": "rextag"} for r in us.to_dict("records")]
    known = attach(merge_twins(records), gem)
    rows = [_segment(r, events.get(r["id"], []), flows.get(r["id"]), r["list"]) for r in known]
    if not disrupted_only:
        rows += [_segment(r, [], None, "gem") for r in others(gem, [r["id"] for r in known])]
    rows.sort(key=listing_order)

    result = PipelinesResponse(
        as_of=datetime.now(UTC).isoformat(),
        disrupted_only=disrupted_only,
        routes_loaded=routes_loaded and bool(gem),
        gem_releases={k: f"{month:%Y-%m}" for k, month in releases(gem).items()},
        total_offline=sum(1 for p in rows if p.physical_state == "offline"),
        total_reduced=sum(1 for p in rows if p.physical_state == "reduced"),
        lost_capacity=lost_capacity(rows),
        pipelines=rows,
    )
    body = gzip.compress(result.model_dump_json().encode(), 6)
    _pipelines_cache[disrupted_only] = (now + (_TTL_S if complete else _RETRY_S), body)
    return _send(request, body)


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
