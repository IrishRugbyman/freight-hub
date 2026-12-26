"""Daily brief: what changed in the last 24 h, ranked by deviation from a robust baseline.

A stage of the hourly ``analytics.build`` pass (the API never writes). It reads only tables the
build already maintains in ``freight_analytics.duckdb`` (``transit_events``, ``anchored_episodes``,
``fleet_density``, ``ais_events``) and writes ``brief_runs`` / ``brief_items`` beside them. It
touches no snapshot and holds a few hundred thousand rows at most, so it costs seconds.

Items
-----
- ``transits``     transits per chokepoint in the window (continuous spans, not raw fragments)
- ``queue``        mean number of vessels at anchor per anchorage zone over the window
- ``laden_share``  laden / (laden + ballast) per region, from the hourly fleet density
- ``events``       new reroute / sts / gap / loiter / spoof / dark_voyage events, after the same
                   serve-time noise filters ``/api/events`` applies (``app.event_noise``)

Baseline
--------
The same 24 h window shifted back 1..28 whole days (``BASELINE_DAYS``), so every baseline value
shares the time of day of the current one and the ~02:30 collector restart sits in all of them.
The summary is the **median and the scaled MAD** (1.4826 x MAD, a consistent sigma estimate for
normal data): a handful of outage days or one event-storm day cannot drag either. The sigma is
floored (Poisson ``sqrt(median)`` for counts, 3 points for a share) because a MAD of zero is
normal for small counts and would turn a +1 into an infinite z. Deviation is the robust z-score
``(value - median) / sigma`` and the raw delta; an item is a **signal** only when ``|z| >= 3`` and
the raw delta clears a per-metric minimum, so a quiet series cannot rank first on arithmetic.

Coverage gating
---------------
A transit drop caused by the collector being down or a receiver gap is not a signal. The hourly
fleet density counts one row per vessel per snapshot, so its hourly total is directly
``snapshots heard x vessels in them``; it falls when the collector is down (hours missing), when
it restarts (the dict empties and refills) or when receivers drop out. For every window:

- **cadence**: hourly buckets with any density row, out of 24;
- **vessel-snapshots**: the window total, against the median of the usable baseline windows.

The current window is *thin* when cadence < ``CADENCE_MIN`` or its vessel-snapshots fall below
``VESSELS_MIN_RATIO`` of the baseline median; then **every** item is published as ``coverage``
with the reason, never as a move. Baseline windows that are themselves thin (the 2026-08-05 to
2026-09-08 outage) are dropped from every baseline. Items tied to a region additionally fail as
``coverage`` when the region's own vessel-snapshots collapse below ``REGION_COLLAPSE_RATIO`` of its
baseline (with AIS alone a vanished region cannot be told apart from a dead receiver) or surge
above ``REGION_SURGE_RATIO`` (a receiver came online: the baseline is not comparable). A baseline
window counts for a regional item only if the region was itself heard in it. Series whose
definition changed (``COMPARABLE_SINCE``; gaps count only ``others_heard`` rows) or that began
recently only use the days they existed, and stay ``no_baseline`` below ``MIN_BASELINE_DAYS`` usable days.
Windows heard on the ship feed before ``FEED_SINCE`` are no baseline for one heard after it: the
first days on the new feed read as moves (Singapore 242 transits against 93, 2026-12-26).
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
from app.common import FEED_SINCE, TRANSITS_WITHHELD

log = logging.getLogger(__name__)

# --- tunables (one place, committed; the tests pin their behaviour) -------------------------

WINDOW_H = 24
BASELINE_DAYS = 28
MIN_BASELINE_DAYS = 14  # usable baseline windows needed before an item can be judged
MAD_SCALE = 1.4826  # scaled MAD estimates sigma for normal data
SIGNAL_Z = 3.0

CADENCE_MIN = 22 / 24  # hourly buckets present; one missing bucket is tolerated, two are not
VESSELS_MIN_RATIO = 0.8  # window vessel-snapshots vs the usable baseline median
REGION_COLLAPSE_RATIO = 0.25
REGION_SURGE_RATIO = 3.0  # a region heard this much MORE than usual: coverage grew, not traffic
MIN_REGION_BASE = 48.0  # region vessel-snapshots per window to count as "heard" (~1/3 vessel-day)
MIN_CLASSIFIED = 50.0  # laden + ballast vessel-snapshots needed for a laden share

# Per-metric: smallest raw |delta| that can be a signal, and the sigma floor.
MIN_DELTA = {"transits": 3.0, "queue": 3.0, "laden_share": 0.05, "events": 3.0}
SHARE_SIGMA_FLOOR = 0.03

# Event series whose stored history is not comparable before a date. A series is only judged
# against windows on or after it. ``gap`` needs no entry: its current definition is marked in the
# rows (``others_heard``), so its history starts at the first marked row.
COMPARABLE_SINCE = {
    # Level shift seen on the live table: ~290-660 sts/day through 2026-10-30, 36-60/day from
    # 2026-10-31, with no change to analytics.detect.sts_candidates since 2026-06-19. Cause not
    # established (carried-forward pairs ending with the collector change is the leading
    # suspect); until it is, the old level must not serve as a baseline for the new one.
    "sts": datetime(2026, 10, 31),
}

EVENT_TYPES = ("reroute", "sts", "gap", "loiter", "spoof", "dark_voyage")
EVENT_LABELS = {
    "reroute": "Reroutes",
    "sts": "Ship-to-ship candidates",
    "gap": "AIS gaps",
    "loiter": "Loitering",
    "spoof": "Position jumps (spoof)",
    "dark_voyage": "Dark voyages",
}

STATUS_ORDER = {"signal": 0, "normal": 1, "no_baseline": 2, "coverage": 3}
KEEP_DAYS = 60  # brief history kept in the table

BRIEF_SCHEMA = """
CREATE TABLE IF NOT EXISTS brief_runs (
    as_of           TIMESTAMP PRIMARY KEY,
    generated_ts    TIMESTAMP,
    window_start    TIMESTAMP,
    window_end      TIMESTAMP,
    baseline_days   INTEGER,
    usable_days     INTEGER,
    cov_cadence     DOUBLE,
    cov_ratio       DOUBLE,
    cov_ok          BOOLEAN,
    cov_reason      VARCHAR,
    n_signal        INTEGER,
    n_suppressed    INTEGER
);

CREATE TABLE IF NOT EXISTS brief_items (
    as_of           TIMESTAMP,
    rank            INTEGER,
    kind            VARCHAR,
    key             VARCHAR,
    label           VARCHAR,
    unit            VARCHAR,
    value           DOUBLE,
    baseline_median DOUBLE,
    baseline_sigma  DOUBLE,
    n_baseline      INTEGER,
    delta           DOUBLE,
    z               DOUBLE,
    status          VARCHAR,
    direction       VARCHAR,
    reason          VARCHAR,
    cov_region      DOUBLE,
    details         VARCHAR,
    PRIMARY KEY (as_of, kind, key)
);
"""

LATEST_RUN_SQL = (
    "SELECT as_of, generated_ts, window_start, window_end, baseline_days, usable_days, "
    "       cov_cadence, cov_ratio, cov_ok, cov_reason, n_signal, n_suppressed "
    "FROM brief_runs ORDER BY as_of DESC LIMIT 1"
)
ITEMS_SQL = (
    "SELECT rank, kind, key, label, unit, value, baseline_median, baseline_sigma, n_baseline, "
    "       delta, z, status, direction, reason, cov_region, details "
    "FROM brief_items WHERE as_of = ? ORDER BY rank"
)


# --- pure statistics ------------------------------------------------------------------------


@dataclass(frozen=True)
class Baseline:
    """Robust summary of a trailing baseline."""

    median: float
    sigma: float
    n: int


def baseline_stats(values: Sequence[float], sigma_floor: float) -> Baseline | None:
    """Median and floored scaled-MAD sigma of ``values``; None when there are none."""
    arr = np.asarray([v for v in values if v is not None and math.isfinite(v)], dtype=float)
    if arr.size == 0:
        return None
    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med)))
    return Baseline(med, max(MAD_SCALE * mad, sigma_floor), int(arr.size))


def count_sigma_floor(median: float) -> float:
    """Poisson sigma floor for a count series: sqrt of the median, at least 1."""
    return math.sqrt(max(median, 1.0))


def deviation(value: float, base: Baseline) -> tuple[float, float]:
    """(raw delta, robust z) of ``value`` against ``base``."""
    delta = value - base.median
    return delta, delta / base.sigma


# --- coverage -------------------------------------------------------------------------------


@dataclass(frozen=True)
class WindowCoverage:
    """How well the feed was heard in one 24 h window."""

    hours: int  # hourly buckets with any fleet_density row, out of WINDOW_H
    vessels: float  # vessel-snapshots in the window (all regions)

    @property
    def cadence(self) -> float:
        """Share of the window's hourly buckets that were heard."""
        return self.hours / WINDOW_H


@dataclass(frozen=True)
class CoverageVerdict:
    """Whether the current window can support claims about moves."""

    ok: bool
    cadence: float
    ratio: float | None  # current vessel-snapshots / usable baseline median
    reason: str | None
    usable: tuple[bool, ...]  # per baseline window (index 0 = 1 day back)


def assess_coverage(cur: WindowCoverage, base: Sequence[WindowCoverage]) -> CoverageVerdict:
    """Gate the current window and mark which baseline windows are usable.

    A baseline window is usable when its cadence is at least ``CADENCE_MIN`` and its
    vessel-snapshots are at least ``VESSELS_MIN_RATIO`` of the median of the cadence-passing
    windows (two passes, so an outage does not drag the reference it is judged against).
    """
    ref_pool = [c.vessels for c in base if c.cadence >= CADENCE_MIN]
    ref = float(np.median(ref_pool)) if ref_pool else 0.0
    usable = tuple(
        c.cadence >= CADENCE_MIN and ref > 0 and c.vessels >= VESSELS_MIN_RATIO * ref for c in base
    )
    ref_usable = [c.vessels for c, u in zip(base, usable, strict=True) if u]
    ref_final = float(np.median(ref_usable)) if ref_usable else 0.0
    ratio = cur.vessels / ref_final if ref_final > 0 else None

    reason = None
    if cur.cadence < CADENCE_MIN:
        reason = (
            f"AIS feed incomplete: {cur.hours} of {WINDOW_H} hourly buckets heard "
            f"(collector down or restarting)"
        )
    elif ratio is None:
        reason = "no usable baseline window to judge the feed against"
    elif ratio < VESSELS_MIN_RATIO:
        reason = (
            f"AIS feed thin: {ratio:.2f}x the usual vessel-snapshots "
            f"(receiver gap or collector restart)"
        )
    return CoverageVerdict(reason is None, cur.cadence, ratio, reason, usable)


# --- items ----------------------------------------------------------------------------------


@dataclass
class ItemSeries:
    """One quantity measured over the current window and each baseline window.

    ``values[0]`` is the current window, ``values[k]`` the same window k days earlier; None
    where it could not be measured (too few classified vessels, say).
    """

    kind: str
    key: str
    label: str
    unit: str
    values: list[float | None]
    sigma_floor: float | None = None  # None -> Poisson floor from the median
    first_seen: datetime | None = None  # series did not exist before this instant
    region: str | None = None  # region whose own coverage must hold
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class BriefItem:
    """A judged item, ready to store and serve."""

    kind: str
    key: str
    label: str
    unit: str
    value: float | None
    baseline_median: float | None
    baseline_sigma: float | None
    n_baseline: int
    delta: float | None
    z: float | None
    status: str  # signal | normal | no_baseline | coverage
    direction: str | None  # up | down for a signal
    reason: str | None
    cov_region: float | None
    details: dict


@dataclass(frozen=True)
class BriefContext:
    """Window geometry and coverage shared by all items."""

    window_starts: tuple[datetime, ...]  # index k = window k days back
    verdict: CoverageVerdict
    region_vessels: dict[str, tuple[float, ...]]  # per region, index k as above
    new_feed: bool = False  # days before FEED_SINCE were left out of the baseline


def drop_other_feed(
    covs: Sequence[WindowCoverage], starts: Sequence[datetime]
) -> tuple[list[WindowCoverage], bool]:
    """Count windows from before ``FEED_SINCE`` as unheard, once the current one is past it.

    Also returns whether any was dropped.
    """
    if starts[0] < FEED_SINCE:
        return list(covs), False
    kept = [
        c if s >= FEED_SINCE else WindowCoverage(0, 0.0) for c, s in zip(covs, starts, strict=True)
    ]
    return kept, starts[-1] < FEED_SINCE


def _region_pool(region: str | None, ctx: BriefContext) -> list[int]:
    """Baseline windows (index k >= 1) in which the region was itself heard at all.

    A region whose receiver came online last week has long stretches of zero vessels that are
    well-covered globally; counting them as "no transits" would make every transit there a
    surge. Items without a region use every globally usable window.
    """
    arr = ctx.region_vessels.get(region) if region else None
    return [
        k + 1
        for k, ok in enumerate(ctx.verdict.usable)
        if ok and (region is None or (arr is not None and arr[k + 1] >= MIN_REGION_BASE))
    ]


def _region_ratio(region: str | None, ctx: BriefContext) -> float | None:
    """Region vessel-snapshots now vs the median of the windows it was heard in, if any."""
    if region is None or region not in ctx.region_vessels:
        return None
    arr = ctx.region_vessels[region]
    pool = [arr[k] for k in _region_pool(region, ctx)]
    return arr[0] / float(np.median(pool)) if pool else None


def judge_item(s: ItemSeries, ctx: BriefContext) -> BriefItem:
    """Turn a measured series into a status, applying coverage gating before any z-score."""
    cur = s.values[0]
    usable_vals: list[float] = []
    for k in _region_pool(s.region, ctx):
        v = s.values[k] if k < len(s.values) else None
        if v is None:
            continue
        if s.first_seen is not None and ctx.window_starts[k] < s.first_seen:
            continue
        usable_vals.append(v)

    med = float(np.median(usable_vals)) if usable_vals else None
    floor = s.sigma_floor if s.sigma_floor is not None else count_sigma_floor(med or 0.0)
    base = baseline_stats(usable_vals, floor)
    delta = z = None
    if cur is not None and base is not None:
        delta, z = deviation(cur, base)
    region_ratio = _region_ratio(s.region, ctx)

    def make(status, reason=None, direction=None):
        return BriefItem(
            s.kind,
            s.key,
            s.label,
            s.unit,
            cur,
            None if base is None else base.median,
            None if base is None else base.sigma,
            0 if base is None else base.n,
            delta,
            z,
            status,
            direction,
            reason,
            region_ratio,
            s.details,
        )

    if not ctx.verdict.ok:
        return make("coverage", ctx.verdict.reason)
    if region_ratio is not None and region_ratio < REGION_COLLAPSE_RATIO:
        return make(
            "coverage",
            f"region heard at {region_ratio:.2f}x its usual level: AIS alone cannot tell a "
            f"vanished region from a dead receiver",
        )
    if region_ratio is not None and region_ratio > REGION_SURGE_RATIO:
        return make(
            "coverage",
            f"region heard at {region_ratio:.1f}x its usual level: a receiver came online or "
            f"moved, so the baseline is not comparable",
        )
    if cur is None:
        return make("no_baseline", "too few classified vessels in the window")
    if base is None or base.n < MIN_BASELINE_DAYS:
        n = 0 if base is None else base.n
        days = "baseline days on the new ship feed" if ctx.new_feed else "baseline days"
        return make("no_baseline", f"{n} usable {days}, {MIN_BASELINE_DAYS} needed")
    if abs(z) >= SIGNAL_Z and abs(delta) >= MIN_DELTA[s.kind]:
        return make("signal", direction="up" if delta > 0 else "down")
    return make("normal")


def rank_items(items: Sequence[BriefItem]) -> list[BriefItem]:
    """Signals first by |z|, then normal, then unjudged, then coverage-suppressed."""
    return sorted(
        items,
        key=lambda i: (STATUS_ORDER[i.status], -(abs(i.z) if i.z is not None else 0.0), i.key),
    )


# --- measurement from the analytics tables --------------------------------------------------


def window_ends(as_of: datetime) -> list[datetime]:
    """Window end instants: now, then 1..BASELINE_DAYS whole days earlier."""
    return [as_of - timedelta(days=k) for k in range(BASELINE_DAYS + 1)]


def _bucket_hours(end: datetime) -> pd.DatetimeIndex:
    return pd.date_range(end=pd.Timestamp(end).floor("h"), periods=WINDOW_H, freq="h")


def _merged_spans(
    conn: duckdb.DuckDBPyConnection,
    table: str,
    zone: str,
    start: str,
    end: str,
    gap_h: float,
    since: datetime,
    extra: tuple[str, ...],
) -> pd.DataFrame:
    """Continuous spans from the sliding-window fragment chains, merged in DuckDB.

    The hourly job stores one continuous transit or anchoring as many overlapping closed
    fragments, so raw rows would inflate every count (same gaps-and-islands merge as the
    ``/api/analytics`` congestion endpoints). Rows with segment 'Small' (inland barges) are out.
    """
    cols = ", ".join(extra)
    aggs = ", ".join(f"any_value({c}) AS {c}" for c in extra)
    return conn.execute(
        f"""
        WITH frags AS (
            SELECT mmsi, {zone} AS zone, {start} AS start_ts, {end} AS end_ts, {cols}
            FROM {table} WHERE {end} >= ? AND segment != 'Small'
        ), ordered AS (
            SELECT *, max(end_ts) OVER (PARTITION BY mmsi, zone ORDER BY start_ts
                   ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prev_max_end
            FROM frags
        ), flagged AS (
            SELECT *, CASE WHEN prev_max_end IS NULL
                           OR start_ts > prev_max_end + INTERVAL {int(gap_h * 3600)} SECOND
                      THEN 1 ELSE 0 END AS new_span FROM ordered
        ), spanned AS (
            SELECT *, sum(new_span) OVER (PARTITION BY mmsi, zone ORDER BY start_ts
                   ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS span_id FROM flagged
        )
        SELECT mmsi, zone, min(start_ts) AS start_ts, max(end_ts) AS end_ts,
               {aggs}
        FROM spanned GROUP BY mmsi, zone, span_id
        """,
        [since],
    ).df()


def _count_in_windows(starts: np.ndarray, ends: Sequence[datetime]) -> list[float]:
    """Count sorted event instants in each (end - 24 h, end] window."""
    out = []
    for e in ends:
        hi = np.datetime64(pd.Timestamp(e).to_datetime64())
        lo = np.datetime64((pd.Timestamp(e) - timedelta(hours=WINDOW_H)).to_datetime64())
        out.append(
            float(np.searchsorted(starts, hi, side="right") - np.searchsorted(starts, lo, "right"))
        )
    return out


def _density_frames(conn: duckdb.DuckDBPyConnection, since: datetime) -> pd.DataFrame:
    df = conn.execute(
        "SELECT ts AS hour, region, sum(laden_count) AS laden, sum(ballast_count) AS ballast, "
        "       sum(unknown_count) AS unknown "
        "FROM fleet_density WHERE ts >= ? AND segment != 'Small' GROUP BY ts, region",
        [since],
    ).df()
    if not df.empty:
        df["hour"] = pd.to_datetime(df["hour"])
        df["total"] = df["laden"] + df["ballast"] + df["unknown"]
    return df


def measure_coverage(
    dens: pd.DataFrame, ends: Sequence[datetime]
) -> tuple[list[WindowCoverage], dict[str, tuple[float, ...]]]:
    """Per window: global cadence and vessel-snapshots; per region: vessel-snapshots."""
    if dens.empty:
        return [WindowCoverage(0, 0.0) for _ in ends], {}
    tot = dens.groupby("hour")["total"].sum()
    reg = dens.pivot_table(index="hour", columns="region", values="total", aggfunc="sum")
    covs: list[WindowCoverage] = []
    reg_rows: list[pd.Series] = []
    for e in ends:
        idx = _bucket_hours(e)
        t = tot.reindex(idx)
        covs.append(WindowCoverage(int(t.notna().sum()), float(t.fillna(0).sum())))
        reg_rows.append(reg.reindex(idx).fillna(0).sum())
    region_vessels = {
        str(r): tuple(float(row.get(r, 0.0)) for row in reg_rows) for r in reg.columns
    }
    return covs, region_vessels


def _first_seen(
    conn: duckdb.DuckDBPyConnection, table: str, key: str, col: str
) -> dict[str, datetime]:
    """Earliest ``col`` per ``key`` over the whole table (the series cannot be older)."""
    df = conn.execute(f"SELECT {key} AS k, min({col}) AS t FROM {table} GROUP BY {key}").df()
    return {str(r.k): pd.Timestamp(r.t).to_pydatetime() for r in df.itertuples()}


def _transit_series(
    conn: duckdb.DuckDBPyConnection, ends: Sequence[datetime], since: datetime
) -> list[ItemSeries]:
    spans = _merged_spans(
        conn,
        "transit_events",
        "chokepoint",
        "entered_ts",
        "exited_ts",
        2.0,
        since,
        ("kind", "direction", "laden"),
    )
    if spans.empty:
        return []
    spans["start_ts"] = pd.to_datetime(spans["start_ts"])
    first = _first_seen(conn, "transit_events", "chokepoint", "entered_ts")
    out = []
    for cp, grp in spans.groupby("zone"):
        if cp in TRANSITS_WITHHELD:
            continue
        starts = np.sort(grp["start_ts"].to_numpy())
        cur = grp[grp["start_ts"] > ends[0] - timedelta(hours=WINDOW_H)]
        by_dir = cur["direction"].value_counts().to_dict()
        out.append(
            ItemSeries(
                "transits",
                str(cp),
                f"{cp} transits",
                "transits",
                _count_in_windows(starts, ends),
                first_seen=first.get(str(cp)),
                region=str(cp),
                details={"by_direction": {str(k): int(v) for k, v in by_dir.items()}},
            )
        )
    return out


def _queue_series(
    conn: duckdb.DuckDBPyConnection, ends: Sequence[datetime], since: datetime
) -> list[ItemSeries]:
    from .detect import _EPISODE_GAP_H

    spans = _merged_spans(
        conn, "anchored_episodes", "zone", "start_ts", "end_ts", _EPISODE_GAP_H, since, ("kind",)
    )
    if spans.empty:
        return []
    spans["start_ts"] = pd.to_datetime(spans["start_ts"])
    spans["end_ts"] = pd.to_datetime(spans["end_ts"])
    first = _first_seen(conn, "anchored_episodes", "zone", "start_ts")
    out = []
    for zone, grp in spans.groupby("zone"):
        st = np.sort(grp["start_ts"].to_numpy())
        en = np.sort(grp["end_ts"].to_numpy())
        vals = []
        for e in ends:
            t = _bucket_hours(e).to_numpy()
            conc = np.searchsorted(st, t, side="right") - np.searchsorted(en, t, side="left")
            vals.append(float(conc.mean()))
        out.append(
            ItemSeries(
                "queue",
                str(zone),
                f"{zone} anchorage queue",
                "vessels at anchor",
                vals,
                first_seen=first.get(str(zone)),
            )
        )
    return out


def _laden_series(
    conn: duckdb.DuckDBPyConnection, dens: pd.DataFrame, ends: Sequence[datetime]
) -> list[ItemSeries]:
    if dens.empty:
        return []
    first = _first_seen(conn, "fleet_density", "region", "ts")
    out = []
    for region, grp in dens.groupby("region"):
        g = grp.set_index("hour")
        vals: list[float | None] = []
        for e in ends:
            w = g.reindex(_bucket_hours(e)).dropna(subset=["laden"])
            n = float(w["laden"].sum() + w["ballast"].sum())
            vals.append(float(w["laden"].sum() / n) if n >= MIN_CLASSIFIED else None)
        out.append(
            ItemSeries(
                "laden_share",
                str(region),
                f"{region} laden share",
                "laden share",
                vals,
                sigma_floor=SHARE_SIGMA_FLOOR,
                first_seen=first.get(str(region)),
                region=str(region),
            )
        )
    return out


def _event_series(
    conn: duckdb.DuckDBPyConnection, ends: Sequence[datetime], since: datetime
) -> list[ItemSeries]:
    """Event counts per type after the shared serve-time noise filters."""
    from app.event_noise import GAP_COHORT_MIN, GAP_COHORT_SQL, cohort_set, drop_noise

    types = ",".join(f"'{t}'" for t in EVENT_TYPES)
    # Only reroute, gap and loiter rows are judged on their details; keep the rest light.
    df = conn.execute(
        f"""
        SELECT event_id, type, mmsi, start_ts, end_ts, lat, lon, region,
               CASE WHEN type IN ('reroute', 'loiter') THEN details
                    WHEN type = 'gap' AND details LIKE '%"others_heard"%' THEN '"others_heard"'
               END AS details
        FROM ais_events
        WHERE start_ts > ? AND start_ts <= ? AND type IN ({types}) AND segment != 'Small'
        """,
        [since, ends[0]],
    ).df()
    first = {
        r.type: r.t
        for r in conn.execute(
            f"SELECT type, min(start_ts) AS t FROM ais_events WHERE type IN ({types}) "
            "AND (type != 'gap' OR details LIKE '%\"others_heard\"%') GROUP BY type"
        )
        .df()
        .itertuples()
    }
    for t, since_t in COMPARABLE_SINCE.items():
        if t in first:
            first[t] = max(first[t], since_t)
    cohorts = cohort_set(conn.execute(GAP_COHORT_SQL, [since, GAP_COHORT_MIN]).df())
    df = drop_noise(df, cohorts)
    # A gap stored under the old definition (start_ts = the restart snapshot, no ``others_heard``)
    # is not the same quantity as one stored now, so only current-definition gaps are counted.
    if not df.empty:
        old_gap = (df["type"] == "gap") & ~df["details"].fillna("").str.contains(
            '"others_heard"', regex=False
        )
        df = df[~old_gap]
    out = []
    for t in EVENT_TYPES:
        if t not in first:
            continue
        sub = df[df["type"] == t] if not df.empty else df
        starts = np.sort(pd.to_datetime(sub["start_ts"]).to_numpy()) if len(sub) else np.array([])
        starts = starts.astype("datetime64[ns]")
        cur = sub[pd.to_datetime(sub["start_ts"]) > ends[0] - timedelta(hours=WINDOW_H)]
        top = cur["region"].value_counts().head(3).to_dict() if len(cur) else {}
        out.append(
            ItemSeries(
                "events",
                t,
                EVENT_LABELS[t],
                "events",
                _count_in_windows(starts, ends),
                first_seen=pd.Timestamp(first[t]).to_pydatetime(),
                details={"top_regions": {str(k): int(v) for k, v in top.items()}},
            )
        )
    return out


# --- stage ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class BriefResult:
    """A computed brief: run header plus ranked items."""

    as_of: datetime
    window_start: datetime
    verdict: CoverageVerdict
    usable_days: int
    items: list[BriefItem]


def compute_brief(conn: duckdb.DuckDBPyConnection, as_of: datetime) -> BriefResult:
    """Measure, judge and rank every item as of ``as_of`` (the snapshot watermark, UTC)."""
    ends = window_ends(as_of)
    since = ends[-1] - timedelta(hours=WINDOW_H + 6)
    dens = _density_frames(conn, since - timedelta(hours=1))
    covs, region_vessels = measure_coverage(dens, ends)
    starts = tuple(e - timedelta(hours=WINDOW_H) for e in ends)
    covs, new_feed = drop_other_feed(covs, starts)
    verdict = assess_coverage(covs[0], covs[1:])
    ctx = BriefContext(starts, verdict, region_vessels, new_feed)
    series: list[ItemSeries] = []
    for build in (
        lambda: _transit_series(conn, ends, since),
        lambda: _queue_series(conn, ends, since),
        lambda: _laden_series(conn, dens, ends),
        lambda: _event_series(conn, ends, since),
    ):
        try:
            series.extend(build())
        except Exception as exc:  # one failing family must not cost the others
            log.warning("brief: item family failed, skipped: %s", exc, exc_info=True)
    items = rank_items([judge_item(s, ctx) for s in series if _worth_showing(s)])
    return BriefResult(as_of, ctx.window_starts[0], verdict, sum(verdict.usable), items)


def _worth_showing(s: ItemSeries) -> bool:
    """Drop series that are zero now and in every baseline window (nothing to say)."""
    return any(v for v in s.values if v)


def store_brief(conn: duckdb.DuckDBPyConnection, res: BriefResult) -> None:
    """Replace this ``as_of``'s rows, then prune history older than ``KEEP_DAYS``."""
    conn.execute(BRIEF_SCHEMA)
    conn.execute("DELETE FROM brief_items WHERE as_of = ?", [res.as_of])
    conn.execute("DELETE FROM brief_runs WHERE as_of = ?", [res.as_of])
    horizon = res.as_of - timedelta(days=KEEP_DAYS)
    conn.execute("DELETE FROM brief_items WHERE as_of < ?", [horizon])
    conn.execute("DELETE FROM brief_runs WHERE as_of < ?", [horizon])
    suppressed = sum(1 for i in res.items if i.status == "coverage")
    signals = sum(1 for i in res.items if i.status == "signal")
    conn.execute(
        "INSERT INTO brief_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            res.as_of,
            datetime.now(UTC).replace(tzinfo=None),
            res.window_start,
            res.as_of,
            BASELINE_DAYS,
            res.usable_days,
            res.verdict.cadence,
            res.verdict.ratio,
            res.verdict.ok,
            res.verdict.reason,
            signals,
            suppressed,
        ],
    )
    for rank, i in enumerate(res.items, start=1):
        conn.execute(
            "INSERT INTO brief_items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                res.as_of,
                rank,
                i.kind,
                i.key,
                i.label,
                i.unit,
                i.value,
                i.baseline_median,
                i.baseline_sigma,
                i.n_baseline,
                i.delta,
                i.z,
                i.status,
                i.direction,
                i.reason,
                i.cov_region,
                json.dumps(i.details),
            ],
        )


def run_stage(conn: duckdb.DuckDBPyConnection, as_of: datetime) -> BriefResult:
    """Compute and store the brief; the build calls this once per pass."""
    res = compute_brief(conn, as_of)
    store_brief(conn, res)
    log.info(
        "brief as_of=%s: %d items, %d signals, %d coverage-suppressed (coverage ok=%s)",
        as_of,
        len(res.items),
        sum(1 for i in res.items if i.status == "signal"),
        sum(1 for i in res.items if i.status == "coverage"),
        res.verdict.ok,
    )
    return res
