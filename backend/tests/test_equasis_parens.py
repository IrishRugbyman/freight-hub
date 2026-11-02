"""Flag text cleanup in the Equasis parser (regression: 'Portugal (MAR' lost its bracket)."""

import pytest
from app.equasis import _clean_flag, _unwrap_parens


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("(Singapore)", "Singapore"),
        ("(Portugal (MAR))", "Portugal (MAR)"),
        ("(Korea (Republic of))", "Korea (Republic of)"),
        ("Portugal (MAR)", "Portugal (MAR)"),  # not wrapped: untouched
        ("(A) and (B)", "(A) and (B)"),  # first bracket closes early: untouched
        ("(unbalanced", "(unbalanced"),
        ("  (Norway (NIS))  ", "Norway (NIS)"),
        ("", ""),
        ("Liberia", "Liberia"),
    ],
)
def test_unwrap_parens_keeps_inner_brackets(raw, expected):
    assert _unwrap_parens(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Mozambique False", "Mozambique"),
        ("MALI FALSE", "MALI"),
        ("Comoros FALSE", "Comoros"),
        ("Liberia", "Liberia"),
        ("Portugal (MAR)", "Portugal (MAR)"),
        ("Falsetown", "Falsetown"),  # only a whole trailing word is cut
    ],
)
def test_clean_flag_drops_trailing_boolean(raw, expected):
    assert _clean_flag(raw) == expected
