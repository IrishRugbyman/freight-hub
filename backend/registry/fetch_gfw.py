"""Port visits of our ships from Global Fishing Watch, into `data/gfw.duckdb`.

GFW hears ships by satellite, so it records stops at ports our own receivers cannot hear
(docs/CHANGELOG.md, 2026-12-22). Read before using a row:

  * it is about 4 days late, and a visit still open ends where the data does (confidence 3);
  * a visit opens at the outer anchorage, so ``start_ts`` is not an arrival time;
  * a river port is recorded at the river mouth: see `analytics.port_visits`;
  * tankers are ``other_non_fishing``, bulk carriers ``cargo``.

Terms: CC BY-NC 4.0, non-commercial. The token stays in the backend, and any page that shows
the data links "Powered by Global Fishing Watch". Keep it apart from our own AIS counts.

    python -m registry.fetch_gfw                          # nightly: the newest 14 days
    python -m registry.fetch_gfw --since 2026-06-08       # history, a month at a time
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import httpx
import pandas as pd
from app.db import gfw_db_path, port_list_db_path

log = logging.getLogger(__name__)

BASE = "https://gateway.api.globalfishingwatch.org/v3"
EVENTS = "public-global-port-visits-events:latest"
IDENTITY = "public-global-vessel-identity:latest"

_DAY = pd.Timedelta(days=1)
#: Newest days read again every night: a visit is revised until the ship has left.
RECENT_DAYS = 14
#: The feed was 4 days behind on 2026-12-22. Past this it has stopped, and the run fails.
MAX_BEHIND_DAYS = 9
#: Our own stops last 2 h or more (`eta_labels._PORT_MIN_DWELL_H`).
MIN_HOURS = 2
#: A search answers with 50 vessels at most, and a ship has 1.2 records on average.
_SHIPS_PER_SEARCH = 25
_SEARCH_LIMIT = 50
_IDS_PER_REQUEST = 2000
_PAGE = 5000
#: A ship that changes name or flag gets a new GFW id, so ids are looked up again.
_ID_DAYS = 45
#: Ids looked up in one nightly run: the whole fleet is renewed over `_ID_DAYS`.
_IDS_PER_NIGHT = 3000
_TRIES = 5
_RETRY = frozenset({429, 500, 502, 503, 504, 524})

SCHEMA = """
CREATE TABLE IF NOT EXISTS vessel_ids (mmsi BIGINT, vessel_id VARCHAR, PRIMARY KEY (vessel_id, mmsi));
CREATE TABLE IF NOT EXISTS looked_up (mmsi BIGINT PRIMARY KEY, checked_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS port_visits (
    event_id VARCHAR PRIMARY KEY, mmsi BIGINT, vessel_type VARCHAR, confidence INTEGER,
    start_ts TIMESTAMP, end_ts TIMESTAMP,
    lat DOUBLE, lon DOUBLE,             -- the anchorage where the visit opened
    anchorage_id VARCHAR, port_id VARCHAR, port_name VARCHAR, at_dock BOOLEAN,
    end_lat DOUBLE, end_lon DOUBLE, end_port_id VARCHAR,
    first_seen TIMESTAMP);              -- when this visit first reached us
"""
COLUMNS = [
    *("event_id", "mmsi", "vessel_type", "confidence", "start_ts", "end_ts", "lat", "lon"),
    *("anchorage_id", "port_id", "port_name", "at_dock", "end_lat", "end_lon", "end_port_id"),
]


# ---------------------------------------------------------------------------
# The API
# ---------------------------------------------------------------------------


def client() -> httpx.Client:
    """An authenticated client. The token never leaves the backend."""
    token = os.environ.get("GFW_API_TOKEN")
    if not token:
        raise RuntimeError("GFW_API_TOKEN is not set")
    headers = {
        "Authorization": f"Bearer {token}",
        # Their front end refuses the default Python agents.
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) ais-research/1.0",
    }
    return httpx.Client(base_url=BASE, headers=headers, timeout=120)


def _call(http: httpx.Client, method: str, path: str, **kw) -> dict:
    """One request, tried again on a refusal that passes, never in parallel."""
    for attempt in range(1, _TRIES + 1):
        try:
            r = http.request(method, path, **kw)
        except httpx.TransportError as exc:
            if attempt == _TRIES:
                raise
            log.warning("%s: %s, trying again", path, type(exc).__name__)
        else:
            if r.is_success:
                return r.json()
            if r.status_code not in _RETRY or attempt == _TRIES:
                raise RuntimeError(f"GFW {path}: {r.status_code} {r.text[:300]}")
            log.warning("%s: %s, trying again", path, r.status_code)
        time.sleep(5 * attempt)
    raise AssertionError("unreachable")


def search_ids(http: httpx.Client, ships: list[int]) -> list[tuple[int, str]]:
    """(mmsi, GFW vessel id) of every record of these ships. A full answer is asked in halves."""
    params = {
        "where": " OR ".join(f"ssvid='{m}'" for m in ships),
        "datasets[0]": IDENTITY,
        "limit": _SEARCH_LIMIT,
    }
    found = _call(http, "GET", "/vessels/search", params=params)
    if found["total"] > len(found["entries"]) and len(ships) > 1:
        half = len(ships) // 2
        return search_ids(http, ships[:half]) + search_ids(http, ships[half:])
    wanted = set(ships)
    ids = {
        (int(info["ssvid"]), info["id"])
        for entry in found["entries"]
        for info in entry.get("selfReportedInfo") or []
        if str(info["ssvid"]).isdigit()
    }
    return sorted(i for i in ids if i[0] in wanted)


def _utc(text: str) -> pd.Timestamp:
    return pd.Timestamp(text).tz_convert("UTC").tz_localize(None).floor("s")


def parse_visit(event: dict) -> dict:
    """One API event as a `port_visits` row, without ``first_seen``."""
    visit, ship = event["port_visit"], event["vessel"]
    opens, closes = visit.get("startAnchorage") or {}, visit.get("endAnchorage") or {}
    where = event["position"]
    return {
        "event_id": event["id"],
        "mmsi": int(ship["ssvid"]),
        "vessel_type": ship.get("type"),
        "confidence": int(visit["confidence"]),
        "start_ts": _utc(event["start"]),
        "end_ts": _utc(event["end"]),
        "lat": opens.get("lat", where["lat"]),
        "lon": opens.get("lon", where["lon"]),
        "anchorage_id": opens.get("anchorageId"),
        "port_id": opens.get("id"),
        "port_name": opens.get("name"),
        "at_dock": opens.get("atDock"),
        "end_lat": closes.get("lat"),
        "end_lon": closes.get("lon"),
        "end_port_id": closes.get("id"),
    }


def fetch_visits(
    http: httpx.Client, ids: list[str], first: pd.Timestamp, last: pd.Timestamp
) -> pd.DataFrame:
    """Every visit of these vessel ids that overlaps the days [first, last)."""
    rows: dict[str, dict] = {}
    for i in range(0, len(ids), _IDS_PER_REQUEST):
        body = {
            "datasets": [EVENTS],
            "startDate": f"{first:%F}",
            "endDate": f"{last:%F}",
            "vessels": ids[i : i + _IDS_PER_REQUEST],
            "confidences": ["3", "4"],
            "minDuration": str(MIN_HOURS),
        }
        offset = 0
        while offset is not None:
            page = _call(http, "POST", f"/events?limit={_PAGE}&offset={offset}", json=body)
            for event in page["entries"]:
                rows[event["id"]] = parse_visit(event)
            offset = page.get("nextOffset")
    return pd.DataFrame(list(rows.values()), columns=COLUMNS)


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


def our_ships() -> list[int]:
    """The tankers and bulk carriers of the next-port list, most often heard first."""
    conn = duckdb.connect(str(port_list_db_path()), read_only=True)
    try:
        rows = conn.execute(
            "SELECT mmsi FROM nights WHERE mmsi BETWEEN 200000000 AND 799999999 "
            "GROUP BY mmsi ORDER BY count(*) DESC, mmsi"
        ).fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def update_ids(
    conn: duckdb.DuckDBPyConnection,
    http: httpx.Client,
    ships: list[int],
    now: pd.Timestamp,
    limit: int | None = None,
) -> int:
    """Look up ships that are new or were last looked up `_ID_DAYS` ago, new ones first."""
    known = dict(conn.execute("SELECT mmsi, checked_at FROM looked_up").fetchall())
    due = [m for m in ships if m not in known]
    old = [m for m in ships if m in known and now - known[m] >= _ID_DAYS * _DAY]
    due = (due + sorted(old, key=lambda m: known[m]))[:limit]
    for i in range(0, len(due), _SHIPS_PER_SEARCH):
        part = due[i : i + _SHIPS_PER_SEARCH]
        ids = search_ids(http, part)
        if ids:
            conn.executemany("INSERT OR IGNORE INTO vessel_ids VALUES (?, ?)", ids)
        conn.executemany("INSERT OR REPLACE INTO looked_up VALUES (?, ?)", [(m, now) for m in part])
    return len(due)


def store_visits(
    conn: duckdb.DuckDBPyConnection,
    visits: pd.DataFrame,
    first: pd.Timestamp,
    last: pd.Timestamp,
    now: pd.Timestamp,
) -> None:
    """Replace what is stored for [first, last) with what GFW says now, in one transaction.

    A visit still open is published again with another id once the ship has left. It keeps the
    ``first_seen`` of the row with the same ship and start.
    """
    conn.register("_new", visits[COLUMNS])
    conn.execute("BEGIN")
    try:
        conn.execute(
            "CREATE OR REPLACE TEMP TABLE _seen AS "
            "SELECT mmsi, start_ts, min(first_seen) AS first_seen FROM port_visits GROUP BY ALL"
        )
        conn.execute("DELETE FROM port_visits WHERE end_ts >= ? AND start_ts < ?", [first, last])
        cols = ", ".join(f"n.{c}" for c in COLUMNS)
        conn.execute(
            f"INSERT OR REPLACE INTO port_visits SELECT {cols}, coalesce(s.first_seen, ?) "
            "FROM _new n LEFT JOIN _seen s USING (mmsi, start_ts)",
            [now],
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.unregister("_new")


def run(since: pd.Timestamp | None = None, now: pd.Timestamp | None = None) -> int:
    """One pass. Raises if GFW returns nothing or has fallen `MAX_BEHIND_DAYS` behind."""
    now = now or pd.Timestamp(datetime.now(UTC).replace(tzinfo=None, microsecond=0))
    today = now.normalize()
    path: Path = gfw_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(path))
    try:
        conn.execute(SCHEMA)
        with client() as http:
            looked = update_ids(conn, http, our_ships(), now, None if since else _IDS_PER_NIGHT)
            ids = [
                r[0] for r in conn.execute("SELECT DISTINCT vessel_id FROM vessel_ids").fetchall()
            ]
            log.info("%d ships looked up, %d vessel ids", looked, len(ids))
            first, total = since or today - RECENT_DAYS * _DAY, 0
            while first < today + _DAY:
                last = min(first + 30 * _DAY, today + _DAY)
                visits = fetch_visits(http, ids, first, last)
                if visits.empty:
                    raise RuntimeError(f"GFW returned no visit from {first:%F} to {last:%F}")
                store_visits(conn, visits, first, last, now)
                log.info("%s to %s: %d visits", f"{first:%F}", f"{last:%F}", len(visits))
                first, total = last, total + len(visits)
        newest = pd.Timestamp(conn.execute("SELECT max(end_ts) FROM port_visits").fetchone()[0])
        log.info("%d visits read, newest %s", total, newest)
        if now - newest > MAX_BEHIND_DAYS * _DAY:
            raise RuntimeError(f"GFW port visits stop at {newest}")
        return total
    finally:
        conn.close()


def main() -> None:
    """Command line: see the module docstring."""
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--since", type=pd.Timestamp, help="read the history from this day")
    run(since=ap.parse_args().since)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    main()
