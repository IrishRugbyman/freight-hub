"""``GET /api/brief``: serves the newest stored brief, read-only, with an honest empty state."""

from __future__ import annotations

from datetime import timedelta

import duckdb
import pytest
from analytics import brief
from brief_world import (
    AS_OF,
    new_db,
    seed_events,
    seed_feed,
    seed_queue,
    seed_transits,
    standard_feed,
)
from fastapi.testclient import TestClient


def _client(monkeypatch, path) -> TestClient:
    monkeypatch.setenv("ANALYTICS_DB", str(path))
    from app.main import app

    return TestClient(app)


@pytest.fixture
def brief_client(tmp_path, monkeypatch):
    """A client over an analytics DB holding one computed brief with a transit drop."""
    path = tmp_path / "freight_analytics.duckdb"
    conn = new_db(path)
    standard_feed(conn)
    seed_transits(conn, "gibraltar", 20, now_count=4)
    seed_transits(conn, "dover_channel", 12)
    seed_queue(conn, "rotterdam", 10)
    seed_events(conn, "sts", 2)
    brief.run_stage(conn, AS_OF)
    conn.close()
    return _client(monkeypatch, path)


def test_brief_serves_ranked_items_with_baseline_and_deviation(brief_client):
    r = brief_client.get("/api/brief")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is True
    assert body["as_of"].startswith("2026-11-02T06:20")
    assert body["coverage"]["ok"] is True
    assert body["n_signal"] == 1 and body["n_suppressed"] == 0
    first = body["items"][0]
    assert (first["rank"], first["kind"], first["key"]) == (1, "transits", "gibraltar")
    assert first["status"] == "signal" and first["direction"] == "down"
    assert first["value"] == 4.0 and first["baseline_median"] == 20.0
    assert first["delta"] == -16.0 and first["z"] < -3
    assert first["details"] == {"by_direction": {"northbound": 4}}
    assert [i["rank"] for i in body["items"]] == list(range(1, len(body["items"]) + 1))
    # The rules are published with the data so the page can state them.
    assert body["params"]["baseline_days"] == 28 and body["params"]["signal_z"] == 3.0


def test_brief_coverage_suppressed_items_carry_the_reason_and_no_direction(tmp_path, monkeypatch):
    path = tmp_path / "freight_analytics.duckdb"
    conn = new_db(path)
    cut = AS_OF.replace(minute=0) - timedelta(hours=7)
    seed_feed(conn, {"gibraltar": (30, 20, 10)}, skip=lambda h: h > cut)
    seed_transits(conn, "gibraltar", 20, now_count=4)
    brief.run_stage(conn, AS_OF)
    conn.close()
    body = _client(monkeypatch, path).get("/api/brief").json()
    assert body["coverage"]["ok"] is False
    assert "hourly buckets" in body["coverage"]["reason"]
    assert body["n_signal"] == 0 and body["n_suppressed"] == len(body["items"]) > 0
    for item in body["items"]:
        assert item["status"] == "coverage"
        assert item["direction"] is None
        assert "hourly buckets" in item["reason"]


def test_brief_unjudged_items_serialise_null_not_nan(tmp_path, monkeypatch):
    # A short-history item has a value but a thin baseline; NULL doubles must not leak as NaN
    # (invalid JSON would 500 the endpoint).
    path = tmp_path / "freight_analytics.duckdb"
    conn = new_db(path)
    seed_feed(conn, {"gibraltar": (30, 20, 10)}, days=10)
    seed_transits(conn, "gibraltar", 20, days=10)
    brief.run_stage(conn, AS_OF)
    conn.close()
    r = _client(monkeypatch, path).get("/api/brief")
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert item["status"] == "no_baseline"
    assert item["n_baseline"] < brief.MIN_BASELINE_DAYS


def test_brief_serves_only_the_newest_run(tmp_path, monkeypatch):
    path = tmp_path / "freight_analytics.duckdb"
    conn = new_db(path)
    standard_feed(conn)
    seed_transits(conn, "gibraltar", 20, now_count=4)
    brief.run_stage(conn, AS_OF - timedelta(hours=1))
    brief.run_stage(conn, AS_OF)
    conn.close()
    body = _client(monkeypatch, path).get("/api/brief").json()
    assert body["as_of"].startswith("2026-11-02T06:20")
    assert len({(i["kind"], i["key"]) for i in body["items"]}) == len(body["items"])


def test_brief_empty_state_when_no_brief_has_been_computed(tmp_path, monkeypatch):
    # The analytics DB exists (an older build, before the brief stage) but has no brief rows.
    path = tmp_path / "freight_analytics.duckdb"
    duckdb.connect(str(path)).close()
    r = _client(monkeypatch, path).get("/api/brief")
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is False
    assert body["items"] == [] and body["coverage"] is None and body["as_of"] is None
    assert body["params"]["window_hours"] == 24


def test_brief_empty_state_when_the_database_is_missing(tmp_path, monkeypatch):
    r = _client(monkeypatch, tmp_path / "does_not_exist.duckdb").get("/api/brief")
    assert r.status_code == 200 and r.json()["available"] is False


def test_brief_endpoint_opens_the_database_read_only(brief_client, monkeypatch):
    # Hard rule: the API never writes. Spy on every connection the request opens.
    real = duckdb.connect
    opened: list[bool] = []

    def spy(path, *a, read_only=False, **k):
        opened.append(read_only)
        return real(path, *a, read_only=read_only, **k)

    monkeypatch.setattr(duckdb, "connect", spy)
    assert brief_client.get("/api/brief").json()["available"] is True
    assert opened and all(opened)
