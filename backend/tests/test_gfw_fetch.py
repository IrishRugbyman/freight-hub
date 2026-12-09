"""Tests for the Global Fishing Watch fetcher (registry/fetch_gfw.py).

No network: responses are constructed in the shape the real API returned during the
2026-11-02 probe (one ``entries`` list keyed by dataset, one row per vessel and cell), and
httpx.MockTransport stands in for the gateway.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import httpx
import pytest
from registry import fetch_gfw as g

HORMUZ = g.Zone("hormuz", "Strait of Hormuz", 55.8, 57.2, 25.8, 27.0, radar=True)
NOW = datetime(2026, 11, 2, 6, 0)
TOKEN = "tok-SECRET-0123456789"


def _body(rows: list[dict], key: str = "public-global-presence:v5.0") -> dict:
    return {"total": 1, "metadata": {}, "entries": [{key: rows}]}


def _ais_row(mmsi: str, day: str, hours: int = 1, vtype: str = "CARGO") -> dict:
    return {
        "date": day,
        "mmsi": mmsi,
        "vesselType": vtype,
        "hours": hours,
        "lat": 26.4,
        "lon": 56.3,
    }


def _sar_row(stamp: str, lon: float, lat: float, mmsi: str = "", detections: int = 1) -> dict:
    return {"date": stamp, "mmsi": mmsi, "detections": detections, "lon": lon, "lat": lat}


# ------------------------------------------------------------------- parsing


def test_parse_report_flattens_every_dataset_key():
    payload = {"entries": [{"a:v1": [{"x": 1}, {"x": 2}], "b:v1": [{"x": 3}]}]}

    assert [r["x"] for r in g.parse_report(payload)] == [1, 2, 3]


@pytest.mark.parametrize("payload", [{}, {"entries": []}, {"entries": [{"a:v1": None}]}])
def test_parse_report_treats_a_body_without_rows_as_empty(payload):
    assert g.parse_report(payload) == []


def test_aggregate_ais_counts_a_vessel_once_per_day_across_cells():
    rows = [
        _ais_row("111", "2026-10-20", hours=2),
        _ais_row("111", "2026-10-20", hours=3),  # same vessel, second cell
        _ais_row("222", "2026-10-20"),
        _ais_row("111", "2026-10-21"),
    ]

    assert g.aggregate_ais(rows) == [(date(2026, 10, 20), 2, 6.0), (date(2026, 10, 21), 1, 1.0)]


def test_aggregate_ais_drops_unidentified_and_non_cargo_rows():
    rows = [
        _ais_row("111", "2026-10-20"),
        _ais_row("", "2026-10-20", vtype=""),  # the API returns a few of these
        _ais_row("333", "2026-10-20", vtype="FISHING"),
    ]

    assert g.aggregate_ais(rows) == [(date(2026, 10, 20), 1, 1.0)]


def test_aggregate_ais_gives_a_missing_day_no_row_not_a_zero():
    rows = [_ais_row("1", "2026-10-20"), _ais_row("1", "2026-10-22")]

    assert [d for d, _, _ in g.aggregate_ais(rows)] == [date(2026, 10, 20), date(2026, 10, 22)]


# ----------------------------------------------------------- pass grouping


def _full_footprint(stamp: str) -> list[dict]:
    """Detections spread over the whole box: the corners plus the middle."""
    return [
        _sar_row(stamp, 55.82, 25.81, mmsi="1"),
        _sar_row(stamp, 57.18, 26.98),
        _sar_row(stamp, 56.5, 26.4),
        _sar_row(stamp, 56.0, 26.9),
    ]


def test_group_passes_separates_two_passes_that_share_a_day():
    """02:00 and 14:00 land in one daily bin; the hourly bins keep them apart."""
    rows = [_sar_row("2026-10-21 02:00", 56.0, 26.0), *_full_footprint("2026-10-21 14:00")]

    passes = g.group_passes(rows, HORMUZ)

    assert [p.pass_start for p in passes] == [
        datetime(2026, 10, 21, 2, 0),
        datetime(2026, 10, 21, 14, 0),
    ]


def test_group_passes_merges_consecutive_hours_into_one_pass():
    rows = [
        _sar_row("2026-10-21 13:00", 56.0, 26.0),
        _sar_row("2026-10-21 14:00", 56.1, 26.1),
        _sar_row("2026-10-21 16:00", 56.2, 26.2),  # two hours on: a different pass
    ]

    passes = g.group_passes(rows, HORMUZ)

    assert len(passes) == 2
    assert passes[0].pass_start == datetime(2026, 10, 21, 13, 0)
    assert passes[0].pass_end == datetime(2026, 10, 21, 14, 0)
    assert passes[0].detections == 2


def test_group_passes_counts_matched_and_unmatched_detections():
    rows = [
        _sar_row("2026-10-19 14:00", 56.0, 26.0, mmsi="123456789"),
        _sar_row("2026-10-19 14:00", 56.1, 26.1, detections=2),  # two unmatched in one cell
        _sar_row("2026-10-19 14:00", 56.2, 26.2),
    ]

    (p,) = g.group_passes(rows, HORMUZ)

    assert (p.detections, p.matched, p.unmatched) == (4, 1, 3)


def test_group_passes_judges_a_box_spanning_pass_full_coverage():
    (p,) = g.group_passes(_full_footprint("2026-10-19 14:00"), HORMUZ)

    assert p.full_coverage is True
    assert p.lon_cover == pytest.approx(0.971, abs=0.001)
    assert p.lat_cover == pytest.approx(0.975, abs=0.001)


def test_group_passes_judges_a_western_strip_partial():
    """The 02:00 descending pass measured at Hormuz reached lon 55.8-56.88 of 55.8-57.2."""
    rows = [
        _sar_row("2026-10-21 02:00", 55.81, 25.82),
        _sar_row("2026-10-21 02:00", 56.87, 26.98),
        _sar_row("2026-10-21 02:00", 56.3, 26.4),
    ]

    (p,) = g.group_passes(rows, HORMUZ)

    assert p.lat_cover > 0.9
    assert p.lon_cover == pytest.approx(0.757, abs=0.001)
    assert p.full_coverage is False


def test_group_passes_needs_both_axes_not_just_one():
    rows = [_sar_row("2026-10-19 14:00", 55.8, 26.0), _sar_row("2026-10-19 14:00", 57.2, 26.1)]

    (p,) = g.group_passes(rows, HORMUZ)

    assert p.lon_cover == 1.0
    assert p.full_coverage is False  # wide but only 0.1 degrees of the 1.2 degree height


def test_group_passes_empty_input_gives_no_passes():
    assert g.group_passes([], HORMUZ) == []


def test_orbit_phase_repeats_every_six_days_and_anchors_on_the_measured_pass():
    assert g.orbit_phase(date(2026, 10, 19)) == 0
    assert g.orbit_phase(date(2026, 10, 25)) == 0
    assert g.orbit_phase(date(2026, 10, 13)) == 0  # before the anchor still works
    assert g.orbit_phase(date(2026, 10, 21)) == 2


# -------------------------------------------------------------------- planning


def test_plan_windows_first_run_backfills_the_bounded_history():
    today = date(2026, 11, 2)

    wins = g.plan_windows(None, today)

    assert wins[0][0] == date(2026, 7, 5)  # 120 days back
    assert wins[-1][1] == today


def test_plan_windows_chunks_are_contiguous_and_never_exceed_the_chunk_size():
    wins = g.plan_windows(None, date(2026, 11, 2))

    for (_, prev_end), (nxt_start, _) in zip(wins, wins[1:], strict=False):
        assert (nxt_start - prev_end).days == 1
    assert all((e - s).days + 1 <= g.CHUNK_DAYS + 2 for s, e in wins)


def test_plan_windows_does_not_spend_a_request_on_a_sliver():
    wins = g.plan_windows(None, date(2026, 11, 2))

    assert all((e - s).days >= 2 for s, e in wins)


def test_plan_windows_repulls_the_trailing_ten_days_after_a_daily_run():
    today = date(2026, 11, 2)

    wins = g.plan_windows(date(2026, 11, 1), today)

    assert wins == [(date(2026, 10, 23), today)]


def test_plan_windows_catches_up_after_an_outage_with_overlap():
    today = date(2026, 11, 2)

    wins = g.plan_windows(date(2026, 10, 2), today)

    assert wins[0][0] == date(2026, 9, 23)  # last covered day minus the overlap
    assert wins[-1][1] == today


def test_plan_windows_caps_a_very_long_outage():
    today = date(2026, 11, 2)

    wins = g.plan_windows(date(2025, 1, 1), today)

    assert wins[0][0] == date(2026, 7, 5)


# ----------------------------------------------------------------------- store


@pytest.fixture
def conn(tmp_path):
    c = g.connect(tmp_path / "gfw.duckdb")
    yield c
    c.close()


def _rows(conn, table, cols="*", where=""):
    return conn.execute(f"SELECT {cols} FROM {table} {where} ORDER BY ALL").fetchall()


def test_store_ais_is_idempotent(conn):
    daily = [(date(2026, 10, 20), 50, 400.0), (date(2026, 10, 21), 55, 420.0)]
    win = (date(2026, 10, 20), date(2026, 10, 21))

    g.store_ais(conn, "hormuz", *win, daily, NOW)
    first = _rows(conn, "gfw_ais_daily", "zone, day, vessels, vessel_hours")
    g.store_ais(conn, "hormuz", *win, daily, NOW)

    assert _rows(conn, "gfw_ais_daily", "zone, day, vessels, vessel_hours") == first
    assert len(first) == 2


def test_store_ais_replaces_a_revised_day_and_drops_one_gfw_withdrew(conn):
    win = (date(2026, 10, 20), date(2026, 10, 22))
    g.store_ais(
        conn, "hormuz", *win, [(date(2026, 10, 20), 50, 1.0), (date(2026, 10, 21), 55, 1.0)], NOW
    )

    g.store_ais(conn, "hormuz", *win, [(date(2026, 10, 20), 61, 1.0)], NOW)  # late backfill

    assert _rows(conn, "gfw_ais_daily", "day, vessels") == [(date(2026, 10, 20), 61)]


def test_store_ais_leaves_rows_outside_the_window_and_other_zones_alone(conn):
    g.store_ais(
        conn, "hormuz", date(2026, 10, 1), date(2026, 10, 1), [(date(2026, 10, 1), 40, 1.0)], NOW
    )
    g.store_ais(
        conn, "suez", date(2026, 10, 25), date(2026, 10, 25), [(date(2026, 10, 25), 70, 1.0)], NOW
    )

    g.store_ais(
        conn, "hormuz", date(2026, 10, 25), date(2026, 10, 25), [(date(2026, 10, 25), 45, 1.0)], NOW
    )

    assert _rows(conn, "gfw_ais_daily", "zone, day, vessels") == [
        ("hormuz", date(2026, 10, 1), 40),
        ("hormuz", date(2026, 10, 25), 45),
        ("suez", date(2026, 10, 25), 70),
    ]


def test_store_ais_rolls_back_a_failed_write_and_keeps_the_old_rows(conn):
    win = (date(2026, 10, 20), date(2026, 10, 21))
    g.store_ais(conn, "hormuz", *win, [(date(2026, 10, 20), 50, 1.0)], NOW)

    with pytest.raises(Exception):  # noqa: B017, PT011 - any driver error will do
        g.store_ais(
            conn,
            "hormuz",
            *win,
            [(date(2026, 10, 20), 77, 1.0), (date(2026, 10, 21), "x", 1.0)],
            NOW,
        )

    assert _rows(conn, "gfw_ais_daily", "day, vessels") == [(date(2026, 10, 20), 50)]
    assert _rows(conn, "gfw_fetch_state", "zone, kind, covered_through") == [
        ("hormuz", "ais", date(2026, 10, 21))
    ]


def test_store_passes_is_idempotent_and_replaces_by_start_day(conn):
    passes = g.group_passes(_full_footprint("2026-10-19 14:00"), HORMUZ)
    win = (date(2026, 10, 19), date(2026, 10, 20))

    g.store_passes(conn, "hormuz", *win, passes, NOW)
    g.store_passes(conn, "hormuz", *win, passes, NOW)

    rows = _rows(
        conn,
        "gfw_sar_pass",
        "pass_start, detections, matched, unmatched, full_coverage, orbit_phase",
    )
    assert rows == [(datetime(2026, 10, 19, 14, 0), 4, 1, 3, True, 0)]


def test_store_passes_advances_the_covered_through_date(conn):
    g.store_passes(conn, "hormuz", date(2026, 10, 19), date(2026, 11, 2), [], NOW)

    assert g._covered_through(conn, "hormuz", g.SAR_KIND) == date(2026, 11, 2)
    assert g._covered_through(conn, "hormuz", g.AIS_KIND) is None


# ---------------------------------------------------------------------- client


class _Gateway:
    """A scripted gateway: each POST pops the next response, GET serves last-report."""

    def __init__(self, posts: list, last_report=None):
        self.posts = list(posts)
        self.last_report = last_report
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "GET":
            if self.last_report is None:
                return httpx.Response(404)
            return httpx.Response(200, json=self.last_report)
        item = self.posts.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, int):
            return httpx.Response(item, text="gateway said no")
        return httpx.Response(200, json=item)

    def client(self) -> tuple[g.GfwClient, list[float]]:
        slept: list[float] = []
        http = httpx.Client(transport=httpx.MockTransport(self.handler))
        return g.GfwClient(TOKEN, http=http, sleep=slept.append), slept


AIS_BODY = _body([_ais_row("1", "2026-10-20")])
WIN = (date(2026, 10, 19), date(2026, 10, 25))


def test_client_posts_the_geojson_as_an_object_with_the_bearer_token():
    gw = _Gateway([AIS_BODY])
    client, _ = gw.client()

    assert client.report(HORMUZ, g.AIS_KIND, *WIN) == AIS_BODY

    req = gw.requests[0]
    body = json.loads(req.content)
    assert isinstance(body["geojson"], dict)  # a stringified one is a 422 upstream
    assert body["geojson"]["type"] == "Polygon"
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    assert req.url.params["temporal-resolution"] == "DAILY"
    assert req.url.params["filters[0]"] == "vessel_type in ('cargo')"


def test_client_requests_hourly_bins_for_radar():
    gw = _Gateway([_body([], "public-global-sar-presence:v5.0")])
    client, _ = gw.client()

    client.report(HORMUZ, g.SAR_KIND, *WIN)

    assert gw.requests[0].url.params["temporal-resolution"] == "HOURLY"
    assert gw.requests[0].url.params["datasets[0]"] == g.SAR_DATASET


def test_client_recovers_a_524_through_last_report():
    gw = _Gateway([524], last_report=AIS_BODY)
    client, slept = gw.client()

    assert client.report(HORMUZ, g.AIS_KIND, *WIN) == AIS_BODY

    assert [r.method for r in gw.requests] == ["POST", "GET"]
    assert g.LAST_REPORT_WAIT_S in slept  # gives the server-side job time to finish


def test_client_recovers_a_timeout_through_last_report():
    gw = _Gateway([httpx.ReadTimeout("slow")], last_report=AIS_BODY)
    client, _ = gw.client()

    assert client.report(HORMUZ, g.AIS_KIND, *WIN) == AIS_BODY


def test_client_rejects_a_last_report_from_another_request_and_retries():
    stale = _body([_ais_row("9", "2026-01-05")])  # outside the requested window
    gw = _Gateway([524, AIS_BODY], last_report=stale)
    client, slept = gw.client()

    assert client.report(HORMUZ, g.AIS_KIND, *WIN) == AIS_BODY

    assert [r.method for r in gw.requests] == ["POST", "GET", "POST"]
    assert g.RETRY_BACKOFF_S[0] in slept


def test_client_rejects_a_last_report_of_the_wrong_dataset():
    sar = _body([_sar_row("2026-10-20 14:00", 56, 26)], "public-global-sar-presence:v5.0")
    gw = _Gateway([524, AIS_BODY], last_report=sar)
    client, _ = gw.client()

    assert client.report(HORMUZ, g.AIS_KIND, *WIN) == AIS_BODY


def test_client_retries_a_5xx_with_backoff_then_succeeds():
    gw = _Gateway([503, 502, AIS_BODY])
    client, slept = gw.client()

    assert client.report(HORMUZ, g.AIS_KIND, *WIN) == AIS_BODY

    assert slept[-2:] == list(g.RETRY_BACKOFF_S[:2])


def test_client_gives_up_after_the_backoff_schedule_is_spent():
    gw = _Gateway([500] * (len(g.RETRY_BACKOFF_S) + 1))
    client, _ = gw.client()

    with pytest.raises(g.GfwError, match="gave up"):
        client.report(HORMUZ, g.AIS_KIND, *WIN)

    assert len(gw.requests) == len(g.RETRY_BACKOFF_S) + 1


def test_client_does_not_retry_a_client_error():
    gw = _Gateway([422])
    client, _ = gw.client()

    with pytest.raises(g.GfwError, match="422"):
        client.report(HORMUZ, g.AIS_KIND, *WIN)

    assert len(gw.requests) == 1


def test_client_errors_never_carry_the_token():
    gw = _Gateway([401])
    client, _ = gw.client()

    with pytest.raises(g.GfwError) as exc:
        client.report(HORMUZ, g.AIS_KIND, *WIN)

    assert TOKEN not in str(exc.value)


def test_client_pauses_between_requests_so_reports_stay_serial():
    gw = _Gateway([AIS_BODY, AIS_BODY])
    client, slept = gw.client()

    client.report(HORMUZ, g.AIS_KIND, *WIN)
    assert slept == []
    client.report(HORMUZ, g.AIS_KIND, *WIN)

    assert slept == [g.REQUEST_GAP_S]


# ------------------------------------------------------------------------- run


class _FakeClient:
    """Serves AIS bodies by window start, and fails chosen window starts."""

    def __init__(self, fail_from: date | None = None):
        self.fail_from = fail_from
        self.calls: list[tuple[str, str, date, date]] = []

    def report(self, zone, kind, start, end):
        self.calls.append((zone.key, kind, start, end))
        if self.fail_from and start >= self.fail_from:
            raise g.GfwError("boom")
        if kind == g.AIS_KIND:
            return _body([_ais_row("1", start.isoformat()), _ais_row("2", start.isoformat())])
        return _body([], "public-global-sar-presence:v5.0")


def test_run_commits_the_windows_before_a_failure_and_reports_it(conn):
    zone = g.Zone("suez", "Suez", 32.2, 32.7, 29.8, 31.4, radar=False)
    today = date(2026, 11, 2)
    first_windows = g.plan_windows(None, today)
    fail_from = first_windows[2][0]  # third window onward fails

    failures = g.run(_FakeClient(fail_from), conn, {"suez": zone}, today=today, now=NOW)

    assert len(failures) == 1 and "boom" in failures[0]
    days = [r[0] for r in _rows(conn, "gfw_ais_daily", "day")]
    assert days == [first_windows[0][0], first_windows[1][0]]  # only the two good windows landed
    # The state points at the last good window, so the next run resumes right after it.
    assert g._covered_through(conn, "suez", g.AIS_KIND) == first_windows[1][1]


def test_run_resumes_from_the_last_good_window_after_a_failure(conn):
    zone = g.Zone("suez", "Suez", 32.2, 32.7, 29.8, 31.4, radar=False)
    today = date(2026, 11, 2)
    wins = g.plan_windows(None, today)
    g.run(_FakeClient(wins[2][0]), conn, {"suez": zone}, today=today, now=NOW)

    healthy = _FakeClient()
    assert g.run(healthy, conn, {"suez": zone}, today=today, now=NOW) == []

    starts = [c[2] for c in healthy.calls]
    assert starts[0] == wins[1][1] - timedelta(days=g.REPULL_DAYS - 1)
    assert g._covered_through(conn, "suez", g.AIS_KIND) == today


def test_run_pulls_radar_only_for_radar_zones(conn):
    no_radar = g.Zone("suez", "Suez", 32.2, 32.7, 29.8, 31.4, radar=False)
    client = _FakeClient()

    g.run(client, conn, {"suez": no_radar, "hormuz": HORMUZ}, today=date(2026, 11, 2), now=NOW)

    assert {(z, k) for z, k, _, _ in client.calls} == {
        ("suez", "ais"),
        ("hormuz", "ais"),
        ("hormuz", "sar"),
    }


def test_run_keeps_only_passes_that_start_inside_the_window(conn):
    """The radar fetch starts a day early so an edge pass is whole; the early pass is not stored."""

    class Client:
        def report(self, zone, kind, start, end):
            if kind == g.AIS_KIND:
                return _body([])
            return _body(
                [
                    *_full_footprint(f"{start.isoformat()} 14:00"),  # the extra early day
                    *_full_footprint("2026-10-25 14:00"),
                ],
                "public-global-sar-presence:v5.0",
            )

    g.run(Client(), conn, {"hormuz": HORMUZ}, today=date(2026, 10, 26), now=NOW)

    starts = {r[0].date() for r in _rows(conn, "gfw_sar_pass", "pass_start")}
    assert starts == {date(2026, 10, 25)}


def test_load_zones_reads_the_committed_config():
    zones = g.load_zones()

    assert zones["hormuz"].radar is True
    assert (zones["hormuz"].lon_min, zones["hormuz"].lat_max) == (55.8, 27.0)
    assert {"bab_el_mandeb", "suez"} <= set(zones)
    assert (
        zones["hormuz"].geojson["coordinates"][0][0]
        == zones["hormuz"].geojson["coordinates"][0][-1]
    )


def test_main_without_a_token_exits_2_and_writes_nothing(tmp_path, monkeypatch):
    db = tmp_path / "gfw.duckdb"
    monkeypatch.setenv("GFW_DB", str(db))
    monkeypatch.delenv("GFW_API_TOKEN", raising=False)

    assert g.main([]) == 2
