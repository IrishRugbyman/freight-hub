"""The slow serving inputs kept from the nightly pass, and what an hourly refresh must not do."""

from __future__ import annotations

from datetime import datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
import pytest
from analytics import eta_arrival_prob, eta_inputs, eta_serving
from analytics.eta_physics import IntervalModel

_NOW = datetime(2026, 12, 30, 3, 20)


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    yield c
    c.close()


def _kept(conn, value, now, reuse):
    """`kept` with a compute that returns ``value``; returns (result, whether it computed)."""
    calls = []
    out = eta_inputs.kept(conn, "x", now, lambda: calls.append(1) or value, reuse)
    return out, bool(calls)


def test_kept_hourly_pass_reuses_the_nightly_value(conn):
    assert _kept(conn, {"a": 0.1}, _NOW, reuse=False) == ({"a": 0.1}, True)
    assert _kept(conn, {"a": 9}, _NOW + timedelta(hours=23), reuse=True) == ({"a": 0.1}, False)


def test_kept_nightly_pass_always_recomputes(conn):
    _kept(conn, {"a": 1}, _NOW, reuse=False)
    assert _kept(conn, {"a": 2}, _NOW + timedelta(hours=24), reuse=False) == ({"a": 2}, True)
    assert _kept(conn, {"a": 3}, _NOW + timedelta(hours=25), reuse=True) == ({"a": 2}, False)


def test_kept_hourly_pass_computes_when_nothing_usable_is_stored(conn):
    assert _kept(conn, {"a": 1}, _NOW, reuse=True)[1]  # first pass after a deploy
    assert _kept(conn, {"a": 2}, _NOW + timedelta(hours=37), reuse=True) == ({"a": 2}, True)


def test_interval_survives_storage_exactly():
    rng = np.random.default_rng(3)
    n = 400
    samples = pd.DataFrame(
        {
            "remaining_h": rng.uniform(1, 40, n),
            "sog": rng.uniform(5, 15, n),
            "sog_trail6h": np.nan,
            "segment": "VLCC",
            "laden": True,
            "route_dist_nm": rng.uniform(20, 600, n),
            "gc_dist_nm": rng.uniform(20, 500, n),
            "is_canal": False,
            "target_id": "port:x",
        }
    )
    fitted = IntervalModel().fit(samples)
    conn = duckdb.connect(":memory:")
    for reuse in (False, True):
        d = eta_inputs.kept(conn, "interval", _NOW, fitted.to_dict, reuse)
        back = IntervalModel.from_dict(d)
        assert back.fitted
        assert [back.offsets(h) for h in (3, 9, 20, 30, 90)] == [
            fitted.offsets(h) for h in (3, 9, 20, 30, 90)
        ]
    assert fitted.offsets(3) != fitted.offsets(30)  # else the test could not see a mix-up


def test_counts_before_ignores_other_ships_and_counts_strictly_earlier():
    at = [datetime(2026, 12, d) for d in (1, 2, 3, 2)]
    arrivals = pd.DataFrame(
        {"mmsi": [1, 1, 1, 2], "target_id": ["a", "a", "b", "a"], "arrival_ts": pd.to_datetime(at)}
    )
    before = np.array(["2026-12-03", "2026-12-02", "2026-12-09", "2026-12-09"], dtype="M8[us]")
    pairs = zip([1, 1, 1, 7], ["a", "a", "b", "a"], strict=True)
    got = eta_arrival_prob._counts_before(arrivals, ["mmsi", "target_id"], pairs, before)
    assert got.tolist() == [2.0, 1.0, 1.0, 0.0]


@pytest.mark.parametrize(("refresh", "logged"), [(False, 1), (True, 0)])
def test_run_in_conn_logs_calls_at_night_only(conn, monkeypatch, refresh, logged):
    calls = []
    empty = pd.DataFrame(columns=eta_serving._FRAME_COLS)
    monkeypatch.setattr(eta_serving, "build_predictions", lambda *a, **k: empty)
    monkeypatch.setattr(eta_serving, "log_issued_etas", lambda c, p: calls.append(p))
    eta_serving.run_in_conn(conn, lambda *a: pd.DataFrame(), now=_NOW, refresh=refresh)
    assert len(calls) == logged
