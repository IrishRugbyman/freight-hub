"""Do port visits make the next-port list better? The one test of PREREG-port-list-visits.md.

Replays `port_list_nightly` night by night, without and with the visits of Global Fishing Watch:
a refit at the start of each week, then a list each night at 04:00 UTC, from what was known then.

    python -m analytics.port_list_visits_judge lists 2026-11-19   # one week, both versions
    python -m analytics.port_list_visits_judge judge              # once
    python -m analytics.port_list_visits_judge judge --trial      # on the trial week
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import duckdb
import pandas as pd
from app.db import port_list_db_path

from analytics import port_list as pl
from analytics import port_list_nightly as nightly
from analytics import port_visits as pv
from analytics.destination_resolver import SAME_PORT_NM
from analytics.port_list_judge import gain
from quant_lib.freight import haversine_nm_vec
from quant_lib.prereg import require_files, require_lock
from quant_lib.validation.multiple_testing import holm

log = logging.getLogger(__name__)

DOC = Path(__file__).resolve().parents[2] / "docs" / "eta" / "PREREG-port-list-visits.md"
_DAY = pd.Timedelta(days=1)
#: Judged weeks by first day; the last one is cut at `LAST_NIGHT`, whose stops GFW had complete.
WEEKS = [pd.Timestamp(d) for d in ("2026-11-19", "2026-11-26", "2026-12-03")]
LAST_NIGHT = pd.Timestamp("2026-12-05")
#: A week before the judged ones, to try the code on.
TRIAL = pd.Timestamp("2026-11-05")
#: How much worse the list may do where our own receivers heard the next stop.
MARGIN = 0.02
VERSIONS = ("without", "with")


def _file(week: pd.Timestamp):
    return pl.DATA / f"visits-judge-{week:%Y%m%d}.pkl"


def _open() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(port_list_db_path()), read_only=True)


def week_lists(week: pd.Timestamp) -> pd.DataFrame:
    """Both versions' lists for each night of the week, as `next_ports` rows with ``version``."""
    conn, watched = _open(), nightly.watched_ports()
    names, parts = nightly.port_names(watched), []
    served = pd.DataFrame(columns=["mmsi", "target_lat", "target_lon", "eta_p50_h"])
    start = week + pl.ISSUE_AT
    for version in VERSIONS:
        rivers = nightly.rivers_at(conn, start) if version == "with" else None
        fit = nightly.refit(nightly.load_world(conn, watched, start, rivers=rivers), start)
        for k in range(7):
            now = start + k * _DAY
            if now.normalize() > LAST_NIGHT:
                break
            fleet = conn.execute("SELECT * FROM nights WHERE issued_at = ?", [now]).df()
            world = nightly.load_world(conn, watched, now, fleet, rivers)
            heard = nightly.recent_stops(conn, now)
            rows = nightly.build_list(world, fit, now, names, served, heard)
            parts.append(rows.assign(version=version))
            log.info("%s %s: %d ships", version, f"{now:%F}", rows["mmsi"].nunique())
    return pd.concat(parts, ignore_index=True)


def truth(first: pd.Timestamp, last: pd.Timestamp, river_mouths: bool = True) -> pd.DataFrame:
    """Next stop of every ship under way, ours or GFW's, from all that is known today.

    Ships moving during a visit of their own are left out. ``true_lat`` is NaN where no stop is
    known within 7 days.
    """
    conn, watched, at = _open(), nightly.watched_ports(), first + pl.ISSUE_AT
    stops = pl.join_spells(conn.execute("SELECT * FROM spells").df())
    nights = conn.execute(
        "SELECT * FROM nights WHERE issued_at BETWEEN ? AND ?", [first, last + _DAY]
    ).df()
    rivers = nightly.rivers_at(conn, at)
    both = pv.add_visits(
        stops,
        pv.load_visits(),
        rivers if river_mouths else rivers.iloc[:0],
        nights.groupby("mmsi")["segment"].first(),
    )
    world = pv.world_with_visits(both, nights, watched, at)
    n = world.nights[~world.nights["inside"].astype(bool)]
    return n[["mmsi", "issued_at", "true_lat", "true_lon", "next_by_gfw"]]


def outcomes(lists: pd.DataFrame, seen: pd.DataFrame) -> pd.DataFrame:
    """Per ship-night with a known next stop: first port right, port listed, by version."""
    key = ["mmsi", "issued_at"]
    seen = seen[seen["true_lat"].notna()]
    d = lists.merge(seen, on=key)
    at = (d[c].to_numpy(float) for c in ("target_lat", "target_lon", "true_lat", "true_lon"))
    d["right"] = haversine_nm_vec(*at) <= SAME_PORT_NM
    out = seen.set_index(key)
    for v in VERSIONS:
        x = d[d["version"] == v]
        first = x[x["rank"] == 1].set_index(key)["right"]
        out[f"first_{v}"] = first.reindex(out.index).eq(True).astype(float)
        out[f"listed_{v}"] = x.groupby(key)["right"].max().reindex(out.index).eq(True).astype(float)
    crew = lists[(lists["version"] == "without") & (lists["rank"] == 1)].set_index(key)["prob"]
    out["unheard"] = crew.isna().reindex(out.index).eq(True)
    return out


def judge(weeks: list[pd.Timestamp]) -> dict:
    """The four hypotheses, and the figures published beside them."""
    lists = pd.concat([pd.read_pickle(_file(w)) for w in weeks], ignore_index=True)
    first, last = lists["issued_at"].min().normalize(), lists["issued_at"].max().normalize()
    seen = truth(first, last)
    o = outcomes(lists, seen)
    d_first, d_listed = o["first_with"] - o["first_without"], o["listed_with"] - o["listed_without"]
    ours = ~o["next_by_gfw"].astype(bool)
    tests = {
        "H1 first port": gain(d_first),
        "H2 listed": gain(d_listed),
        "H3 first port, next stop heard by us, margin added": gain(d_first[ours] + MARGIN),
        "H4 first port, crew's port not heard by us": gain(d_first[o["unheard"]]),
    }
    for t, p in zip(tests.values(), holm([t["p"] for t in tests.values()]), strict=True):
        t["p_holm"] = float(p)
        t["pass"] = bool(p < 0.05)
    cols = [f"{k}_{v}" for k in ("first", "listed") for v in VERSIONS]

    def share(x: pd.DataFrame) -> dict:
        return {"n": len(x)} | x[cols].mean().round(4).to_dict()

    plain = outcomes(lists, truth(first, last, river_mouths=False))
    # The chance is judged on every ship listed, stopped or not, as it is meant.
    p = lists[lists["version"] == "with"].merge(seen, on=["mmsi", "issued_at"])
    at = (p[c].to_numpy(float) for c in ("target_lat", "target_lon", "true_lat", "true_lon"))
    p["right"] = haversine_nm_vec(*at) <= SAME_PORT_NM
    deaf = lists[(lists["version"] == "without") & lists["prob"].isna()][["mmsi", "issued_at"]]
    to_deaf = p.merge(deaf.drop_duplicates(), on=["mmsi", "issued_at"])
    return {
        "tests": tests,
        "all": share(o),
        "next stop heard by us": share(o[ours]),
        "next stop seen by GFW only": share(o[~ours]),
        "crew's port not heard by us": share(o[o["unheard"]]),
        "river mouths left as they are": share(plain),
        "chance": nightly.reliability(p["prob"], p["right"]),
        "chance, crew's port not heard by us": nightly.reliability(
            to_deaf["prob"], to_deaf["right"]
        ),
    }


def main() -> None:
    """Command line: see the module docstring."""
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lists").add_argument("week", type=pd.Timestamp)
    sub.add_parser("judge").add_argument("--trial", action="store_true")
    args = ap.parse_args()
    if args.cmd == "lists":
        week_lists(args.week).to_pickle(_file(args.week))
        return
    if not args.trial:
        require_lock(DOC)
        require_files(DOC)
    print(json.dumps(judge([TRIAL] if args.trial else WEEKS), indent=1, default=float))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
