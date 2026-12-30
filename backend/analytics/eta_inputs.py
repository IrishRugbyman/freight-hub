"""Slow inputs of ETA serving, computed by the nightly pass and reused by the hourly ones.

Two inputs read months of history yet hardly move within a day: the residual intervals (all of
`eta_samples`) and the cells where ships stop (60 days of positions). Recomputing them was a third
of a serving pass, too much to repeat every hour.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta

import duckdb

SCHEMA = """
CREATE TABLE IF NOT EXISTS eta_serving_inputs (
    name        VARCHAR PRIMARY KEY,
    computed_at TIMESTAMP,
    payload     VARCHAR
);
"""

#: Older than this, an input is recomputed even in an hourly pass: a nightly run was missed.
MAX_AGE = timedelta(hours=36)


def kept(
    conn: duckdb.DuckDBPyConnection,
    name: str,
    now: datetime,
    compute: Callable[[], dict],
    reuse: bool,
) -> dict:
    """The input ``name`` as a JSON-safe dict: the stored one if ``reuse`` allows, else computed.

    A computed input is stored for the passes that follow.
    """
    conn.execute(SCHEMA)
    if reuse:
        row = conn.execute(
            "SELECT payload FROM eta_serving_inputs WHERE name = ? AND computed_at >= ?",
            [name, now - MAX_AGE],
        ).fetchone()
        if row is not None:
            return json.loads(row[0])
    value = compute()
    conn.execute(
        "INSERT OR REPLACE INTO eta_serving_inputs VALUES (?, ?, ?)", [name, now, json.dumps(value)]
    )
    return value
