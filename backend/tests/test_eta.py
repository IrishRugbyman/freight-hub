"""Phase A True ETA tests: target seeding, arrival miner, scoring harness math.

Uses a seeded temp ais_positions.duckdb with two synthetic-but-real-shaped
approaches (one that reaches a target, one that never does), and a temp analytics
DuckDB. Asserts the miner finds exactly the real arrival and that the harness
error/bias math is correct on an ideal constant-speed straight-line approach
(where naive ETA must equal the true remaining time).
"""

from __future__ import annotations

from datetime import datetime, timedelta

import duckdb
import numpy as np
import pandas as pd
import pytest
from analytics import eta_backtest as bt
from analytics import eta_labels as el
from analytics import eta_routing as rt
from analytics import eta_samples as es

# A custom target at the origin keeps the geometry trivial and decoupled from the
# real chokepoint/port coordinates: at lat 0, 1 deg lon == 60 nm exactly.
_TARGET = {
    "target_id": "test:origin",
    "target_type": "port",
    "name": "origin",
    "lat": 0.0,
    "lon": 0.0,
    "reach_nm": 30.0,
    "is_canal": False,
}

_AIS_SCHEMA = """
CREATE TABLE ais_snapshots (
    snapshot_ts TIMESTAMP, mmsi BIGINT,
    kind VARCHAR, segment VARCHAR, region VARCHAR,
    lat DOUBLE, lon DOUBLE, ship_type INTEGER, length_m DOUBLE,
    sog DOUBLE, nav_status INTEGER, draught DOUBLE, destination VARCHAR,
    PRIMARY KEY (snapshot_ts, mmsi)
);
"""

_T0 = datetime(2026, 6, 20, 0, 0, 0)


def _approach_rows(mmsi, lon_start, lon_step, n, sog, draught):
    """Hourly fixes along the equator moving east toward lon 0 at `sog` knots."""
    rows = []
    for i in range(n):
        lon = lon_start + lon_step * i
        rows.append(
            (
                _T0 + timedelta(hours=i),
                mmsi,
                "tanker",
                "VLCC",
                None,
                0.0,
                lon,
                80,
                330,
                sog,
                0,
                draught,
                None,
            )
        )
    return rows


@pytest.fixture
def ais_db(tmp_path):
    db = tmp_path / "ais_positions.duckdb"
    conn = duckdb.connect(str(db))
    conn.execute(_AIS_SCHEMA)
    # Vessel 1: 12 kn straight in, 11 hourly fixes lon -2.0 -> 0.0 (12 nm/h),
    # arrival at the origin (lon 0). draught 18 of a 18 m max => laden.
    v1 = _approach_rows(1001, -2.0, 0.2, 11, 12.0, 18.0)
    # Vessel 2: loiters 120 nm west (lon -2.0) the whole time => never arrives.
    v2 = [
        (
            _T0 + timedelta(hours=i),
            1002,
            "tanker",
            "VLCC",
            None,
            0.0,
            -2.0,
            80,
            330,
            0.5,
            0,
            10.0,
            None,
        )
        for i in range(11)
    ]
    conn.executemany("INSERT INTO ais_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", v1 + v2)
    conn.close()
    return db


def _ais_query_for(db):
    def q(sql, params=None):
        c = duckdb.connect(str(db), read_only=True)
        try:
            return c.execute(sql, params or []).df()
        finally:
            c.close()

    return q


@pytest.fixture
def analytics_conn(tmp_path):
    conn = duckdb.connect(str(tmp_path / "freight_analytics.duckdb"))
    conn.execute(el.ETA_SCHEMA)
    yield conn
    conn.close()


# ---------------------------------------------------------------------------
# Target seeding
# ---------------------------------------------------------------------------


def test_build_targets_chokepoints_and_canals():
    targets = el.build_targets()
    ids = {t["target_id"] for t in targets}
    # All 9 chokepoints present.
    for cp in el._CHOKEPOINTS:
        assert f"cp:{cp}" in ids
    # Only Suez + Panama are flagged as canals.
    canals = {t["target_id"] for t in targets if t["is_canal"]}
    assert canals == {"cp:suez", "cp:panama"}
    # Reach is positive everywhere.
    assert all(t["reach_nm"] > 0 for t in targets)


def test_chokepoints_anchored_to_real_gates():
    # Each chokepoint target sits on its published gate coordinate (a fact, not a
    # basin centroid) with the uniform transit-capture reach.
    by_id = {t["target_id"]: t for t in el.build_targets()}
    for cp, (lat, lon) in el._CHOKEPOINT_GATES.items():
        t = by_id[f"cp:{cp}"]
        assert (t["lat"], t["lon"]) == (lat, lon)
        assert t["reach_nm"] == el._CHOKEPOINT_CAPTURE_NM


def test_ports_deduped_but_chokepoints_exempt():
    targets = el.build_targets()
    ports = [t for t in targets if t["target_type"] == "port"]
    # Ports are mutually de-duped...
    for i, a in enumerate(ports):
        for b in ports[i + 1 :]:
            d = el.haversine_nm(a["lat"], a["lon"], b["lat"], b["lon"])
            assert d >= el._TARGET_DEDUPE_NM, f"{a['target_id']} ~ {b['target_id']} = {d:.1f} nm"
    # ...but a chokepoint near a port (e.g. Singapore gate vs Singapore anchorage)
    # is intentionally NOT de-duped - they are distinct ETA targets.
    assert "cp:singapore_malacca" in {t["target_id"] for t in targets}
    assert any(t["target_id"].startswith("zone:singapore") for t in targets)


# ---------------------------------------------------------------------------
# Arrival miner
# ---------------------------------------------------------------------------


def test_miner_finds_the_real_arrival(ais_db, analytics_conn):
    n = el.mine_arrivals(analytics_conn, _ais_query_for(ais_db), targets=[_TARGET])
    assert n == 1  # vessel 1 arrives; vessel 2 never reaches the radius
    row = analytics_conn.execute(
        "SELECT mmsi, target_id, min_dist_nm, laden, approach_start_ts, arrival_ts "
        "FROM eta_arrivals"
    ).fetchone()
    mmsi, target_id, min_dist, laden, start_ts, arr_ts = row
    assert mmsi == 1001
    assert target_id == "test:origin"
    assert min_dist < 1.0  # closest approach is the origin itself
    assert laden is True  # draught 18 == max 18
    assert start_ts < arr_ts  # approach precedes arrival
    # Arrival is the last (lon 0) fix at T0 + 10h.
    assert arr_ts == _T0 + timedelta(hours=10)


def test_miner_idempotent(ais_db, analytics_conn):
    q = _ais_query_for(ais_db)
    el.mine_arrivals(analytics_conn, q, targets=[_TARGET])
    el.mine_arrivals(analytics_conn, q, targets=[_TARGET])
    assert analytics_conn.execute("SELECT count(*) FROM eta_arrivals").fetchone()[0] == 1


def test_laden_uses_global_max_draught_not_per_approach(tmp_path, analytics_conn):
    # A ballast VLCC arrives at 12 m draught but has historically loaded to 22 m.
    # Per-approach max (12) would wrongly read laden; the global max (22) reads
    # ballast (12/22 = 0.55 <= 0.65). Two history fixes far away set the max.
    db = tmp_path / "ais_positions.duckdb"
    conn = duckdb.connect(str(db))
    conn.execute(_AIS_SCHEMA)
    approach = []
    for i in range(11):
        approach.append(
            (
                _T0 + timedelta(hours=i),
                2001,
                "tanker",
                "VLCC",
                None,
                0.0,
                -2.0 + 0.2 * i,
                80,
                330,
                12.0,
                0,
                12.0,
                None,
            )
        )
    # Laden history elsewhere (outside the target radius) at 22 m draught.
    history = [
        (
            _T0 - timedelta(days=10),
            2001,
            "tanker",
            "VLCC",
            None,
            40.0,
            40.0,
            80,
            330,
            13.0,
            0,
            22.0,
            None,
        ),
        (
            _T0 - timedelta(days=9),
            2001,
            "tanker",
            "VLCC",
            None,
            40.0,
            40.0,
            80,
            330,
            13.0,
            0,
            22.0,
            None,
        ),
    ]
    conn.executemany(
        "INSERT INTO ais_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", approach + history
    )
    conn.close()

    el.mine_arrivals(analytics_conn, _ais_query_for(db), targets=[_TARGET])
    laden = analytics_conn.execute("SELECT laden FROM eta_arrivals WHERE mmsi = 2001").fetchone()[0]
    assert laden is False  # ballast: 12 m against a 22 m design proxy


def test_cross_check_chokepoints(analytics_conn):
    # Seed a chokepoint arrival + a transit_events row for the same vessel/strait;
    # the cross-check should report perfect agreement (rel_diff 0).
    analytics_conn.execute(
        "INSERT OR REPLACE INTO eta_targets VALUES "
        "('cp:hormuz','chokepoint','hormuz',26.57,56.25,30.0,false)"
    )
    analytics_conn.execute(
        "INSERT OR REPLACE INTO eta_arrivals VALUES (3001,'cp:hormuz',?,5.0,'VLCC',true,?,NULL)",
        [_T0, _T0 - timedelta(hours=3)],
    )
    analytics_conn.execute(
        "CREATE TABLE IF NOT EXISTS transit_events ("
        "mmsi BIGINT, chokepoint VARCHAR, entered_ts TIMESTAMP, exited_ts TIMESTAMP, "
        "direction VARCHAR, kind VARCHAR, segment VARCHAR, laden BOOLEAN)"
    )
    analytics_conn.execute(
        "INSERT INTO transit_events VALUES (3001,'hormuz',?,?,'outbound','tanker','VLCC',true)",
        [_T0 - timedelta(hours=2), _T0 - timedelta(hours=1)],
    )
    df = el.cross_check_chokepoints(analytics_conn)
    hormuz = df[df["cp"] == "hormuz"].iloc[0]
    assert hormuz["eta_vessels"] == 1
    assert hormuz["transit_vessels"] == 1
    assert hormuz["rel_diff"] == 0.0


# ---------------------------------------------------------------------------
# Scoring harness
# ---------------------------------------------------------------------------


def test_harness_math_on_ideal_approach(ais_db, analytics_conn):
    q = _ais_query_for(ais_db)
    # Seed the target row (build_samples joins eta_targets) + mine arrivals.
    analytics_conn.execute(
        "INSERT OR REPLACE INTO eta_targets VALUES (?,?,?,?,?,?,?)",
        [
            _TARGET["target_id"],
            _TARGET["target_type"],
            _TARGET["name"],
            _TARGET["lat"],
            _TARGET["lon"],
            _TARGET["reach_nm"],
            _TARGET["is_canal"],
        ],
    )
    el.mine_arrivals(analytics_conn, q, targets=[_TARGET])

    samples = bt.build_samples(analytics_conn, q)
    assert not samples.empty
    # One voyage, samples at decreasing remaining time, all underway.
    assert samples["voyage_id"].nunique() == 1
    assert (samples["sog"] >= bt._MIN_SOG_KN).all()
    assert (samples["remaining_h"] > 0).all()

    metrics = bt.score(
        samples, bt.naive_eta_fn, model="naive", run_ts=datetime(2026, 6, 25, 0, 0, 0)
    )
    overall = metrics[(metrics["lead_bucket"] == "all") & (metrics["target_type"] == "all")]
    assert len(overall) == 1
    # Constant-speed straight-line approach => naive ETA == true remaining.
    assert overall.iloc[0]["med_abs_err_h"] < 0.25
    assert abs(overall.iloc[0]["bias_h"]) < 0.25
    # Naive baseline has no interval.
    assert np.isnan(overall.iloc[0]["interval_coverage"])


def test_lead_bucket_edges():
    assert bt.lead_bucket(0.0) == "0-6h"
    assert bt.lead_bucket(5.9) == "0-6h"
    assert bt.lead_bucket(6.0) == "6-12h"
    assert bt.lead_bucket(23.9) == "12-24h"
    assert bt.lead_bucket(47.0) == "24-48h"
    assert bt.lead_bucket(100.0) == "48h+"


def test_lead_buckets_vectorized_matches_scalar():
    vals = [0.0, 5.9, 6.0, 23.9, 47.0, 100.0, float("nan")]
    out = list(bt.lead_buckets(vals))
    assert out[:-1] == [bt.lead_bucket(v) for v in vals[:-1]]
    assert out[-1] == "0-6h"  # nan falls into the first bucket, never crashes


def test_metric_rows_emit_dual_basis():
    # A scored frame with predictions far from actuals so the two bucketings differ.
    scored = pd.DataFrame(
        {
            "remaining_h": [1.0, 5.0, 30.0, 60.0],
            "pred_h": [1.0, 2.0, 3.0, 4.0],  # every prediction lands in the 0-6h bucket
            "err_h": [0.0, -3.0, -27.0, -56.0],
            "target_type": ["port", "port", "chokepoint", "chokepoint"],
            "covered": [float("nan")] * 4,
        }
    )
    rows = pd.DataFrame(bt._metric_rows(scored, "physics_v1", datetime(2026, 6, 25)))
    bases = set(rows["lead_basis"])
    assert bases == {"all", "actual", "predicted"}
    # Overall rollup is single and basis-independent.
    overall = rows[(rows["lead_bucket"] == "all") & (rows["target_type"] == "all")]
    assert len(overall) == 1 and overall.iloc[0]["lead_basis"] == "all"
    # By predicted lead every row is in 0-6h; by actual they spread across buckets.
    act = rows[(rows["lead_basis"] == "actual") & (rows["target_type"] == "all")]
    pred = rows[(rows["lead_basis"] == "predicted") & (rows["target_type"] == "all")]
    assert set(pred["lead_bucket"]) == {"0-6h"}
    assert set(act["lead_bucket"]) == {"0-6h", "24-48h", "48h+"}


def test_ensure_lead_basis_migration_preserves_history(tmp_path):
    db = tmp_path / "legacy.duckdb"
    conn = duckdb.connect(str(db))
    # Create the OLD four-column-PK schema and seed two runs of history.
    conn.execute(
        "CREATE TABLE eta_model_metrics (run_ts TIMESTAMP, model VARCHAR, lead_bucket VARCHAR, "
        "target_type VARCHAR, n INTEGER, med_abs_err_h DOUBLE, bias_h DOUBLE, mape DOUBLE, "
        "p90_abs_err_h DOUBLE, interval_coverage DOUBLE, "
        "PRIMARY KEY (run_ts, model, lead_bucket, target_type))"
    )
    conn.execute(
        "INSERT INTO eta_model_metrics VALUES "
        "('2026-06-25', 'physics_v1', 'all', 'all', 10, 1.0, 0.0, 0.1, 2.0, 0.8), "
        "('2026-06-25', 'physics_v1', '0-6h', 'all', 5, 0.5, 0.1, 0.1, 1.0, 0.7)"
    )
    bt._ensure_lead_basis(conn)
    cols = [d[0] for d in conn.execute("SELECT * FROM eta_model_metrics LIMIT 0").description]
    assert "lead_basis" in cols
    # History preserved, tagged: overall -> 'all', per-bucket -> 'actual'.
    got = dict(conn.execute("SELECT lead_bucket, lead_basis FROM eta_model_metrics").fetchall())
    assert got == {"all": "all", "0-6h": "actual"}
    # Idempotent: a second call is a no-op.
    bt._ensure_lead_basis(conn)
    assert conn.execute("SELECT count(*) FROM eta_model_metrics").fetchone()[0] == 2
    conn.close()


def test_voyage_split_no_leakage():
    # Two voyages, several samples each; a split must keep each voyage whole.
    import pandas as pd

    df = pd.DataFrame(
        {
            "voyage_id": [1, 1, 1, 2, 2, 2],
            "remaining_h": [1, 2, 3, 1, 2, 3],
        }
    )
    train, test = bt.voyage_split(df, test_frac=0.5, seed=1)
    train_ids = set(train["voyage_id"])
    test_ids = set(test["voyage_id"])
    assert train_ids.isdisjoint(test_ids)
    assert train_ids | test_ids == {1, 2}


# ---------------------------------------------------------------------------
# Phase B: sea-route distance + cache
# ---------------------------------------------------------------------------


def test_snap_cell_centres_and_keys():
    # A 0.25deg cell snaps to its centre; two nearby fixes share a cell, a fix in
    # the next cell does not.
    assert rt.snap_cell(0.10, 0.10) == (0.125, 0.125)
    assert rt.cell_key(0.10, 0.10) == rt.cell_key(0.20, 0.05)
    assert rt.cell_key(0.10, 0.10) != rt.cell_key(0.40, 0.10)
    # Negative coordinates floor toward the lower cell.
    assert rt.snap_cell(-0.10, -0.10) == (-0.125, -0.125)


def test_routing_avoids_landmass():
    # A real searoute path from the Gulf of Oman to Rotterdam must round Arabia and
    # transit Suez - far longer than the great circle that cuts across land.
    target = {"target_id": "port:rotterdam", "lat": 51.96, "lon": 4.10}
    nm, method = rt._route_once(25.12, 56.36, target)  # Fujairah approach
    gc = el.haversine_nm(25.12, 56.36, 51.96, 4.10)
    assert method == rt.METHOD_SEAROUTE
    assert nm > gc * 1.5  # sea route is far longer than the straight line


def test_route_cache_hit_returns_identical_and_persists(analytics_conn):
    target = {"target_id": "cp:suez", "lat": 30.50, "lon": 32.34}
    cache = rt.RouteCache(analytics_conn)
    nm1, m1 = cache.distance(25.12, 56.36, target)
    nm2, m2 = cache.distance(25.20, 56.30, target)  # same 0.25deg cell -> cache hit
    assert (nm1, m1) == (nm2, m2)
    assert cache.misses == 1 and cache.hits == 1
    cache.flush()
    # A fresh cache loads the persisted value with no further routing.
    cache2 = rt.RouteCache(analytics_conn)
    nm3, m3 = cache2.distance(25.12, 56.36, target)
    assert (nm3, m3) == (nm1, m1)
    assert cache2.misses == 0 and cache2.hits == 1


def test_route_cache_routes_again_when_the_target_has_moved(analytics_conn):
    old = {"target_id": "dest:GIGIB", "lat": 18.0, "lon": -63.0}
    new = {"target_id": "dest:GIGIB", "lat": 36.14, "lon": -5.35}
    cache = rt.RouteCache(analytics_conn)
    far, _ = cache.distance(36.1, -5.0, old)
    cache.flush()
    near, _ = rt.RouteCache(analytics_conn).distance(36.1, -5.0, new)
    assert far > 2000 and near < 60


def test_route_cache_distrusts_a_reported_destination_routed_before_coordinates_were_kept(
    analytics_conn,
):
    analytics_conn.execute(
        "CREATE TABLE eta_route_cache (from_cell VARCHAR, target_id VARCHAR, route_dist_nm DOUBLE, "
        "method VARCHAR, computed_ts TIMESTAMP, PRIMARY KEY (from_cell, target_id))"
    )
    cell = rt.cell_key(36.1, -5.0)
    for tid in ("dest:GIGIB", "cp:gibraltar"):
        analytics_conn.execute(
            "INSERT INTO eta_route_cache VALUES (?, ?, 2614, 'searoute', now()::TIMESTAMP)",
            [cell, tid],
        )
    cache = rt.RouteCache(analytics_conn)
    at = {"lat": 36.14, "lon": -5.35}
    assert cache.distance(36.1, -5.0, at | {"target_id": "dest:GIGIB"})[0] < 60
    assert cache.distance(36.1, -5.0, at | {"target_id": "cp:gibraltar"})[0] == 2614


def test_route_falls_back_to_great_circle_when_searoute_unavailable(monkeypatch):
    # When searoute cannot be imported, every row degrades to great-circle and is
    # flagged 'gc' - the build still produces a populated table.
    monkeypatch.setattr(rt, "_searoute", lambda: None)
    target = {"target_id": "cp:suez", "lat": 30.50, "lon": 32.34}
    nm, method = rt._route_once(25.12, 56.36, target)  # _route_once takes a cell centre directly
    assert method == rt.METHOD_GC
    assert abs(nm - el.haversine_nm(25.12, 56.36, 30.50, 32.34)) < 1e-6


def test_route_never_shorter_than_great_circle(monkeypatch):
    # A searoute snapping artifact that returns less than the great circle is
    # clamped up to the physical floor (a sea route is never shorter than gc).
    class _Stub:
        @staticmethod
        def searoute(o, d):
            return {"properties": {"length": 1.0}}  # absurdly short (km)

    monkeypatch.setattr(rt, "_searoute", lambda: _Stub)
    target = {"target_id": "cp:suez", "lat": 30.50, "lon": 32.34}
    nm, method = rt._route_once(25.12, 56.36, target)
    gc = el.haversine_nm(25.12, 56.36, 30.50, 32.34)
    assert method == rt.METHOD_SEAROUTE
    assert nm == gc  # clamped to the great-circle floor


def test_enrich_and_persist_samples_roundtrip(ais_db, analytics_conn):
    # End-to-end: mine the test arrival, build samples, enrich with routes, persist.
    q = _ais_query_for(ais_db)
    analytics_conn.execute(
        "INSERT OR REPLACE INTO eta_targets VALUES (?,?,?,?,?,?,?)",
        [
            _TARGET["target_id"],
            _TARGET["target_type"],
            _TARGET["name"],
            _TARGET["lat"],
            _TARGET["lon"],
            _TARGET["reach_nm"],
            _TARGET["is_canal"],
        ],
    )
    el.mine_arrivals(analytics_conn, q, targets=[_TARGET])
    samples = bt.build_samples(analytics_conn, q)
    assert {"obs_lat", "obs_lon", "arrival_ts"}.issubset(samples.columns)

    enriched = es.enrich_routes(analytics_conn, samples)
    assert "route_dist_nm" in enriched.columns
    # Underway fixes are routed (>= great-circle by the snap-correction invariant);
    # any non-underway fix is left NULL (not routed) - here all fixes are underway.
    routed = enriched[enriched["route_dist_nm"].notna()]
    assert not routed.empty
    assert (routed["route_dist_nm"] >= routed["gc_dist_nm"] - 1e-6).all()
    assert routed["route_method"].isin([rt.METHOD_SEAROUTE, rt.METHOD_GC]).all()

    n = es.persist_samples(analytics_conn, enriched)
    assert n == len(enriched) > 0
    cols = {r[1] for r in analytics_conn.execute("PRAGMA table_info('eta_samples')").fetchall()}
    # Phase C feature columns exist (created now), even though unpopulated.
    assert {"sog_trail6h", "service_speed", "dest_queue_h", "approach_bearing"} <= cols


def test_route_eta_fn_uses_route_distance():
    # route_eta_fn divides the sea-route distance by SOG; falls back to gc if the
    # row was never routed.
    assert bt.route_eta_fn({"sog": 10.0, "route_dist_nm": 100.0, "gc_dist_nm": 50.0}) == 10.0
    assert bt.route_eta_fn({"sog": 10.0, "route_dist_nm": float("nan"), "gc_dist_nm": 50.0}) == 5.0
    assert np.isnan(bt.route_eta_fn({"sog": 0.0, "route_dist_nm": 100.0, "gc_dist_nm": 50.0}))


# ---------------------------------------------------------------------------
# Phase C - physics ETA (effective speed, queue, intervals) + features
# ---------------------------------------------------------------------------


def test_effective_speed_prefers_instantaneous_with_fallbacks():
    from quant_lib.freight import effective_speed, service_speed

    # Instantaneous SOG is the primary estimate (best per the arrival backtest).
    assert effective_speed(12.0, 9.0, "Capesize") == pytest.approx(12.0)
    # Falls back to trailing speed when the instantaneous reading is missing/zero.
    assert effective_speed(0.0, 9.0, "Capesize") == pytest.approx(9.0)
    # Last-resort fallback is the segment cruise prior (never nan for a vessel we
    # know the segment of) - used only when no observed speed exists at all.
    assert effective_speed(None, None, "VLCC") == pytest.approx(service_speed("VLCC"))
    # Clamped to a physical ceiling even with an absurd reading.
    assert effective_speed(99.0, None, "VLCC") <= 22.0


def test_physics_eta_monotonic_and_queue_adds_time():
    from quant_lib.freight import physics_eta, queue_wait

    base = physics_eta(120.0, 12.0)  # 10 h
    assert base == pytest.approx(10.0)
    # Farther target -> later ETA; slower speed -> later ETA.
    assert physics_eta(240.0, 12.0) > base
    assert physics_eta(120.0, 6.0) > base
    # A canal staging wait pushes the ETA out; a port adds nothing.
    assert physics_eta(120.0, 12.0, queue_wait(True, 20.0, "cp:suez")) > base
    assert queue_wait(True, 20.0, "cp:suez") > 0.0
    assert queue_wait(True, 500.0, "cp:suez") == 0.0  # out of the staging band
    assert queue_wait(False, 5.0, "zone:rotterdam") == 0.0  # not a canal


def test_initial_bearing_cardinal_directions():
    from quant_lib.freight import initial_bearing

    assert initial_bearing(0.0, 0.0, 10.0, 0.0) == pytest.approx(0.0, abs=1e-6)  # due north
    assert initial_bearing(0.0, 0.0, 0.0, 10.0) == pytest.approx(90.0, abs=1e-6)  # due east


def test_add_physics_features_service_speed_and_canal_queue():
    import pandas as pd

    from quant_lib.freight import SEGMENT_SERVICE_SPEED

    df = pd.DataFrame(
        {
            "segment": ["Capesize", "Capesize", "VLCC"],
            "laden": [True, False, None],
            "is_canal": [True, False, True],
            "route_dist_nm": [20.0, 20.0, 500.0],  # canal in-band, port, canal out-of-band
            "gc_dist_nm": [20.0, 20.0, 500.0],
            "target_id": ["cp:suez", "zone:rotterdam", "cp:suez"],
        }
    )
    es._add_physics_features(df)
    # Laden runs slower than ballast for the same segment.
    assert df["service_speed"].iloc[0] < df["service_speed"].iloc[1]
    assert df["service_speed"].iloc[1] == pytest.approx(SEGMENT_SERVICE_SPEED["Capesize"] * 1.02)
    # Canal queue only inside the staging band; port + far-canal get none.
    assert df["dest_queue_h"].iloc[0] > 0.0
    assert df["dest_queue_h"].iloc[1] == 0.0
    assert df["dest_queue_h"].iloc[2] == 0.0


def test_interval_model_offsets_ordered_and_cover():
    import numpy as np
    import pandas as pd
    from analytics import eta_physics as ph

    # Build samples whose actual remaining brackets the physics prediction with a
    # known spread, so the fitted P10/P90 offsets must straddle zero and cover ~80%.
    rng = np.random.default_rng(0)
    n = 2000
    route = rng.uniform(50, 150, n)
    sog = np.full(n, 10.0)
    p50_est = route / 10.0  # physics with eff ~ sog here
    actual = p50_est + rng.normal(0, 5, n)
    df = pd.DataFrame(
        {
            "remaining_h": actual,
            "route_dist_nm": route,
            "gc_dist_nm": route,
            "sog": sog,
            "sog_trail6h": sog,
            "segment": "Small",
            "laden": True,
            "is_canal": False,
            "target_id": "zone:rotterdam",
        }
    )
    iv = ph.IntervalModel().fit(df)
    assert iv.fitted
    lo, hi = iv.offsets(10.0)
    assert lo < 0 < hi  # low offset negative, high positive
    fn = ph.make_physics_fn(iv)
    res = [fn(r) for r in df.to_dict("records")]
    covered = np.mean(
        [
            r["low"] <= a <= r["high"]
            for r, a in zip(res, actual, strict=True)
            if isinstance(r, dict)
        ]
    )
    assert 0.7 <= covered <= 0.9  # ~80% in-sample coverage
    # low never implies a negative ETA.
    assert all(r["low"] >= 0.0 for r in res if isinstance(r, dict))


def test_build_samples_populates_phase_c_features(ais_db, analytics_conn):
    # The straight-in vessel's fixes carry trailing speed, draught, and a bearing
    # toward the origin target (due west -> ~270 deg).
    q = _ais_query_for(ais_db)
    analytics_conn.execute(
        "INSERT OR REPLACE INTO eta_targets VALUES (?,?,?,?,?,?,?)",
        [
            _TARGET["target_id"],
            _TARGET["target_type"],
            _TARGET["name"],
            _TARGET["lat"],
            _TARGET["lon"],
            _TARGET["reach_nm"],
            _TARGET["is_canal"],
        ],
    )
    el.mine_arrivals(analytics_conn, q, targets=[_TARGET])
    samples = bt.build_samples(analytics_conn, q)
    assert {"sog_trail6h", "draught", "approach_bearing"}.issubset(samples.columns)
    v1 = samples[samples["mmsi"] == 1001]
    assert not v1.empty
    assert (v1["draught"] == 18.0).all()
    # Vessel approaches the origin from the west (negative lon), so it heads east:
    # bearing ~90 deg. (Fixes move from lon -2 toward 0.)
    assert v1["approach_bearing"].dropna().between(80, 100).all()
    assert v1["sog_trail6h"].dropna().between(11, 13).all()


def test_metrics_written_to_db(ais_db, analytics_conn):
    q = _ais_query_for(ais_db)
    analytics_conn.execute(
        "INSERT OR REPLACE INTO eta_targets VALUES (?,?,?,?,?,?,?)",
        [
            _TARGET["target_id"],
            _TARGET["target_type"],
            _TARGET["name"],
            _TARGET["lat"],
            _TARGET["lon"],
            _TARGET["reach_nm"],
            _TARGET["is_canal"],
        ],
    )
    el.mine_arrivals(analytics_conn, q, targets=[_TARGET])
    samples = bt.build_samples(analytics_conn, q)
    metrics = bt.score(
        samples, bt.naive_eta_fn, model="naive", run_ts=datetime(2026, 6, 25, 0, 0, 0)
    )
    bt.write_metrics(analytics_conn, metrics)
    n = analytics_conn.execute(
        "SELECT count(*) FROM eta_model_metrics WHERE model = 'naive'"
    ).fetchone()[0]
    assert n == len(metrics) > 0


def test_score_vectorized_matches_row_loop(ais_db, analytics_conn):
    """Vectorized scoring must agree with the original row-by-row ``score()``."""
    from datetime import datetime

    from analytics.eta_backtest import score, score_vectorized
    from analytics.eta_samples import enrich_routes

    q = _ais_query_for(ais_db)
    analytics_conn.execute(
        "INSERT OR REPLACE INTO eta_targets VALUES (?,?,?,?,?,?,?)",
        [
            _TARGET["target_id"],
            _TARGET["target_type"],
            _TARGET["name"],
            _TARGET["lat"],
            _TARGET["lon"],
            _TARGET["reach_nm"],
            _TARGET["is_canal"],
        ],
    )
    el.mine_arrivals(analytics_conn, q, targets=[_TARGET])
    raw = bt.build_samples(analytics_conn, q)
    if raw.empty:
        pytest.skip("no samples for fixture")
    samples = enrich_routes(analytics_conn, raw)

    run_ts = datetime(2026, 1, 1)
    old = score(samples, bt.naive_eta_fn, model="naive", run_ts=run_ts)
    agg, per_tgt = score_vectorized(samples, "naive", run_ts)

    # Both should produce non-empty results with the same row count
    assert not agg.empty
    assert len(agg) == len(old), f"row count mismatch: {len(agg)} vs {len(old)}"

    # Median absolute error should match closely (float ordering may differ by epsilon)
    import numpy as np

    for key in ["med_abs_err_h", "bias_h"]:
        old_val = old[key].dropna().to_numpy()
        new_val = agg[key].dropna().to_numpy()
        if old_val.size and new_val.size:
            assert np.allclose(old_val, new_val, atol=1e-6), f"{key} mismatch"

    # Per-target list should be non-empty when samples exist
    assert len(per_tgt) > 0


def test_score_vectorized_by_target_written_to_db(ais_db, analytics_conn):
    """score_vectorized per-target rows are persisted via write_metrics_by_target."""
    from datetime import datetime

    from analytics.eta_backtest import score_vectorized, write_metrics_by_target
    from analytics.eta_samples import enrich_routes

    q = _ais_query_for(ais_db)
    analytics_conn.execute(
        "INSERT OR REPLACE INTO eta_targets VALUES (?,?,?,?,?,?,?)",
        [
            _TARGET["target_id"],
            _TARGET["target_type"],
            _TARGET["name"],
            _TARGET["lat"],
            _TARGET["lon"],
            _TARGET["reach_nm"],
            _TARGET["is_canal"],
        ],
    )
    el.mine_arrivals(analytics_conn, q, targets=[_TARGET])
    raw = bt.build_samples(analytics_conn, q)
    if raw.empty:
        pytest.skip("no samples for fixture")
    samples = enrich_routes(analytics_conn, raw)

    run_ts = datetime(2026, 1, 1)
    _, per_tgt = score_vectorized(samples, "naive", run_ts)
    assert per_tgt, "expected per-target rows from fixture"
    write_metrics_by_target(analytics_conn, per_tgt)
    n = analytics_conn.execute(
        "SELECT count(*) FROM eta_metrics_by_target WHERE model = 'naive'"
    ).fetchone()[0]
    assert n == len(per_tgt) > 0


def test_score_baselines_csv_export_gated(monkeypatch):
    """Committed baseline CSVs are a frozen reference, not hourly-moving output.

    The hourly analytics job calls ``score_baselines(export_csv=False)`` and must
    persist metrics to ``eta_model_metrics`` (the live scoreboard) without rewriting
    the git-tracked ``baselines/*.csv`` files. Only a deliberate standalone run
    (``export_csv=True``) refreshes that reference snapshot.
    """
    import pandas as pd

    # Non-empty sentinel; the scoring pipeline is stubbed so its content is irrelevant.
    samples = pd.DataFrame({"x": [1, 2, 3]})
    monkeypatch.setattr(
        bt, "voyage_test_mask", lambda s, test_frac, seed: np.array([True, False, True])
    )

    class _DummyInterval:
        fitted = True

        def fit(self, _):
            return self

    monkeypatch.setattr(es, "IntervalModel", _DummyInterval)

    metrics = pd.DataFrame({"model": ["naive"], "n": [1]})
    monkeypatch.setattr(bt, "score_vectorized", lambda *a, **k: (metrics, [{"t": 1}]))

    written, exported = [], []
    monkeypatch.setattr(bt, "write_metrics", lambda conn, m: written.append("agg"))
    monkeypatch.setattr(bt, "write_metrics_by_target", lambda conn, m: written.append("tgt"))
    monkeypatch.setattr(bt, "export_baseline", lambda m, name: exported.append(name))

    # Hourly path: metrics persisted, no CSV churn.
    es.score_baselines(None, samples, export_csv=False)
    assert written, "metrics must always be persisted to the DB"
    assert exported == [], "hourly job must not rewrite committed baseline CSVs"

    # Deliberate standalone path: refreshes all three frozen reference snapshots.
    exported.clear()
    es.score_baselines(None, samples, export_csv=True)
    assert exported == ["naive", "naive+route", "physics_v1"]
