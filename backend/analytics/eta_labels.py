"""Phase A of the True ETA build: ground-truth arrival mining.

This module owns the *labels* the whole ETA effort is validated against. It:

  1. Seeds `eta_targets` - the only legal ETA destinations (the 9 chokepoints
     plus a de-duplicated set of curated ports / anchorage zones). One source of
     truth for each target's centroid + arrival radius.
  2. Mines `eta_arrivals` from `ais_snapshots` - per (mmsi, target) it finds the
     closest-approach fix to the target centroid, generalising the throwaway
     6-chokepoint backtest to every target. Repeat calls are split into distinct
     arrivals by a min-gap rule.

Both tables live in `freight_analytics.duckdb` (sole writer = the analytics job);
this module never writes the collector's AIS DB. It is runnable standalone
(`python -m analytics.eta_labels`) and is also registered in `build.py`'s run
order so the hourly job keeps labels fresh.

The AIS `destination` free-text is never trusted: targets are geometric
(chokepoint / port / anchorage centroids), so an arrival is a real, observed
closest approach, not a parsed string.
"""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import logging
import os
from datetime import datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from app.ports import EUR_TERMINALS, LNG_EU_TERMINALS, US_LNG_LOADING_TERMINALS

from analytics.detect import laden_status
from analytics.zones import ANCHORAGE_ZONES
from quant_lib.freight import EARTH_RADIUS_NM, haversine_nm, haversine_nm_vec

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Paths (env-overridable for tests; mirror build.py)
# ---------------------------------------------------------------------------

_DEFAULT_AIS_DB = "~/quant/market-data/data/ais_positions.duckdb"
_DEFAULT_ANALYTICS_DB = Path(__file__).resolve().parents[1] / "data" / "freight_analytics.duckdb"

AIS_DB = Path(os.environ.get("AIS_POSITIONS_DB", _DEFAULT_AIS_DB)).expanduser()
ANALYTICS_DB = Path(os.environ.get("ANALYTICS_DB", str(_DEFAULT_ANALYTICS_DB)))

# Earliest snapshot to consider (collector started 2026-06; cheap lower bound).
_HISTORY_FLOOR = datetime(2026, 1, 1)

# The 9 transit chokepoints. The AIS subscription bboxes in regions.py are
# basin-wide (Malacca's box spans the whole Singapore basin), so their centroids
# sit tens-to-hundreds of nm from where ships actually transit - an early miner
# run confirmed a ~53 nm median closest-approach when anchored to box centroids.
# We instead anchor each ETA target to the real transit GATE: the published
# coordinate of the narrows ships physically pass through. These are geographic
# facts (chokepoint locations), not tuning knobs.
#   key -> (gate_lat, gate_lon)   [region key kept for the transit_events cross-check]
_CHOKEPOINT_GATES: dict[str, tuple[float, float]] = {
    "singapore_malacca": (1.23, 103.83),  # Singapore Strait narrows
    "suez": (30.50, 32.34),  # Suez Canal (Ismailia reach)
    "hormuz": (26.57, 56.25),  # Strait of Hormuz narrowest
    "panama": (9.12, -79.75),  # Panama Canal (Gatun-Pacific axis)
    "gibraltar": (35.95, -5.50),  # Strait of Gibraltar narrows
    "bosphorus_dardanelles": (41.05, 29.03),  # Bosphorus narrows
    "dover_channel": (51.00, 1.50),  # Dover Strait
    "cape_good_hope": (-34.45, 18.30),  # Cape of Good Hope rounding lane (AIS-validated)
    "bab_el_mandeb": (12.58, 43.33),  # Bab-el-Mandeb (Perim) narrows
}
_CHOKEPOINTS = list(_CHOKEPOINT_GATES)
# Canals add transit + queue dwell (used from Phase C); only true canals here.
_CANALS = {"suez", "panama"}

# Single documented transit-capture radius: a vessel within this of the gate is
# committed to / executing the transit. 30 nm covers the widest strait approaches
# (Hormuz/Malacca) and Cape rounding while staying tight enough that closest
# approach means "at the gate", not "somewhere in the basin". One physically
# meaningful knob, applied uniformly - not a per-target fudge.
_CHOKEPOINT_CAPTURE_NM = 30.0

# Point-port arrival radii (nm). Anchorage zones derive reach from their bbox.
_PORT_REACH_NM = 15.0
_LNG_REACH_NM = 25.0

# Two PORTS closer than this (nm) are the same place (e.g. the Rotterdam anchorage
# zone vs the Rotterdam point terminal); the earlier-seeded one wins. Chokepoints
# are never de-duped against ports - a strait gate and a nearby anchorage are
# genuinely distinct ETA targets (e.g. Suez gate vs Suez Roads waiting anchorage).
_TARGET_DEDUPE_NM = 20.0

# Arrival-miner tuning.
_REACH_MARGIN_NM = 10.0  # qualify a fix if within reach_nm + this of the centroid
_CALL_GAP_H = 24.0  # > this gap between qualifying fixes => a new arrival
_MIN_APPROACH_FIXES = 2  # need at least this many fixes to call it an approach
# Mining reads history in slices of this many days per target. A memory knob only:
# results are identical for any width (tests pin this).
_MINE_CHUNK_DAYS = float(os.environ.get("FREIGHT_ETA_MINE_CHUNK_DAYS", "30"))
_RING_SLACK_NM = 0.01  # SQL haversine cut is this much looser than the exact numpy test

# What counts as a call at a port. Being inside the ring is not enough: on 16 days of
# fixes, 83% of "arrivals" at Le Havre were ships passing at over 8 kn, and the Dunkerque
# LNG ring covers the Dover lanes. A port call is a stopped spell inside the ring, dated
# at its first stopped fix (anchorage or berth, whichever comes first). Chokepoints are
# passages, so closest approach stays their arrival.
_PORT_STOP_SOG_KN = 1.0  # at or below this a vessel counts as stopped
_PORT_MIN_DWELL_H = 2.0  # a shorter stop is not a call
_PORT_MIN_STOP_FIXES = 2  # heard stopped at least this many times
_STOP_SPELL_GAP_H = 6.0  # silence longer than this between heard fixes ends a spell


# ---------------------------------------------------------------------------
# Schema (Phase A tables). All in freight_analytics.duckdb.
# ---------------------------------------------------------------------------

ETA_SCHEMA = """
CREATE TABLE IF NOT EXISTS eta_targets (
    target_id    VARCHAR PRIMARY KEY,
    target_type  VARCHAR,              -- 'chokepoint' | 'port'
    name         VARCHAR,
    lat          DOUBLE,
    lon          DOUBLE,
    reach_nm     DOUBLE,
    is_canal     BOOLEAN
);

CREATE TABLE IF NOT EXISTS eta_arrivals (
    mmsi              BIGINT,
    target_id         VARCHAR,
    arrival_ts        TIMESTAMP,        -- closest-approach time to the target point
    min_dist_nm       DOUBLE,
    segment           VARCHAR,
    laden             BOOLEAN,
    approach_start_ts TIMESTAMP,        -- first qualifying approach fix
    draught           DOUBLE,           -- reported at arrival; `laden` is re-read from it
    PRIMARY KEY (mmsi, target_id, arrival_ts)
);
ALTER TABLE eta_arrivals ADD COLUMN IF NOT EXISTS draught DOUBLE;

-- Where the miner stopped, per target, so a night only reads the fixes it has not seen.
CREATE TABLE IF NOT EXISTS eta_mine_state (
    target_id         VARCHAR PRIMARY KEY,
    rules             VARCHAR,          -- `_rules_id`: a change forces a full re-mine
    mined_through     TIMESTAMP,        -- every fix before this is in `state`
    history_rows      BIGINT,           -- snapshot rows before it, to notice rewritten history
    state             VARCHAR           -- `_ArrivalMiner.dump` (JSON)
);

CREATE TABLE IF NOT EXISTS eta_model_metrics (
    run_ts            TIMESTAMP,
    model             VARCHAR,
    lead_bucket       VARCHAR,
    target_type       VARCHAR,
    lead_basis        VARCHAR,            -- 'actual' | 'predicted' | 'all' (overall rows)
    n                 INTEGER,
    med_abs_err_h     DOUBLE,
    bias_h            DOUBLE,
    mape              DOUBLE,
    p90_abs_err_h     DOUBLE,
    interval_coverage DOUBLE,
    PRIMARY KEY (run_ts, model, lead_bucket, target_type, lead_basis)
);
"""

# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------


def _bbox_centroid(bbox: list[list[float]]) -> tuple[float, float]:
    (lat_min, lon_min), (lat_max, lon_max) = bbox[0], bbox[1]
    return (lat_min + lat_max) / 2.0, (lon_min + lon_max) / 2.0


def _bbox_half_diag_nm(bbox: list[list[float]]) -> float:
    (lat_min, lon_min), (lat_max, lon_max) = bbox[0], bbox[1]
    return haversine_nm(lat_min, lon_min, lat_max, lon_max) / 2.0


def _zone_to_bbox(z: tuple[tuple[float, float], tuple[float, float]]) -> list[list[float]]:
    (lat_min, lon_min), (lat_max, lon_max) = z
    return [[lat_min, lon_min], [lat_max, lon_max]]


def _slug(name: str) -> str:
    out = []
    for ch in name.lower():
        out.append(ch if ch.isalnum() else "_")
    s = "".join(out)
    while "__" in s:
        s = s.replace("__", "_")
    return s.strip("_")


# ---------------------------------------------------------------------------
# Target seeding (the only legal ETA destinations)
# ---------------------------------------------------------------------------


def _curated_port_points() -> list[dict]:
    """Curated point-terminals from the app's port reference data (``app/ports.py``).

    ``app.ports`` is pure data with no FastAPI or DB imports, so this is a plain
    import. It used to be a tolerant import of ``app.main`` with a four-terminal
    fallback, which would have shrunk the target set silently on any import error.
    """
    eur = EUR_TERMINALS
    lng = US_LNG_LOADING_TERMINALS
    eu_lng = LNG_EU_TERMINALS

    points: list[dict] = []
    for name, d in eur.items():
        points.append(
            {
                "target_id": f"port:{_slug(name)}",
                "target_type": "port",
                "name": name,
                "lat": float(d["lat"]),
                "lon": float(d["lon"]),
                "reach_nm": _PORT_REACH_NM,
                "is_canal": False,
            }
        )
    # European LNG regas terminals - the destinations the LNG-inbound card serves.
    # Seeding them as targets lets the live scorer attach a true ETA to each.
    for name, d in eu_lng.items():
        points.append(
            {
                "target_id": f"port:{_slug(name)}",
                "target_type": "port",
                "name": name,
                "lat": float(d["lat"]),
                "lon": float(d["lon"]),
                "reach_nm": _LNG_REACH_NM,
                "is_canal": False,
            }
        )
    for d in lng:
        points.append(
            {
                "target_id": f"port:{_slug(d['name'])}",
                "target_type": "port",
                "name": d["name"],
                "lat": float(d["lat"]),
                "lon": float(d["lon"]),
                "reach_nm": _LNG_REACH_NM,
                "is_canal": False,
            }
        )
    return points


# Fleet-observed port targets derived from AIS destination-string analysis.
# Each entry is (lat, lon, reach_nm). Coordinates are harbour entrance / anchorage
# centroids, not city centroids. Added in priority order (highest-count first) so
# the greedy de-dupe keeps the most-relevant target when two ports are within
# _TARGET_DEDUPE_NM of each other.
_LOCODE_PORT_TARGETS: dict[str, tuple[float, float, float]] = {
    # UK / Ireland
    "Fawley": (50.83, -1.34, 15.0),  # Esso refinery, Southampton Water
    "Tilbury": (51.46, 0.35, 15.0),  # Thames/London gateway
    "Liverpool": (53.45, -3.02, 15.0),  # Mersey
    "Dublin": (53.35, -6.22, 15.0),  # Dublin Bay
    # Scandinavia / Finland / Baltic
    "Gothenburg": (57.67, 11.95, 20.0),  # Swedish bulk/tanker port
    "Helsinki": (60.15, 25.00, 20.0),  # Vuosaari / Helsinki outer roads
    "Naantali": (60.47, 22.28, 15.0),  # Finnish oil terminal (Neste refinery)
    "Hamina": (60.57, 27.20, 15.0),  # Finnish bulk/LNG
    "Kaliningrad": (54.72, 20.56, 15.0),  # Russian Baltic enclave
    # Russia - Gulf of Finland (oil export terminals)
    "Primorsk": (60.37, 28.63, 15.0),  # Primorsk crude export (CPC pipeline)
    "Ust-Luga": (59.68, 28.37, 15.0),  # Ust-Luga oil/bulk
    "St. Petersburg": (59.93, 29.72, 25.0),  # Kronstadt outer roads / Neva bay
    # Black Sea - Romania / Bulgaria
    "Constanta": (44.17, 28.65, 15.0),  # Romanian crude/bulk
    "Bourgas": (42.49, 27.47, 15.0),  # Bulgarian Black Sea
    # Black Sea - Russia
    "Novorossiysk": (44.73, 37.80, 15.0),  # Novorossiysk/CPC crude export
    "Taman": (45.21, 36.70, 15.0),  # Taman/Kavkaz, Kerch Strait area
    # Turkey - Sea of Marmara
    "Izmit Bay": (40.77, 29.47, 25.0),  # Izmit/Dilovasi/Gemlik petrochemical cluster
    "Ambarli": (40.95, 28.70, 15.0),  # NW Istanbul container/bulk
    # Mediterranean
    "Valencia": (39.45, -0.32, 15.0),  # Spanish east coast
    # Levant / Israel
    "Ashdod": (31.82, 34.64, 15.0),  # Israeli crude/bulk terminal
    # Africa
    "Cape Town": (-33.91, 18.43, 20.0),  # Cape STS / waypoint / Milnerton refinery
    "Durban": (-29.87, 31.03, 15.0),  # South African bulk / Richards Bay-adjacent
    # Americas - US Gulf
    "Houston": (29.70, -94.97, 20.0),  # Houston ship channel / La Porte
    "Beaumont": (29.95, -93.92, 15.0),  # Sabine-Neches / Port Arthur
    # Americas - US East / West
    "New York": (40.65, -74.06, 25.0),  # NY/NJ harbour, Kill Van Kull area
    "Seattle/Tacoma": (47.35, -122.42, 20.0),  # Puget Sound
    "Norfolk": (36.95, -76.32, 20.0),  # Hampton Roads
}


def _locode_port_points() -> list[dict]:
    """Return fleet-observed port targets derived from AIS destination analysis."""
    return [
        {
            "target_id": f"port:{_slug(name)}",
            "target_type": "port",
            "name": name,
            "lat": lat,
            "lon": lon,
            "reach_nm": reach_nm,
            "is_canal": False,
        }
        for name, (lat, lon, reach_nm) in _LOCODE_PORT_TARGETS.items()
    ]


def build_targets() -> list[dict]:
    """Return the ETA target list (deterministic order).

    - All 9 chokepoints are kept unconditionally, anchored to their real transit
      GATE coordinate (not the basin-bbox centroid) with a uniform capture reach.
    - Ports (anchorage zones, then curated point terminals, then fleet-observed
      LOCODE ports) are de-duped among themselves within _TARGET_DEDUPE_NM;
      a port is never de-duped against a chokepoint.
    """
    chokepoints: list[dict] = []
    for cp, (lat, lon) in _CHOKEPOINT_GATES.items():
        chokepoints.append(
            {
                "target_id": f"cp:{cp}",
                "target_type": "chokepoint",
                "name": cp,
                "lat": lat,
                "lon": lon,
                "reach_nm": _CHOKEPOINT_CAPTURE_NM,
                "is_canal": cp in _CANALS,
            }
        )

    port_candidates: list[dict] = []
    for zname, z in ANCHORAGE_ZONES.items():
        bbox = _zone_to_bbox(z)
        lat, lon = _bbox_centroid(bbox)
        port_candidates.append(
            {
                "target_id": f"zone:{zname}",
                "target_type": "port",
                "name": zname,
                "lat": lat,
                "lon": lon,
                "reach_nm": round(_bbox_half_diag_nm(bbox), 2),
                "is_canal": False,
            }
        )
    port_candidates.extend(_curated_port_points())
    port_candidates.extend(_locode_port_points())

    # Greedy de-dupe among ports only.
    ports: list[dict] = []
    for c in port_candidates:
        clash = any(
            haversine_nm(c["lat"], c["lon"], k["lat"], k["lon"]) < _TARGET_DEDUPE_NM for k in ports
        )
        if not clash:
            ports.append(c)
        else:
            log.debug("port %s de-duped against a nearer existing port", c["target_id"])

    for p in ports:
        p["requires_stop"] = True
    return chokepoints + ports


def seed_targets(conn: duckdb.DuckDBPyConnection) -> int:
    """Create + (re)seed eta_targets. Idempotent (INSERT OR REPLACE)."""
    conn.execute(ETA_SCHEMA)
    targets = build_targets()
    for t in targets:
        conn.execute(
            "INSERT OR REPLACE INTO eta_targets "
            "(target_id, target_type, name, lat, lon, reach_nm, is_canal) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                t["target_id"],
                t["target_type"],
                t["name"],
                t["lat"],
                t["lon"],
                t["reach_nm"],
                t["is_canal"],
            ],
        )
    log.info("seeded %d eta_targets", len(targets))
    return len(targets)


# ---------------------------------------------------------------------------
# Arrival miner
# ---------------------------------------------------------------------------


def _laden_bool(draught: float | None, max_seen: float | None, segment: str | None) -> bool | None:
    """Map detect.laden_status' 'laden'/'ballast'/'unknown' to True/False/None.

    `max_seen` must be the vessel's GLOBAL max draught (its design-draught proxy),
    not a per-approach max - within one approach draught is ~constant, so a
    per-approach max would force every ratio to ~1 and label everything laden.
    """
    status = laden_status(draught, max_seen, segment)
    if status == "laden":
        return True
    if status == "ballast":
        return False
    return None


class _ArrivalMiner:
    """Streaming episode miner for one target, fed time-ordered chunks of fixes.

    Behaviourally identical to mining the whole history in one frame: per vessel,
    qualifying fixes (dist <= reach + margin) are split into episodes wherever
    consecutive ones are more than `_CALL_GAP_H` apart; an episode needs
    `_MIN_APPROACH_FIXES` fixes and a closest approach within `reach`; the arrival
    is the first closest fix. Only one open episode per vessel is carried between
    chunks (first ts, last ts, fix count, closest fix), so memory is bounded by
    the chunk, not by the length of history.

    A target with ``requires_stop`` (every port from `build_targets`) additionally needs
    a stopped spell inside `reach`, see `_PORT_MIN_DWELL_H`, and the arrival is the first
    fix of that spell. Only fixes that were actually heard count: the collector carries
    a silent vessel forward with an identical position, which would otherwise read as
    a vessel sitting still (`ais_snapshots`, backend/CLAUDE.md).
    """

    def __init__(self, target: dict, max_draught_by_mmsi: dict[int, float]) -> None:
        self.target = target
        self.reach = float(target["reach_nm"])
        self.qualify = self.reach + _REACH_MARGIN_NM
        self.max_draught = max_draught_by_mmsi
        self.requires_stop = bool(target.get("requires_stop"))
        self.gap = pd.Timedelta(hours=_CALL_GAP_H)
        self.min_dwell = pd.Timedelta(hours=_PORT_MIN_DWELL_H)
        self.spell_gap = pd.Timedelta(hours=_STOP_SPELL_GAP_H)
        self.last_pos: dict[int, tuple[float, float]] = {}
        self.open: dict[int, dict] = {}
        self.rows: list[dict] = []

    def _close(self, mmsi: int, ep: dict) -> None:
        if ep["n"] < _MIN_APPROACH_FIXES or ep["best_dist"] > self.reach:
            return
        call = ep["call"]
        if self.requires_stop and call is None:
            return
        arrival_ts, seg, draught = (
            (call["ts"], call["seg"], call["draught"])
            if self.requires_stop
            else (ep["best_ts"], ep["best_seg"], ep["best_draught"])
        )
        seg = str(seg) if seg is not None and pd.notna(seg) else None
        draught = float(draught) if draught is not None and pd.notna(draught) else None
        self.rows.append(
            {
                "mmsi": mmsi,
                "target_id": self.target["target_id"],
                "arrival_ts": arrival_ts.to_pydatetime(),
                "min_dist_nm": round(ep["best_dist"], 3),
                "segment": seg,
                "laden": _laden_bool(draught, self.max_draught.get(mmsi), seg),
                "approach_start_ts": ep["first_ts"].to_pydatetime(),
                "draught": draught,
            }
        )

    def _track_stop(self, ep: dict, t: pd.Timestamp, dist: float, sog: float, seg, dra) -> None:
        """Advance the stopped spell of an episode with one heard fix."""
        if ep["call"] is not None:
            return
        if not (dist <= self.reach and sog <= _PORT_STOP_SOG_KN):  # NaN speed is not stopped
            ep["spell"] = None
            return
        sp = ep["spell"]
        if sp is None or t - sp["last"] > self.spell_gap:
            sp = ep["spell"] = {"ts": t, "last": t, "n": 0, "seg": seg, "draught": dra}
        sp["last"] = t
        sp["n"] += 1
        if sp["n"] >= _PORT_MIN_STOP_FIXES and t - sp["ts"] >= self.min_dwell:
            ep["call"] = sp

    def feed(self, df: pd.DataFrame) -> None:
        """Consume one chunk (mmsi, snapshot_ts, dist_nm, lat, lon, sog, segment, draught).

        Chunks must arrive in time order, each strictly after the previous one.
        """
        near = df[df["dist_nm"] <= self.qualify]
        for mmsi, grp in near.groupby("mmsi", sort=False):
            mmsi = int(mmsi)
            grp = grp.sort_values("snapshot_ts")
            ts = grp["snapshot_ts"].to_numpy()
            dist = grp["dist_nm"].to_numpy()
            seg = grp["segment"].to_numpy()
            dra = grp["draught"].to_numpy()
            lat = grp["lat"].to_numpy(dtype=float)
            lon = grp["lon"].to_numpy(dtype=float)
            sog = grp["sog"].to_numpy(dtype=float, na_value=np.nan)
            ep = self.open.get(mmsi)
            for i in range(len(grp)):
                t = pd.Timestamp(ts[i])
                if ep is not None and t - ep["last_ts"] > self.gap:
                    self._close(mmsi, ep)
                    ep = None
                is_new = ep is None
                if is_new:
                    ep = {
                        "first_ts": t,
                        "last_ts": t,
                        "n": 1,
                        "best_dist": float(dist[i]),
                        "best_ts": t,
                        "best_seg": seg[i],
                        "best_draught": dra[i],
                        "spell": None,
                        "call": None,
                    }
                pos = (float(lat[i]), float(lon[i]))
                heard = self.last_pos.get(mmsi) != pos
                self.last_pos[mmsi] = pos
                if heard and self.requires_stop:
                    self._track_stop(ep, t, float(dist[i]), float(sog[i]), seg[i], dra[i])
                if is_new:
                    continue
                ep["last_ts"] = t
                ep["n"] += 1
                if dist[i] < ep["best_dist"]:  # strict: ties keep the first, as argmin does
                    ep["best_dist"] = float(dist[i])
                    ep["best_ts"] = t
                    ep["best_seg"] = seg[i]
                    ep["best_draught"] = dra[i]
            if ep is not None:
                self.open[mmsi] = ep

    def dump(self) -> str:
        """The open approaches and last positions as JSON: all `load` needs to carry on."""

        def ep_out(ep: dict) -> dict:
            out = {k: _plain(v) for k, v in ep.items() if k not in ("spell", "call")}
            for k in ("spell", "call"):
                out[k] = None if ep[k] is None else {a: _plain(b) for a, b in ep[k].items()}
            return out

        return json.dumps(
            {
                "open": {str(m): ep_out(ep) for m, ep in self.open.items()},
                "last_pos": {str(m): list(p) for m, p in self.last_pos.items()},
            }
        )

    def load(self, state: str) -> None:
        """Restore a `dump`."""

        def stamps(d: dict | None) -> dict | None:
            if d is None:
                return None
            return {
                k: pd.Timestamp(v) if k in ("first_ts", "last_ts", "best_ts", "ts", "last") else v
                for k, v in d.items()
            }

        raw = json.loads(state)
        self.open = {}
        for m, ep in raw["open"].items():
            ep = stamps(ep)
            ep["spell"], ep["call"] = stamps(ep["spell"]), stamps(ep["call"])
            self.open[int(m)] = ep
        self.last_pos = {int(m): (p[0], p[1]) for m, p in raw["last_pos"].items()}

    def finish(self) -> list[dict]:
        """Close every open episode and return rows ordered (mmsi, approach start)."""
        for mmsi, ep in self.open.items():
            self._close(mmsi, ep)
        self.open = {}
        return sorted(self.rows, key=lambda r: (r["mmsi"], r["approach_start_ts"]))


def _plain(v):
    """A JSON value for one field of the miner state (missing values become None)."""
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    if v is None or pd.isna(v):
        return None
    return v.item() if isinstance(v, np.generic) else v


class AisUnreadableError(RuntimeError):
    """The AIS store could not be read; nothing may be concluded from the empty answer."""


def read_ais(ais_query, sql: str, params: list | None = None) -> pd.DataFrame:
    """Run ``ais_query`` and refuse the column-less frame it returns when the store is locked.

    A query that ran and matched nothing still has its columns. The distinction did not matter
    while every night re-read all history; with a saved state, a failed read taken for "no
    ships" would be skipped for good.
    """
    df = ais_query(sql, params)
    if df is None or len(df.columns) == 0:
        raise AisUnreadableError("AIS store unreadable (locked or missing)")
    return df


def _ais_time_range(ais_query, since: datetime) -> tuple[datetime, datetime] | None:
    """(first, last) snapshot_ts at or after `since`, or None when there is none."""
    r = read_ais(
        ais_query,
        "SELECT min(snapshot_ts) AS lo, max(snapshot_ts) AS hi FROM ais_snapshots "
        "WHERE snapshot_ts >= ?",
        [since],
    )
    if r.empty or pd.isna(r["lo"].iloc[0]):
        return None
    lo = pd.Timestamp(r["lo"].iloc[0]).to_pydatetime()
    hi = pd.Timestamp(r["hi"].iloc[0]).to_pydatetime()
    return lo, hi


def _ring_chunk(ais_query, target: dict, lo: datetime, hi: datetime) -> pd.DataFrame | None:
    """Fixes in [lo, hi) within the target's qualifying ring, with exact `dist_nm`.

    The bbox and a haversine cut (with `_RING_SLACK_NM` of slack, so SQL and numpy
    rounding can never disagree about a fix on the boundary) run in DuckDB; the
    exact distance and the exact `<= qualify` test are then redone in numpy by
    the miner, which keeps the result identical to the unfiltered algorithm.
    """
    qualify = float(target["reach_nm"]) + _REACH_MARGIN_NM
    lat0, lon0 = float(target["lat"]), float(target["lon"])
    dlat = qualify / 60.0
    dlon = qualify / (60.0 * max(0.1, np.cos(np.radians(lat0))))
    df = read_ais(
        ais_query,
        "SELECT mmsi, snapshot_ts, lat, lon, sog, segment, draught FROM ("
        "  SELECT mmsi, snapshot_ts, lat, lon, sog, segment, draught, "
        "    2 * ? * asin(least(1.0, sqrt("
        "      pow(sin(radians(? - lat) / 2), 2) + cos(radians(lat)) * cos(radians(?)) "
        "      * pow(sin(radians(? - lon) / 2), 2)))) AS d "
        "  FROM ais_snapshots "
        "  WHERE snapshot_ts >= ? AND snapshot_ts < ? "
        "    AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?"
        ") WHERE d <= ? ORDER BY mmsi, snapshot_ts",
        [
            EARTH_RADIUS_NM,
            lat0,
            lat0,
            lon0,
            lo,
            hi,
            lat0 - dlat,
            lat0 + dlat,
            lon0 - dlon,
            lon0 + dlon,
            qualify + _RING_SLACK_NM,
        ],
    )
    if df.empty:
        return None
    df["snapshot_ts"] = pd.to_datetime(df["snapshot_ts"])
    df["dist_nm"] = haversine_nm_vec(df["lat"].to_numpy(), df["lon"].to_numpy(), lat0, lon0)
    return df


def _rules_id(target: dict) -> str:
    """Fingerprint of everything a target's arrivals depend on besides the fixes.

    Hashes the miner's own source and constants, so no edit to the rules can be forgotten:
    changing them costs one full re-mine, not a table mined under two sets of rules.
    """
    constants = (_REACH_MARGIN_NM, _CALL_GAP_H, _MIN_APPROACH_FIXES, _HISTORY_FLOOR)
    stops = (_PORT_STOP_SOG_KN, _PORT_MIN_DWELL_H, _PORT_MIN_STOP_FIXES, _STOP_SPELL_GAP_H)
    place = (target["lat"], target["lon"], target["reach_nm"], bool(target.get("requires_stop")))
    code = "".join(inspect.getsource(f) for f in (_ArrivalMiner, _ring_chunk, haversine_nm_vec))
    return hashlib.sha256(f"{constants}{stops}{place}{code}".encode()).hexdigest()[:16]


def _mine_target(
    ais_query,
    target: dict,
    max_draught: dict[int, float],
    lo: pd.Timestamp,
    cut: pd.Timestamp,
    end: pd.Timestamp,
    state: str | None,
) -> tuple[list[dict], str]:
    """Arrivals from the fixes in [lo, end], and the miner state as it stood at ``cut``.

    ``state`` continues an earlier run that stopped at ``lo``. Approaches still open at
    ``end`` are included as if they ended there; the next run replaces them.
    """
    miner = _ArrivalMiner(target, max_draught)
    if state is not None:
        miner.load(state)
    saved = None
    step = pd.Timedelta(days=_MINE_CHUNK_DAYS)
    while lo <= end:
        hi = lo + step
        chunk = _ring_chunk(ais_query, target, lo.to_pydatetime(), hi.to_pydatetime())
        if saved is None and hi >= cut:
            if chunk is not None:
                miner.feed(chunk[chunk["snapshot_ts"] < cut])
                chunk = chunk[chunk["snapshot_ts"] >= cut]
            saved = miner.dump()
        if chunk is not None:
            miner.feed(chunk)
        del chunk
        lo = hi
    return miner.finish(), saved if saved is not None else miner.dump()


_ARRIVAL_COLS = (
    "mmsi, target_id, arrival_ts, min_dist_nm, segment, laden, approach_start_ts, draught"
)


def _replace_arrivals(
    conn: duckdb.DuckDBPyConnection,
    target_id: str,
    rows: list[dict],
    resumed: tuple[pd.Timestamp, str] | None,
) -> None:
    """Swap in a target's newly mined rows.

    After a full mine that is every row. After a resumed one (``resumed`` = where the last
    run's state stood, and that state) it is the rows that were not final then: approaches
    open at that moment, and any that started later.
    """
    if resumed is None:
        conn.execute("DELETE FROM eta_arrivals WHERE target_id = ?", [target_id])
    else:
        since, state = resumed
        was_open = pd.DataFrame(
            [(int(m), pd.Timestamp(ep["first_ts"])) for m, ep in json.loads(state)["open"].items()],
            columns=["mmsi", "first_ts"],
        ).astype({"mmsi": "int64", "first_ts": "datetime64[us]"})
        conn.register("_was_open", was_open)
        try:
            conn.execute(
                "DELETE FROM eta_arrivals WHERE target_id = ? AND (approach_start_ts >= ? OR "
                "(mmsi, approach_start_ts) IN (SELECT (mmsi, first_ts) FROM _was_open))",
                [target_id, since.to_pydatetime()],
            )
        finally:
            conn.unregister("_was_open")
    if not rows:
        return
    frame = pd.DataFrame(rows).astype({"laden": "boolean", "segment": "string", "draught": float})
    conn.register("_mined", frame)
    try:
        conn.execute(
            f"INSERT OR REPLACE INTO eta_arrivals ({_ARRIVAL_COLS}) "
            f"SELECT {_ARRIVAL_COLS} FROM _mined"
        )
    finally:
        conn.unregister("_mined")


def _refresh_laden(
    conn: duckdb.DuckDBPyConnection, target_ids: list[str], max_draught: dict[int, float]
) -> int:
    """Re-read `laden` of stored arrivals against each vessel's present maximum draught.

    The maximum only becomes known as a vessel is seen deeper, so it can turn an arrival
    mined months ago from laden to ballast. Returns the number of rows changed.
    """
    df = conn.execute(
        "SELECT mmsi, target_id, arrival_ts, segment, draught, laden FROM eta_arrivals "
        "WHERE list_contains(?, target_id)",
        [target_ids],
    ).df()
    if df.empty:
        return 0
    old = df["laden"].astype("boolean")
    df["laden"] = pd.array(
        [
            _laden_bool(
                d if pd.notna(d) else None, max_draught.get(int(m)), s if pd.notna(s) else None
            )
            for d, m, s in zip(df["draught"], df["mmsi"], df["segment"], strict=True)
        ],
        dtype="boolean",
    )
    same = (df["laden"] == old).fillna(False) | (df["laden"].isna() & old.isna())
    changed = df.loc[~same.astype(bool), ["mmsi", "target_id", "arrival_ts", "laden"]]
    if changed.empty:
        return 0
    conn.register("_relabelled", changed)
    try:
        conn.execute(
            "UPDATE eta_arrivals SET laden = r.laden FROM _relabelled r "
            "WHERE eta_arrivals.mmsi = r.mmsi AND eta_arrivals.target_id = r.target_id "
            "AND eta_arrivals.arrival_ts = r.arrival_ts"
        )
    finally:
        conn.unregister("_relabelled")
    return len(changed)


def mine_arrivals(
    conn: duckdb.DuckDBPyConnection,
    ais_query,
    targets: list[dict] | None = None,
    history_since: datetime | None = None,
    full: bool = False,
) -> int:
    """Mine eta_arrivals for every target and persist them. Returns the rows mined now.

    `ais_query(sql, params) -> DataFrame` is injected so the caller controls the
    read path (read-only + lock-retry in production; a temp DB in tests).

    Each target resumes where its last run stopped (`eta_mine_state`): the miner's open
    approaches are saved as they stood at the last midnight, so a night reads one or two
    days instead of all history. The result is the same table a full mine gives
    (`tests/test_eta_mine_resume.py`). A lookback could not do this: ships laid up inside a
    ring keep one approach open for months (94 days at worst on 2026-12-16).

    A target is mined in full when it has no state, when its rules changed (`_rules_id`),
    when the history already read was rewritten (row count), with ``full``, or with
    ``history_since``, which also leaves no state behind.

    History is read in `_MINE_CHUNK_DAYS` slices per target, with the ring cut pushed into
    SQL, so a full mine is bounded by the slice too (see backend/CLAUDE.md).
    """
    conn.execute(ETA_SCHEMA)
    if targets is None:
        targets = build_targets()
    since = history_since or _HISTORY_FLOOR

    # Vessel design-draught proxy = global max draught across ALL history. Used
    # for laden/ballast at arrival (a per-approach max would read everything laden).
    md = read_ais(
        ais_query,
        "SELECT mmsi, max(draught) AS m FROM ais_snapshots "
        "WHERE draught IS NOT NULL AND draught > 0 GROUP BY mmsi",
    )
    max_draught_by_mmsi = {int(r.mmsi): float(r.m) for r in md.itertuples()}

    target_ids = [t["target_id"] for t in targets]
    span = _ais_time_range(ais_query, since)
    if span is None:
        conn.execute("DELETE FROM eta_arrivals WHERE list_contains(?, target_id)", [target_ids])
        conn.execute("DELETE FROM eta_mine_state WHERE list_contains(?, target_id)", [target_ids])
        return 0
    start, end = pd.Timestamp(span[0]), pd.Timestamp(span[1])
    cut = end.normalize()  # the collector only appends, so the days before are complete

    rows_before: dict[pd.Timestamp, int] = {}

    def history_rows(ts: pd.Timestamp) -> int:
        if ts not in rows_before:
            n = read_ais(
                ais_query,
                "SELECT count(*) AS n FROM ais_snapshots WHERE snapshot_ts >= ? AND snapshot_ts < ?",
                [since, ts.to_pydatetime()],
            )
            rows_before[ts] = int(n["n"].iloc[0])
        return rows_before[ts]

    states = {
        r[0]: r[1:]
        for r in conn.execute(
            "SELECT target_id, rules, mined_through, history_rows, state FROM eta_mine_state"
        ).fetchall()
    }
    total = resumed_n = 0
    for t in targets:
        tid, rules = t["target_id"], _rules_id(t)
        resumed = None
        if tid in states and not full and history_since is None:
            old_rules, through, n_rows, state = states[tid]
            through = pd.Timestamp(through)
            if old_rules == rules and through <= cut and history_rows(through) == n_rows:
                resumed = (through, state)
            else:
                log.warning("target %s: rules or history changed, mining it in full", tid)
        rows, saved = _mine_target(
            ais_query,
            t,
            max_draught_by_mmsi,
            resumed[0] if resumed else start,
            cut,
            end,
            resumed[1] if resumed else None,
        )
        # One transaction: a stage that fails is skipped and the scratch DB still promoted,
        # so rows and the state that vouches for them must never part.
        conn.execute("BEGIN")
        try:
            _replace_arrivals(conn, tid, rows, resumed)
            if history_since is None:
                conn.execute(
                    "INSERT OR REPLACE INTO eta_mine_state VALUES (?, ?, ?, ?, ?)",
                    [tid, rules, cut.to_pydatetime(), history_rows(cut), saved],
                )
            else:
                conn.execute("DELETE FROM eta_mine_state WHERE target_id = ?", [tid])
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        total += len(rows)
        resumed_n += resumed is not None
        if rows:
            log.info("target %s: %d arrivals%s", tid, len(rows), " (resumed)" if resumed else "")
    relabelled = _refresh_laden(conn, target_ids, max_draught_by_mmsi)
    log.info(
        "mined %d targets in full, resumed %d; laden flag changed on %d stored arrivals",
        len(targets) - resumed_n,
        resumed_n,
        relabelled,
    )
    # Coverage transparency: a target with 0 arrivals is almost always a region the
    # AIS collector does not yet feed (e.g. Hormuz, Bab-el-Mandeb, the Arabian Gulf
    # and most Asia-Pacific boxes are not in the current free-tier subscription).
    # These stay seeded as legal targets and populate as collector coverage grows.
    empty = [t["target_id"] for t in targets if t["target_id"] not in _seen_target_ids(conn)]
    if empty:
        log.warning(
            "%d/%d targets have 0 arrivals (likely no collector coverage): %s",
            len(empty),
            len(targets),
            ", ".join(empty),
        )
    log.info(
        "mined %d eta_arrivals across %d targets (%d targets with data)",
        total,
        len(targets),
        len(targets) - len(empty),
    )
    return total


def _seen_target_ids(conn: duckdb.DuckDBPyConnection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT DISTINCT target_id FROM eta_arrivals").fetchall()}


# ---------------------------------------------------------------------------
# Cross-check vs the independently-detected transit_events
# ---------------------------------------------------------------------------

# Mined chokepoint arrivals and transit_events are two independent views of the
# same physical events; their per-chokepoint distinct-vessel counts should agree
# to within this relative tolerance. A larger gap flags a gate mis-placement or a
# detection regression worth investigating (logged, non-fatal).
_CROSS_CHECK_TOL = 0.5


def cross_check_chokepoints(conn: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Compare mined chokepoint arrivals to transit_events by distinct-vessel count.

    Returns a per-chokepoint frame (eta_vessels, transit_vessels, rel_diff) and
    logs a warning for any chokepoint whose counts diverge beyond the tolerance.
    """
    try:
        df = conn.execute(
            "WITH e AS ("
            "  SELECT replace(target_id, 'cp:', '') AS cp, count(DISTINCT mmsi) AS eta_vessels "
            "  FROM eta_arrivals WHERE target_id LIKE 'cp:%' GROUP BY 1"
            "), t AS ("
            "  SELECT chokepoint AS cp, count(DISTINCT mmsi) AS transit_vessels "
            "  FROM transit_events GROUP BY 1"
            ") SELECT coalesce(e.cp, t.cp) AS cp, "
            "         coalesce(eta_vessels, 0) AS eta_vessels, "
            "         coalesce(transit_vessels, 0) AS transit_vessels "
            "FROM e FULL OUTER JOIN t ON e.cp = t.cp ORDER BY 1"
        ).df()
    except duckdb.CatalogException:
        log.info("cross-check skipped: transit_events not present")
        return pd.DataFrame()
    if df.empty:
        return df

    denom = df[["eta_vessels", "transit_vessels"]].max(axis=1).clip(lower=1)
    df["rel_diff"] = (df["eta_vessels"] - df["transit_vessels"]).abs() / denom
    for r in df.itertuples():
        level = log.warning if r.rel_diff > _CROSS_CHECK_TOL else log.info
        level(
            "cross-check %s: eta=%d transit=%d rel_diff=%.0f%%",
            r.cp,
            r.eta_vessels,
            r.transit_vessels,
            r.rel_diff * 100,
        )
    return df


# ---------------------------------------------------------------------------
# Orchestration: standalone + build.py hook
# ---------------------------------------------------------------------------


def run_in_conn(
    conn: duckdb.DuckDBPyConnection, ais_query, history_since=None, full: bool = False
) -> None:
    """Seed targets + mine arrivals into an already-open analytics connection.

    Called by build.py against the scratch DB so labels share the atomic swap.
    """
    seed_targets(conn)
    mine_arrivals(conn, ais_query, history_since=history_since, full=full)
    cross_check_chokepoints(conn)


def _default_ais_query(sql: str, params: list | None = None) -> pd.DataFrame:
    """Read-only AIS query with lock-retry (mirrors build.py for standalone use)."""
    import time

    if not AIS_DB.exists():
        return pd.DataFrame()
    for attempt in range(200):
        try:
            c = duckdb.connect(str(AIS_DB), read_only=True)
            try:
                return c.execute(sql, params or []).df()
            finally:
                c.close()
        except duckdb.CatalogException:
            return pd.DataFrame()
        except duckdb.IOException:
            if attempt == 199:
                return pd.DataFrame()
            time.sleep(0.3)
    return pd.DataFrame()


def run(full: bool = False) -> None:
    """Standalone entry point: write directly to the live analytics DB."""
    ANALYTICS_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(ANALYTICS_DB))
    try:
        run_in_conn(conn, _default_ais_query, full=full)
    finally:
        conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Mine ETA ground-truth arrivals")
    parser.add_argument("--full-remine", action="store_true", help="Ignore the saved miner state")
    run(full=parser.parse_args().full_remine)
