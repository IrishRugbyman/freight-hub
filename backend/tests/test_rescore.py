"""Rescoring every stored ship (registry/rescore.py), on a temporary ``vessels`` table."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import duckdb
import psycopg2
import pytest
from registry.rescore import EventsUnavailable, load_event_counts, rescore

_NOW = datetime.now(UTC).replace(tzinfo=None)


@pytest.fixture
def pg():
    """A session whose ``vessels`` is an empty temporary table that shadows the real one."""
    conn = psycopg2.connect("postgresql:///market_data")
    conn.cursor().execute("CREATE TEMP TABLE vessels (LIKE public.vessels)")
    conn.commit()
    yield conn
    conn.close()


def _add(pg, imo: int, **cols) -> None:
    row = {
        "imo": imo,
        "mmsi": imo * 10,
        "ship_type": "Bulk Carrier",
        "year_built": 2020,
        "pi_club": "UK P&I Club",
        "class_society": "DNV (IACS)",
        "owner": "BIG CO",
        "fetch_ok": True,
        "risk_score": 0,
        "risk_indicators": "[]",
        **cols,
    }
    with pg, pg.cursor() as cur:
        cur.execute(
            f"INSERT INTO vessels ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})",
            list(row.values()),
        )


def _get(pg, imo: int) -> tuple:
    with pg.cursor() as cur:
        cur.execute(
            "SELECT risk_score, risk_indicators, class_society FROM vessels WHERE imo = %s", [imo]
        )
        score, fired, society = cur.fetchone()
    return score, json.loads(fired) if fired else None, society


def test_rescore_drops_the_points_and_the_month_of_a_misread_class(pg):
    _add(pg, 1, class_society="November 2026", risk_score=15,
         risk_indicators='["Class not IACS: November 2026"]')  # fmt: skip
    _add(pg, 2)
    assert rescore(pg, {}) == 1
    assert _get(pg, 1) == (0, [], None)


def test_rescore_uses_current_events_and_forgets_old_ones(pg):
    _add(pg, 1, risk_score=12, risk_indicators='["1 AIS gap event in last 90 days"]')
    _add(pg, 2)
    assert rescore(pg, {20: {"gap": 2}}) == 2
    assert _get(pg, 1)[:2] == (0, [])
    assert _get(pg, 2)[:2] == (24, ["2 AIS gap events in last 90 days"])


def test_rescore_leaves_ships_without_a_registry_page_alone(pg):
    _add(pg, 1, fetch_ok=False, risk_score=None, risk_indicators=None)
    assert rescore(pg, {10: {"gap": 2}}) == 0
    assert _get(pg, 1)[:2] == (None, None)


def test_rescore_sanctioned_ship_is_100_and_a_lone_ship_owner_is_no_indicator(pg):
    _add(pg, 1, ofac_sanctioned=True)
    _add(pg, 2, owner="ONE SHIP LTD", risk_score=8,
         risk_indicators='["Single-vessel owner (possible shell company)"]')  # fmt: skip
    rescore(pg, {})
    assert _get(pg, 1)[0] == 100
    assert _get(pg, 2)[:2] == (0, [])


def test_rescore_twice_changes_nothing_the_second_time(pg):
    _add(pg, 1, class_society="May 2026", year_built=1990, ship_type="Crude Oil Tanker")
    assert rescore(pg, {}) == 1
    assert rescore(pg, {}) == 0


def _events(tmp_path, monkeypatch, rows: list[tuple]) -> None:
    path = tmp_path / "analytics.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE ais_events (event_id VARCHAR, type VARCHAR, mmsi BIGINT, mmsi2 BIGINT, "
        "start_ts TIMESTAMP, end_ts TIMESTAMP, lat DOUBLE, lon DOUBLE, region VARCHAR, "
        "kind VARCHAR, segment VARCHAR, details VARCHAR)"
    )
    for i, (kind, mmsi, mmsi2, age_days) in enumerate(rows):
        ts = _NOW - timedelta(days=age_days)
        con.execute(
            "INSERT INTO ais_events VALUES (?,?,?,?,?,?,1.0,1.0,NULL,NULL,NULL,'{}')",
            [str(i), kind, mmsi, mmsi2, ts, ts],
        )
    con.close()
    monkeypatch.setenv("ANALYTICS_DB", str(path))


def test_event_counts_keep_90_days_and_one_contact_per_partner(tmp_path, monkeypatch):
    _events(tmp_path, monkeypatch, [
        ("gap", 1, None, 5), ("gap", 1, None, 50), ("gap", 1, None, 91),
        ("sts", 1, 7, 3), ("sts", 1, 7, 4), ("sts", 1, 8, 5),
    ])  # fmt: skip
    assert load_event_counts(_NOW) == {1: {"gap": 2, "sts": 2}}


def test_event_counts_ignore_position_jumps_and_reroutes(tmp_path, monkeypatch):
    _events(
        tmp_path, monkeypatch, [("spoof", 1, None, 5), ("reroute", 1, None, 5), ("gap", 2, None, 5)]
    )
    assert load_event_counts(_NOW) == {2: {"gap": 1}}


def test_unreadable_events_raise_instead_of_clearing_every_score(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYTICS_DB", str(tmp_path / "missing.duckdb"))
    with pytest.raises(EventsUnavailable):
        load_event_counts(_NOW)
