"""The daily brief: robust deviation, ranking, coverage gating and the stored result.

Each test pins one rule. The statistics tests use hand-computed expectations (see
``test_baseline_stats_hand_computed``); the stage tests seed a deterministic world
(``brief_world``) whose baseline has a non-zero MAD, so a z-score is never degenerate.
"""

from __future__ import annotations

import json
import math
from datetime import timedelta

import numpy as np
import pytest
from analytics import brief
from analytics.brief import (
    Baseline,
    BriefContext,
    CoverageVerdict,
    ItemSeries,
    WindowCoverage,
    assess_coverage,
    baseline_stats,
    count_sigma_floor,
    deviation,
    judge_item,
    rank_items,
)
from brief_world import (
    AS_OF,
    DAYS,
    insert_rows,
    new_db,
    per_day,
    seed_events,
    seed_feed,
    seed_queue,
    seed_transits,
    standard_feed,
)

# ---------------------------------------------------------------------------
# statistics
# ---------------------------------------------------------------------------


def test_baseline_stats_hand_computed():
    # Sorted: 18 19 20 21 22 -> median 20, |dev| = 2 1 0 1 2 -> MAD 1, sigma 1.4826.
    b = baseline_stats([22, 18, 20, 19, 21], sigma_floor=0.1)
    assert b == Baseline(20.0, pytest.approx(1.4826), 5)


def test_baseline_stats_one_outlier_does_not_move_the_median_or_sigma():
    # The robustness the choice of median/MAD is for: a mean/std baseline would be wrecked.
    clean = baseline_stats([18, 19, 20, 21, 22, 20, 19], sigma_floor=0.1)
    dirty = baseline_stats([18, 19, 20, 21, 22, 20, 19, 0, 400], sigma_floor=0.1)
    assert dirty.median == pytest.approx(clean.median, abs=1.0)
    assert dirty.sigma < 3 * clean.sigma


def test_baseline_stats_floor_applies_when_mad_is_zero():
    b = baseline_stats([5, 5, 5, 5], sigma_floor=2.0)
    assert b.sigma == 2.0


def test_baseline_stats_empty_and_nan_are_none():
    assert baseline_stats([], 1.0) is None
    assert baseline_stats([float("nan")], 1.0) is None


def test_deviation_signs_delta_and_z():
    b = Baseline(20.0, 2.0, 28)
    assert deviation(8.0, b) == (-12.0, -6.0)
    assert deviation(26.0, b) == (6.0, 3.0)


def test_count_sigma_floor_is_poisson_and_at_least_one():
    assert count_sigma_floor(0.0) == 1.0
    assert count_sigma_floor(100.0) == 10.0


# ---------------------------------------------------------------------------
# coverage
# ---------------------------------------------------------------------------

FULL = WindowCoverage(24, 1440.0)


def test_coverage_healthy_window_passes():
    v = assess_coverage(FULL, [FULL] * 28)
    assert v.ok and v.reason is None
    assert v.ratio == pytest.approx(1.0)
    assert all(v.usable)


def test_coverage_missing_hours_fails_with_cadence_reason():
    v = assess_coverage(WindowCoverage(17, 1000.0), [FULL] * 28)
    assert not v.ok
    assert "17 of 24 hourly buckets" in v.reason


def test_coverage_one_missing_hour_is_tolerated():
    # 23/24 clears CADENCE_MIN (22/24): a single dropped bucket is not an outage.
    assert assess_coverage(WindowCoverage(23, 1380.0), [FULL] * 28).ok


def test_coverage_thin_feed_fails_with_ratio_reason():
    v = assess_coverage(WindowCoverage(24, 600.0), [FULL] * 28)
    assert not v.ok
    assert v.ratio == pytest.approx(600 / 1440)
    assert "0.42x" in v.reason


def test_coverage_outage_baseline_windows_are_unusable_and_do_not_drag_the_reference():
    outage = [WindowCoverage(0, 0.0)] * 12 + [WindowCoverage(10, 500.0)] * 2
    base = outage + [FULL] * 14
    v = assess_coverage(FULL, base)
    assert v.usable == (False,) * 14 + (True,) * 14
    # Judged against the 14 clean windows, not against a median pulled to ~0 by the outage.
    assert v.ratio == pytest.approx(1.0)
    assert v.ok


def test_coverage_no_usable_baseline_is_not_ok():
    v = assess_coverage(FULL, [WindowCoverage(0, 0.0)] * 28)
    assert not v.ok and v.ratio is None
    assert "no usable baseline" in v.reason


# ---------------------------------------------------------------------------
# judging and ranking
# ---------------------------------------------------------------------------


def _ctx(ok=True, reason=None, region=None):
    usable = (True,) * 28
    verdict = CoverageVerdict(ok, 1.0, 1.0, reason, usable)
    starts = tuple(AS_OF - timedelta(days=k, hours=24) for k in range(29))
    return BriefContext(starts, verdict, region or {})


def _series(cur, base=20, kind="transits", **kw):
    vals = [cur] + [per_day(base, k) for k in range(1, 29)]
    return ItemSeries(kind, "gibraltar", "gibraltar transits", "transits", vals, **kw)


def test_judge_signal_down_with_hand_computed_z():
    # Baseline wobble over k=1..28 has median 20 and MAD 1 (counted by hand), so the scaled
    # MAD is 1.4826 and the Poisson floor sqrt(20) = 4.4721 is what binds: z = -16 / 4.4721.
    item = judge_item(_series(4), _ctx())
    assert item.status == "signal" and item.direction == "down"
    assert item.baseline_median == 20.0
    assert item.delta == -16.0
    assert item.z == pytest.approx(-16.0 / math.sqrt(20))
    assert item.n_baseline == 28


def test_judge_normal_inside_the_band():
    assert judge_item(_series(21), _ctx()).status == "normal"


def test_judge_large_z_with_tiny_raw_delta_is_not_a_signal():
    # Quiet series: median 0, MAD 0, floor sigma 1. A +2 is z=2 anyway; make the floor tiny
    # via a flat baseline of 1 with sigma_floor 0.1: z = 15 but delta 1.5 < MIN_DELTA.
    s = ItemSeries("transits", "x", "x", "transits", [2.5] + [1.0] * 28, sigma_floor=0.1)
    item = judge_item(s, _ctx())
    assert abs(item.z) > brief.SIGNAL_Z
    assert item.status == "normal"


def test_judge_thin_feed_is_coverage_never_signal():
    item = judge_item(_series(4), _ctx(ok=False, reason="AIS feed thin"))
    assert item.status == "coverage" and item.reason == "AIS feed thin"
    assert item.direction is None


def test_judge_region_collapse_is_coverage():
    region = {"gibraltar": (10.0,) + (1000.0,) * 28}  # heard at 1% of the usual
    item = judge_item(_series(4, region="gibraltar"), _ctx(region=region))
    assert item.status == "coverage"
    assert "cannot tell" in item.reason
    assert item.cov_region == pytest.approx(0.01)


def test_judge_region_never_heard_in_the_baseline_is_unjudged_not_a_surge():
    # A receiver that came online last week: the region has no baseline window in which it was
    # heard at all, so its zero-transit history is absence of coverage, not of ships.
    region = {"gibraltar": (500.0,) + (10.0,) * 28}  # every baseline day below MIN_REGION_BASE
    item = judge_item(_series(4, region="gibraltar"), _ctx(region=region))
    assert item.status == "no_baseline" and item.n_baseline == 0


def test_judge_region_surge_is_coverage_not_a_move():
    region = {"gibraltar": (5000.0,) + (1000.0,) * 28}  # heard at 5x its usual: coverage grew
    item = judge_item(_series(30, region="gibraltar"), _ctx(region=region))
    assert item.status == "coverage" and "not comparable" in item.reason
    assert item.cov_region == pytest.approx(5.0)


def test_judge_region_baseline_uses_only_the_windows_the_region_was_heard_in():
    region = {"gibraltar": (1000.0,) + (1000.0,) * 10 + (0.0,) * 18}  # heard the last 10 days only
    vals = [20.0] + [20.0] * 10 + [0.0] * 18
    s = ItemSeries("transits", "gibraltar", "x", "transits", vals, region="gibraltar")
    item = judge_item(s, _ctx(region=region))
    assert item.n_baseline == 10 and item.baseline_median == 20.0


def test_judge_short_history_is_no_baseline():
    s = _series(4, first_seen=AS_OF - timedelta(days=10))
    item = judge_item(s, _ctx())
    assert item.status == "no_baseline"
    assert item.n_baseline < brief.MIN_BASELINE_DAYS
    assert "usable baseline days" in item.reason


def test_judge_unmeasurable_current_value_is_no_baseline():
    s = ItemSeries("laden_share", "x", "x", "laden share", [None] + [0.6] * 28, sigma_floor=0.03)
    assert judge_item(s, _ctx()).status == "no_baseline"


def test_rank_orders_signal_by_abs_z_then_normal_then_unjudged_then_coverage():
    ctx = _ctx()
    mk = lambda key, cur: judge_item(  # noqa: E731
        ItemSeries("transits", key, key, "t", [cur] + [per_day(20, k) for k in range(1, 29)]), ctx
    )
    small, big, calm = mk("a_small", 14), mk("b_big", 5), mk("c_calm", 21)
    cov = judge_item(_series(4), _ctx(ok=False, reason="r"))
    nob = judge_item(_series(4, first_seen=AS_OF - timedelta(days=3)), ctx)
    order = [i.key for i in rank_items([cov, calm, nob, small, big])]
    assert order[:3] == ["b_big", "a_small", "c_calm"]
    assert order[3:] == ["gibraltar", "gibraltar"]
    assert [i.status for i in rank_items([cov, calm, nob, small, big])][3:] == [
        "no_baseline",
        "coverage",
    ]


# ---------------------------------------------------------------------------
# the stage against a seeded world
# ---------------------------------------------------------------------------


def _items(res):
    return {(i.kind, i.key): i for i in res.items}


def _world(tmp_path, **kw):
    conn = new_db(tmp_path / "a.duckdb")
    standard_feed(conn)
    seed_transits(conn, "gibraltar", 20, now_count=kw.get("gibraltar_now"))
    seed_transits(conn, "dover_channel", 12)
    return conn


def test_stage_ranks_the_transit_drop_first(tmp_path):
    conn = _world(tmp_path, gibraltar_now=4)
    seed_queue(conn, "rotterdam", 10)
    res = brief.compute_brief(conn, AS_OF)
    assert res.verdict.ok
    first = res.items[0]
    assert (first.kind, first.key, first.status, first.direction) == (
        "transits",
        "gibraltar",
        "signal",
        "down",
    )
    assert first.value == 4.0 and first.baseline_median == 20.0
    assert first.z == pytest.approx(-16.0 / math.sqrt(20))
    it = _items(res)
    assert it[("transits", "dover_channel")].status == "normal"
    assert it[("queue", "rotterdam")].status == "normal"


def test_stage_transit_fragments_of_one_transit_count_once(tmp_path):
    # The hourly job stores an ongoing transit as overlapping closed fragments; counting rows
    # would triple this window. Add two overlapping fragments to a single current transit.
    conn = _world(tmp_path, gibraltar_now=20)
    t0 = AS_OF - timedelta(hours=3)
    for shift in (0, 1, 2):
        e = t0 + timedelta(hours=shift)
        conn.execute(
            "INSERT INTO transit_events VALUES (999001, 'gibraltar', ?, ?, 'northbound', 'tanker', "
            "'VLCC', true)",
            [e, e + timedelta(hours=2)],
        )
    assert _items(brief.compute_brief(conn, AS_OF))[("transits", "gibraltar")].value == 21.0


def test_stage_queue_signal_up(tmp_path):
    conn = _world(tmp_path)
    seed_queue(conn, "rotterdam", 10, now_count=25)
    q = _items(brief.compute_brief(conn, AS_OF))[("queue", "rotterdam")]
    assert q.status == "signal" and q.direction == "up"
    assert q.value == pytest.approx(25.0)


def test_stage_collector_outage_in_window_suppresses_instead_of_flagging_a_drop(tmp_path):
    # Collector down for the 7 hours before as_of: the gibraltar count falls to 4 because nobody
    # was listening. The same drop with a healthy feed is a signal (test above).
    conn = new_db(tmp_path / "a.duckdb")
    cut = AS_OF.replace(minute=0) - timedelta(hours=7)
    seed_feed(
        conn, dict.fromkeys(("gibraltar", "dover_channel"), (30, 20, 10)), skip=lambda h: h > cut
    )
    seed_transits(conn, "gibraltar", 20, now_count=4)
    res = brief.compute_brief(conn, AS_OF)
    assert not res.verdict.ok
    s = _items(res)[("transits", "gibraltar")]
    assert s.status == "coverage"
    assert "hourly buckets" in s.reason
    assert res.items[0].status == "coverage" and all(i.status == "coverage" for i in res.items)


def test_stage_collector_restart_thinning_suppresses(tmp_path):
    # The last 12 hours heard at 40%: a restart emptying the vessel dict, not fewer ships.
    conn = new_db(tmp_path / "a.duckdb")
    cut = AS_OF.replace(minute=0) - timedelta(hours=12)
    seed_feed(
        conn,
        dict.fromkeys(("gibraltar", "dover_channel"), (30, 20, 10)),
        scale=lambda h: 0.4 if h > cut else 1.0,
    )
    seed_transits(conn, "gibraltar", 20, now_count=4)
    res = brief.compute_brief(conn, AS_OF)
    assert not res.verdict.ok
    assert "AIS feed thin" in res.verdict.reason
    assert _items(res)[("transits", "gibraltar")].status == "coverage"


def test_stage_regional_receiver_loss_is_marked_coverage_not_a_real_stop(tmp_path):
    # Dover alone goes quiet in the last 24 h while the rest of the feed is healthy.
    conn = new_db(tmp_path / "a.duckdb")
    window_start = AS_OF - timedelta(hours=24)
    rows = {"gibraltar": (30, 20, 10), "dover_channel": (30, 20, 10), "other": (200, 100, 100)}
    seed_feed(conn, rows)
    conn.execute(
        "UPDATE fleet_density SET laden_count = 0, ballast_count = 1, unknown_count = 0 "
        "WHERE region = 'dover_channel' AND ts > ?",
        [window_start],
    )
    seed_transits(conn, "dover_channel", 12, now_count=1)
    res = brief.compute_brief(conn, AS_OF)
    assert res.verdict.ok  # the feed as a whole is fine
    h = _items(res)[("transits", "dover_channel")]
    assert h.status == "coverage" and "cannot tell" in h.reason
    assert h.cov_region < brief.REGION_COLLAPSE_RATIO


def test_stage_past_outage_days_are_excluded_from_the_baseline(tmp_path):
    # Collector off for windows 7..19 back (the Aug-Sep 2026 outage in miniature): no density
    # and no transits. If those windows counted, n_baseline would be 28 and the median
    # would sag; they must be dropped, leaving 15 clean windows around median 20.
    conn = new_db(tmp_path / "a.duckdb")
    lo, hi = AS_OF - timedelta(days=20), AS_OF - timedelta(days=7)
    seed_feed(
        conn,
        dict.fromkeys(("gibraltar", "dover_channel"), (30, 20, 10)),
        skip=lambda h: lo < h <= hi,
    )
    seed_transits(conn, "gibraltar", 20, now_count=20)
    conn.execute("DELETE FROM transit_events WHERE entered_ts > ? AND entered_ts <= ?", [lo, hi])
    s = _items(brief.compute_brief(conn, AS_OF))[("transits", "gibraltar")]
    assert s.n_baseline == 15  # windows 7..19 back are inside the outage
    assert s.baseline_median == pytest.approx(20.0, abs=1.0)
    assert s.status == "normal"


def test_stage_short_history_is_no_baseline_not_a_signal(tmp_path):
    # Only 10 days of everything exists: nothing may be judged.
    conn = new_db(tmp_path / "a.duckdb")
    seed_feed(conn, {"gibraltar": (30, 20, 10)}, days=10)
    seed_transits(conn, "gibraltar", 20, now_count=3, days=10)
    s = _items(brief.compute_brief(conn, AS_OF))[("transits", "gibraltar")]
    assert s.status == "no_baseline"
    assert s.n_baseline < brief.MIN_BASELINE_DAYS


@pytest.mark.parametrize(
    ("days_on_feed", "status", "n"), [(3, "no_baseline", 2), (16, "signal", 15)]
)
def test_stage_days_on_another_feed_are_no_baseline(tmp_path, monkeypatch, days_on_feed, status, n):
    # Twice the usual transits: a move, unless what was usual comes from the feed before.
    monkeypatch.setattr(brief, "FEED_SINCE", AS_OF - timedelta(days=days_on_feed))
    conn = new_db(tmp_path / "a.duckdb")
    seed_feed(conn, {"gibraltar": (30, 20, 10)})
    seed_transits(conn, "gibraltar", 20, now_count=45)
    s = _items(brief.compute_brief(conn, AS_OF))[("transits", "gibraltar")]
    assert (s.status, s.n_baseline) == (status, n)
    if status == "no_baseline":
        assert s.reason == "2 usable baseline days on the new ship feed, 14 needed"


def test_stage_brief_from_before_the_feed_change_keeps_its_baseline(tmp_path, monkeypatch):
    monkeypatch.setattr(brief, "FEED_SINCE", AS_OF - timedelta(hours=5))
    conn = new_db(tmp_path / "a.duckdb")
    seed_feed(conn, {"gibraltar": (30, 20, 10)})
    seed_transits(conn, "gibraltar", 20)
    s = _items(brief.compute_brief(conn, AS_OF))[("transits", "gibraltar")]
    assert s.n_baseline == 28


def test_stage_laden_share_shift_is_a_signal(tmp_path):
    conn = new_db(tmp_path / "a.duckdb")
    floor_as_of = AS_OF.replace(minute=0, second=0)
    rows = []
    for h in brief_hours():
        k = (floor_as_of - h) // timedelta(days=1)
        laden = 60 if k == 0 else 36 + per_day(0, k)  # 80% laden now, ~60% (+-) before
        rows.append((h, "gibraltar", "tanker", "VLCC", laden, 24, 0))
    insert_rows(conn, "fleet_density", rows)
    ls = _items(brief.compute_brief(conn, AS_OF))[("laden_share", "gibraltar")]
    assert ls.status == "signal" and ls.direction == "up"
    assert ls.value == pytest.approx(60 / 84)
    assert ls.baseline_median == pytest.approx(36 / 60, abs=0.02)


def brief_hours():
    from brief_world import hours

    return hours()


def test_stage_events_use_the_serve_time_noise_filters(tmp_path):
    conn = _world(tmp_path)
    seed_events(conn, "gap", 4)
    # 25 restart-cohort gaps sharing one start_ts in the current window, no ``others_heard``:
    # exactly what /api/events drops. Counting them would turn 4 gaps into a 29-gap storm.
    t = AS_OF - timedelta(hours=2)
    conn.executemany(
        "INSERT INTO ais_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                f"coh{i:04d}",
                "gap",
                900_000 + i,
                None,
                t,
                t,
                25.0,
                56.0,
                "hormuz",
                "tanker",
                "VLCC",
                '{"silence_hours":7}',
            )
            for i in range(25)
        ],
    )
    # Same-port "reroutes" ("NLRTM" -> "NLRTM BO") are not reroutes.
    seed_events(conn, "reroute", 3)
    conn.executemany(
        "INSERT INTO ais_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                f"rr{i:04d}",
                "reroute",
                800_000 + i,
                None,
                t,
                t,
                25.0,
                56.0,
                "hormuz",
                "tanker",
                "VLCC",
                json.dumps({"old_destination": "NLRTM", "new_destination": "NLRTM BO"}),
            )
            for i in range(10)
        ],
    )
    it = _items(brief.compute_brief(conn, AS_OF))
    assert it[("events", "gap")].value == float(per_day(4, 0))
    assert it[("events", "reroute")].value == float(per_day(3, 0))
    assert it[("events", "gap")].status == "normal"


def test_stage_events_count_only_current_definition_gaps(tmp_path):
    # Gaps stored before the 2026-11-02 rewrite have start_ts = the restart snapshot and no
    # ``others_heard``: a different quantity, so they must not feed a baseline for the new one.
    conn = _world(tmp_path)
    seed_events(conn, "gap", 4)
    t = AS_OF - timedelta(hours=2)
    insert_rows(
        conn,
        "ais_events",
        [
            (f"old{i:04d}", "gap", 900_000 + i, None, t - timedelta(minutes=i), t, 25.0, 56.0,
             "hormuz", "tanker", "VLCC", '{"silence_hours":7}')
            for i in range(4)
        ],
    )  # fmt: skip
    assert _items(brief.compute_brief(conn, AS_OF))[("events", "gap")].value == per_day(4, 0)


def test_stage_event_history_before_a_definition_change_is_not_a_baseline(tmp_path):
    # sts ran ~500/day until 3 days ago and ~40/day since (the live table's level shift). With
    # the old level as baseline the new one reads as a collapse; it must be left unjudged.
    conn = _world(tmp_path)
    seed_events(conn, "sts", 40, days=3)
    seed_events(conn, "sts", 500, first_day=3, id_prefix="old")
    s = _items(brief.compute_brief(conn, AS_OF))[("events", "sts")]
    assert s.status == "no_baseline"
    assert s.n_baseline < brief.MIN_BASELINE_DAYS


def test_stage_event_type_without_history_is_not_reported(tmp_path):
    conn = _world(tmp_path)
    seed_events(conn, "sts", 2)
    it = _items(brief.compute_brief(conn, AS_OF))
    assert ("events", "sts") in it and ("events", "spoof") not in it


def test_stage_empty_database_yields_no_items_and_does_not_raise(tmp_path):
    conn = new_db(tmp_path / "empty.duckdb")
    res = brief.compute_brief(conn, AS_OF)
    assert res.items == []
    assert not res.verdict.ok


# ---------------------------------------------------------------------------
# storing
# ---------------------------------------------------------------------------


def test_store_roundtrip_and_idempotent_rerun(tmp_path):
    conn = _world(tmp_path, gibraltar_now=4)
    brief.run_stage(conn, AS_OF)
    brief.run_stage(conn, AS_OF)  # same pass twice must not duplicate
    assert conn.execute("SELECT count(*) FROM brief_runs").fetchone()[0] == 1
    rows = conn.execute(brief.ITEMS_SQL, [AS_OF]).df()
    assert rows["rank"].tolist() == list(range(1, len(rows) + 1))
    top = rows.iloc[0]
    assert (top["key"], top["status"], top["direction"]) == ("gibraltar", "signal", "down")
    assert json.loads(top["details"])["by_direction"] == {"northbound": 4}
    run = conn.execute(brief.LATEST_RUN_SQL).df().iloc[0]
    assert bool(run["cov_ok"]) and run["n_signal"] == 1
    assert math.isclose(run["cov_ratio"], 1.0, rel_tol=0.01)


def test_store_prunes_history_beyond_the_keep_horizon(tmp_path):
    conn = _world(tmp_path)
    old = AS_OF - timedelta(days=brief.KEEP_DAYS + 3)
    brief.store_brief(conn, brief.compute_brief(conn, old))
    brief.run_stage(conn, AS_OF)
    assert conn.execute("SELECT count(*) FROM brief_runs WHERE as_of = ?", [old]).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM brief_runs").fetchone()[0] == 1


def test_window_geometry_matches_the_seeded_world():
    # The tests rely on window k being (AS_OF - k days - 24 h, AS_OF - k days]; pin it.
    ends = brief.window_ends(AS_OF)
    assert len(ends) == brief.BASELINE_DAYS + 1 == 29 and ends[1] == AS_OF - timedelta(days=1)
    assert len(brief._bucket_hours(AS_OF)) == 24
    assert DAYS > brief.BASELINE_DAYS
    assert np.isclose(sum(per_day(20, k) for k in range(10)), 200)


# ---------------------------------------------------------------------------
# the build stage
# ---------------------------------------------------------------------------


@pytest.fixture
def build_env(tmp_path, monkeypatch):
    """A real AIS DB (conftest's seeded snapshots) and empty analytics paths for build.run."""
    import duckdb
    from analytics import build
    from conftest import _SCHEMA, _SNAP_SEED

    ais = tmp_path / "ais_positions.duckdb"
    conn = duckdb.connect(str(ais))
    conn.execute(_SCHEMA)
    conn.executemany(
        "INSERT INTO ais_snapshots (snapshot_ts, mmsi, kind, segment, region, lat, lon, ship_type, length_m, sog, nav_status, draught, destination) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        _SNAP_SEED,
    )
    conn.close()
    live = tmp_path / "freight_analytics.duckdb"
    monkeypatch.setattr(build, "AIS_DB", ais)
    monkeypatch.setattr(build, "ANALYTICS_DB", live)
    monkeypatch.setattr(build, "_ANALYTICS_NEW", tmp_path / "freight_analytics.new.duckdb")
    return build, live


def test_build_runs_the_brief_stage_at_the_watermark(build_env):
    import duckdb

    build, live = build_env
    build.run(skip_derived=True)
    conn = duckdb.connect(str(live), read_only=True)
    wm = conn.execute("SELECT ts FROM meta_watermark WHERE key = 'snapshots'").fetchone()[0]
    runs = conn.execute("SELECT as_of FROM brief_runs").fetchall()
    # An almost empty world: the brief records that it could judge nothing, not a crash.
    assert runs == [(wm,)]
    assert conn.execute("SELECT cov_ok FROM brief_runs").fetchone()[0] is False


def test_a_failing_brief_stage_does_not_cost_the_build_its_promotion(build_env, monkeypatch):
    import duckdb

    build, live = build_env

    def boom(conn, as_of):
        raise RuntimeError("brief exploded")

    monkeypatch.setattr(build, "run_brief_stage", boom)
    build.run(skip_derived=True)
    conn = duckdb.connect(str(live), read_only=True)
    assert (
        conn.execute("SELECT count(*) FROM meta_watermark WHERE key = 'snapshots'").fetchone()[0]
        == 1
    )
    assert conn.execute("SELECT count(*) FROM brief_runs").fetchone()[0] == 0
