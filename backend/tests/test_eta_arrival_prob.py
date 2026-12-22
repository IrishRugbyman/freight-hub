"""The chance of arrival beside each ETA: its features, its fit, and how it is checked."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
import pytest
from analytics import eta_arrival_prob as ap
from analytics import eta_ledger

T0 = datetime(2026, 12, 1, 4, 0)
ROTTERDAM, ANTWERP = (51.95, 4.05), (51.30, 4.30)


def _call(mmsi=1, target="port:rotterdam", at=ROTTERDAM, issued=T0, **kw) -> dict:
    return {
        "mmsi": mmsi,
        "issued_at": issued,
        "target_id": target,
        "kind": "candidate",
        "naive_h": 5.0,
        "route_dist_nm": 66.0,
        "gc_dist_nm": 60.0,
        "target_lat": at[0],
        "target_lon": at[1],
    } | kw


def _ais(fixes: list[tuple]):
    """An AIS store holding (mmsi, snapshot_ts, lat, lon, destination) fixes."""
    mem = duckdb.connect(":memory:")
    mem.execute(
        "CREATE TABLE ais_snapshots "
        "(mmsi BIGINT, snapshot_ts TIMESTAMP, lat DOUBLE, lon DOUBLE, destination VARCHAR)"
    )
    if fixes:
        mem.executemany("INSERT INTO ais_snapshots VALUES (?,?,?,?,?)", fixes)
    return lambda sql, params=None: mem.execute(sql, params or []).df()


def _arrivals(*rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["mmsi", "target_id", "arrival_ts"]).astype(
        {"mmsi": "int64", "arrival_ts": "datetime64[us]"}
    )


# -- features ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("to", "expected"), [((1.0, 0.0), 0.0), ((0.0, 1.0), 90.0), ((-1.0, 0.0), 180.0)]
)
def test_bearing_on_the_compass_points(to, expected):
    assert ap._bearing(0.0, 0.0, *to) == pytest.approx(expected)


def test_the_crews_port_is_compared_with_the_target():
    n = 4
    got = ap.reported_relation(
        ["ROTTERDAM", "ROTTERDAM", "", None],
        [52.5] * n,
        [3.0] * n,
        [ROTTERDAM[0], 1.25, *[ROTTERDAM[0]] * 2],
        [ROTTERDAM[1], 103.8, *[ROTTERDAM[1]] * 2],
    )
    assert got == ["match", "elsewhere", "none", "none"]


def test_only_arrivals_already_mined_at_issue_count_as_history():
    arr = _arrivals(
        (1, "port:rotterdam", T0 - timedelta(days=40)),
        (1, "port:rotterdam", T0 - timedelta(days=2)),
        (2, "port:rotterdam", T0 - timedelta(days=1)),
        (1, "port:antwerp", T0 - timedelta(days=3)),
        (1, "port:rotterdam", T0 - timedelta(hours=1)),  # too fresh to have been mined
        (1, "port:rotterdam", T0 + timedelta(hours=5)),  # the outcome itself
    )
    f = ap.features(pd.DataFrame([_call()]), arr, _ais([])).iloc[0]
    assert (f.visits_here, f.visits_all, f.target_30d) == (2, 3, 2)


def test_course_comes_from_the_track_before_issue_and_not_after():
    fixes = [
        (1, T0 - timedelta(hours=2), 51.95, 3.0, "ROTTERDAM"),
        (1, T0, 51.95, 3.5, "ROTTERDAM"),  # due east, towards the target
        (1, T0 + timedelta(hours=1), 50.0, 3.5, "ANTWERP"),  # unknown at issue
    ]
    f = ap.features(pd.DataFrame([_call()]), _arrivals(), _ais(fixes)).iloc[0]
    assert f.off_course == pytest.approx(0.0, abs=1.0)
    assert f.relation == "match"


def test_a_ship_that_has_not_moved_has_no_course():
    fixes = [(1, T0 - timedelta(hours=h), 51.95, 3.0, None) for h in (2, 0)]
    f = ap.features(pd.DataFrame([_call()]), _arrivals(), _ais(fixes)).iloc[0]
    assert math.isnan(f.off_course)


def test_features_keep_the_order_of_the_calls():
    calls = pd.DataFrame(
        [
            _call(mmsi=9, target="b", issued=T0 + timedelta(days=1)),
            _call(mmsi=1, target="a"),
            _call(mmsi=9, target="a"),
        ],
        index=[7, 3, 5],
    )
    fixes = [(m, T0, 50.0, 2.0, None) for m in (1, 9)]
    assert list(ap.features(calls, _arrivals(), _ais(fixes))["target_id"]) == ["b", "a", "a"]


# -- the fit ----------------------------------------------------------------


def test_ridge_logit_recovers_the_odds_of_a_two_group_table():
    # 10 of 40 against 30 of 40: the log odds and their difference are known in closed form.
    x = np.repeat([0.0, 1.0], 40)[:, None]
    y = np.r_[np.repeat([1, 0], [10, 30]), np.repeat([1, 0], [30, 10])]
    w = ap.ridge_logit(x, y, penalty=0.0)
    assert w == pytest.approx([math.log(1 / 3), math.log(9)], abs=1e-6)


def test_a_heavy_penalty_leaves_only_the_overall_rate():
    x = np.repeat([0.0, 1.0], 40)[:, None] - 0.5
    y = np.r_[np.repeat([1, 0], [5, 35]), np.repeat([1, 0], [15, 25])]
    w = ap.ridge_logit(x, y, penalty=1e9)
    assert w == pytest.approx([math.log(0.25 / 0.75), 0.0], abs=1e-4)


def _toy(n=400, seed=3) -> tuple[pd.DataFrame, np.ndarray]:
    """Guessed ports reached 60% of the time when the crew agrees and 5% when it does not."""
    rng = np.random.default_rng(seed)
    match = rng.random(n) < 0.5
    f = pd.DataFrame(
        {
            "kind": "candidate",
            "target_id": rng.choice(["a", "b"], n),
            "relation": np.where(match, "match", "elsewhere"),
            "naive_h": rng.uniform(1, 40, n),
            "detour": 1.2,
            "off_course": rng.uniform(0, 75, n),
            "visits_here": 0.0,
            "visits_all": 1.0,
            "target_30d": 10.0,
        }
    )
    return f, (rng.random(n) < np.where(match, 0.6, 0.05)).astype(int)


def test_the_crews_agreement_moves_the_chance():
    f, y = _toy()
    p = ap.predict(ap.fit(f, y, np.arange(len(f))), f)
    match = (f["relation"] == "match").to_numpy()
    assert p[match].mean() == pytest.approx(y[match].mean(), abs=0.03)
    assert p[~match].mean() == pytest.approx(y[~match].mean(), abs=0.03)


def test_a_target_never_seen_takes_the_rate_of_its_kind():
    f, y = _toy()
    m = ap.fit(f, y, np.arange(len(f)))
    m["target_rate"]["candidate"] = {"a": m["kind_rate"]["candidate"], "b": 0.9}
    one = f.iloc[[0, 0, 0]].assign(target_id=["new", "a", "b"])
    new, same_rate, high_rate = ap.predict(m, one)
    assert new == pytest.approx(same_rate)
    assert new != pytest.approx(high_rate)


def test_a_ship_does_not_feed_the_target_rate_it_is_trained_on():
    f, y = _toy(n=60)
    vessel = np.arange(60) // 2  # two calls per ship
    rate = pd.Series({"candidate": 0.3})
    before = ap._rates_from_other_ships(f, pd.Series(y, dtype=float), vessel, rate)
    y2 = y.copy()
    y2[:2] = 1 - y2[:2]
    after = ap._rates_from_other_ships(f, pd.Series(y2, dtype=float), vessel, rate)
    assert after[:2] == pytest.approx(before[:2])
    others = np.flatnonzero((f["target_id"] == f["target_id"][0]) & (vessel % ap.FOLDS != 0))
    assert not np.allclose(after[others], before[others])


# -- settled calls and the walk-forward --------------------------------------


def _row(issued, status, after_h=30.0, target="a") -> dict:
    return {
        "issued_at": pd.Timestamp(issued, tz="UTC"),
        "subject": "1",
        "target": target,
        "prediction": {"p50_h": 6.0, "naive_h": 5.0, "expires_after_h": after_h},
        "outcome": {"status": status},
    }


def test_an_early_arrival_waits_for_its_deadline_like_a_miss_would():
    rows = pd.DataFrame(
        [
            _row(T0, "arrived"),
            _row(T0, "no_arrival"),
            _row(T0 + timedelta(days=2), "arrived"),  # deadline not reached yet
            _row(T0, "arrived", target="no-coordinates"),
        ]
    )
    got = ap.settled_calls(rows, {"a": (0.0, 0.0)}, T0.replace(tzinfo=UTC) + timedelta(days=2))
    assert list(got["y"]) == [1, 0]


def _walk_inputs() -> tuple[pd.DataFrame, pd.DataFrame]:
    f, y = _toy(n=400)
    day = np.repeat(np.arange(4), 100)
    issued = pd.to_datetime([T0 + timedelta(days=int(d)) for d in day])
    calls = pd.DataFrame(
        {
            "mmsi": np.arange(400),
            "issued_at": issued,
            "deadline": issued + pd.Timedelta(hours=30),
            "y": y,
        }
    )
    return calls, f


def test_a_night_is_scored_without_outcomes_it_could_not_know():
    calls, f = _walk_inputs()
    night = calls["issued_at"].max()
    before = ap.walk_forward(calls, f, min_train=50)
    flipped = calls.copy()
    unknown = flipped["deadline"] >= night
    flipped.loc[unknown, "y"] = 1 - flipped.loc[unknown, "y"]
    after = ap.walk_forward(flipped, f, min_train=50)
    last = before["issued_at"] == night
    assert last.sum() == 100
    pd.testing.assert_frame_equal(
        before.loc[last, ["p", "p_base"]], after.loc[last, ["p", "p_base"]]
    )
    # and an outcome it could know does move it
    flipped = calls.copy()
    flipped.loc[~unknown, "y"] = 1 - flipped.loc[~unknown, "y"]
    moved = ap.walk_forward(flipped, f, min_train=50)
    assert not np.allclose(before.loc[last, "p"], moved.loc[last, "p"])


def test_nights_without_enough_history_are_not_scored():
    calls, f = _walk_inputs()
    assert ap.walk_forward(calls, f, min_train=1000).empty


def test_reliability_sets_the_stated_chance_against_the_share_that_arrived():
    got = ap.reliability(np.array([0.02, 0.04, 0.7, 0.75, 1.0]), np.array([0, 1, 1, 1, 1]))
    assert got == [
        {"lo": 0.0, "hi": 0.05, "n": 2, "stated": 0.03, "arrived": 0.5},
        {"lo": 0.65, "hi": 0.8, "n": 2, "stated": 0.725, "arrived": 1.0},
        {"lo": 0.9, "hi": 1.0, "n": 1, "stated": 1.0, "arrived": 1.0},
    ]


def test_end_to_end_separates_the_wrong_port_from_the_wrong_time():
    # One ship, 10 kn, two guesses. It stops at B after 9 h. The nearest guess, A, is wrong.
    base = {"mmsi": 1, "issued_at": T0, "kind": "passage", "chain_h": 99.0}
    oof = pd.DataFrame(
        [
            base | {"kind": "reported_destination", "target_id": t, "target_lat": 0.0}
            | {"target_lon": lon, "gc_dist_nm": 60 * lon, "naive_h": 6 * lon, "p": p}
            for t, lon, p in (("a", 1.0, 0.2), ("b", 2.0, 0.7))
        ]
    )  # fmt: skip
    oof.loc[oof["target_id"] == "b", "naive_h"] = 11.0  # under 12 h: served distance / speed
    pos = pd.DataFrame([{"mmsi": 1, "issued_at": T0, "lat": 0.0, "lon": 0.0, "sog": 10.0}])
    stops = pd.DataFrame(
        [(1, T0 + timedelta(hours=40), 0.0, 1.0), (1, T0 + timedelta(hours=9), 0.0, 2.0)],
        columns=["mmsi", "arrival_ts", "lat", "lon"],
    )
    out = ap.end_to_end(oof, stops, pos)
    assert (out["ship_nights_with_a_port_call"], out["true_port_listed"]) == (1, 1.0)
    likely, near = out["likeliest"], out["nearest"]
    assert (likely["right_port"], likely["end_to_end_med_abs_err_h"]) == (1.0, 2.0)
    assert (near["right_port"], near["end_to_end_med_abs_err_h"]) == (0.0, 3.0)
    assert near["known_port_med_abs_err_h"] == 2.0
    assert near["mean_err_cost_of_wrong_port_h"] == 1.0


# -- the true next port call --------------------------------------------------

ROTTERDAM_RING = pd.DataFrame([{"lat": 51.95, "lon": 4.05, "reach_nm": 15.0}])
_MID_ATLANTIC = (45.0, -35.0)
_LEIXOES = (41.18, -8.70)  # a seaport we do not watch


def _stops(*tracks):
    """`port_stops` of one ship per track: (hours after T0, lat, lon, sog[, hours to the fix])."""
    rows = [
        (T0 + timedelta(hours=f[0]), T0 + timedelta(hours=f[4] if len(f) > 4 else f[0]), m, *f[1:4])
        for m, track in enumerate(tracks, 1)
        for f in track
    ]
    c = duckdb.connect(":memory:")
    c.execute(
        "CREATE TABLE ais_snapshots (snapshot_ts TIMESTAMP, pos_ts TIMESTAMP, mmsi BIGINT, "
        "lat DOUBLE, lon DOUBLE, sog DOUBLE)"
    )
    c.executemany("INSERT INTO ais_snapshots VALUES (?, ?, ?, ?, ?, ?)", rows)
    return ap.port_stops(
        lambda sql, params=None: c.execute(sql, params or []).df(),
        list(range(1, len(tracks) + 1)),
        T0,
        T0 + timedelta(days=3),
        ROTTERDAM_RING,
    )


def test_port_stops_finds_a_call_at_a_port_we_do_not_watch():
    s = _stops([(0, 41.0, -9.5, 12.0), *((h, *_LEIXOES, 0.1) for h in (5, 6, 7, 8))])
    assert s["arrival_ts"].tolist() == [pd.Timestamp(T0 + timedelta(hours=5))]
    assert (s["lat"].iloc[0], s["lon"].iloc[0]) == pytest.approx(_LEIXOES)


def test_port_stops_gives_a_stop_in_a_watched_ring_that_ports_position():
    s = _stops([(h, 52.0, 3.9, 0.2) for h in (1, 2, 4)])
    assert s[["lat", "lon"]].to_numpy().tolist() == [[51.95, 4.05]]


def test_port_stops_ignores_drifting_short_silent_and_repeated_stops():
    at_sea = [(h, *_MID_ATLANTIC, 0.3) for h in (1, 2, 5)]
    short = [(1, *_LEIXOES, 0.0), (2.9, *_LEIXOES, 0.0)]
    silent = [(1, *_LEIXOES, 0.0), (8, *_LEIXOES, 0.0)]  # 7 h without a word between the two
    repeated = [(h, *_LEIXOES, 0.0, 1) for h in (1, 3, 5, 26)]  # one position, carried forward
    assert _stops(at_sea, short, silent, repeated).empty


def test_port_stops_across_midnight_is_one_call():
    s = _stops([(h, *_LEIXOES, 0.1) for h in range(1, 49, 3)])
    assert s["arrival_ts"].tolist() == [pd.Timestamp(T0 + timedelta(hours=1))]


# -- serving ----------------------------------------------------------------


def _served(target="port:rotterdam", ttype="port") -> dict:
    return {
        "mmsi": 1,
        "as_of": T0,
        "target_id": target,
        "target_type": ttype,
        "eta_p50_h": 6.0,
        "eta_naive_h": 5.0,
        "route_dist_nm": 66.0,
        "gc_dist_nm": 60.0,
        "target_lat": ROTTERDAM[0],
        "target_lon": ROTTERDAM[1],
    }


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    c.execute("CREATE TABLE eta_targets (target_id VARCHAR)")
    c.execute("CREATE TABLE eta_arrivals (mmsi BIGINT, target_id VARCHAR, arrival_ts TIMESTAMP)")
    c.execute("INSERT INTO eta_targets VALUES ('port:rotterdam'), ('port:unheard')")
    c.execute("INSERT INTO eta_arrivals VALUES (5, 'port:rotterdam', ?)", [T0 - timedelta(days=3)])
    return c


def test_attach_adds_a_chance_only_where_an_arrival_could_be_seen(conn):
    preds = pd.DataFrame([_served(), _served("port:unheard")])
    q = _ais([(1, T0 - timedelta(hours=h), 51.95, 3.5 - h / 4, "ROTTERDAM") for h in (2, 0)])
    out = ap.attach(conn, preds, q)
    assert 0.0 < out["p_arrive"].iloc[0] < 1.0
    assert out["p_arrive_version"].iloc[0].startswith("logit-")
    assert math.isnan(out["p_arrive"].iloc[1])
    pd.testing.assert_frame_equal(out[preds.columns], preds)  # the ETAs are untouched


def test_the_committed_fit_believes_the_crew(conn):
    def chance(reported):
        q = _ais([(1, T0 - timedelta(hours=h), 51.95, 3.5 - h / 4, reported) for h in (2, 0)])
        return ap.attach(conn, pd.DataFrame([_served()]), q)["p_arrive"].iloc[0]

    assert chance("ROTTERDAM") > 3 * chance("SINGAPORE")


def test_losing_the_chance_does_not_lose_the_etas(conn):
    def broken(sql, params=None):
        raise duckdb.IOException("locked")

    preds = pd.DataFrame([_served()])
    out = ap.attach(conn, preds, broken)
    assert out["p_arrive"].isna().all()
    assert list(out["eta_p50_h"]) == [6.0]


def test_the_chance_is_logged_with_the_call():
    row = _served() | {
        "eta_low_h": 1.0,
        "eta_high_h": 9.0,
        "method": "naive",
        "p_arrive": 0.41,
        "p_arrive_version": "logit-x",
    }
    pred = eta_ledger.build_ledger_rows(pd.DataFrame([row]), {})[0]["prediction"]
    assert (pred["p_arrive"], pred["p_arrive_version"]) == (0.41, "logit-x")
    pred = eta_ledger.build_ledger_rows(pd.DataFrame([row | {"p_arrive": math.nan}]), {})[0]
    assert pred["prediction"]["p_arrive"] is None


def test_the_committed_fit_matches_the_code():
    f, _ = _toy(n=5)
    m = ap.load_model()
    assert m["columns"] == list(ap.design(f, np.full(5, 0.2)).columns)
    assert len(m["weights"]) == len(m["mean"]) == len(m["sd"]) == len(m["columns"])
