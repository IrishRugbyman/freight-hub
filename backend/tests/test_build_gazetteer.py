"""The gazetteer build: where a port's coordinates are allowed to come from."""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from scripts.build_gazetteer import build_rows, parse_coordinates


def _rec(country="GB", location="SOU", function="1--4----", coords="", name="Southampton"):
    return {
        "Country": country,
        "Location": location,
        "Function": function,
        "Coordinates": coords,
        "Name": name,
        "NameWoDiacritics": name,
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("5155N 00430E", (51.9167, 4.5)),
        ("3345S 01825W", (-33.75, -18.4167)),
        ("0000N 00000E", (0.0, 0.0)),
    ],
)
def test_parse_coordinates_hemispheres(raw, expected):
    assert parse_coordinates(raw) == pytest.approx(expected, abs=1e-4)


@pytest.mark.parametrize("raw", ["", None, "garbage", "5160N 00430E", "9130N 00430E"])
def test_parse_coordinates_blank_or_out_of_range_is_none(raw):
    assert parse_coordinates(raw) is None


def test_build_rows_prefers_official_coordinates():
    seaports = {"GBSOU": {"coordinates": [10.0, 10.0]}}
    rows = build_rows([_rec(coords="5054N 00124W")], seaports)
    assert rows[0]["coord_source"] == "unlocode"
    assert rows[0]["lat"] == pytest.approx(50.9, abs=1e-3)


def test_build_rows_fills_from_seaports_as_lon_lat():
    rows = build_rows([_rec()], {"GBSOU": {"coordinates": [-1.4, 50.9]}})
    assert (rows[0]["lat"], rows[0]["lon"], rows[0]["coord_source"]) == (50.9, -1.4, "sea-ports")


def test_build_rows_never_borrows_a_same_name_port():
    namesake = _rec(country="BM", location="SOU", coords="3215N 06451W")
    rows = build_rows([_rec(), namesake], {})
    assert [r["locode"] for r in rows] == ["BMSOU"]


def test_build_rows_skips_a_location_that_is_not_a_port():
    assert build_rows([_rec(function="--3-----", coords="5054N 00124W")], {}) == []


def test_committed_gazetteer_records_a_known_source_for_every_row():
    path = Path(__file__).resolve().parents[1] / "analytics" / "data" / "unlocode_seaports.csv"
    with open(path, newline="") as f:
        sources = {r["coord_source"] for r in csv.DictReader(f)}
    assert sources == {"unlocode", "sea-ports"}
