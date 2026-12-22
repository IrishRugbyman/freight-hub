"""The crew's reported arrival time gets the right year, or none."""

from datetime import datetime

import pytest
from analytics.reported_eta import parse_reported_eta


@pytest.mark.parametrize(
    "raw, as_of, expected",
    [
        ("12-24 06:30", datetime(2026, 12, 22, 5), datetime(2026, 12, 24, 6, 30)),
        ("01-03 00:00", datetime(2026, 12, 22, 5), datetime(2027, 1, 3)),
        ("12-30 18:00", datetime(2027, 1, 2), datetime(2026, 12, 30, 18)),
        ("02-29 12:00", datetime(2028, 2, 20), datetime(2028, 2, 29, 12)),
    ],
    ids=["same year", "next year", "last year", "leap day"],
)
def test_the_year_is_the_nearest_one(raw, as_of, expected):
    assert parse_reported_eta(raw, as_of) == expected


@pytest.mark.parametrize(
    "raw",
    [None, float("nan"), "", "12-24", "00-00 24:60", "12-00 10:00", "12-24 24:00", "12-24 10:60"]
    + ["02-30 10:00", "13-01 10:00", "02-29 12:00"],
)
def test_what_is_not_a_time_gives_none(raw):
    assert parse_reported_eta(raw, datetime(2026, 12, 22)) is None
