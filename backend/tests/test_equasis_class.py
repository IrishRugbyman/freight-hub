"""The class society read from an Equasis page: known by its table header, never a date."""

from app.equasis import _parse

_COMPANIES = (
    "<table><tr><th>IMO</th><th>Role</th><th>Name of company</th></tr>"
    "<tr><td>1</td><td>Registered owner</td><td>OCEAN OWNER LTD</td></tr></table>"
)
_CLASS = (
    "<table><tr><th>Classification society</th><th>Date</th><th>Status</th></tr>"
    "<tr><td>DNV (IACS)</td><td>01/02/2020</td><td>Delivered</td></tr></table>"
)
_OTHER = (
    "<table><tr><th>Date of record</th><th>Area</th></tr>"
    "<tr><td>November 2026</td><td>North Sea</td></tr></table>"
)


def test_class_society_is_read_from_the_second_table():
    assert _parse(_COMPANIES + _CLASS + _OTHER, 1)["class_society"] == "DNV (IACS)"


def test_class_society_is_found_by_header_when_another_table_comes_first():
    assert _parse(_COMPANIES + _OTHER + _CLASS, 1)["class_society"] == "DNV (IACS)"


def test_page_without_class_table_gives_no_class_society():
    page = _parse(_COMPANIES + _OTHER, 1)
    assert "class_society" not in page
    assert page["owner"] == "OCEAN OWNER LTD"
