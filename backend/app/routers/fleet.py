"""Fleet registry view: the filterable vessel table, KPIs, owner/flag risk, CSV export."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Response

from .. import db
from .. import fleet as _fleet
from ..common import iso
from ..schemas import (
    FlagRiskResponse,
    FlagRiskRow,
    FleetAgeBand,
    FleetAgeResponse,
    FleetFacets,
    FleetKPIs,
    FleetResponse,
    FleetShip,
    OwnerRiskItem,
    OwnerRiskResponse,
)

router = APIRouter()


Filters = Annotated[_fleet.FleetFilters, Depends()]


@router.get("/api/fleet", response_model=FleetResponse)
def fleet(filters: Filters, sort: str = "ship_name", order: str = "asc", page: int = 1):
    """Filterable, sortable, paginated fleet list (registry + sanctioned ships + live AIS)."""
    return _fleet.query_fleet(filters, sort=sort, order=order, page=page)


@router.get("/api/fleet/facets", response_model=FleetFacets)
def fleet_facets(filters: Filters):
    """Values of each filter menu with the number of ships each would list."""
    return _fleet.query_facets(filters)


@router.get("/api/fleet/owner-risk", response_model=OwnerRiskResponse)
def fleet_owner_risk(min_vessels: int = 2, top_n: int = 30):
    """Owner concentration analysis: which owners control the most high-risk tonnage.

    Only includes owners with >= min_vessels (clamped 1-10) vessels in the registry.
    Returns top_n owners by avg risk score (clamped 1-100).
    """
    min_vessels = max(1, min(10, min_vessels))
    top_n = max(1, min(100, top_n))

    df = db.pg_query(
        "SELECT owner, risk_score, flag, ofac_sanctioned "
        "FROM vessels "
        "WHERE fetch_ok = true AND owner IS NOT NULL AND risk_score IS NOT NULL",
    )
    if df.empty:
        return OwnerRiskResponse(as_of=iso(datetime.now(UTC).replace(tzinfo=None)) or "", rows=[])

    rows = []
    for owner, grp in df.groupby("owner"):
        if len(grp) < min_vessels:
            continue
        avg_risk = float(grp["risk_score"].mean())
        max_risk = int(grp["risk_score"].max())
        high_risk = int((grp["risk_score"] >= 50).sum())
        ofac_count = (
            int(grp["ofac_sanctioned"].fillna(False).astype(bool).sum())
            if "ofac_sanctioned" in grp.columns
            else 0
        )
        flags = sorted(set(grp["flag"].dropna().tolist()))[:5]
        rows.append(
            OwnerRiskItem(
                owner=str(owner),
                vessel_count=len(grp),
                avg_risk_score=round(avg_risk, 1),
                max_risk_score=max_risk,
                high_risk_count=high_risk,
                ofac_count=ofac_count,
                flags=flags,
            )
        )

    rows.sort(key=lambda r: r.avg_risk_score, reverse=True)
    return OwnerRiskResponse(
        as_of=iso(datetime.now(UTC).replace(tzinfo=None)) or "",
        rows=rows[:top_n],
    )


@router.get("/api/fleet/flag-risk", response_model=FlagRiskResponse)
def fleet_flag_risk(top_n: int = 30):
    """Flag-state risk analysis: which flags concentrate the most risk tonnage.

    Groups vessel_registry by flag (fetch_ok=true, risk_score not null).
    Sorts by avg_risk_score descending. top_n clamped 5-100.
    """
    top_n = max(5, min(100, top_n))
    df = db.pg_query(
        "SELECT flag, flag_code, risk_score, "
        "       COALESCE(ofac_sanctioned, false) AS ofac_sanctioned, "
        "       paris_mou, tokyo_mou "
        "FROM vessels "
        "WHERE fetch_ok = true AND flag IS NOT NULL AND risk_score IS NOT NULL",
    )
    if df.empty:
        return FlagRiskResponse(as_of=iso(datetime.now(UTC).replace(tzinfo=None)) or "", rows=[])

    rows = []
    for flag, grp in df.groupby("flag"):
        avg_risk = float(grp["risk_score"].mean())
        max_risk = int(grp["risk_score"].max())
        high_risk = int((grp["risk_score"] >= 50).sum())
        ofac_count = (
            int(grp["ofac_sanctioned"].fillna(False).astype(bool).sum())
            if "ofac_sanctioned" in grp.columns
            else 0
        )
        flag_code_vals = grp["flag_code"].dropna().tolist()
        flag_code = flag_code_vals[0] if flag_code_vals else None
        # Most common paris/tokyo MOU status for this flag
        paris_counts = grp["paris_mou"].dropna().value_counts()
        tokyo_counts = grp["tokyo_mou"].dropna().value_counts()
        paris_mou = paris_counts.index[0] if len(paris_counts) > 0 else None
        tokyo_mou = tokyo_counts.index[0] if len(tokyo_counts) > 0 else None
        rows.append(
            FlagRiskRow(
                flag=str(flag),
                flag_code=flag_code,
                vessel_count=len(grp),
                avg_risk_score=round(avg_risk, 1),
                max_risk_score=max_risk,
                high_risk_count=high_risk,
                ofac_count=ofac_count,
                paris_mou=paris_mou,
                tokyo_mou=tokyo_mou,
            )
        )

    rows.sort(key=lambda r: r.avg_risk_score, reverse=True)
    return FlagRiskResponse(
        as_of=iso(datetime.now(UTC).replace(tzinfo=None)) or "",
        rows=rows[:top_n],
    )


@router.get("/api/fleet/kpis", response_model=FleetKPIs)
def fleet_kpis():
    """Aggregate risk KPIs of the fleet list: registry size, risk bands, sanctioned ships."""
    return _fleet.query_kpis()


@router.get("/api/fleet/age", response_model=FleetAgeResponse)
def fleet_age():
    """Fleet age distribution by 5-year bands from vessel registry.

    Includes avg risk score and high-risk count per band. Shows how vessel age
    correlates with risk profile across the registry.
    """
    ref_year = datetime.now(UTC).year
    df = db.pg_query(
        "SELECT year_built, risk_score, COALESCE(ofac_sanctioned, false) AS ofac_sanctioned, dwt "
        "FROM vessels WHERE fetch_ok = true AND year_built IS NOT NULL",
    )
    if df.empty:
        return FleetAgeResponse(
            as_of=iso(datetime.now(UTC).replace(tzinfo=None)) or "",
            reference_year=ref_year,
            bands=[],
        )

    df["age"] = ref_year - df["year_built"].astype(int)
    df["band"] = pd.cut(
        df["age"],
        bins=[0, 5, 10, 15, 20, 25, 200],
        labels=["0-4", "5-9", "10-14", "15-19", "20-24", "25+"],
        right=False,
    )

    bands = []
    for band_label in ["0-4", "5-9", "10-14", "15-19", "20-24", "25+"]:
        grp = df[df["band"] == band_label]
        if grp.empty:
            continue
        scored = grp[grp["risk_score"].notna()]
        avg_risk = round(float(scored["risk_score"].mean()), 1) if not scored.empty else None
        high_risk = int((scored["risk_score"] >= 50).sum()) if not scored.empty else 0
        dwt_vals = grp["dwt"].dropna()
        avg_dwt = round(float(dwt_vals.mean()), 0) if not dwt_vals.empty else None
        bands.append(
            FleetAgeBand(
                age_band=band_label,
                vessel_count=len(grp),
                avg_risk_score=avg_risk,
                high_risk_count=high_risk,
                avg_dwt=avg_dwt,
            )
        )

    return FleetAgeResponse(
        as_of=iso(datetime.now(UTC).replace(tzinfo=None)) or "",
        reference_year=ref_year,
        bands=bands,
    )


@router.get("/api/fleet/export")
def fleet_export(filters: Filters, sort: str = "ship_name", order: str = "asc"):
    """Download the filtered fleet as CSV, in the order of the page."""
    return Response(
        _fleet.export_csv(filters, sort=sort, order=order),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=fleet.csv"},
    )


# Last: every other /api/fleet/... path would otherwise be read as an IMO number.
@router.get("/api/fleet/{imo}", response_model=FleetShip)
def fleet_ship(imo: int):
    """One ship of the fleet list, with everything its card shows."""
    ship = _fleet.query_ship(imo)
    if ship is None:
        raise HTTPException(status_code=404, detail="No such ship in the fleet list")
    return ship
