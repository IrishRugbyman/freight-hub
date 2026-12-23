"""Global Fishing Watch port visits: parsing, paging and the nightly replacement."""

import json

import duckdb
import httpx
import pandas as pd
import pytest
from registry import fetch_gfw as gfw

NOW = pd.Timestamp("2026-12-22 01:40")


def _event(id_="e1", mmsi="209719000", start="2026-12-15T06:00:00.000Z", conf="4", **over):
    return {
        "id": id_,
        "start": start,
        "end": "2026-12-16T12:30:00.000Z",
        "position": {"lat": 51.8, "lon": -8.2},
        "vessel": {"ssvid": mmsi, "type": "cargo"},
        "port_visit": {
            "confidence": conf,
            "startAnchorage": {
                "anchorageId": "a1",
                "id": "irl-cork",
                "name": "CORK",
                "atDock": False,
                "lat": 51.83,
                "lon": -8.27,
            },
            "endAnchorage": {"id": "irl-whitegate", "lat": 51.82, "lon": -8.25},
        },
    } | over


def _http(handler) -> httpx.Client:
    return httpx.Client(base_url=gfw.BASE, transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch):
    monkeypatch.setattr(gfw.time, "sleep", lambda _s: None)


@pytest.fixture
def store():
    conn = duckdb.connect()
    conn.execute(gfw.SCHEMA)
    yield conn
    conn.close()


def test_parse_visit_keeps_where_it_opened_and_where_it_closed():
    v = gfw.parse_visit(_event())
    assert (v["mmsi"], v["confidence"], v["port_id"]) == (209719000, 4, "irl-cork")
    assert (v["lat"], v["lon"], v["end_port_id"]) == (51.83, -8.27, "irl-whitegate")
    assert v["start_ts"] == pd.Timestamp("2026-12-15 06:00")
    assert v["end_ts"] == pd.Timestamp("2026-12-16 12:30")


def test_parse_visit_without_anchorages_uses_the_event_position():
    v = gfw.parse_visit(_event(port_visit={"confidence": "3"}))
    assert (v["lat"], v["lon"], v["port_id"], v["end_lat"]) == (51.8, -8.2, None, None)


def test_fetch_visits_follows_the_pages_and_every_block_of_ids(monkeypatch):
    monkeypatch.setattr(gfw, "_IDS_PER_REQUEST", 2)
    asked = []

    def handler(request):
        body, offset = json.loads(request.content), int(request.url.params["offset"])
        asked.append((body["vessels"], offset))
        name = f"{body['vessels'][0]}-{offset}"
        more = 1 if body["vessels"][0] == "a" and offset == 0 else None
        return httpx.Response(201, json={"entries": [_event(name)], "nextOffset": more})

    got = gfw.fetch_visits(_http(handler), ["a", "b", "c"], NOW.normalize(), NOW.normalize())
    assert asked == [(["a", "b"], 0), (["a", "b"], 1), (["c"], 0)]
    assert got["event_id"].tolist() == ["a-0", "a-1", "c-0"]


def test_a_passing_refusal_is_tried_again_and_a_lasting_one_raises():
    answers = iter([httpx.Response(524), httpx.Response(200, json={"ok": 1})])
    assert gfw._call(_http(lambda _r: next(answers)), "GET", "/x") == {"ok": 1}
    with pytest.raises(RuntimeError, match="422"):
        gfw._call(_http(lambda _r: httpx.Response(422, text="bad")), "GET", "/x")


def test_search_ids_asks_in_halves_when_the_answer_is_cut():
    asked = []

    def handler(request):
        ships = [s.split("'")[1] for s in request.url.params["where"].split(" OR ")]
        asked.append(len(ships))
        info = [{"ssvid": s, "id": f"id-{s}"} for s in ships] + [{"ssvid": "9", "id": "other"}]
        total = 99 if len(ships) == 4 else 1
        return httpx.Response(200, json={"total": total, "entries": [{"selfReportedInfo": info}]})

    assert gfw.search_ids(_http(handler), [1, 2, 3, 4]) == [(m, f"id-{m}") for m in (1, 2, 3, 4)]
    assert asked == [4, 2, 2]


def test_ids_are_looked_up_once_then_again_when_old(store, monkeypatch):
    asked = []
    monkeypatch.setattr(gfw, "search_ids", lambda _h, s: asked.append(s) or [(s[0], f"v{s[0]}")])
    assert gfw.update_ids(store, None, [1, 2], NOW) == 2
    assert gfw.update_ids(store, None, [1, 2, 3], NOW + gfw._DAY) == 1
    assert gfw.update_ids(store, None, [1, 2, 3], NOW + 45 * gfw._DAY, limit=1) == 1
    assert asked == [[1, 2], [3], [1]]


def _frame(*events) -> pd.DataFrame:
    return pd.DataFrame([gfw.parse_visit(e) for e in events], columns=gfw.COLUMNS)


def test_a_visit_republished_with_another_id_replaces_the_open_one(store):
    first, last = pd.Timestamp("2026-12-08"), pd.Timestamp("2026-12-23")
    gfw.store_visits(store, _frame(_event("open", conf="3")), first, last, NOW)
    later = NOW + gfw._DAY
    both = _frame(_event("closed"), _event("new", start="2026-12-15T20:00:00Z"))
    gfw.store_visits(store, both, first, last, later)
    rows = store.execute(
        "SELECT event_id, first_seen FROM port_visits ORDER BY start_ts"
    ).fetchall()
    assert rows == [("closed", NOW), ("new", later)]


def test_visits_outside_the_days_read_are_kept(store):
    old = _event("old", start="2026-11-01T00:00:00Z", end="2026-11-02T00:00:00Z")
    gfw.store_visits(store, _frame(old), pd.Timestamp("2026-11-01"), NOW, NOW)
    gfw.store_visits(store, _frame(_event()), pd.Timestamp("2026-12-08"), NOW, NOW)
    assert store.execute("SELECT count(*) FROM port_visits").fetchone() == (2,)


@pytest.fixture
def one_ship(tmp_path, monkeypatch):
    monkeypatch.setenv("GFW_DB", str(tmp_path / "gfw.duckdb"))
    monkeypatch.setattr(gfw, "our_ships", lambda: [209719000])
    monkeypatch.setattr(gfw, "client", lambda: _http(lambda _r: None))
    monkeypatch.setattr(gfw, "search_ids", lambda _h, _s: [(209719000, "v1")])


def test_run_fails_when_the_feed_has_stopped(one_ship, monkeypatch):
    monkeypatch.setattr(gfw, "fetch_visits", lambda *_a: _frame(_event()))
    assert gfw.run(now=NOW) == 1
    with pytest.raises(RuntimeError, match="stop at 2026-12-16"):
        gfw.run(now=NOW + 10 * gfw._DAY)


def test_an_empty_answer_fails_and_keeps_the_store(one_ship, monkeypatch, tmp_path):
    monkeypatch.setattr(gfw, "fetch_visits", lambda *_a: _frame(_event()))
    gfw.run(now=NOW)
    monkeypatch.setattr(gfw, "fetch_visits", lambda *_a: _frame())
    with pytest.raises(RuntimeError, match="no visit"):
        gfw.run(now=NOW)
    conn = duckdb.connect(str(tmp_path / "gfw.duckdb"), read_only=True)
    assert conn.execute("SELECT count(*) FROM port_visits").fetchone() == (1,)
    conn.close()


def test_client_without_a_token_raises(monkeypatch):
    monkeypatch.delenv("GFW_API_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="GFW_API_TOKEN"):
        gfw.client()
