"""Our own stops together with Global Fishing Watch port visits, for the next-port list.

The list learns from stops our receivers heard, so it knows nothing of Cork or Nagoya. GFW hears
most ships there (`registry.fetch_gfw`). Here its visits fill the gaps, and `analytics.port_list`
then runs unchanged on both:

  * **Our stop wins.** A visit that overlaps a stop we heard of the same ship is dropped.
  * **Known late.** A visit is certain once the ship has left and GFW has published it, so it
    enters the tables `KNOWN_AFTER` its end. In a replay as on the night itself.
  * **River mouths.** GFW gives a river port the anchorage where the ship entered the river.
    `river_ports` finds the port meant from what the crews sent.

A visit's start is not an arrival time (it opens at the outer anchorage): use the place only.
"""

from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
from app.db import gfw_db_path

from analytics import port_list as pl
from analytics.destination_resolver import SAME_PORT_NM
from quant_lib.freight import haversine_nm_vec

_DAY = pd.Timedelta(days=1)
#: GFW was 4 days behind on 2026-12-22; one more for the day a visit ends in.
KNOWN_AFTER = 5 * _DAY
#: A visit and a stop of the same ship this close in time are one.
_SAME_STOP = 2 * pl._HOUR
#: An anchorage stands for a river port up to this far away ...
_RIVER_NM = 60.0
#: ... when this many ships sent the same port before stopping there, and this share of all ...
_RIVER_SHIPS, _RIVER_SHARE = 10, 0.5
#: ... and hardly any of them is then seen at the port itself, as from a waiting anchorage.
_RIVER_SEEN = 0.2
_MESSAGE_WITHIN = 3 * _DAY
_THEN_WITHIN = 7 * _DAY


def load_visits(until: pd.Timestamp | None = None) -> pd.DataFrame:
    """Complete visits (entry, stop and exit), those known at ``until`` if given."""
    conn = duckdb.connect(str(gfw_db_path()), read_only=True)
    try:
        v = conn.execute(
            "SELECT mmsi, start_ts AS t0, end_ts AS t1, lat, lon, port_id, port_name "
            "FROM port_visits WHERE confidence = 4 ORDER BY mmsi, start_ts"
        ).df()
    finally:
        conn.close()
    return v if until is None else v[v["t1"] + KNOWN_AFTER <= until].reset_index(drop=True)


def not_heard(visits: pd.DataFrame, stops: pd.DataFrame) -> pd.DataFrame:
    """The visits during which we heard no stop of the ship."""
    v = visits.reset_index(drop=True).rename_axis("v").reset_index()
    both = v[["v", "mmsi", "t0", "t1"]].merge(stops[["mmsi", "t0", "t1"]], on="mmsi")
    same = both[
        (both["t0_x"] <= both["t1_y"] + _SAME_STOP) & (both["t1_x"] >= both["t0_y"] - _SAME_STOP)
    ]
    return v[~v["v"].isin(same["v"])].drop(columns="v").reset_index(drop=True)


def messages(visits: pd.DataFrame, nights: pd.DataFrame) -> pd.DataFrame:
    """Per visit, the port the crew's last message before it names: ``m_lat``, ``m_lon``, ``m``."""
    sent = nights.loc[nights["destination"].notna(), ["mmsi", "issued_at", "destination"]]
    v = visits.rename_axis("v").reset_index().sort_values("t0")
    v = pd.merge_asof(
        v,
        sent.sort_values("issued_at"),
        left_on="t0",
        right_on="issued_at",
        by="mmsi",
        tolerance=_MESSAGE_WITHIN,
    )
    v = v[v["destination"].notna()]
    found: dict = {}
    for text, la, lo in zip(v["destination"], v["lat"].round(), v["lon"].round(), strict=True):
        if (text, la, lo) not in found:
            found[(text, la, lo)] = pl.resolve(text, la, lo)
    ports = [
        found[k] for k in zip(v["destination"], v["lat"].round(), v["lon"].round(), strict=True)
    ]
    v["m"] = [p.name if p else None for p in ports]
    v["m_lat"] = [p.lat if p else np.nan for p in ports]
    v["m_lon"] = [p.lon if p else np.nan for p in ports]
    return v[v["m"].notna()].set_index("v")


def river_ports(visits: pd.DataFrame, nights: pd.DataFrame, stops: pd.DataFrame) -> pd.DataFrame:
    """Anchorages that stand for a port further in: ``port_id`` -> ``r_lat``, ``r_lon``, ``r``.

    ``visits``: all of them, heard or not. ``stops``: ours.
    """
    m = messages(visits, nights)
    at = (m[c].to_numpy(float) for c in ("lat", "lon", "m_lat", "m_lon"))
    m["gap"] = haversine_nm_vec(*at)
    ships = m.groupby("port_id")["mmsi"].nunique().rename("ships")
    top = m.groupby(["port_id", "m"]).agg(
        n=("mmsi", "nunique"),
        gap=("gap", "median"),
        r_lat=("m_lat", "first"),
        r_lon=("m_lon", "first"),
    )
    top = top.reset_index().sort_values("n", ascending=False, kind="stable")
    top = top.drop_duplicates("port_id").set_index("port_id").join(ships)
    far = top["gap"].between(SAME_PORT_NM, _RIVER_NM)
    top = top[far & (top["n"] >= _RIVER_SHIPS) & (top["n"] >= _RIVER_SHARE * top["ships"])]
    if top.empty:
        return top.assign(seen=[]).rename(columns={"m": "r"})

    # Seen at the port itself within the week after: the anchorage was only a wait.
    went = m.reset_index().merge(
        top.reset_index()[["port_id", "m", "r_lat", "r_lon"]], on=["port_id", "m"]
    )
    cols = ["mmsi", "t0", "lat", "lon"]
    later = pd.concat([visits[cols], stops[cols]]).merge(
        went[["v", "mmsi", "t0", "r_lat", "r_lon"]], on="mmsi", suffixes=("", "_v")
    )
    later = later[(later["t0"] > later["t0_v"]) & (later["t0"] <= later["t0_v"] + _THEN_WITHIN)]
    at = (later[c].to_numpy(float) for c in ("lat", "lon", "r_lat", "r_lon"))
    there = set(later.loc[haversine_nm_vec(*at) <= SAME_PORT_NM, "v"])
    top["seen"] = went["v"].isin(there).groupby(went["port_id"]).mean()
    return top[top["seen"] <= _RIVER_SEEN].rename(columns={"m": "r"})


def add_visits(
    stops: pd.DataFrame, visits: pd.DataFrame, rivers: pd.DataFrame, segments: pd.Series
) -> pd.DataFrame:
    """`port_list.join_spells` stops with the visits we did not hear. ``by_gfw`` tells them apart.

    ``segments``: segment by mmsi.
    """
    v = not_heard(visits, stops)
    inland = v["port_id"].map(rivers["r_lat"]), v["port_id"].map(rivers["r_lon"])
    v = v.assign(
        lat=inland[0].fillna(v["lat"]),
        lon=inland[1].fillna(v["lon"]),
        n=pl._PORT_MIN_STOP_FIXES,
        segment=v["mmsi"].map(segments),
        by_gfw=True,
    )
    both = pd.concat([stops.assign(by_gfw=False), v[[*stops.columns, "by_gfw"]]])
    return both.astype({"by_gfw": bool}).reset_index(drop=True)


def world_with_visits(
    stops: pd.DataFrame, nights: pd.DataFrame, watched: pd.DataFrame, merge_before: pd.Timestamp
) -> pl.World:
    """`port_list.World` from `add_visits` stops. ``nights`` are as stored.

    Ships under way during a visit of their own get ``inside``: whether they were coming in or
    leaving cannot be told, so they are neither learned from nor judged.
    """
    st, lat, lon, heads = pl.assign_places(stops, watched, merge_before)
    late = st["by_gfw"].to_numpy()
    st.loc[late, "known"] = st.loc[late, "t1"] + KNOWN_AFTER
    under = pl.under_way(nights, st)
    v = st.loc[st["by_gfw"], ["mmsi", "t0", "t1"]].sort_values("t0")
    key = under[["mmsi", "issued_at"]].rename_axis("row").reset_index().sort_values("issued_at")
    last = pd.merge_asof(key, v, left_on="issued_at", right_on="t0", by="mmsi").set_index("row")
    under["inside"] = (last["t1"] >= last["issued_at"]).reindex(under.index)
    nxt = under[["mmsi", "next_t0"]].merge(
        st[["mmsi", "t0", "by_gfw"]].drop_duplicates(["mmsi", "t0"]),
        left_on=["mmsi", "next_t0"],
        right_on=["mmsi", "t0"],
        how="left",
    )
    under["next_by_gfw"] = nxt["by_gfw"].eq(True).to_numpy()
    return pl.World(st, under, lat, lon, heads, len(watched))
