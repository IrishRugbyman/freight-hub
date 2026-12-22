"""The one look `docs/eta/PREREG-port-list.md` allows: does the ranked list beat today's?

python -m analytics.port_list_judge --dry-run   # counts only, no outcome read
python -m analytics.port_list_judge             # refuses unless the document is locked
"""

from __future__ import annotations

import argparse
import json
from datetime import timedelta
from pathlib import Path

import duckdb
import lightgbm as lgb
import numpy as np
import pandas as pd

from analytics import eta_arrival_prob as ap
from analytics import eta_gate, eta_ledger
from analytics import port_list as pl
from analytics.destination_resolver import SAME_PORT_NM
from quant_lib.freight import haversine_nm_vec
from quant_lib.prereg import require_files, require_lock
from quant_lib.validation.multiple_testing import holm

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "eta" / "PREREG-port-list.md"
OUT = pl.DATA / "judged.json"
KEY = ["mmsi", "issued_at"]
N_BOOT, SEED = 10_000, 20261222
#: No time is shown beyond this (`eta_serving._MAX_PRED_ETA_H`), so no error counts beyond it.
MAX_ETA_H = 336.0


def published_calls() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """The port calls behind the published score, with the chance each had, as `run` makes them.

    Also the position at issue of each ship-night, and the ports we watch.
    """
    from analytics.eta_labels import ANALYTICS_DB, _default_ais_query
    from analytics.eta_ledger_heard import OUT as HEARD
    from analytics.eta_ledger_heard import SIGNAL_RULE_FROM

    until = pd.Timestamp(json.loads(ap.PROB_FILE.read_text())["calls_until"], tz="UTC")
    conn = duckdb.connect(str(ANALYTICS_DB), read_only=True)
    try:
        targets = conn.execute(
            "SELECT target_id, lat, lon, reach_nm, true AS is_port FROM eta_destination_targets "
            "UNION ALL SELECT target_id, lat, lon, reach_nm, target_type <> 'chokepoint' "
            "FROM eta_targets"
        ).df()
        arrivals = conn.execute(eta_ledger._ALL_ARRIVALS).df()
    finally:
        conn.close()
    coords = {str(r.target_id): (float(r.lat), float(r.lon)) for r in targets.itertuples()}
    heard = json.loads(HEARD.read_text())["ledger_ids"]
    rows = eta_ledger._loader().load_scored("freight", since=SIGNAL_RULE_FROM, include_ids=heard)
    rows = rows[pd.to_datetime(rows["issued_at"], utc=True) <= until]
    through = pd.Timestamp(rows["scored_at"].max()) - timedelta(hours=2)
    calls = ap.settled_calls(rows, coords, through)
    oof = ap.walk_forward(calls, ap.features(calls, arrivals, _default_ais_query))
    pos = ap._tracks(calls, _default_ais_query)[[*KEY, "lat", "lon"]]
    return oof[oof["kind"] != "passage"], pos, targets[targets["is_port"]]


def served_hours(calls: pd.DataFrame) -> np.ndarray:
    """The time the gate serves for each call."""
    kept = eta_gate.kept_cases(eta_gate.load_gate())
    naive = calls["naive_h"].astype(float)
    chain = [
        eta_gate.source_of(k, h, kept) == eta_gate.CHAIN
        for k, h in zip(calls["kind"], naive, strict=True)
    ]
    return np.where(chain, calls["chain_h"].astype(float), naive)


def rank_calls(calls: pd.DataFrame) -> pd.DataFrame:
    """Today's list per ship-night, best first: the published chance, one port per 20 nm."""
    d = calls.assign(served_h=served_hours(calls), row=calls.groupby(KEY).ngroup())
    d = d.rename(columns={"target_lat": "p_lat", "target_lon": "p_lon"})
    d[["p_lat", "p_lon"]] = d[["p_lat", "p_lon"]].astype(float)
    return pl.top_ports(d, d["p"], k=50)


def new_list(nights: pd.DataFrame, today: pd.DataFrame, k: int):
    """The ranker's first ``k`` ports for each published ship-night, with a time for each.

    Second, the same ship-nights under today's rule before the ledger's thinning: the crew's port,
    else the nearest watched port ahead.

    ``nights`` is `KEY`. A ship the replay did not hold at 04:00 keeps today's list. A port that
    is also on today's list keeps the time served there, else distance / speed.
    """
    world = pl.load_world()
    first, last = nights["issued_at"].min().normalize(), nights["issued_at"].max().normalize()
    want = nights.assign(day=nights["issued_at"].dt.normalize())
    fleet = world.nights.assign(
        day=world.nights["issued_at"].dt.normalize(), row=world.nights.index
    )
    match = want.merge(fleet[["mmsi", "day", "row"]], on=["mmsi", "day"])
    c = pl.candidates(world, first, last)
    d = pl.add_features(c[c["row"].isin(match["row"])], world.nights)
    ranker = lgb.Booster(model_file=str(pl.RANKER))
    top = pl.top_ports(d, ranker.predict(d[pl.FEATURES].astype(float)), k=k)
    rule = d[d["listed_today"]]
    rule = pl.top_ports(rule, np.where(rule["place"] == -1, 1e6, -rule["dist"]), k=k)
    rule = rule[["row", "rank", "p_lat", "p_lon", "naive_h"]].merge(match[[*KEY, "row"]], on="row")
    top = top[["row", "rank", "p_lat", "p_lon", "naive_h"]].merge(match[[*KEY, "row"]], on="row")
    near = top.merge(today[[*KEY, "p_lat", "p_lon", "served_h"]], on=KEY, suffixes=("", "_t"))
    gap = haversine_nm_vec(
        *(near[c].to_numpy(float) for c in ("p_lat", "p_lon", "p_lat_t", "p_lon_t"))
    )
    near = near.assign(gap=gap)[gap <= SAME_PORT_NM].sort_values("gap", kind="stable")
    same = near.drop_duplicates([*KEY, "rank"]).set_index([*KEY, "rank"])["served_h"]
    top["served_h"] = same.reindex(pd.MultiIndex.from_frame(top[[*KEY, "rank"]])).to_numpy()
    top["served_h"] = top["served_h"].fillna(top["naive_h"])
    absent = nights.merge(match[KEY], on=KEY, how="left", indicator=True)
    absent = absent.loc[absent["_merge"] == "left_only", KEY]
    cols = [*KEY, "rank", "p_lat", "p_lon", "served_h"]
    kept = today.merge(absent, on=KEY)
    new = pd.concat([top[cols], kept.loc[kept["rank"] <= k, cols]], ignore_index=True)
    return new, rule.rename(columns={"naive_h": "served_h"})[cols]


def cut_to(ports: pd.DataFrame, sizes: pd.Series) -> pd.DataFrame:
    """``ports`` cut, per ship-night, to the number of ports in ``sizes``."""
    n = sizes.reindex(pd.MultiIndex.from_frame(ports[KEY])).to_numpy()
    return ports[ports["rank"].to_numpy() <= n]


def outcomes(ports: pd.DataFrame, truth: pd.DataFrame, k: int | None = None) -> pd.DataFrame:
    """Per ship-night of ``truth``: first port right, any listed port right, error of its time."""
    d = ports.merge(truth, on=KEY)
    d["right"] = (
        haversine_nm_vec(
            *(d[c].to_numpy(float) for c in ("p_lat", "p_lon", "true_lat", "true_lon"))
        )
        <= SAME_PORT_NM
    )
    first = d[d["rank"] == 1].set_index(KEY)
    listed = d if k is None else d[d["rank"] <= k]
    err = (first["served_h"].clip(upper=MAX_ETA_H) - first["actual_h"]).abs()
    return pd.DataFrame(
        {
            "right": first["right"].astype(float),
            "listed": listed.groupby(KEY)["right"].max().astype(float),
            "err_h": err,
            "right_6h": (first["right"] & (err <= 6.0)).astype(float),
        }
    )


def gain(diff: pd.Series) -> dict:
    """Mean paired difference, 95% interval and one-sided p, resampling ships."""
    g = diff.groupby(level="mmsi").agg(["sum", "size"]).to_numpy(float)
    rng = np.random.default_rng(SEED)
    means = np.empty(N_BOOT)
    for i in range(0, N_BOOT, 500):
        pick = rng.integers(0, len(g), (500, len(g)))
        s = g[pick].sum(axis=1)
        means[i : i + 500] = s[:, 0] / s[:, 1]
    lo, hi = np.percentile(means, [2.5, 97.5])
    p = (1 + int((means <= 0).sum())) / (N_BOOT + 1)
    return {"gain": round(float(diff.mean()), 4), "ci": [round(lo, 4), round(hi, 4)], "p": p}


def judge(dry_run: bool = False) -> dict:
    """Run the test. ``dry_run`` stops before the next stops are read."""
    if not dry_run:
        require_lock(DOC)
        require_files(DOC)
    calls, pos, watched = published_calls()
    today = rank_calls(calls)
    nights = calls[KEY].drop_duplicates()
    new, rule = new_list(nights, today, k=5)
    n_today = today.groupby(KEY).size()
    sizes = {
        "ship_nights": len(nights),
        "ships": int(nights["mmsi"].nunique()),
        "nights": int(nights["issued_at"].nunique()),
        "ports_listed_today": round(len(today) / len(nights), 2),
        "most_ports_listed_today": int(n_today.max()),
        "with_a_port_under_todays_rule": int(rule[KEY].drop_duplicates().shape[0]),
        "with_a_new_list": int(new[KEY].drop_duplicates().shape[0]),
    }
    if dry_run:
        return sizes
    from analytics.eta_labels import _default_ais_query

    stops = ap.port_stops(
        _default_ais_query,
        sorted({int(m) for m in calls["mmsi"]}),
        nights["issued_at"].min(),
        nights["issued_at"].max() + timedelta(days=ap.NEXT_CALL_DAYS),
        watched,
    )
    truth = ap.next_port_call(calls, stops)
    a, b = outcomes(today, truth), outcomes(cut_to(new, n_today), truth)
    # A ship with no port under the rule counts as wrong.
    r = outcomes(rule, truth).reindex(a.index)
    r[["right", "listed", "right_6h"]] = r[["right", "listed", "right_6h"]].fillna(0.0)
    tests = {
        "H1 first port right": gain(b["right"] - a["right"]),
        "H2 first port right, against today's rule": gain(b["right"] - r["right"]),
        "H3 true port listed, lists of equal length": gain(b["listed"] - a["listed"]),
        "H4 error of the first port's time, hours saved": gain(a["err_h"] - b["err_h"]),
    }
    for t, p in zip(tests.values(), holm([t["p"] for t in tests.values()]), strict=True):
        t["p_holm"] = float(p)
        t["passes"] = bool(p < 0.05)

    def summary(o: pd.DataFrame) -> dict:
        means = o[["right", "listed", "right_6h"]].mean().round(4).to_dict()
        return means | {
            "med_err_h": round(float(o["err_h"].median()), 2),
            "mean_err_h": round(float(o["err_h"].mean()), 2),
        }

    longer = {
        f"listed_with_{k}": round(float(outcomes(new, truth, k=k)["listed"].mean()), 4)
        for k in (1, 2, 3, 5)
    }
    where = truth.merge(pos, on=KEY).set_index(KEY)
    away = haversine_nm_vec(
        *(where[c].to_numpy(float) for c in ("lat", "lon", "true_lat", "true_lon"))
    )
    far = where.index[away > SAME_PORT_NM]
    out = sizes | {
        "ship_nights_scored": len(a),
        "tests": tests,
        "today": summary(a),
        "todays_rule": summary(r),
        "new": summary(b) | longer,
        "next_port_over_20nm_away": {
            "ship_nights": len(far),
            "today": summary(a.loc[a.index.isin(far)]),
            "new": summary(b.loc[b.index.isin(far)]),
        },
        "by_hours_to_the_stop": {
            str(band): {"n": len(i), "today": summary(a.loc[i]), "new": summary(b.loc[i])}
            for band, i in truth.set_index(KEY)
            .groupby(
                pd.cut(truth.set_index(KEY)["actual_h"], [0, 12, 24, 48, 96, 168]), observed=True
            )
            .groups.items()
        },
    }
    OUT.write_text(json.dumps(out, indent=1) + "\n")
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="counts only")
    print(json.dumps(judge(parser.parse_args().dry_run), indent=1))
