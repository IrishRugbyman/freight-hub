"""Global Fishing Watch fetcher: satellite AIS and Sentinel-1 radar presence per zone.

Sole writer of ``backend/data/gfw.duckdb`` (override with ``GFW_DB``). The API opens that
file read-only through ``app.db.gfw_db_path``. The token (``GFW_API_TOKEN``) is read from
the environment here and nowhere else: it is never logged, stored or served.

Licence: CC BY-NC 4.0. Every surface that shows these numbers carries a "Powered by Global
Fishing Watch" link, and the numbers are never merged into our own terrestrial AIS counts.

What is pulled, per zone in ``gfw_zones.yaml``:

``public-global-presence`` (GFW satellite AIS), DAILY, ``vessel_type in ('cargo')``
    GFW folds tankers into ``cargo``, so this is "tankers and bulk carriers lumped". Stored as
    the daily count of distinct MMSI (``gfw_ais_daily``). A day GFW returns nothing for is an
    absent row, never a zero.

``public-global-sar-presence`` (Sentinel-1 radar), HOURLY, zones with ``radar: true``
    Stored per pass (``gfw_sar_pass``), matched (carries an MMSI) vs unmatched.

Radar pass and full coverage
----------------------------
The DAILY radar rows carry ``entryTimestamp`` / ``exitTimestamp`` that span the whole query
window, so they cannot separate two passes in one day (a descending pass near 02:00 UTC and
an ascending one near 14:00 UTC both land in one daily bin). HOURLY bins can: each row's
``date`` is ``YYYY-MM-DD HH:00``. So:

* **A pass** is a run of consecutive hourly bins with detections (a gap of at most one hour
  is the same pass, so an acquisition straddling an hour boundary is one pass). Its
  ``pass_start`` is the first bin.
* **Full coverage**: the detections of the pass span at least ``coverage_min_span`` (0.9) of
  the zone box in BOTH longitude and latitude. The footprint is not published, only the
  detections are, so their extent is the lower bound of what the pass saw. The measured
  Hormuz passes split cleanly: wide passes span 0.96-1.0 of the box and every partial strip
  spans 0.64-0.76 or less. The test is conservative: a pass that saw the whole box but found
  nothing near an edge is judged partial and left out.
* **Orbit repeat**: Sentinel-1 ground tracks repeat every 6 days, so only passes on the same
  repeat day are comparable. ``orbit_phase`` is ``(pass day - 2026-10-19) mod 6``, anchored on
  a measured full-coverage pass; the board shows the phase holding the most full passes.

Run::

    cd backend
    .venv/bin/python -m registry.fetch_gfw [--zone hormuz] [--dry-run]

The first run for a zone backfills ``BACKFILL_DAYS``; later runs re-pull the trailing
``REPULL_DAYS`` because GFW backfills late detections.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import httpx
import yaml

log = logging.getLogger("fetch_gfw")

API = "https://gateway.api.globalfishingwatch.org/v3/4wings"
AIS_DATASET = "public-global-presence:latest"
SAR_DATASET = "public-global-sar-presence:latest"
AIS_KIND = "ais"
SAR_KIND = "sar"

BACKFILL_DAYS = 120
REPULL_DAYS = 10
MAX_CATCHUP_DAYS = 120  # a long outage backfills at most this far, within quota
CHUNK_DAYS = 30  # one request per window of this many days: bounded body, bounded 524 risk
REQUEST_GAP_S = 1.0  # one /4wings/report at a time, with a pause between
REQUEST_TIMEOUT_S = 240.0
RETRY_BACKOFF_S = (5.0, 20.0, 60.0)
LAST_REPORT_WAIT_S = 30.0

ORBIT_REPEAT_DAYS = 6
ORBIT_EPOCH = date(2026, 10, 19)  # a measured full-coverage Hormuz pass (phase 0)

_ZONES_PATH = Path(__file__).resolve().parent / "gfw_zones.yaml"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS gfw_ais_daily (
    zone VARCHAR, day DATE, vessels INTEGER, vessel_hours DOUBLE, fetched_ts TIMESTAMP,
    PRIMARY KEY (zone, day)
);
CREATE TABLE IF NOT EXISTS gfw_sar_pass (
    zone VARCHAR, pass_start TIMESTAMP, pass_end TIMESTAMP,
    detections INTEGER, matched INTEGER, unmatched INTEGER,
    lon_min DOUBLE, lon_max DOUBLE, lat_min DOUBLE, lat_max DOUBLE,
    lon_cover DOUBLE, lat_cover DOUBLE, full_coverage BOOLEAN, orbit_phase INTEGER,
    fetched_ts TIMESTAMP,
    PRIMARY KEY (zone, pass_start)
);
CREATE TABLE IF NOT EXISTS gfw_fetch_state (
    zone VARCHAR, kind VARCHAR, covered_through DATE, updated_ts TIMESTAMP,
    PRIMARY KEY (zone, kind)
);
"""


class GfwError(RuntimeError):
    """A request failed for good (non-retryable status, or retries exhausted)."""


# ------------------------------------------------------------------------ config


@dataclass(frozen=True)
class Zone:
    """One lon/lat box from gfw_zones.yaml."""

    key: str
    label: str
    lon_min: float
    lon_max: float
    lat_min: float
    lat_max: float
    radar: bool = False
    coverage_min_span: float = 0.9

    @property
    def geojson(self) -> dict[str, Any]:
        """The box as a GeoJSON Polygon object (the report body wants an object, not a string)."""
        ring = [
            [self.lon_min, self.lat_min],
            [self.lon_max, self.lat_min],
            [self.lon_max, self.lat_max],
            [self.lon_min, self.lat_max],
            [self.lon_min, self.lat_min],
        ]
        return {"type": "Polygon", "coordinates": [ring]}


def load_zones(path: str | Path | None = None) -> dict[str, Zone]:
    """Parse gfw_zones.yaml. Raises ValueError on a malformed box."""
    raw = yaml.safe_load(Path(path or _ZONES_PATH).read_text()) or {}
    zones: dict[str, Zone] = {}
    for key, z in (raw.get("zones") or {}).items():
        zone = Zone(
            key=key,
            label=z["label"],
            lon_min=float(z["lon_min"]),
            lon_max=float(z["lon_max"]),
            lat_min=float(z["lat_min"]),
            lat_max=float(z["lat_max"]),
            radar=bool(z.get("radar", False)),
            coverage_min_span=float(z.get("coverage_min_span", 0.9)),
        )
        if not (zone.lon_min < zone.lon_max and zone.lat_min < zone.lat_max):
            raise ValueError(f"zone {key}: min must be below max")
        zones[key] = zone
    return zones


def gfw_db_path() -> Path:
    """Where gfw.duckdb lives (GFW_DB overrides), the same rule as app.db.gfw_db_path."""
    default = Path(__file__).resolve().parents[1] / "data" / "gfw.duckdb"
    return Path(os.environ.get("GFW_DB", str(default)))


# ----------------------------------------------------------------------- parsing


def parse_report(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a /4wings/report JSON body into its rows.

    The body is ``{"entries": [{"<dataset>:<version>": [row, ...]}]}``. A body without
    entries is an empty report, not an error.
    """
    rows: list[dict[str, Any]] = []
    for entry in payload.get("entries") or []:
        for value in entry.values():
            rows.extend(value or [])
    return rows


def aggregate_ais(rows: list[dict[str, Any]]) -> list[tuple[date, int, float]]:
    """Daily distinct MMSI and vessel-hours of cargo vessels, as ``(day, vessels, hours)``.

    Rows without an MMSI or whose type is not CARGO (the API returns a few unidentified rows
    next to the filtered ones) are dropped. Rows are per vessel and cell, so a vessel in
    several cells counts once.
    """
    vessels: dict[date, set[str]] = defaultdict(set)
    hours: dict[date, float] = defaultdict(float)
    for r in rows:
        mmsi = r.get("mmsi")
        if not mmsi or str(r.get("vesselType", "")).upper() != "CARGO":
            continue
        day = date.fromisoformat(str(r["date"])[:10])
        vessels[day].add(str(mmsi))
        hours[day] += float(r.get("hours") or 0)
    return [(d, len(vessels[d]), hours[d]) for d in sorted(vessels)]


@dataclass(frozen=True)
class RadarPass:
    """One radar acquisition over a zone."""

    pass_start: datetime
    pass_end: datetime
    detections: int
    matched: int
    unmatched: int
    lon_min: float
    lon_max: float
    lat_min: float
    lat_max: float
    lon_cover: float
    lat_cover: float
    full_coverage: bool
    orbit_phase: int


def orbit_phase(day: date) -> int:
    """Position of `day` in the 6-day Sentinel-1 ground-track repeat, 0 = the anchor pass."""
    return (day - ORBIT_EPOCH).days % ORBIT_REPEAT_DAYS


def group_passes(rows: list[dict[str, Any]], zone: Zone) -> list[RadarPass]:
    """Group hourly radar rows into passes and judge each one's coverage of the zone box.

    See the module docstring for the definitions. Rows without a coordinate are ignored for
    the extent but their detections still count.
    """
    by_bin: dict[datetime, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        stamp = datetime.strptime(str(r["date"])[:16], "%Y-%m-%d %H:%M")
        by_bin[stamp].append(r)
    if not by_bin:
        return []

    groups: list[list[datetime]] = []
    for stamp in sorted(by_bin):
        if groups and stamp - groups[-1][-1] <= timedelta(hours=1):
            groups[-1].append(stamp)
        else:
            groups.append([stamp])

    width = zone.lon_max - zone.lon_min
    height = zone.lat_max - zone.lat_min
    passes: list[RadarPass] = []
    for bins in groups:
        members = [r for b in bins for r in by_bin[b]]
        detections = sum(int(r.get("detections") or 1) for r in members)
        matched = sum(int(r.get("detections") or 1) for r in members if r.get("mmsi"))
        lons = [float(r["lon"]) for r in members if r.get("lon") is not None]
        lats = [float(r["lat"]) for r in members if r.get("lat") is not None]
        if lons and lats:
            lon_min, lon_max = min(lons), max(lons)
            lat_min, lat_max = min(lats), max(lats)
        else:
            lon_min = lon_max = lat_min = lat_max = float("nan")
        lon_cover = min(1.0, (lon_max - lon_min) / width) if lons else 0.0
        lat_cover = min(1.0, (lat_max - lat_min) / height) if lats else 0.0
        passes.append(
            RadarPass(
                pass_start=bins[0],
                pass_end=bins[-1],
                detections=detections,
                matched=matched,
                unmatched=detections - matched,
                lon_min=lon_min,
                lon_max=lon_max,
                lat_min=lat_min,
                lat_max=lat_max,
                lon_cover=round(lon_cover, 3),
                lat_cover=round(lat_cover, 3),
                full_coverage=lon_cover >= zone.coverage_min_span
                and lat_cover >= zone.coverage_min_span,
                orbit_phase=orbit_phase(bins[0].date()),
            )
        )
    return passes


# ------------------------------------------------------------------------ client


def _report_params(kind: str, start: date, end: date) -> dict[str, str]:
    params = {
        "spatial-resolution": "HIGH",
        "group-by": "VESSEL_ID",
        "date-range": f"{start.isoformat()},{end.isoformat()}",
        "format": "JSON",
    }
    if kind == AIS_KIND:
        params |= {
            "temporal-resolution": "DAILY",
            "datasets[0]": AIS_DATASET,
            "filters[0]": "vessel_type in ('cargo')",
        }
    else:
        params |= {"temporal-resolution": "HOURLY", "datasets[0]": SAR_DATASET}
    return params


def _plausible_last_report(payload: dict[str, Any], kind: str, start: date, end: date) -> bool:
    """Whether a last-report body can be the answer to the request that timed out.

    The endpoint returns the account's most recent report with no echo of its parameters, so
    this checks what it can: the dataset family, that every row falls in the window, and for
    AIS that every row is cargo. Requests are serialised, so the last report is ours unless
    the timed-out request never reached the server; the checks catch that case.
    """
    entries = payload.get("entries") or []
    if not entries:
        return False
    family = "public-global-presence" if kind == AIS_KIND else "public-global-sar-presence"
    if not all(k.startswith(family) for e in entries for k in e):
        return False
    rows = parse_report(payload)
    if not rows:
        return False
    for r in rows:
        day = date.fromisoformat(str(r["date"])[:10])
        if not (start <= day <= end):
            return False
        if kind == AIS_KIND and r.get("vesselType") not in ("CARGO", ""):
            return False
    return True


class GfwClient:
    """Serial /4wings/report client with retry, backoff and last-report recovery."""

    def __init__(
        self,
        token: str,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Build a client for `token`; `http` and `sleep` are injectable for tests."""
        self._http = http or httpx.Client(timeout=REQUEST_TIMEOUT_S)
        self._headers = {"Authorization": f"Bearer {token}"}
        self._sleep = sleep
        self._first = True

    def report(self, zone: Zone, kind: str, start: date, end: date) -> dict[str, Any]:
        """One report body for `zone` over [start, end]. Raises GfwError when it cannot be had."""
        if not self._first:
            self._sleep(REQUEST_GAP_S)
        self._first = False
        params = _report_params(kind, start, end)
        for attempt in range(len(RETRY_BACKOFF_S) + 1):
            try:
                resp = self._http.post(
                    f"{API}/report",
                    params=params,
                    headers=self._headers,
                    json={"geojson": zone.geojson},
                )
            except httpx.TimeoutException:
                log.warning("report timed out (%s %s %s..%s)", zone.key, kind, start, end)
                recovered = self._recover(kind, start, end)
                if recovered is not None:
                    return recovered
            except httpx.TransportError as exc:
                log.warning("transport error: %s", type(exc).__name__)
            else:
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code == 524:
                    log.warning("524 from the gateway (%s %s %s..%s)", zone.key, kind, start, end)
                    recovered = self._recover(kind, start, end)
                    if recovered is not None:
                        return recovered
                elif resp.status_code == 429 or resp.status_code >= 500:
                    log.warning("retryable status %s", resp.status_code)
                else:
                    # 401/403/422 and friends: retrying cannot fix them. The body is
                    # truncated and the request (with its Authorization header) is never logged.
                    raise GfwError(f"status {resp.status_code}: {resp.text[:200]}")
            if attempt < len(RETRY_BACKOFF_S):
                self._sleep(RETRY_BACKOFF_S[attempt])
        raise GfwError(f"gave up on {zone.key} {kind} {start}..{end} after retries")

    def _recover(self, kind: str, start: date, end: date) -> dict[str, Any] | None:
        """Fetch the report a timed-out request left behind, via /last-report."""
        self._sleep(LAST_REPORT_WAIT_S)
        try:
            resp = self._http.get(f"{API}/last-report", headers=self._headers)
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        payload = resp.json()
        if _plausible_last_report(payload, kind, start, end):
            log.info("recovered the report through last-report")
            return payload
        log.warning("last-report does not match the request; retrying the request")
        return None


# ------------------------------------------------------------------------ store


def connect(path: Path) -> duckdb.DuckDBPyConnection:
    """Open (creating) the DB and ensure the schema."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(path))
    conn.execute(_SCHEMA)
    return conn


def store_ais(
    conn: duckdb.DuckDBPyConnection,
    zone: str,
    start: date,
    end: date,
    daily: list[tuple[date, int, float]],
    now: datetime,
) -> None:
    """Replace the zone's daily AIS rows in [start, end] with `daily`, atomically."""
    conn.execute("BEGIN")
    try:
        conn.execute(
            "DELETE FROM gfw_ais_daily WHERE zone = ? AND day BETWEEN ? AND ?", [zone, start, end]
        )
        if daily:
            conn.executemany(
                "INSERT INTO gfw_ais_daily VALUES (?, ?, ?, ?, ?)",
                [[zone, d, n, h, now] for d, n, h in daily],
            )
        _mark_covered(conn, zone, AIS_KIND, end, now)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def store_passes(
    conn: duckdb.DuckDBPyConnection,
    zone: str,
    start: date,
    end: date,
    passes: list[RadarPass],
    now: datetime,
) -> None:
    """Replace the zone's radar passes starting in [start, end] with `passes`, atomically."""
    conn.execute("BEGIN")
    try:
        conn.execute(
            "DELETE FROM gfw_sar_pass WHERE zone = ? AND CAST(pass_start AS DATE) BETWEEN ? AND ?",
            [zone, start, end],
        )
        if passes:
            conn.executemany(
                "INSERT INTO gfw_sar_pass VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    [
                        zone,
                        p.pass_start,
                        p.pass_end,
                        p.detections,
                        p.matched,
                        p.unmatched,
                        p.lon_min,
                        p.lon_max,
                        p.lat_min,
                        p.lat_max,
                        p.lon_cover,
                        p.lat_cover,
                        p.full_coverage,
                        p.orbit_phase,
                        now,
                    ]
                    for p in passes
                ],
            )
        _mark_covered(conn, zone, SAR_KIND, end, now)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _mark_covered(
    conn: duckdb.DuckDBPyConnection, zone: str, kind: str, end: date, now: datetime
) -> None:
    conn.execute("DELETE FROM gfw_fetch_state WHERE zone = ? AND kind = ?", [zone, kind])
    conn.execute("INSERT INTO gfw_fetch_state VALUES (?, ?, ?, ?)", [zone, kind, end, now])


# ----------------------------------------------------------------------- planning


def plan_windows(
    covered_through: date | None,
    today: date,
    backfill_days: int = BACKFILL_DAYS,
    repull_days: int = REPULL_DAYS,
    chunk_days: int = CHUNK_DAYS,
) -> list[tuple[date, date]]:
    """The [start, end] windows one run must pull, oldest first.

    No state means a first run: backfill `backfill_days`. Otherwise start `repull_days` before
    the last covered day (or before today if the last run was recent), so late GFW backfills
    are picked up and an outage of N days is caught up with overlap, capped at
    MAX_CATCHUP_DAYS. Windows are at most `chunk_days` long and never overlap.
    """
    if covered_through is None:
        start = today - timedelta(days=backfill_days)
    else:
        start = min(
            today - timedelta(days=repull_days), covered_through - timedelta(days=repull_days - 1)
        )
        start = max(start, today - timedelta(days=MAX_CATCHUP_DAYS))
    windows: list[tuple[date, date]] = []
    cursor = start
    while cursor <= today:
        stop = min(cursor + timedelta(days=chunk_days - 1), today)
        if (today - stop).days <= 2:  # do not spend a request on a sliver
            stop = today
        windows.append((cursor, stop))
        cursor = stop + timedelta(days=1)
    return windows


def _covered_through(conn: duckdb.DuckDBPyConnection, zone: str, kind: str) -> date | None:
    row = conn.execute(
        "SELECT covered_through FROM gfw_fetch_state WHERE zone = ? AND kind = ?", [zone, kind]
    ).fetchone()
    return row[0] if row else None


def run(
    client: GfwClient,
    conn: duckdb.DuckDBPyConnection,
    zones: dict[str, Zone],
    today: date | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Pull every zone and dataset. Returns a list of failure descriptions (empty = clean).

    Each window is fetched in full before its transaction opens, so a failure part-way leaves
    every earlier window committed and the failed one untouched: the DB is consistent after
    every window, and the next run resumes from the last covered day.
    """
    today = today or datetime.now(UTC).date()
    now = now or datetime.now(UTC).replace(tzinfo=None)
    failures: list[str] = []
    for zone in zones.values():
        kinds = [AIS_KIND] + ([SAR_KIND] if zone.radar else [])
        for kind in kinds:
            windows = plan_windows(_covered_through(conn, zone.key, kind), today)
            for start, end in windows:
                try:
                    # Radar passes are fetched from one day early so a pass straddling the
                    # window edge is whole; only passes starting inside the window are kept.
                    fetch_start = start - timedelta(days=1) if kind == SAR_KIND else start
                    rows = parse_report(client.report(zone, kind, fetch_start, end))
                    if kind == AIS_KIND:
                        store_ais(conn, zone.key, start, end, aggregate_ais(rows), now)
                    else:
                        kept = [
                            p
                            for p in group_passes(rows, zone)
                            if start <= p.pass_start.date() <= end
                        ]
                        store_passes(conn, zone.key, start, end, kept, now)
                    log.info("%s %s %s..%s: %d rows", zone.key, kind, start, end, len(rows))
                except GfwError as exc:
                    failures.append(f"{zone.key} {kind} {start}..{end}: {exc}")
                    log.error("%s", failures[-1])
                    break  # later windows of this series would leave a hole; resume next run
    return failures


def main(argv: list[str] | None = None) -> int:
    """CLI entry. Exit 0 clean, 1 on any failed window (so OnFailure= mails), 2 without a token."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--zone", action="append", help="limit to this zone key (repeatable)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, fetch nothing")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines echo every URL

    zones = load_zones()
    if args.zone:
        unknown = set(args.zone) - set(zones)
        if unknown:
            print(f"unknown zone(s): {sorted(unknown)}", file=sys.stderr)
            return 2
        zones = {k: v for k, v in zones.items() if k in args.zone}

    path = gfw_db_path()
    conn = connect(path)
    if args.dry_run:
        today = datetime.now(UTC).date()
        for z in zones.values():
            for kind in [AIS_KIND] + ([SAR_KIND] if z.radar else []):
                print(z.key, kind, plan_windows(_covered_through(conn, z.key, kind), today))
        return 0

    token = os.environ.get("GFW_API_TOKEN", "").strip()
    if not token:
        print("GFW_API_TOKEN is not set", file=sys.stderr)
        return 2
    try:
        failures = run(GfwClient(token), conn, zones)
    finally:
        conn.close()
    for f in failures:
        print(f, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
