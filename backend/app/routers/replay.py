"""Tracker replay: where every ocean-going ship was, snapshot by snapshot."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
from fastapi import APIRouter

from .. import db
from ..live import live_visible
from ..schemas import ReplayResponse, ReplayShip
from .tracker import _filter_vessels

router = APIRouter()

_MAX_HOURS = 24
_CACHE_TTL_S = 600  # snapshots are written every 10 minutes
_lock = threading.Lock()
_cache: dict = {"key": None, "ts": 0.0, "df": None}


def ship_changes(
    frame: np.ndarray, lat: np.ndarray, lon: np.ndarray, n_frames: int
) -> tuple[list[int], list[float | None], list[float | None]]:
    """Reduce one ship's fixes to the frames where something changed.

    Args:
        frame: Frame indexes where the ship was being heard, ascending and unique.
        lat: Latitude at each of those frames, already rounded.
        lon: Longitude at each of those frames, already rounded.
        n_frames: Number of frames in the whole replay.

    Returns:
        Frame indexes, latitudes and longitudes. A None position marks the frame at which
        the ship stopped being heard, so a silent ship is never drawn at its old position.
    """
    f: list[int] = []
    la: list[float | None] = []
    lo: list[float | None] = []
    prev: int | None = None
    for i, y, x in zip(frame.tolist(), lat.tolist(), lon.tolist(), strict=True):
        silent = prev is not None and i > prev + 1
        if silent:
            f.append(prev + 1)
            la.append(None)
            lo.append(None)
        if silent or not f or y != la[-1] or x != lo[-1]:
            f.append(i)
            la.append(y)
            lo.append(x)
        prev = i
    if prev is not None and prev < n_frames - 1:
        f.append(prev + 1)
        la.append(None)
        lo.append(None)
    return f, la, lo


def _snapshots(hours: int) -> pd.DataFrame:
    """Ocean-going fixes of the last ``hours``, cached for one snapshot interval.

    A row repeats the last known position until the ship is heard again, so rows whose fix
    is older than STALE_HOURS are left out: that ship was silent at that moment.
    """
    key = (str(db.db_path()), hours)
    with _lock:
        if _cache["key"] == key and time.monotonic() - _cache["ts"] < _CACHE_TTL_S:
            return _cache["df"]
        stale_min = int(db.STALE_HOURS * 60)
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=hours)
        df = db.query(
            "SELECT snapshot_ts, mmsi, kind, segment, region, "
            "round(lat, 3) AS lat, round(lon, 3) AS lon FROM ais_snapshots "
            "WHERE snapshot_ts >= ? AND segment IS DISTINCT FROM 'Small' "
            "AND lat IS NOT NULL AND lon IS NOT NULL "
            "AND coalesce(pos_ts, snapshot_ts) >= "
            f"snapshot_ts - INTERVAL {stale_min} MINUTE "
            "ORDER BY mmsi, snapshot_ts",
            [cutoff],
        )
        if not df.empty:  # an empty answer may be a locked file: ask again next time
            _cache.update(key=key, ts=time.monotonic(), df=df)
        return df


@router.get("/api/replay", response_model=ReplayResponse)
def replay(
    hours: int = 24,
    kind: str | None = None,
    segment: str | None = None,
    region: str | None = None,
    flag: str | None = None,
    foc: bool | None = None,
    shadow: bool | None = None,
):
    """Positions of ocean-going ships over the last ``hours`` (1 to 24), as stored.

    Nothing is interpolated between snapshots. Takes the tracker's filters.
    """
    df = _snapshots(max(1, min(_MAX_HOURS, hours)))
    if df.empty:
        return ReplayResponse(frames=[], ships=[])
    times = np.sort(df["snapshot_ts"].unique())
    frames = [pd.Timestamp(t).isoformat(timespec="seconds") for t in times]
    df = _filter_vessels(df, kind, segment, region, flag, foc, shadow)
    if df.empty:
        return ReplayResponse(frames=frames, ships=[])
    live = live_visible()
    names = {} if live.empty else dict(zip(live["mmsi"], live["name"], strict=True))
    df["frame"] = np.searchsorted(times, df["snapshot_ts"].to_numpy())
    ships = []
    for mmsi, g in df.groupby("mmsi", sort=False):
        f, la, lo = ship_changes(
            g["frame"].to_numpy(), g["lat"].to_numpy(), g["lon"].to_numpy(), len(times)
        )
        seg, name = g["segment"].iat[-1], names.get(mmsi)
        ships.append(
            ReplayShip(
                mmsi=int(mmsi),
                name=name if isinstance(name, str) else None,
                kind=g["kind"].iat[-1],
                segment=seg if isinstance(seg, str) else None,
                f=f,
                lat=la,
                lon=lo,
            )
        )
    return ReplayResponse(frames=frames, ships=ships)
