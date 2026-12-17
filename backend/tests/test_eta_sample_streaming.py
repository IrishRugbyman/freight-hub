"""Stage 7c streams `eta_samples` per arrival chunk; the output must not change.

Before 2026-11-02 stage 7c built the whole sample table as one DataFrame, copied it
for route enrichment, and persisted it from a third copy: 4.88 GB of anon memory on
~7M rows against a 5 GB cap. `eta_samples._stream_samples` now builds, enriches and
persists one chunk at a time, and `eta_backtest._samples_for_chunk` builds columns
instead of one dict per row.

None of that may move a single value, so the reference here is the old pipeline,
reproduced below: the row-wise builder, a whole-frame `build_samples`, a whole-frame
`enrich_routes`, then the whole-frame canal measurement, dest-queue refresh and
persist. The new path must give the same scoring frame (dtypes included) and the same
persisted table. The last two tests break the new path on purpose and require the
comparison to notice.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
import pytest
from analytics import eta_backtest as bt
from analytics import eta_canal_queue as cq
from analytics import eta_labels as el
from analytics import eta_samples as es

from quant_lib.freight.eta import set_measured_staging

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
_TARGETS = [
    {
        "target_id": "test:port",
        "target_type": "port",
        "name": "port",
        "lat": 0.0,
        "lon": 0.0,
        "reach_nm": 30.0,
        "is_canal": False,
    },
    {
        "target_id": "test:canal",
        "target_type": "chokepoint",
        "name": "canal",
        "lat": 0.0,
        "lon": 10.0,
        "reach_nm": 30.0,
        "is_canal": True,
    },
]


def _approach(
    mmsi: int, start: datetime, lon_end: float, speed_kn: float, draught, n: int = 40, lat=0.0
) -> list[tuple]:
    """A run-in from 2 degrees short of `lon_end`, one fix per 20 min, to `lon_end`."""
    rows = []
    for i in range(n):
        lon = lon_end - 2.0 + (2.0 * i / (n - 1))
        sog = None if i == 3 else speed_kn  # a NULL SOG exercises the 0.0 fill
        rows.append(
            (
                start + timedelta(minutes=20 * i),
                mmsi,
                "tanker",
                "VLCC",
                None,
                lat,
                lon,
                80,
                330.0,
                sog,
                0,
                draught,
                "X",
            )
        )
    return rows


@pytest.fixture
def ais_db(tmp_path):
    """Six vessels over five weeks, two targets, so a 7-day chunk width splits them."""
    db = tmp_path / "ais_positions.duckdb"
    conn = duckdb.connect(str(db))
    conn.execute(_AIS_SCHEMA)
    rows = []
    for week, mmsi in enumerate([2001, 2002, 2003, 2004, 2005]):
        rows += _approach(mmsi, _T0 + timedelta(days=7 * week), 0.0, 12.0, 18.0)
    # Canal approaches: slow (loitering) so the measured staging differs from nominal.
    rows += _approach(2006, _T0 + timedelta(days=3), 10.0, 0.4, None)
    rows += _approach(2007, _T0 + timedelta(days=17), 10.0, 0.4, 15.0)
    # A vessel that crawls (SOG under the underway gate) over the same cells as the
    # week-4 vessel, but in the first chunk: its rows are never routed, yet on the
    # whole table they carry the method of a pair that only a later chunk routes.
    rows += _approach(2008, _T0 + timedelta(days=1), 0.0, 0.5, 18.0, lat=0.3)
    rows += _approach(2009, _T0 + timedelta(days=29), 0.0, 12.0, 18.0, lat=0.3)
    conn.executemany("INSERT INTO ais_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.close()
    return db


def _query_for(db):
    def q(sql, params=None):
        c = duckdb.connect(str(db), read_only=True)
        try:
            return c.execute(sql, params or []).df()
        finally:
            c.close()

    return q


def _seeded(path, ais_db):
    conn = duckdb.connect(str(path))
    conn.execute(el.ETA_SCHEMA)
    for t in _TARGETS:
        conn.execute(
            "INSERT OR REPLACE INTO eta_targets VALUES (?,?,?,?,?,?,?)",
            [t["target_id"], t["target_type"], t["name"], t["lat"], t["lon"]]
            + [t["reach_nm"], t["is_canal"]],
        )
    el.mine_arrivals(conn, _query_for(ais_db), targets=_TARGETS)
    assert conn.execute("SELECT count(*) FROM eta_arrivals").fetchone()[0] >= 6
    return conn


@pytest.fixture
def pair(tmp_path, ais_db, monkeypatch):
    """Two identical analytics DBs: one for the old pipeline, one for the new."""
    # One canal transit is enough to measure here (production needs 20).
    monkeypatch.setattr(cq, "_MIN_TRANSITS", 1)
    monkeypatch.setattr(cq, "_MIN_INBAND_FIXES", 1)
    monkeypatch.setattr(bt, "_TRACK_CHUNK_DAYS", 5.0)
    old = _seeded(tmp_path / "old.duckdb", ais_db)
    new = _seeded(tmp_path / "new.duckdb", ais_db)
    set_measured_staging({})
    yield old, new, ais_db
    set_measured_staging({})
    old.close()
    new.close()


# ---------------------------------------------------------------------------
# The pre-2026-11-02 pipeline, kept as the reference.
# ---------------------------------------------------------------------------


def _legacy_rows(chunk: pd.DataFrame, track_by_mmsi: dict) -> list[dict]:
    """The row-wise builder this change replaced (one dict and six `.iloc` per row)."""
    rows: list[dict] = []
    for mmsi, mgrp in chunk.groupby("mmsi", sort=False):
        track = track_by_mmsi.get(int(mmsi))
        if track is None or track.empty:
            continue
        for arr in mgrp.itertuples():
            window = track[
                (track["snapshot_ts"] >= arr.arrival_ts - pd.Timedelta(hours=bt._MAX_LEAD_H))
                & (track["snapshot_ts"] <= arr.arrival_ts)
            ]
            if window.empty:
                continue
            remaining_h = (
                arr.arrival_ts - window["snapshot_ts"]
            ).dt.total_seconds().to_numpy() / 3600.0
            trail_full = window.set_index("snapshot_ts")["sog"].rolling("6h").median().to_numpy()
            bucket = np.floor(remaining_h / bt._SAMPLE_CADENCE_H).astype(int)
            keep = np.concatenate(([True], np.diff(bucket) != 0))
            w = window[keep]
            rem = remaining_h[keep]
            trail = trail_full[keep]
            draught_w = w["draught"].to_numpy()
            gc = bt.haversine_nm_vec(w["lat"].values, w["lon"].values, arr.t_lat, arr.t_lon)
            bearing = bt._bearing_vec(w["lat"].values, w["lon"].values, arr.t_lat, arr.t_lon)
            vid = bt.voyage_id(arr.mmsi, arr.target_id, arr.arrival_ts)
            for j in range(len(w)):
                if rem[j] <= 0:
                    continue
                rows.append(
                    {
                        "voyage_id": vid,
                        "mmsi": int(arr.mmsi),
                        "target_id": arr.target_id,
                        "target_type": arr.target_type,
                        "is_canal": bool(arr.is_canal),
                        "arrival_ts": arr.arrival_ts.to_pydatetime(),
                        "obs_ts": w["snapshot_ts"].iloc[j].to_pydatetime(),
                        "obs_lat": float(w["lat"].iloc[j]),
                        "obs_lon": float(w["lon"].iloc[j]),
                        "remaining_h": float(rem[j]),
                        "gc_dist_nm": float(gc[j]),
                        "sog": float(w["sog"].iloc[j]) if pd.notna(w["sog"].iloc[j]) else 0.0,
                        "sog_trail6h": (float(trail[j]) if pd.notna(trail[j]) else None),
                        "draught": (float(draught_w[j]) if pd.notna(draught_w[j]) else None),
                        "approach_bearing": (float(bearing[j]) if pd.notna(bearing[j]) else None),
                        "segment": (str(arr.segment) if pd.notna(arr.segment) else None),
                        "laden": (bool(arr.laden) if pd.notna(arr.laden) else None),
                        "lead_bucket": bt.lead_bucket(float(rem[j])),
                    }
                )
    return rows


def _legacy_build(conn, q) -> pd.DataFrame:
    arrivals = conn.execute(
        "SELECT a.mmsi, a.target_id, a.arrival_ts, a.approach_start_ts, a.segment, a.laden, "
        "       t.lat AS t_lat, t.lon AS t_lon, t.target_type, t.is_canal "
        "FROM eta_arrivals a JOIN eta_targets t USING (target_id)"
    ).df()
    arrivals["arrival_ts"] = pd.to_datetime(arrivals["arrival_ts"])
    arrivals["approach_start_ts"] = pd.to_datetime(arrivals["approach_start_ts"])
    frames = []
    for chunk in bt._arrival_chunks(arrivals):
        tracks = bt._load_tracks(q, chunk)
        if not tracks:
            continue
        rows = _legacy_rows(chunk, tracks)
        if rows:
            frames.append(pd.DataFrame(rows))
    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]


def _legacy_run(conn, q) -> pd.DataFrame:
    """Whole-frame build, enrich, canal measurement, dest-queue refresh, persist."""
    samples = es.enrich_routes(conn, _legacy_build(conn, q))
    set_measured_staging(cq.run_in_conn(conn, samples))
    es._apply_dest_queue(samples)
    es.persist_samples(conn, samples)
    return samples


def _table(conn) -> pd.DataFrame:
    return conn.execute(
        "SELECT * FROM eta_samples ORDER BY mmsi, target_id, arrival_ts, obs_ts"
    ).df()


# ---------------------------------------------------------------------------
# Equivalence
# ---------------------------------------------------------------------------


def test_fixture_exercises_chunking_canal_and_missing_values(pair):
    # Guard: if the fixture degenerates the equivalence tests below prove nothing.
    old, _new, db = pair
    ref = _legacy_run(old, _query_for(db))
    n_chunks = sum(1 for _ in bt.iter_sample_chunks(old, _query_for(db)))
    assert n_chunks >= 3
    assert ref["is_canal"].any() and not ref["is_canal"].all()
    assert ref["draught"].isna().any() and ref["draught"].notna().any()
    stopped = ref[ref["route_dist_nm"].isna() & ref["route_method"].notna()]
    assert not stopped.empty, "no unrouted row inherits a pair method; backfill is untested"
    assert (
        ref.loc[ref["is_canal"], "dest_queue_h"]
        != ref.loc[~ref["is_canal"], "dest_queue_h"].iloc[0]
    ).any()


def test_chunk_builder_matches_the_row_wise_builder(pair):
    old, _new, db = pair
    q = _query_for(db)
    arrivals = old.execute(
        "SELECT a.mmsi, a.target_id, a.arrival_ts, a.approach_start_ts, a.segment, a.laden, "
        "       t.lat AS t_lat, t.lon AS t_lon, t.target_type, t.is_canal "
        "FROM eta_arrivals a JOIN eta_targets t USING (target_id)"
    ).df()
    arrivals["arrival_ts"] = pd.to_datetime(arrivals["arrival_ts"])
    arrivals["approach_start_ts"] = pd.to_datetime(arrivals["approach_start_ts"])
    for chunk in bt._arrival_chunks(arrivals):
        tracks = bt._load_tracks(q, chunk)
        pd.testing.assert_frame_equal(
            pd.DataFrame(_legacy_rows(chunk, tracks)), bt._samples_for_chunk(chunk, tracks)
        )


def _assert_scoring_frame_equal(ref: pd.DataFrame, got: pd.DataFrame) -> None:
    """The streamed scoring frame is the old one, restricted to the scored columns.

    Label columns are categorical in the streamed frame (memory); they must hold the
    same values as the old string columns.
    """
    assert list(got.columns) == es._SCORE_COLS
    for col in es._CATEGORY_COLS:
        assert isinstance(got[col].dtype, pd.CategoricalDtype)
        got = got.assign(**{col: got[col].astype(ref[col].dtype)})
    # The frame is read back from the table, whose row order carries no meaning.
    key = ["voyage_id", "remaining_h"]
    ref, got = (f.sort_values(key, ignore_index=True) for f in (ref[es._SCORE_COLS], got))
    pd.testing.assert_frame_equal(ref, got)  # values and dtypes


def test_streamed_scoring_frame_and_table_equal_the_whole_frame_pipeline(pair):
    old, new, db = pair
    ref = _legacy_run(old, _query_for(db))
    ref_staging = dict(cq.load_canal_staging(old))
    set_measured_staging({})

    got = es._stream_samples(new, _query_for(db))

    _assert_scoring_frame_equal(ref, got)
    pd.testing.assert_frame_equal(_table(old), _table(new))  # every persisted column
    assert dict(cq.load_canal_staging(new)) == ref_staging
    assert ref_staging, "no canal staging was measured; the refresh path is untested"


def test_streamed_frame_scores_to_the_same_metrics(pair):
    # What the scoreboard publishes must not move: score both frames, compare.
    old, new, db = pair
    ref = _legacy_run(old, _query_for(db))
    set_measured_staging({})
    got = es._stream_samples(new, _query_for(db))
    a = es.score_baselines(old, ref[es._SCORE_COLS])
    b = es.score_baselines(new, got)
    assert not a.empty
    drop = ["run_ts"]
    pd.testing.assert_frame_equal(a.drop(columns=drop), b.drop(columns=drop))


def test_run_in_conn_scores_the_streamed_frame(pair, monkeypatch):
    old, new, db = pair
    ref = _legacy_run(old, _query_for(db))
    set_measured_staging({})
    seen = {}

    def spy(conn, samples, export_csv=False):
        seen["samples"] = samples
        return pd.DataFrame()

    monkeypatch.setattr(es, "score_baselines", spy)
    es.run_in_conn(new, _query_for(db))
    _assert_scoring_frame_equal(ref, seen["samples"])


def test_empty_history_persists_nothing_and_does_not_raise(tmp_path):
    conn = duckdb.connect(str(tmp_path / "e.duckdb"))
    conn.execute(el.ETA_SCHEMA)
    conn.execute(es.ETA_SAMPLES_SCHEMA)
    out = es._stream_samples(conn, lambda *a, **k: pd.DataFrame())
    assert out.empty
    assert conn.execute("SELECT count(*) FROM eta_samples").fetchone()[0] == 0
    conn.close()


# ---------------------------------------------------------------------------
# The comparison must be able to fail
# ---------------------------------------------------------------------------


def _differs(old, new, db, monkeypatch, patch) -> None:
    """Apply a deliberate defect to the streamed path; the comparison must fail."""
    ref = _legacy_run(old, _query_for(db))
    set_measured_staging({})
    patch(monkeypatch)
    got = es._stream_samples(new, _query_for(db))
    with pytest.raises(AssertionError):
        _assert_scoring_frame_equal(ref, got)
        pd.testing.assert_frame_equal(_table(old), _table(new))


def test_comparison_notices_a_wrong_feature_value(pair, monkeypatch):
    old, new, db = pair

    def patch(mp):
        real = bt._bearing_vec
        mp.setattr(bt, "_bearing_vec", lambda *a, **k: real(*a, **k) + 1.0)

    _differs(old, new, db, monkeypatch, patch)


def test_comparison_notices_a_missing_method_backfill(pair, monkeypatch):
    old, new, db = pair
    _differs(
        old,
        new,
        db,
        monkeypatch,
        lambda mp: mp.setattr(es, "_backfill_route_methods", lambda *a, **k: None),
    )


def test_comparison_notices_a_skipped_dest_queue_refresh_in_the_table(pair, monkeypatch):
    old, new, db = pair
    _differs(
        old,
        new,
        db,
        monkeypatch,
        lambda mp: mp.setattr(es, "_refresh_dest_queue", lambda *a, **k: None),
    )


def test_comparison_notices_a_skipped_dest_queue_refresh_in_the_frame(pair, monkeypatch):
    old, new, db = pair

    def patch(mp):
        real = es._apply_dest_queue

        def only_first_time(out):
            if "dest_queue_h" not in out.columns:  # enrichment still creates the column
                real(out)

        mp.setattr(es, "_apply_dest_queue", only_first_time)

    _differs(old, new, db, monkeypatch, patch)
