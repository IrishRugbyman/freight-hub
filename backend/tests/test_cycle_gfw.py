"""The Hormuz tile and radar endpoint on /cycle, fed from a seeded gfw.duckdb.

Runs against the committed registry (so a Hormuz entry without a falsifier fails here) with the
real resolver reading a temp ``GFW_DB``. A missing file must degrade to "no reading", never 500.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from app import cycle as _cycle
from fastapi.testclient import TestClient
from registry import fetch_gfw as g

SIGNAL_ID = "hormuz_gfw_presence"
TOKEN = "tok-SECRET-9f8e7d6c5b4a"
ZONE = g.Zone("hormuz", "Strait of Hormuz", 55.8, 57.2, 25.8, 27.0, radar=True)
NOW = datetime(2026, 11, 2, 6, 0)


def _seed_ais(path, counts: dict[date, int]) -> None:
    conn = g.connect(path)
    if counts:
        g.store_ais(
            conn,
            "hormuz",
            min(counts),
            max(counts),
            [(d, n, float(n * 8)) for d, n in sorted(counts.items())],
            NOW,
        )
    conn.close()


def _pass(
    day: date, hour: int, detections: int, matched: int, full: bool, phase: int
) -> g.RadarPass:
    return g.RadarPass(
        pass_start=datetime(day.year, day.month, day.day, hour),
        pass_end=datetime(day.year, day.month, day.day, hour),
        detections=detections,
        matched=matched,
        unmatched=detections - matched,
        lon_min=55.8,
        lon_max=57.2 if full else 56.4,
        lat_min=25.8,
        lat_max=27.0,
        lon_cover=1.0 if full else 0.43,
        lat_cover=1.0,
        full_coverage=full,
        orbit_phase=phase,
    )


@pytest.fixture
def real_registry(monkeypatch):
    monkeypatch.delenv("CYCLE_REGISTRY", raising=False)
    # Hermetic: every other live signal reads PostgreSQL or the analytics DB, so stub them.
    for key in list(_cycle.DEFAULT_RESOLVERS):
        if not key.startswith("gfw:"):
            monkeypatch.setitem(_cycle.DEFAULT_RESOLVERS, key, lambda: _cycle.Resolved(value=None))
    _cycle._cached_registry.cache_clear()
    from app.routers import cycle as router

    router._cycle_cache["signals"] = None
    yield
    _cycle._cached_registry.cache_clear()
    router._cycle_cache["signals"] = None


@pytest.fixture
def gfw_path(tmp_path, monkeypatch):
    path = tmp_path / "gfw.duckdb"
    monkeypatch.setenv("GFW_DB", str(path))
    monkeypatch.setenv("GFW_API_TOKEN", TOKEN)  # must never reach a response
    return path


@pytest.fixture
def client(real_registry) -> TestClient:
    from app.main import app

    return TestClient(app)


def _tile(client) -> dict:
    body = client.get("/api/cycle/signals").json()
    return next(s for s in body["signals"] if s["id"] == SIGNAL_ID)


def _recent(n: int, level: int = 50, end: date | None = None) -> dict[date, int]:
    end = end or date.today() - timedelta(days=4)
    return {end - timedelta(days=i): level + (i % 3) for i in range(n)}


# --------------------------------------------------------------- the registry


def test_registry_carries_the_hormuz_signal_with_every_required_field(real_registry):
    spec = _cycle.get_registry().by_id(SIGNAL_ID)

    assert spec is not None
    assert spec.tier == "live" and spec.resolver == "gfw:hormuz_ais"
    assert spec.direction == "above" and spec.threshold_value == 107.0
    assert spec.falsifier and spec.expected_lag and spec.threshold_label
    assert spec.attribution == "Powered by Global Fishing Watch"
    assert spec.attribution_url == "https://globalfishingwatch.org"


def test_registry_no_longer_publishes_hormuz_as_a_permanent_gap(real_registry):
    reg = _cycle.get_registry()

    assert reg.by_id("hormuz_transits") is None
    tanker = next(s for s in reg.subsectors if s["id"] == "tanker")
    assert "no receiver coverage" in tanker["coverage_note"]
    assert "Global Fishing Watch" in tanker["coverage_note"]
    assert "never merged" in tanker["coverage_note"]


# --------------------------------------------------------------- the tile


def test_tile_reports_the_seven_day_mean_of_observed_days_with_its_lag(client, gfw_path):
    end = date.today() - timedelta(days=4)
    counts = {end - timedelta(days=i): 40 + 2 * i for i in range(10)}  # newest = 40
    _seed_ais(gfw_path, counts)

    tile = _tile(client)

    last7 = [40 + 2 * i for i in range(7)]
    assert tile["value"] == pytest.approx(sum(last7) / 7)
    assert tile["as_of"] == end.isoformat()
    assert tile["tier"] == "live"
    assert "4 days behind" in tile["value_note"]
    assert "distinct cargo MMSI" in tile["value_note"]
    assert len(tile["spark"]) == 10 and tile["spark"][-1] == 40.0  # oldest first


def test_tile_state_is_holding_while_traffic_stays_far_below_the_reference(client, gfw_path):
    _seed_ais(gfw_path, _recent(14, level=50))

    tile = _tile(client)

    assert tile["state"] == "holding"
    assert tile["distance_pct"] < 0


def test_tile_breaches_when_the_mean_recovers_over_the_threshold(client, gfw_path):
    _seed_ais(gfw_path, _recent(14, level=125))

    assert _tile(client)["state"] == "breached"


def test_tile_goes_stale_when_the_fetcher_stops(client, gfw_path):
    _seed_ais(gfw_path, _recent(14, end=date.today() - timedelta(days=20)))

    tile = _tile(client)

    assert tile["stale"] is True
    assert tile["value"] is not None  # still shown, labelled with its as-of


def test_tile_withholds_the_mean_when_too_few_days_were_observed(client, gfw_path):
    end = date.today() - timedelta(days=4)
    _seed_ais(gfw_path, {end: 50, end - timedelta(days=1): 52, end - timedelta(days=30): 48})

    tile = _tile(client)

    assert tile["value"] is None
    assert tile["state"] == "unknown"
    assert "withheld" in tile["value_note"]


def test_tile_does_not_count_a_missing_day_as_zero(client, gfw_path):
    end = date.today() - timedelta(days=4)
    days = [end, end - timedelta(days=1), end - timedelta(days=3), end - timedelta(days=5)]
    _seed_ais(gfw_path, dict.fromkeys(days, 60))

    assert _tile(client)["value"] == 60.0  # four observed days, mean 60, not 4*60/7


def test_tile_with_no_gfw_file_is_a_no_reading_tile_not_an_error(client, tmp_path, monkeypatch):
    monkeypatch.setenv("GFW_DB", str(tmp_path / "does-not-exist.duckdb"))

    r = client.get("/api/cycle/signals")

    assert r.status_code == 200
    tile = next(s for s in r.json()["signals"] if s["id"] == SIGNAL_ID)
    assert tile["value"] is None and tile["state"] == "unknown"
    assert tile["falsifier"] and tile["attribution_url"]


def test_tile_with_an_empty_gfw_file_is_a_no_reading_tile(client, gfw_path):
    _seed_ais(gfw_path, {})

    tile = _tile(client)

    assert tile["value"] is None and tile["state"] == "unknown"


def test_tile_carries_the_attribution_and_the_lumping_caveat(client, gfw_path):
    _seed_ais(gfw_path, _recent(14))

    tile = _tile(client)

    assert tile["attribution"] == "Powered by Global Fishing Watch"
    assert tile["attribution_url"] == "https://globalfishingwatch.org"
    assert "tankers with bulk carriers" in tile["caveat"]
    assert "never added to our own" in tile["caveat"]


def test_tile_leaves_the_other_signals_without_an_attribution(client, gfw_path):
    _seed_ais(gfw_path, _recent(14))

    others = [s for s in client.get("/api/cycle/signals").json()["signals"] if s["id"] != SIGNAL_ID]

    assert others and all(s["attribution"] == "" for s in others)


# --------------------------------------------------------------- the radar


def _seed_passes(path, passes: list[g.RadarPass]) -> None:
    conn = g.connect(path)
    days = [p.pass_start.date() for p in passes]
    g.store_passes(conn, "hormuz", min(days), max(days), passes, NOW)
    conn.close()


def test_radar_returns_only_full_coverage_passes_on_the_dominant_orbit(client, gfw_path):
    d = date(2026, 10, 1)
    passes = [
        _pass(d, 14, 118, 39, True, 0),  # comparable
        _pass(d + timedelta(days=6), 14, 140, 50, True, 0),  # comparable
        _pass(d + timedelta(days=1), 14, 26, 9, False, 1),  # partial strip next day
        _pass(d + timedelta(days=2), 2, 80, 30, False, 2),  # partial, other orbit
        _pass(d + timedelta(days=9), 14, 120, 40, True, 3),  # full but another repeat: excluded
    ]
    _seed_passes(gfw_path, passes)

    body = client.get("/api/cycle/radar").json()

    assert [p["detections"] for p in body["passes"]] == [118, 140]
    assert body["orbit_phase"] == 0
    assert (body["passes_total"], body["passes_full"]) == (5, 3)
    assert body["passes"][0]["unmatched_share"] == pytest.approx(79 / 118, abs=0.001)
    assert body["orbit_repeat_days"] == 6


def test_radar_never_returns_a_partial_pass_however_large(client, gfw_path):
    d = date(2026, 10, 1)
    _seed_passes(
        gfw_path,
        [_pass(d, 14, 118, 39, True, 0), _pass(d + timedelta(days=1), 2, 500, 5, False, 0)],
    )

    body = client.get("/api/cycle/radar").json()

    assert [p["detections"] for p in body["passes"]] == [118]


def test_radar_carries_attribution_definition_and_caveat(client, gfw_path):
    _seed_passes(gfw_path, [_pass(date(2026, 10, 1), 14, 118, 39, True, 0)])

    body = client.get("/api/cycle/radar").json()

    assert body["attribution"] == "Powered by Global Fishing Watch"
    assert body["attribution_url"] == "https://globalfishingwatch.org"
    assert "90%" in body["definition"] and "6 days" in body["definition"]
    assert "not a dark-fleet count" in body["caveat"]


def test_radar_with_no_gfw_file_is_empty_but_valid(client, tmp_path, monkeypatch):
    monkeypatch.setenv("GFW_DB", str(tmp_path / "missing.duckdb"))

    r = client.get("/api/cycle/radar")

    assert r.status_code == 200
    body = r.json()
    assert body["passes"] == [] and body["as_of"] is None and body["passes_total"] == 0


def test_radar_with_only_partial_passes_returns_none_but_counts_them(client, gfw_path):
    _seed_passes(gfw_path, [_pass(date(2026, 10, 1), 2, 70, 20, False, 4)])

    body = client.get("/api/cycle/radar").json()

    assert body["passes"] == [] and body["passes_total"] == 1 and body["passes_full"] == 0
    assert body["orbit_phase"] is None


def test_radar_rejects_a_zone_it_does_not_judge(client, gfw_path):
    assert client.get("/api/cycle/radar?zone=suez").status_code == 404


# --------------------------------------------------------------- the token


def test_no_cycle_response_contains_the_token_or_its_name(client, gfw_path):
    _seed_ais(gfw_path, _recent(14))
    _seed_passes(gfw_path, [_pass(date(2026, 10, 1), 14, 118, 39, True, 0)])

    for url in (
        "/api/cycle/signals",
        "/api/cycle/subsectors",
        "/api/cycle/radar",
        "/api/cycle/series?series=BDI&years=1",
    ):
        text = client.get(url).text
        assert TOKEN not in text, url
        assert "GFW_API_TOKEN" not in text, url
        assert "Bearer" not in text, url
