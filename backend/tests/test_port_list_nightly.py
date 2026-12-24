"""The nightly next-port list: the store, the chance, the refit check, and the serving switch."""

import json
from datetime import UTC, datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
import pytest
from analytics import port_list as pl
from analytics import port_list_nightly as nightly
from app import runner_destination

D = pd.Timestamp("2026-10-01")
H = pd.Timedelta(hours=1)


@pytest.fixture
def ais():
    """One ship moored from 01:00 to 09:00, one steaming, on each of four days."""
    c = duckdb.connect(":memory:")
    c.execute(
        "CREATE TABLE ais_snapshots (snapshot_ts TIMESTAMP, mmsi BIGINT, segment VARCHAR, "
        "lat DOUBLE, lon DOUBLE, sog DOUBLE, draught DOUBLE, destination VARCHAR, pos_ts TIMESTAMP)"
    )
    for day in range(4):
        for h in range(24):
            ts = D + day * 24 * H + h * H
            stopped = 1 <= h <= 9
            rows = [
                (ts, 1, "Panamax", 41.18, -8.70 + h / 1e4, 0.1 if stopped else 8.0, 9.0, "X", ts),
                (ts, 2, "Panamax", 45.0 + h / 10, -12.0, 12.0, 9.0, "LEIXOES", ts),
            ]
            c.executemany("INSERT INTO ais_snapshots VALUES (?,?,?,?,?,?,?,?,?)", rows)

    def query(sql, params=None):
        return c.execute(sql, params or []).df()

    return query


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(nightly, "HISTORY_DAYS", 2)
    c = duckdb.connect(":memory:")
    c.execute(nightly.SCHEMA)
    return c


def _rows(conn, table):
    return conn.execute(f"SELECT * FROM {table} ORDER BY ALL").df()


def test_update_store_fills_a_gap_and_matches_one_long_read(ais, store):
    # Night 0, then nothing until day 3: the days between are read, the day cut short read again.
    cut = D + 5 * H

    def until_five(sql, params=None):
        return ais(
            sql.replace(
                "FROM ais_snapshots", f"FROM (FROM ais_snapshots WHERE snapshot_ts <= '{cut}')"
            ),
            params,
        )

    assert nightly.update_store(store, until_five, D + 5 * H) == 3
    assert store.execute("SELECT max(t1) FROM spells").fetchone()[0] == D + 5 * H
    assert nightly.update_store(store, ais, D + 53 * H) == 3
    fresh = duckdb.connect(":memory:")
    fresh.execute(nightly.SCHEMA)
    nightly.update_store(fresh, ais, D + 53 * H)
    for table in ("spells", "nights"):
        pd.testing.assert_frame_equal(_rows(store, table), _rows(fresh, table))
    assert store.execute("SELECT max(t1) FROM spells WHERE day = ?", [D]).fetchone()[0] == D + 9 * H


def test_update_store_drops_days_past_the_history(ais, store):
    nightly.update_store(store, ais, D + 5 * H)
    nightly.update_store(store, ais, D + 77 * H)
    assert store.execute("SELECT min(day) FROM days_read").fetchone()[0] == D + 24 * H
    assert store.execute("SELECT min(day) FROM spells").fetchone()[0] == D + 24 * H


def test_store_day_keeps_the_old_day_when_the_new_one_fails(ais, store):
    nightly.update_store(store, ais, D + 5 * H)
    before = _rows(store, "spells")
    spells, night = pl.extract(ais, D)
    with pytest.raises(KeyError):
        nightly.store_day(store, D, spells, night.drop(columns="sog"))
    pd.testing.assert_frame_equal(_rows(store, "spells"), before)


def test_load_world_holds_nothing_after_now(ais, store):
    nightly.update_store(store, ais, D + 53 * H)
    now = D + 28 * H
    none = pd.DataFrame({"lat": [], "lon": [], "reach_nm": []}, dtype=float)
    w = nightly.load_world(store, none, now, nightly.fleet_now(ais, now))
    assert (w.stops["t0"] <= now).all()
    assert w.nights["issued_at"].max() == now
    tonight = w.nights[w.nights["issued_at"] == now]
    assert tonight["mmsi"].tolist() == [2]  # ship 1 is moored
    assert tonight["next_place"].isna().all()


def test_names_crews_use_beats_the_hamlet_next_door(monkeypatch):
    class Port:
        def __init__(self, name, lat):
            self.name, self.lat, self.lon = name, lat, -79.55

    # Three ships say Balboa, two name a port 5 degrees off, one place is watched (id 0).
    known = {"PABLB": Port("Balboa", 8.95), "FAR": Port("Elsewhere", 14.0)}
    monkeypatch.setattr(pl, "resolve", lambda text, lat, lon: known.get(text))
    rows = [(m, "PABLB", 1) for m in range(3)] + [(m, "FAR", 1) for m in (5, 6)] + [(9, "PABLB", 0)]
    nights = pd.DataFrame(rows, columns=["mmsi", "text", "next_place"])
    nights = nights.assign(destination=nights["text"], next_t0=D)
    at = np.array([8.95, 8.93]), np.array([-79.55, -79.53])
    world = pl.World(pd.DataFrame(), nights, *at, np.array([0, 1]), 1)
    assert nightly.names_crews_use(world) == {1: "Balboa"}


def test_chance_learns_that_far_ports_are_reached_less_often():
    rng = np.random.default_rng(0)
    n = 4000
    score, hours = rng.uniform(0.05, 0.95, n), rng.uniform(1, 300, n)
    right = rng.uniform(size=n) < score * np.exp(-hours / 150)
    w = nightly.fit_chance(score, hours, right)
    near, far = nightly.chance(w, [0.9, 0.9], [5.0, 250.0])
    assert near == pytest.approx(0.87, abs=0.08)
    assert far == pytest.approx(0.17, abs=0.08)


def test_share_out_only_scales_ships_over_one():
    p = nightly.share_out(np.array([0.9, 0.6, 0.5, 0.2]), np.array([1, 1, 2, 2]))
    assert p == pytest.approx([0.6, 0.4, 0.5, 0.2])


CORK, ROTTERDAM = (51.90, -8.49), (51.95, 4.05)


def _ranked():
    """Ship 1 reports Cork, ship 2 Rotterdam; the ranker puts Rotterdam first for both."""
    cols = ["row", "place", "p_lat", "p_lon", "crew_match", "rank", "prob", "score"]
    top = [(1, 7, *ROTTERDAM, 0, 1, 0.6, 0.8), (1, -1, *CORK, 1, 2, 0.03, 0.1)]
    top += [(1, 9, 53.6, -0.1, 0, 3, 0.02, 0.1), (2, -1, *ROTTERDAM, 1, 1, 0.9, 0.95)]
    top = pd.DataFrame(top, columns=cols)
    return top, top.drop(columns=["rank", "prob", "score"])


def _heard(at, ships):
    return pd.DataFrame({"mmsi": range(ships), "lat": at[0], "lon": at[1]})


def test_a_reported_port_we_cannot_hear_comes_first_without_a_chance():
    out = nightly.unheard_first(*_ranked(), _heard(ROTTERDAM, 10))
    one = out[out["row"] == 1]
    assert one["p_lon"].tolist() == [CORK[1], ROTTERDAM[1], -0.1]
    assert one["rank"].tolist() == [1, 2, 3]
    assert np.isnan(one["prob"].iloc[0]) and one["prob"].iloc[1] == 0.6
    assert out[out["row"] == 2]["prob"].tolist() == [0.9]


def test_a_reported_port_we_hear_keeps_the_rankers_order():
    stops = pd.concat([_heard(ROTTERDAM, 10), _heard(CORK, 10)])
    out = nightly.unheard_first(*_ranked(), stops)
    assert out["prob"].tolist() == [0.6, 0.03, 0.02, 0.9]


def test_ten_stops_of_one_ship_do_not_make_a_port_heard():
    assert nightly.is_heard(_heard(CORK, 10), *CORK)
    assert not nightly.is_heard(_heard(CORK, 10).assign(mmsi=1), *CORK)


def _listed(store, mmsi, rank, at, prob):
    row = [D, mmsi, rank, "t", "T", "port", *at, prob, 0.5, False, 90, 8, None, "r", True]
    store.execute(f"INSERT INTO next_ports VALUES ({','.join('?' * 16)})", row)


def test_score_saved_counts_a_stop_only_gfw_saw(store, monkeypatch):
    # Both ships are listed for Cork, where we hear nothing. Ship 1 stopped there two days later and
    # came back to Rotterdam. Ship 2 was in a visit of its own when the list was made.
    ports = pd.DataFrame({"lat": [ROTTERDAM[0]], "lon": [ROTTERDAM[1]], "reach_nm": [15.0]})
    for mmsi in (1, 2):
        _listed(store, mmsi, 1, CORK, 0.8)
        store.execute("INSERT INTO nights (mmsi, segment) VALUES (?, 'Panamax')", [mmsi])
        store.execute(
            "INSERT INTO spells VALUES (?, 1, true, ?, ?, 9, ?, ?, 'Panamax', true, true, ?)",
            [mmsi, D + 120 * H, D + 130 * H, *ROTTERDAM, D],
        )
    visits = pd.DataFrame(
        [[1, D + 48 * H, D + 60 * H, *CORK], [2, D - 5 * H, D + 5 * H, *CORK]],
        columns=["mmsi", "t0", "t1", "lat", "lon"],
    ).assign(port_id="irl-cork", port_name="CORK")
    none = pd.DataFrame({"r_lat": [], "r_lon": []}, dtype=float)
    monkeypatch.setattr(nightly.pv, "load_visits", lambda until=None: visits)
    monkeypatch.setattr(nightly, "rivers_at", lambda conn, now: none)
    s = nightly.score_saved(store, ports, D + 20 * 24 * H)
    assert (s["ship_nights"], s["first_right"]) == (1, 1.0)
    # A week after the week is too soon: the visits are not all published.
    assert nightly.score_saved(store, ports, D + 14 * 24 * H) == {}


def test_score_saved_leaves_out_ships_bound_unheard(store, monkeypatch):
    monkeypatch.setattr(nightly, "USE_VISITS", False)
    _listed(store, 1, 1, ROTTERDAM, 0.8)
    _listed(store, 2, 1, CORK, None)
    _listed(store, 2, 2, ROTTERDAM, 0.4)
    for mmsi in (1, 2):
        store.execute(
            "INSERT INTO spells VALUES (?, 1, true, ?, ?, 9, ?, ?, 'Panamax', true, true, ?)",
            [mmsi, D + 20 * H, D + 30 * H, *ROTTERDAM, D],
        )
    ports = pd.DataFrame({"lat": [ROTTERDAM[0]], "lon": [ROTTERDAM[1]], "reach_nm": [15.0]})
    s = nightly.score_saved(store, ports, D + 10 * 24 * H)
    assert (s["ship_nights"], s["left_out_port_not_heard"], s["first_right"]) == (1, 1, 1.0)
    assert [b["n"] for b in s["reliability"]] == [1]


def test_reliability_counts_a_certain_call_in_the_top_band():
    r = nightly.reliability([1.0, 0.95, 0.05], [True, False, False])
    assert [(b["lo"], b["n"], b["seen"]) for b in r] == [(0.0, 1, 0.0), (0.9, 2, 0.5)]


def _table(nights=80):
    """Two candidates a ship; the right one is the crew's on two ships in three."""
    rng = np.random.default_rng(1)
    rows = []
    for k in range(nights * 6):
        crew_right = k % 3 != 0
        for crew in (True, False):
            rows.append(
                {f: rng.normal() for f in pl.FEATURES}
                | {"crew_match": int(crew), "row": k, "issued_at": D + (k // 6) * 24 * H}
                | {"p_lat": 10.0 if crew else 50.0, "p_lon": 0.0, "true_lat": 1.0, "naive_h": 20.0}
                | {"right": crew == crew_right}
            )
    return pd.DataFrame(rows)


def test_out_of_fold_never_trains_on_a_night_not_settled(monkeypatch):
    seen = []
    real = pl.fit_ranker
    monkeypatch.setattr(pl, "fit_ranker", lambda d: seen.append(d["issued_at"]) or real(d))
    end = D + 80 * 24 * H
    oof = nightly.out_of_fold(_table(), end)
    starts = [end - (4 - k) * 7 * 24 * H for k in range(4)]
    assert len(seen) == 4
    for train, start in zip(seen, starts, strict=True):
        assert train.max() + nightly._SETTLE < start
        assert train.nunique() == nightly.TRAIN_NIGHTS
    assert oof["issued_at"].min() == starts[0]


def test_out_of_fold_refuses_too_short_a_history():
    with pytest.raises(RuntimeError, match="not enough settled nights"):
        nightly.out_of_fold(_table(20), D + 20 * 24 * H)


def test_load_fit_ignores_a_fit_made_for_other_features():
    nightly.MODEL_FILE.parent.mkdir(parents=True)
    assert nightly.load_fit() is None
    nightly.MODEL_FILE.write_text(json.dumps({"features": pl.FEATURES[1:]}))
    assert nightly.load_fit() is None
    nightly.MODEL_FILE.write_text(json.dumps({"features": pl.FEATURES, "visits": True}))
    assert nightly.load_fit() is not None
    # Made before the visits were used: refit rather than list with it.
    nightly.MODEL_FILE.write_text(json.dumps({"features": pl.FEATURES}))
    assert nightly.load_fit() is None


# -- the switch --------------------------------------------------------------


def _seed_list(tmp_path, monkeypatch, issued_at, heard=True):
    path = tmp_path / "port_list.duckdb"
    c = duckdb.connect(str(path))
    c.execute(nightly.SCHEMA)
    for rank, (name, crew, prob) in enumerate([("Sines", False, 0.6), ("Leixoes", True, 0.2)], 1):
        for at in (issued_at, issued_at - timedelta(days=1)):
            c.execute(
                "INSERT INTO next_ports VALUES (?, 1001, ?, ?, ?, 'port', 38, -9, ?, 0.7, ?, 90, 8, "
                "NULL, 'r', ?)",
                [at, rank, f"port:{name.lower()}", name, prob, crew, heard],
            )
    c.close()
    monkeypatch.setenv("PORT_LIST_DB", str(path))


def _now():
    return datetime.now(UTC).replace(tzinfo=None)


def test_the_list_is_not_served_until_switched_on(client, tmp_path, monkeypatch):
    _seed_list(tmp_path, monkeypatch, _now())
    assert runner_destination.SERVE_PORT_LIST is False
    assert client.get("/api/analytics/destination?mmsi=1001").json()["candidates"] == []


def test_switched_on_it_serves_the_newest_list(client, tmp_path, monkeypatch):
    _seed_list(tmp_path, monkeypatch, _now())
    monkeypatch.setattr(runner_destination, "SERVE_PORT_LIST", True)
    body = client.get("/api/analytics/destination?mmsi=1001").json()
    assert [(c["target_name"], c["prob"]) for c in body["candidates"]] == [
        ("Sines", 0.6),
        ("Leixoes", 0.2),
    ]
    assert body["disagrees_with_reported"] is True


def test_switched_on_it_gives_no_chance_for_a_port_we_cannot_hear(client, tmp_path, monkeypatch):
    _seed_list(tmp_path, monkeypatch, _now(), heard=False)
    monkeypatch.setattr(runner_destination, "SERVE_PORT_LIST", True)
    body = client.get("/api/analytics/destination?mmsi=1001").json()
    assert [(c["target_name"], c["prob"]) for c in body["candidates"]] == [
        ("Sines", None),
        ("Leixoes", None),
    ]


def test_a_store_from_before_the_visits_gets_the_new_column():
    c = duckdb.connect(":memory:")
    old = nightly.SCHEMA.replace("    heard BOOLEAN,", "").split("ALTER TABLE")[0]
    c.execute(old)
    assert "heard" not in c.execute("SELECT * FROM next_ports").df()
    c.execute(nightly.SCHEMA)
    assert "heard" in c.execute("SELECT * FROM next_ports").df()


def test_switched_on_it_serves_no_old_list(client, tmp_path, monkeypatch):
    _seed_list(tmp_path, monkeypatch, _now() - timedelta(hours=50))
    monkeypatch.setattr(runner_destination, "SERVE_PORT_LIST", True)
    assert client.get("/api/analytics/destination?mmsi=1001").json()["candidates"] == []
