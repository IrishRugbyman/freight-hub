"""Twins of one line folded together, and the capacity lost since 2021."""

from __future__ import annotations

from datetime import date

import pytest
from app.pipeline_catalogue import TWINS, lost_capacity, merge_twins
from app.schemas import PipelineEvent, PipelineSegment


def _row(id_, **kw):
    return {"id": id_, "name": id_.upper(), "route_json": None, "owner": None, **kw}


def test_merge_twins_keeps_first_and_borrows_only_what_it_lacks():
    got = merge_twins(
        [
            _row("btc", owner="BP"),
            _row("other"),
            _row(TWINS["btc"], route_json="R", owner="someone else"),
        ]
    )
    assert [r["id"] for r in got] == ["btc", "other"]
    assert (got[0]["route_json"], got[0]["owner"]) == ("R", "BP")
    assert got[0]["merged_ids"] == [TWINS["btc"]]
    assert got[0]["also_listed_as"] == [TWINS["btc"].upper()]
    assert got[1]["merged_ids"] == []


def test_merge_twins_fills_a_gap_pandas_wrote_as_nan():
    got = merge_twins([_row("btc", route_json=float("nan")), _row(TWINS["btc"], route_json="R")])
    assert got[0]["route_json"] == "R"


def test_merge_twins_twin_alone_is_not_lost():
    assert [r["id"] for r in merge_twins([_row(TWINS["btc"])])] == [TWINS["btc"]]


def test_twins_no_id_is_used_twice():
    ids = [*TWINS, *TWINS.values()]
    assert len(ids) == len(set(ids))


def _pipe(name, state="offline", commodity="gas", year=2000, events=()):
    return PipelineSegment(
        id=name,
        name=name,
        commodity=commodity,
        physical_state=state,
        from_country="RU",
        to_country="DE",
        in_service=year,
        events=[PipelineEvent(**e) for e in events],
    )


SINCE = date(2021, 1, 1)


def test_lost_capacity_counts_one_outage_once_at_its_own_size():
    two = [
        {"start": "2022-05-12", "capacity_bcm_yr": 33.0},
        {"start": "2022-06-12", "capacity_bcm_yr": 30.0},
    ]
    got = lost_capacity([_pipe("yamal", events=two)], SINCE)
    assert (got["gas_bcm_yr"], got["oil_mbd"]) == (33.0, 0.0)
    assert got["counted"] == ["yamal"]


@pytest.mark.parametrize(
    "pipe",
    [
        _pipe("closed long ago", events=[{"start": "2020-12-31", "capacity_bcm_yr": 9.0}]),
        _pipe("never opened", year=None, events=[{"start": "2022-09-26", "capacity_bcm_yr": 55.0}]),
        _pipe("no size", events=[{"start": "2022-10-24"}]),
        _pipe(
            "over", events=[{"start": "2022-01-01", "end": "2022-02-01", "capacity_bcm_yr": 5.0}]
        ),
        _pipe("no event"),
    ],
    ids=lambda p: p.name,
)
def test_lost_capacity_names_the_offline_lines_it_leaves_out(pipe):
    got = lost_capacity([pipe], SINCE)
    assert (got["gas_bcm_yr"], got["counted"], got["left_out"]) == (0, [], [pipe.name])


def test_lost_capacity_ignores_reduced_lines_and_splits_oil_from_gas():
    e = [{"start": "2021-01-01", "capacity_mbd": 0.5, "capacity_bcm_yr": 99.0}]
    got = lost_capacity(
        [_pipe("oil", commodity="oil", events=e), _pipe("slow", state="reduced", events=e)], SINCE
    )
    assert (got["gas_bcm_yr"], got["oil_mbd"], got["left_out"]) == (0, 0.5, [])
