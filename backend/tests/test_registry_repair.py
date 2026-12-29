"""Stored-row repair for the Equasis parser bugs fixed on 2026-11-02 and 2026-12-29."""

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
    assert first == {"flag_bracket": 1, "ship_type_bracket": 1, "flag_bool": 2, "class_society": 0}
    before = _values(conn)
    assert not any(repair_parser_damage(conn).values())
    assert _values(conn) == before


def test_repair_parser_damage_empties_a_month_stored_as_class_society(conn):
    conn.execute("UPDATE vessel_registry SET class_society = 'November 2026' WHERE imo = 1")
    conn.execute("UPDATE vessel_registry SET class_society = 'DNV (IACS)' WHERE imo = 2")
    assert repair_parser_damage(conn)["class_society"] == 1
    rows = conn.execute("SELECT imo, class_society FROM vessel_registry WHERE imo < 3").fetchall()
    assert sorted(rows) == [(1, None), (2, "DNV (IACS)")]
