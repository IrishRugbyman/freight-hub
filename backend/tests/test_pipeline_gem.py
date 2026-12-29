"""Joining Global Energy Monitor projects to the pipelines the registry already lists."""

from __future__ import annotations

import json
from datetime import date

import pytest
from app import pipeline_gem as g
from app.pipeline_catalogue import TWINS
from loaders.route_geometry import encode

MONTH = date(2026, 10, 1)
ENDS = [0.0, 0.0, 0.0, 4.0]  # 445 km apart


def _line(*lons, lat=0.0):
    return [[lat, lon] for lon in lons]


GOOD = _line(*(i / 10 for i in range(41)))  # one point every 11 km
FEW = _line(0, 0.5, 4)


def _project(pid="P1", line=GOOD, kind="route", km=445.0, **kw):
    route = json.dumps([encode(line)]) if line else None
    base = {"project_id": pid, "tracker": "ggit", "name": "A Pipeline", "segment": None}
    base |= {"commodity": "gas", "status": "operating", "countries": '["CN"]', "owner": "GEM owner"}
    base |= {"capacity_bcm_yr": 9.0, "capacity_mbd": None, "in_service": 2001, "wiki_url": "w"}
    base |= {"length_km": km, "route_kind": kind, "route": route, "release_month": MONTH}
    return base | kw


def _row(id_="x", **kw):
    base = dict(zip(("start_lat", "start_lon", "end_lat", "end_lon"), ENDS, strict=True))
    base |= {"physical_state": "flowing", "status_source": "gem", "length_km": 445}
    return {"id": id_, "name": id_, **base, **kw}


@pytest.fixture
def matched(monkeypatch):
    monkeypatch.setattr(g, "MATCHES", {"x": {"gem": ["P1"], "sections": ["P2"]}})


# --- Which line is drawn ------------------------------------------------------


def _drawn(projects=(), old=None, ends=ENDS, km=445.0, id_="x"):
    got = g.choose_route(id_, list(projects), old, ends, km)
    return got["geometry"], got.get("route_source")


def test_route_real_gem_route_wins_over_a_plausible_old_one():
    assert _drawn([_project()], [GOOD]) == ("route", g.GEM_CREDIT)


def test_route_drawn_over_a_part_only_is_rough():
    part = _project(line=GOOD[:20])  # 211 of 445 km
    assert _drawn([part]) == ("sketch", g.GEM_CREDIT)
    assert _drawn([part], km=None) == ("route", g.GEM_CREDIT)
    assert g.others({"P1": part}, [])[0]["geometry"] == "sketch"


def test_route_old_one_wins_over_a_rough_gem_line_only_if_it_can_be_the_pipeline():
    rough = [_project(line=FEW, kind="sketch")]
    assert _drawn(rough, [GOOD]) == ("route", None)
    elsewhere = [_line(*(i / 10 for i in range(41)), lat=1.0)]
    assert _drawn(rough, elsewhere) == ("sketch", g.GEM_CREDIT)


@pytest.mark.parametrize(
    ("old", "km", "fits"),
    [
        ([GOOD], 445.0, True),
        ([GOOD], None, True),
        ([GOOD], 1000.0, False),  # less than 0.6 of the recorded length
        ([GOOD], 250.0, False),  # more than 1.6 times
        ([GOOD[:30]], 445.0, False),  # stops 120 km short of one end
        ([], 445.0, False),
    ],
)
def test_plausible_wants_both_ends_and_the_length(old, km, fits):
    assert g.plausible(old, ENDS, km) is fits


def test_plausible_without_ends_or_length_proves_nothing():
    assert g.plausible([GOOD], None, None) is False
    assert g.plausible([GOOD], None, 445.0) is True


def test_route_falls_back_to_straight_then_site_then_none(monkeypatch):
    assert _drawn() == ("straight", None)
    assert _drawn(ends=None) == ("none", None)
    assert _drawn(ends=[1.0, 2.0, 1.0, 2.0]) == ("none", None)
    monkeypatch.setattr(g, "SITES", {"x": [30.0, -92.0]})
    assert _drawn(ends=None) == ("site", "EIA")


def test_route_kind_of_several_projects_follows_most_of_the_length():
    long, short = _project(km=300.0), _project(km=100.0, kind="straight", line=_line(0, 1))
    assert _drawn([long, short])[0] == "route"
    assert _drawn([short | {"length_km": 900.0}, long])[0] == "straight"


# --- Which status is shown ----------------------------------------------------


def test_status_somebody_read_in_a_report_beats_gem():
    row = _row(physical_state="offline", status_source="press", evidence_text="Hit.")
    got = g.choose_status(row, _project())
    assert (got["physical_state"], got["status_source"]) == ("offline", "report")
    assert got["evidence_text"] == "Hit."


def test_status_bulk_import_takes_the_newer_gem_word():
    got = g.choose_status(_row(), _project(status="retired"))
    assert (got["physical_state"], got["status_source"]) == ("retired", "gem")
    assert got["status_date"] == MONTH


def test_status_without_gem_keeps_the_import_or_says_none():
    assert g.choose_status(_row(), None)["status_source"] == "import"
    us = {"id": "us", "physical_state": "flowing"}
    assert g.choose_status(us, None) == {"physical_state": "unknown", "status_source": "none"}
    assert g.choose_status(us, _project())["physical_state"] == "flowing"


# --- The joined list ----------------------------------------------------------


def test_attach_fills_gaps_and_never_overwrites(matched):
    gem = {"P1": _project()}
    full, empty = g.attach([_row(owner="Ours", capacity_bcm_yr=5.0)], gem), g.attach([_row()], gem)
    assert (full[0]["owner"], full[0]["capacity_bcm_yr"]) == ("Ours", 5.0)
    assert (empty[0]["owner"], empty[0]["capacity_bcm_yr"]) == ("GEM owner", 9.0)
    assert empty[0]["merged_ids"] == ["gem-P1"]


def test_attach_without_gem_data_keeps_every_row(matched):
    got = g.attach([_row()], {})[0]
    assert (got["geometry"], got["status_source"], got["wiki_url"]) == ("straight", "import", None)


def test_choose_status_report_that_cannot_tell_gives_way_to_gem():
    row = _row(physical_state="unknown", status_source="press", evidence_text="Unclear.")
    got = g.choose_status(row, _project(status="cancelled"))
    assert (got["physical_state"], got["status_source"]) == ("cancelled", "gem")
    assert got["evidence_text"] is None
    assert g.choose_status(row, None)["physical_state"] == "unknown"
    planned = {**row, "id": "kirkuk-planned"}
    assert g.choose_status(planned, None)["physical_state"] == "proposed"


def test_attach_keeps_a_reported_line_without_start_year_as_never_run(matched):
    gem = {"P1": _project(in_service=2022)}
    imported, reported = _row(in_service=None), _row(in_service=None, status_source="press")
    assert g.attach([imported], gem)[0]["in_service"] == 2022
    assert g.attach([reported], gem)[0].get("in_service") is None


def test_others_leaves_out_a_matched_project_but_lists_the_sections(matched):
    gem = {p: _project(p) for p in ("P1", "P2", "P3")}
    assert [r["id"] for r in g.others(gem, ["x"])] == ["gem-P2", "gem-P3"]
    # its registry row is gone: the project must not vanish with it
    assert len(g.others(gem, [])) == 3


def test_others_names_countries_and_state():
    p = _project(segment="Phase 2", countries='["TM", "UZ", "CN"]', status="construction")
    row = g.others({"P1": p}, [])[0]
    assert row["name"] == "A Pipeline, Phase 2"
    assert (row["from_country"], row["transit_countries"], row["to_country"]) == (
        "TM",
        '["UZ"]',
        "CN",
    )
    assert row["physical_state"] == "construction"
    whole = _project(segment="SYSTEM/NETWORK ROUTE", countries="[]")
    assert g.others({"P1": whole}, [])[0]["name"] == "A Pipeline"


# --- The committed match file -------------------------------------------------


def test_matches_no_project_belongs_to_two_pipelines():
    own = [p for m in g.MATCHES.values() for p in m.get("gem", [])]
    assert len(own) == len(set(own))


def test_matches_are_on_kept_records_not_on_folded_twins():
    folded = set(TWINS.values())
    assert not folded & (set(g.MATCHES) | set(g.LINES) | set(g.SITES))
