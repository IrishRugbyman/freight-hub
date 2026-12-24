"""The next-port list, every night: tracks kept up to date, a weekly refit, a chance per port.

Runs in shadow (`freight-port-list.timer`). It writes only its own files, `data/port_list.duckdb`
and `data/port_list/live.json`, issues no ledger call and changes nothing served until
`app.runner_destination.SERVE_PORT_LIST` is turned on. The candidates, features and ranker are
`analytics.port_list`'s, which `docs/eta/PREREG-port-list.md` locks: change nothing there.

**Chance** (`prob`): that AIS sees the ship stop at this port next, within 7 days. The ranker only
learns from ships that did stop somewhere, so its raw score is too high for a ship at sea for
weeks. A small logistic fit on out-of-fold scores of **all** ships under way corrects it.

**Ports we cannot hear.** The ranker learns from stops AIS heard. For a ship bound for a port
without a receiver it names the stop we hear *after* it: Rotterdam for a ship that has just left
Rotterdam for Cork. Such a port, when the crew reports it, comes first and has no chance (NULL).

**With visits** (`USE_VISITS`, on since 2026-12-24), stops that only Global Fishing Watch saw count
too (`analytics.port_visits`), so such a port is ranked and gets a chance like any other. The test of
`docs/eta/PREREG-port-list-visits.md` passed, but not its condition for showing the chance of a port
we cannot hear: ``heard`` is false there, and `app.runner_destination` withholds the number.

    python -m analytics.port_list_nightly            # the nightly pass
    python -m analytics.port_list_nightly --refit    # and refit now, whatever the age
    python -m analytics.port_list_nightly --score    # how the saved lists did
"""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import lightgbm as lgb
import numpy as np
import pandas as pd
from app.common import write_atomic
from app.db import analytics_db_path, port_list_db_path

from analytics import port_list as pl
from analytics import port_visits as pv
from analytics.destination_resolver import _GAZETTEER, SAME_PORT_NM
from analytics.eta_arrival_prob import ridge_logit
from analytics.eta_destinations import MIN_STOPPED_VESSELS, OBSERVED_WINDOW_DAYS
from quant_lib.freight import haversine_nm_vec

log = logging.getLogger(__name__)

MODEL_FILE = pl.DATA / "live.json"

#: Learn from and list with the port visits of Global Fishing Watch as well as our own stops.
USE_VISITS = True
#: Tracks kept. The locked test's nights had up to 186 days of history.
HISTORY_DAYS = 190
#: Nights a ranker is fitted on, as in the locked test.
TRAIN_NIGHTS = 35
#: Weekly out-of-fold blocks for the chance and the check before a refit replaces the ranker.
FOLDS = 4
REFIT_DAYS = 7
TOP_K = 5
#: A night's next stops are all known after the 7-day window and the 2 h that make a stop.
_SETTLE = pl._MAX_LEAD + pl._PORT_MIN_DWELL_H * pl._HOUR
#: With visits: also until most ships have left and the visit is published.
_SETTLE_VISITS = _SETTLE + 8 * pd.Timedelta(days=1)
_DAY = pd.Timedelta(days=1)
_P_CLIP = 1e-4
#: Messages read to name a place, and how old a served time may be to go with tonight's list.
_NAME_TEXTS = 6
_SERVED_WITHIN = pd.Timedelta(hours=2)
#: No time beyond this is stored (`eta_serving._MAX_PRED_ETA_H`).
_MAX_H = 336.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS spells (
    mmsi BIGINT, sid DOUBLE, slow BOOLEAN, t0 TIMESTAMP, t1 TIMESTAMP, n BIGINT, lat DOUBLE,
    lon DOUBLE, segment VARCHAR, opens_day BOOLEAN, closes_day BOOLEAN, day TIMESTAMP);
CREATE TABLE IF NOT EXISTS nights (
    mmsi BIGINT, segment VARCHAR, heard TIMESTAMP, lat DOUBLE, lon DOUBLE, sog DOUBLE,
    draught DOUBLE, destination VARCHAR, lat0 DOUBLE, lon0 DOUBLE, issued_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS days_read (day TIMESTAMP PRIMARY KEY, read_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS next_ports (
    issued_at TIMESTAMP, mmsi BIGINT, rank INTEGER, target_id VARCHAR, target_name VARCHAR,
    target_type VARCHAR, target_lat DOUBLE, target_lon DOUBLE,
    prob DOUBLE,            -- chance AIS sees the ship stop there next, within 7 days;
                            -- NULL for the crew's port where AIS hears no ship stop
    score DOUBLE,           -- the ranker's own score, for ships that do stop
    reported_match BOOLEAN, gc_dist_nm DOUBLE, naive_h DOUBLE,
    eta_h DOUBLE,           -- the time served for that port the same night, if any
    ranker VARCHAR,
    heard BOOLEAN,          -- AIS hears ships stop there; NULL before 2026-12-24
    PRIMARY KEY (issued_at, mmsi, rank));
ALTER TABLE next_ports ADD COLUMN IF NOT EXISTS heard BOOLEAN;
"""


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def _insert(conn: duckdb.DuckDBPyConnection, table: str, df: pd.DataFrame) -> None:
    cols = [r[0] for r in conn.execute(f"DESCRIBE {table}").fetchall()]
    conn.register("_new", df[cols])
    conn.execute(f"INSERT INTO {table} SELECT * FROM _new")
    conn.unregister("_new")


def store_day(
    conn: duckdb.DuckDBPyConnection, day: pd.Timestamp, spells: pd.DataFrame, night: pd.DataFrame
) -> None:
    """Replace one day of tracks, in one transaction."""
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM spells WHERE day = ?", [day])
        conn.execute("DELETE FROM nights WHERE issued_at = ?", [day + pl.ISSUE_AT])
        _insert(conn, "spells", spells)
        _insert(conn, "nights", night)
        now = datetime.now(UTC).replace(tzinfo=None)
        conn.execute("INSERT OR REPLACE INTO days_read VALUES (?, ?)", [day, now])
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def update_store(conn: duckdb.DuckDBPyConnection, ais_query, now: pd.Timestamp) -> int:
    """Read the days since the last pass, that day included, and drop days past `HISTORY_DAYS`.

    The last day read was still running then, so it is read again. A gap of any length is filled.
    """
    today, oldest = now.normalize(), now.normalize() - HISTORY_DAYS * _DAY
    last = conn.execute("SELECT max(day) FROM days_read").fetchone()[0]
    first = oldest if last is None else max(oldest, min(pd.Timestamp(last), today))
    days = pd.date_range(first, today, freq="D")
    for day in days:
        store_day(conn, day, *pl.extract(ais_query, day))
    conn.execute("DELETE FROM spells WHERE day < ?", [oldest])
    conn.execute("DELETE FROM nights WHERE issued_at < ?", [oldest])
    conn.execute("DELETE FROM days_read WHERE day < ?", [oldest])
    return len(days)


def fleet_now(ais_query, now: pd.Timestamp) -> pd.DataFrame:
    """The last 6 h of every ship at ``now``, as `port_list.extract` reads them for a past night."""
    at, track_from = now.to_pydatetime(), (now - 3 * pl._HOUR).to_pydatetime()
    start = (now - 6 * pl._HOUR).to_pydatetime()
    night = pl.read_ais(ais_query, pl._NIGHT, [start, at, track_from, track_from])
    return night.assign(issued_at=now)


def load_world(
    conn: duckdb.DuckDBPyConnection,
    watched: pd.DataFrame,
    now: pd.Timestamp,
    fleet: pd.DataFrame | None = None,
    rivers: pd.DataFrame | None = None,
) -> pl.World:
    """What is known at ``now``, with the ships of ``fleet`` as tonight's.

    ``rivers``: `port_visits.river_ports`, to count the visits of Global Fishing Watch as stops.
    """
    spells = conn.execute("SELECT * FROM spells WHERE t0 <= ?", [now]).df()
    nights = conn.execute("SELECT * FROM nights WHERE issued_at < ?", [now]).df()
    if fleet is not None:
        nights = pd.concat([nights, fleet[nights.columns]], ignore_index=True)
    stops = pl.join_spells(spells)
    if rivers is not None:
        segments = nights.groupby("mmsi")["segment"].first()
        stops = pv.add_visits(stops, pv.load_visits(now), rivers, segments)
        return pv.world_with_visits(stops, nights, watched, now)
    stops, lat, lon, heads = pl.assign_places(stops, watched, now)
    return pl.World(stops, pl.under_way(nights, stops), lat, lon, heads, len(watched))


def rivers_at(conn: duckdb.DuckDBPyConnection, now: pd.Timestamp) -> pd.DataFrame:
    """`port_visits.river_ports` from what is known at ``now``."""
    spells = conn.execute("SELECT * FROM spells WHERE t0 <= ?", [now]).df()
    nights = conn.execute("SELECT * FROM nights WHERE issued_at < ?", [now]).df()
    return pv.river_ports(pv.load_visits(now), nights, pl.join_spells(spells))


def watched_ports() -> pd.DataFrame:
    """The ports of the ETA page, in the order the locked code reads them."""
    conn = duckdb.connect(str(analytics_db_path()), read_only=True)
    try:
        return conn.execute(
            "SELECT target_id, name, lat, lon, reach_nm FROM eta_targets "
            "WHERE target_type <> 'chokepoint' ORDER BY target_id"
        ).df()
    finally:
        conn.close()


def port_names(watched: pd.DataFrame) -> pd.DataFrame:
    """Id and name of every port by place id, in the order `port_list.assign_places` numbers them."""
    sea = pd.read_csv(_GAZETTEER).dropna(subset=["lat", "lon"]).sort_values("lat", kind="stable")
    sea = sea.assign(target_id="dest:" + sea["locode"].astype(str), target_type="destination")
    cols = ["target_id", "name", "target_type", "lat", "lon"]
    # Anchorage zones are named by their key: "tokyo_bay".
    plain = [n if n != n.lower() else n.replace("_", " ").title() for n in watched["name"]]
    known = watched.assign(target_type="port", name=plain)
    return pd.concat([known[cols], sea[cols]], ignore_index=True)


def names_crews_use(world: pl.World) -> dict[int, str]:
    """Name of each unwatched place, from the messages of the ships that stopped there.

    A stop takes the nearest seaport in the gazetteer, often a hamlet beside the port meant:
    Taboguilla, where the crews say Balboa. The port their `_NAME_TEXTS` commonest messages name
    most, within `SAME_PORT_NM`, is used instead.
    """
    v = world.nights[world.nights["next_place"].notna() & (world.nights["text"] != "")]
    v = v.drop_duplicates(["mmsi", "next_t0", "text"]).astype({"next_place": int})
    v = v[v["next_place"] >= world.n_watched]
    sent = v.groupby(["next_place", "text"]).agg(
        n=("mmsi", "nunique"), raw=("destination", "first")
    )
    sent = sent.reset_index().sort_values(["n", "text"], ascending=[False, True], kind="stable")
    votes: dict[int, Counter] = defaultdict(Counter)
    for r in sent.groupby("next_place").head(_NAME_TEXTS).itertuples():
        lat, lon = world.lat[r.next_place], world.lon[r.next_place]
        port = pl.resolve(r.raw, lat, lon)
        if port is not None:
            gap = haversine_nm_vec(np.array([port.lat]), np.array([port.lon]), lat, lon)[0]
            if gap <= SAME_PORT_NM:
                votes[r.next_place][port.name] += r.n
    return {p: c.most_common(1)[0][0] for p, c in votes.items() if c.most_common(1)[0][1] >= 2}


# ---------------------------------------------------------------------------
# Chance
# ---------------------------------------------------------------------------


def _chance_x(score, naive_h) -> np.ndarray:
    p = np.clip(np.asarray(score, dtype=float), _P_CLIP, 1.0 - _P_CLIP)
    logit, lead = np.log(p / (1.0 - p)), np.log1p(np.clip(np.asarray(naive_h, float), 0.0, _MAX_H))
    return np.column_stack([logit, lead, logit * lead, lead**2])


def fit_chance(score, naive_h, right) -> list[float]:
    """Weights of the logistic fit from the ranker's score and the distance in hours."""
    return ridge_logit(_chance_x(score, naive_h), np.asarray(right, dtype=float), 1.0).tolist()


def chance(weights: list[float], score, naive_h) -> np.ndarray:
    """Chance of a seen stop there next. Apply `share_out` where a ship's ports are together."""
    w = np.asarray(weights)
    return 1.0 / (1.0 + np.exp(-(w[0] + _chance_x(score, naive_h) @ w[1:])))


def share_out(prob: np.ndarray, row: np.ndarray) -> np.ndarray:
    """Scale down a ship's chances where they add to more than 1: it has one next port."""
    total = pd.Series(prob).groupby(np.asarray(row)).transform("sum").to_numpy()
    return prob / np.maximum(total, 1.0)


# ---------------------------------------------------------------------------
# Weekly refit
# ---------------------------------------------------------------------------


def out_of_fold(d: pd.DataFrame, end: pd.Timestamp, settle: pd.Timedelta = _SETTLE) -> pd.DataFrame:
    """The `TOP_K` ports of each ship-night in the `FOLDS` weeks to ``end``, never seen in the fit.

    Each week is ranked by a fit on the `TRAIN_NIGHTS` nights that had settled when it began.
    ``fold`` counts from the oldest week.
    """
    parts = []
    for k in range(FOLDS):
        start = end - (FOLDS - k) * 7 * _DAY
        test = d[(d["issued_at"] >= start) & (d["issued_at"] < start + 7 * _DAY)]
        until = start - settle
        train = d[(d["issued_at"] < until) & (d["issued_at"] >= until - TRAIN_NIGHTS * _DAY)]
        if test.empty or train["issued_at"].nunique() < TRAIN_NIGHTS // 2:
            continue
        score = pl.fit_ranker(train).predict(test[pl.FEATURES].astype(float))
        parts.append(pl.top_ports(test, score, k=TOP_K).assign(fold=k))
    if not parts:
        raise RuntimeError("not enough settled nights to check a refit")
    return pd.concat(parts, ignore_index=True)


def first_right(d: pd.DataFrame) -> float:
    """Share of ship-nights with a next stop whose first port is right."""
    first = d[(d["rank"] == 1) & d["true_lat"].notna()]
    return float(first["right"].mean())


def reliability(prob, right) -> list[dict]:
    """Stated chance against what happened, in tenths."""
    d = pd.DataFrame({"p": np.asarray(prob, float), "y": np.asarray(right, float)})
    g = d.groupby((d["p"] * 10).clip(upper=9.999).astype(int))
    return [
        {"lo": k / 10, "n": len(x), "stated": round(x.p.mean(), 3), "seen": round(x.y.mean(), 3)}
        for k, x in g
    ]


def refit(world: pl.World, now: pd.Timestamp) -> dict:
    """Fit the ranker and the chance on settled nights; raise if it no longer beats today's rule."""
    visits = "inside" in world.nights
    settle = _SETTLE_VISITS if visits else _SETTLE
    end = (now - settle).normalize()  # nights before this day have settled
    first = end - (FOLDS * 7 + TRAIN_NIGHTS + settle.ceil("D").days) * _DAY
    d = pl.add_features(pl.candidates(world, first, end - _DAY), world.nights)
    if visits:
        d = d[~d["row"].map(world.nights["inside"]).astype(bool)]
    oof = out_of_fold(d, end, settle)

    rule = d[d["listed_today"] & d["row"].isin(oof["row"])]
    rule = pl.top_ports(rule, np.where(rule["place"] == -1, 1e6, -rule["dist"]), k=1)
    settled = d.loc[d["row"].isin(oof["row"]) & d["true_lat"].notna(), "row"].nunique()
    rule_right = float(rule.loc[rule["true_lat"].notna(), "right"].sum() / settled)
    right = first_right(oof)

    # The chance is checked on the newest week with weights from the older ones, then refitted.
    newest = oof["fold"] == oof["fold"].max()
    held = []
    if (~newest).any():
        w = fit_chance(*(oof.loc[~newest, c] for c in ("score", "naive_h", "right")))
        new = oof[newest]
        p = share_out(chance(w, new["score"], new["naive_h"]), new["row"].to_numpy())
        held = reliability(p, new["right"])
    last = d[d["issued_at"] >= end - TRAIN_NIGHTS * _DAY]
    fit = {
        "fitted_at": now.isoformat(),
        "nights": [f"{last['issued_at'].min():%F}", f"{last['issued_at'].max():%F}"],
        "first_right": round(right, 4),
        "rule_first_right": round(rule_right, 4),
        "ship_nights": int(settled),
        "by_week": [round(first_right(x), 4) for _, x in oof.groupby("fold")],
        "reliability": held,
        "chance": fit_chance(oof["score"], oof["naive_h"], oof["right"]),
        "features": pl.FEATURES,
        "visits": visits,
        "ranker": pl.fit_ranker(last).model_to_string(),
    }
    report = {k: v for k, v in fit.items() if k not in ("ranker", "features", "chance")}
    log.info("refit: %s", json.dumps(report))
    if right <= rule_right:
        raise RuntimeError(
            f"refit refused: first port right {right:.1%}, today's rule {rule_right:.1%}"
        )
    return fit


def load_fit() -> dict | None:
    """The fit in use, None before the first one or if it was made for other features or stops."""
    try:
        fit = json.loads(MODEL_FILE.read_text())
    except FileNotFoundError:
        return None
    same = fit["features"] == pl.FEATURES and fit.get("visits", False) == USE_VISITS
    return fit if same else None


# ---------------------------------------------------------------------------
# Tonight's list
# ---------------------------------------------------------------------------


def recent_stops(conn: duckdb.DuckDBPyConnection, now: pd.Timestamp) -> pd.DataFrame:
    """Every stop heard in the `OBSERVED_WINDOW_DAYS` before ``now``, where the ship really lay."""
    since = now - OBSERVED_WINDOW_DAYS * _DAY
    return pl.join_spells(
        conn.execute("SELECT * FROM spells WHERE t0 BETWEEN ? AND ?", [since, now]).df()
    )


def is_heard(stops: pd.DataFrame, lat: float, lon: float) -> bool:
    """Whether AIS heard `MIN_STOPPED_VESSELS` ships stop here, as `eta_destinations` asks."""
    near = haversine_nm_vec(stops["lat"].to_numpy(float), stops["lon"].to_numpy(float), lat, lon)
    return stops.loc[near <= SAME_PORT_NM, "mmsi"].nunique() >= MIN_STOPPED_VESSELS


def unheard_first(top: pd.DataFrame, d: pd.DataFrame, stops: pd.DataFrame) -> pd.DataFrame:
    """Put the crew's port first, with no ``prob``, for ships bound where AIS hears no stop.

    ``top``: the ranked list with ``prob``. ``d``: every candidate, the crew's as ``place`` -1.
    """
    crew = d[d["place"] == -1]
    heard: dict[tuple, bool] = {}
    for at in set(zip(crew["p_lat"], crew["p_lon"], strict=True)):
        heard[at] = is_heard(stops, *at)
    deaf = [not heard[at] for at in zip(crew["p_lat"], crew["p_lon"], strict=True)]
    first = crew[deaf].assign(rank=0, prob=np.nan, score=np.nan)
    others = top[~(top["row"].isin(first["row"]) & (top["crew_match"] == 1))]
    out = pd.concat([first, others]).sort_values(["row", "rank"], kind="stable")
    out["rank"] = out.groupby("row").cumcount() + 1
    return out[out["rank"] <= TOP_K].reset_index(drop=True)


def build_list(
    world: pl.World,
    fit: dict,
    now: pd.Timestamp,
    names: pd.DataFrame,
    served: pd.DataFrame,
    heard_stops: pd.DataFrame,
) -> pd.DataFrame:
    """`TOP_K` ports for every ship under way at ``now``: the rows of `next_ports`.

    ``served``: tonight's `eta_predictions` (mmsi, target_lat, target_lon, eta_p50_h), whose time is
    kept for a port that is also there. ``heard_stops``: `recent_stops`.
    """
    c = pl.candidates(world, now, now)
    if c.empty:
        return pd.DataFrame()
    d = pl.add_features(c, world.nights)
    ranker = lgb.Booster(model_str=fit["ranker"])
    top = pl.top_ports(d, ranker.predict(d[pl.FEATURES].astype(float)), k=TOP_K)
    p = chance(fit["chance"], top["score"], top["naive_h"])
    top = top.assign(prob=share_out(p, top["row"].to_numpy())).reset_index(drop=True)
    if not fit.get("visits"):
        top = unheard_first(top, d, heard_stops)
    # The crew's port has no place id: it is the gazetteer's port at that very position.
    n_lat, n_lon = names["lat"].to_numpy(float), names["lon"].to_numpy(float)
    ids = [
        int(k) if k >= 0 else int(haversine_nm_vec(n_lat, n_lon, la, lo).argmin())
        for k, la, lo in zip(top["place"], top["p_lat"], top["p_lon"], strict=True)
    ]
    ports = list(zip(top["p_lat"], top["p_lon"], strict=True))
    heard = {at: is_heard(heard_stops, *at) for at in set(ports)}
    near = top[["mmsi", "p_lat", "p_lon"]].reset_index().merge(served, on="mmsi")
    at = (near[c].to_numpy(float) for c in ("p_lat", "p_lon", "target_lat", "target_lon"))
    near = near.assign(gap=haversine_nm_vec(*at))
    near = near[near["gap"] <= SAME_PORT_NM].sort_values("gap").drop_duplicates("index")
    return pd.DataFrame(
        {
            "issued_at": now,
            "mmsi": top["mmsi"],
            "rank": top["rank"],
            "target_id": names["target_id"].to_numpy()[ids],
            "target_name": names["name"].to_numpy()[ids],
            "target_type": names["target_type"].to_numpy()[ids],
            "target_lat": top["p_lat"],
            "target_lon": top["p_lon"],
            "prob": top["prob"],
            "score": top["score"],
            "reported_match": top["crew_match"] == 1,
            "gc_dist_nm": top["dist"],
            "naive_h": top["naive_h"].clip(upper=_MAX_H),
            "eta_h": near.set_index("index")["eta_p50_h"].reindex(top.index),
            "ranker": fit["fitted_at"],
            "heard": [heard[at] for at in ports],
        }
    )


def _served_etas(now: pd.Timestamp) -> pd.DataFrame:
    """The ETAs to ports issued within `_SERVED_WITHIN` of ``now``: an older time has run on."""
    conn = duckdb.connect(str(analytics_db_path()), read_only=True)
    try:
        return conn.execute(
            "SELECT mmsi, target_lat, target_lon, eta_p50_h FROM eta_predictions "
            "WHERE target_type <> 'chokepoint' AND eta_p50_h IS NOT NULL "
            "AND as_of BETWEEN ? AND ?",
            [now - _SERVED_WITHIN, now],
        ).df()
    finally:
        conn.close()


def score_saved(conn: duckdb.DuckDBPyConnection, watched: pd.DataFrame, now: pd.Timestamp) -> dict:
    """How the saved lists did, by week of issue, on nights that have settled. Ports only.

    With visits, the next stop may be one that only Global Fishing Watch saw, and a ship that was
    under way during a visit of its own is left out, as in the locked test.
    No error of a time is computed: `docs/eta/PREREG-gate.md` has the first look at those.
    """
    settle = _SETTLE_VISITS if USE_VISITS else _SETTLE
    saved = conn.execute("SELECT * FROM next_ports WHERE issued_at < ?", [now - settle]).df()
    if saved.empty:
        return {}
    # A list made without visits has no chance for a port we cannot hear, so it is not judged.
    judged = saved.groupby(["issued_at", "mmsi"])["prob"].transform(lambda p: p.notna().all())
    unheard = int((~judged & (saved["rank"] == 1)).sum())
    saved = saved[judged]
    stops = pl.join_spells(conn.execute("SELECT * FROM spells").df())
    ships = saved[["mmsi", "issued_at"]].drop_duplicates()
    if USE_VISITS:
        segments = conn.execute("SELECT mmsi, any_value(segment) FROM nights GROUP BY 1").fetchall()
        segments = pd.Series(dict(segments), dtype=object)
        stops = pv.add_visits(stops, pv.load_visits(now), rivers_at(conn, now), segments)
        own = ships.merge(stops.loc[stops["by_gfw"], ["mmsi", "t0", "t1"]], on="mmsi")
        own = own[(own["t0"] <= own["issued_at"]) & (own["t1"] >= own["issued_at"])]
        inside = pd.MultiIndex.from_frame(own[["mmsi", "issued_at"]])
        ships = ships[~pd.MultiIndex.from_frame(ships).isin(inside)]
    stops, *_ = pl.assign_places(stops, watched, now)
    ships = ships.assign(at=ships["issued_at"] + pl._MIN_LEAD).sort_values("at")
    truth = pd.merge_asof(
        ships,
        stops[["mmsi", "t0", "lat", "lon"]].sort_values("t0"),
        left_on="at",
        right_on="t0",
        by="mmsi",
        direction="forward",
        tolerance=pl._MAX_LEAD,
    ).rename(columns={"lat": "true_lat", "lon": "true_lon"})
    d = saved.merge(truth[["mmsi", "issued_at", "true_lat", "true_lon"]], on=["mmsi", "issued_at"])
    at = (d[c].to_numpy(float) for c in ("target_lat", "target_lon", "true_lat", "true_lon"))
    d["right"] = haversine_nm_vec(*at) <= SAME_PORT_NM
    stopped = d[d["true_lat"].notna()]
    week = stopped["issued_at"].dt.to_period("W").dt.start_time.dt.strftime("%F")
    listed = stopped.groupby([week, "mmsi", "issued_at"])["right"].max()
    return {
        "ship_nights": len(listed),
        "left_out_port_not_heard": unheard,
        "first_right": round(first_right(d), 4),
        "listed": round(float(listed.mean()), 4),
        "by_week": {k: round(first_right(g), 4) for k, g in stopped.groupby(week)},
        "reliability": reliability(d["prob"], d["right"]),
    }


def run(ais_query, now: pd.Timestamp | None = None, force_refit: bool = False) -> int:
    """The nightly pass. Returns the number of ships listed.

    A refit that fails keeps the fit in use, tonight's list is still saved, and the error is
    raised at the end so that the unit fails and sends its alert.
    """
    from analytics.eta_serving import feed_is_live

    now = now or pd.Timestamp(datetime.now(UTC).replace(tzinfo=None, microsecond=0))
    watched = watched_ports()
    path: Path = port_list_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(path))
    try:
        conn.execute(SCHEMA)
        log.info("%d days of tracks read", update_store(conn, ais_query, now))
        fit, failed = load_fit(), None
        live = feed_is_live(ais_query, now)
        rivers = rivers_at(conn, now) if USE_VISITS else None
        world = load_world(conn, watched, now, fleet_now(ais_query, now) if live else None, rivers)
        heard = recent_stops(conn, now)
        conn.close()  # the API reads this file: hold it only to write
        due = fit is None or now - pd.Timestamp(fit["fitted_at"]) >= REFIT_DAYS * _DAY - _DAY / 2
        if due or force_refit:
            try:
                fit = refit(world, now)
                MODEL_FILE.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(MODEL_FILE, json.dumps(fit))
            except Exception as exc:  # noqa: BLE001 - raised below, once the list is saved
                log.exception("refit failed, keeping the last fit")
                failed = exc
        ships = 0
        if not live:
            log.warning("AIS feed not live: no list tonight")
        elif fit is not None:
            names = port_names(watched)
            for place, name in names_crews_use(world).items():
                names.loc[place, "name"] = name
            rows = build_list(world, fit, now, names, _served_etas(now), heard)
            if rows.empty:
                raise RuntimeError("the feed is live but no ship got a list")
            conn = duckdb.connect(str(path))
            _insert(conn, "next_ports", rows)
            ships = rows["mmsi"].nunique()
            deaf = int((~rows.loc[rows["rank"] == 1, "heard"]).sum())
            log.info("%d ports listed for %d ships, %d bound unheard", len(rows), ships, deaf)
        if failed is not None:
            raise failed
        return ships
    finally:
        conn.close()


def main() -> None:
    """Command line: see the module docstring."""
    from analytics.eta_labels import _default_ais_query

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--refit", action="store_true", help="refit now, whatever the last fit's age")
    ap.add_argument("--score", action="store_true", help="only print how the saved lists did")
    args = ap.parse_args()
    if args.score:
        conn = duckdb.connect(str(port_list_db_path()), read_only=True)
        try:
            now = pd.Timestamp(datetime.now(UTC).replace(tzinfo=None))
            print(json.dumps(score_saved(conn, watched_ports(), now), indent=1))
        finally:
            conn.close()
        return
    run(_default_ais_query, force_refit=args.refit)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    main()
