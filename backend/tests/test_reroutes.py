"""Reroute and position-jump noise: destination identity, detector, cleanup, serving.

Each test pins one rule and is built so the pre-fix behaviour fails it (the old detector
counted any >=3-character edit between raw strings, kept '@' padding, and flagged every
>50 km hop between 10-minute snapshots).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import duckdb
import pandas as pd
import pytest
from analytics import cleanup_noise
from analytics.detect import _event_id, destination_change_events, gps_spoof_events
from app.reroutes import (
    clean_destination,
    destination_key,
    flap_event_ids,
    is_real_destination_change,
    real_reroute_counts,
    real_reroutes,
)

_T0 = datetime(2026, 10, 1, 0, 0, 0)


# ---------------------------------------------------------------------------
# destination identity
# ---------------------------------------------------------------------------


def test_clean_destination_cuts_at_ais_padding():
    assert clean_destination("KRINC@@@@@@@@@@@@C") == "KRINC"
    assert clean_destination("  SEMMA            !  ") == "SEMMA            !"
    assert clean_destination(None) == ""
    assert clean_destination(float("nan")) == ""


@pytest.mark.parametrize(
    "a,b",
    [
        ("NLRTM", "NLRTM BO"),
        ("NLRTM", "NL RTM"),
        ("ROTTERDAM MERWEHAVEN", "ROTTERDAM PRINSES AM"),
        ("ROTTERDAM  EXXONMOBI", "ROTTERDAM  EXXONMN"),
        ("KRINC@@@@@@@@@@@@C", "KRINC"),
        ("SEMMA", "SEMMA            !"),
        ("JP CHB OFF", "JP CHB C"),
        (">JP KZU OFF", ">JP KZU"),
        ("JP YOK D/NNX", "JP YOK D"),
        ("LTKLJ > NLAMS", "NLAMS"),
        ("BASF ANTWERPEN INSTD", "BEANR"),
        ("VLISSINGENOOST SLOE", "NLVLI"),
        ("rotterdam", "ROTTERDAM  "),
    ],
)
def test_same_port_variants_are_not_a_change(a, b):
    assert is_real_destination_change(a, b) is False


@pytest.mark.parametrize(
    "a,b",
    [
        ("NLRTM", "LTKLJ"),
        ("MAPTM", "INNSA"),
        ("DEKEL", "GBTIL"),
        ("ROTTERDAM", "SINGAPORE"),
        ("BEANR>NLRTM", "BEANR>NLAMS"),
        ("JP CHB OFF", "JP YOK D"),
    ],
)
def test_different_port_is_a_change(a, b):
    assert is_real_destination_change(a, b) is True


@pytest.mark.parametrize("junk", [None, "", "@@@@@@@@", "FOR ORDERS", "TBN", "   "])
def test_junk_destination_names_no_place(junk):
    assert destination_key(junk) is None
    assert is_real_destination_change("NLRTM", junk) is False
    assert is_real_destination_change(junk, "NLRTM") is False


def test_unresolved_free_text_typing_is_not_a_change_but_a_rewrite_is():
    assert is_real_destination_change("QUAY SEVEN NORTH", "QUAY SEVEN NORTHX") is False
    assert is_real_destination_change("QUAY SEVEN NORTH", "DRY DOCK FOUR") is True


# ---------------------------------------------------------------------------
# destination_change_events (detector)
# ---------------------------------------------------------------------------


def _track(dests: list[tuple[str | None, int]], mmsi: int = 9001) -> pd.DataFrame:
    """One vessel, a fix every 10 min; ``dests`` is [(destination, n_fixes), ...]."""
    rows, i = [], 0
    for dest, n in dests:
        for _ in range(n):
            rows.append(
                {
                    "mmsi": mmsi,
                    "snapshot_ts": pd.Timestamp(_T0 + timedelta(minutes=10 * i)),
                    "lat": 51.0 + 0.01 * i,
                    "lon": 3.0,
                    "destination": dest,
                    "kind": "tanker",
                    "segment": "Aframax",
                    "region": "north_sea",
                }
            )
            i += 1
    return pd.DataFrame(rows)


def _pairs(events):
    out = []
    for e in events:
        d = json.loads(e["details"])
        out.append((d["old_destination"], d["new_destination"]))
    return out


def test_real_change_a_to_b_emits_one_reroute():
    ev = destination_change_events(_track([("NLRTM", 12), ("BEANR", 12)]))
    assert _pairs(ev) == [("NLRTM", "BEANR")]
    assert ev[0]["type"] == "reroute"


def test_same_port_suffix_change_emits_nothing():
    assert destination_change_events(_track([("NLRTM", 12), ("NLRTM BO", 12)])) == []


def test_padded_destination_emits_nothing():
    df = _track([("KRINC@@@@@@@@@@@@C", 12), ("KRINC", 12)])
    assert destination_change_events(df) == []


def test_padding_stripped_from_recorded_destination():
    ev = destination_change_events(_track([("KRINC@@@@@@@@@@@@C", 12), ("JPTYO", 12)]))
    assert _pairs(ev) == [("KRINC", "JPTYO")]


def test_flapping_a_b_a_is_not_counted_twice():
    df = _track([("NLRTM", 12), ("BEANR", 12), ("NLRTM", 12)])
    assert destination_change_events(df) == []


def test_flap_outside_window_counts_as_two_reroutes():
    # B held for 8 h (48 fixes) > the 6 h flap window: genuinely went to B and came back.
    df = _track([("NLRTM", 12), ("BEANR", 48), ("NLRTM", 12)])
    assert _pairs(destination_change_events(df)) == [("NLRTM", "BEANR"), ("BEANR", "NLRTM")]


def test_short_blip_to_other_port_is_skipped_not_counted():
    # B for only 3 fixes (30 min) is not a stable destination.
    df = _track([("NLRTM", 12), ("BEANR", 3), ("NLRTM", 12)])
    assert destination_change_events(df) == []


def test_blank_between_ports_does_not_hide_a_real_change():
    df = _track([("NLRTM", 12), ("", 3), (None, 2), ("BEANR", 12)])
    assert _pairs(destination_change_events(df)) == [("NLRTM", "BEANR")]


def test_unstable_old_destination_is_not_a_reroute():
    df = _track([("NLRTM", 3), ("BEANR", 12)])
    assert destination_change_events(df) == []


def test_flap_event_ids_keeps_final_leg_of_chain():
    rows = [
        ("e1", 1, _T0, "NLRTM", "BEANR"),
        ("e2", 1, _T0 + timedelta(hours=2), "BEANR", "NLRTM"),
        ("e3", 1, _T0 + timedelta(hours=3), "NLRTM", "BEANR"),
    ]
    assert flap_event_ids(rows) == {"e1", "e2"}


# ---------------------------------------------------------------------------
# gps_spoof_events (position_jump)
# ---------------------------------------------------------------------------


def _jump_df(specs: list[dict]) -> pd.DataFrame:
    """specs: mmsi, frozen (snapshots at one position before), dlat (jump), sog."""
    rows = []
    for s in specs:
        t = _T0
        lat, lon = s.get("lat0", 10.0), s.get("lon0", 20.0)
        n_pre = s["frozen"]
        for k in range(n_pre):
            if s.get("moving"):
                lat += 0.01 + 0.0001 * k  # fresh fix every snapshot, ~1 km
            rows.append((s["mmsi"], t, lat, lon, s.get("sog", 12.0)))
            t += timedelta(minutes=10)
        rows.append((s["mmsi"], t, lat + s["dlat"], lon + s.get("dlon", 0.0), s.get("sog", 12.0)))
    df = pd.DataFrame(rows, columns=["mmsi", "snapshot_ts", "lat", "lon", "sog"])
    df["snapshot_ts"] = pd.to_datetime(df["snapshot_ts"])
    for c in ("kind", "segment", "region"):
        df[c] = None
    return df


def test_genuine_single_vessel_jump_still_fires():
    # fresh positions every 10 min, then 1.3 deg (~145 km) in 10 min
    ev = gps_spoof_events(_jump_df([{"mmsi": 1, "frozen": 6, "moving": True, "dlat": 1.3}]))
    assert len(ev) == 1
    det = json.loads(ev[0]["details"])
    assert det["jump_km"] > 140
    assert "stale_minutes" not in det


def test_stale_carry_forward_catch_up_is_not_a_jump():
    # position repeated bit-identically for 2 h, then 1.0 deg (~111 km)
    # 111 km < 40 kn over the 2 h the position was unchanged (148 km): a catch-up.
    ev = gps_spoof_events(_jump_df([{"mmsi": 2, "frozen": 13, "dlat": 1.0}]))
    assert ev == []


def test_stale_run_does_not_hide_an_impossible_jump():
    # frozen 40 min only: 40 kn allows ~49 km over that time; a 166 km hop is impossible
    ev = gps_spoof_events(_jump_df([{"mmsi": 3, "frozen": 4, "dlat": 1.5}]))
    assert len(ev) == 1
    assert json.loads(ev[0]["details"])["stale_minutes"] == pytest.approx(40.0)


def test_common_vector_across_vessels_is_a_feed_artifact():
    specs = [
        {"mmsi": 10 + i, "frozen": 6, "moving": True, "lat0": 10.0 + 5 * i, "dlat": 1.3}
        for i in range(4)
    ]
    assert gps_spoof_events(_jump_df(specs)) == []


def test_two_vessels_with_same_vector_are_below_the_artifact_threshold():
    specs = [
        {"mmsi": 20 + i, "frozen": 6, "moving": True, "lat0": 10.0 + 5 * i, "dlat": 1.3}
        for i in range(2)
    ]
    assert len(gps_spoof_events(_jump_df(specs))) == 2


def test_common_vector_requires_the_same_vector_not_just_the_same_time():
    specs = [
        {"mmsi": 30 + i, "frozen": 6, "moving": True, "lat0": 10.0 + 5 * i, "dlat": d}
        for i, d in enumerate([1.3, 2.0, 3.1, 4.4])
    ]
    assert len(gps_spoof_events(_jump_df(specs))) == 4


def test_null_island_position_is_not_a_jump():
    ev = gps_spoof_events(
        _jump_df([{"mmsi": 40, "frozen": 6, "moving": True, "lat0": 0.0, "lon0": 0.0, "dlat": 1.3}])
    )
    # the last fix is (0.06.., 0.0) jumped by 1.3: not exactly (0,0), so it must still fire;
    # the (0, 0) guard only applies when an endpoint is exactly the placeholder
    assert len(ev) == 1
    zero = _jump_df([{"mmsi": 41, "frozen": 6, "moving": True, "lat0": 10.0, "dlat": 1.3}])
    zero.loc[zero.index[-1], ["lat", "lon"]] = [0.0, 0.0]
    assert gps_spoof_events(zero) == []


# ---------------------------------------------------------------------------
# cleanup of stored rows
# ---------------------------------------------------------------------------


def _rr_row(eid, mmsi, hours, old, new):
    return (
        eid,
        mmsi,
        _T0 + timedelta(hours=hours),
        json.dumps({"old_destination": old, "new_destination": new, "fixes_at_old": 20}),
    )


def _rr_df(rows):
    return pd.DataFrame(rows, columns=["event_id", "mmsi", "start_ts", "details"])


def test_noisy_reroute_ids_flags_same_port_padding_and_flaps_only():
    df = _rr_df(
        [
            _rr_row("same", 1, 0, "NLRTM", "NLRTM BO"),
            _rr_row("pad", 1, 1, "KRINC@@@@@@@@@@@@C", "KRINC"),
            _rr_row("real", 1, 2, "NLRTM", "BEANR"),
            _rr_row("f1", 2, 0, "NLRTM", "BEANR"),
            _rr_row("f2", 2, 2, "BEANR", "NLRTM"),
            _rr_row("keep2", 2, 20, "NLRTM", "SGSIN"),
        ]
    )
    assert cleanup_noise.noisy_reroute_ids(df) == {"same", "pad", "f1", "f2"}


def test_real_reroute_counts_use_cleaned_definition():
    df = _rr_df(
        [
            _rr_row("a", 7, 0, "NLRTM", "NLRTM BO"),
            _rr_row("b", 7, 1, "KRINC@@@@@@@@@@@@C", "KRINC"),
            _rr_row("c", 7, 2, "NLRTM", "BEANR"),
            _rr_row("d", 8, 2, "NLRTM", "BEANR"),
        ]
    )
    assert real_reroute_counts(df) == {7: 1, 8: 1}
    assert list(real_reroutes(df)["event_id"]) == ["c", "d"]
    assert real_reroute_counts(df.iloc[0:0]) == {}


def test_noisy_spoof_ids_rederives_from_snapshots(tmp_path):
    """A stored stale catch-up is dropped, a genuine jump and a snapshot-less event are kept."""
    snaps = _jump_df(
        [
            {"mmsi": 2, "frozen": 13, "dlat": 1.0},
            {"mmsi": 50, "frozen": 6, "moving": True, "dlat": 1.3},
        ]
    )
    stored = gps_spoof_events(snaps)
    assert {e["mmsi"] for e in stored} == {50}
    genuine_id = stored[0]["event_id"]
    ais = duckdb.connect(str(tmp_path / "ais.duckdb"))
    ais.execute(
        "CREATE TABLE ais_snapshots (snapshot_ts TIMESTAMP, mmsi BIGINT, kind VARCHAR, "
        "segment VARCHAR, region VARCHAR, lat DOUBLE, lon DOUBLE, ship_type INTEGER, "
        "length_m DOUBLE, sog DOUBLE, nav_status INTEGER, draught DOUBLE, destination VARCHAR)"
    )
    for r in snaps.itertuples():
        ais.execute(
            "INSERT INTO ais_snapshots VALUES (?,?,NULL,NULL,NULL,?,?,NULL,NULL,?,NULL,NULL,NULL)",
            [r.snapshot_ts.to_pydatetime(), r.mmsi, r.lat, r.lon, r.sog],
        )
    last2 = snaps[snaps.mmsi == 2].snapshot_ts.max().to_pydatetime()
    last50 = snaps[snaps.mmsi == 50].snapshot_ts.max().to_pydatetime()
    stale_id = _event_id("spoof", 2, last2, 0)  # what the pre-fix detector stored
    events = pd.DataFrame(
        {
            "event_id": [stale_id, genuine_id, "nodata"],
            "mmsi": [2, 50, 999],
            "start_ts": [last2, last50, last50],
        }
    )
    assert cleanup_noise.noisy_spoof_ids(events, ais) == {stale_id}


# ---------------------------------------------------------------------------
# serving: events endpoint, feed and the vessel risk score
# ---------------------------------------------------------------------------


@pytest.fixture
def noisy_client(analytics_client):
    import os

    now = datetime.now().replace(microsecond=0)
    conn = duckdb.connect(os.environ["ANALYTICS_DB"])
    rows = [
        ("rrA", now - timedelta(hours=5), "NLRTM", "NLRTM BO"),
        ("rrB", now - timedelta(hours=4), "KRINC@@@@@@@@@@@@C", "KRINC"),
        ("rrC", now - timedelta(hours=3), "AEFJR", "PKQCT"),
    ]
    for eid, ts, old, new in rows:
        conn.execute(
            "INSERT INTO ais_events VALUES (?, 'reroute', 1001, NULL, ?, ?, 25.0, 56.0, "
            "'hormuz', 'tanker', 'Aframax', ?)",
            [eid, ts, ts, json.dumps({"old_destination": old, "new_destination": new})],
        )
    conn.close()
    return analytics_client


def test_events_endpoint_drops_noisy_reroutes(noisy_client):
    r = noisy_client.get("/api/events?type=reroute&days=3")
    assert r.status_code == 200
    assert [e["event_id"] for e in r.json()["events"]] == ["rrC"]


def test_events_limit_is_filled_with_real_events_past_noisy_head(noisy_client):
    # the two newest reroute rows are noise; limit=1 must still return the real one
    r = noisy_client.get("/api/events?type=reroute&days=3&limit=1")
    assert [e["event_id"] for e in r.json()["events"]] == ["rrC"]


def test_feed_json_reroute_excludes_noise(noisy_client):
    r = noisy_client.get("/api/feed.json?types=reroute&days=3")
    assert r.status_code == 200
    assert "rrA" not in r.text and "rrB" not in r.text
    assert "rrC" in r.text


def test_vessel_behavioral_risk_counts_only_real_reroutes(noisy_client):
    r = noisy_client.get("/api/vessels/1001/behavioral-risk?days=30")
    assert r.status_code == 200
    body = r.json()
    assert body["reroute_count"] == 1
    assert body["behavioral_score"] == 5  # sts_count * 20 + reroute_count * 5, no STS on 1001


def test_vessel_voyages_lists_only_real_reroutes(noisy_client):
    r = noisy_client.get("/api/vessels/1001/voyages?days=30")
    assert r.status_code == 200
    rr = [e for e in r.json()["events"] if e["type"] == "reroute"]
    assert [(e["old_destination"], e["new_destination"]) for e in rr] == [("AEFJR", "PKQCT")]
