"""One-off cleanup of noisy historical ``reroute``, ``spoof``, ``gap`` and ``loiter`` rows.

Detection is incremental, so rows written before the 2026-11 detector fixes stay in the
table. This re-derives them with the *current* rules and deletes what no longer qualifies:

* ``reroute``: judged from the stored old/new destination (``app.reroutes``): same port
  after canonicalisation, padding-only differences, and A -> B -> A flaps go.
* ``spoof`` (position_jump): the AIS snapshots around each stored event are re-read (read
  only) and ``detect.gps_spoof_events`` is re-run on them; stored events it no longer emits
  (stale carry-forward catch-ups, common-vector feed artifacts) go.
* ``gap``: the whole fleet's snapshots around each stored gap are re-read and the current
  rule (``detect._assess_gap``) is re-applied as of the moment the gap was detected: silence
  measured from the last *heard* fix, not the last carried-forward row, and only where other
  vessels were being heard around the vessel and where it was heading. Nearly all stored
  gaps are collector-restart cohorts (every vessel not yet re-heard vanishes in the
  restart's snapshot) and go.
* ``loiter``: hourly re-detections of one ongoing episode are chained into one row (earliest
  id kept, span stretched to the union), then each episode is re-judged from its snapshots
  with ``detect.judge_loiter`` (known port or anchorage waiting areas, vessels declaring
  themselves moored or at anchor, and frozen carried-forward positions go).

Dry run by default (prints counts, reasons and examples, writes nothing). ``--apply`` copies
the live DB to the scratch file, edits there, and promotes it atomically, exactly like
build.py, so the API keeps reading the live file throughout. Run it under the same lock as
the batch jobs:

    cd ~/quant/freight/backend
    flock -w 3600 data/.analytics.lock .venv/bin/python -m analytics.cleanup_noise            # dry run
    flock -w 3600 data/.analytics.lock .venv/bin/python -m analytics.cleanup_noise --apply
"""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import duckdb
import pandas as pd
from app.reroutes import flap_event_ids, reroute_details_are_real

from . import build
from .detect import (
    CoverageIndex,
    _assess_gap,
    _loads,
    _Traces,
    chain_events,
    gps_spoof_events,
    judge_loiter,
    mark_fresh,
    merge_chain,
)

log = logging.getLogger(__name__)

# How far before a day's events the snapshots are read, to see how long a position was frozen.
_SPOOF_HISTORY = timedelta(hours=24)
# A gap is judged on the detector's 48 h of history before the moment it was detected.
_GAP_HISTORY = timedelta(hours=48)
# Loiter episodes are re-judged from their snapshots this many at a time (memory bound).
_LOITER_BATCH = 400
# Examples printed per type in the dry run.
_EXAMPLES = 5


def noisy_reroute_ids(events: pd.DataFrame) -> set[str]:
    """Event ids of stored reroute rows that fail the cleaned reroute definition."""
    if events.empty:
        return set()
    real = events["details"].map(reroute_details_are_real)
    drop = set(events.loc[~real, "event_id"].astype(str))
    good = events[real]
    rows = []
    for event_id, mmsi, ts, details in zip(
        good["event_id"], good["mmsi"], good["start_ts"], good["details"], strict=True
    ):
        d = json.loads(details)
        rows.append(
            (
                str(event_id),
                int(mmsi),
                pd.Timestamp(ts).to_pydatetime(),
                d.get("old_destination"),
                d.get("new_destination"),
            )
        )
    return drop | flap_event_ids(rows)


def noisy_spoof_ids(events: pd.DataFrame, ais: duckdb.DuckDBPyConnection) -> set[str]:
    """Event ids of stored spoof rows that the current detector no longer emits."""
    if events.empty:
        return set()
    drop: set[str] = set()
    days = pd.to_datetime(events["start_ts"]).dt.floor("D")
    for day, chunk in events.groupby(days):
        lo = day.to_pydatetime()
        hi = lo + timedelta(days=1)
        mmsis = sorted({int(m) for m in chunk["mmsi"]})
        snaps = ais.execute(
            "SELECT mmsi, snapshot_ts, lat, lon, sog, kind, segment, region "
            "FROM ais_snapshots WHERE snapshot_ts >= ? AND snapshot_ts < ? "
            f"AND mmsi IN ({','.join(str(m) for m in mmsis)}) ORDER BY mmsi, snapshot_ts",
            [lo - _SPOOF_HISTORY, hi],
        ).df()
        if snaps.empty:
            # No evidence either way: keep, never delete on missing data.
            continue
        snaps["snapshot_ts"] = pd.to_datetime(snaps["snapshot_ts"])
        kept = {e["event_id"] for e in gps_spoof_events(snaps)}
        # An event whose vessel has no snapshots in the window cannot be re-judged: keep it.
        judged = chunk[chunk["mmsi"].isin(snaps["mmsi"].unique())]
        drop |= set(judged["event_id"].astype(str)) - kept
    return drop


def judge_gaps(events: pd.DataFrame, ais: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """Re-apply the current gap rule to stored gap rows; ``{event_id: verdict}``.

    The verdict is ``"gap"`` (still a gap) or the reason it fails (``detect._assess_gap``).
    Each row is judged as of the moment it was detected (``start_ts + silence_hours``), on
    the whole fleet's snapshots, because "was anyone else heard nearby" needs everyone's
    fixes. Rows whose vessel has no snapshots left are not judged (kept).
    """
    out: dict[str, str] = {}
    if events.empty:
        return out
    ev = events.copy()
    ev["start_ts"] = pd.to_datetime(ev["start_ts"])
    ev["as_of"] = [
        s + timedelta(hours=float(_loads(d).get("silence_hours", 6.0)))
        for s, d in zip(ev["start_ts"], ev["details"], strict=True)
    ]
    days = ev["start_ts"].dt.floor("D")
    for _, chunk in ev.groupby(days):
        lo = chunk["as_of"].min() - _GAP_HISTORY
        hi = chunk["as_of"].max()
        df = ais.execute(
            "SELECT mmsi, snapshot_ts, lat, lon, sog, kind, segment, region "
            "FROM ais_snapshots WHERE snapshot_ts > ? AND snapshot_ts <= ?",
            [lo, hi],
        ).df()
        if df.empty:
            continue
        df["snapshot_ts"] = pd.to_datetime(df["snapshot_ts"])
        marked = mark_fresh(df)
        del df
        tr = _Traces(marked)
        index = CoverageIndex(marked)
        row_of = {int(m): i for i, m in enumerate(tr.mmsi)}
        for eid, mmsi, as_of in zip(chunk["event_id"], chunk["mmsi"], chunk["as_of"], strict=True):
            v = row_of.get(int(mmsi))
            if v is None:
                continue  # no evidence either way: keep
            _, reason = _assess_gap(tr, v, int(pd.Timestamp(as_of).as_unit("ns").value), index)
            out[str(eid)] = reason
    return out


def noisy_gap_ids(events: pd.DataFrame, ais: duckdb.DuckDBPyConnection) -> set[str]:
    """Event ids of stored gap rows the current detector would not emit."""
    return {eid for eid, verdict in judge_gaps(events, ais).items() if verdict != "gap"}


@dataclass
class LoiterPlan:
    """What cleaning the loiter rows does: ids to delete and rows to rewrite in place."""

    drop: set[str] = field(default_factory=set)
    update: list[dict] = field(default_factory=list)
    verdicts: Counter = field(default_factory=Counter)  # stored rows per verdict
    episodes: Counter = field(default_factory=Counter)  # distinct episodes per verdict
    judged: list[tuple[str, dict]] = field(default_factory=list)  # (verdict, merged row)


def plan_loiters(events: pd.DataFrame, ais: duckdb.DuckDBPyConnection) -> LoiterPlan:
    """Chain re-detections of one episode, then re-judge each episode from its snapshots.

    A chain that fails ``detect.judge_loiter`` is dropped whole; one that passes keeps its
    earliest row, rewritten to the union span, and drops the rest. Chains with no snapshots
    left to judge by are merged but never dropped.
    """
    plan = LoiterPlan()
    if events.empty:
        return plan
    rows = events.astype(object).where(events.notna(), None).to_dict("records")
    for r in rows:
        r["start_ts"] = pd.Timestamp(r["start_ts"]).to_pydatetime()
        r["end_ts"] = pd.Timestamp(r["end_ts"]).to_pydatetime()
    chains = sorted(chain_events(rows), key=lambda c: c[0]["start_ts"])
    merged = [merge_chain(c) if len(c) > 1 else c[0] for c in chains]
    for i in range(0, len(chains), _LOITER_BATCH):
        batch = merged[i : i + _LOITER_BATCH]
        spans = pd.DataFrame(
            {
                "ep": range(len(batch)),
                "mmsi": [int(m["mmsi"]) for m in batch],
                "lo": [m["start_ts"] for m in batch],
                "hi": [m["end_ts"] for m in batch],
            }
        )
        ais.register("loiter_spans", spans)
        try:
            fixes = ais.execute(
                "SELECT e.ep, a.snapshot_ts, a.lat, a.lon, a.sog, a.nav_status, a.region "
                "FROM loiter_spans e JOIN ais_snapshots a ON a.mmsi = e.mmsi "
                "AND a.snapshot_ts >= e.lo AND a.snapshot_ts <= e.hi "
                "WHERE a.snapshot_ts >= (SELECT min(lo) FROM loiter_spans) "
                "ORDER BY e.ep, a.snapshot_ts"
            ).df()
        finally:
            ais.unregister("loiter_spans")
        fixes["snapshot_ts"] = pd.to_datetime(fixes["snapshot_ts"])
        by_ep = {int(k): g.reset_index(drop=True) for k, g in fixes.groupby("ep")}
        for k, row in enumerate(batch):
            chain = chains[i + k]
            ids = {str(m["event_id"]) for m in chain}
            ep = by_ep.get(k)
            verdict = "no_snapshots" if ep is None else judge_loiter(ep)[1]
            plan.verdicts[verdict] += len(chain)
            plan.episodes[verdict] += 1
            plan.judged.append((verdict, row))
            if verdict in ("loiter", "no_snapshots"):
                plan.drop |= ids - {str(chain[0]["event_id"])}
                if len(chain) > 1:
                    plan.update.append(row)
            else:
                plan.drop |= ids
    return plan


def _connect_ais() -> duckdb.DuckDBPyConnection:
    import time

    for attempt in range(build._LOCK_RETRIES):
        try:
            return duckdb.connect(str(build.AIS_DB), read_only=True)
        except duckdb.IOException:
            if attempt == build._LOCK_RETRIES - 1:
                raise
            time.sleep(0.3)
    raise RuntimeError("unreachable")


@dataclass
class Plan:
    """Everything the cleanup would change."""

    drop: dict[str, set[str]] = field(default_factory=dict)
    update: list[dict] = field(default_factory=list)
    reasons: dict[str, Counter] = field(default_factory=dict)
    episodes: Counter = field(default_factory=Counter)


_EVENT_COLS = (
    "event_id, type, mmsi, mmsi2, start_ts, end_ts, lat, lon, region, kind, segment, details"
)


def find_plan(adb: duckdb.DuckDBPyConnection, since: datetime | None) -> Plan:
    """Ids to delete (by event type) and loiter rows to rewrite, for rows with start_ts >= since."""
    where = "" if since is None else " AND start_ts >= ?"
    params = [] if since is None else [since]
    plan = Plan()
    for typ in ("reroute", "spoof", "gap", "loiter"):
        ev = adb.execute(
            f"SELECT {_EVENT_COLS} FROM ais_events WHERE type = '{typ}'{where}", params
        ).df()
        if typ == "reroute":
            plan.drop[typ] = noisy_reroute_ids(ev)
            continue
        ais = _connect_ais()
        try:
            if typ == "spoof":
                plan.drop[typ] = noisy_spoof_ids(ev, ais)
            elif typ == "gap":
                verdicts = judge_gaps(ev, ais)
                plan.drop[typ] = {e for e, v in verdicts.items() if v != "gap"}
                plan.reasons[typ] = Counter(verdicts.values())
            else:
                lp = plan_loiters(ev, ais)
                plan.drop[typ] = lp.drop
                plan.update = lp.update
                plan.reasons[typ] = lp.verdicts
                plan.episodes = lp.episodes
        finally:
            ais.close()
    return plan


def find_noise(adb: duckdb.DuckDBPyConnection, since: datetime | None) -> dict[str, set[str]]:
    """Ids to delete, by event type, for rows with start_ts >= ``since`` (None = all)."""
    return find_plan(adb, since).drop


def _examples(live: duckdb.DuckDBPyConnection, typ: str, ids: set[str]) -> None:
    for eid in sorted(ids)[:_EXAMPLES]:
        row = live.execute(
            "SELECT mmsi, start_ts, end_ts, lat, lon, region, details FROM ais_events "
            "WHERE event_id = ?",
            [eid],
        ).fetchone()
        log.info("  e.g. %s %s %s", typ, eid, row)


def main() -> None:
    """CLI entry: dry run by default, ``--apply`` to delete."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="delete (default: dry run)")
    ap.add_argument("--days", type=int, default=None, help="only rows newer than N days")
    args = ap.parse_args()
    since = None if args.days is None else datetime.now() - timedelta(days=args.days)

    live = duckdb.connect(str(build.ANALYTICS_DB), read_only=True)
    try:
        plan = find_plan(live, since)
        for typ, ids in plan.drop.items():
            total = live.execute(
                "SELECT count(*) FROM ais_events WHERE type = ?"
                + ("" if since is None else " AND start_ts >= ?"),
                [typ] + ([] if since is None else [since]),
            ).fetchone()[0]
            log.info("%s: %d of %d rows are noise", typ, len(ids), total)
            if typ in plan.reasons:
                log.info("  verdicts: %s", dict(plan.reasons[typ].most_common()))
            if not args.apply:
                _examples(live, typ, ids)
        log.info(
            "loiter: %d episodes after chaining re-detections, by verdict: %s; %d surviving "
            "episodes are rewritten to their merged span",
            sum(plan.episodes.values()),
            dict(plan.episodes.most_common()),
            len(plan.update),
        )
    finally:
        live.close()

    if not args.apply:
        log.info("dry run: nothing written. Re-run with --apply to delete.")
        return

    conn = build._open_analytics_scratch()
    try:
        for ids in plan.drop.values():
            ordered = sorted(ids)
            for i in range(0, len(ordered), 1000):
                batch = ordered[i : i + 1000]
                conn.execute(
                    f"DELETE FROM ais_events WHERE event_id IN ({','.join('?' * len(batch))})",
                    batch,
                )
        for row in plan.update:
            conn.execute(
                "UPDATE ais_events SET start_ts = ?, end_ts = ?, lat = ?, lon = ?, details = ? "
                "WHERE event_id = ?",
                [
                    row["start_ts"],
                    row["end_ts"],
                    row["lat"],
                    row["lon"],
                    row["details"],
                    row["event_id"],
                ],
            )
        conn.execute("CHECKPOINT")
    finally:
        conn.close()
    build._commit_scratch()
    log.info("cleanup applied")


if __name__ == "__main__":
    main()
