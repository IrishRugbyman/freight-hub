"""Which ports a ship under way may stop at next, best first (docs/eta/ROADMAP.md, E5).

Today's list is the port the crew reports plus the three nearest watched ports ahead. This one
gathers candidates from what earlier ships did as well, then ranks them:

  * the crew's port, read from their message by `destination_resolver`;
  * the ports where ships that sent the **same message** stopped next;
  * the ports where ships in the same waters on the same course stopped next;
  * the usual next port after the ship's last one, and the ship's own past ports;
  * the nearest busy ports ahead, watched or not.

Everything a candidate carries was known at issue: a stop counts once it has lasted
`_PORT_MIN_DWELL_H`, and a voyage enters the tables only when it has ended. A stop is
`eta_arrival_prob.port_stops`'s: 2 h or more at 1 kn or less, near a seaport.

**Offline.** Nothing served reads this module. It is judged by `docs/eta/PREREG-port-list.md`.

    python -m analytics.port_list extract 2026-06-08 2026-12-18   # daily reads, about 0.6 s each
    python -m analytics.port_list walk-forward                    # score on the development nights
    python -m analytics.port_list fit                             # the ranker the test uses
"""

from __future__ import annotations

import argparse
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import duckdb
import lightgbm as lgb
import numpy as np
import pandas as pd

from analytics.destination_resolver import _GAZETTEER, SAME_PORT_NM, resolve
from analytics.eta_arrival_prob import _bearing
from analytics.eta_labels import (
    _PORT_MIN_DWELL_H,
    _PORT_MIN_STOP_FIXES,
    _PORT_REACH_NM,
    _PORT_STOP_SOG_KN,
    _STOP_SPELL_GAP_H,
    ANALYTICS_DB,
    read_ais,
)
from quant_lib.freight import haversine_nm_vec

log = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parents[1] / "data" / "port_list"
RANKER = DATA / "ranker.txt"

_HOUR = pd.Timedelta(hours=1)
#: Time of day of the replayed nights: before the earliest live issue time (04:01).
ISSUE_AT = pd.Timedelta(hours=4)
#: Development nights. Their outcomes are known by 11-01, before the first judged night.
DEV_FROM, DEV_TO = pd.Timestamp("2026-09-21"), pd.Timestamp("2026-10-25")
#: The next stop must come at least this long after issue and within the week (`eta_ledger`).
_MIN_LEAD, _MAX_LEAD = pd.Timedelta(minutes=5), pd.Timedelta(days=7)

#: Seaports closer than this are one place.
_PLACE_NM = 10.0
_AHEAD_DEG = 75.0
_MAX_GC_NM = 1500.0
#: A place needs this many stops in `_POP_DAYS` to be offered for being near.
_BUSY_STOPS = 5
_POP_DAYS = 60
_N_TODAY, _N_NEAR, _N_HISTORY = 3, 12, 8

FEATURES = [
    *("dist", "off", "naive_h", "sog", "crew_match", "crew_dist", "c_score"),
    *("sh_next", "sh_text", "sh_cell", "sh_cell3", "n_next", "n_text", "n_cell", "n_cell3"),
    *("rel_next", "rel_text", "rel_cell", "rel_cell3", "own_share", "rel_own", "visits"),
    *("n_own", "h_visit", "h_since", "is_last", "pop", "pop_share", "pop_segment"),
    *("rk_today", "rk_near", "rk_own", "rk_next", "rk_text", "rk_cell", "rk_cell3"),
    *("segment_code", "draught"),
]
SEGMENTS = ("Capesize", "Panamax", "Supramax", "Handymax", "Handysize", "VLCC", "ULCC")
SEGMENTS += ("Suezmax", "Aframax")
LGB_PARAMS = {
    "objective": "binary",
    "learning_rate": 0.05,
    "num_leaves": 15,
    "min_data_in_leaf": 100,
    "lambda_l2": 5.0,
    "feature_fraction": 0.7,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "num_threads": 4,
    "seed": 1,
    "deterministic": True,
    "force_row_wise": True,
    "verbose": -1,
}
ROUNDS = 250


# ---------------------------------------------------------------------------
# Tracks: stopped spells and the ships under way each night
# ---------------------------------------------------------------------------

# A fix is new when its time changed or, before `pos_ts` existed (2026-11-05), its position did.
_FIXES = """
WITH r AS (
  SELECT mmsi, coalesce(pos_ts, snapshot_ts) AS t, lat, lon, sog, destination, segment, draught,
         snapshot_ts,
         CASE WHEN pos_ts IS NOT NULL THEN pos_ts IS DISTINCT FROM lag(pos_ts) OVER w
              ELSE lat IS DISTINCT FROM lag(lat) OVER w OR lon IS DISTINCT FROM lag(lon) OVER w
         END AS fresh
  FROM ais_snapshots
  WHERE snapshot_ts >= ? AND snapshot_ts < ? AND segment IS DISTINCT FROM 'Small'
  WINDOW w AS (PARTITION BY mmsi ORDER BY snapshot_ts))
"""
_SPELLS = (
    _FIXES
    + f"""
, f AS (SELECT *, coalesce(sog <= {_PORT_STOP_SOG_KN}, false) AS slow
        FROM r WHERE fresh AND snapshot_ts >= ?),
  g AS (SELECT *, CASE WHEN lag(t) OVER v IS NULL OR slow <> lag(slow) OVER v
                         OR t - lag(t) OVER v > INTERVAL {int(_STOP_SPELL_GAP_H)} HOUR
                       THEN 1 ELSE 0 END AS starts
        FROM f WINDOW v AS (PARTITION BY mmsi ORDER BY t)),
  k AS (SELECT *, sum(starts) OVER (PARTITION BY mmsi ORDER BY t ROWS UNBOUNDED PRECEDING) AS sid
        FROM g),
  a AS (SELECT mmsi, sid, any_value(slow) AS slow, min(t) AS t0, max(t) AS t1, count(*) AS n,
               median(lat) AS lat, median(lon) AS lon, any_value(segment) AS segment
        FROM k GROUP BY mmsi, sid)
SELECT *, sid = 1 AS opens_day, sid = max(sid) OVER (PARTITION BY mmsi) AS closes_day FROM a
"""
)
_NIGHT = (
    _FIXES
    + """
SELECT mmsi, any_value(segment) AS segment, max(t) AS heard, arg_max(lat, t) AS lat,
       arg_max(lon, t) AS lon, arg_max(sog, t) AS sog, arg_max(draught, t) AS draught,
       arg_max(destination, snapshot_ts) FILTER (WHERE destination IS NOT NULL) AS destination,
       arg_min(lat, t) FILTER (WHERE t >= ?::TIMESTAMP) AS lat0,
       arg_min(lon, t) FILTER (WHERE t >= ?::TIMESTAMP) AS lon0
FROM r WHERE fresh GROUP BY mmsi
"""
)


def extract(ais_query, day: pd.Timestamp) -> tuple[pd.DataFrame, pd.DataFrame]:
    """One UTC day: every ship's stopped spells, and the last 6 h of every ship at `ISSUE_AT`."""

    def at(ts: pd.Timestamp):
        return ts.to_pydatetime()

    end, issue = day + pd.Timedelta(days=1), day + ISSUE_AT
    spells = read_ais(ais_query, _SPELLS, [at(day - _HOUR), at(end), at(day)])
    track_from = at(issue - 3 * _HOUR)
    night = read_ais(ais_query, _NIGHT, [at(issue - 6 * _HOUR), at(issue), track_from, track_from])
    return spells[spells["slow"].astype(bool)].assign(day=day), night.assign(issued_at=issue)


def join_spells(spells: pd.DataFrame) -> pd.DataFrame:
    """Stops from daily spells: spells that meet at midnight are one; short ones are dropped."""
    s = spells.sort_values(["mmsi", "t0"], ignore_index=True)
    follows = (
        (s["mmsi"] == s["mmsi"].shift())
        & s["opens_day"].astype(bool)
        & s["closes_day"].shift(fill_value=False).astype(bool)
        & (s["day"] > s["day"].shift())
        & (s["t0"] - s["t1"].shift() <= _STOP_SPELL_GAP_H * _HOUR)
    )
    g = s.groupby((~follows).cumsum())
    out = g.agg(
        mmsi=("mmsi", "first"),
        t0=("t0", "first"),
        t1=("t1", "last"),
        n=("n", "sum"),
        lat=("lat", "median"),
        lon=("lon", "median"),
        segment=("segment", "first"),
    )
    long_enough = out["t1"] - out["t0"] >= _PORT_MIN_DWELL_H * _HOUR
    return out[long_enough & (out["n"] >= _PORT_MIN_STOP_FIXES)].reset_index(drop=True)


# ---------------------------------------------------------------------------
# Places
# ---------------------------------------------------------------------------


@dataclass
class World:
    """Stops with their place, ships under way with their next stop, and the places."""

    stops: pd.DataFrame
    nights: pd.DataFrame
    lat: np.ndarray  # of every port, by place id
    lon: np.ndarray
    heads: np.ndarray  # place ids in use, watched ports first
    n_watched: int


def assign_places(stops: pd.DataFrame, watched: pd.DataFrame, merge_on_before: pd.Timestamp):
    """Give each stop a place id and the position it is scored at; drop stops near no seaport.

    Ids index ``watched`` (lat, lon, reach_nm) then the gazetteer. Places within `_PLACE_NM` are
    merged into the watched one, or the busier one before ``merge_on_before``.
    """
    sea = pd.read_csv(_GAZETTEER).dropna(subset=["lat", "lon"]).sort_values("lat", kind="stable")
    band = _PORT_REACH_NM / 60.0 + 0.01  # degrees of latitude
    lat = np.r_[watched["lat"].to_numpy(float), sea["lat"].to_numpy(float)]
    lon = np.r_[watched["lon"].to_numpy(float), sea["lon"].to_numpy(float)]
    reach, n = watched["reach_nm"].to_numpy(float), len(watched)

    def place(la: float, lo: float) -> int:
        d = haversine_nm_vec(lat[:n], lon[:n], la, lo)
        d = np.where(d <= reach, d, np.inf)
        if n and np.isfinite(d.min()):
            return int(d.argmin())
        i, j = np.searchsorted(lat[n:], (la - band, la + band))  # the gazetteer, sorted by latitude
        if i == j:
            return -1
        d = haversine_nm_vec(lat[n + i : n + j], lon[n + i : n + j], la, lo)
        return n + i + int(d.argmin()) if d.min() <= _PORT_REACH_NM else -1

    st = stops.assign(place=[place(a, b) for a, b in zip(stops["lat"], stops["lon"], strict=True)])
    st = st[st["place"] >= 0].reset_index(drop=True)
    inside = st["place"] < n
    st.loc[inside, "lat"] = lat[st.loc[inside, "place"]]
    st.loc[inside, "lon"] = lon[st.loc[inside, "place"]]

    busy = Counter(st.loc[st["t0"] < merge_on_before, "place"])
    heads: list[int] = []
    merged: dict[int, int] = {}
    for p in sorted(set(st["place"]), key=lambda p: (p >= n, -busy[p], p)):
        if heads:
            d = haversine_nm_vec(lat[heads], lon[heads], lat[p], lon[p])
            if d.min() <= _PLACE_NM:
                merged[p] = heads[int(d.argmin())]
                continue
        heads.append(p)
        merged[p] = p
    st["place"] = st["place"].map(merged)
    st = st.sort_values(["mmsi", "t0"], ignore_index=True)
    st["known"] = st["t0"] + _PORT_MIN_DWELL_H * _HOUR
    st["prev"] = st["place"].shift().where(st["mmsi"] == st["mmsi"].shift())
    return st, lat, lon, np.array(heads)


def under_way(nights: pd.DataFrame, stops: pd.DataFrame) -> pd.DataFrame:
    """Ships heard in the last hour and moving, with their message, waters and next stop."""
    d = nights[(nights["heard"] >= nights["issued_at"] - _HOUR) & (nights["sog"] >= 1.0)]
    d = d.sort_values(["issued_at", "mmsi"], ignore_index=True)
    moved = haversine_nm_vec(*(d[c].to_numpy(float) for c in ("lat0", "lon0", "lat", "lon")))
    d["course"] = np.where(moved >= 1.0, _bearing(d["lat0"], d["lon0"], d["lat"], d["lon"]), np.nan)
    words = d["destination"].fillna("").str.upper().str.replace(r"[^A-Z0-9]+", " ", regex=True)
    d["text"] = words.str.strip()
    sector = (d["course"] // 45).fillna(-1).astype(int)
    for name, deg in (("cell", 1), ("cell3", 3)):
        la, lo = (d["lat"] // deg).astype(int), (d["lon"] // deg).astype(int)
        d[name] = list(zip(la, lo, sector, strict=True))
    key = d[["mmsi"]].assign(at=d["issued_at"] + _MIN_LEAD, row=d.index).sort_values("at")
    nxt = pd.merge_asof(
        key,
        stops[["mmsi", "t0", "known", "place", "lat", "lon"]].sort_values("t0"),
        left_on="at",
        right_on="t0",
        by="mmsi",
        direction="forward",
        tolerance=_MAX_LEAD,
    ).set_index("row")
    names = {"t0": "next_t0", "known": "next_known", "place": "next_place"}
    nxt = nxt.rename(columns={**names, "lat": "true_lat", "lon": "true_lon"})
    return d.join(nxt[["next_t0", "next_known", "next_place", "true_lat", "true_lon"]])


def load_world() -> World:
    """Everything `extract` saved, with places merged on what was seen before `DEV_FROM`."""
    spells = pd.concat([pd.read_pickle(p) for p in sorted(DATA.glob("spells-*.pkl"))])
    nights = pd.concat([pd.read_pickle(p) for p in sorted(DATA.glob("nights-*.pkl"))])
    conn = duckdb.connect(str(ANALYTICS_DB), read_only=True)
    try:
        watched = conn.execute(
            "SELECT lat, lon, reach_nm FROM eta_targets WHERE target_type <> 'chokepoint' "
            "ORDER BY target_id"
        ).df()
    finally:
        conn.close()
    stops, lat, lon, heads = assign_places(join_spells(spells), watched, DEV_FROM)
    return World(stops, under_way(nights, stops), lat, lon, heads, len(watched))


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------


def _next_ports(voyages: pd.DataFrame, key: str, now: pd.Timestamp) -> dict:
    """Per value of ``key``, how often each place came next, over voyages ended by ``now``."""
    v = voyages[(voyages["next_known"] <= now) & (voyages["issued_at"] < now)]
    out: dict = defaultdict(Counter)
    for k, p in zip(v[key], v["next_place"].astype(int), strict=True):
        out[k][p] += 1
    return out


def candidates(world: World, first: pd.Timestamp, last: pd.Timestamp) -> pd.DataFrame:
    """One row per ship-night under way in [first, last] and candidate port.

    ``row`` is the ship-night's index in ``world.nights``; ``place`` is -1 for the crew's port.
    """
    st, nights, heads = world.stops, world.nights, world.heads
    h_lat, h_lon = world.lat[heads], world.lon[heads]
    ended = nights[nights["next_place"].notna()]
    voyages = {k: ended.drop_duplicates(["mmsi", "next_t0", k]) for k in ("text", "cell", "cell3")}
    own_stops: dict[int, list] = defaultdict(list)
    for m, known, p, left in zip(st["mmsi"], st["known"], st["place"], st["t1"], strict=True):
        own_stops[m].append((known, p, left))
    resolved: dict = {}
    rows: list[dict] = []
    span = nights[
        (nights["issued_at"] >= first) & (nights["issued_at"] < last + pd.Timedelta(days=1))
    ]
    for now, fleet in span.groupby("issued_at"):
        seen = st[st["known"] <= now]
        pop = Counter(seen.loc[seen["t0"] >= now - pd.Timedelta(days=_POP_DAYS), "place"])
        pop_segment = Counter(zip(seen["segment"], seen["place"], strict=True))
        after: dict = defaultdict(Counter)
        moves = seen[seen["prev"].notna()]
        for q, p in zip(moves["prev"].astype(int), moves["place"], strict=True):
            after[q][p] += 1
        tables = {k: _next_ports(v, k, now) for k, v in voyages.items()}
        busy = np.array([pop[p] >= _BUSY_STOPS for p in heads])
        for r in fleet.itertuples():
            dist = haversine_nm_vec(h_lat, h_lon, r.lat, r.lon)
            ahead = dist <= _MAX_GC_NM
            if not np.isnan(r.course):
                lat, lon = np.full(len(heads), r.lat), np.full(len(heads), r.lon)
                off = np.abs(_bearing(lat, lon, h_lat, h_lon) - r.course) % 360.0
                ahead &= np.minimum(off, 360.0 - off) <= _AHEAD_DEG
            found: dict[int, dict] = defaultdict(dict)
            for name, ok, n in (
                ("today", ahead & (heads < world.n_watched), _N_TODAY),
                ("near", ahead & busy, _N_NEAR),
            ):
                idx = np.nonzero(ok)[0]
                for k, j in enumerate(idx[np.argsort(dist[idx], kind="stable")][:n], 1):
                    found[int(heads[j])][f"rk_{name}"] = k
            own = [s for s in own_stops.get(r.mmsi, ()) if s[0] <= now]
            visits = Counter(p for _, p, _ in own)
            left = {p: t for _, p, t in own}
            newest = sorted(left, key=lambda p: left[p], reverse=True)[:_N_HISTORY]
            for k, p in enumerate(newest, 1):
                found[p]["rk_own"] = k
            last_place = own[-1][1] if own else None
            came_next = {
                "next": after.get(last_place, Counter()),
                "text": tables["text"].get(r.text, Counter()) if r.text else Counter(),
                "cell": tables["cell"].get(r.cell, Counter()),
                "cell3": tables["cell3"].get(r.cell3, Counter()),
            }
            for name, c in came_next.items():
                for k, (p, _) in enumerate(c.most_common(_N_HISTORY), 1):
                    found[p][f"rk_{name}"] = k
            where = (r.text, round(r.lat), round(r.lon))
            if where not in resolved:
                resolved[where] = resolve(r.destination, r.lat, r.lon) if r.text else None
            crew = resolved[where]
            if crew is not None:
                found[-1] = {}
            ship = {
                "row": r.Index,
                "c_lat": crew.lat if crew else np.nan,
                "c_lon": crew.lon if crew else np.nan,
                "c_score": float(crew.score) if crew else np.nan,
                "n_own": len(own),
                "h_since": (now - own[-1][2]) / _HOUR if own else np.nan,
                **{f"n_{k}": sum(c.values()) for k, c in came_next.items()},
            }
            for p, ranks in found.items():
                q = p
                if p == -1:  # the crew's port takes the statistics of the place it is in
                    d = haversine_nm_vec(h_lat, h_lon, crew.lat, crew.lon)
                    q = int(heads[d.argmin()]) if d.min() <= _PLACE_NM else -1
                rows.append(
                    ship
                    | ranks
                    | {
                        "place": p,
                        "p_lat": crew.lat if p == -1 else world.lat[p],
                        "p_lon": crew.lon if p == -1 else world.lon[p],
                        "visits": visits[q],
                        "h_visit": (now - left[q]) / _HOUR if q in left else np.nan,
                        "is_last": q == last_place,
                        "pop": pop[q],
                        "pop_segment": pop_segment[(r.segment, q)],
                        **{f"k_{k}": c[q] for k, c in came_next.items()},
                    }
                )
    out = pd.DataFrame(rows)
    ranks = ["today", "near", "own", "next", "text", "cell", "cell3"]
    out = out.reindex(columns=[*out.columns.union([f"rk_{k}" for k in ranks], sort=False)])
    return out.fillna({f"rk_{k}": 0 for k in ranks})


def add_features(c: pd.DataFrame, nights: pd.DataFrame) -> pd.DataFrame:
    """`FEATURES` for `candidates` rows, plus ``right`` where the next stop is known."""
    ship = ["mmsi", "issued_at", "segment", "lat", "lon", "sog", "course", "draught"]
    d = c.join(nights[[*ship, "next_t0", "true_lat", "true_lon"]], on="row")

    def nm(a: str, b: str) -> np.ndarray:
        cols = (f"{a}lat", f"{a}lon", f"{b}lat", f"{b}lon")
        return haversine_nm_vec(*(d[k].to_numpy(float) for k in cols))

    d["dist"] = nm("p_", "")
    off = np.abs(_bearing(d["lat"], d["lon"], d["p_lat"], d["p_lon"]) - d["course"]) % 360.0
    d["off"] = np.minimum(off, 360.0 - off)
    d["naive_h"] = d["dist"] / d["sog"].clip(lower=1.0)
    d["crew_dist"] = nm("p_", "c_")
    d["crew_match"] = np.where(d["c_lat"].isna(), -1, d["crew_dist"] <= SAME_PORT_NM).astype(int)
    for k in ("next", "text", "cell", "cell3"):
        d[f"sh_{k}"] = d[f"k_{k}"] / (d[f"n_{k}"] + 2.0)
    d["own_share"] = d["visits"] / (d["n_own"] + 2.0)
    by = d.groupby("row")
    for new, k in (
        *((f"rel_{k}", f"sh_{k}") for k in ("next", "text", "cell", "cell3")),
        ("rel_own", "own_share"),
    ):  # against the best rival on the same ship's list
        d[new] = d[k] / by[k].transform("max").replace(0.0, np.nan)
    d["pop_share"] = d["pop"] / by["pop"].transform("sum").clip(lower=1)
    d["segment_code"] = d["segment"].map({s: float(i) for i, s in enumerate(SEGMENTS)})
    d["right"] = nm("p_", "true_") <= SAME_PORT_NM
    d["listed_today"] = (d["place"] == -1) | (d["rk_today"] > 0)
    return d


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------


def fit_ranker(d: pd.DataFrame) -> lgb.Booster:
    """LightGBM: is this candidate the next stop? Ships with no next stop seen are left out."""
    d = d[d["true_lat"].notna()]
    data = lgb.Dataset(d[FEATURES].astype(float), label=d["right"].astype(int))
    return lgb.train(LGB_PARAMS, data, num_boost_round=ROUNDS)


def top_ports(d: pd.DataFrame, score, k: int = 5) -> pd.DataFrame:
    """The ``k`` best candidates per ``row``, none within `SAME_PORT_NM` of a better one.

    Adds ``rank``, 1 for the best.
    """
    d = d.assign(score=np.asarray(score, dtype=float))
    d = d.sort_values(["row", "score"], ascending=[True, False], kind="stable")
    lat, lon, row = (d[c].to_numpy() for c in ("p_lat", "p_lon", "row"))
    rank = np.zeros(len(d), dtype=int)
    kept: list[int] = []
    for i in range(len(d)):
        if i and row[i] != row[i - 1]:
            kept = []
        if len(kept) == k:
            continue
        if kept and haversine_nm_vec(lat[kept], lon[kept], lat[i], lon[i]).min() <= SAME_PORT_NM:
            continue
        kept.append(i)
        rank[i] = len(kept)
    return d.assign(rank=rank)[rank > 0]


def dev_table(world: World) -> pd.DataFrame:
    """The development nights' candidates with features."""
    return add_features(candidates(world, DEV_FROM, DEV_TO), world.nights)


def walk_forward(d: pd.DataFrame) -> pd.DataFrame:
    """Share of ship-nights with the true port in the first k, each week scored by a ranker
    fitted on nights at least 7 days older.
    """
    d = d[d["true_lat"].notna()]
    week, parts = pd.Timedelta(days=7), []
    for start in pd.date_range(DEV_FROM + 2 * week, DEV_TO, freq=week):
        test = d[(d["issued_at"] >= start) & (d["issued_at"] < start + week)]
        ranker = fit_ranker(d[d["issued_at"] < start - week])
        parts.append(test.assign(p=ranker.predict(test[FEATURES].astype(float))))
    d = pd.concat(parts)
    today = d[d["listed_today"]]
    lists = {
        "ranked": top_ports(d, d["p"]),
        "today": top_ports(today, np.where(today["place"] == -1, 1e6, -today["dist"])),
    }
    every = d["row"].unique()
    return pd.DataFrame(
        {
            name: {
                f"top {k}": t[t["rank"] <= k].groupby("row")["right"].max().reindex(every).mean()
                for k in (1, 3, 5)
            }
            for name, t in lists.items()
        }
    )


def main() -> None:
    """Command line: see the module docstring."""
    from analytics.eta_labels import _default_ais_query

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("extract", help="save daily spells and nights")
    ex.add_argument("first", type=pd.Timestamp)
    ex.add_argument("last", type=pd.Timestamp)
    sub.add_parser("walk-forward", help="score on the development nights")
    sub.add_parser("fit", help="fit the ranker on the development nights and save it")
    args = ap.parse_args()
    DATA.mkdir(parents=True, exist_ok=True)
    if args.cmd == "extract":
        days = pd.date_range(args.first, args.last, freq="D")
        parts = [extract(_default_ais_query, d) for d in days]
        name = f"{args.first:%Y%m%d}-{args.last:%Y%m%d}.pkl"
        pd.concat([p[0] for p in parts]).to_pickle(DATA / f"spells-{name}")
        pd.concat([p[1] for p in parts]).to_pickle(DATA / f"nights-{name}")
        log.info("%d days saved", len(days))
        return
    d = dev_table(load_world())
    log.info("%d ship-nights, %.1f candidates each", d["row"].nunique(), len(d) / d.row.nunique())
    if args.cmd == "walk-forward":
        print(walk_forward(d).round(4).to_string())
    else:
        fit_ranker(d).save_model(str(RANKER))
        log.info("saved %s", RANKER)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
