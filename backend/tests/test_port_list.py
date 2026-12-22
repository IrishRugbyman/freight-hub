"""The next-port list: what counts as known, how stops join, and how the list is cut."""

import duckdb
import numpy as np
import pandas as pd
import pytest
from analytics import port_list as pl
from analytics import port_list_judge as judge

D = pd.Timestamp("2026-10-01")
H = pd.Timedelta(hours=1)
LEIXOES, SINES, GIJON = (41.18, -8.70), (37.95, -8.87), (43.56, -5.70)
NO_WATCHED = pd.DataFrame({"lat": [], "lon": [], "reach_nm": []}, dtype=float)


def _query(rows, with_pos_ts=True):
    c = duckdb.connect(":memory:")
    c.execute(
        "CREATE TABLE ais_snapshots (snapshot_ts TIMESTAMP, mmsi BIGINT, segment VARCHAR, "
        "lat DOUBLE, lon DOUBLE, sog DOUBLE, draught DOUBLE, destination VARCHAR, pos_ts TIMESTAMP)"
    )
    for hours, lat, lon, sog, text in rows:
        ts = D + hours * H
        c.execute(
            "INSERT INTO ais_snapshots VALUES (?, 1, 'Panamax', ?, ?, ?, 9.0, ?, ?)",
            [ts, lat, lon, sog, text, ts if with_pos_ts else None],
        )
    return lambda sql, params=None: c.execute(sql, params or []).df()


def test_extract_a_stop_across_midnight_is_one_stop():
    q = _query([(h, 41.18 + h / 1e4, -8.70, 0.1, "X") for h in range(20, 30)])
    days = [pl.extract(q, D)[0], pl.extract(q, D + 24 * H)[0]]
    s = pl.join_spells(pd.concat(days))
    assert s[["t0", "t1", "n"]].to_numpy().tolist() == [[D + 20 * H, D + 29 * H, 10]]


def test_extract_a_move_at_midnight_makes_two_stops():
    q = _query([(h, 41.18, -8.70, 8.0 if h == 23.9 else 0.1, "X") for h in (20, 23, 23.9, 25, 28)])
    days = [pl.extract(q, D)[0], pl.extract(q, D + 24 * H)[0]]
    assert len(pl.join_spells(pd.concat(days))) == 2


def test_extract_a_position_carried_forward_is_not_a_stop():
    q = _query([(h, 41.18, -8.70, 0.0, "X") for h in range(5, 12)], with_pos_ts=False)
    assert pl.join_spells(pl.extract(q, D)[0]).empty


def test_extract_night_reads_nothing_after_issue():
    q = _query(
        [(2, 40.0, -9.0, 9.0, "OLD"), (3.9, 40.3, -9.0, 10.0, None), (4.1, 41, -9, 11, "NEW")]
    )
    night = pl.extract(q, D)[1].iloc[0]
    assert (night["lat"], night["sog"], night["destination"]) == (40.3, 10.0, "OLD")


def _world(stops, nights):
    """Stops: (mmsi, hours after D, (lat, lon)). Nights: (mmsi, days after D, (lat, lon), text)."""
    st = pd.DataFrame(
        [(m, D + h * H, D + (h + 5) * H, 9, *p, "Panamax") for m, h, p in stops],
        columns=["mmsi", "t0", "t1", "n", "lat", "lon", "segment"],
    )
    st, lat, lon, heads = pl.assign_places(st, NO_WATCHED, D)
    ni = pd.DataFrame(
        [
            (m, "Panamax", D + d * 24 * H + 4 * H, *p, 12.0, 9.0, text, p[0] - 0.5, p[1])
            for m, d, p, text in nights
        ],
        columns=["mmsi", "segment", "heard", "lat", "lon", "sog", "draught", "destination"]
        + ["lat0", "lon0"],
    )
    ni["issued_at"] = ni["heard"]
    return pl.World(st, pl.under_way(ni, st), lat, lon, heads, 0)


def test_candidates_learn_a_message_only_once_the_earlier_ship_has_stopped():
    # Ship 1 sends "QQXZ" and stops at Sines at hour 30: known from hour 32, so on night 2, not 1.
    w = _world(
        [(1, 30, SINES)],
        [(1, 0, (36.0, -9.5), "QQXZ"), (2, 1, (45, -12), "QQXZ"), (3, 2, (45, -12), "QQXZ")],
    )
    c = pl.candidates(w, D, D + 48 * H)
    d = pl.add_features(c, w.nights)
    assert set(d["mmsi"]) == {3}
    assert (d["sh_text"].tolist(), d["rk_text"].tolist()) == ([1 / 3], [1])
    assert d[["p_lat", "p_lon"]].to_numpy()[0] == pytest.approx(SINES, abs=0.25)


def test_candidates_never_see_the_ships_own_next_stop():
    w = _world([(1, 30, SINES)], [(1, 0, (36.0, -9.5), "QQXZ"), (1, 1, (37.0, -9.5), "QQXZ")])
    assert w.nights["next_place"].notna().all()
    assert pl.candidates(w, D, D + 24 * H).empty


def test_candidates_offer_past_ports_newest_first():
    w = _world([(1, -90, GIJON), (1, -50, LEIXOES)], [(1, 0, (39.0, -9.8), "QQXZ")])
    d = pl.add_features(pl.candidates(w, D, D), w.nights).sort_values("rk_own")
    assert d["rk_own"].tolist() == [1, 2]
    assert d["is_last"].tolist() == [True, False]
    assert d["p_lat"].iloc[0] == pytest.approx(LEIXOES[0], abs=0.25)


def test_top_ports_skips_a_port_beside_a_better_one_and_restarts_per_ship():
    d = pd.DataFrame(
        {
            "row": [1, 1, 1, 2],
            "p_lat": [51.9, 51.95, 53.5, 51.9],
            "p_lon": [4.0, 4.1, 9.9, 4.0],
        }
    )
    t = pl.top_ports(d, [0.5, 0.9, 0.1, 0.3])
    assert t[["row", "p_lat", "rank"]].to_numpy().tolist() == [
        [1, 51.95, 1],
        [1, 53.5, 2],
        [2, 51.9, 1],
    ]


def test_gain_is_paired_and_resamples_ships():
    ix = pd.MultiIndex.from_tuples([(m, n) for m in range(40) for n in range(3)], names=judge.KEY)
    rng = np.random.default_rng(0)
    better = judge.gain(pd.Series(0.5 + rng.normal(0, 1, 120), ix))
    none = judge.gain(pd.Series(np.tile([1.0, -1.0, 0.0], 40), ix))
    assert better["ci"][0] > 0 and better["p"] < 0.01
    assert none["gain"] == 0 and none["p"] > 0.4


def test_outcomes_split_first_listed_and_time():
    night = {"mmsi": 1, "issued_at": D}
    ports = pd.DataFrame(
        [night | {"rank": 1, "p_lat": 50.0, "p_lon": 0.0, "served_h": 400.0}]
        + [night | {"rank": 2, "p_lat": 41.2, "p_lon": -8.7, "served_h": 9.0}]
    )
    truth = pd.DataFrame([night | {"true_lat": 41.18, "true_lon": -8.70, "actual_h": 10.0}])
    o = judge.outcomes(ports, truth).iloc[0]
    assert o[["right", "listed", "err_h", "right_6h"]].tolist() == [0, 1, 326.0, 0]  # 336 - 10
    one = judge.cut_to(ports, pd.Series([1], pd.MultiIndex.from_tuples([(1, D)], names=judge.KEY)))
    assert judge.outcomes(one, truth)["listed"].tolist() == [0]
