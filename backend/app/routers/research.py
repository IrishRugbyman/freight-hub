"""Research-backed tabs: transport-arb routes and the Capesize dispersion backtest."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException
from loaders.freight import load_ais_dispersion

from .. import db
from ..schemas import (
    AisDispersionRow,
    DispersionResponse,
    RoutesResponse,
)

router = APIRouter()

_DISPERSION = Path(__file__).resolve().parents[1] / "static" / "dispersion_default.json"


@router.get("/api/routes", response_model=RoutesResponse)
def routes():
    """Transport-arb route matrix, frozen every 6 h by ``analytics.snapshot_routes``.

    The snapshot carries its own ``as_of`` and ``prices_as_of``, so a batch that stopped
    running shows as an ageing page, never as today's matrix.
    """
    path = db.routes_snapshot_path()
    if not path.exists():
        raise HTTPException(status_code=503, detail="route matrix not computed yet")
    return RoutesResponse.model_validate_json(path.read_text())


@router.get("/api/dispersion", response_model=DispersionResponse)
def dispersion():
    """Freight-dispersion backtest results (a dated archive, committed as static JSON)."""
    return DispersionResponse.model_validate_json(_DISPERSION.read_text())


@router.get("/api/dispersion/live", response_model=list[AisDispersionRow])
def dispersion_live(segment: str | None = None):
    """Live AIS fleet-dispersion series from commo.duckdb (last 2 years, long format)."""
    end = date.today()
    start = end - timedelta(days=730)
    df = load_ais_dispersion(start, end, segment=segment)
    if df.empty:
        return []
    rows = []
    for idx, row in df.iterrows():
        rows.append(
            AisDispersionRow(
                date=str(idx.date()),
                kind=str(row.get("kind", "")),
                segment=str(row.get("segment", "")),
                vessel_count=int(row.get("vessel_count", 0)),
                dispersion_nm=round(float(row.get("dispersion_nm", 0)), 2),
            )
        )
    return rows
