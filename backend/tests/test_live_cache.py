"""Locked-read fallbacks in app/live.py, and the /api/health lock budget.

On 2026-10-29 /api/health took 27.2 s (three sequential reads, each exhausting a 9 s
lock-retry budget while the collector held the write lock) and answered with a cached
frame of 4,460 vessels last updated 2026-10-13. A cached frame may stand in for a locked
read only while it is recent, and the health path must answer within seconds.
"""

from __future__ import annotations

import time

import pandas as pd
import pytest
from app import db, live


@pytest.fixture
def locked_db(client, monkeypatch):
    """The seeded `client` DB with every read failing as if the writer held the lock."""
    calls: list[int] = []

    def locked(sql, params=None, retries=30, db=None):
        calls.append(retries)
        return pd.DataFrame()

    monkeypatch.setattr(live.db, "query", locked)
    monkeypatch.setitem(live._feed_cache, "status", None)
    return calls


def _prime(cache: dict, age_s: float) -> pd.DataFrame:
    frame = pd.DataFrame({"mmsi": [1], "updated_ts": [pd.Timestamp("2026-10-13")]})
    cache.update(df=frame, ts=time.monotonic() - age_s, path=str(db.db_path()))
    return frame


def test_live_all_locked_read_serves_recent_cache(locked_db, monkeypatch):
    monkeypatch.setattr(live, "_live_cache", {"df": None, "ts": 0.0, "path": ""})
    frame = _prime(live._live_cache, age_s=live._LIVE_CACHE_TTL + 30)  # past TTL, under max
    assert live.live_all() is frame


def test_live_all_locked_read_drops_cache_older_than_max(locked_db, monkeypatch):
    monkeypatch.setattr(live, "_live_cache", {"df": None, "ts": 0.0, "path": ""})
    _prime(live._live_cache, age_s=live._LIVE_STALE_MAX_S + 1)
    assert live.live_all().empty


def test_live_visible_locked_read_drops_cache_older_than_max(locked_db, monkeypatch):
    monkeypatch.setattr(live, "_live_visible_cache", {"df": None, "ts": 0.0, "path": ""})
    _prime(live._live_visible_cache, age_s=live._LIVE_STALE_MAX_S + 1)
    assert live.live_visible().empty


def test_health_locked_reads_use_short_budget_and_report_no_data(client, locked_db, monkeypatch):
    monkeypatch.setattr(live, "_live_cache", {"df": None, "ts": 0.0, "path": ""})
    _prime(live._live_cache, age_s=live._LIVE_STALE_MAX_S + 1)
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["tracked"] == 0
    assert body["last_update"] is None
    assert body["feed"]["state"] == "unknown"
    assert locked_db and all(n == live.HEALTH_RETRIES for n in locked_db)
    # worst case is len(calls) * HEALTH_RETRIES * 0.3 s; it was 3 * 30 * 0.3 = 27 s
    assert len(locked_db) * live.HEALTH_RETRIES * 0.3 <= 10


def test_feed_status_known_answer_is_cached(client, monkeypatch):
    monkeypatch.setitem(live._feed_cache, "status", None)
    first = live.feed_status()
    assert first.state != "unknown"
    calls = []
    monkeypatch.setattr(live.db, "query", lambda *a, **k: calls.append(1) or pd.DataFrame())
    assert live.feed_status() == first
    assert calls == []


def test_feed_status_unknown_is_not_cached(locked_db):
    assert live.feed_status().state == "unknown"
    assert live._feed_cache["status"] is None
