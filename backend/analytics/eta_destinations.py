"""Ground truth for ETAs to the destination a crew reported (phase E2).

The geometric targets in `eta_targets` are mined over their whole history. Reported
destinations cannot be: the gazetteer holds 12,000 ports, so this module mines only the
vessels that have an open call for one, over the days those calls are open. Both tables
are kept across runs in the analytics database.

A destination qualifies for the ledger only when AIS demonstrably hears ships stopped
there (`observed`). Being inside a collector box is not enough: Norfolk is inside one, but
only ships off the bay entrance are ever heard, so a call there could only expire.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

import duckdb
import numpy as np
import pandas as pd

from analytics import eta_inputs
from analytics.eta_labels import _PORT_REACH_NM, _ArrivalMiner
from quant_lib.freight import haversine_nm_vec

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS eta_destination_targets (
    target_id         VARCHAR PRIMARY KEY,
    target_name       VARCHAR,
    lat               DOUBLE,
    lon               DOUBLE,
    reach_nm          DOUBLE,
    observed          BOOLEAN,
    n_stopped_vessels INTEGER,
    first_seen        TIMESTAMP,
    last_seen         TIMESTAMP
);
CREATE TABLE IF NOT EXISTS eta_destination_arrivals (
    mmsi              BIGINT,
    target_id         VARCHAR,
    arrival_ts        TIMESTAMP,
    min_dist_nm       DOUBLE,
    approach_start_ts TIMESTAMP,
    PRIMARY KEY (mmsi, target_id, arrival_ts)
);
"""

#: History used to judge whether AIS hears ships stopped at a port.
OBSERVED_WINDOW_DAYS = 60
#: Distinct stopped vessels a port's ring needs in that window to qualify.
MIN_STOPPED_VESSELS = 10
#: Size of the stopped-vessel grid, in degrees.
_CELL_DEG = 0.1
#: A stop slightly before issue still belongs to the approach being scored.
_MINE_LOOKBACK_DAYS = 3
#: Days of snapshots read at once while mining.
_MINE_CHUNK_DAYS = 7
#: `SOG <=` this reads as stopped, the same threshold as the port-call rule.
_STOPPED_SOG_KN = 1.0


def ensure_schema(conn: duckdb.DuckDBPyConnection) -> None:
    """Create the two tables when absent."""
    conn.execute(SCHEMA)


def stopped_vessel_cells(ais_query, since: datetime) -> pd.DataFrame:
    """Distinct stopped vessels per grid cell since `since` (cell_lat, cell_lon, n)."""
    df = ais_query(
        f"SELECT floor(lat / {_CELL_DEG}) * {_CELL_DEG} + {_CELL_DEG / 2} AS cell_lat, "
        f"floor(lon / {_CELL_DEG}) * {_CELL_DEG} + {_CELL_DEG / 2} AS cell_lon, "
        "count(DISTINCT mmsi) AS n FROM ais_snapshots "
        "WHERE snapshot_ts >= ? AND sog <= ? GROUP BY 1, 2",
        [since, _STOPPED_SOG_KN],
    )
    if df is None or df.empty:
        return pd.DataFrame(columns=["cell_lat", "cell_lon", "n"])
    return df


def stopped_vessels_near(cells: pd.DataFrame, lat: float, lon: float, reach_nm: float) -> int:
    """Stopped vessels counted in the cells whose centre lies inside the ring.

    A vessel seen in two cells counts twice, which is harmless against a floor of ten.
    """
    if cells.empty:
        return 0
    dist = haversine_nm_vec(cells["cell_lat"].to_numpy(), cells["cell_lon"].to_numpy(), lat, lon)
    return int(cells["n"].to_numpy()[dist <= reach_nm].sum())


def refresh_targets(
    conn: duckdb.DuckDBPyConnection,
    preds: pd.DataFrame,
    ais_query,
    now: datetime,
    refresh: bool = False,
) -> int:
    """Record the reported destinations served in this run and re-judge observability.

    ``refresh``: judge on the stopped ships counted by the nightly pass (`eta_inputs`).

    Returns the number of destinations in the table that qualify.
    """
    ensure_schema(conn)
    rows = (
        preds[preds["target_type"].astype(str) == "destination"]
        if preds is not None and not preds.empty
        else pd.DataFrame()
    )
    for r in rows.drop_duplicates("target_id").to_dict("records"):
        conn.execute(
            "INSERT INTO eta_destination_targets (target_id, target_name, lat, lon, reach_nm, "
            "observed, n_stopped_vessels, first_seen, last_seen) "
            "VALUES (?, ?, ?, ?, ?, FALSE, 0, ?, ?) "
            "ON CONFLICT (target_id) DO UPDATE SET target_name = EXCLUDED.target_name, "
            "lat = EXCLUDED.lat, lon = EXCLUDED.lon, last_seen = EXCLUDED.last_seen",
            [
                str(r["target_id"]),
                str(r["target_name"]),
                float(r["target_lat"]),
                float(r["target_lon"]),
                _PORT_REACH_NM,
                now,
                now,
            ],
        )
    targets = conn.execute("SELECT target_id, lat, lon, reach_nm FROM eta_destination_targets").df()
    if targets.empty:
        return 0
    since = now - timedelta(days=OBSERVED_WINDOW_DAYS)
    cells = pd.DataFrame(
        eta_inputs.kept(
            conn,
            "stopped_vessel_cells",
            now,
            lambda: stopped_vessel_cells(ais_query, since).to_dict("list"),
            reuse=refresh,
        )
    )
    judged = targets[["target_id"]].assign(
        n=[
            stopped_vessels_near(cells, float(t.lat), float(t.lon), float(t.reach_nm))
            for t in targets.itertuples()
        ]
    )
    conn.register("_judged", judged)
    conn.execute(
        "UPDATE eta_destination_targets t SET observed = j.n >= ?, n_stopped_vessels = j.n "
        "FROM _judged j WHERE t.target_id = j.target_id",
        [MIN_STOPPED_VESSELS],
    )
    conn.unregister("_judged")
    n_observed = conn.execute(
        "SELECT count(*) FROM eta_destination_targets WHERE observed"
    ).fetchone()[0]
    log.info("eta destinations: %d of %d observed", n_observed, len(targets))
    return int(n_observed)


def observed_target_ids(conn: duckdb.DuckDBPyConnection) -> set[str]:
    """Reported destinations where AIS hears ships stopped."""
    ensure_schema(conn)
    return {
        r[0]
        for r in conn.execute(
            "SELECT target_id FROM eta_destination_targets WHERE observed"
        ).fetchall()
    }


def mine_open_calls(
    conn: duckdb.DuckDBPyConnection,
    ais_query,
    calls: pd.DataFrame,
    now: datetime,
) -> int:
    """Mine port calls for the (mmsi, target_id) pairs in `calls`; returns rows written.

    ``calls``: mmsi, target_id, issued_at (naive UTC). The same stop rule as `eta_arrivals`
    applies, through `_ArrivalMiner`. Rows from the mined window are replaced, so an
    episode still open at the last run cannot leave a stale row behind.
    """
    ensure_schema(conn)
    if calls.empty:
        return 0
    targets = conn.execute("SELECT target_id, lat, lon, reach_nm FROM eta_destination_targets").df()
    pairs = calls[["mmsi", "target_id"]].drop_duplicates()
    pairs = pairs[pairs["target_id"].isin(set(targets["target_id"]))]
    if pairs.empty:
        return 0

    lo = pd.Timestamp(calls["issued_at"].min()) - pd.Timedelta(days=_MINE_LOOKBACK_DAYS)
    end = pd.Timestamp(now)
    mmsis = sorted({int(m) for m in pairs["mmsi"]})
    vessels_of = {t: set(g["mmsi"].astype(int)) for t, g in pairs.groupby("target_id")}
    miners = {
        t.target_id: _ArrivalMiner(
            {"target_id": t.target_id, "reach_nm": t.reach_nm, "requires_stop": True}, {}
        )
        for t in targets.itertuples()
        if t.target_id in vessels_of
    }
    points = {t.target_id: (float(t.lat), float(t.lon)) for t in targets.itertuples()}
    id_list = ",".join(str(m) for m in mmsis)

    step = pd.Timedelta(days=_MINE_CHUNK_DAYS)
    cursor = lo
    while cursor <= end:
        chunk = ais_query(
            "SELECT mmsi, snapshot_ts, lat, lon, sog, segment, draught FROM ais_snapshots "
            f"WHERE snapshot_ts >= ? AND snapshot_ts < ? AND mmsi IN ({id_list}) "
            "ORDER BY mmsi, snapshot_ts",
            [cursor.to_pydatetime(), (cursor + step).to_pydatetime()],
        )
        cursor += step
        if chunk is None or chunk.empty:
            continue
        chunk["snapshot_ts"] = pd.to_datetime(chunk["snapshot_ts"])
        chunk_mmsi = chunk["mmsi"].to_numpy(dtype=np.int64)
        for target_id, miner in miners.items():
            mask = np.isin(chunk_mmsi, list(vessels_of[target_id]))
            if not mask.any():
                continue
            sub = chunk.loc[mask].copy()
            lat0, lon0 = points[target_id]
            sub["dist_nm"] = haversine_nm_vec(
                sub["lat"].to_numpy(), sub["lon"].to_numpy(), lat0, lon0
            )
            miner.feed(sub)

    rows = [r for m in miners.values() for r in m.finish()]
    conn.register("_dest_pairs", pairs)
    try:
        conn.execute(
            "DELETE FROM eta_destination_arrivals AS a USING _dest_pairs AS p "
            "WHERE a.mmsi = p.mmsi AND a.target_id = p.target_id AND a.arrival_ts >= ?",
            [lo.to_pydatetime()],
        )
    finally:
        conn.unregister("_dest_pairs")
    for r in rows:
        conn.execute(
            "INSERT OR REPLACE INTO eta_destination_arrivals "
            "(mmsi, target_id, arrival_ts, min_dist_nm, approach_start_ts) VALUES (?, ?, ?, ?, ?)",
            [r["mmsi"], r["target_id"], r["arrival_ts"], r["min_dist_nm"], r["approach_start_ts"]],
        )
    log.info("eta destinations: %d arrivals mined for %d open pairs", len(rows), len(pairs))
    return len(rows)
