"""Pure detection functions for freight analytics.

All functions operate on pandas DataFrames; they read nothing from disk.
Each function returns a list of dicts ready for INSERT OR REPLACE into the
analytics DB. Keeping them pure makes unit testing tractable.

Expected input schema (subset of ais_snapshots columns):
  mmsi BIGINT, snapshot_ts TIMESTAMP, lat DOUBLE, lon DOUBLE,
  sog DOUBLE, nav_status INTEGER, draught DOUBLE,
  kind VARCHAR, segment VARCHAR, region VARCHAR, destination VARCHAR
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from math import atan2, cos, radians, sin, sqrt

import numpy as np
import pandas as pd
from ais.regions import REGIONS
from app.reroutes import (
    clean_destination,
    destination_key,
    flap_event_ids,
    is_real_destination_change,
)

from .zones import ANCHORAGE_ZONES, CHOKEPOINT_AXES, DESIGN_DRAUGHT

# --- constants ---------------------------------------------------------------

_CHOKEPOINT_REGIONS = set(CHOKEPOINT_AXES.keys())

# Transit: minimum fixes and displacement to distinguish a transit from mere presence
_MIN_TRANSIT_FIXES = 2
_MIN_DISPLACEMENT_DEG = 0.3

# Gap that splits one episode into two separate episodes
_EPISODE_GAP_H = 2.0

# Anchored episode minimum duration
_MIN_ANCHOR_HOURS = 2.0

# Speed threshold for "stopped / anchored" inference (knots)
_SOG_ANCHOR_KN = 0.5

# --- Phase 3 constants -------------------------------------------------------

# AIS gap: minimum fixes in last 48h to consider a vessel "active", min silence, min last SOG
_GAP_MIN_FIXES = 6
_GAP_MIN_SILENCE_H = 6.0
_GAP_MIN_SOG_KN = 2.0
_GAP_EDGE_MARGIN_DEG = 0.4  # must be this far from region bbox edge

# Loitering: minimum episode duration, max mean SOG, min margin from region edge
_LOITER_MIN_HOURS = 12.0
_LOITER_MAX_SOG_KN = 1.0
_LOITER_EDGE_MARGIN_DEG = 0.2

# STS: max distance between two stopped tankers, min co-location duration
_STS_MAX_DIST_M = 500
_STS_MIN_HOURS = 2.0

# --- helpers -----------------------------------------------------------------


def _split_by_gap(group: pd.DataFrame, gap_hours: float) -> list[pd.DataFrame]:
    """Split a time-sorted group into episodes wherever the inter-fix gap > gap_hours."""
    if group.empty:
        return []
    threshold = timedelta(hours=gap_hours)
    diffs = group["snapshot_ts"].diff()
    split_idx = [0] + list(group.index[diffs > threshold]) + [None]
    # convert positional boundaries
    pos = group.index.tolist()
    boundaries: list[int] = []
    for si in split_idx[1:-1]:
        boundaries.append(pos.index(si))
    boundaries = [0] + boundaries + [len(pos)]
    return [group.iloc[boundaries[i] : boundaries[i + 1]] for i in range(len(boundaries) - 1)]


def _in_zone(lat: float, lon: float, zone_key: str) -> bool:
    (lat_min, lon_min), (lat_max, lon_max) = ANCHORAGE_ZONES[zone_key]
    return lat_min <= lat <= lat_max and lon_min <= lon <= lon_max


def _any_zone(lat: float, lon: float) -> str | None:
    for name in ANCHORAGE_ZONES:
        if _in_zone(lat, lon, name):
            return name
    return None


def _in_any_zone_vec(lats: pd.Series, lons: pd.Series) -> pd.Series:
    """Vectorized version of '_any_zone is not None'.

    Returns a boolean Series: True if the point is inside any anchorage zone.
    ~50x faster than apply(_any_zone) on large DataFrames.
    """
    lat_arr = lats.to_numpy(dtype=float)
    lon_arr = lons.to_numpy(dtype=float)
    inside = np.zeros(len(lat_arr), dtype=bool)
    for (lat_min, lon_min), (lat_max, lon_max) in ANCHORAGE_ZONES.values():
        inside |= (
            (lat_arr >= lat_min)
            & (lat_arr <= lat_max)
            & (lon_arr >= lon_min)
            & (lon_arr <= lon_max)
        )
    return pd.Series(inside, index=lats.index)


# --- laden/ballast status -----------------------------------------------------


def laden_status(draught: float | None, max_seen: float | None, segment: str | None) -> str:
    """Return 'laden', 'ballast', or 'unknown' for a single vessel reading.

    Uses max_seen as a proxy for design draught. Falls back to DESIGN_DRAUGHT table
    when history is too shallow (max_seen < 70% of design draught).
    """
    if draught is None or draught <= 0:
        return "unknown"

    design = DESIGN_DRAUGHT.get(segment or "", None) if segment else None

    effective_max = max_seen if (max_seen and max_seen > 0) else None

    # Use design draught as effective_max when history is shallow
    if effective_max is None or (design and effective_max < 0.7 * design):
        effective_max = design

    if effective_max is None or effective_max <= 0:
        return "unknown"

    ratio = draught / effective_max
    if ratio >= 0.8:
        return "laden"
    if ratio <= 0.65:
        return "ballast"
    return "unknown"


# --- transit detection -------------------------------------------------------


def transit_episodes(df: pd.DataFrame) -> list[dict]:
    """Detect chokepoint transit events from a snapshot DataFrame.

    Filters to rows where region is one of the 9 chokepoints, groups by
    (mmsi, chokepoint), splits episodes by 2h gaps, and qualifies transits
    by the minimum-displacement rule.

    Returns a list of dicts compatible with the transit_events table schema:
      mmsi, chokepoint, entered_ts, exited_ts, direction, kind, segment, laden
    """
    if df.empty or "region" not in df.columns:
        return []

    cp_df = df[df["region"].isin(_CHOKEPOINT_REGIONS)].copy()
    if cp_df.empty:
        return []

    cp_df = cp_df.sort_values("snapshot_ts")
    results: list[dict] = []

    for (mmsi, chokepoint), grp in cp_df.groupby(["mmsi", "region"], sort=False):
        axis, pos_label, neg_label = CHOKEPOINT_AXES[chokepoint]
        episodes = _split_by_gap(grp.reset_index(drop=True), _EPISODE_GAP_H)

        for ep in episodes:
            if len(ep) < _MIN_TRANSIT_FIXES:
                continue
            first = ep.iloc[0]
            last = ep.iloc[-1]

            if axis == "lat":
                displacement = float(last["lat"]) - float(first["lat"])
            else:
                displacement = float(last["lon"]) - float(first["lon"])

            if abs(displacement) < _MIN_DISPLACEMENT_DEG:
                continue

            direction = pos_label if displacement > 0 else neg_label

            # Laden status: use draught from last fix and max seen in the episode
            draughts = (
                ep["draught"].dropna() if "draught" in ep.columns else pd.Series([], dtype=float)
            )
            last_draught = float(draughts.iloc[-1]) if not draughts.empty else None
            max_draught = float(draughts.max()) if not draughts.empty else None
            segment = str(first.get("segment", None) or "")
            laden = laden_status(last_draught, max_draught, segment or None)

            results.append(
                {
                    "mmsi": int(mmsi),
                    "chokepoint": chokepoint,
                    "entered_ts": first["snapshot_ts"],
                    "exited_ts": last["snapshot_ts"],
                    "direction": direction,
                    "kind": first.get("kind", None),
                    "segment": segment or None,
                    "laden": laden == "laden",  # bool for DB column; unknown -> False
                }
            )

    return results


# --- anchored episode detection ----------------------------------------------


def anchored_episodes(df: pd.DataFrame) -> list[dict]:
    """Detect anchored episodes inside known anchorage zones.

    A fix is anchored when nav_status IN (1, 5) OR sog < SOG_ANCHOR_KN.
    Consecutive anchored fixes inside the same zone form an episode.
    Episodes shorter than MIN_ANCHOR_HOURS are discarded.

    Returns a list of dicts compatible with the anchored_episodes table schema:
      mmsi, zone, start_ts, end_ts, kind, segment
    """
    if df.empty:
        return []

    df = df.sort_values(["mmsi", "snapshot_ts"])
    results: list[dict] = []

    for mmsi, grp in df.groupby("mmsi", sort=False):
        grp = grp.reset_index(drop=True)

        # Determine anchored flag per row
        nav = grp["nav_status"] if "nav_status" in grp.columns else pd.Series([None] * len(grp))
        sog = grp["sog"] if "sog" in grp.columns else pd.Series([None] * len(grp))

        anchored = (nav.isin([1, 5])) | (sog.fillna(999) < _SOG_ANCHOR_KN)

        # Find the zone for each anchored fix (vectorized per MMSI group)
        zones_col: list[str | None] = [None] * len(grp)
        anchored_mask = anchored.values
        if anchored_mask.any():
            anchored_idx = [i for i in range(len(grp)) if anchored_mask[i]]
            for i in anchored_idx:
                row = grp.iloc[i]
                zones_col[i] = _any_zone(float(row["lat"]), float(row["lon"]))

        grp = grp.copy()
        grp["_zone"] = zones_col

        # Group consecutive rows with the same non-None zone
        active_rows: list[int] = []
        active_zone: str | None = None

        def _flush(rows: list[int], zone: str, grp: pd.DataFrame = grp, mmsi=mmsi) -> None:
            if not rows:
                return
            ep = grp.iloc[rows]
            duration = (
                ep["snapshot_ts"].iloc[-1] - ep["snapshot_ts"].iloc[0]
            ).total_seconds() / 3600
            if duration >= _MIN_ANCHOR_HOURS:
                results.append(
                    {
                        "mmsi": int(mmsi),
                        "zone": zone,
                        "start_ts": ep["snapshot_ts"].iloc[0],
                        "end_ts": ep["snapshot_ts"].iloc[-1],
                        "kind": ep["kind"].iloc[0] if "kind" in ep.columns else None,
                        "segment": ep["segment"].iloc[0] if "segment" in ep.columns else None,
                    }
                )

        for i in range(len(grp)):
            z = grp["_zone"].iloc[i]
            if z == active_zone and z is not None:
                active_rows.append(i)
            else:
                if active_zone is not None and active_rows:
                    # Check for gap > 2h before appending (episode already split by continuity)
                    _flush(active_rows, active_zone)
                active_rows = [i] if z is not None else []
                active_zone = z

        if active_zone is not None and active_rows:
            _flush(active_rows, active_zone)

    return results


# --- currently-anchored reconstruction ---------------------------------------
# The analytics job processes a sliding window (watermark - OVERLAP_HOURS), so a
# single continuous anchoring is persisted as a *chain* of overlapping ~6h
# episodes, every one of them closed (end_ts set to its window's last fix). There
# are no open (end_ts IS NULL) episodes, so "currently anchored" cannot be read
# directly. We recover it by merging each vessel's episode chain back into
# continuous spans and treating a vessel as present *now* when its latest span
# ends within `window_h` of the freshest episode in the table.

# A vessel is "still anchored as of the latest run" if its most recent episode
# ends within this many hours of the table's max end_ts (one analytics cadence).
CURRENT_ANCHOR_WINDOW_H = 2.0


def merge_anchored_spans(episodes: pd.DataFrame, gap_h: float = _EPISODE_GAP_H) -> list[dict]:
    """Merge the fragmented episode chains back into continuous anchoring spans.

    `episodes` needs columns mmsi, zone, start_ts, end_ts. The sliding-window
    analytics job stores one continuous anchoring as many overlapping ~6h closed
    fragments; this collapses fragments for the same (mmsi, zone) that overlap or
    sit within `gap_h` of each other into a single span with the true start/end.

    Returns one dict per merged span: {mmsi, zone, start_ts, end_ts} (Timestamps).

    Vectorised gaps-and-islands: a new span starts wherever a fragment's start is
    more than `gap_h` past the running max end of the prior fragments in its
    (mmsi, zone) group. Runs in one pass over the table rather than a Python loop
    per group - important because the window can hold ~200k fragments.
    """
    if episodes is None or episodes.empty:
        return []
    df = episodes.dropna(subset=["start_ts", "end_ts", "zone"]).copy()
    if df.empty:
        return []
    df["start_ts"] = pd.to_datetime(df["start_ts"])
    df["end_ts"] = pd.to_datetime(df["end_ts"])
    df = df.sort_values(["mmsi", "zone", "start_ts"], kind="mergesort").reset_index(drop=True)
    gap = pd.Timedelta(hours=gap_h)

    grouped_end = df.groupby(["mmsi", "zone"], sort=False)["end_ts"]
    # Running max end of *prior* fragments in the group (exclusive of this row).
    prev_max_end = grouped_end.cummax().groupby([df["mmsi"], df["zone"]]).shift(1)
    new_span = prev_max_end.isna() | (df["start_ts"] > prev_max_end + gap)
    df["span_id"] = new_span.groupby([df["mmsi"], df["zone"]]).cumsum()

    agg = (
        df.groupby(["mmsi", "zone", "span_id"], sort=False)
        .agg(start_ts=("start_ts", "min"), end_ts=("end_ts", "max"))
        .reset_index()
    )
    return [
        {"mmsi": int(r.mmsi), "zone": str(r.zone), "start_ts": r.start_ts, "end_ts": r.end_ts}
        for r in agg.itertuples(index=False)
    ]


def current_anchored(
    episodes: pd.DataFrame,
    max_end_ts,
    window_h: float = CURRENT_ANCHOR_WINDOW_H,
    gap_h: float = _EPISODE_GAP_H,
) -> list[dict]:
    """Reconstruct currently-anchored vessels from the closed-episode chains.

    Merges each vessel's episode chain (see `merge_anchored_spans`) and reports a
    vessel present at the zone of its single latest span when that span ends
    within `window_h` of `max_end_ts`. A vessel is never double-counted across
    zones (it can only be at one anchorage at a time).

    Returns one dict per current vessel: {mmsi, zone, dwell_hours, end_ts}, where
    `dwell_hours` is the merged-span length (true dwell), not a window fragment.
    """
    if max_end_ts is None:
        return []
    spans = merge_anchored_spans(episodes, gap_h=gap_h)
    return current_from_spans(spans, max_end_ts, window_h=window_h)


def current_from_spans(
    spans: list[dict],
    max_end_ts,
    window_h: float = CURRENT_ANCHOR_WINDOW_H,
) -> list[dict]:
    """Pick the currently-anchored vessels from already-merged spans.

    Lets a caller that already merged spans (e.g. the congestion endpoint, which
    also needs the spans for its baseline) avoid merging twice. Keeps each
    vessel's single latest span and reports it present when it ends within
    `window_h` of `max_end_ts`. Returns {mmsi, zone, dwell_hours, end_ts} dicts.
    """
    if not spans or max_end_ts is None:
        return []
    cutoff = pd.Timestamp(max_end_ts) - pd.Timedelta(hours=window_h)

    latest: dict[int, dict] = {}
    for sp in spans:
        cur = latest.get(sp["mmsi"])
        if cur is None or sp["end_ts"] > cur["end_ts"]:
            latest[sp["mmsi"]] = sp

    out: list[dict] = []
    for mmsi, sp in latest.items():
        if sp["end_ts"] >= cutoff:
            dwell = (sp["end_ts"] - sp["start_ts"]).total_seconds() / 3600
            out.append(
                {
                    "mmsi": int(mmsi),
                    "zone": sp["zone"],
                    "dwell_hours": round(float(dwell), 1),
                    "end_ts": sp["end_ts"].to_pydatetime(),
                }
            )
    return out


# --- fleet density snapshot --------------------------------------------------


def fleet_density_rows(df: pd.DataFrame, ts: pd.Timestamp, vessel_states: dict) -> list[dict]:
    """Compute laden/ballast counts per (region, kind, segment) for a snapshot timestamp.

    vessel_states: {mmsi: {'max_draught_seen': float, 'laden': str}} from analytics DB.
    Returns list of dicts for fleet_density table.
    """
    if df.empty or "region" not in df.columns:
        return []

    work = df[
        ["mmsi", "region", "kind", "segment"] + (["draught"] if "draught" in df.columns else [])
    ].copy()
    mmsi_arr = work["mmsi"].astype("int64").to_numpy()
    seg_arr = work["segment"].astype(str).to_numpy()

    # Vectorized vessel_states lookup.
    max_seen_f = np.array(
        [float(vessel_states.get(int(m), {}).get("max_draught_seen") or 0) for m in mmsi_arr],
        dtype=float,
    )
    state_laden_arr = np.array(
        [vessel_states.get(int(m), {}).get("laden") or "" for m in mmsi_arr],
        dtype=object,
    )
    design_f = np.array(
        [float(DESIGN_DRAUGHT.get(str(s), 0) or 0) for s in seg_arr],
        dtype=float,
    )

    draught_f: np.ndarray = (
        work["draught"].to_numpy(dtype=float)
        if "draught" in work.columns
        else np.full(len(work), np.nan)
    )
    # Treat non-positive as missing.
    draught_f = np.where(np.isfinite(draught_f) & (draught_f > 0), draught_f, np.nan)

    # Effective max draught: use design when history is shallow or max_seen missing.
    use_design = (max_seen_f <= 0) | ((design_f > 0) & (max_seen_f < 0.7 * design_f))
    eff_max_f = np.where(use_design, design_f, max_seen_f)

    # Classify status fully in numpy (no Python loop).
    has_draught = np.isfinite(draught_f)
    valid_ref = eff_max_f > 0
    ratio = np.where(
        has_draught & valid_ref,
        draught_f / np.maximum(eff_max_f, 1e-9),
        np.nan,
    )
    # For rows with draught: laden>=0.8, ballast<=0.65, else unknown.
    classified_by_draught = np.where(
        ratio >= 0.8, "laden", np.where(ratio <= 0.65, "ballast", "unknown")
    )
    # For rows without draught: fall back to prior state if classified.
    prior_valid = np.isin(state_laden_arr, ["laden", "ballast"])
    status_arr = np.where(
        has_draught,
        classified_by_draught,
        np.where(prior_valid, state_laden_arr, "unknown"),
    )
    work["_status"] = status_arr
    # Encode status as integer for fast groupby sum.
    work["_laden"] = (work["_status"] == "laden").astype(int)
    work["_ballast"] = (work["_status"] == "ballast").astype(int)
    work["_unknown"] = (work["_status"] == "unknown").astype(int)

    agg = (
        work.groupby(["region", "kind", "segment"], sort=False)[["_laden", "_ballast", "_unknown"]]
        .sum()
        .reset_index()
    )

    return [
        {
            "ts": ts,
            "region": str(row["region"]),
            "kind": str(row["kind"]),
            "segment": str(row["segment"]),
            "laden_count": int(row["_laden"]),
            "ballast_count": int(row["_ballast"]),
            "unknown_count": int(row["_unknown"]),
        }
        for _, row in agg.iterrows()
    ]


# --- Phase 3 helpers ---------------------------------------------------------


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Haversine distance in metres."""
    R = 6_371_000
    phi1, phi2 = radians(lat1), radians(lat2)
    dphi = radians(lat2 - lat1)
    dlam = radians(lon2 - lon1)
    a = sin(dphi / 2) ** 2 + cos(phi1) * cos(phi2) * sin(dlam / 2) ** 2
    return 2 * R * atan2(sqrt(a), sqrt(1 - a))


def _event_id(type_: str, mmsi: int, start_ts: object, mmsi2: int | None = None) -> str:
    ts_str = start_ts.isoformat() if hasattr(start_ts, "isoformat") else str(start_ts)
    key = f"{type_}|{mmsi}|{mmsi2 or ''}|{ts_str}"
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def _in_region_interior(lat: float, lon: float, region: str, margin: float) -> bool:
    """Return True if (lat, lon) is inside the region bbox shrunk by `margin` deg."""
    if region not in REGIONS:
        return False
    bbox = REGIONS[region]
    lat_min, lon_min = bbox[0]
    lat_max, lon_max = bbox[1]
    return (
        lat_min + margin <= lat <= lat_max - margin and lon_min + margin <= lon <= lon_max - margin
    )


# --- AIS gap detection -------------------------------------------------------


def ais_gap_events(df: pd.DataFrame, max_ts: pd.Timestamp) -> list[dict]:
    """Detect vessels that were active (>= 6 fixes in last 48h) but went silent > 6h.

    Only fires for vessels whose last fix is > 0.4 deg inside their region bbox
    (to avoid false positives from vessels sailing out of terrestrial coverage).
    Last SOG must be > 2 kn (vessel was underway, not anchored).

    Returns a list of dicts compatible with the ais_events table schema.
    """
    if df.empty:
        return []

    results: list[dict] = []
    gap_cutoff = max_ts - timedelta(hours=_GAP_MIN_SILENCE_H)

    for mmsi, grp in df.groupby("mmsi", sort=False):
        grp = grp.sort_values("snapshot_ts")
        last = grp.iloc[-1]
        last_ts = last["snapshot_ts"]

        if last_ts >= gap_cutoff:
            continue

        if len(grp) < _GAP_MIN_FIXES:
            continue

        last_sog = last.get("sog")
        if last_sog is None or pd.isna(last_sog) or float(last_sog) < _GAP_MIN_SOG_KN:
            continue

        region = last.get("region")
        if not region:
            continue

        lat, lon = float(last["lat"]), float(last["lon"])
        if not _in_region_interior(lat, lon, region, _GAP_EDGE_MARGIN_DEG):
            continue

        start_ts = last_ts.to_pydatetime() if hasattr(last_ts, "to_pydatetime") else last_ts
        silence_h = (max_ts.to_pydatetime() - start_ts).total_seconds() / 3600

        results.append(
            {
                "event_id": _event_id("gap", int(mmsi), start_ts),
                "type": "gap",
                "mmsi": int(mmsi),
                "mmsi2": None,
                "start_ts": start_ts,
                "end_ts": start_ts,
                "lat": lat,
                "lon": lon,
                "region": region,
                "kind": last.get("kind"),
                "segment": last.get("segment"),
                "details": json.dumps(
                    {
                        "silence_hours": round(silence_h, 1),
                        "last_sog": round(float(last_sog), 1),
                        "fix_count_48h": len(grp),
                    }
                ),
            }
        )

    return results


# --- Loitering detection -----------------------------------------------------


def loitering_events(df: pd.DataFrame) -> list[dict]:
    """Detect vessels drifting for >= 12h with mean SOG < 1 kn, outside anchorages.

    Excludes vessels inside anchorage zones or within 0.2 deg of the region bbox edge
    (to avoid attributing coverage-edge behaviour as loitering).

    Returns a list of dicts compatible with the ais_events table schema.
    """
    if df.empty:
        return []

    results: list[dict] = []

    for mmsi, grp in df.groupby("mmsi", sort=False):
        grp = grp.sort_values("snapshot_ts").reset_index(drop=True)
        episodes = _split_by_gap(grp, _EPISODE_GAP_H)

        for ep in episodes:
            if len(ep) < 2:
                continue

            ep_sog = ep["sog"].fillna(999) if "sog" in ep.columns else pd.Series([999] * len(ep))
            if ep_sog.mean() >= _LOITER_MAX_SOG_KN:
                continue

            duration_h = (
                ep["snapshot_ts"].iloc[-1] - ep["snapshot_ts"].iloc[0]
            ).total_seconds() / 3600
            if duration_h < _LOITER_MIN_HOURS:
                continue

            # All fixes must be outside anchorage zones AND in region interior
            if _in_any_zone_vec(ep["lat"], ep["lon"]).any():
                continue
            skip = False
            for i in range(len(ep)):
                fix = ep.iloc[i]
                lat, lon = float(fix["lat"]), float(fix["lon"])
                region = fix.get("region")
                if not region or not _in_region_interior(lat, lon, region, _LOITER_EDGE_MARGIN_DEG):
                    skip = True
                    break
            if skip:
                continue

            start_ts_raw = ep["snapshot_ts"].iloc[0]
            start_ts = (
                start_ts_raw.to_pydatetime()
                if hasattr(start_ts_raw, "to_pydatetime")
                else start_ts_raw
            )
            end_ts_raw = ep["snapshot_ts"].iloc[-1]
            end_ts = (
                end_ts_raw.to_pydatetime() if hasattr(end_ts_raw, "to_pydatetime") else end_ts_raw
            )

            mid = ep.iloc[len(ep) // 2]
            region = str(mid.get("region") or "")

            results.append(
                {
                    "event_id": _event_id("loiter", int(mmsi), start_ts),
                    "type": "loiter",
                    "mmsi": int(mmsi),
                    "mmsi2": None,
                    "start_ts": start_ts,
                    "end_ts": end_ts,
                    "lat": float(ep["lat"].mean()),
                    "lon": float(ep["lon"].mean()),
                    "region": region,
                    "kind": ep["kind"].iloc[0] if "kind" in ep.columns else None,
                    "segment": ep["segment"].iloc[0] if "segment" in ep.columns else None,
                    "details": json.dumps(
                        {
                            "duration_hours": round(duration_h, 1),
                            "mean_sog": round(float(ep_sog.mean()), 2),
                            "fix_count": len(ep),
                        }
                    ),
                }
            )

    return results


# --- Destination change detection -------------------------------------------


# A destination segment is trusted once it was held for this many consecutive fixes ...
_DEST_MIN_CONSEC_FIXES = 5
# ... and for this many minutes (noise filter).
_DEST_MIN_STABLE_MIN = 60.0


def _destination_segments(grp: pd.DataFrame) -> list[dict]:
    """Run-length encode one vessel's fixes by canonical destination identity.

    The identity is ``app.reroutes.destination_key``: AIS padding stripped, berth/terminal/
    suffix folded into the port, route strings keyed on their destination leg. Fixes that
    name no place (blank, padding, "FOR ORDERS") are skipped, so they neither start nor
    break a segment. Each segment carries the raw string it was first seen with.
    """
    segs: list[dict] = []
    for i, (ts, raw) in enumerate(zip(grp["snapshot_ts"], grp["destination"], strict=True)):
        k = destination_key(raw if isinstance(raw, str) else None)
        if k is None:
            continue
        if segs and segs[-1]["key"] == k[0]:
            seg = segs[-1]
            seg["n"] += 1
            seg["end_ts"] = ts
        else:
            segs.append(
                {
                    "key": k[0],
                    "resolved": k[1],
                    "raw": clean_destination(raw),
                    "n": 1,
                    "start_ts": ts,
                    "end_ts": ts,
                    "first_idx": i,
                }
            )
    return segs


def _segment_is_stable(seg: dict) -> bool:
    held_min = (seg["end_ts"] - seg["start_ts"]).total_seconds() / 60
    return seg["n"] >= _DEST_MIN_CONSEC_FIXES and held_min >= _DEST_MIN_STABLE_MIN


def destination_change_events(df: pd.DataFrame) -> list[dict]:
    """Detect vessels that changed the port they are heading for.

    A reroute needs the canonical destination to change to a different port/LOCODE
    (``app.reroutes``): padding (``KRINC@@@@@C``), berth or suffix changes
    (``NLRTM`` -> ``NLRTM BO``, ``ROTTERDAM A`` -> ``ROTTERDAM AB``) and blanks are not
    changes. Both the old and the new destination must be stable segments (held for
    ``_DEST_MIN_CONSEC_FIXES`` fixes and ``_DEST_MIN_STABLE_MIN`` minutes), so a flicker is
    skipped rather than counted twice. A -> B -> A within ``FLAP_WINDOW`` is the destination
    field being edited, and neither leg is emitted.

    Returns dicts compatible with the ais_events table (type='reroute'):
      event_id, type, mmsi, mmsi2, start_ts, end_ts, lat, lon,
      region, kind, segment, details (JSON with old/new destination + fix count).
    """
    if df.empty or "destination" not in df.columns:
        return []

    results: list[dict] = []

    for mmsi, grp in df.groupby("mmsi", sort=False):
        grp = grp.sort_values("snapshot_ts").reset_index(drop=True)
        stable = [s for s in _destination_segments(grp) if _segment_is_stable(s)]

        vessel_events: list[dict] = []
        prev = None
        for seg in stable:
            if (
                prev is not None
                and prev["key"] != seg["key"]
                and is_real_destination_change(prev["raw"], seg["raw"])
            ):
                change_fix = grp.iloc[seg["first_idx"]]
                change_ts = seg["start_ts"]
                change_ts = (
                    change_ts.to_pydatetime() if hasattr(change_ts, "to_pydatetime") else change_ts
                )
                vessel_events.append(
                    {
                        "event_id": _event_id("reroute", int(mmsi), change_ts),
                        "type": "reroute",
                        "mmsi": int(mmsi),
                        "mmsi2": None,
                        "start_ts": change_ts,
                        "end_ts": change_ts,
                        "lat": float(change_fix["lat"]),
                        "lon": float(change_fix["lon"]),
                        "region": str(change_fix.get("region") or "") or None,
                        "kind": change_fix.get("kind"),
                        "segment": change_fix.get("segment"),
                        "details": json.dumps(
                            {
                                "old_destination": prev["raw"],
                                "new_destination": seg["raw"],
                                "fixes_at_old": prev["n"],
                            }
                        ),
                    }
                )
            prev = seg

        drop = flap_event_ids(
            (
                e["event_id"],
                e["mmsi"],
                e["start_ts"],
                json.loads(e["details"])["old_destination"],
                json.loads(e["details"])["new_destination"],
            )
            for e in vessel_events
        )
        for e in vessel_events:
            if e["event_id"] not in drop:
                results.append(e)

    return results


# --- STS candidate detection -------------------------------------------------


def sts_candidates(df: pd.DataFrame) -> list[dict]:
    """Detect ship-to-ship transfer candidates: two tankers within 500m for >= 2h,
    both SOG < 0.5 kn, outside anchorage zones.

    Uses a 0.01-deg grid hash per snapshot_ts to find candidate pairs efficiently.

    Returns a list of dicts compatible with the ais_events table schema.
    """
    if df.empty or "kind" not in df.columns:
        return []

    # Filter to slow tankers outside anchorage zones.
    # Exclude "Small" segment: Small tankers moored in port account for the vast
    # majority of false-positive co-locations in dense port areas like Busan and ARA.
    tankers = df[(df["kind"] == "tanker") & (df["segment"].fillna("") != "Small")].copy()
    if tankers.empty:
        return []

    tankers = tankers[tankers["sog"].fillna(999) < _SOG_ANCHOR_KN].copy()
    if tankers.empty:
        return []

    tankers = tankers[~_in_any_zone_vec(tankers["lat"], tankers["lon"])].copy()
    if tankers.empty:
        return []

    # Accumulate (mmsi1, mmsi2) -> sorted list of co-location timestamps
    from collections import defaultdict

    pair_timestamps: dict[tuple[int, int], list] = defaultdict(list)

    for ts, snap in tankers.groupby("snapshot_ts", sort=False):
        if len(snap) < 2:
            continue

        snap = snap.reset_index(drop=True)
        # Grid cell: floor to nearest 0.01 deg
        snap["_gi"] = (snap["lat"] / 0.01).astype(int)
        snap["_gj"] = (snap["lon"] / 0.01).astype(int)

        cell_map: dict[tuple, list] = defaultdict(list)
        for _, row in snap.iterrows():
            gi, gj = int(row["_gi"]), int(row["_gj"])
            # Index vessel into its cell AND all 8 neighbors so pairs straddling borders match
            for di in range(-1, 2):
                for dj in range(-1, 2):
                    cell_map[(gi + di, gj + dj)].append(row)

        checked: set[tuple[int, int]] = set()
        for vessels in cell_map.values():
            for i in range(len(vessels)):
                for j in range(i + 1, len(vessels)):
                    m1, m2 = int(vessels[i]["mmsi"]), int(vessels[j]["mmsi"])
                    if m1 == m2:
                        continue
                    pair = (min(m1, m2), max(m1, m2))
                    if pair in checked:
                        continue
                    checked.add(pair)
                    dist = _haversine_m(
                        float(vessels[i]["lat"]),
                        float(vessels[i]["lon"]),
                        float(vessels[j]["lat"]),
                        float(vessels[j]["lon"]),
                    )
                    if dist <= _STS_MAX_DIST_M:
                        pair_timestamps[pair].append(ts)

    results: list[dict] = []
    for (mmsi1, mmsi2), timestamps in pair_timestamps.items():
        if len(timestamps) < 2:
            continue
        timestamps.sort()
        duration_h = (timestamps[-1] - timestamps[0]).total_seconds() / 3600
        if duration_h < _STS_MIN_HOURS:
            continue

        # Position and metadata from first co-location fix
        first_fix = tankers[(tankers["mmsi"] == mmsi1) & (tankers["snapshot_ts"] == timestamps[0])]
        if first_fix.empty:
            continue
        fix = first_fix.iloc[0]

        v2_fix = (
            tankers[tankers["mmsi"] == mmsi2].sort_values("snapshot_ts").iloc[-1]
            if not tankers[tankers["mmsi"] == mmsi2].empty
            else None
        )

        start_ts_raw = timestamps[0]
        end_ts_raw = timestamps[-1]
        start_ts = (
            start_ts_raw.to_pydatetime() if hasattr(start_ts_raw, "to_pydatetime") else start_ts_raw
        )
        end_ts = end_ts_raw.to_pydatetime() if hasattr(end_ts_raw, "to_pydatetime") else end_ts_raw

        results.append(
            {
                "event_id": _event_id("sts", mmsi1, start_ts, mmsi2),
                "type": "sts",
                "mmsi": mmsi1,
                "mmsi2": mmsi2,
                "start_ts": start_ts,
                "end_ts": end_ts,
                "lat": float(fix["lat"]),
                "lon": float(fix["lon"]),
                "region": str(fix.get("region") or ""),
                "kind": "tanker",
                "segment": str(fix.get("segment") or "") or None,
                "details": json.dumps(
                    {
                        "duration_hours": round(duration_h, 1),
                        "co_location_fixes": len(timestamps),
                        "segment2": str(v2_fix.get("segment") or "")
                        if v2_fix is not None
                        else None,
                    }
                ),
            }
        )

    return results


# --- Dark voyage composite detection -----------------------------------------

# A dark voyage is gap -> (STS or loiter) -> gap for the same vessel within a time window.
# The gap must precede the STS/loiter (started before or shortly after) and the second gap
# must follow the STS/loiter end.

_DARK_VOYAGE_WINDOW_H = 72.0  # max hours from first gap start to last gap end
_DARK_VOYAGE_PRE_GAP_MAX_H = 24.0  # max hours between gap-start and STS/loiter-start


def dark_voyage_events(events_df: pd.DataFrame) -> list[dict]:
    """Detect dark voyage composites from existing ais_events rows.

    A dark voyage requires (per vessel, within _DARK_VOYAGE_WINDOW_H):
      - At least one gap event
      - At least one STS or loiter event that starts within _DARK_VOYAGE_PRE_GAP_MAX_H after the gap
      - At least one gap event that ends after the STS/loiter event starts (second gap)
        OR the STS/loiter event itself ends (vessel went dark again)

    Returns dicts for ais_events with type='dark_voyage'.
    event_id is stable: hash of (mmsi, earliest_gap_start).
    details JSON: {gap_ids, sts_loiter_id, gap_count, sts_count, loiter_count, window_hours}
    """
    if events_df.empty:
        return []

    required_cols = {
        "event_id",
        "type",
        "mmsi",
        "start_ts",
        "end_ts",
        "lat",
        "lon",
        "region",
        "kind",
        "segment",
    }
    if not required_cols.issubset(events_df.columns):
        return []

    events_df = events_df.copy()
    events_df["start_ts"] = pd.to_datetime(events_df["start_ts"])
    events_df["end_ts"] = pd.to_datetime(events_df["end_ts"])

    results: list[dict] = []
    seen: set[str] = set()

    for mmsi, grp in events_df.groupby("mmsi"):
        mmsi_int = int(mmsi)
        gaps = grp[grp["type"] == "gap"].sort_values("start_ts")
        covert = grp[grp["type"].isin(["sts", "loiter"])].sort_values("start_ts")

        if gaps.empty or covert.empty:
            continue

        for _, gap in gaps.iterrows():
            gap_start = gap["start_ts"]
            window_end = gap_start + timedelta(hours=_DARK_VOYAGE_WINDOW_H)

            # Find STS/loiter events that start within PRE_GAP_MAX_H after the gap starts
            nearby_covert = covert[
                (covert["start_ts"] >= gap_start)
                & (covert["start_ts"] <= gap_start + timedelta(hours=_DARK_VOYAGE_PRE_GAP_MAX_H))
            ]
            if nearby_covert.empty:
                continue

            # Find a second gap that starts after the earliest covert event start
            first_covert_ts = nearby_covert["start_ts"].min()
            trailing_gaps = gaps[
                (gaps["start_ts"] > first_covert_ts) & (gaps["start_ts"] <= window_end)
            ]
            if trailing_gaps.empty:
                continue

            # We have: gap -> covert event -> trailing gap. Fire composite.
            event_key = f"dark_{mmsi_int}_{gap_start.isoformat()}"
            if event_key in seen:
                continue
            seen.add(event_key)

            last_gap_end = trailing_gaps["end_ts"].max()
            window_hours = round((last_gap_end - gap_start).total_seconds() / 3600, 1)

            # Position: use covert event location (most incriminating point)
            ref = nearby_covert.iloc[0]
            lat = float(ref["lat"]) if ref["lat"] is not None else 0.0
            lon = float(ref["lon"]) if ref["lon"] is not None else 0.0
            region = str(ref.get("region") or "") or None
            kind = str(ref.get("kind") or "") or None
            segment = str(ref.get("segment") or "") or None

            eid = _event_id(
                "dark",
                mmsi_int,
                gap["start_ts"].to_pydatetime()
                if hasattr(gap["start_ts"], "to_pydatetime")
                else gap["start_ts"],
                0,
            )

            results.append(
                {
                    "event_id": eid,
                    "type": "dark_voyage",
                    "mmsi": mmsi_int,
                    "mmsi2": None,
                    "start_ts": gap_start.to_pydatetime()
                    if hasattr(gap_start, "to_pydatetime")
                    else gap_start,
                    "end_ts": last_gap_end.to_pydatetime()
                    if hasattr(last_gap_end, "to_pydatetime")
                    else last_gap_end,
                    "lat": lat,
                    "lon": lon,
                    "region": region,
                    "kind": kind,
                    "segment": segment,
                    "details": json.dumps(
                        {
                            "gap_ids": gaps["event_id"].tolist(),
                            "sts_count": int((grp["type"] == "sts").sum()),
                            "loiter_count": int((grp["type"] == "loiter").sum()),
                            "window_hours": window_hours,
                        }
                    ),
                }
            )

    return results


# --- GPS spoofing / position anomaly detection --------------------------------

# A vessel reporting a position jump > X km in a short interval is likely spoofed
_SPOOF_JUMP_KM = 50.0  # minimum jump distance to flag
_SPOOF_MAX_GAP_H = 0.5  # max time between fixes to call it a jump (not a gap)
_SPOOF_MIN_SOG_KN = 2.0  # only flag if vessel was nominally moving
# Fastest a cargo vessel can plausibly make good. A "jump" no longer than this speed over the
# time the position was actually unchanged is a catch-up, not a spoof.
_SPOOF_MAX_PLAUSIBLE_KN = 40.0
# Feed-artifact rule: this many vessels showing the same displacement vector (within the
# tolerance, in degrees) in the same snapshot is one receiver/batch event, not many spoofers.
_SPOOF_COMMON_VECTOR_MIN = 3
_SPOOF_COMMON_VECTOR_TOL_DEG = 0.05


def _common_vector_artifacts(cands: list[dict]) -> set[int]:
    """Indices of candidates that share a displacement vector with >= MIN-1 others at one ts."""
    by_ts: dict[object, list[int]] = {}
    for idx, c in enumerate(cands):
        by_ts.setdefault(c["start_ts"], []).append(idx)
    flagged: set[int] = set()
    tol = _SPOOF_COMMON_VECTOR_TOL_DEG
    for idxs in by_ts.values():
        if len(idxs) < _SPOOF_COMMON_VECTOR_MIN:
            continue
        for i in idxs:
            near = sum(
                1
                for j in idxs
                if abs(cands[i]["_dlat"] - cands[j]["_dlat"]) <= tol
                and abs(cands[i]["_dlon"] - cands[j]["_dlon"]) <= tol
            )
            if near >= _SPOOF_COMMON_VECTOR_MIN:
                flagged.add(i)
    return flagged


def gps_spoof_events(df: pd.DataFrame) -> list[dict]:
    """Detect implausible position jumps that indicate GPS spoofing.

    For each vessel, compare consecutive AIS fixes. If two fixes within _SPOOF_MAX_GAP_H
    of each other show displacement > _SPOOF_JUMP_KM, record a position_jump candidate.
    Two feed artifacts are then removed (measured on the live store, 2026-11):

    * Stale carry-forward. The collector snapshots every vessel's last known position, so a
      vessel out of receiver coverage is repeated bit-identically for hours and then jumps
      by sog x hours when it is heard again. The time the position was really unchanged
      (not the 10-minute snapshot gap) is the elapsed time, and a jump coverable at
      _SPOOF_MAX_PLAUSIBLE_KN over it is a catch-up, not a spoof.
    * Common vector. >= _SPOOF_COMMON_VECTOR_MIN vessels jumping by the same vector in
      the same snapshot is one feed event.

    Only vessels reporting SOG >= _SPOOF_MIN_SOG_KN are checked - anchored vessels
    occasionally report stale positions and create false positives.

    Returns dicts compatible with ais_events (type='spoof').
    details JSON: {jump_km, dt_minutes, reported_sog, from_lat, from_lon, [stale_minutes]}
    """
    if df.empty:
        return []

    cands: list[dict] = []

    for mmsi, grp in df.groupby("mmsi"):
        mmsi_int = int(mmsi)
        g = grp.sort_values("snapshot_ts").reset_index(drop=True)
        if len(g) < 2:
            continue
        ts = list(g["snapshot_ts"])
        lat = g["lat"].to_numpy(dtype=float)
        lon = g["lon"].to_numpy(dtype=float)
        sog_arr = g["sog"].to_numpy(dtype=float) if "sog" in g.columns else np.zeros(len(g))
        # index where the run of identical positions that ends at i-1 began
        anchor = 0

        for i in range(1, len(g)):
            if lat[i] == lat[i - 1] and lon[i] == lon[i - 1]:
                continue
            run_start = anchor
            anchor = i

            dt_h = (ts[i] - ts[i - 1]).total_seconds() / 3600
            if dt_h <= 0 or dt_h > _SPOOF_MAX_GAP_H:
                continue

            sog = 0.0 if np.isnan(sog_arr[i]) else float(sog_arr[i])
            if sog < _SPOOF_MIN_SOG_KN:
                continue

            if (lat[i - 1] == 0.0 and lon[i - 1] == 0.0) or (lat[i] == 0.0 and lon[i] == 0.0):
                continue  # (0, 0) is AIS "no position", not a place a vessel jumped to
            jump_km = _haversine_m(lat[i - 1], lon[i - 1], lat[i], lon[i]) / 1000.0
            if jump_km < _SPOOF_JUMP_KM:
                continue

            unchanged_h = max((ts[i] - ts[run_start]).total_seconds() / 3600, dt_h)
            if jump_km <= _SPOOF_MAX_PLAUSIBLE_KN * 1.852 * unchanged_h:
                continue

            start_ts = ts[i].to_pydatetime() if hasattr(ts[i], "to_pydatetime") else ts[i]
            row = g.iloc[i]
            details = {
                "jump_km": round(jump_km, 1),
                "dt_minutes": round(dt_h * 60, 1),
                "reported_sog": round(sog, 1),
                "from_lat": round(float(lat[i - 1]), 4),
                "from_lon": round(float(lon[i - 1]), 4),
            }
            if unchanged_h > dt_h:
                details["stale_minutes"] = round(unchanged_h * 60, 1)
            cands.append(
                {
                    "event_id": _event_id("spoof", mmsi_int, start_ts, 0),
                    "type": "spoof",
                    "mmsi": mmsi_int,
                    "mmsi2": None,
                    "start_ts": start_ts,
                    "end_ts": start_ts,
                    "lat": float(lat[i]),
                    "lon": float(lon[i]),
                    "region": str(row.get("region") or "") or None,
                    "kind": str(row.get("kind") or "") or None,
                    "segment": str(row.get("segment") or "") or None,
                    "details": json.dumps(details),
                    "_dlat": float(lat[i] - lat[i - 1]),
                    "_dlon": float(lon[i] - lon[i - 1]),
                }
            )

    artifacts = _common_vector_artifacts(cands)
    results = []
    for idx, c in enumerate(cands):
        if idx in artifacts:
            continue
        c.pop("_dlat")
        c.pop("_dlon")
        results.append(c)
    return results
