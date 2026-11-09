"""Chunked arrival mining in `eta_labels.mine_arrivals`.

The bug this guards against (the "ratchet" in backend/CLAUDE.md): the miner loaded
every fix inside each target's bbox from 2026-01-01 to now into one pandas frame,
so memory grew with calendar time and the daily derived job was OOM-killed on
2026-10-31 and 2026-11-01 right after the Rotterdam target. The fix reads history
in time slices, pushes the exact ring cut into SQL and carries an open approach
across slice boundaries.

It must not change a single `eta_arrivals` row, so the central tests compare the
chunked result with the whole-history algorithm it replaced, kept here verbatim as
the reference. The fixtures are built so the carry-over is load-bearing: an approach
that straddles a slice boundary, and a gap of more than 24h that must split two calls
(including when the gap itself straddles a boundary).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
import pytest
from analytics import eta_labels as el

_AIS_SCHEMA = """
CREATE TABLE ais_snapshots (
    snapshot_ts TIMESTAMP, mmsi BIGINT,
    kind VARCHAR, segment VARCHAR, region VARCHAR,
    lat DOUBLE, lon DOUBLE, ship_type INTEGER, length_m DOUBLE,
    sog DOUBLE, nav_status INTEGER, draught DOUBLE, destination VARCHAR,
    PRIMARY KEY (snapshot_ts, mmsi)
);
"""

_T0 = datetime(2026, 6, 1, 0, 0, 0)
_TARGET = {
    "target_id": "test:gate",
    "target_type": "port",
    "name": "gate",
    "lat": 0.0,
    "lon": 0.0,
    "reach_nm": 30.0,
    "is_canal": False,
}
_DEG_NM = 60.0  # one degree of longitude on the equator is 60 nm


def _fix(ts: datetime, mmsi: int, lon_nm: float, segment="VLCC", draught=18.0) -> tuple:
    """A fix `lon_nm` nautical miles west (negative) or east of the gate, on the equator."""
    return (
        ts,
        mmsi,
        "tanker",
        segment,
        None,
        0.0,
        lon_nm / _DEG_NM,
        80,
        330.0,
        10.0,
        0,
        draught,
        "GATE",
    )


def _fixtures() -> list[tuple]:
    rows: list[tuple] = []
    # 1001: one approach whose fixes straddle midnight of day 0/1 and day 1/2 (1-day chunks).
    rows += [_fix(_T0 + timedelta(hours=20 + i), 1001, -40.0 + 40.0 * i / 39.0) for i in range(40)]
    # 1002: two calls 30h apart (a gap > 24h splits them); the gap straddles a chunk boundary.
    rows += [_fix(_T0 + timedelta(hours=h), 1002, -10.0 + h) for h in (10, 11, 12)]
    rows += [_fix(_T0 + timedelta(hours=h), 1002, -44.0 + h) for h in (42, 43, 44)]
    # 1003: exactly 24h between qualifying fixes is NOT a split (strict >), across a boundary.
    rows += [_fix(_T0 + timedelta(hours=h), 1003, -5.0 + h) for h in (20, 21)]
    rows += [_fix(_T0 + timedelta(hours=45), 1003, -3.0)]
    # 1004: a single qualifying fix only: dropped (needs 2).
    rows += [_fix(_T0 + timedelta(hours=30), 1004, -2.0)]
    # 1005: stays 35 nm out (inside the 40 nm ring, outside the 30 nm reach): dropped.
    rows += [_fix(_T0 + timedelta(hours=h), 1005, -35.0) for h in (5, 6, 7)]
    # 1006: an exact tie for closest approach at two hours: the first one must win.
    rows += [
        _fix(_T0 + timedelta(hours=22), 1006, -4.0, segment="A", draught=10.0),
        _fix(_T0 + timedelta(hours=23), 1006, 4.0, segment="B", draught=11.0),
        _fix(_T0 + timedelta(hours=26), 1006, -8.0, segment="C", draught=12.0),
        _fix(_T0 + timedelta(hours=27), 1006, 8.0, segment="D", draught=13.0),
    ]
    # 1007: a long stay with far fixes between (never qualifying), then a second call 3 days on.
    rows += [_fix(_T0 + timedelta(hours=h, minutes=30), 1007, -80.0) for h in range(0, 100, 3)]
    rows += [_fix(_T0 + timedelta(hours=h), 1007, -6.0 + (h - 90)) for h in (90, 91, 92)]
    rows += [_fix(_T0 + timedelta(hours=h), 1007, -6.0 + (h - 160)) for h in (160, 161)]
    # Fixes outside the bbox altogether must never matter.
    rows += [_fix(_T0 + timedelta(hours=h), 1008, 600.0) for h in range(6)]
    return rows


@pytest.fixture
def ais_db(tmp_path):
    db = tmp_path / "ais_positions.duckdb"
    conn = duckdb.connect(str(db))
    conn.execute(_AIS_SCHEMA)
    conn.executemany("INSERT INTO ais_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", _fixtures())
    conn.close()
    return db


def _query_for(db, calls: list | None = None):
    def q(sql, params=None):
        if calls is not None:
            calls.append((sql, params))
        c = duckdb.connect(str(db), read_only=True)
        try:
            return c.execute(sql, params or []).df()
        finally:
            c.close()

    return q


def _reference_rows(ais_query, target: dict, since: datetime) -> pd.DataFrame:
    """The pre-fix algorithm (whole history, bbox in SQL, haversine and episodes in pandas)."""
    md = ais_query(
        "SELECT mmsi, max(draught) AS m FROM ais_snapshots "
        "WHERE draught IS NOT NULL AND draught > 0 GROUP BY mmsi"
    )
    max_draught = {int(r.mmsi): float(r.m) for r in md.itertuples()}
    reach = float(target["reach_nm"])
    qualify = reach + el._REACH_MARGIN_NM
    dlat = qualify / 60.0
    dlon = qualify / (60.0 * max(0.1, np.cos(np.radians(target["lat"]))))
    df = ais_query(
        "SELECT mmsi, snapshot_ts, lat, lon, sog, segment, draught "
        "FROM ais_snapshots "
        "WHERE snapshot_ts >= ? "
        "  AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? "
        "ORDER BY mmsi, snapshot_ts",
        [
            since,
            target["lat"] - dlat,
            target["lat"] + dlat,
            target["lon"] - dlon,
            target["lon"] + dlon,
        ],
    )
    df = df.copy()
    df["snapshot_ts"] = pd.to_datetime(df["snapshot_ts"])
    df["dist_nm"] = el.haversine_nm_vec(
        df["lat"].values, df["lon"].values, target["lat"], target["lon"]
    )
    out = []
    near = df[df["dist_nm"] <= qualify]
    gap = pd.Timedelta(hours=el._CALL_GAP_H)
    for mmsi, grp in near.groupby("mmsi", sort=False):
        grp = grp.sort_values("snapshot_ts")
        breaks = (grp["snapshot_ts"].diff() > gap).to_numpy()
        for _, ep in grp.groupby(breaks.cumsum(), sort=False):
            if len(ep) < el._MIN_APPROACH_FIXES:
                continue
            i_min = ep["dist_nm"].values.argmin()
            min_dist = float(ep["dist_nm"].values[i_min])
            if min_dist > reach:
                continue
            arr = ep.iloc[i_min]
            seg = arr.get("segment")
            seg = str(seg) if seg is not None and pd.notna(seg) else None
            dr = arr.get("draught")
            dr = float(dr) if dr is not None and pd.notna(dr) else None
            out.append(
                {
                    "mmsi": int(mmsi),
                    "target_id": target["target_id"],
                    "arrival_ts": arr["snapshot_ts"].to_pydatetime(),
                    "min_dist_nm": round(min_dist, 3),
                    "segment": seg,
                    "laden": el._laden_bool(dr, max_draught.get(int(mmsi)), seg),
                    "approach_start_ts": ep["snapshot_ts"].iloc[0].to_pydatetime(),
                }
            )
    return pd.DataFrame(out)


def _mined(tmp_path, ais_db, chunk_days: float, monkeypatch) -> pd.DataFrame:
    monkeypatch.setattr(el, "_MINE_CHUNK_DAYS", chunk_days)
    conn = duckdb.connect(str(tmp_path / f"a_{chunk_days}.duckdb"))
    try:
        conn.execute(el.ETA_SCHEMA)
        el.mine_arrivals(conn, _query_for(ais_db), targets=[_TARGET])
        return conn.execute(
            "SELECT mmsi, target_id, arrival_ts, min_dist_nm, segment, laden, approach_start_ts "
            "FROM eta_arrivals ORDER BY mmsi, approach_start_ts"
        ).df()
    finally:
        conn.close()


def _frame(df: pd.DataFrame) -> pd.DataFrame:
    out = df.sort_values(["mmsi", "approach_start_ts"]).reset_index(drop=True)
    # The DB round trip yields <NA> where the reference holds None: same meaning.
    out["laden"] = out["laden"].astype(object).where(out["laden"].notna(), None)
    return out


class TestFixtureIsMeaningful:
    def test_reference_finds_the_cases_the_fixture_is_built_for(self, ais_db):
        ref = _frame(_reference_rows(_query_for(ais_db), _TARGET, el._HISTORY_FLOOR))
        by = ref.groupby("mmsi").size().to_dict()
        assert by[1001] == 1  # one long approach
        assert by[1002] == 2  # split by the 30h gap
        assert by[1003] == 1  # exactly 24h is not a split
        assert 1004 not in by and 1005 not in by and 1008 not in by
        assert by[1007] == 2
        tie = ref[ref["mmsi"] == 1006].iloc[0]
        assert tie["segment"] == "A"  # first of the tied closest fixes wins


class TestChunkedEqualsUnchunked:
    @pytest.mark.parametrize("chunk_days", [0.25, 1.0, 1.5, 3.0, 400.0])
    def test_rows_equal_the_whole_history_algorithm(
        self, tmp_path, ais_db, monkeypatch, chunk_days
    ):
        ref = _frame(_reference_rows(_query_for(ais_db), _TARGET, el._HISTORY_FLOOR))
        got = _frame(_mined(tmp_path, ais_db, chunk_days, monkeypatch))
        assert len(ref) > 0
        pd.testing.assert_frame_equal(ref, got, check_dtype=False)

    def test_an_approach_straddling_a_chunk_boundary_is_one_arrival(
        self, tmp_path, ais_db, monkeypatch
    ):
        # 1001 runs 40h across two midnights; with 1-day chunks it spans three chunks.
        got = _mined(tmp_path, ais_db, 1.0, monkeypatch)
        rows = got[got["mmsi"] == 1001]
        assert len(rows) == 1
        assert rows.iloc[0]["approach_start_ts"] < _T0 + timedelta(days=1)
        assert rows.iloc[0]["arrival_ts"] >= _T0 + timedelta(days=1)

    def test_a_gap_over_24h_splits_calls_even_when_it_straddles_a_boundary(
        self, tmp_path, ais_db, monkeypatch
    ):
        got = _mined(tmp_path, ais_db, 1.0, monkeypatch)
        assert len(got[got["mmsi"] == 1002]) == 2

    def test_a_gap_of_exactly_24h_does_not_split_across_a_boundary(
        self, tmp_path, ais_db, monkeypatch
    ):
        got = _mined(tmp_path, ais_db, 1.0, monkeypatch)
        assert len(got[got["mmsi"] == 1003]) == 1


class TestTheScanIsBounded:
    def test_no_single_query_spans_more_than_one_chunk_and_the_ring_is_in_sql(
        self, tmp_path, ais_db, monkeypatch
    ):
        monkeypatch.setattr(el, "_MINE_CHUNK_DAYS", 2.0)
        conn = duckdb.connect(str(tmp_path / "b.duckdb"))
        conn.execute(el.ETA_SCHEMA)
        calls: list = []
        el.mine_arrivals(conn, _query_for(ais_db, calls), targets=[_TARGET])
        conn.close()
        ring = [c for c in calls if "asin" in c[0]]
        assert len(ring) > 1, "expected one ring query per chunk"
        for sql, params in ring:
            assert (params[5] - params[4]) <= timedelta(days=2)
            assert "ship_type" not in sql  # unused column is not fetched
        # Every read of the fixes carries the ring cut: no whole-bbox history load is left.
        fixes = [c for c in calls if c[0].startswith("SELECT mmsi, snapshot_ts, lat, lon")]
        assert fixes and all("asin" in c[0] for c in fixes)
