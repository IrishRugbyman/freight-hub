"""The /eta page's three endpoints: live ETAs, the live ledger score, the out-of-time result.

The ledger tests build `ledger_counts` / `load_scored` frames by hand and check the figures
against medians worked out on paper; none reaches the live PG ledger (`_ledger` is the seam).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import duckdb
import pandas as pd
import pytest
from app.routers import analytics_eta
from app.schemas import EtaOotResponse
from fastapi.testclient import TestClient

_NOW = datetime.min  # placeholder: _clock sets it for each test

_PRED_SCHEMA = """
CREATE TABLE eta_predictions (
    mmsi BIGINT, target_id VARCHAR, as_of TIMESTAMP,
    eta_p50_h DOUBLE, eta_low_h DOUBLE, eta_high_h DOUBLE, eta_naive_h DOUBLE,
    method VARCHAR, eta_arrival_ts TIMESTAMP,
    route_dist_nm DOUBLE, gc_dist_nm DOUBLE, route_method VARCHAR,
    sog DOUBLE, segment VARCHAR, laden BOOLEAN,
    target_type VARCHAR, target_name VARCHAR, target_lat DOUBLE, target_lon DOUBLE
);
"""


def _pred(mmsi, tid, name, ttype, method, p50, lo, hi, naive, issued_ago_h=0.0):
    as_of = _NOW - timedelta(hours=issued_ago_h)
    return (
        mmsi, tid, as_of, p50, lo, hi, naive, method, as_of + timedelta(hours=p50),
        100.0, 90.0, "searoute", 12.0, "VLCC", True, ttype, name, 0.0, 0.0,
    )  # fmt: skip


def _preds() -> list[tuple]:
    return [
        _pred(1, "cp:hormuz", "Hormuz", "chokepoint", "physics", 8.0, 6.0, 14.0, 9.5),
        _pred(2, "port:rotterdam", "Rotterdam", "port", "ml", 30.0, 20.0, 50.0, 18.0),
        _pred(3, "port:fujairah", "Fujairah", "port", "ml", 3.0, 2.0, 4.0, 2.5),
        # issued 10 h ago with a P50 of 4 h: it has already arrived on the clock, so it is not live
        _pred(
            4, "port:singapore", "Singapore", "port", "physics", 4.0, 3.0, 6.0, 4.0, issued_ago_h=10
        ),
        # issued 5 h ago, P50 20 h: 15 h still to go, band width kept (-4 / +10 around the P50)
        _pred(5, "port:ras_tanura", "Ras Tanura", "port", "physics", 20.0, 16.0, 30.0, 25.0, 5.0),
    ]


@pytest.fixture(autouse=True)
def _clock(monkeypatch) -> None:
    """Read the clock when a test starts: read at import, it lags by the suite's run so far."""
    now = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
    monkeypatch.setitem(globals(), "_NOW", now)


@pytest.fixture(autouse=True)
def _fresh_ledger_cache(monkeypatch) -> None:
    monkeypatch.setattr(analytics_eta, "_ledger_cache", None)


@pytest.fixture
def live_client(tmp_path, monkeypatch) -> TestClient:
    an = duckdb.connect(str(tmp_path / "freight_analytics.duckdb"))
    an.execute(_PRED_SCHEMA)
    an.executemany("INSERT INTO eta_predictions VALUES (" + ",".join("?" * 19) + ")", _preds())
    an.close()
    ais = duckdb.connect(str(tmp_path / "ais_positions.duckdb"))
    ais.execute(
        "CREATE TABLE live_positions (mmsi BIGINT, name VARCHAR, updated_ts TIMESTAMP, "
        "lat DOUBLE, lon DOUBLE)"
    )
    ais.execute("INSERT INTO live_positions VALUES (2, 'EAGLE ROTTERDAM', ?, 0.0, 0.0)", [_NOW])
    ais.execute("CREATE TABLE ais_snapshots (mmsi BIGINT, snapshot_ts TIMESTAMP, pos_ts TIMESTAMP)")
    ais.close()
    monkeypatch.setenv("ANALYTICS_DB", str(tmp_path / "freight_analytics.duckdb"))
    monkeypatch.setenv("AIS_POSITIONS_DB", str(tmp_path / "ais_positions.duckdb"))
    from app.main import app

    return TestClient(app)


# ---------------------------------------------------------------------------
# /api/analytics/eta-live
# ---------------------------------------------------------------------------


def test_eta_live_works_before_the_batch_job_has_added_the_chance(live_client):
    rows = live_client.get("/api/analytics/eta-live").json()["rows"]
    assert rows and all(r["p_arrive"] is None for r in rows)
    assert live_client.get("/api/analytics/eta-live?min_chance=0.1").json()["total"] == 0
    assert live_client.get("/api/analytics/eta?mmsi=1").json()["predictions"][0]["p_arrive"] is None


def test_eta_live_filters_on_the_chance(live_client, tmp_path):
    with duckdb.connect(str(tmp_path / "freight_analytics.duckdb")) as an:
        an.execute("ALTER TABLE eta_predictions ADD COLUMN p_arrive DOUBLE")
        an.execute("UPDATE eta_predictions SET p_arrive = mmsi / 10.0 WHERE mmsi <> 3")
    body = live_client.get("/api/analytics/eta-live?min_chance=0.2").json()
    assert {r["mmsi"]: r["p_arrive"] for r in body["rows"]} == {2: 0.2, 5: 0.5}
    assert body["total"] == 2
    every = live_client.get("/api/analytics/eta-live").json()["rows"]
    assert {r["mmsi"]: r["p_arrive"] for r in every}[3] is None


def _place(tmp_path, mmsi, lat, heard_ago_h=0.0):
    """Put a live ship at (lat, 0); every target in `_preds` is at (0, 0)."""
    with duckdb.connect(str(tmp_path / "ais_positions.duckdb")) as ais:
        ais.execute(
            "INSERT INTO live_positions VALUES (?, 'X', ?, ?, 0.0)",
            [mmsi, _NOW - timedelta(hours=heard_ago_h), lat],
        )


# Ship 3 is due in 3 h and a port's ring is 15 nm: at 20 knots it can come from 75 nm, 1.25 degrees.
@pytest.mark.parametrize(
    ("lat", "heard_ago_h", "shown"),
    [
        (1.2, 0.0, True),
        (1.3, 0.0, False),
        (1.3, 1.0, True),  # not heard for an hour: it may have sailed 20 nm since
        (3.0, 1.0, False),
    ],
)
def test_eta_live_leaves_out_an_arrival_the_ship_cannot_make(
    live_client, tmp_path, lat, heard_ago_h, shown
):
    _place(tmp_path, 3, lat, heard_ago_h)
    body = live_client.get("/api/analytics/eta-live").json()
    assert (3 in {r["mmsi"] for r in body["rows"]}) is shown
    assert body["n_out_of_reach"] == (0 if shown else 1)
    assert body["total"] == len(body["rows"]) == (4 if shown else 3)


def test_eta_live_keeps_ships_whose_position_is_unknown(live_client):
    body = live_client.get("/api/analytics/eta-live").json()
    assert body["n_out_of_reach"] == 0 and body["total"] == 4


def test_eta_live_lists_rows_too_far_out_for_a_time_last(live_client, tmp_path):
    with duckdb.connect(str(tmp_path / "freight_analytics.duckdb")) as an:
        an.execute("UPDATE eta_predictions SET eta_naive_h = 48 WHERE mmsi = 3")
    rows = live_client.get("/api/analytics/eta-live").json()["rows"]
    assert [r["mmsi"] for r in rows] == [1, 5, 2, 3]
    assert rows[-1]["lead_bucket"] == "48h+"


def _twins(tmp_path):
    """Ship 3 guessed for Fujairah and reporting it, 6 nm apart; ship 2 reporting another port."""
    twin = list(_pred(3, "dest:AEFJR", "Fujairah", "destination", "ml", 3.5, 2.0, 6.0, 2.6))
    twin[17] = 0.1
    other = list(_pred(2, "dest:BEANR", "Antwerpen", "destination", "ml", 9.0, 5.0, 14.0, 8.0))
    other[17] = 0.7  # 42 nm from Rotterdam's place in `_preds`
    with duckdb.connect(str(tmp_path / "freight_analytics.duckdb")) as an:
        an.executemany(
            "INSERT INTO eta_predictions VALUES (" + ",".join("?" * 19) + ")", [twin, other]
        )


def test_a_port_both_guessed_and_reported_is_listed_once_as_reported(live_client, tmp_path):
    _twins(tmp_path)
    rows = live_client.get("/api/analytics/eta-live").json()["rows"]
    assert [r["target_id"] for r in rows if r["mmsi"] == 3] == ["dest:AEFJR"]
    assert {r["target_id"] for r in rows if r["mmsi"] == 2} == {"port:rotterdam", "dest:BEANR"}
    panel = live_client.get("/api/analytics/eta?mmsi=3").json()["predictions"]
    assert [p["target_id"] for p in panel] == ["dest:AEFJR"]


def test_the_ports_filter_keeps_a_port_the_crew_reports_too(live_client, tmp_path):
    _twins(tmp_path)
    rows = live_client.get("/api/analytics/eta-live?target_type=port").json()["rows"]
    assert "port:fujairah" in [r["target_id"] for r in rows]


def test_a_strait_at_the_reported_port_is_kept(live_client, tmp_path):
    twin = _pred(1, "dest:X", "Bandar Abbas", "destination", "ml", 8.0, 6.0, 12.0, 9.0)
    with duckdb.connect(str(tmp_path / "freight_analytics.duckdb")) as an:
        an.execute("INSERT INTO eta_predictions VALUES (" + ",".join("?" * 19) + ")", list(twin))
    rows = live_client.get("/api/analytics/eta-live").json()["rows"]
    assert {r["target_id"] for r in rows if r["mmsi"] == 1} == {"cp:hormuz", "dest:X"}


def test_the_check_behind_the_chance_is_served(live_client):
    body = live_client.get("/api/analytics/eta-arrival-prob").json()
    assert set(body["walk_forward"]["by_kind"]) == {"candidate", "passage", "reported_destination"}
    for s in (body["walk_forward"]["all"], *body["walk_forward"]["by_kind"].values()):
        assert sum(b["n"] for b in s["reliability"]) == s["n"]
    assert "weights" not in body


def test_eta_live_sorted_soonest_first_and_drops_arrived(live_client):
    body = live_client.get("/api/analytics/eta-live").json()
    assert [r["mmsi"] for r in body["rows"]] == [3, 1, 5, 2]  # 3 h, 8 h, 15 h, 30 h
    assert body["total"] == 4  # mmsi 4 already reached its P50 on the clock


def test_eta_live_remaining_and_band_follow_the_clock(live_client):
    rows = {r["mmsi"]: r for r in live_client.get("/api/analytics/eta-live").json()["rows"]}
    r5 = rows[5]
    assert r5["remaining_p50_h"] == pytest.approx(15.0, abs=0.1)
    assert r5["remaining_p10_h"] == pytest.approx(11.0, abs=0.1)  # 15 - (20 - 16)
    assert r5["remaining_p90_h"] == pytest.approx(25.0, abs=0.1)  # 15 + (30 - 20)
    assert r5["lead_bucket"] == "12-24h"
    assert rows[3]["lead_bucket"] == "0-6h"


def test_eta_live_reports_serving_model_and_counts(live_client):
    body = live_client.get("/api/analytics/eta-live").json()
    assert body["by_method"] == {"physics": 2, "ml": 2}
    only_ml = live_client.get("/api/analytics/eta-live", params={"method": "ml"}).json()
    assert {r["mmsi"] for r in only_ml["rows"]} == {2, 3}
    assert only_ml["by_method"] == {"ml": 2}


def test_eta_live_filters_limit_and_horizon(live_client):
    ports = live_client.get("/api/analytics/eta-live", params={"target_type": "port"}).json()
    assert {r["target_type"] for r in ports["rows"]} == {"port"}
    limited = live_client.get("/api/analytics/eta-live", params={"limit": 2}).json()
    assert len(limited["rows"]) == 2 and limited["total"] == 4  # total ignores the cap
    near = live_client.get("/api/analytics/eta-live", params={"horizon_h": 10}).json()
    assert [r["mmsi"] for r in near["rows"]] == [3, 1]


def test_eta_live_joins_vessel_name_when_known(live_client):
    rows = {r["mmsi"]: r for r in live_client.get("/api/analytics/eta-live").json()["rows"]}
    assert rows[2]["name"] == "EAGLE ROTTERDAM"
    assert rows[1]["name"] is None


def test_eta_live_empty_when_no_database(empty_client):
    body = empty_client.get("/api/analytics/eta-live").json()
    assert body["total"] == 0 and body["rows"] == [] and body["by_method"] == {}


# ---------------------------------------------------------------------------
# summarise_ledger / /api/analytics/eta-ledger
# ---------------------------------------------------------------------------

_T0 = pd.Timestamp("2026-11-03 03:20:00", tz="UTC")


def _counts(*rows) -> pd.DataFrame:
    return pd.DataFrame(
        rows,
        columns=["model", "horizon", "n_logged", "n_scored", "n_expired", "first_issued_at"],
    )


def _scored_row(i, horizon, model, ttype, abs_err, signed, covered, naive_h=None, actual_h=10.0):
    return {
        "ledger_id": i,
        "model": model,
        "horizon": horizon,
        "prediction": {"target_type": ttype, "naive_h": naive_h},
        "outcome": {"status": "arrived", "actual_h": actual_h},
        "score": {"abs_err_h": abs_err, "signed_err_h": signed, "covered": covered},
    }


def _expired_row(i, horizon, model, ttype):
    return {
        "ledger_id": i,
        "model": model,
        "horizon": horizon,
        "prediction": {"target_type": ttype},
        "outcome": {"status": "no_arrival", "reason": "none_mined"},
        "score": None,
    }


def test_summarise_ledger_empty_ledger_states_nothing_scored():
    out = analytics_eta.summarise_ledger(_counts(), pd.DataFrame())
    assert out.available and out.started_at is None
    assert (out.n_issued, out.n_pending, out.n_arrived, out.n_expired) == (0, 0, 0, 0)
    assert out.overall is None and out.by_lead == [] and out.by_model == []


def test_summarise_ledger_issued_but_unscored_publishes_no_error_figures():
    counts = _counts(("eta-physics", "24-48h", 500, 0, 0, _T0))
    out = analytics_eta.summarise_ledger(counts, pd.DataFrame())
    assert out.n_issued == 500 and out.n_pending == 500 and out.n_arrived == 0
    assert out.started_at.startswith("2026-11-03T03:20")
    assert out.overall is not None and out.overall.published is False
    assert out.overall.med_abs_err_h is None and out.overall.interval_coverage is None
    assert out.by_lead[0].key == "24-48h" and out.by_lead[0].n_issued == 500


def test_summarise_ledger_medians_coverage_and_naive_from_hand_worked_rows():
    n = analytics_eta._LEDGER_MIN_N
    # abs errors 1..n, signed = -abs (always too early); every 4th call outside its band.
    scored = pd.DataFrame(
        [
            _scored_row(
                i, "6-12h", "eta-ml-raw", "port", float(i), -float(i), 0.0 if i % 4 == 0 else 1.0,
                naive_h=10.0 + 2 * i, actual_h=10.0,
            )
            for i in range(1, n + 1)
        ]
    )  # fmt: skip
    counts = _counts(("eta-ml-raw", "6-12h", n + 5, n, 0, _T0))
    out = analytics_eta.summarise_ledger(counts, scored)
    cell = out.overall
    assert cell.published and cell.n_arrived == n
    assert cell.med_abs_err_h == pytest.approx((n // 2 + (n // 2 + 1)) / 2)  # median of 1..30
    assert cell.bias_h == pytest.approx(-cell.med_abs_err_h)
    assert cell.interval_coverage == pytest.approx(1 - (n // 4) / n, abs=1e-3)  # 7 of 30 missed
    # naive |err| = |10 + 2i - 10| = 2i, so its median is twice the model's
    assert cell.naive_med_abs_err_h == pytest.approx(2 * cell.med_abs_err_h)
    assert out.n_pending == 5
    assert [c.key for c in out.by_target_type] == ["port"]
    assert out.by_model[0].key == "eta-ml-raw" and out.by_model[0].n_issued == n + 5


def test_summarise_ledger_below_floor_withholds_but_counts():
    scored = pd.DataFrame(
        [_scored_row(i, "0-6h", "eta-physics", "chokepoint", 1.0, 1.0, 1.0) for i in range(5)]
        + [_expired_row(10, "0-6h", "eta-physics", "chokepoint")]
    )
    counts = _counts(("eta-physics", "0-6h", 20, 6, 1, _T0))
    out = analytics_eta.summarise_ledger(counts, scored)
    assert (out.n_arrived, out.n_expired, out.n_pending) == (5, 1, 14)
    lead = out.by_lead[0]
    assert lead.n_arrived == 5 and lead.n_expired == 1 and lead.published is False
    assert lead.med_abs_err_h is None and lead.bias_h is None


def test_summarise_ledger_orders_lead_buckets_chronologically():
    counts = _counts(
        ("eta-physics", "48h+", 3, 0, 0, _T0),
        ("eta-physics", "0-6h", 3, 0, 0, _T0),
        ("eta-physics", "12-24h", 3, 0, 0, _T0),
    )
    out = analytics_eta.summarise_ledger(counts, pd.DataFrame())
    assert [c.key for c in out.by_lead] == ["0-6h", "12-24h", "48h+"]


class _FakeLedger:
    def __init__(self, counts, scored=None, boom=False):
        self._counts, self._boom = counts, boom
        self._scored = pd.DataFrame() if scored is None else scored
        self.calls = 0

    def _check(self, since, include_ids):
        # Calls since the signal rule, plus the listed earlier ones that met it.
        assert since == analytics_eta._SIGNAL_RULE_FROM
        assert include_ids == [11, 12]

    def ledger_counts(self, project, *, since=None, include_ids=None):
        self.calls += 1
        self._check(since, include_ids)
        if self._boom:
            raise RuntimeError("pg down")
        assert project == "freight"
        return self._counts

    def load_scored(self, project, *, since=None, include_ids=None):
        self._check(since, include_ids)
        return self._scored

    def ledger_counts_by_field(self, project, field, *, since=None, include_ids=None):
        self._check(since, include_ids)
        assert field == "target_type"
        return pd.DataFrame({"value": ["destination", "port"], "n_logged": [7, 5]})


@pytest.fixture
def _heard_list(tmp_path, monkeypatch):
    """A list of two earlier calls that met the signal rule, out of seven issued."""
    f = tmp_path / "heard.json"
    f.write_text(json.dumps({"n_calls": 7, "ledger_ids": [11, 12]}))
    monkeypatch.setattr(analytics_eta, "_STATIC_HEARD", f)


_with_heard_list = pytest.mark.usefixtures("_heard_list")


@_with_heard_list
def test_eta_ledger_endpoint_empty_ledger(empty_client, monkeypatch):
    monkeypatch.setattr(analytics_eta, "_ledger", lambda: _FakeLedger(_counts()))
    body = empty_client.get("/api/analytics/eta-ledger").json()
    assert body["available"] is True and body["started_at"] is None
    assert body["n_issued"] == 0 and body["overall"] is None
    assert body["nominal_coverage"] == 0.8 and body["min_n"] == 30
    assert body["n_excluded"] == 5  # 7 earlier calls, 2 of them heard
    assert body["signal_rule_from"] == "2026-12-12T11:23:00"


def test_eta_ledger_endpoint_without_the_heard_list_shows_nothing(
    empty_client, monkeypatch, tmp_path
):
    # Publishing every call, or only the new ones, would both misstate the record.
    monkeypatch.setattr(analytics_eta, "_STATIC_HEARD", tmp_path / "missing.json")
    monkeypatch.setattr(analytics_eta, "_ledger", lambda: _FakeLedger(_counts()))
    assert empty_client.get("/api/analytics/eta-ledger").json()["available"] is False


def test_committed_heard_list_matches_the_rule_it_was_built_for():
    from analytics import eta_ledger_heard as heard
    from analytics.eta_serving import _HEARD_WITHIN_H

    raw = json.loads(analytics_eta._STATIC_HEARD.read_text())
    assert analytics_eta._SIGNAL_RULE_FROM == heard.SIGNAL_RULE_FROM
    assert datetime.fromisoformat(raw["until"]) == heard.SIGNAL_RULE_FROM
    assert datetime.fromisoformat(raw["from"]) == heard.LEDGER_EPOCH
    assert raw["heard_within_h"] == _HEARD_WITHIN_H
    ids = raw["ledger_ids"]
    assert ids == sorted(set(ids)) and 0 < len(ids) < raw["n_calls"]


@_with_heard_list
def test_eta_ledger_endpoint_unreadable_ledger_is_not_an_error(empty_client, monkeypatch):
    monkeypatch.setattr(analytics_eta, "_ledger", lambda: _FakeLedger(None, boom=True))
    r = empty_client.get("/api/analytics/eta-ledger")
    assert r.status_code == 200 and r.json()["available"] is False


@_with_heard_list
def test_eta_ledger_endpoint_caches_between_requests(empty_client, monkeypatch):
    fake = _FakeLedger(_counts(("eta-physics", "0-6h", 4, 0, 0, _T0)))
    monkeypatch.setattr(analytics_eta, "_ledger", lambda: fake)
    empty_client.get("/api/analytics/eta-ledger")
    empty_client.get("/api/analytics/eta-ledger")
    assert fake.calls == 1


# ---------------------------------------------------------------------------
# /api/analytics/eta-oot
# ---------------------------------------------------------------------------


def test_eta_oot_absent_file_is_unavailable(empty_client, monkeypatch, tmp_path):
    monkeypatch.setattr(analytics_eta, "_STATIC_OOT", tmp_path / "missing.json")
    body = empty_client.get("/api/analytics/eta-oot").json()
    assert body["available"] is False and body["rows"] == [] and body["cutoff"] is None


def test_eta_oot_serves_the_file(empty_client, monkeypatch, tmp_path):
    span = {
        "first_arrival": "2026-06-09T00:00:00",
        "last_arrival": "x",
        "n_samples": 5,
        "n_voyages": 2,
    }
    payload = {
        "kind": "eta_oot", "label": "Dated research result", "run_date": "2026-11-02",
        "run_ts": "2026-11-02T07:00:00", "cutoff": "2026-10-12T00:00:00", "pipeline": "p",
        "train": {**span, "history_first_arrival": "2026-06-09T00:00:00", "model_fit": {"fit": span}},
        "test": {**span, "n_scored": 4, "n_dropped": 1},
        "outage": {
            "start": "2026-08-05T13:00:00", "end": "2026-09-08T22:00:00", "detected_from": "d",
            "lookback_h": 6.0, "lookahead_h": 24.0, "excluded_samples": 10, "excluded_voyages": 2,
            "excluded_before_outage": 6, "excluded_after_outage": 4, "test_after_outage": True,
            "samples_before_exclusion": 100,
        },
        "canal_staging_h": {"cp:suez": 8.0}, "champion_map": {"port|48h+": "raw"},
        "demoted": {}, "publish_floor": {"min_samples": 1000, "min_voyages": 200},
        "bootstrap": {"resamples": 200, "unit": "voyage", "level": 0.95},
        "models": ["naive"],
        "rows": [
            {
                "model": "naive", "lead_basis": "all", "lead_bucket": "all", "target_type": "all",
                "n": 4, "n_voyages": 2, "published": False, "med_abs_err_h": None, "bias_h": None,
                "p90_abs_err_h": None, "interval_coverage": None, "med_ci_lo": None, "med_ci_hi": None,
            }
        ],
        "comparisons": [], "in_sample": {"run_ts": None, "rows": []}, "notes": ["n"],
        "peak_rss_mb": 1, "wall_s": 2,
    }  # fmt: skip
    f = tmp_path / "eta_oot.json"
    f.write_text(json.dumps(payload))
    monkeypatch.setattr(analytics_eta, "_STATIC_OOT", f)
    body = empty_client.get("/api/analytics/eta-oot").json()
    assert body["available"] is True and body["cutoff"] == "2026-10-12T00:00:00"
    assert body["rows"][0]["published"] is False and body["outage"]["excluded_samples"] == 10


def test_committed_eta_oot_json_validates_against_the_schema():
    path = analytics_eta._STATIC_OOT
    if not path.exists():
        pytest.skip("eta_oot.json has not been generated")
    raw = json.loads(path.read_text())
    for k in ("kind", "peak_rss_mb", "wall_s"):
        raw.pop(k, None)
    out = EtaOotResponse(available=True, **raw)
    assert out.outage.test_after_outage is True
    assert out.test.first_arrival > out.outage.end  # the test period is wholly after the outage
    # every unpublished row withholds its figures
    assert all(r.med_abs_err_h is None for r in out.rows if not r.published)


def test_target_observed_true_false_and_not_assessed():
    from app import runner_eta

    assert runner_eta.target_observed("port:a", "port", {"port:a"}) is True
    assert runner_eta.target_observed("port:dark", "port", {"port:a"}) is False
    assert runner_eta.target_observed("port:a", "destination", {"port:a"}) is None
    assert runner_eta.target_observed("port:a", "port", None) is None


def test_eta_live_flags_targets_with_no_observed_arrival(live_client, tmp_path):
    rows = live_client.get("/api/analytics/eta-live").json()["rows"]
    assert all(r["target_observed"] is None for r in rows)  # no arrivals table: not assessed
    mined = next(r["target_id"] for r in rows if r["target_type"] != "destination")
    an = duckdb.connect(str(tmp_path / "freight_analytics.duckdb"))
    an.execute("CREATE TABLE eta_arrivals (target_id VARCHAR)")
    an.execute("INSERT INTO eta_arrivals VALUES (?)", [mined])
    an.close()
    rows = live_client.get("/api/analytics/eta-live").json()["rows"]
    for r in rows:
        want = None if r["target_type"] == "destination" else r["target_id"] == mined
        assert r["target_observed"] is want


def test_summarise_ledger_keeps_call_kinds_apart_and_reports_arrival_rate():
    scored = pd.DataFrame(
        [
            _scored_row(1, "6-12h", "eta-physics", "destination", 2.0, 2.0, True),
            _expired_row(2, "6-12h", "eta-physics", "destination"),
            _expired_row(3, "6-12h", "eta-physics", "port"),
            _expired_row(4, "6-12h", "eta-physics", "port"),
        ]
    )
    counts = _counts(("eta-physics", "6-12h", 12, 4, 3, _T0))
    types = pd.DataFrame({"value": ["destination", "port"], "n_logged": [7, 5]})
    out = analytics_eta.summarise_ledger(counts, scored, types)
    cells = {c.key: c for c in out.by_call_kind}
    assert [c.key for c in out.by_call_kind] == ["reported_destination", "candidate"]
    assert (cells["reported_destination"].n_issued, cells["candidate"].n_issued) == (7, 5)
    assert cells["reported_destination"].arrival_rate == pytest.approx(0.5)
    assert cells["candidate"].arrival_rate == pytest.approx(0.0)


def test_target_observed_judges_reported_destinations_by_their_own_set():
    from app import runner_eta

    assert runner_eta.target_observed("dest:NLRTM", "destination", {"x"}, {"dest:NLRTM"}) is True
    assert runner_eta.target_observed("dest:USNFK", "destination", {"x"}, {"dest:NLRTM"}) is False


def test_target_observed_unassessed_destinations_stay_none():
    from app import runner_eta

    assert runner_eta.target_observed("dest:NLRTM", "destination", {"x"}, None) is None
