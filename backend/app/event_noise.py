"""Serve-time noise filters for stored ``ais_events`` rows.

Rows stored before the detector fixes (see ``analytics.detect``) are filtered when read until
``analytics.cleanup_noise`` has purged them. The filters live here, pure and free of any DB
handle, so the ``/events`` endpoint and the daily brief (``analytics.brief``) judge a stored
row identically instead of keeping two copies that drift. Callers fetch the rows and, for
gaps, the restart-cohort ``start_ts`` set (``GAP_COHORT_SQL``) with their own connection.
"""

from __future__ import annotations

import pandas as pd

from .reroutes import reroute_details_are_real

# Stored gap rows that share one start_ts with at least this many others are the collector
# restart emptying its vessel dict, not vessels going quiet (see analytics.detect). Rows
# written by the current detector carry ``others_heard`` in details and are never cohorts.
GAP_COHORT_MIN = 20

# Params: [cutoff, GAP_COHORT_MIN]. Returns the cohort start_ts values.
GAP_COHORT_SQL = (
    "SELECT start_ts FROM ais_events WHERE type = 'gap' AND start_ts >= ? "
    "GROUP BY start_ts HAVING count(*) >= ?"
)


def cohort_set(df: pd.DataFrame) -> set:
    """Turn the ``GAP_COHORT_SQL`` result into the set ``drop_noise`` expects."""
    return set() if df.empty else set(pd.to_datetime(df["start_ts"]))


def tidy_loiters(df: pd.DataFrame) -> pd.DataFrame:
    """Drop loiters at known ports and fold re-detections of one episode into one row.

    Mirrors ``analytics.detect.judge_loiter`` (position part) and ``merge_ongoing_events``
    for rows stored before ``analytics.cleanup_noise`` has run, within the fetched frame.
    """
    from analytics.detect import chain_events, merge_chain
    from analytics.waiting_zones import at_known_waiting_area

    loi = df[df["type"] == "loiter"]
    if loi.empty:
        return df
    waiting = at_known_waiting_area(loi["lat"].to_numpy(float), loi["lon"].to_numpy(float))
    loi = loi[~waiting]
    rows = loi.astype(object).where(loi.notna(), None).to_dict("records")
    merged = [merge_chain(c) if len(c) > 1 else c[0] for c in chain_events(rows)]
    out = pd.DataFrame(merged, columns=df.columns)
    rest = df[df["type"] != "loiter"]
    both = out if rest.empty else (rest if out.empty else pd.concat([rest, out]))
    return both.sort_values(["start_ts", "event_id"], ascending=[False, True], kind="stable")


def drop_noise(df: pd.DataFrame, cohorts: set) -> pd.DataFrame:
    """Drop stored noise from a frame of ``ais_events`` rows.

    Removes reroutes that are same-port "changes" ("NLRTM" -> "NLRTM BO") or AIS padding
    (per-event rule of ``app.reroutes``), gaps that are collector-restart cohorts (a
    ``start_ts`` in ``cohorts`` and no ``others_heard`` marker), loiters at known ports and
    their hourly re-detections.
    """
    if df.empty:
        return df
    is_rr = df["type"] == "reroute"
    if is_rr.any():
        ok = df.loc[is_rr, "details"].map(reroute_details_are_real)
        df = df.drop(index=ok.index[~ok])
    is_gap = df["type"] == "gap"
    if is_gap.any():
        stale = is_gap & pd.to_datetime(df["start_ts"]).isin(cohorts)
        current = df["details"].fillna("").str.contains('"others_heard"', regex=False)
        df = df[~(stale & ~current)]
    if (df["type"] == "loiter").any():
        df = tidy_loiters(df)
    return df
