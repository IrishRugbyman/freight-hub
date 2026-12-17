"""Forecast-ledger writer and scorer for the live ETA (`analytics.eta_ledger`).

The pure functions are tested on frames; the two `run`/`log` wrappers against a temp DuckDB and
an in-memory ledger that mimics the real one's natural key. The Postgres guard itself
(immutability, look-ahead, back-fill) is tested in market-data `tests/test_forecast_ledger.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd
import pytest
from analytics import eta_ledger as EL
from analytics.eta_labels import ETA_SCHEMA

T0 = datetime(2026, 11, 2, 3, 30, 0)  # naive UTC, as the batch job carries it


def _pred(**kw) -> dict:
    row = {
        "mmsi": 111,
        "target_id": "cp:suez",
        "as_of": T0,
        "eta_p50_h": 18.0,
        "eta_low_h": 10.0,
        "eta_high_h": 30.0,
        "eta_naive_h": 12.0,
        "method": "physics",
        "target_type": "chokepoint",
        "route_dist_nm": 300.0,
        "gc_dist_nm": 250.0,
        "ledger_model": "eta-physics",
        "ledger_version": "physics_v1",
    }
    row.update(kw)
    return row


def _frame(*rows) -> pd.DataFrame:
    return pd.DataFrame(list(rows))


class FakeLedger:
    """In-memory ledger with the real natural key (project, target, subject, series, horizon)."""

    def __init__(self):
        self.rows: dict[tuple, dict] = {}
        self.outcomes: list[dict] = []

    def log_forecasts(self, rows):
        n = 0
        for r in rows:
            key = (r["project"], r["target"], r["subject"], r["series_id"], r["horizon"])
            if key not in self.rows:
                self.rows[key] = dict(r, ledger_id=len(self.rows) + 1)
                n += 1
        return n

    def pending(self, project, model=None, **_):
        return pd.DataFrame([r for r in self.rows.values() if r["ledger_id"] not in self.done()])

    def done(self):
        return {o["ledger_id"] for o in self.outcomes}

    def record_outcomes(self, updates):
        self.outcomes.extend(updates)
        return len(updates)


# ---------------------------------------------------------------- lead bucketing / key


@pytest.mark.parametrize(
    ("p50", "bucket"),
    [
        (0.5, "0-6h"),
        (5.99, "0-6h"),
        (6.0, "6-12h"),
        (11.9, "6-12h"),
        (12.0, "12-24h"),
        (24.0, "24-48h"),
        (47.9, "24-48h"),
        (48.0, "48h+"),
        (300.0, "48h+"),
    ],
)
def test_horizon_is_the_scoreboard_lead_bucket_of_the_issued_p50(p50, bucket):
    (row,) = EL.build_ledger_rows(_frame(_pred(eta_p50_h=p50)), {})
    assert row["horizon"] == bucket


def test_row_carries_champion_interval_and_a_strictly_later_observable_time():
    (row,) = EL.build_ledger_rows(
        _frame(
            _pred(method="ml", ledger_model="eta-ml-logratio", ledger_version="2026-11-01T01:30:12")
        ),
        {},
    )
    assert (row["model"], row["model_version"]) == ("eta-ml-logratio", "2026-11-01T01:30:12")
    assert row["issued_at"] == T0.replace(tzinfo=UTC)
    assert row["target_observable_after"] > row["issued_at"]
    p = row["prediction"]
    assert (p["p50_h"], p["low_h"], p["high_h"]) == (18.0, 10.0, 30.0)
    assert p["expires_after_h"] == 42.0  # p50 + max(p50, 24h)
    assert row["subject"] == "111" and row["series_id"] == "first"


def test_model_falls_back_to_the_method_when_the_frame_has_no_ledger_columns():
    r = _pred(method="naive")
    del r["ledger_model"], r["ledger_version"]
    (row,) = EL.build_ledger_rows(_frame(r), {})
    assert row["model"] == "eta-naive" and row["model_version"] == EL.PHYSICS_MODEL_VERSION


def test_unscorable_and_non_finite_rows_are_not_logged():
    rows = _frame(
        _pred(),
        _pred(mmsi=2, target_id="port:nowhere"),
        _pred(mmsi=3, eta_p50_h=float("nan")),
        _pred(mmsi=4, eta_p50_h=0.0),
    )
    out = EL.build_ledger_rows(rows, {}, scorable_targets={"cp:suez"})
    assert [r["subject"] for r in out] == ["111"]


def test_series_id_names_the_previous_arrival_so_a_repeat_visit_is_a_new_call():
    prev = datetime(2026, 10, 30, 8, 15, 0)
    (row,) = EL.build_ledger_rows(_frame(_pred()), {(111, "cp:suez"): prev})
    assert row["series_id"] == "after:2026-10-30T08:15:00Z"


def test_once_per_bucket_dedupe_through_the_ledger_natural_key():
    ledger = FakeLedger()
    day1 = EL.build_ledger_rows(_frame(_pred(eta_p50_h=40.0)), {})
    assert ledger.log_forecasts(day1) == 1
    # re-run, and a later pass inside the same 24-48h bucket: skipped
    assert ledger.log_forecasts(day1) == 0
    again = EL.build_ledger_rows(_frame(_pred(eta_p50_h=30.0, as_of=T0 + timedelta(hours=10))), {})
    assert ledger.log_forecasts(again) == 0
    # the vessel closes to the next bucket: a new call
    nxt = EL.build_ledger_rows(_frame(_pred(eta_p50_h=20.0, as_of=T0 + timedelta(hours=20))), {})
    assert ledger.log_forecasts(nxt) == 1
    # it arrives and later comes back to the same target, same bucket: a new approach
    back = EL.build_ledger_rows(
        _frame(_pred(eta_p50_h=40.0)), {(111, "cp:suez"): datetime(2026, 11, 2, 1, 0, 0)}
    )
    assert ledger.log_forecasts(back) == 1
    assert len(ledger.rows) == 3


# ---------------------------------------------------------------- scoring math


def _pending(row_overrides=None, **pred_kw) -> pd.DataFrame:
    (row,) = EL.build_ledger_rows(_frame(_pred(**pred_kw)), {})
    row = dict(row, ledger_id=7, **(row_overrides or {}))
    return pd.DataFrame([row])


def _arrivals(*ts, mmsi=111, target="cp:suez") -> pd.DataFrame:
    return pd.DataFrame({"mmsi": mmsi, "target_id": target, "arrival_ts": list(ts)})


NOW = T0.replace(tzinfo=UTC) + timedelta(days=30)
LATE = NOW  # AIS data through now


def test_arrival_is_scored_with_abs_signed_error_and_coverage():
    # issued 03:30, predicted +18h (low 10, high 30); arrives +21.5h
    arr = T0 + timedelta(hours=21.5)
    (u,) = EL.score_pending(_pending(), _arrivals(arr), NOW, LATE)
    assert u["ledger_id"] == 7
    assert u["outcome"]["status"] == "arrived" and u["outcome"]["actual_h"] == 21.5
    assert u["score"]["abs_err_h"] == 3.5
    assert u["score"]["signed_err_h"] == -3.5  # predicted too early: negative, scoreboard sign
    assert u["score"]["covered"] is True
    assert u["score"]["actual_lead_bucket"] == "12-24h"


def test_interval_miss_is_not_covered_and_late_prediction_is_positive():
    (u,) = EL.score_pending(_pending(), _arrivals(T0 + timedelta(hours=8)), NOW, LATE)
    assert u["score"]["signed_err_h"] == 10.0 and u["score"]["covered"] is False
    (u,) = EL.score_pending(_pending(), _arrivals(T0 + timedelta(hours=31)), NOW, LATE)
    assert u["score"]["covered"] is False  # above the P90


def test_missing_interval_gives_covered_none_not_false():
    (u,) = EL.score_pending(
        _pending(eta_low_h=float("nan")), _arrivals(T0 + timedelta(hours=20)), NOW, LATE
    )
    assert u["score"]["covered"] is None


def test_arrival_before_the_call_could_be_observed_does_not_score_it():
    before = T0 - timedelta(hours=2)  # the vessel was already there when the call was issued
    inside = T0 + timedelta(minutes=3)  # within the 5 min embargo
    out = EL.score_pending(
        _pending(), _arrivals(before, inside), NOW, data_through=T0.replace(tzinfo=UTC)
    )
    assert out == []  # nothing scored, and not expired: data does not reach the deadline
    # a real later arrival is picked over the earlier ones
    (u,) = EL.score_pending(
        _pending(), _arrivals(before, inside, T0 + timedelta(hours=20)), NOW, LATE
    )
    assert u["outcome"]["actual_h"] == 20.0


def test_other_vessels_and_targets_arrivals_are_ignored():
    arr = pd.concat(
        [
            _arrivals(T0 + timedelta(hours=19), mmsi=999),
            _arrivals(T0 + timedelta(hours=19), target="cp:x"),
        ]
    )
    (u,) = EL.score_pending(_pending(), arr, NOW, LATE)
    assert u["outcome"]["status"] == "no_arrival"


# ---------------------------------------------------------------- expiry


def test_expiry_horizon_is_p50_plus_the_larger_of_p50_and_24h():
    assert EL.expires_after_h(6.0) == 30.0
    assert EL.expires_after_h(18.0) == 42.0
    assert EL.expires_after_h(100.0) == 200.0


def test_no_arrival_by_the_deadline_is_scored_no_arrival_and_never_dropped():
    deadline = T0.replace(tzinfo=UTC) + timedelta(hours=42)
    empty = _arrivals().iloc[0:0]
    # before the deadline: stays pending
    assert EL.score_pending(_pending(), empty, deadline - timedelta(minutes=1), LATE) == []
    # after it, but the AIS store does not reach the deadline (collector outage): stays pending
    assert EL.score_pending(_pending(), empty, NOW, deadline - timedelta(hours=1)) == []
    # data reaches it: expired, with no score
    (u,) = EL.score_pending(_pending(), empty, NOW, LATE)
    assert u["outcome"]["status"] == "no_arrival" and u["outcome"]["reason"] == "none_mined"
    assert u["score"] is None and u["ledger_id"] == 7


def test_arrival_after_the_deadline_is_no_arrival_with_that_reason():
    (u,) = EL.score_pending(_pending(), _arrivals(T0 + timedelta(hours=90)), NOW, LATE)
    assert u["outcome"]["status"] == "no_arrival"
    assert u["outcome"]["reason"] == "arrival_after_deadline"


def test_arrival_exactly_on_the_deadline_still_scores():
    (u,) = EL.score_pending(_pending(), _arrivals(T0 + timedelta(hours=42)), NOW, LATE)
    assert u["outcome"]["status"] == "arrived"


# ---------------------------------------------------------------- DST


def test_dst_fall_back_error_is_physical_hours_not_wall_clock():
    # Europe falls back at 01:00 UTC on 2026-10-25. Issue 22:00 UTC the day before, arrive
    # 04:00 UTC: 6 physical hours, although Berlin wall clocks (00:00 CEST -> 05:00 CET) say 5.
    issued = datetime(2026, 10, 24, 22, 0, 0)
    arr = datetime(2026, 10, 25, 4, 0, 0)
    (u,) = EL.score_pending(
        _pending(as_of=issued, eta_p50_h=5.0, eta_low_h=4.0, eta_high_h=7.0),
        _arrivals(arr),
        NOW,
        LATE,
    )
    assert u["outcome"]["actual_h"] == 6.0
    assert u["score"]["signed_err_h"] == -1.0 and u["score"]["covered"] is True


def test_dst_ambiguous_local_hour_resolves_by_utc_instant():
    berlin = ZoneInfo("Europe/Berlin")
    first = datetime(2026, 10, 25, 2, 30, tzinfo=berlin, fold=0)  # 00:30 UTC (CEST)
    second = datetime(2026, 10, 25, 2, 30, tzinfo=berlin, fold=1)  # 01:30 UTC (CET)
    assert (EL._utc(second) - EL._utc(first)) == timedelta(hours=1)
    assert EL._iso(EL._utc(second)) == "2026-10-25T01:30:00Z"


# ---------------------------------------------------------------- wrappers


@pytest.fixture
def conn(tmp_path):
    c = duckdb.connect(str(tmp_path / "a.duckdb"))
    c.execute(ETA_SCHEMA)
    c.execute("INSERT INTO eta_targets VALUES ('cp:suez', 'chokepoint', 'Suez', 30, 32, 20, true)")
    yield c
    c.close()


def test_log_issued_etas_logs_once_and_reads_the_previous_arrival(conn):
    conn.execute(
        "INSERT INTO eta_arrivals VALUES (111, 'cp:suez', ?, 1.0, 'tanker', true, ?, NULL)",
        [datetime(2026, 10, 30, 8, 15, 0), datetime(2026, 10, 30, 6, 0, 0)],
    )
    ledger = FakeLedger()
    preds = _frame(_pred(), _pred(mmsi=2, target_id="port:unmined"))
    assert EL.log_issued_etas(conn, preds, ledger.log_forecasts) == 1
    assert EL.log_issued_etas(conn, preds, ledger.log_forecasts) == 0  # the re-run
    (row,) = ledger.rows.values()
    assert row["series_id"] == "after:2026-10-30T08:15:00Z"


def test_pg_down_never_breaks_the_batch_job(conn):
    import psycopg2

    def down(rows):
        raise psycopg2.OperationalError("could not connect to server")

    assert EL.log_issued_etas(conn, _frame(_pred()), down) == 0
    # a malformed frame is tolerated as well
    assert EL.log_issued_etas(conn, pd.DataFrame({"x": [1]}), down) == 0

    class Down:
        def pending(self, *a, **k):
            raise psycopg2.OperationalError("could not connect to server")

    out = EL.run_scoring_in_conn(conn, lambda *a, **k: pd.DataFrame(), ledger=Down())
    assert out == {"pending": 0, "scored": 0, "expired": 0}


def test_real_loader_with_an_unreachable_database_is_tolerated(conn, monkeypatch):
    pytest.importorskip("loaders.ledger")
    import loaders.ledger as real

    monkeypatch.setattr(EL, "_loader", lambda: real)
    monkeypatch.setenv("DATABASE_URL", "postgresql://127.0.0.1:1/market_data")
    monkeypatch.setattr(real, "CONNECT_TIMEOUT_S", 2)
    assert (
        EL.log_issued_etas(conn, _frame(_pred(as_of=datetime.now(UTC).replace(tzinfo=None)))) == 0
    )


def test_run_scoring_in_conn_settles_arrivals_and_expires_the_rest(conn):
    ledger = FakeLedger()
    # Logging needs the target to have been observed; a different vessel, long before.
    conn.execute(
        "INSERT INTO eta_arrivals VALUES (99, 'cp:suez', ?, 1.0, 'tanker', true, ?, NULL)",
        [T0 - timedelta(days=60), T0 - timedelta(days=60, hours=5)],
    )
    EL.log_issued_etas(
        conn,
        _frame(_pred(mmsi=1), _pred(mmsi=2), _pred(mmsi=3, as_of=T0 + timedelta(days=29))),
        ledger.log_forecasts,
    )
    conn.execute(
        "INSERT INTO eta_arrivals VALUES (1, 'cp:suez', ?, 1.0, 'tanker', true, ?, NULL)",
        [T0 + timedelta(hours=20), T0 + timedelta(hours=15)],
    )

    def ais(sql, params=None):
        if "pos_ts" in sql:  # vessel 2 fell silent two hours after its ETA was issued
            return pd.DataFrame({"mmsi": [2], "heard_ts": [T0 + timedelta(hours=2)]})
        return pd.DataFrame({"hi": [NOW.replace(tzinfo=None)]})

    out = EL.run_scoring_in_conn(conn, ais, now=NOW, ledger=ledger)
    assert out == {"pending": 3, "scored": 1, "expired": 1}  # vessel 3 is too recent: pending
    by_id = {o["ledger_id"]: o for o in ledger.outcomes}
    assert sorted(o["outcome"]["status"] for o in by_id.values()) == ["arrived", "no_arrival"]
    assert [o["outcome"].get("reason") for o in by_id.values()].count("signal_lost") == 1
    # a second pass sees only what is left
    again = EL.run_scoring_in_conn(conn, ais, now=NOW, ledger=ledger)
    assert again == {"pending": 1, "scored": 0, "expired": 0}


def test_log_issued_etas_skips_a_seeded_target_with_no_observed_arrival(conn):
    conn.execute("INSERT INTO eta_targets VALUES ('port:dark', 'port', 'Dark', 53, 9, 15, false)")
    conn.execute(
        "INSERT INTO eta_arrivals VALUES (111, 'cp:suez', ?, 1.0, 'tanker', true, ?, NULL)",
        [datetime(2026, 10, 30, 8, 15, 0), datetime(2026, 10, 30, 6, 0, 0)],
    )
    ledger = FakeLedger()
    preds = _frame(_pred(), _pred(mmsi=2, target_id="port:dark"))
    assert EL.log_issued_etas(conn, preds, ledger.log_forecasts) == 1
    (row,) = ledger.rows.values()
    assert row["target"] == "cp:suez"


@pytest.mark.parametrize(
    ("heard_h", "reason"),
    [(None, "signal_lost"), (3, "signal_lost"), (500, "none_mined")],
)
def test_expired_call_says_whether_the_vessel_was_still_heard(heard_h, reason):
    last = {} if heard_h is None else {111: T0 + timedelta(hours=heard_h)}
    (u,) = EL.score_pending(_pending(), _arrivals(), NOW, LATE, last)
    assert u["outcome"]["status"] == "no_arrival"
    assert u["outcome"]["reason"] == reason
