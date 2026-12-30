"""Read layer for True ETA predictions (Phase E).

Thin, read-only access to the `eta_predictions` snapshot the analytics job
rewrites each run (`analytics.eta_serving`). As for routes
and dispersion, the API never computes ETAs, it only serves the persisted
physics estimates + calibrated intervals.

Two access shapes:
  * `vessel_predictions(mmsi)`  - all resolvable-target ETAs for one vessel,
    powering `GET /api/analytics/eta`.
  * `predictions_by_mmsi(mmsis)` + `nearest_prediction(...)` - bulk lookup used
    to enrich the inbound / LNG cards with a true ETA to the terminal a vessel is
    matched to (by nearest target centroid, so it is robust to the port/zone
    dedupe in target seeding).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from quant_lib.freight import haversine_nm, haversine_nm_vec

from . import db

# A persisted prediction's target must be within this of a card's resolved
# terminal to count as "the same place". 30 nm covers the gap between a curated
# point terminal and a nearby anchorage-zone target that won the seeding dedupe.
_MATCH_NM = 30.0

# Every column: naming one the batch job has not created yet would lose the ETAs with it.
_SELECT = "SELECT * FROM eta_predictions"


def _f(v) -> float | None:
    """Float or None - guards against pandas NA/NaN (DuckDB nulls)."""
    return float(v) if v is not None and not pd.isna(v) else None


def _s(v) -> str | None:
    return str(v) if v is not None and not pd.isna(v) else None


def observed_targets() -> set[str] | None:
    """Targets where an arrival has been mined; None when that cannot be read."""
    df = db.query("SELECT DISTINCT target_id FROM eta_arrivals", db=db.analytics_db_path())
    return None if df.empty else {str(t) for t in df["target_id"]}


def observed_destinations() -> set[str] | None:
    """Reported destinations where AIS hears ships stopped; None before the first assessment."""
    df = db.query(
        "SELECT target_id, observed FROM eta_destination_targets", db=db.analytics_db_path()
    )
    return None if df.empty else {str(t) for t in df.loc[df["observed"], "target_id"]}


#: Ring around a target whose stored one cannot be read: a port's.
_DEFAULT_REACH_NM = 15.0
#: Loaded or not, tankers and bulk carriers do not average more than this over a leg.
MAX_AVERAGE_KN = 20.0


def target_reach() -> dict[str, float]:
    """Radius in nm inside which a ship counts as arrived, by target."""
    out: dict[str, float] = {}
    for table in ("eta_destination_targets", "eta_targets"):
        df = db.query(f"SELECT target_id, reach_nm FROM {table}", db=db.analytics_db_path())
        if not df.empty:
            out |= {str(t): float(r) for t, r in zip(df["target_id"], df["reach_nm"], strict=True)}
    return out


def out_of_reach(
    preds: pd.DataFrame, live: pd.DataFrame, reach: dict[str, float], now: pd.Timestamp
) -> np.ndarray:
    """Which ETAs the ship can no longer make, even in a straight line at `MAX_AVERAGE_KN`.

    ``preds``: mmsi, target_id, target_lat, target_lon, remaining_p50_h. ``live``: mmsi, lat, lon
    and updated_ts, when the ship was last heard; the time since then counts as sailing time.
    A ship with no known position is never ruled out.
    """
    if live.empty:
        return np.zeros(len(preds), dtype=bool)
    at = live.drop_duplicates("mmsi").set_index("mmsi")
    mmsi = preds["mmsi"].astype("int64")
    lat, lon = (mmsi.map(at[c]).to_numpy(float) for c in ("lat", "lon"))
    silent_h = (now - mmsi.map(at["updated_ts"])).dt.total_seconds().to_numpy(float) / 3600.0
    dist = haversine_nm_vec(
        lat, lon, preds["target_lat"].to_numpy(float), preds["target_lon"].to_numpy(float)
    )
    ring = preds["target_id"].map(reach).fillna(_DEFAULT_REACH_NM).to_numpy(float)
    hours = preds["remaining_p50_h"].to_numpy(float) + np.maximum(silent_h, 0.0)
    return dist - ring > MAX_AVERAGE_KN * hours  # False where the position is unknown (NaN)


def listed_twice(preds: pd.DataFrame) -> np.ndarray:
    """Which rows guess from the course the port that the same ship's crew reports.

    The ship then has two rows for one port, each with its own time, and the reported one stays.
    On 503 such pairs up to 2026-12-11 neither time was reliably the better one.
    """
    from analytics.destination_resolver import SAME_PORT_NM

    twice = np.zeros(len(preds), dtype=bool)
    if preds.empty:
        return twice
    rows = preds.reset_index(drop=True)
    guess = rows[~rows["target_type"].isin(["destination", "chokepoint"])]
    crew = rows[rows["target_type"] == "destination"]
    pairs = guess.reset_index().merge(crew, on="mmsi", suffixes=("", "_crew"))
    if pairs.empty:
        return twice
    at = (
        pairs[c].to_numpy(float)
        for c in ("target_lat", "target_lon", "target_lat_crew", "target_lon_crew")
    )
    twice[pairs.loc[haversine_nm_vec(*at) <= SAME_PORT_NM, "index"].to_numpy(int)] = True
    return twice


def target_observed(
    target_id: str,
    target_type: str | None,
    observed: set[str] | None,
    destinations: set[str] | None = None,
):
    """Whether arrivals at this target can be seen, so an ETA to it can be validated.

    False is a target AIS cannot observe. None means not assessed: the relevant set is
    unreadable, or reported destinations have not been judged yet.
    """
    known = destinations if target_type == "destination" else observed
    return None if known is None else target_id in known


def _row_to_dict(r, observed: set[str] | None = None, destinations: set[str] | None = None) -> dict:
    arr = r.get("eta_arrival_ts")
    laden = r.get("laden")
    return {
        "mmsi": int(r["mmsi"]),
        "target_id": str(r["target_id"]),
        "target_name": _s(r.get("target_name")),
        "target_type": _s(r.get("target_type")),
        "target_observed": target_observed(
            str(r["target_id"]), _s(r.get("target_type")), observed, destinations
        ),
        "target_lat": _f(r.get("target_lat")),
        "target_lon": _f(r.get("target_lon")),
        "eta_p50_h": _f(r.get("eta_p50_h")),
        "eta_low_h": _f(r.get("eta_low_h")),
        "eta_high_h": _f(r.get("eta_high_h")),
        "eta_naive_h": _f(r.get("eta_naive_h")),
        "method": _s(r.get("method")),
        "p_arrive": _f(r.get("p_arrive")),
        "eta_arrival_ts": arr.isoformat()
        if hasattr(arr, "isoformat")
        else (str(arr) if arr is not None and not pd.isna(arr) else None),
        "route_dist_nm": _f(r.get("route_dist_nm")),
        "gc_dist_nm": _f(r.get("gc_dist_nm")),
        "route_method": _s(r.get("route_method")),
        "sog": _f(r.get("sog")),
        "segment": _s(r.get("segment")),
        "laden": bool(laden) if laden is not None and not pd.isna(laden) else None,
    }


def vessel_predictions(mmsi: int) -> list[dict]:
    """All target ETAs for one vessel, soonest first. Empty if none/locked."""
    df = db.query(
        _SELECT + " WHERE mmsi = ? ORDER BY eta_p50_h",
        [int(mmsi)],
        db=db.analytics_db_path(),
    )
    if df.empty:
        return []
    df = df[~listed_twice(df)]
    observed, destinations = observed_targets(), observed_destinations()
    return [_row_to_dict(r, observed, destinations) for _, r in df.iterrows()]


def predictions_by_mmsi(mmsis: list[int]) -> dict[int, list[dict]]:
    """Bulk lookup: mmsi -> its list of target predictions (for card enrichment)."""
    uniq = sorted({int(m) for m in mmsis})
    if not uniq:
        return {}
    placeholders = ",".join("?" * len(uniq))
    df = db.query(
        _SELECT + f" WHERE mmsi IN ({placeholders})",
        uniq,
        db=db.analytics_db_path(),
    )
    out: dict[int, list[dict]] = {}
    if df.empty:
        return out
    observed, destinations = observed_targets(), observed_destinations()
    for _, r in df.iterrows():
        d = _row_to_dict(r, observed, destinations)
        out.setdefault(d["mmsi"], []).append(d)
    return out


def nearest_prediction(
    preds: list[dict], lat: float, lon: float, max_nm: float = _MATCH_NM
) -> dict | None:
    """Pick the vessel's prediction whose target centroid is nearest (lat, lon).

    Returns None when no target sits within `max_nm` of the point - the caller then
    keeps the naive ETA. This decouples the cards from target-id slugs / dedupe.
    """
    best: dict | None = None
    best_d = max_nm
    for p in preds:
        if p.get("target_lat") is None or p.get("target_lon") is None:
            continue
        d = haversine_nm(lat, lon, p["target_lat"], p["target_lon"])
        if d <= best_d:
            best_d = d
            best = p
    return best
