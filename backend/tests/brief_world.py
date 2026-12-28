"""Seeds a small, deterministic AIS world into an analytics DuckDB for the brief tests.

Everything is laid out relative to one ``AS_OF`` so the brief's "same 24 h window k days back"
geometry is exact: window k covers ``(AS_OF - k days - 24 h, AS_OF - k days]``. Counts per
day follow a short repeating pattern, not a constant, so the baseline MAD is non-zero (a
constant baseline is the degenerate point at which every z-score is infinite or zero by
construction and a test of the ranking could not fail).
"""

from __future__ import annotations

import json
import zlib
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

import duckdb
import pandas as pd
from analytics.brief import BRIEF_SCHEMA

AS_OF = datetime(2026, 11, 2, 6, 20, 0)
DAYS = 32  # history seeded behind AS_OF (baseline needs 28 windows + the current one)

# A repeating +-2 wobble around the base, mean exactly the base, MAD exactly 1.
WOBBLE = (0, 1, -1, 2, -2, 1, -1, 0, 2, -2)

TABLES = """
CREATE TABLE IF NOT EXISTS meta_watermark (key VARCHAR PRIMARY KEY, ts TIMESTAMP);
CREATE TABLE IF NOT EXISTS transit_events (
    mmsi BIGINT, chokepoint VARCHAR, entered_ts TIMESTAMP, exited_ts TIMESTAMP,
    direction VARCHAR, kind VARCHAR, segment VARCHAR, laden BOOLEAN,
    PRIMARY KEY (mmsi, chokepoint, entered_ts)
);
CREATE TABLE IF NOT EXISTS anchored_episodes (
    mmsi BIGINT, zone VARCHAR, start_ts TIMESTAMP, end_ts TIMESTAMP,
    kind VARCHAR, segment VARCHAR, PRIMARY KEY (mmsi, zone, start_ts)
);
CREATE TABLE IF NOT EXISTS fleet_density (
    ts TIMESTAMP, region VARCHAR, kind VARCHAR, segment VARCHAR,
    laden_count INTEGER, ballast_count INTEGER, unknown_count INTEGER,
    PRIMARY KEY (ts, region, kind, segment)
);
CREATE TABLE IF NOT EXISTS ais_events (
    event_id VARCHAR PRIMARY KEY, type VARCHAR, mmsi BIGINT, mmsi2 BIGINT,
    start_ts TIMESTAMP, end_ts TIMESTAMP, lat DOUBLE, lon DOUBLE,
    region VARCHAR, kind VARCHAR, segment VARCHAR, details VARCHAR
);
"""


def insert_rows(conn: duckdb.DuckDBPyConnection, table: str, rows: list[tuple]) -> None:
    """Bulk insert through a DataFrame; ``executemany`` costs seconds per few thousand rows."""
    if not rows:
        return
    frame = pd.DataFrame(rows)  # noqa: F841 - read by DuckDB's replacement scan below
    conn.execute(f"INSERT INTO {table} SELECT * FROM frame")


def new_db(path) -> duckdb.DuckDBPyConnection:
    """Empty analytics DB with the tables the brief reads and writes."""
    conn = duckdb.connect(str(path))
    conn.execute(TABLES)
    conn.execute(BRIEF_SCHEMA)
    return conn


def per_day(base: int, day: int) -> int:
    """Count for the window ``day`` days back: ``base`` plus the wobble."""
    return base + WOBBLE[day % len(WOBBLE)]


def hours(as_of: datetime = AS_OF, days: int = DAYS):
    """Every hourly bucket from ``days`` back up to the one containing ``as_of``."""
    t = as_of.replace(minute=0, second=0, microsecond=0) - timedelta(days=days)
    end = as_of.replace(minute=0, second=0, microsecond=0)
    while t <= end:
        yield t
        t += timedelta(hours=1)


def seed_feed(
    conn: duckdb.DuckDBPyConnection,
    regions: dict[str, tuple[int, int, int]],
    skip: Callable[[datetime], bool] = lambda t: False,
    scale: Callable[[datetime], float] = lambda t: 1.0,
    as_of: datetime = AS_OF,
    days: int = DAYS,
) -> None:
    """One fleet_density row per hour per region: (laden, ballast, unknown) vessel-snapshots.

    ``skip(hour)`` removes an hour (collector down); ``scale(hour)`` thins it (restart,
    receiver gap).
    """
    rows = []
    for h in hours(as_of, days):
        if skip(h):
            continue
        f = scale(h)
        for region, (lad, bal, unk) in regions.items():
            rows.append(
                (h, region, "tanker", "VLCC", round(lad * f), round(bal * f), round(unk * f))
            )
    insert_rows(conn, "fleet_density", rows)


def seed_transits(
    conn: duckdb.DuckDBPyConnection,
    chokepoint: str,
    base: int,
    now_count: int | None = None,
    as_of: datetime = AS_OF,
    days: int = DAYS,
    laden_every: int = 2,
) -> None:
    """``per_day(base, k)`` transits in each window k back; ``now_count`` overrides window 0."""
    rows = []
    mmsi = 100_000 + 1000 * (zlib.crc32(chokepoint.encode()) % 1000)
    for k in range(days):
        n = now_count if (k == 0 and now_count is not None) else per_day(base, k)
        end = as_of - timedelta(days=k)
        for i in range(n):
            entered = end - timedelta(hours=24 * (i + 0.5) / n)
            rows.append(
                (
                    mmsi,
                    chokepoint,
                    entered,
                    entered + timedelta(hours=1),
                    "northbound",
                    "tanker",
                    "VLCC",
                    i % laden_every == 0,
                )
            )
            mmsi += 1
    insert_rows(conn, "transit_events", rows)


def seed_queue(
    conn: duckdb.DuckDBPyConnection,
    zone: str,
    base: int,
    now_count: int | None = None,
    as_of: datetime = AS_OF,
    days: int = DAYS,
) -> None:
    """``per_day(base, k)`` vessels at anchor for the whole of window k back."""
    rows = []
    mmsi = 500_000 + 1000 * (zlib.crc32(zone.encode()) % 1000)
    for k in range(days):
        n = now_count if (k == 0 and now_count is not None) else per_day(base, k)
        end = as_of - timedelta(days=k)
        for _ in range(n):
            rows.append((mmsi, zone, end - timedelta(hours=24), end, "tanker", "VLCC"))
            mmsi += 1
    insert_rows(conn, "anchored_episodes", rows)


_EVENT_DETAILS = {
    "reroute": json.dumps({"old_destination": "NLRTM", "new_destination": "SGSIN"}),
    "gap": json.dumps({"silence_hours": 9, "others_heard": 12}),
    "loiter": json.dumps({"duration_hours": 6, "mean_sog": 0.3}),
    "sts": json.dumps({"duration_min": 90}),
    "spoof": json.dumps({"jump_nm": 400}),
    "dark_voyage": json.dumps({"gaps": 2}),
}


def seed_events(
    conn: duckdb.DuckDBPyConnection,
    etype: str,
    base: int,
    now_count: int | None = None,
    as_of: datetime = AS_OF,
    days: int = DAYS,
    region: str = "hormuz",
    id_prefix: str = "",
    first_day: int = 0,
) -> None:
    """``per_day(base, k)`` clean events of one type in each window k >= ``first_day`` back."""
    rows = []
    seq = 0
    for k in range(first_day, days):
        n = now_count if (k == 0 and now_count is not None) else per_day(base, k)
        end = as_of - timedelta(days=k)
        for i in range(n):
            start = end - timedelta(hours=24 * (i + 0.5) / n)
            seq += 1
            rows.append(
                (
                    f"{id_prefix}{etype[:3]}{seq:07d}",
                    etype,
                    200_000 + seq,
                    None,
                    start,
                    start + timedelta(hours=1),
                    -10.0,
                    100.0 + 0.5 * (seq % 20),  # open Indian Ocean, no port waiting area
                    region,
                    "tanker",
                    "VLCC",
                    _EVENT_DETAILS[etype],
                )
            )
    insert_rows(conn, "ais_events", rows)


def standard_feed(
    conn: duckdb.DuckDBPyConnection, regions: Sequence[str] = ("gibraltar", "dover_channel")
):
    """A healthy feed over the usual regions: 60 vessel-snapshots per hour each."""
    seed_feed(conn, dict.fromkeys(regions, (30, 20, 10)))
