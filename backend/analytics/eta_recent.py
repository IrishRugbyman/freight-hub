"""The ETAs the site shows for ports under two days out, and the 80% ranges of ports and straits.

`eta_ml` learns from every hour of every approach. This model learns only from moments like the
ones an ETA is issued at: the ship is under way, closing on the target, and arrives before the
call would expire. It is small, reads the last `WINDOW_DAYS` days and is refitted every night, so
it follows a change of ship feed within weeks.

It learns ``log(actual / naive)``, naive being great-circle distance / current speed, from how the
ship behaved over the last 24 h, where it is, where it goes, and how far the port its crew reports
is from the target. That last one tells a ship that stops inside a strait from one that sails
through.

* **Ports, lead under `VAGUE_FROM_H`**: time and range come from the model.
* **Straits**: the time stays distance / speed, which has the lower typical error. The range comes
  from the model, stretched to contain that time.
* **From two days on, or without a usable model**: the row is left as `eta_gate` made it.

Ranges are widened by one factor per kind of target, measured on the newest voyages with a model
that never saw them (split conformal, in log space).

**The locked test of 2027-02-08** (`docs/eta/PREREG-gate.md`) judges what `eta_gate` serves. So
the nightly ledger call keeps the gate's numbers, and this model's go beside them as ``recent_*``.
Evidence and figures: `docs/CHANGELOG.md`, 2026-12-30 and 2026-12-31.

    python -m analytics.eta_recent            # refit (nightly, after the derived stages)
    python -m analytics.eta_recent --dry-run  # fit and report, write nothing
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from analytics.destination_resolver import resolve
from analytics.eta_gate import VAGUE_FROM_H
from analytics.eta_labels import (
    _CALL_GAP_H,
    _PORT_MIN_DWELL_H,
    _PORT_REACH_NM,
    _PORT_STOP_SOG_KN,
    _REACH_MARGIN_NM,
    _STOP_SPELL_GAP_H,
    ANALYTICS_DB,
    _default_ais_query,
)
from analytics.eta_ledger import EXPIRY_MIN_GRACE_H
from quant_lib.freight.geo import haversine_nm_vec

log = logging.getLogger(__name__)

MODEL_FILE = Path(__file__).resolve().parent / "models" / "eta_recent.json"

#: Arrivals used for a fit, counted back from the newest.
WINDOW_DAYS = 60
#: Days of approaches to the ports crews report, which `eta_samples` does not hold.
REPORTED_DAYS = 30
#: A model older than this is not used: the nightly refit has been failing.
MAX_AGE = timedelta(days=7)
#: Share of voyages, the newest, that calibrates the ranges and checks the model.
HOLDOUT = 0.2
#: Fewer training rows than this for a kind of target, and nothing is written.
MIN_ROWS = 2000

ROUNDS = 350
PARAMS = {
    "objective": "quantile",
    "learning_rate": 0.05,
    "num_leaves": 31,
    "min_child_samples": 80,
    "feature_fraction": 0.7,
    "bagging_fraction": 0.7,
    "bagging_freq": 1,
    "num_threads": 4,
    "verbosity": -1,
}
Q_LOW, Q_MID, Q_HIGH = 0.10, 0.50, 0.90
COVERAGE = Q_HIGH - Q_LOW
#: The time averages this many fits, each on other random parts of the data.
MID_SEEDS = (0, 1, 2, 3)

FEATURES = [
    "log_naive",
    "speed_kn",
    "length_m",
    "draught",
    "segment",
    "bearing",
    "closing_3h",
    "closing_6h",
    "closing_12h",
    "mean_24h",
    "mean_6h",
    "max_24h",
    "sd_6h",
    "since_stop_h",
    "stopped_hours",
    "heard_hours",
    "lat",
    "lon",
    "target_lat",
    "target_lon",
    "crew_port_nm",
]

#: A ship closing at less than this share of its own speed is not on its way to the target.
MIN_CLOSING = 0.2
#: Shorter leads than this (5 min) are arrivals already under way.
_MIN_ACTUAL_H = 1 / 12
_FLOOR_H = 0.05
_CHUNK_DAYS = 4
#: Longest distance / speed learned from for a reported port.
_REPORTED_LEAD_H = 72
#: A destination text heard for fewer ship-hours than this is not looked up.
_MIN_TEXT_HOURS = 6
_HISTORY = timedelta(hours=25)

#: What `observations` needs: one row per ETA to estimate.
_OBS_COLS = ["obs_id", "mmsi", "t", "target_lat", "target_lon", "gc", "naive"]


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------

# One position per ship and clock hour, the last received. `pos_ts` is null before 2026-11-02.
_TRACK_SQL = """
SELECT mmsi, date_trunc('hour', coalesce(pos_ts, snapshot_ts)) AS h,
       arg_max(lat, snapshot_ts) AS lat, arg_max(lon, snapshot_ts) AS lon,
       arg_max(sog, snapshot_ts) AS sog, max(coalesce(pos_ts, snapshot_ts)) AS ts,
       arg_max(draught, snapshot_ts) AS draught, any_value(length_m) AS length_m,
       any_value(segment) AS segment, arg_max(destination, snapshot_ts) AS destination
FROM ais_snapshots
WHERE snapshot_ts >= ? AND snapshot_ts < ? AND coalesce(pos_ts, snapshot_ts) >= ?
  AND (? OR mmsi IN (SELECT UNNEST(?::BIGINT[])))
GROUP BY 1, 2
"""

# Uses the clock hours before the one the ETA is made in, so nothing after it can leak in.
_BEHAVIOUR_SQL = """
WITH o AS (SELECT *, date_trunc('hour', t) - INTERVAL 1 HOUR AS h0 FROM obs),
j AS (
    SELECT o.obs_id, o.t, o.h0, o.gc, h.*,
           2 * 3440.065 * asin(least(1, sqrt(
               pow(sin(radians(o.target_lat - h.lat) / 2), 2)
               + cos(radians(h.lat)) * cos(radians(o.target_lat))
               * pow(sin(radians(o.target_lon - h.lon) / 2), 2)))) AS gc_then
    FROM o JOIN tracks h ON h.mmsi = o.mmsi AND h.h BETWEEN o.h0 - INTERVAL 23 HOUR AND o.h0
)
SELECT obs_id,
       arg_max(lat, ts) AS lat, arg_max(lon, ts) AS lon,
       arg_max(destination, ts) AS destination, arg_max(draught, ts) AS draught,
       arg_max(length_m, ts) AS length_m, arg_max(segment, ts) AS segment,
       count(*) AS heard_hours,
       avg(sog) AS mean_24h_kn, max(sog) AS max_24h_kn,
       avg(sog) FILTER (h >= h0 - INTERVAL 5 HOUR) AS mean_6h_kn,
       stddev_pop(sog) FILTER (h >= h0 - INTERVAL 5 HOUR) AS sd_6h,
       date_diff('minute', max(ts) FILTER (sog < 1), any_value(t)) / 60.0 AS since_stop_h,
       count(*) FILTER (sog < 1) AS stopped_hours,
       max(gc_then - gc) FILTER (h = h0 - INTERVAL 2 HOUR) / 3 AS closing_3h_kn,
       max(gc_then - gc) FILTER (h = h0 - INTERVAL 5 HOUR) / 6 AS closing_6h_kn,
       max(gc_then - gc) FILTER (h = h0 - INTERVAL 11 HOUR) / 12 AS closing_12h_kn
FROM j GROUP BY obs_id
"""


def _bearing(lat1, lon1, lat2, lon2) -> np.ndarray:
    """Initial bearing in degrees, from the first point to the second."""
    a, b, x, y = (np.radians(np.asarray(v, dtype=float)) for v in (lat1, lon1, lat2, lon2))
    d = y - b
    return (
        np.degrees(
            np.arctan2(
                np.sin(d) * np.cos(x), np.cos(a) * np.sin(x) - np.sin(a) * np.cos(x) * np.cos(d)
            )
        )
        % 360.0
    )


def _tracks(ais_query: Callable, since: datetime, until: datetime, mmsis: list[int] | None = None):
    """Hourly positions of these ships, of every ship without ``mmsis``."""
    everyone = mmsis is None
    return ais_query(_TRACK_SQL, [since, until, since - timedelta(hours=1), everyone, mmsis or []])


def _behaviour(obs: pd.DataFrame, tracks: pd.DataFrame) -> pd.DataFrame:
    """How each ship moved over the 24 clock hours before its ETA. Ships not heard then drop out."""
    con = duckdb.connect()
    try:
        con.execute("SET threads = 2")
        con.register("obs", obs[_OBS_COLS])
        con.register("tracks", tracks)
        return con.execute(_BEHAVIOUR_SQL).df()
    finally:
        con.close()


def _features(rows: pd.DataFrame, ports: dict[str, tuple[float, float] | None]) -> pd.DataFrame:
    """The model's inputs from an observation joined to its behaviour. Speeds are relative."""
    f = rows
    at = [ports.get(d) if isinstance(d, str) else None for d in f["destination"]]
    plat = np.array([p[0] if p else np.nan for p in at], dtype=float)
    plon = np.array([p[1] if p else np.nan for p in at], dtype=float)
    speed = f["gc"] / f["naive"]
    return f.assign(
        log_naive=np.log(f["naive"]),
        speed_kn=speed,
        bearing=_bearing(f["lat"], f["lon"], f["target_lat"], f["target_lon"]),
        closing_3h=f["closing_3h_kn"] / speed,
        closing_6h=f["closing_6h_kn"] / speed,
        closing_12h=f["closing_12h_kn"] / speed,
        mean_24h=f["mean_24h_kn"] / speed,
        mean_6h=f["mean_6h_kn"] / speed,
        max_24h=f["max_24h_kn"] / speed,
        crew_port_nm=haversine_nm_vec(
            plat, plon, f["target_lat"].to_numpy(float), f["target_lon"].to_numpy(float)
        ),
        segment=f["segment"].astype("category"),
    )


def _x(rows: pd.DataFrame) -> pd.DataFrame:
    """The feature columns as LightGBM takes them."""
    x = rows[FEATURES].copy()
    for c in FEATURES:
        if c != "segment":
            x[c] = pd.to_numeric(x[c], errors="coerce").astype(float)
    return x


def _port_of(text: str, lat: float, lon: float) -> tuple[float, float] | None:
    p = resolve(text, lat, lon)
    return (p.lat, p.lon) if p is not None else None


# ---------------------------------------------------------------------------
# Fitting
# ---------------------------------------------------------------------------


def training_rows(conn, ais_query: Callable, until: datetime | None = None) -> pd.DataFrame:
    """Past approaches at moments like the ones ETAs are issued at, with features and truth.

    ``until`` leaves out every arrival from that moment on.
    """
    newest = conn.execute(
        "SELECT max(arrival_ts) FROM eta_samples WHERE arrival_ts < ?", [until or datetime.max]
    ).fetchone()[0]
    if newest is None:
        return pd.DataFrame()
    obs = conn.execute(
        "SELECT row_number() OVER () AS obs_id, mmsi, target_id, target_type, arrival_ts, "
        "       obs_ts AS t, remaining_h AS actual, gc_dist_nm AS gc, "
        "       gc_dist_nm / s.sog AS naive, g.lat AS target_lat, g.lon AS target_lon "
        "FROM eta_samples s JOIN eta_targets g USING (target_id, target_type) "
        "WHERE arrival_ts > ? AND arrival_ts <= ? AND s.sog >= 1 AND hour(obs_ts) % 4 = 0 "
        "  AND gc_dist_nm > 0 AND remaining_h > ? "
        # A call expires if the ship has not arrived by then, so no scored call is later.
        "  AND remaining_h <= gc_dist_nm / s.sog + greatest(gc_dist_nm / s.sog, ?)",
        [newest - timedelta(days=WINDOW_DAYS), newest, _MIN_ACTUAL_H, EXPIRY_MIN_GRACE_H],
    ).df()
    if obs.empty:
        return obs
    parts, tail = [], None
    start = obs["t"].min().floor("D") - pd.Timedelta(days=1)
    for a in pd.date_range(start, obs["t"].max(), freq=f"{_CHUNK_DAYS}D"):
        b = a + pd.Timedelta(days=_CHUNK_DAYS)
        chunk = obs[(obs["t"] >= a) & (obs["t"] < b)]
        # The ships of the next chunk need this one's last day too.
        ahead = obs[(obs["t"] >= a) & (obs["t"] < b + pd.Timedelta(days=1))]
        ships = sorted({int(m) for m in ahead["mmsi"]})
        if not ships:
            tail = None
            continue
        got = _tracks(ais_query, a.to_pydatetime(), b.to_pydatetime(), ships)
        tracks = got if tail is None else pd.concat([tail, got], ignore_index=True)
        # A position received before midnight can be stored after it: one row per ship and hour.
        tracks = tracks.sort_values("ts").drop_duplicates(["mmsi", "h"], keep="last")
        if not chunk.empty and not tracks.empty:
            parts.append(_behaviour(chunk, tracks))
        tail = tracks[tracks["h"] >= b - _HISTORY]
    if not parts:
        return pd.DataFrame()
    return _under_way(obs.merge(pd.concat(parts, ignore_index=True), on="obs_id"))


_NM = """2 * 3440.065 * asin(least(1, sqrt(
    pow(sin(radians({b}.lat - {a}.lat) / 2), 2)
    + cos(radians({a}.lat)) * cos(radians({b}.lat)) * pow(sin(radians({b}.lon - {a}.lon) / 2), 2))))"""

# Arrivals by the rule of `eta_labels._ArrivalMiner`, on hourly positions: per ship and port it
# reported at some point, the first stop of `_PORT_MIN_DWELL_H` within reach on each visit.
_REPORTED_SQL = f"""
WITH pair AS (
    SELECT DISTINCT t.mmsi, p.lat, p.lon FROM tracks t JOIN ports p USING (destination)
), near AS (
    SELECT t.mmsi, p.lat AS plat, p.lon AS plon, t.ts, t.sog, {_NM.format(a="t", b="p")} AS nm
    FROM tracks t JOIN pair p USING (mmsi) WHERE abs(t.lat - p.lat) < 0.5
), visit AS (
    SELECT *, sum(CASE WHEN fresh THEN 1 ELSE 0 END) OVER w AS visit FROM (
        SELECT *, coalesce(ts - lag(ts) OVER w > INTERVAL {_CALL_GAP_H:.0f} HOUR, true) AS fresh
        FROM near WHERE nm <= {_PORT_REACH_NM + _REACH_MARGIN_NM}
        WINDOW w AS (PARTITION BY mmsi, plat, plon ORDER BY ts))
    WINDOW w AS (PARTITION BY mmsi, plat, plon ORDER BY ts)
), spell AS (
    -- A fix that is moving or out of reach, or a silence, ends a stop.
    -- With one position an hour the ship stopped somewhere between the last two: take the middle.
    SELECT *, ts - to_minutes(least(coalesce(date_diff('minute', prev, ts), 60), 60) // 2) AS since,
           sum(CASE WHEN still AND was AND NOT late THEN 0 ELSE 1 END) OVER w AS spell FROM (
        SELECT *, lag(still) OVER w AS was, lag(ts) OVER w AS prev,
               ts - lag(ts) OVER w > INTERVAL {_STOP_SPELL_GAP_H:.0f} HOUR AS late
        FROM (SELECT *, coalesce(nm <= {_PORT_REACH_NM} AND sog <= {_PORT_STOP_SOG_KN}, false)
                     AS still FROM visit)
        WINDOW w AS (PARTITION BY mmsi, plat, plon, visit ORDER BY ts))
    WINDOW w AS (PARTITION BY mmsi, plat, plon, visit ORDER BY ts)
), stop AS (
    SELECT mmsi, plat, plon, visit, min(since) AS arrival_ts FROM spell WHERE still
    GROUP BY mmsi, plat, plon, visit, spell
    HAVING max(ts) - min(ts) >= INTERVAL {_PORT_MIN_DWELL_H:.0f} HOUR
), arrival AS (
    SELECT mmsi, plat, plon, visit, min(arrival_ts) AS arrival_ts FROM stop GROUP BY ALL
), o AS (
    SELECT t.mmsi, t.ts AS t, t.sog, p.lat AS target_lat, p.lon AS target_lon,
           {_NM.format(a="t", b="p")} AS gc
    FROM tracks t JOIN ports p USING (destination) WHERE hour(t.h) % 4 = 0 AND t.sog >= 1
)
SELECT o.mmsi, a.arrival_ts, o.t, o.target_lat, o.target_lon, o.gc, o.gc / o.sog AS naive,
       date_diff('second', o.t, a.arrival_ts) / 3600.0 AS actual,
       'reported:' || o.target_lat || ',' || o.target_lon AS target_id,
       'destination' AS target_type
FROM o ASOF JOIN arrival a
  ON o.mmsi = a.mmsi AND o.target_lat = a.plat AND o.target_lon = a.plon AND o.t < a.arrival_ts
WHERE o.gc > 0 AND actual > {_MIN_ACTUAL_H} AND naive < {_REPORTED_LEAD_H}
  AND actual <= naive + greatest(naive, {EXPIRY_MIN_GRACE_H})
"""


def reported_rows(ais_query: Callable, until: datetime) -> pd.DataFrame:
    """Past approaches to the port the crew was reporting, wherever it is, as `training_rows` has.

    A quarter of the port ETAs on the site are for such ports. `eta_samples` holds only the 45
    ports of `eta_targets`, so these come straight from the ships' hourly positions.
    """
    con = duckdb.connect()
    try:
        con.execute("SET threads = 2; SET memory_limit = '1500MB'")
        start = until - timedelta(days=REPORTED_DAYS)
        while start < until:
            end = min(start + timedelta(days=_CHUNK_DAYS), until)
            got = _tracks(ais_query, start, end)
            if got is not None and not got.empty:
                con.register("got", got)
                new = con.execute("SELECT count(*) FROM duckdb_tables()").fetchone()[0] == 0
                con.execute(
                    "CREATE TABLE raw AS FROM got" if new else "INSERT INTO raw BY NAME FROM got"
                )
                con.unregister("got")
            start = end
        if not con.execute("SELECT count(*) FROM duckdb_tables()").fetchone()[0]:
            return pd.DataFrame()
        # A position received before midnight can be stored after it: one row per ship and hour.
        con.execute(
            "CREATE TABLE tracks AS FROM raw "
            "QUALIFY row_number() OVER (PARTITION BY mmsi, h ORDER BY ts DESC) = 1; DROP TABLE raw"
        )
        texts = con.execute(
            "SELECT destination, median(lat) AS lat, median(lon) AS lon FROM tracks "
            "WHERE destination IS NOT NULL GROUP BY 1 HAVING count(*) >= ?",
            [_MIN_TEXT_HOURS],
        ).df()
        found = [(r.destination, _port_of(r.destination, r.lat, r.lon)) for r in texts.itertuples()]
        ports = pd.DataFrame(
            [(d, *p) for d, p in found if p is not None], columns=["destination", "lat", "lon"]
        )
        if ports.empty:
            return pd.DataFrame()
        con.register("ports", ports)
        obs = con.execute(_REPORTED_SQL).df()
        if obs.empty:
            return obs
        obs["obs_id"] = np.arange(len(obs))
        con.register("obs", obs[_OBS_COLS])
        return _under_way(obs.merge(con.execute(_BEHAVIOUR_SQL).df(), on="obs_id"))
    finally:
        con.close()


def _under_way(rows: pd.DataFrame) -> pd.DataFrame:
    """Only the moments when the ship was closing on the target, or was not heard 3 h before."""
    closing = rows["closing_3h_kn"] / (rows["gc"] / rows["naive"])
    return rows[closing.isna() | (closing > MIN_CLOSING)].reset_index(drop=True)


def crew_ports(rows: pd.DataFrame, min_rows: int = 4) -> dict[str, tuple[float, float] | None]:
    """The port each destination text means, None where it means none. Rare texts are left out."""
    g = rows.dropna(subset=["destination"]).groupby("destination")
    where = g.agg(n=("lat", "size"), lat=("lat", "median"), lon=("lon", "median"))
    return {
        str(r.Index): _port_of(str(r.Index), r.lat, r.lon)
        for r in where[where["n"] >= min_rows].itertuples()
    }


def _fit(x: pd.DataFrame, y: np.ndarray, alpha: float, seed: int = 0):
    import lightgbm as lgb

    params = {**PARAMS, "alpha": alpha, "seed": seed}
    return lgb.train(params, lgb.Dataset(x, y), num_boost_round=ROUNDS)


def widening(y: np.ndarray, low: np.ndarray, high: np.ndarray, coverage: float = COVERAGE) -> float:
    """What to add on both sides of [low, high] so that it holds ``coverage`` of ``y``.

    Split conformal: the finite-sample quantile of how far each truth falls outside. Negative
    when the range is already too wide.
    """
    miss = np.maximum(low - y, y - high)
    level = min(1.0, np.ceil((len(miss) + 1) * coverage) / len(miss))
    return float(np.quantile(miss, level, method="higher"))


def fit(rows: pd.DataFrame, now: datetime) -> dict:
    """The model as plain JSON values, with what it scored on the voyages held out.

    Raises `ValueError` when there is too little to learn from.
    """
    ports = crew_ports(rows)
    d = _features(rows, ports)
    d["y"] = np.log(d["actual"].clip(lower=_FLOOR_H) / d["naive"])
    model = {"trained_at": now.isoformat(), "ports": ports, "kinds": {}}
    for kind, g in (
        ("port", d[d.target_type != "chokepoint"]),
        ("strait", d[d.target_type == "chokepoint"]),
    ):
        voyages = g.drop_duplicates(["mmsi", "target_id", "arrival_ts"])
        cut = voyages["arrival_ts"].quantile(1 - HOLDOUT)
        old, new = g[g["arrival_ts"] < cut], g[g["arrival_ts"] >= cut]
        if len(old) < MIN_ROWS or len(new) < MIN_ROWS // 10:
            raise ValueError(f"too few rows to fit {kind}: {len(old)} and {len(new)} held out")
        x_old, x_new, y_new = _x(old), _x(new), new["y"].to_numpy()
        low, high = (_fit(x_old, old["y"], q).predict(x_new) for q in (Q_LOW, Q_HIGH))
        extra = widening(y_new, low, high)
        naive, actual = new["naive"].to_numpy(), new["actual"].to_numpy()
        report = {
            "rows": len(g),
            "held_out": len(new),
            "naive_med_h": float(np.median(np.abs(naive - actual))),
            "range_held_raw": float(np.mean((y_new >= low) & (y_new <= high))),
        }
        x, heads = _x(g), {}
        if kind == "port":
            mid = np.mean(
                [_fit(x_old, old["y"], Q_MID, s).predict(x_new) for s in MID_SEEDS[:2]], 0
            )
            report["med_h"] = float(np.median(np.abs(naive * np.exp(mid) - actual)))
            heads["mid"] = [_fit(x, g["y"], Q_MID, s).model_to_string() for s in MID_SEEDS]
        heads["low"] = [_fit(x, g["y"], Q_LOW).model_to_string()]
        heads["high"] = [_fit(x, g["y"], Q_HIGH).model_to_string()]
        model["kinds"][kind] = {"heads": heads, "widen": extra, "report": report}
        log.info("eta recent: %s %s, ranges widened by %.3f", kind, report, extra)
    return model


def good_enough(model: dict) -> bool:
    """Whether the ports' time beat distance / speed on the held-out voyages."""
    r = model["kinds"]["port"]["report"]
    return r["med_h"] < r["naive_med_h"]


def save(model: dict, path: Path = MODEL_FILE) -> None:
    """Write in one step, so a reader never sees half a model."""
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(model))
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Serving
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _boosters(path: Path, _mtime: float) -> dict:
    import lightgbm as lgb

    model = json.loads(path.read_text())
    for k in model["kinds"].values():
        k["heads"] = {h: [lgb.Booster(model_str=s) for s in v] for h, v in k["heads"].items()}
    return model


def load(now: datetime, path: Path = MODEL_FILE) -> dict | None:
    """The fitted model, None if there is none or it is older than `MAX_AGE`."""
    if not path.exists():
        return None
    model = _boosters(path, path.stat().st_mtime)
    if now - datetime.fromisoformat(model["trained_at"]) > MAX_AGE:
        log.warning("eta recent: model of %s is too old, not used", model["trained_at"])
        return None
    return model


def predict(model: dict, rows: pd.DataFrame) -> pd.DataFrame:
    """Hours to arrival (p50 for ports only, low, high) for rows of `_behaviour`, by their index."""
    ports = dict(model["ports"])
    for r in rows.drop_duplicates("destination").itertuples():
        if isinstance(r.destination, str) and r.destination not in ports:
            ports[r.destination] = _port_of(r.destination, r.lat, r.lon)
    d = _features(rows, ports)
    out = pd.DataFrame({"p50": np.nan, "low": np.nan, "high": np.nan}, index=rows.index)
    strait = d["target_type"].to_numpy() == "chokepoint"
    for kind, mask in (("port", ~strait), ("strait", strait)):
        if not mask.any():
            continue
        k, g = model["kinds"][kind], d[mask]
        x, naive = _x(g), g["naive"].to_numpy(float)

        def head(name: str, x=x, k=k) -> np.ndarray:
            return np.mean([b.predict(x) for b in k["heads"][name]], axis=0)

        mid = head("mid") if kind == "port" else np.zeros(len(g))
        # The range always contains the time shown, whichever model that comes from.
        low = np.minimum(head("low") - k["widen"], mid)
        high = np.maximum(head("high") + k["widen"], mid)
        if kind == "port":
            out.loc[mask, "p50"] = naive * np.exp(mid)
        out.loc[mask, "low"], out.loc[mask, "high"] = naive * np.exp(low), naive * np.exp(high)
    return out


def no_estimate(preds: pd.DataFrame) -> pd.DataFrame:
    """An estimate frame that changes nothing."""
    return pd.DataFrame({"p50": np.nan, "low": np.nan, "high": np.nan}, index=preds.index)


def estimate(preds: pd.DataFrame, ais_query: Callable, now: datetime, model: dict | None = None):
    """This model's p50, low and high for each row of a serving frame, NaN where it has none."""
    none = no_estimate(preds)
    model = model if model is not None else load(now)
    if model is None or preds.empty:
        return none
    naive = pd.to_numeric(preds["eta_naive_h"], errors="coerce")
    near = preds[(naive > 0) & (naive < VAGUE_FROM_H)]
    if near.empty:
        return none
    obs = pd.DataFrame(
        {
            "obs_id": near.index,
            "mmsi": near["mmsi"].astype("int64"),
            "t": pd.to_datetime(near["as_of"]),
            "target_lat": near["target_lat"].astype(float),
            "target_lon": near["target_lon"].astype(float),
            "gc": near["gc_dist_nm"].astype(float),
            "naive": naive[near.index],
            "target_type": near["target_type"],
        }
    )
    ships = sorted({int(m) for m in obs["mmsi"]})
    tracks = _tracks(ais_query, now - _HISTORY - timedelta(hours=1), now, ships)
    if tracks is None or tracks.empty:
        return none
    rows = obs.merge(_behaviour(obs, tracks), on="obs_id").set_index("obs_id")
    return none.fillna(predict(model, rows).reindex(none.index)) if not rows.empty else none


def apply(preds: pd.DataFrame, est: pd.DataFrame) -> pd.DataFrame:
    """The rows as the site shows them: the gate's, with this model's times and ranges put in."""
    out = preds.copy()
    timed = est["p50"].notna()
    out.loc[timed, "eta_p50_h"] = est.loc[timed, "p50"].round(2)
    out.loc[timed, "method"] = "ml"
    # To the second and in the column's own unit: pandas refuses finer times in a coarser column.
    seconds = pd.to_timedelta((est.loc[timed, "p50"] * 3600).round(), unit="s")
    arrives = pd.to_datetime(out.loc[timed, "as_of"]) + seconds
    out.loc[timed, "eta_arrival_ts"] = arrives.astype(out["eta_arrival_ts"].dtype)
    ranged = est["low"].notna() & est["high"].notna()
    out.loc[ranged, "eta_low_h"] = est.loc[ranged, "low"].round(2)
    out.loc[ranged, "eta_high_h"] = est.loc[ranged, "high"].round(2)
    return out


def run(dry_run: bool = False) -> bool:
    """Refit from the live database. Returns whether a new model was written."""
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    conn = duckdb.connect(str(ANALYTICS_DB), read_only=True)
    try:
        rows = training_rows(conn, _default_ais_query)
    finally:
        conn.close()
    if rows.empty:
        raise ValueError("no approaches to learn from")
    more = reported_rows(_default_ais_query, now)
    log.info("eta recent: %d rows of known targets, %d of reported ports", len(rows), len(more))
    model = fit(pd.concat([rows, more], ignore_index=True), now)
    if not good_enough(model):
        log.warning("eta recent: no better than distance / speed, the last model stays")
        return False
    if not dry_run:
        save(model)
    return not dry_run


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    p = argparse.ArgumentParser(description="Refit the short-lead ETA model")
    p.add_argument("--dry-run", action="store_true", help="fit and report, write nothing")
    run(p.parse_args().dry_run)
