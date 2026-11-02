"""One-off cleanup of noisy historical ``reroute`` and ``spoof`` rows in ais_events.

Detection is incremental, so rows written before the 2026-11 detector fixes stay in the
table. This re-derives them with the *current* rules and deletes what no longer qualifies:

* ``reroute``: judged from the stored old/new destination (``app.reroutes``): same port
  after canonicalisation, padding-only differences, and A -> B -> A flaps go.
* ``spoof`` (position_jump): the AIS snapshots around each stored event are re-read (read
  only) and ``detect.gps_spoof_events`` is re-run on them; stored events it no longer emits
  (stale carry-forward catch-ups, common-vector feed artifacts) go.

Dry run by default (prints counts and examples, writes nothing). ``--apply`` copies the live
DB to the scratch file, deletes there, and promotes it atomically, exactly like build.py, so
the API keeps reading the live file throughout. Run it under the same lock as the batch jobs:

    cd ~/quant/freight/backend
    flock -w 3600 data/.analytics.lock .venv/bin/python -m analytics.cleanup_noise            # dry run
    flock -w 3600 data/.analytics.lock .venv/bin/python -m analytics.cleanup_noise --apply
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timedelta

import duckdb
import pandas as pd
from app.reroutes import flap_event_ids, reroute_details_are_real

from . import build
from .detect import gps_spoof_events

log = logging.getLogger(__name__)

# How far before a day's events the snapshots are read, to see how long a position was frozen.
_SPOOF_HISTORY = timedelta(hours=24)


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


def find_noise(adb: duckdb.DuckDBPyConnection, since: datetime | None) -> dict[str, set[str]]:
    """Ids to delete, by event type, for rows with start_ts >= ``since`` (None = all)."""
    where = "" if since is None else " AND start_ts >= ?"
    params = [] if since is None else [since]
    out: dict[str, set[str]] = {}
    for typ in ("reroute", "spoof"):
        ev = adb.execute(
            f"SELECT event_id, mmsi, start_ts, details FROM ais_events WHERE type = '{typ}'{where}",
            params,
        ).df()
        if typ == "reroute":
            out[typ] = noisy_reroute_ids(ev)
        else:
            ais = _connect_ais()
            try:
                out[typ] = noisy_spoof_ids(ev, ais)
            finally:
                ais.close()
    return out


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
        noise = find_noise(live, since)
        for typ, ids in noise.items():
            total = live.execute(
                "SELECT count(*) FROM ais_events WHERE type = ?"
                + ("" if since is None else " AND start_ts >= ?"),
                [typ] + ([] if since is None else [since]),
            ).fetchone()[0]
            log.info("%s: %d of %d rows are noise", typ, len(ids), total)
    finally:
        live.close()

    if not args.apply:
        log.info("dry run: nothing written. Re-run with --apply to delete.")
        return

    conn = build._open_analytics_scratch()
    try:
        for ids in noise.values():
            for i in range(0, len(ids), 1000):
                batch = sorted(ids)[i : i + 1000]
                conn.execute(
                    f"DELETE FROM ais_events WHERE event_id IN ({','.join('?' * len(batch))})",
                    batch,
                )
        conn.execute("CHECKPOINT")
    finally:
        conn.close()
    build._commit_scratch()
    log.info("cleanup applied")


if __name__ == "__main__":
    main()
