"""The short-lead model: what it is fed, how its ranges are widened, and what it may change."""

from __future__ import annotations

from datetime import datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
import pytest
from analytics import eta_recent as r

NOW = datetime(2026, 10, 25, 4, 20)
H0 = datetime(2026, 10, 25, 3)  # the last clock hour before the one the ETA is made in


def _obs(**kw) -> pd.DataFrame:
    """One ship due north of a target at (0, 0): 120 nm away, making 12 kn."""
    row = {
        "obs_id": 7,
        "mmsi": 1,
        "t": NOW,
        "target_lat": 0.0,
        "target_lon": 0.0,
        "gc": 120.0,
        "naive": 10.0,
        "target_type": "port",
    }
    return pd.DataFrame([row | kw])


def _track(hours_ago: int, lat: float, sog: float = 12.0, **kw) -> dict:
    h = H0 - timedelta(hours=hours_ago)
    return {
        "mmsi": 1,
        "h": h,
        "lat": lat,
        "lon": 0.0,
        "sog": sog,
        "ts": h + timedelta(minutes=50),
        "draught": 9.0,
        "length_m": 180.0,
        "segment": "Handysize",
        "destination": "NLRTM",
    } | kw


def test_closing_speed_counts_the_miles_gained_on_the_target():
    # 1 degree of latitude is 60.04 nm: 2.6 degrees away then, 120 nm now, over 3 hours.
    got = r._behaviour(_obs(), pd.DataFrame([_track(2, 2.6), _track(0, 2.1)])).iloc[0]
    assert got.closing_3h_kn == pytest.approx((2.6 * 60.04 - 120) / 3, abs=0.05)
    assert np.isnan(got.closing_6h_kn)


def test_nothing_from_the_hour_of_the_eta_or_later_is_read():
    seen = [_track(0, 2.1)]
    later = [_track(-1, 0.1, sog=0.0, destination="AFTER"), _track(-5, 0.0, sog=0.0)]
    a = r._behaviour(_obs(), pd.DataFrame(seen)).iloc[0]
    b = r._behaviour(_obs(), pd.DataFrame(seen + later)).iloc[0]
    pd.testing.assert_series_equal(a, b)


def test_a_recent_stop_is_dated_from_the_eta():
    got = r._behaviour(_obs(), pd.DataFrame([_track(5, 2.5, sog=0.2), _track(0, 2.1)])).iloc[0]
    assert (got.stopped_hours, got.heard_hours) == (1, 2)
    assert got.since_stop_h == pytest.approx(5.5)  # last seen stopped at 22:50, ETA at 04:20


def test_speeds_are_relative_and_the_crews_port_is_a_distance():
    rows = _obs().merge(r._behaviour(_obs(), pd.DataFrame([_track(0, 2.1, sog=6.0)])), on="obs_id")
    f = r._features(rows, {"NLRTM": (1.0, 0.0)}).iloc[0]
    assert f.mean_24h == pytest.approx(0.5)
    assert f.crew_port_nm == pytest.approx(60.04, abs=0.1)
    assert f.bearing == pytest.approx(180.0)
    assert np.isnan(r._features(rows, {"NLRTM": None}).iloc[0].crew_port_nm)


def test_widening_makes_a_range_hold_its_share_on_the_calibration_data():
    y = np.random.default_rng(0).normal(size=999)
    low, high = np.full(999, -0.5), np.full(999, 0.5)
    w = r.widening(y, low, high)
    assert w > 0
    assert np.mean((y >= low - w) & (y <= high + w)) == pytest.approx(0.8, abs=0.002)


def test_widening_narrows_a_range_that_holds_too_much():
    y = np.linspace(-1, 1, 1001)
    w = r.widening(y, np.full(1001, -5.0), np.full(1001, 5.0))
    assert w == pytest.approx(-4.2, abs=0.01)


# ---------------------------------------------------------------------------
# Approaches to the port the crew reports
# ---------------------------------------------------------------------------

T0 = datetime(2026, 10, 20)


def _voyage(speeds_and_nm, start=T0, **kw) -> list[dict]:
    """One hourly position per (speed, nm north of the port at (0, 0))."""
    out = []
    for i, (sog, nm) in enumerate(speeds_and_nm):
        h = start + timedelta(hours=i)
        row = _track(0, nm / 60.04, sog=sog) | {"h": h, "ts": h + timedelta(minutes=30)}
        out.append(row | kw)
    return out


def _sail(nm: float) -> list[tuple[float, float]]:
    """In at 12 kn from ``nm`` away, up to the last position 12 nm or more from the port."""
    return [(12.0, d) for d in np.arange(nm, 11.9, -12.0)]


@pytest.fixture
def reported(monkeypatch):
    """`reported_rows` over a list of positions, with NLRTM at (0, 0)."""
    monkeypatch.setattr(r, "_port_of", lambda text, *_: (0.0, 0.0) if text == "NLRTM" else None)

    def run(rows):
        d = pd.DataFrame(rows)

        def ais_query(_sql, params):
            return d[(d["ts"] >= params[0]) & (d["ts"] < params[1])]

        return r.reported_rows(ais_query, T0 + timedelta(days=10))

    return run


def test_reported_arrival_is_the_first_stop_and_a_later_shift_to_berth_is_not_one(reported):
    # Moving at 09:30 and at anchor 8 nm off at 10:30, so there since 10:00. It stays 6 h, then to the berth and still there for 6 h.
    track = _sail(120) + [(0.1, 8.0)] * 6 + [(5.0, 4.0)] + [(0.0, 0.5)] * 6
    got = reported(_voyage(track))
    assert set(got["arrival_ts"]) == {pd.Timestamp(T0 + timedelta(hours=10))}
    first = got.sort_values("t").iloc[0]
    assert first.actual == pytest.approx(
        (pd.Timestamp(got.arrival_ts[0]) - first.t) / pd.Timedelta("1h")
    )
    assert (first.naive, first.gc) == (pytest.approx(first.gc / 12), pytest.approx(120, abs=60))


def test_reported_port_passed_without_a_long_enough_stop_is_no_arrival(reported):
    past = [(12.0, -d) for d in np.arange(12, 100, 12.0)]
    assert reported(_voyage(_sail(120) + past)).empty
    assert reported(_voyage(_sail(120) + [(0.1, 8.0)] * 2 + past)).empty


def test_reported_port_reached_twice_gives_each_approach_its_own_arrival(reported):
    leg = _sail(120) + [(0.1, 2.0)] * 5
    away = _voyage([(12.0, 200.0)] * 30, start=T0 + timedelta(hours=15))
    got = reported(_voyage(leg) + away + _voyage(leg, start=T0 + timedelta(hours=60)))
    near = got[got["gc"] < 125]
    assert near["arrival_ts"].nunique() == 2
    assert near["actual"].max() < 12


def test_reported_port_counts_only_while_the_crew_names_it(reported):
    named = reported(_voyage(_sail(120) + [(0.1, 2.0)] * 6))
    other = _voyage(_sail(120), destination="ELSEWHERE")
    then = _voyage([(0.1, 2.0)] * 8, start=T0 + timedelta(hours=10))
    assert len(named) > 0
    assert reported(other + then).empty


# ---------------------------------------------------------------------------
# Fit, save, load, predict
# ---------------------------------------------------------------------------


def _rows(n: int, seed: int = 0) -> pd.DataFrame:
    """Approaches where ports take 1.5 times distance / speed and straits exactly that."""
    rng = np.random.default_rng(seed)
    naive = rng.uniform(1, 40, n)
    kind = np.where(np.arange(n) % 2 == 0, "port", "chokepoint")
    ratio = np.where(kind == "port", 1.5, 1.0) * np.exp(rng.normal(0, 0.05, n))
    return pd.DataFrame(
        {
            "obs_id": np.arange(n),
            "mmsi": np.arange(n),
            "target_id": "t",
            "target_type": kind,
            "arrival_ts": [NOW + timedelta(minutes=i) for i in range(n)],
            "t": NOW,
            "actual": naive * ratio,
            "naive": naive,
            "gc": naive * 12,
            "target_lat": 0.0,
            "target_lon": 0.0,
            "lat": naive / 5,
            "lon": 0.0,
            "destination": "NLRTM",
            "draught": 9.0,
            "length_m": 180.0,
            "segment": "Handysize",
            "heard_hours": 24,
            "mean_24h_kn": 12.0,
            "max_24h_kn": 12.5,
            "mean_6h_kn": 12.0,
            "sd_6h": 0.1,
            "since_stop_h": np.nan,
            "stopped_hours": 0,
            "closing_3h_kn": 12.0,
            "closing_6h_kn": 12.0,
            "closing_12h_kn": 12.0,
        }
    )


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(r, "ROUNDS", 60)
    monkeypatch.setattr(r, "MIN_ROWS", 200)
    monkeypatch.setattr(r, "MID_SEEDS", (0, 1))


@pytest.fixture
def model_file(small, tmp_path):
    path = tmp_path / "models" / "eta_recent.json"
    r.save(r.fit(_rows(1200), NOW), path)
    return path


def test_it_learns_that_ports_take_longer_and_leaves_strait_times_alone(model_file):
    model = r.load(NOW, model_file)
    rows = _rows(200, seed=1)
    got = r.predict(model, rows)
    port = (rows["target_type"] == "port").to_numpy()
    assert (got["p50"] / rows["naive"])[port].median() == pytest.approx(1.5, abs=0.05)
    assert got["p50"][~port].isna().all()
    held = (rows["actual"] >= got["low"]) & (rows["actual"] <= got["high"])
    assert held.mean() == pytest.approx(0.8, abs=0.1)
    # A strait's range contains the time shown, which is distance / speed.
    assert (got["low"] <= rows["naive"] + 1e-9)[~port].all()
    assert (got["high"] >= rows["naive"] - 1e-9)[~port].all()


def test_too_little_history_writes_no_model(small):
    with pytest.raises(ValueError, match="too few rows"):
        r.fit(_rows(150), NOW)


def test_a_model_that_loses_to_distance_over_speed_is_not_good_enough():
    def scored(med_h):
        return {"kinds": {"port": {"report": {"med_h": med_h, "naive_med_h": 2.0}}}}

    assert r.good_enough(scored(1.9))
    assert not r.good_enough(scored(2.0))


def test_an_old_model_is_not_used(model_file):
    assert r.load(NOW + r.MAX_AGE, model_file) is not None
    assert r.load(NOW + r.MAX_AGE + timedelta(minutes=1), model_file) is None
    assert r.load(NOW, model_file.with_name("absent.json")) is None


# ---------------------------------------------------------------------------
# Serving
# ---------------------------------------------------------------------------


def _pred(mmsi=1, target_type="port", naive=10.0, **kw) -> dict:
    return {
        "mmsi": mmsi,
        "target_type": target_type,
        "as_of": NOW,
        "eta_p50_h": 11.0,
        "eta_low_h": 5.0,
        "eta_high_h": 60.0,
        "eta_naive_h": naive,
        "eta_arrival_ts": NOW + timedelta(hours=11),
        "method": "physics",
        "target_lat": 0.0,
        "target_lon": 0.0,
        "gc_dist_nm": 120.0,
        "route_dist_nm": 120.0,
    } | kw


def _ais(tracks: list[dict]):
    """An `ais_query` over a small `ais_snapshots`, so the track SQL itself is run."""
    snap = pd.DataFrame(tracks).rename(columns={"ts": "pos_ts"})
    snap["snapshot_ts"] = snap["pos_ts"] + timedelta(minutes=5)

    def query(sql, params):
        with duckdb.connect() as con:
            con.register("ais_snapshots", snap)
            return con.execute(sql, params).df()

    return query


def test_estimates_cover_near_rows_of_ships_that_were_heard(model_file):
    preds = pd.DataFrame(
        [
            _pred(1),
            _pred(1, "chokepoint"),
            _pred(1, naive=r.VAGUE_FROM_H),  # too far out for a time
            _pred(2),  # not heard
            _pred(1, naive=np.nan),
        ],
        index=[10, 11, 12, 13, 14],
    )
    ais = _ais([_track(k, 2.1 + 0.2 * k) for k in range(12)])
    est = r.estimate(preds, ais, NOW, r.load(NOW, model_file))
    assert est.index.tolist() == [10, 11, 12, 13, 14]
    assert est["p50"].notna().tolist() == [True, False, False, False, False]
    assert est["low"].notna().tolist() == [True, True, False, False, False]
    assert est.loc[10, "p50"] == pytest.approx(15.0, rel=0.1)


def test_without_a_model_nothing_changes(monkeypatch, tmp_path):
    monkeypatch.setattr(r, "MODEL_FILE", tmp_path / "absent.json")
    monkeypatch.setattr(r, "load", lambda now: None)
    preds = pd.DataFrame([_pred()])
    est = r.estimate(preds, _ais([_track(0, 2.1)]), NOW)
    pd.testing.assert_frame_equal(r.apply(preds, est), preds)


@pytest.mark.parametrize("unit", ["s", "us", "ns"])
def test_apply_takes_a_time_that_is_no_whole_second_in_any_clock_unit(unit):
    preds = pd.DataFrame([_pred()])
    for c in ("as_of", "eta_arrival_ts"):
        preds[c] = preds[c].astype(f"datetime64[{unit}]")
    est = pd.DataFrame({"p50": [1 / 7], "low": [0.1], "high": [0.3]})
    got = r.apply(preds, est)
    assert got["eta_arrival_ts"].dtype == preds["eta_arrival_ts"].dtype
    assert abs(got["eta_arrival_ts"].iloc[0] - (NOW + timedelta(hours=1 / 7))) <= timedelta(
        seconds=1
    )


def test_apply_moves_the_arrival_with_the_time_and_keeps_a_straits_time():
    preds = pd.DataFrame([_pred(), _pred(target_type="chokepoint", method="naive")])
    est = pd.DataFrame({"p50": [15.0, np.nan], "low": [12.0, 8.0], "high": [20.0, 14.0]})
    port, strait = (x for _, x in r.apply(preds, est).iterrows())
    assert (port.eta_p50_h, port.method, port.eta_arrival_ts) == (
        15.0,
        "ml",
        NOW + timedelta(hours=15),
    )
    assert (strait.eta_p50_h, strait.method) == (11.0, "naive")
    assert (strait.eta_low_h, strait.eta_high_h) == (8.0, 14.0)
    assert preds.loc[0, "eta_p50_h"] == 11.0  # the frame that goes to the ledger is untouched
