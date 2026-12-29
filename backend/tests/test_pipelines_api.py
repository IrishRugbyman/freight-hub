"""/api/pipelines with the loaders replaced: what it serves when a source is missing."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pandas as pd
import pytest
from app.pipeline_catalogue import TWINS
from app.routers import pipelines as router
from fastapi.testclient import TestClient
from loaders import gem_pipelines, pipeline_flows, worldmonitor
from loaders.route_geometry import encode

LAST = date(2026, 12, 27)
ROUTE = [[1 + i / 10, 2 + i / 10] for i in range(21)]  # from (1, 2) to (3, 4)


def _gem():
    def row(pid, status):
        base = {"project_id": pid, "tracker": "ggit", "name": pid, "segment": None}
        base |= {"commodity": "gas", "status": status, "countries": '["DZ", "ES"]', "owner": "O"}
        base |= {"capacity_bcm_yr": 8.0, "capacity_mbd": None, "in_service": 2011, "wiki_url": "w"}
        base |= {"length_km": 314.0, "route_kind": "route", "route": json.dumps([encode(ROUTE)])}
        return base | {"release_month": date(2026, 10, 1)}

    # P2055 is Medgaz's offshore part in the match file; nothing of ours is PX.
    return pd.DataFrame([row("P2055", "operating"), row("PX", "proposed")])


def _registry(routes_loaded=True):
    def row(id_, route=None, **kw):
        base = dict.fromkeys(("capacity_mbd", "in_service", "disruption_since", "operator"))
        ends = {"start_lat": 1.0, "start_lon": 2.0, "end_lat": 3.0, "end_lon": 4.0}
        fixed = {"commodity": "gas", "physical_state": "flowing", "commercial_state": "unknown"}
        where = {"from_country": "DZ", "to_country": "ES", "transit_countries": '["MA"]'}
        report = {"status_source": "press", "evidence_text": "Seen.", "evidence_url": "https://x"}
        report |= {"last_evidence_update": date(2026, 12, 5)}
        parts = (base, ends, fixed, where, report, kw)
        row = {"id": id_, "name": id_, "route_json": route}
        for part in parts:
            row |= part
        return row

    df = pd.DataFrame(
        [
            row("medgaz", in_service=2011, operator="Medgaz SA"),
            row("btc"),
            row(TWINS["btc"], json.dumps([ROUTE])),
            row("same-ends", end_lat=1.0, end_lon=2.0),
        ]
    )
    df.attrs["routes_loaded"] = routes_loaded
    return df


def _events(*_):
    cols = ["asset_id", "event_type", "start_date", "end_date", "capacity_offline_bcm"]
    cols += ["capacity_offline_mbd", "short_description"]
    rows = [
        ("medgaz", "war", date(2020, 1, 1), date(2020, 2, 1), 5.0, 0.0, "old"),
        ("medgaz", "weather", date(2024, 1, 1), None, 0.0, 0.0, "open"),
    ]
    return pd.DataFrame(rows, columns=cols)


def _flows(*_):
    days = [LAST - timedelta(days=n) for n in (0, 1, 6, 7, 364, 370, 371)]
    values = [10.0, 20.0, 30.0, 999.0, 100.0, 200.0, 999.0]
    return pd.DataFrame({"pipeline_id": "medgaz", "period_date": days, "net_gwh_d": values})


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(router, "_pipelines_cache", {})
    monkeypatch.setattr(worldmonitor, "load_pipelines_for_map", lambda **k: _registry())
    monkeypatch.setattr(worldmonitor, "load_pipeline_disruptions", _events)
    monkeypatch.setattr(pipeline_flows, "load_pipeline_flows", _flows)
    monkeypatch.setattr(gem_pipelines, "load_gem_pipelines", _gem)
    us = pd.DataFrame(
        [
            {"id": "us", "name": "US", "commodity": "gas", "physical_state": "flowing"}
            | {"from_country": "US", "to_country": "US", "length_miles": 100.0, "route_json": None}
        ]
    )
    monkeypatch.setattr(worldmonitor, "load_rextag_us_only_pipelines", lambda: us)
    from app.main import app

    return TestClient(app)


def _get(api, ok=200):
    r = api.get("/api/pipelines?disrupted_only=false")
    assert r.status_code == ok
    return r.json()


def test_pipelines_row_carries_stored_details(api):
    body = _get(api)
    by_id = {p["id"]: p for p in body["pipelines"]}
    assert set(by_id) == {"medgaz", "btc", "same-ends", "us", "gem-PX"}
    assert body["gem_releases"] == {"gas": "2026-10"}
    m = by_id["medgaz"]
    assert (m["operator"], m["in_service"], m["commercial_state"]) == ("Medgaz SA", 2011, None)
    assert m["transit_countries"] == ["MA"]
    assert (m["physical_state"], m["status_source"], m["status_date"]) == (
        "flowing",
        "report",
        "2026-12-05",
    )
    assert (m["evidence_text"], m["evidence_url"], m["wiki_url"]) == ("Seen.", "https://x", "w")
    assert by_id["gem-PX"]["physical_state"] == "proposed"
    assert by_id["us"]["status_source"] == "none"
    assert [e["description"] for e in m["events"]] == ["open", "old"]
    assert (m["events"][0]["end"], m["events"][1]["end"]) == (None, "2020-02-01")
    assert {k: p["geometry"] for k, p in by_id.items()} == {
        "medgaz": "route",
        "btc": "route",  # borrowed from its twin
        "same-ends": "none",
        "us": "none",
        "gem-PX": "route",
    }
    assert by_id["us"]["length_km"] == 161


def test_pipelines_flow_week_and_year_ago_use_seven_days_each(api):
    flow = {p["id"]: p for p in _get(api)["pipelines"]}["medgaz"]["flow"]
    assert flow["latest_date"] == "2026-12-27"
    assert (flow["week_gwh_d"], flow["year_ago_gwh_d"]) == (20.0, 150.0)


def test_pipelines_routes_missing_is_said_and_retried(api, monkeypatch):
    monkeypatch.setattr(worldmonitor, "load_pipelines_for_map", lambda **k: _registry(False))
    assert _get(api)["routes_loaded"] is False
    until, _ = router._pipelines_cache[False]
    assert until - router.time.monotonic() <= router._RETRY_S


def test_pipelines_complete_answer_is_kept_an_hour(api):
    assert _get(api)["routes_loaded"] is True
    until, _ = router._pipelines_cache[False]
    assert until - router.time.monotonic() > router._TTL_S - 60


def _boom(*_, **__):
    raise RuntimeError("down")


def test_pipelines_registry_down_is_503_not_an_empty_list(api, monkeypatch):
    monkeypatch.setattr(worldmonitor, "load_pipelines_for_map", _boom)
    _get(api, ok=503)


def test_pipelines_registry_down_serves_the_last_answer(api, monkeypatch):
    first = _get(api)
    monkeypatch.setattr(worldmonitor, "load_pipelines_for_map", _boom)
    router._pipelines_cache[False] = (0.0, router._pipelines_cache[False][1])
    assert _get(api) == first


def test_pipelines_flows_down_keeps_the_rest(api, monkeypatch):
    monkeypatch.setattr(pipeline_flows, "load_pipeline_flows", _boom)
    m = {p["id"]: p for p in _get(api)["pipelines"]}["medgaz"]
    assert m["flow"] is None
    assert m["geometry"] == "route"


def test_pipelines_gem_down_keeps_the_registry_and_retries(api, monkeypatch):
    monkeypatch.setattr(gem_pipelines, "load_gem_pipelines", _boom)
    body = _get(api)
    assert {p["id"] for p in body["pipelines"]} == {"medgaz", "btc", "same-ends", "us"}
    assert (body["routes_loaded"], body["gem_releases"]) == (False, {})
    assert router._pipelines_cache[False][0] - router.time.monotonic() <= router._RETRY_S


@pytest.mark.parametrize("encoding", ["gzip", "identity"])
def test_pipelines_same_answer_compressed_or_not(api, encoding):
    want = _get(api)
    r = api.get("/api/pipelines?disrupted_only=false", headers={"Accept-Encoding": encoding})
    assert r.json() == want
    assert r.headers.get("content-encoding", "identity") == encoding


def test_pipeline_flow_history_in_date_order(api):
    body = api.get("/api/pipelines/medgaz/flow").json()
    assert body["dates"] == sorted(body["dates"])
    assert (body["dates"][-1], body["net_gwh_d"][-1]) == ("2026-12-27", 10.0)


def test_pipeline_flow_unmetered_is_404(api):
    assert api.get("/api/pipelines/btc/flow").status_code == 404
