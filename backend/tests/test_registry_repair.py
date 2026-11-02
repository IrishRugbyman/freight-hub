"""Stored-row repair for the two Equasis parser bugs fixed on 2026-11-02."""

import duckdb
import pytest
from registry.crawl import _SCHEMA, repair_parser_damage


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    c.execute(_SCHEMA)
    rows = [
        (1, "Portugal (MAR", "Bunkering Tanker (LNG"),
        (2, "Mozambique False", "Bulk Carrier"),
        (3, "MALI FALSE", None),
        (4, "Norway (NIS)", "Oil Products Tanker"),  # already correct
        (5, "Liberia", "Crude Oil Tanker"),
        (6, None, None),
    ]
    c.executemany("INSERT INTO vessel_registry (imo, flag, ship_type) VALUES (?, ?, ?)", rows)
    yield c
    c.close()


def _values(conn):
    rows = conn.execute("SELECT imo, flag, ship_type FROM vessel_registry ORDER BY imo").fetchall()
    return {imo: (flag, st) for imo, flag, st in rows}


def test_repair_parser_damage_restores_brackets_and_drops_bool(conn):
    repair_parser_damage(conn)
    assert _values(conn) == {
        1: ("Portugal (MAR)", "Bunkering Tanker (LNG)"),
        2: ("Mozambique", "Bulk Carrier"),
        3: ("MALI", None),
        4: ("Norway (NIS)", "Oil Products Tanker"),
        5: ("Liberia", "Crude Oil Tanker"),
        6: (None, None),
    }


def test_repair_parser_damage_is_idempotent(conn):
    first = repair_parser_damage(conn)
    assert first == {"flag_bracket": 1, "ship_type_bracket": 1, "flag_bool": 2}
    before = _values(conn)
    assert repair_parser_damage(conn) == {"flag_bracket": 0, "ship_type_bracket": 0, "flag_bool": 0}
    assert _values(conn) == before
