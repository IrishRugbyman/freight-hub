"""The vectorised analytics helpers must give the answers the per-row loops they replaced did.

Each test keeps the original slow algorithm as the oracle and compares on small fixtures that
include the awkward cases (ties, missing values, duplicate timestamps, empty input).
"""

from __future__ import annotations

import json
import random

import numpy as np
import pandas as pd
from app import db
from app.common import laden_by_mmsi
from app.reroutes import (
    REROUTE_DEST_SQL,
    edit_distance,
    edit_distance_at_least,
    real_reroute_counts,
    real_reroutes,
)
from app.routers.analytics_cargo import _largest_draught_steps, _nearest_index


def test_edit_distance_at_least_agrees_with_full_distance_on_random_strings():
    rng = random.Random(7)
    alphabet = "ABCD "
    for _ in range(400):
        a = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 9)))
        b = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 9)))
        for limit in (1, 2, 3, 5):
            assert edit_distance_at_least(a, b, limit) == (edit_distance(a, b) >= limit), (a, b)


def _reroute_rows():
    pairs = [
        ("NLRTM", "SGSIN"),  # real, resolved
        ("ROTTERDAM", "NL RTM"),  # same port
        ("JP CHB OFF", "JP CHB OFFS"),  # unresolved typing, below the edit threshold
        ("ZZ QQQ WWW", "YY PPP EEE"),  # unresolved, far apart
        (None, "SGSIN"),  # no place
        ("SGSIN", "NLRTM"),  # return leg, makes a flap with row 0 inside 6 h
    ]
    base = pd.Timestamp("2026-10-01 00:00")
    rows = []
    for i, (old, new) in enumerate(pairs):
        rows.append(
            {
                "event_id": f"e{i}",
                "mmsi": 111 if i in (0, 5) else 200 + i,
                "start_ts": base + pd.Timedelta(hours=i),
                "details": json.dumps({"old_destination": old, "new_destination": new}),
                "old_destination": old,
                "new_destination": new,
            }
        )
    rows.append(  # malformed document: never a real reroute
        {
            "event_id": "bad",
            "mmsi": 999,
            "start_ts": base,
            "details": "{not json",
            "old_destination": None,
            "new_destination": None,
        }
    )
    return pd.DataFrame(rows)


def test_real_reroutes_extracted_columns_match_parsing_details():
    df = _reroute_rows()
    parsed = real_reroutes(df.drop(columns=["old_destination", "new_destination"]))
    extracted = real_reroutes(df.drop(columns=["details"]))
    assert list(parsed["event_id"]) == list(extracted["event_id"])
    # the flap pair (e0, e5) and every non-change are gone; the far-apart unresolved pair stays
    assert list(extracted["event_id"]) == ["e3"]
    assert real_reroute_counts(df) == {203: 1}


def test_reroute_dest_sql_extracts_strings_and_nulls_the_rest(tmp_path):
    import duckdb

    con = duckdb.connect(str(tmp_path / "t.duckdb"))
    con.execute("CREATE TABLE ais_events (details VARCHAR)")
    docs = [
        json.dumps({"old_destination": "A", "new_destination": "B"}),
        json.dumps({"old_destination": 5, "new_destination": None}),
        "{not json",
    ]
    con.executemany("INSERT INTO ais_events VALUES (?)", [(d,) for d in docs])
    got = con.execute(f"SELECT {REROUTE_DEST_SQL} FROM ais_events").fetchall()
    assert got == [("A", "B"), (None, None), (None, None)]


def test_laden_by_mmsi_empty_when_analytics_db_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYTICS_DB", str(tmp_path / "absent.duckdb"))
    assert db.analytics_db_path() == tmp_path / "absent.duckdb"
    assert laden_by_mmsi() == {}


def _naive_steps(snap: pd.DataFrame, min_change: float) -> list[tuple]:
    """The original per-vessel loop, kept verbatim as the oracle."""
    snap = snap.copy()
    snap["snapshot_ts"] = pd.to_datetime(snap["snapshot_ts"])
    snap["bucket"] = snap["snapshot_ts"].dt.floor("6h")
    out = []
    for mmsi, grp in snap.groupby("mmsi"):
        agg = (
            grp.groupby("bucket")
            .agg(
                d_median=("draught", "median"),
                lat=("lat", "median"),
                lon=("lon", "median"),
                fix_cnt=("draught", "count"),
            )
            .reset_index()
        )
        agg = agg[agg["fix_cnt"] >= 2].sort_values("bucket").reset_index(drop=True)
        if len(agg) < 2:
            continue
        agg["prev_d"] = agg["d_median"].shift(1)
        agg["change"] = agg["d_median"] - agg["prev_d"]
        agg = agg.dropna(subset=["change"])
        if agg.empty:
            continue
        best = agg.loc[agg["change"].abs().idxmax()]
        if abs(float(best["change"])) < min_change:
            continue
        kind = grp["kind"].mode().iloc[0] if not grp["kind"].dropna().empty else None
        seg = grp["segment"].mode().iloc[0] if not grp["segment"].dropna().empty else None
        sl = grp[
            (grp["snapshot_ts"] >= best["bucket"])
            & (grp["snapshot_ts"] < best["bucket"] + pd.Timedelta(hours=6))
        ]
        if not sl.empty and not sl["region"].dropna().empty:
            region = sl["region"].mode().iloc[0]
        else:
            region = grp["region"].mode().iloc[0] if not grp["region"].dropna().empty else None
        out.append(
            (
                int(mmsi),
                kind,
                seg,
                region,
                best["bucket"],
                float(best["prev_d"]),
                float(best["d_median"]),
                float(best["lat"]),
                float(best["lon"]),
            )
        )
    return out


def _snapshots(seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    t0 = pd.Timestamp("2026-10-20 00:00")
    for mmsi in range(1, 31):
        n = int(rng.integers(0, 40))
        kinds = rng.choice(["tanker", "bulk", None], size=n)
        segs = rng.choice(["VLCC", "Suezmax", None], size=n)
        regs = rng.choice(["ara", "med", "gulf", None], size=n)
        level = float(rng.uniform(6, 20))
        for i in range(n):
            if rng.random() < 0.1:
                level = float(rng.uniform(6, 20))  # a step
            rows.append(
                {
                    "mmsi": mmsi,
                    "snapshot_ts": t0 + pd.Timedelta(minutes=int(rng.integers(0, 60 * 24 * 3))),
                    "draught": round(level, 1),
                    "lat": float(rng.uniform(-60, 60)),
                    "lon": float(rng.uniform(-180, 180)),
                    "kind": kinds[i],
                    "segment": segs[i],
                    "region": regs[i],
                }
            )
    return pd.DataFrame(rows).sort_values(["mmsi", "snapshot_ts"]).reset_index(drop=True)


def test_largest_draught_steps_matches_per_vessel_loop():
    for seed in range(5):
        snap = _snapshots(seed)
        for min_change in (0.5, 2.0):
            want = _naive_steps(snap, min_change)
            got = _largest_draught_steps(snap, min_change)
            have = [
                (
                    int(r.mmsi),
                    r.kind if isinstance(r.kind, str) else None,
                    r.segment if isinstance(r.segment, str) else None,
                    r.region if isinstance(r.region, str) else None,
                    r.bucket,
                    float(r.prev_d),
                    float(r.d_median),
                    float(r.lat),
                    float(r.lon),
                )
                for r in got.itertuples(index=False)
            ]
            assert have == want, (seed, min_change)


def test_largest_draught_steps_empty_input_gives_empty_frame():
    snap = _snapshots(0).iloc[0:0]
    assert _largest_draught_steps(snap, 2.0).empty


def test_nearest_index_matches_idxmin_with_ties_and_duplicates():
    ts = pd.to_datetime(
        ["2026-11-01 00:00", "2026-11-01 01:00", "2026-11-01 01:00", "2026-11-01 03:00"]
    )
    arr = ts.to_numpy(dtype="datetime64[ns]")
    series = pd.Series(ts)
    for probe in pd.date_range("2026-10-31 23:00", "2026-11-01 04:00", freq="15min"):
        want = int((series - probe).abs().idxmin())
        assert _nearest_index(arr, probe) == want, probe
