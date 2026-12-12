"""Where waiting is normal: the known ports, terminals and anchorages.

A vessel idling next to Rotterdam or Fujairah is queueing for a berth, which the anchorage
occupancy view already reports. It is not a loitering event. This module answers "is this
position inside a known waiting area?" from the same target list the True ETA stack uses
(``eta_labels.build_targets``: ``ANCHORAGE_ZONES`` plus the curated, European, LNG and
fleet-observed port points), so there is one definition of "a port" in the codebase.

A target's ``reach_nm`` is where a vessel counts as having arrived. Anchorages sit outside
the harbour proper, so the waiting area extends ``WAITING_MARGIN_NM`` beyond it (the same
margin the arrival miner uses to qualify a fix).

Pure data plus numpy; imported lazily by ``detect`` (``eta_labels`` imports ``detect``, so a
module-level import would be circular) and by the API's serve-time filter.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

from quant_lib.freight import EARTH_RADIUS_NM

# Beyond a target's arrival reach, still counted as waiting for it (nm). Equals
# eta_labels._REACH_MARGIN_NM; kept here so the API does not import a private name.
WAITING_MARGIN_NM = 10.0


@lru_cache(maxsize=1)
def _targets() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Port target latitudes, longitudes (radians) and waiting radii (nm)."""
    from .eta_labels import build_targets

    ports = [t for t in build_targets() if t["target_type"] == "port"]
    lat = np.radians(np.array([t["lat"] for t in ports], dtype=float))
    lon = np.radians(np.array([t["lon"] for t in ports], dtype=float))
    radius = np.array([t["reach_nm"] + WAITING_MARGIN_NM for t in ports], dtype=float)
    return lat, lon, radius


def at_known_waiting_area(lats, lons) -> np.ndarray:
    """Boolean array: is each (lat, lon) inside any known port or anchorage waiting area?

    Args:
        lats: Latitudes in degrees (scalar or array-like).
        lons: Longitudes in degrees (scalar or array-like).

    Returns:
        A boolean ``ndarray`` of the broadcast shape (1-d for scalar input).
    """
    lat = np.atleast_1d(np.radians(np.asarray(lats, dtype=float)))
    lon = np.atleast_1d(np.radians(np.asarray(lons, dtype=float)))
    t_lat, t_lon, t_rad = _targets()
    inside = np.zeros(lat.shape, dtype=bool)
    for k in range(len(t_lat)):
        dphi = t_lat[k] - lat
        dlam = t_lon[k] - lon
        a = np.sin(dphi / 2) ** 2 + np.cos(lat) * np.cos(t_lat[k]) * np.sin(dlam / 2) ** 2
        dist = 2 * EARTH_RADIUS_NM * np.arcsin(np.minimum(1.0, np.sqrt(a)))
        inside |= dist <= t_rad[k]
    return inside
