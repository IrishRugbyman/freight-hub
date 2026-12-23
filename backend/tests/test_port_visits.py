"""Port visits from GFW fill the stops we did not hear, and only those."""

import numpy as np
import pandas as pd
import pytest
from analytics import port_visits as pv

D = pd.Timestamp("2026-11-01")
H = pd.Timedelta(hours=1)
CORK, ROTTERDAM = (51.85, -8.28), (51.95, 4.05)
ELBE, HAMBURG = (53.84, 9.33), (53.52, 9.93)
NO_RIVER = pd.DataFrame({"r_lat": [], "r_lon": []}, dtype=float)


def _visits(*rows):
    v = pd.DataFrame(rows, columns=["mmsi", "t0", "t1", "at", "port_id"])
    v = v.astype({"mmsi": "int64", "t0": "datetime64[us]", "t1": "datetime64[us]"})
    return v.assign(lat=[a[0] for a in v["at"]], lon=[a[1] for a in v["at"]], port_name="X")


def _stops(*rows):
    s = pd.DataFrame(rows, columns=["mmsi", "t0", "t1", "at"])
    s = s.assign(lat=[a[0] for a in s["at"]], lon=[a[1] for a in s["at"]], n=9, segment="Panamax")
    s = s.astype({"mmsi": "int64", "t0": "datetime64[us]", "t1": "datetime64[us]"})
    return s[["mmsi", "t0", "t1", "n", "lat", "lon", "segment"]].astype(
        {"lat": float, "lon": float}
    )


def test_a_visit_during_a_stop_we_heard_is_dropped_whatever_its_place():
    v = _visits((1, D, D + 40 * H, ELBE, "a"), (1, D + 90 * H, D + 99 * H, CORK, "b"))
    kept = pv.not_heard(v, _stops((1, D + 30 * H, D + 38 * H, HAMBURG)))
    assert kept["port_id"].tolist() == ["b"]


def test_another_ships_stop_does_not_drop_a_visit():
    v = _visits((1, D, D + 40 * H, CORK, "a"))
    assert len(pv.not_heard(v, _stops((2, D, D + 40 * H, CORK)))) == 1


def _nights(ships, text, at=ELBE):
    return pd.DataFrame(
        {"mmsi": list(ships), "issued_at": D - 6 * H, "destination": text}
        | dict(zip(("lat", "lon"), at, strict=True))
    )


def test_the_river_mouth_stands_for_the_port_the_crews_name():
    v = _visits(*[(m, D, D + 40 * H, ELBE, "deu-611") for m in range(1, 13)])
    r = pv.river_ports(v, _nights(range(1, 13), "DEHAM"), _stops())
    assert r.index.tolist() == ["deu-611"] and r["r"].tolist() == ["Hamburg"]
    assert (r["r_lat"].iloc[0], r["r_lon"].iloc[0]) == pytest.approx(HAMBURG, abs=0.1)


def test_a_waiting_anchorage_keeps_its_own_place():
    ships = range(1, 13)
    wait = [(m, D, D + 20 * H, ELBE, "deu-611") for m in ships]
    port = [(m, D + 30 * H, D + 60 * H, HAMBURG, "deu-hamburg") for m in ships]
    assert (
        "deu-611"
        not in pv.river_ports(_visits(*wait, *port), _nights(ships, "DEHAM"), _stops()).index
    )


def test_too_few_ships_or_no_agreement_give_no_river_port():
    few = _visits(*[(m, D, D + 40 * H, ELBE, "deu-611") for m in range(1, 9)])
    assert pv.river_ports(few, _nights(range(1, 9), "DEHAM"), _stops()).empty
    v = _visits(*[(m, D, D + 40 * H, ELBE, "deu-611") for m in range(1, 31)])
    mixed = pd.concat([_nights(range(1, 13), "DEHAM"), _nights(range(13, 31), "SEGOT")])
    assert pv.river_ports(v, mixed, _stops()).empty


WATCHED = pd.DataFrame({"lat": [ROTTERDAM[0]], "lon": [ROTTERDAM[1]], "reach_nm": [15.0]})


def _world(visits, stops, issued_at, rivers=NO_RIVER):
    night = {"mmsi": 1, "segment": "Panamax", "heard": issued_at, "sog": 12.0, "draught": 9.0}
    night |= {"lat": 51.0, "lon": 1.0, "lat0": 51.2, "lon0": 1.4, "destination": "IEORK"}
    nights = pd.DataFrame([night | {"issued_at": issued_at}])
    both = pv.add_visits(stops, visits, rivers, pd.Series({1: "Panamax"}))
    return pv.world_with_visits(both, nights, WATCHED, issued_at)


def test_the_next_stop_is_the_visit_we_did_not_hear():
    visits = _visits((1, D + 30 * H, D + 50 * H, CORK, "irl-cork"))
    stops = _stops((1, D - 40 * H, D - 10 * H, ROTTERDAM), (1, D + 120 * H, D + 140 * H, ROTTERDAM))
    w = _world(visits, stops, D)
    n = w.nights.iloc[0]
    assert (n["true_lat"], n["true_lon"]) == pytest.approx(CORK, abs=0.2)
    assert bool(n["next_by_gfw"]) and not bool(n["inside"])
    assert n["next_known"] == D + 50 * H + pv.KNOWN_AFTER


def test_a_stop_we_heard_is_known_after_two_hours_not_five_days():
    w = _world(_visits(), _stops((1, D + 30 * H, D + 50 * H, ROTTERDAM)), D)
    n = w.nights.iloc[0]
    assert n["next_known"] == D + 32 * H and not bool(n["next_by_gfw"])


def test_a_ship_moving_during_its_own_visit_is_marked():
    w = _world(_visits((1, D - 5 * H, D + 20 * H, CORK, "irl-cork")), _stops(), D)
    assert bool(w.nights["inside"].iloc[0]) and np.isnan(w.nights["true_lat"].iloc[0])


def test_a_river_visit_counts_at_the_port_further_in():
    rivers = pd.DataFrame({"r_lat": [HAMBURG[0]], "r_lon": [HAMBURG[1]]}, index=["deu-611"])
    w = _world(_visits((1, D + 9 * H, D + 50 * H, ELBE, "deu-611")), _stops(), D, rivers)
    n = w.nights.iloc[0]
    assert (n["true_lat"], n["true_lon"]) == pytest.approx(HAMBURG, abs=0.15)
