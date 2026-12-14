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
from datetime import datetime, timedelta
from math import cos, radians, sqrt

import numpy as np
import pandas as pd
from ais.regions import REGIONS
from app.reroutes import (
    clean_destination,
    destination_key,
    flap_event_ids,
    is_real_destination_change,
)

from quant_lib.freight import haversine_km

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
    breaks = np.flatnonzero((group["snapshot_ts"].diff() > threshold).to_numpy())
    boundaries = [0, *breaks.tolist(), len(group)]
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


TRANSIT_COLS = [
    "mmsi",
    "chokepoint",
    "entered_ts",
    "exited_ts",
    "direction",
    "kind",
    "segment",
    "laden",
]


def merge_transit_fragments(fragments: pd.DataFrame, gap_h: float = _EPISODE_GAP_H) -> pd.DataFrame:
    """Collapse overlapping detections of one chokepoint passage into a single row.

    The hourly job re-reads a window that slides forward, so a passage longer than the window
    is detected again on every pass with a later start: one Suez passage used to leave nine
    rows. Rows of the same vessel and chokepoint that overlap, or sit within `gap_h`, are one
    passage, running from the first start to the last end.

    A change of direction starts a new passage: the regions are wide enough for a ship to
    call at a port inside one and leave the way it came.

    Args:
        fragments: Rows with the `TRANSIT_COLS` columns, in any order.
        gap_h: Longest silence, in hours, still inside one passage.

    Returns:
        One row per passage with the same columns. `kind`, `segment` and `laden` are those of
        the latest fragment.
    """
    if fragments.empty:
        return fragments.reindex(columns=TRANSIT_COLS)
    key = ["mmsi", "chokepoint"]
    df = fragments[TRANSIT_COLS].copy()
    df["entered_ts"] = pd.to_datetime(df["entered_ts"])
    df["exited_ts"] = pd.to_datetime(df["exited_ts"])
    df = (
        df.sort_values([*key, "entered_ts", "exited_ts"], kind="mergesort")
        # Same start twice: the longer detection supersedes the shorter one.
        .drop_duplicates([*key, "entered_ts"], keep="last")
        .reset_index(drop=True)
    )
    running_end = df.groupby(key, sort=False)["exited_ts"].cummax()
    prev_end = running_end.groupby([df["mmsi"], df["chokepoint"]]).shift(1)
    prev_direction = df.groupby(key, sort=False)["direction"].shift(1)
    starts_new = (
        prev_end.isna()
        | (df["entered_ts"] > prev_end + pd.Timedelta(hours=gap_h))
        | (df["direction"] != prev_direction)
    )
    passage = starts_new.cumsum()
    df["entered_ts"] = df.groupby(passage)["entered_ts"].transform("min")
    df["exited_ts"] = df.groupby(passage)["exited_ts"].transform("max")
    return df[~passage.duplicated(keep="last")].reset_index(drop=True)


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


# --- What the snapshot table can and cannot say -------------------------------
#
# ``ais_snapshots`` is the collector's in-memory vessel dict written out every 10 minutes.
# The dict is never pruned: a vessel that stops being heard keeps its last position, speed
# and everything else in every later snapshot (carried forward, bit-identical) until the
# collector restarts, which empties the dict. Two consequences drive the gap and loiter
# rules below:
#
# * A silent vessel does not disappear from the table, it freezes. "Last row" is therefore
#   not "last heard"; the last heard time is the start of the trailing run of identical
#   positions (a "fresh" fix is a row whose position differs from the vessel's previous row).
# * At a restart every vessel that had not been re-heard vanishes in the same snapshot.
#   Judged by last row, ~99.5% of stored gap events were that cohort (thousands of vessels
#   sharing one ``start_ts`` equal to a collector restart), not vessel behaviour.

_COVERAGE_CELL_DEG = 0.25  # grid for "who else was heard here" (~15 nm)
_NS_PER_H = 3_600_000_000_000


def _ns(values) -> np.ndarray:
    """Datetimes as int64 nanoseconds, whatever resolution pandas/numpy picked."""
    return np.asarray(values, dtype="datetime64[ns]").astype(np.int64)


def mark_fresh(df: pd.DataFrame) -> pd.DataFrame:
    """Sort by (mmsi, time) and flag fresh fixes.

    A fix is *fresh* when the vessel's position differs from its previous snapshot row (the
    first row of a vessel counts as fresh). Rows that repeat the previous position
    bit-for-bit are the collector carrying the last heard position forward; a moving vessel
    never produces two identical positions, so they mean "not heard since".
    """
    d = df.sort_values(["mmsi", "snapshot_ts"], kind="stable").reset_index(drop=True)
    same = (
        d["mmsi"].eq(d["mmsi"].shift())
        & d["lat"].eq(d["lat"].shift())
        & d["lon"].eq(d["lon"].shift())
    )
    d["fresh"] = ~same
    return d


class CoverageIndex:
    """Fresh fixes bucketed on a lat/lon grid: who else was heard near a point, and when.

    This is the empirical coverage map. Whether a receiver can hear a given spot is not
    known a priori, but it shows in our own data: if other vessels were being heard around
    a position while one vessel went quiet, the silence is the vessel's. If nobody was,
    the position is outside what the receivers cover (or the feed was down), and the
    silence says nothing about the vessel.
    """

    def __init__(self, marked: pd.DataFrame, cell_deg: float = _COVERAGE_CELL_DEG) -> None:
        """Index the fresh rows of a ``mark_fresh`` frame."""
        self._cell = cell_deg
        f = marked[marked["fresh"] & marked["lat"].notna() & marked["lon"].notna()]
        la = np.floor(f["lat"].to_numpy(float) / cell_deg).astype(np.int64)
        lo = np.floor(f["lon"].to_numpy(float) / cell_deg).astype(np.int64)
        key = self._pack(la, lo)
        order = np.argsort(key, kind="stable")
        keys = key[order]
        self._ts = _ns(f["snapshot_ts"].to_numpy())[order]
        self._mmsi = f["mmsi"].to_numpy(np.int64)[order]
        uniq, first = np.unique(keys, return_index=True)
        last = np.append(first[1:], len(keys))
        self._slices = {int(k): (int(s), int(e)) for k, s, e in zip(uniq, first, last, strict=True)}

    @staticmethod
    def _pack(la, lo):
        return (la + 100_000) * 1_000_000 + (lo + 100_000)

    def others_heard(
        self, lat: float, lon: float, since_ns: int, until_ns: int, exclude_mmsi: int
    ) -> int:
        """Distinct vessels other than ``exclude_mmsi`` freshly heard within one cell of
        (lat, lon) in the half-open window (since, until]."""
        la = int(np.floor(lat / self._cell))
        lo = int(np.floor(lon / self._cell))
        parts = []
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                sl = self._slices.get(self._pack(la + di, lo + dj))
                if sl is None:
                    continue
                ts = self._ts[sl[0] : sl[1]]
                mm = self._mmsi[sl[0] : sl[1]]
                hit = (ts > since_ns) & (ts <= until_ns) & (mm != exclude_mmsi)
                if hit.any():
                    parts.append(mm[hit])
        if not parts:
            return 0
        return int(np.unique(np.concatenate(parts)).size)


class _Traces:
    """Per-vessel numpy views over a ``mark_fresh`` frame (rows contiguous per vessel)."""

    def __init__(self, marked: pd.DataFrame) -> None:
        self.mmsi, self.start = np.unique(marked["mmsi"].to_numpy(np.int64), return_index=True)
        self.end = np.append(self.start[1:], len(marked))
        self.ts = _ns(marked["snapshot_ts"].to_numpy())
        self.lat = marked["lat"].to_numpy(float)
        self.lon = marked["lon"].to_numpy(float)
        self.sog = (
            marked["sog"].to_numpy(float) if "sog" in marked else np.full(len(marked), np.nan)
        )
        self.fresh = marked["fresh"].to_numpy(bool)
        self.region = marked["region"].to_numpy(object) if "region" in marked else None
        self.kind = marked["kind"].to_numpy(object) if "kind" in marked else None
        self.segment = marked["segment"].to_numpy(object) if "segment" in marked else None


# --- AIS gap detection -------------------------------------------------------

_GAP_LOOKBACK_H = 48.0  # a vessel's recent history, as handed to the detector by build.py
_GAP_RATE_WINDOW_H = 6.0  # how far before it went quiet we judge how well it was being heard
_GAP_MIN_HEARD_RATE = 0.5  # fresh share of its rows then; lower = it was already marginal
_GAP_MIN_OTHERS_HEARD = 5  # other vessels heard nearby while it was quiet, else no coverage
_GAP_RECKON_H = 6.0  # how far ahead along its last leg the vessel should be heard
_GAP_MERGE_H = 24.0  # a new silence this soon after the last reappearance is the same event
_GAP_MERGE_DEG = 0.5  # ... if it starts this close (deg) to where the earlier one did


def _dead_reckon(
    prev_lat: float, prev_lon: float, lat: float, lon: float, sog_kn: float
) -> tuple[float, float]:
    """Position after ``_GAP_RECKON_H`` at ``sog_kn`` on the bearing prev -> (lat, lon).

    Flat-earth step (1 deg of latitude = 60 nm), clamped to the globe: it only has to land in
    the right ~15 nm grid cell, not navigate.
    """
    d_lat = lat - prev_lat
    d_lon = (lon - prev_lon) * cos(radians(lat))
    norm = sqrt(d_lat * d_lat + d_lon * d_lon)
    if norm == 0:
        return lat, lon
    dist_deg = sog_kn * _GAP_RECKON_H / 60.0
    new_lat = max(-89.0, min(89.0, lat + dist_deg * d_lat / norm))
    new_lon = lon + dist_deg * (d_lon / norm) / max(cos(radians(lat)), 0.05)
    return new_lat, ((new_lon + 180.0) % 360.0) - 180.0


def _loads(raw) -> dict:
    """Parse a stored ``details`` JSON string; anything else (NULL/NaN) is an empty dict."""
    return json.loads(raw) if isinstance(raw, str) and raw else {}


def _nan_str(value) -> str | None:
    return None if value is None or (isinstance(value, float) and np.isnan(value)) else value


def _assess_gap(
    tr: _Traces, v: int, as_of_ns: int, index: CoverageIndex | None
) -> tuple[dict | None, str]:
    """Judge whether vessel ``v`` (row ``v`` of ``tr``) is in a real AIS gap at ``as_of``.

    Returns ``(fields, "gap")`` or ``(None, reason)``. Rules, in order:

    * it needs >= 6 fresh fixes in the preceding 48 h (it was genuinely tracked);
    * last *heard* time is the start of the trailing carried-forward run; silent >= 6 h;
    * it was underway (>= 2 kn) when last heard, and > 0.4 deg inside its region box;
    * it was being heard well before it went quiet (>= 50% of its rows were fresh in the
      6 h before): otherwise it was at the edge of coverage, intermittently audible;
    * the neighbourhood was alive during the silence: >= 5 other vessels heard within one
      grid cell of the last position (when ``index`` is given).
    """
    a, b = int(tr.start[v]), int(tr.end[v])
    ts = tr.ts[a:b]
    hi = int(np.searchsorted(ts, as_of_ns, side="right"))
    lo = int(np.searchsorted(ts, as_of_ns - int(_GAP_LOOKBACK_H * _NS_PER_H), side="left"))
    if hi <= lo:
        return None, "no_rows"
    fresh = tr.fresh[a:b]
    fresh_idx = np.flatnonzero(fresh[lo:hi]) + lo
    if fresh_idx.size < _GAP_MIN_FIXES:
        return None, "few_fixes"
    j = int(fresh_idx[-1])
    last_heard = int(ts[j])
    if as_of_ns - last_heard < _GAP_MIN_SILENCE_H * _NS_PER_H:
        return None, "recent"
    sog = tr.sog[a + j]
    if np.isnan(sog) or sog < _GAP_MIN_SOG_KN:
        return None, "slow"
    region = tr.region[a + j] if tr.region is not None else None
    lat, lon = float(tr.lat[a + j]), float(tr.lon[a + j])
    if not region or not _in_region_interior(lat, lon, region, _GAP_EDGE_MARGIN_DEG):
        return None, "region_edge"
    r0 = int(np.searchsorted(ts, last_heard - int(_GAP_RATE_WINDOW_H * _NS_PER_H), side="left"))
    rate = float(fresh[r0 : j + 1].sum()) / (j + 1 - r0)
    if rate < _GAP_MIN_HEARD_RATE:
        return None, "intermittent"
    others = ahead = -1
    if index is not None:
        me = int(tr.mmsi[v])
        others = index.others_heard(lat, lon, last_heard, as_of_ns, me)
        if others < _GAP_MIN_OTHERS_HEARD:
            return None, "sparse_coverage"
        # A vessel steaming out of range goes quiet with its old neighbourhood still alive.
        # Dead-reckon where it would be after _GAP_RECKON_H on its last leg: if nobody is
        # heard there either, it sailed out of coverage rather than switching off.
        p_lat, p_lon = _dead_reckon(
            tr.lat[a + fresh_idx[-2]], tr.lon[a + fresh_idx[-2]], lat, lon, float(sog)
        )
        ahead = index.others_heard(p_lat, p_lon, last_heard, as_of_ns, me)
        if ahead < _GAP_MIN_OTHERS_HEARD:
            return None, "left_coverage"
    start_ts = pd.Timestamp(last_heard).to_pydatetime()
    return {
        "mmsi": int(tr.mmsi[v]),
        "start_ts": start_ts,
        "lat": lat,
        "lon": lon,
        "region": region,
        "kind": _nan_str(tr.kind[a + j]) if tr.kind is not None else None,
        "segment": _nan_str(tr.segment[a + j]) if tr.segment is not None else None,
        "details": {
            "silence_hours": round((as_of_ns - last_heard) / _NS_PER_H, 1),
            "last_sog": round(float(sog), 1),
            "fix_count_48h": int(fresh_idx.size),
            "heard_rate": round(rate, 2),
            "others_heard": others,
            "others_ahead": ahead,
            "carried_hours": round((int(ts[hi - 1]) - last_heard) / _NS_PER_H, 1),
        },
    }, "gap"


def _gap_event(fields: dict) -> dict:
    start_ts = fields["start_ts"]
    return {
        "event_id": _event_id("gap", fields["mmsi"], start_ts),
        "type": "gap",
        "mmsi": fields["mmsi"],
        "mmsi2": None,
        "start_ts": start_ts,
        "end_ts": start_ts,
        "lat": fields["lat"],
        "lon": fields["lon"],
        "region": fields["region"],
        "kind": fields["kind"],
        "segment": fields["segment"],
        "details": json.dumps(fields["details"]),
    }


def ais_gap_events(df: pd.DataFrame, max_ts: pd.Timestamp) -> list[dict]:
    """Detect vessels that were tracked, then went silent where we would expect to hear them.

    "Silent" is measured from the last time the vessel was actually heard, not from its last
    snapshot row: the collector carries a silent vessel's position forward, so the trailing run
    of bit-identical positions is stripped (``mark_fresh``). The event starts at that time and
    keeps its id for as long as the silence lasts.

    A silence only counts when it started where the receivers demonstrably work, judged from
    our own fixes (``CoverageIndex``) and the vessel's own audibility just before; see
    ``_assess_gap``. Everything else (collector restarts that empty the vessel dict, sparse
    open-ocean cells, coverage edges) is not a gap.

    Returns a list of dicts compatible with the ais_events table schema. Open gaps have
    ``end_ts == start_ts``; ``build.py`` closes them when the vessel reappears.
    """
    if df.empty:
        return []
    marked = mark_fresh(df)
    tr = _Traces(marked)
    index = CoverageIndex(marked)
    as_of = int(pd.Timestamp(max_ts).as_unit("ns").value)
    out = []
    for v in range(len(tr.mmsi)):
        fields, _ = _assess_gap(tr, v, as_of, index)
        if fields is not None:
            out.append(_gap_event(fields))
    return out


def merge_refired_gaps(
    new: list[dict],
    prior: pd.DataFrame,
    max_gap_h: float = _GAP_MERGE_H,
    max_dist_deg: float = _GAP_MERGE_DEG,
    covert: pd.DataFrame | None = None,
) -> tuple[list[dict], list[dict]]:
    """Fold a vessel's repeated silence in one place into the event already on file.

    A vessel hovering at the edge of coverage is heard, goes quiet, is heard, goes quiet:
    each silence has its own start and so its own id. When a newly detected gap starts
    within ``max_gap_h`` of an earlier gap of the same vessel ending (or while it is still
    open) and within ``max_dist_deg`` of it, it is the same ongoing story: the earlier event
    is reopened and counts one more interruption instead of a new row appearing.

    Args:
        new: Gap events from ``ais_gap_events``.
        prior: Stored gap rows (event_id, mmsi, start_ts, end_ts, lat, lon, details).
        max_gap_h: Longest reappearance-to-silence interval still treated as one event.
        max_dist_deg: Largest lat/lon offset (deg, per axis) between the two silences.
        covert: STS and loiter rows (mmsi, mmsi2, start_ts). A silence that follows one of
            the vessel's own covert events after the earlier gap began is not folded in:
            gap, then STS or loiter, then gap again is the dark-voyage pattern and needs
            both gaps.

    Returns:
        ``(to_insert, reopened)``. ``reopened`` holds ``{event_id, end_ts, lat, lon,
        details}`` updates for the stored rows that absorbed a new silence.
    """
    if not new:
        return [], []
    known = set(prior["event_id"].astype(str)) if len(prior) else set()
    by_mmsi: dict[int, list[dict]] = {}
    for row in prior.to_dict("records") if len(prior) else []:
        by_mmsi.setdefault(int(row["mmsi"]), []).append(row)
    covert_at: dict[int, list[datetime]] = {}
    if covert is not None and len(covert):
        for row in covert.to_dict("records"):
            when = pd.Timestamp(row["start_ts"]).to_pydatetime()
            for key in ("mmsi", "mmsi2"):
                if row.get(key) is not None and not pd.isna(row[key]):
                    covert_at.setdefault(int(row[key]), []).append(when)
    to_insert: list[dict] = []
    reopened: dict[str, dict] = {}
    for ev in sorted(new, key=lambda e: e["start_ts"]):
        if ev["event_id"] in known:
            to_insert.append(ev)  # the same silence seen again: plain refresh
            continue
        host = None
        folded = False  # this very silence was already folded into `host` on an earlier pass
        for p in by_mmsi.get(ev["mmsi"], []):
            p_start = pd.Timestamp(p["start_ts"]).to_pydatetime()
            p_end = pd.Timestamp(p["end_ts"]).to_pydatetime()
            if p_start >= ev["start_ts"]:
                continue
            if _loads(p["details"]).get("silent_since") == ev["start_ts"].isoformat():
                host, folded = (p_start, p), True
                break
            # an open gap (end == start) is still silent, so there is no idle time to bound
            idle_h = (
                max(0.0, (ev["start_ts"] - p_end).total_seconds() / 3600)
                if p_end > p_start
                else 0.0
            )
            near = (
                abs(p["lat"] - ev["lat"]) <= max_dist_deg
                and abs(p["lon"] - ev["lon"]) <= max_dist_deg
            )
            between = any(p_start <= c <= ev["start_ts"] for c in covert_at.get(ev["mmsi"], []))
            if idle_h <= max_gap_h and near and not between and (host is None or p_start > host[0]):
                host = (p_start, p)
        if host is None:
            to_insert.append(ev)
            continue
        p = host[1]
        eid = str(p["event_id"])
        old = reopened.get(eid, {}).get("_details") or _loads(p["details"])
        new_details = json.loads(ev["details"])
        details = {**old, **new_details}
        details["interruptions"] = int(old.get("interruptions", 0)) + (0 if folded else 1)
        details["silent_since"] = ev["start_ts"].isoformat()
        for stale in ("reappeared_lat", "reappeared_lon"):
            details.pop(stale, None)
        reopened[eid] = {
            "event_id": eid,
            "end_ts": pd.Timestamp(p["start_ts"]).to_pydatetime(),
            "lat": ev["lat"],
            "lon": ev["lon"],
            "details": json.dumps(details),
            "_details": details,
        }
    out = [{k: v for k, v in r.items() if k != "_details"} for r in reopened.values()]
    return to_insert, out


def reappeared_gap_updates(open_gaps: pd.DataFrame, df: pd.DataFrame) -> list[dict]:
    """Close open gap rows whose vessel has been heard again.

    "Heard again" means a fresh fix: a row after the silence began whose position differs
    from the one the vessel froze at. A carried-forward row is the collector repeating the
    last position, not the vessel coming back (using it would close every gap at once).

    Args:
        open_gaps: Stored open gaps (event_id, mmsi, start_ts, lat, lon, details).
        df: Recent snapshots (mmsi, snapshot_ts, lat, lon).

    Returns:
        ``{event_id, end_ts, details}`` updates, with the reappearance position in details.
    """
    if open_gaps.empty or df.empty:
        return []
    snaps = df[df["mmsi"].isin(open_gaps["mmsi"])]
    by_mmsi = {int(m): g.sort_values("snapshot_ts") for m, g in snaps.groupby("mmsi")}
    updates = []
    for row in open_gaps.to_dict("records"):
        g = by_mmsi.get(int(row["mmsi"]))
        if g is None:
            continue
        details = _loads(row["details"])
        since = pd.Timestamp(details.get("silent_since") or row["start_ts"])
        moved = (g["lat"] - row["lat"]).abs().gt(1e-9) | (g["lon"] - row["lon"]).abs().gt(1e-9)
        after = g[(g["snapshot_ts"] > since) & moved]
        if after.empty:
            continue
        first = after.iloc[0]
        details["reappeared_lat"] = round(float(first["lat"]), 5)
        details["reappeared_lon"] = round(float(first["lon"]), 5)
        updates.append(
            {
                "event_id": str(row["event_id"]),
                "end_ts": pd.Timestamp(first["snapshot_ts"]).to_pydatetime(),
                "details": json.dumps(details),
            }
        )
    return updates


# --- Loitering detection -----------------------------------------------------

_LOITER_MOORED_SHARE = 0.5  # share of fixes declaring "at anchor"/"moored" that means waiting
_LOITER_NAV_WAITING = (1, 5)  # AIS navigational status: 1 at anchor, 5 moored
_LOITER_MIN_POSITIONS = 3  # distinct positions; fewer = a frozen carried-forward vessel
_LOITER_MERGE_DEG = 0.1  # consecutive detections this close (deg) are the same episode


def _interior_mask(lats, lons, regions, margin: float) -> np.ndarray:
    """Vectorised ``_in_region_interior``: True where a fix is inside its region box."""
    lats = np.asarray(lats, dtype=float)
    lons = np.asarray(lons, dtype=float)
    regions = np.asarray(regions, dtype=object)
    ok = np.zeros(len(lats), dtype=bool)
    for reg in pd.unique(regions):
        if not isinstance(reg, str) or reg not in REGIONS:
            continue
        (lat_min, lon_min), (lat_max, lon_max) = REGIONS[reg]
        m = regions == reg
        ok[m] = (
            (lats[m] >= lat_min + margin)
            & (lats[m] <= lat_max - margin)
            & (lons[m] >= lon_min + margin)
            & (lons[m] <= lon_max - margin)
        )
    return ok


def judge_loiter(ep: pd.DataFrame) -> tuple[dict | None, str]:
    """Judge one contiguous, time-sorted episode of one vessel as a loiter.

    Returns ``(details, "loiter")`` or ``(None, reason)``. A loiter is a vessel adrift at sea
    for >= 12 h at < 1 kn mean, so it is not one when it is:

    * inside an anchorage zone, or centred within a known port or anchorage's waiting area
      (``waiting_zones``): queueing for a berth, already reported as anchorage occupancy;
    * declaring itself moored or at anchor for at least half its fixes (waiting, by its own
      account, in a port we have no zone for);
    * at the edge of a coverage region (``_LOITER_EDGE_MARGIN_DEG``);
    * a single frozen position (fewer than 3 distinct positions): the collector carrying a
      vessel it stopped hearing, not evidence of anything.
    """
    from .waiting_zones import at_known_waiting_area

    if len(ep) < 2:
        return None, "short"
    sog = ep["sog"].fillna(999) if "sog" in ep.columns else pd.Series(999.0, index=ep.index)
    if sog.mean() >= _LOITER_MAX_SOG_KN:
        return None, "fast"
    duration_h = (ep["snapshot_ts"].iloc[-1] - ep["snapshot_ts"].iloc[0]).total_seconds() / 3600
    if duration_h < _LOITER_MIN_HOURS:
        return None, "short"
    lats = ep["lat"].to_numpy(float)
    lons = ep["lon"].to_numpy(float)
    if _in_any_zone_vec(ep["lat"], ep["lon"]).any():
        return None, "anchorage"
    if at_known_waiting_area(float(np.mean(lats)), float(np.mean(lons)))[0]:
        return None, "port"
    moored = 0.0
    if "nav_status" in ep.columns:
        moored = float(ep["nav_status"].isin(_LOITER_NAV_WAITING).mean())
        if moored >= _LOITER_MOORED_SHARE:
            return None, "moored"
    regions = ep["region"] if "region" in ep.columns else pd.Series([None] * len(ep))
    if not _interior_mask(lats, lons, regions, _LOITER_EDGE_MARGIN_DEG).all():
        return None, "region_edge"
    positions = int(len(set(zip(lats.tolist(), lons.tolist(), strict=True))))
    if positions < _LOITER_MIN_POSITIONS:
        return None, "frozen"
    return {
        "duration_hours": round(duration_h, 1),
        "mean_sog": round(float(sog.mean()), 2),
        "fix_count": len(ep),
        "positions": positions,
    }, "loiter"


def loitering_events(df: pd.DataFrame) -> list[dict]:
    """Detect vessels drifting for >= 12 h at < 1 kn mean, away from anywhere they wait.

    See ``judge_loiter`` for the exclusions. Episodes are split on silences over 2 h. The
    window the batch job hands in slides, so an ongoing episode is detected again on every
    run with a clipped start; ``merge_ongoing_events`` folds those into one row.

    Returns a list of dicts compatible with the ais_events table schema.
    """
    if df.empty:
        return []

    results: list[dict] = []

    for mmsi, grp in df.groupby("mmsi", sort=False):
        grp = grp.sort_values("snapshot_ts").reset_index(drop=True)
        for ep in _split_by_gap(grp, _EPISODE_GAP_H):
            details, _ = judge_loiter(ep)
            if details is None:
                continue
            start_ts = ep["snapshot_ts"].iloc[0].to_pydatetime()
            end_ts = ep["snapshot_ts"].iloc[-1].to_pydatetime()
            mid = ep.iloc[len(ep) // 2]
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
                    "region": str(mid.get("region") or ""),
                    "kind": ep["kind"].iloc[0] if "kind" in ep.columns else None,
                    "segment": ep["segment"].iloc[0] if "segment" in ep.columns else None,
                    "details": json.dumps(details),
                }
            )

    return results


def chain_events(
    events: list[dict],
    max_gap_h: float = _EPISODE_GAP_H,
    max_dist_deg: float = _LOITER_MERGE_DEG,
    new_ids: set[str] | None = None,
) -> list[list[dict]]:
    """Group event rows into chains: rows of one vessel that are one ongoing episode.

    Rows of the same vessel that overlap or follow each other within ``max_gap_h`` and stay
    within ``max_dist_deg`` (lat and lon, compared with the previous row so a slow drift
    chains) belong together. Each chain is ordered by start; stored rows sort before new
    ones that start at the same time so the stored id is the one kept.
    """
    new_ids = new_ids or set()
    by_mmsi: dict[int, list[dict]] = {}
    for e in events:
        by_mmsi.setdefault(int(e["mmsi"]), []).append(e)
    chains: list[list[dict]] = []
    for rows in by_mmsi.values():
        rows = sorted(rows, key=lambda e: (e["start_ts"], e["event_id"] in new_ids))
        vessel_chains: list[list[dict]] = []
        for e in rows:
            if vessel_chains:
                last = vessel_chains[-1][-1]
                chain_end = max(m["end_ts"] for m in vessel_chains[-1])
                if (
                    e["start_ts"] <= chain_end + timedelta(hours=max_gap_h)
                    and abs(e["lat"] - last["lat"]) <= max_dist_deg
                    and abs(e["lon"] - last["lon"]) <= max_dist_deg
                ):
                    vessel_chains[-1].append(e)
                    continue
            vessel_chains.append([e])
        chains.extend(vessel_chains)
    return chains


def merge_chain(chain: list[dict]) -> dict:
    """One row for a chain: the earliest row (and id) stretched to the union of the span.

    Position and the speed/fix details come from the latest-ending row; the duration is
    recomputed from the union and ``merged`` counts the detections folded in so far (summed
    over the chain, so it survives being merged again on later passes).
    """
    keeper = chain[0]
    latest = max(chain, key=lambda m: m["end_ts"])
    start_ts, end_ts = keeper["start_ts"], latest["end_ts"]
    details = _loads(latest["details"])
    details["duration_hours"] = round((end_ts - start_ts).total_seconds() / 3600, 1)
    details["merged"] = sum(int(_loads(m["details"]).get("merged", 1)) for m in chain)
    return {
        **keeper,
        "start_ts": start_ts,
        "end_ts": end_ts,
        "lat": latest["lat"],
        "lon": latest["lon"],
        "details": json.dumps(details),
    }


def merge_ongoing_events(
    events: list[dict],
    max_gap_h: float = _EPISODE_GAP_H,
    max_dist_deg: float = _LOITER_MERGE_DEG,
    new_ids: set[str] | None = None,
) -> tuple[list[dict], set[str]]:
    """Collapse repeated detections of one ongoing episode into a single event.

    The batch job re-detects loiters from a sliding 48 h window, so a vessel idling for days
    was stored once an hour, each row with the window's clipped start. ``chain_events``
    groups those; the earliest row is kept with its id (so storing is an in-place replace),
    stretched to the union of the span (``merge_chain``).

    Args:
        events: Stored and newly detected rows together (ais_events columns).
        max_gap_h: Longest hole between two detections still the same episode.
        max_dist_deg: Largest lat/lon offset (deg, per axis) between consecutive detections.
        new_ids: Ids of rows not stored yet. Rows are returned for upsert only for chains
            that changed: containing a new row, or (``None``) of more than one row.

    Returns:
        ``(upserts, delete_ids)``: rows to INSERT OR REPLACE and ids of stored rows now
        absorbed into another.
    """
    upserts: list[dict] = []
    deletes: set[str] = set()
    for chain in chain_events(events, max_gap_h, max_dist_deg, new_ids):
        changed = new_ids is None or any(m["event_id"] in new_ids for m in chain)
        if len(chain) == 1:
            if new_ids is not None and changed:
                upserts.append(chain[0])
            continue
        if changed:
            upserts.append(merge_chain(chain))
            deletes |= {m["event_id"] for m in chain[1:]} - {chain[0]["event_id"]}
    return upserts, deletes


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
                    dist = 1000.0 * haversine_km(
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
            jump_km = haversine_km(lat[i - 1], lon[i - 1], lat[i], lon[i])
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
