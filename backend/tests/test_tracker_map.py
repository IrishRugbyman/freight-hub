"""Tracker map endpoints: slim ship list, single ship, search, replay, merged port calls."""

from __future__ import annotations

import os
from datetime import timedelta

import duckdb
import numpy as np
import pytest
from app.routers import replay
from app.routers.replay import ship_changes
from conftest import _NOW


@pytest.fixture(autouse=True)
def _fresh_replay_cache(monkeypatch):
    monkeypatch.setattr(replay, "_cache", {"key": None, "ts": 0.0, "df": None})


# ---- /api/map/vessels ----


def test_map_vessels_unfiltered_lists_the_same_ships_as_vessels(client):
    full = {v["mmsi"]: v for v in client.get("/api/vessels").json()}
    slim = {v["mmsi"]: v for v in client.get("/api/map/vessels").json()}
    assert slim.keys() == full.keys() == {1001, 1002, 1003, 1004, 1005}
    for mmsi, v in slim.items():
        for field in ("name", "kind", "segment", "region", "nav_status", "stale", "sog", "heading"):
            assert v[field] == full[mmsi][field], (mmsi, field)
        assert v["updated_ts"][:19] == full[mmsi]["updated_ts"][:19]


def test_map_vessels_ocean_drops_only_small_ships(client):
    rows = client.get("/api/map/vessels", params={"ocean": "true"}).json()
    assert {v["mmsi"] for v in rows} == {1001, 1002, 1003, 1005}


def test_map_vessels_stale_flag_follows_the_three_hour_limit(client):
    stale = {v["mmsi"]: v["stale"] for v in client.get("/api/map/vessels").json()}
    assert stale[1005] is True
    assert stale[1003] is False


def test_map_vessels_missing_database_returns_empty_list(empty_client):
    r = empty_client.get("/api/map/vessels")
    assert r.status_code == 200
    assert r.json() == []


def test_vessels_filters_do_not_leak_into_the_next_request(client):
    client.get("/api/map/vessels", params={"kind": "tanker"})
    assert len(client.get("/api/map/vessels").json()) == 5


# ---- /api/vessels/{mmsi} and /api/vessels/search ----


def test_vessel_known_mmsi_returns_full_record(client):
    v = client.get("/api/vessels/1003").json()
    assert v["name"] == "VLCC A"
    assert v["imo"] == 9876543
    assert v["draught"] == 20.5


def test_vessel_unheard_mmsi_returns_null(client):
    r = client.get("/api/vessels/9999")
    assert r.status_code == 200
    assert r.json() is None


def test_search_finds_small_ships_the_map_hides(client):
    assert [v["mmsi"] for v in client.get("/api/vessels/search?q=coast").json()] == [1004]


def test_search_ranks_name_prefix_before_name_containing(client):
    names = [v["name"] for v in client.get("/api/vessels/search?q=cape").json()]
    assert names == ["CAPE A", "CAPE B", "STALE CAPE"]


@pytest.mark.parametrize("q", ["1003", "9876543"])
def test_search_matches_mmsi_and_imo(client, q):
    assert [v["mmsi"] for v in client.get("/api/vessels/search", params={"q": q}).json()] == [1003]


@pytest.mark.parametrize("q", ["", "   ", "no such ship", "(", "[a"])
def test_search_blank_unmatched_or_regex_characters_returns_empty(client, q):
    r = client.get("/api/vessels/search", params={"q": q})
    assert r.status_code == 200
    assert r.json() == []


# ---- replay ----


def _changes(frames, lats, n):
    return ship_changes(np.array(frames), np.array(lats, float), np.zeros(len(frames)), n)


def test_ship_changes_moored_ship_keeps_one_entry():
    assert _changes([0, 1, 2], [5, 5, 5], 3) == ([0], [5.0], [0.0])


def test_ship_changes_silence_hides_the_ship_then_shows_it_again():
    f, lat, lon = _changes([0, 1, 4], [5, 5, 5], 5)
    assert f == [0, 2, 4]
    assert lat == [5.0, None, 5.0]
    assert lon == [0.0, None, 0.0]


def test_ship_changes_not_heard_at_the_end_disappears():
    f, lat, _ = _changes([1, 2], [5, 6], 5)
    assert f == [1, 2, 3]
    assert lat == [5.0, 6.0, None]


def test_replay_returns_stored_positions_inside_the_window(client_with_snaps):
    d = client_with_snaps.get("/api/replay").json()
    assert len(d["frames"]) == 3  # the 30 h old snapshot is outside
    assert d["frames"] == sorted(d["frames"])
    (ship,) = d["ships"]
    assert ship["mmsi"] == 1003
    assert ship["name"] == "VLCC A"
    assert ship["f"] == [0, 1, 2]
    assert ship["lat"] == [25.9, 26.0, 26.1]


def test_replay_filters_apply(client_with_snaps):
    assert client_with_snaps.get("/api/replay?kind=bulk").json()["ships"] == []
    assert len(client_with_snaps.get("/api/replay?kind=tanker").json()["ships"]) == 1


def test_replay_leaves_out_fixes_older_than_the_stale_limit(client_with_snaps, tmp_path):
    conn = duckdb.connect(str(tmp_path / "ais_positions.duckdb"))
    conn.execute(
        "UPDATE ais_snapshots SET pos_ts = ? WHERE snapshot_ts = ?",
        [_NOW - timedelta(hours=4), _NOW],
    )
    conn.close()
    (ship,) = client_with_snaps.get("/api/replay").json()["ships"]
    assert ship["lat"] == [25.9, 26.0]


def test_replay_missing_database_returns_empty(empty_client):
    assert empty_client.get("/api/replay").json() == {"frames": [], "ships": []}


# ---- port calls ----


def test_voyages_overlapping_fragments_are_one_port_call(analytics_client):
    conn = duckdb.connect(os.environ["ANALYTICS_DB"])
    conn.execute("DELETE FROM anchored_episodes")
    hour = timedelta(hours=1)
    # One 10 h stay seen by five hourly runs, then a separate stay a day later.
    rows = [
        (1002, "singapore_east", _NOW - (60 - i) * hour, _NOW - (54 - i) * hour, "bulk", "Capesize")
        for i in range(5)
    ]
    rows.append((1002, "singapore_east", _NOW - 20 * hour, _NOW - 14 * hour, "bulk", "Capesize"))
    conn.executemany("INSERT INTO anchored_episodes VALUES (?,?,?,?,?,?)", rows)
    conn.close()
    events = analytics_client.get("/api/vessels/1002/voyages").json()["events"]
    calls = [e for e in events if e["type"] == "port_call"]
    assert [c["dwell_hours"] for c in calls] == [10.0, 6.0]
