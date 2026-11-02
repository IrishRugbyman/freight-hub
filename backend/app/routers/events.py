"""The event log and its Atom / JSON Feed syndication."""

from __future__ import annotations

import json as _json
from datetime import UTC, datetime, timedelta

import pandas as pd
from fastapi import APIRouter
from fastapi.responses import Response

from .. import db
from .. import feed as _feed
from ..common import iso
from ..reroutes import reroute_details_are_real
from ..schemas import (
    AisEvent,
    EventsResponse,
)

router = APIRouter()


_MAX_FILTER_PAGES = 30

# Stored gap rows that share one start_ts with at least this many others are the collector
# restart emptying its vessel dict, not vessels going quiet (see analytics.detect). Rows
# written by the current detector carry ``others_heard`` in details and are never cohorts.
_GAP_COHORT_MIN = 20


def _gap_cohort_starts(cutoff: datetime, db_path: str) -> set:
    """start_ts values shared by >= ``_GAP_COHORT_MIN`` stored gap rows since ``cutoff``."""
    df = db.query(
        "SELECT start_ts FROM ais_events WHERE type = 'gap' AND start_ts >= ? "
        "GROUP BY start_ts HAVING count(*) >= ?",
        [cutoff, _GAP_COHORT_MIN],
        db=db_path,
    )
    return set() if df.empty else set(pd.to_datetime(df["start_ts"]))


def _tidy_loiters(df: pd.DataFrame) -> pd.DataFrame:
    """Drop loiters at known ports and fold re-detections of one episode into one row.

    Mirrors ``analytics.detect.judge_loiter`` (position part) and ``merge_ongoing_events``
    for rows stored before ``analytics.cleanup_noise`` has run, within the fetched page.
    """
    from analytics.detect import chain_events, merge_chain
    from analytics.waiting_zones import at_known_waiting_area

    loi = df[df["type"] == "loiter"]
    if loi.empty:
        return df
    waiting = at_known_waiting_area(loi["lat"].to_numpy(float), loi["lon"].to_numpy(float))
    loi = loi[~waiting]
    rows = loi.astype(object).where(loi.notna(), None).to_dict("records")
    merged = [merge_chain(c) if len(c) > 1 else c[0] for c in chain_events(rows)]
    out = pd.DataFrame(merged, columns=df.columns)
    rest = df[df["type"] != "loiter"]
    both = out if rest.empty else (rest if out.empty else pd.concat([rest, out]))
    return both.sort_values(["start_ts", "event_id"], ascending=[False, True], kind="stable")


def _fetch_clean_events(sql: str, params: list, limit: int, db_path: str) -> pd.DataFrame:
    """Run an ``ais_events`` query (``ORDER BY ... LIMIT ?`` last) and drop stored noise.

    Rows stored before the detector fixes are filtered here until
    ``analytics.cleanup_noise`` has purged them: reroutes that are same-port "changes"
    ("NLRTM" -> "NLRTM BO") or AIS padding (per-event rule of ``app.reroutes``), gaps that
    are collector-restart cohorts, loiters at known ports and their hourly re-detections.
    The query is paged so a noisy head of the table still yields ``limit`` real events.
    """
    batch = max(limit, 200)
    cohorts: set | None = None
    kept: list[pd.DataFrame] = []
    n_kept = 0
    for page in range(_MAX_FILTER_PAGES):
        df = db.query(f"{sql} OFFSET ?", [*params, batch, page * batch], db=db_path)
        if df.empty:
            break
        is_rr = df["type"] == "reroute"
        if is_rr.any():
            ok = df.loc[is_rr, "details"].map(reroute_details_are_real)
            df = df.drop(index=ok.index[~ok])
        is_gap = df["type"] == "gap"
        if is_gap.any():
            if cohorts is None:
                cohorts = _gap_cohort_starts(params[0], db_path)
            stale = is_gap & pd.to_datetime(df["start_ts"]).isin(cohorts)
            current = df["details"].fillna("").str.contains('"others_heard"', regex=False)
            df = df[~(stale & ~current)]
        if (df["type"] == "loiter").any():
            df = _tidy_loiters(df)
        kept.append(df)
        n_kept += len(df)
        if n_kept >= limit:
            break
    if not kept:
        return pd.DataFrame()
    return pd.concat(kept, ignore_index=True).head(limit)


@router.get("/api/events", response_model=EventsResponse)
def events(
    type: str | None = None,
    days: int = 7,
    limit: int = 200,
    ocean_only: bool = True,
):
    """Intelligence event feed: AIS gaps, loitering, STS candidates.

    ?type=gap|loiter|sts  - filter by event type (omit for all)
    ?days=7               - lookback window (clamped 1..30)
    ?limit=200            - max events returned (clamped 1..500)
    ?ocean_only=true      - exclude Small segment (inland barges, default true)
    """
    days = max(1, min(30, days))
    limit = max(1, min(500, limit))
    _db = db.analytics_db_path()

    from datetime import UTC, datetime
    from datetime import timedelta as _td

    cutoff = datetime.now(UTC).replace(tzinfo=None) - _td(days=days)

    where_clauses = ["start_ts >= ?"]
    params: list = [cutoff]
    if type:
        where_clauses.append("type = ?")
        params.append(type)
    if ocean_only:
        where_clauses.append("segment != 'Small'")

    events_sql = (
        "SELECT event_id, type, mmsi, mmsi2, start_ts, end_ts, lat, lon, "
        "       region, kind, segment, details "
        "FROM ais_events "
        "WHERE " + " AND ".join(where_clauses) + " ORDER BY start_ts DESC, event_id LIMIT ?"
    )
    rows_df = _fetch_clean_events(events_sql, params, limit, _db)
    if rows_df.empty:
        return EventsResponse(events=[], total=0)

    # Enrich with vessel names from live_positions (separate AIS DB query)
    all_mmsis = list(
        set(rows_df["mmsi"].dropna().astype(int).tolist())
        | set(rows_df["mmsi2"].dropna().astype(int).tolist())
    )
    name_map: dict[int, str] = {}
    if all_mmsis:
        placeholders = ",".join(["?"] * len(all_mmsis))
        name_df = db.query(
            f"SELECT mmsi, name FROM live_positions WHERE mmsi IN ({placeholders})",
            all_mmsis,
        )
        if not name_df.empty:
            name_map = dict(
                zip(name_df["mmsi"].astype(int), name_df["name"].fillna(""), strict=False)
            )

    import json as _json

    result_events = []
    for _, row in rows_df.iterrows():
        mmsi_int = int(row["mmsi"])
        import pandas as _pd

        mmsi2_val = row["mmsi2"]
        mmsi2_int = int(mmsi2_val) if mmsi2_val is not None and not _pd.isna(mmsi2_val) else None
        try:
            details_dict = _json.loads(row["details"]) if row["details"] else {}
        except (ValueError, TypeError):
            details_dict = {}
        result_events.append(
            AisEvent(
                event_id=str(row["event_id"]),
                type=str(row["type"]),
                mmsi=mmsi_int,
                mmsi2=mmsi2_int,
                start_ts=iso(row["start_ts"]) or "",
                end_ts=iso(row["end_ts"]) or "",
                lat=float(row["lat"]),
                lon=float(row["lon"]),
                region=str(row["region"]) if row["region"] else None,
                kind=str(row["kind"]) if row["kind"] else None,
                segment=str(row["segment"]) if row["segment"] else None,
                details=details_dict,
                vessel_name=name_map.get(mmsi_int),
                vessel2_name=name_map.get(mmsi2_int) if mmsi2_int else None,
            )
        )

    return EventsResponse(events=result_events, total=len(result_events))


def _fetch_events_raw(types: list[str], days: int, limit: int) -> list[dict]:
    """Fetch + name-enrich ``ais_events`` rows as plain dicts.

    Shared read path for the syndication feeds. ``types`` filters by event type
    (empty list = no type filter); rows are returned newest-first.
    """
    days = max(1, min(30, days))
    limit = max(1, min(500, limit))
    _db = db.analytics_db_path()
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days)

    where_clauses = ["start_ts >= ?", "segment != 'Small'"]
    params: list = [cutoff]
    if types:
        placeholders = ",".join(["?"] * len(types))
        where_clauses.append(f"type IN ({placeholders})")
        params.extend(types)

    sql = (
        "SELECT event_id, type, mmsi, mmsi2, start_ts, end_ts, lat, lon, "
        "       region, kind, segment, details "
        "FROM ais_events WHERE "
        + " AND ".join(where_clauses)
        + " ORDER BY start_ts DESC, event_id LIMIT ?"
    )
    rows_df = _fetch_clean_events(sql, params, limit, _db)
    if rows_df.empty:
        return []

    all_mmsis = list(
        set(rows_df["mmsi"].dropna().astype(int).tolist())
        | set(rows_df["mmsi2"].dropna().astype(int).tolist())
    )
    name_map: dict[int, str] = {}
    if all_mmsis:
        placeholders = ",".join(["?"] * len(all_mmsis))
        name_df = db.query(
            f"SELECT mmsi, name FROM live_positions WHERE mmsi IN ({placeholders})",
            all_mmsis,
        )
        if not name_df.empty:
            name_map = dict(
                zip(name_df["mmsi"].astype(int), name_df["name"].fillna(""), strict=False)
            )

    out: list[dict] = []
    for _, row in rows_df.iterrows():
        mmsi_int = int(row["mmsi"])
        mmsi2_val = row["mmsi2"]
        mmsi2_int = int(mmsi2_val) if mmsi2_val is not None and not pd.isna(mmsi2_val) else None
        try:
            details_dict = _json.loads(row["details"]) if row["details"] else {}
        except (ValueError, TypeError):
            details_dict = {}
        out.append(
            {
                "event_id": str(row["event_id"]),
                "type": str(row["type"]),
                "mmsi": mmsi_int,
                "mmsi2": mmsi2_int,
                "start_ts": iso(row["start_ts"]) or "",
                "end_ts": iso(row["end_ts"]) or "",
                "lat": float(row["lat"]),
                "lon": float(row["lon"]),
                "region": str(row["region"]) if row["region"] else None,
                "kind": str(row["kind"]) if row["kind"] else None,
                "segment": str(row["segment"]) if row["segment"] else None,
                "details": details_dict,
                "vessel_name": name_map.get(mmsi_int),
                "vessel2_name": name_map.get(mmsi2_int) if mmsi2_int else None,
            }
        )
    return out


def _feed_types(types: str | None) -> list[str]:
    """Resolve the ?types= override to a validated list, defaulting to high-risk."""
    if not types:
        return list(_feed.HIGH_RISK_TYPES)
    requested = [t.strip() for t in types.split(",") if t.strip()]
    valid = set(_feed.HIGH_RISK_TYPES) | {"reroute"}
    return [t for t in requested if t in valid] or list(_feed.HIGH_RISK_TYPES)


@router.get("/api/feed.xml")
def feed_atom(days: int = 7, limit: int = 100, types: str | None = None):
    """Atom 1.0 feed of high-risk maritime events. ?days=7 ?types=dark_voyage,sts."""
    events = _fetch_events_raw(_feed_types(types), days, limit)
    xml = _feed.build_atom(events, f"{_feed.SITE_URL}/api/feed.xml")
    return Response(content=xml, media_type="application/atom+xml; charset=utf-8")


@router.get("/api/feed.json")
def feed_json(days: int = 7, limit: int = 100, types: str | None = None):
    """JSON Feed 1.1 of high-risk maritime events. ?days=7 ?types=dark_voyage,sts."""
    events = _fetch_events_raw(_feed_types(types), days, limit)
    doc = _feed.build_json_feed(events, f"{_feed.SITE_URL}/api/feed.json")
    return Response(content=doc, media_type="application/feed+json; charset=utf-8")
