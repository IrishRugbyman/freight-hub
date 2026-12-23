"""Sanctions list: the parser, the refusal to read "nothing found" as "all clear", the flags.

The list's namespace changed at some point before 2026-12. The old parser then found no
vessel at all, logged it as a normal result, and the site showed "OFAC 0".
"""

from __future__ import annotations

import json

import duckdb
import psycopg2
import pytest
from registry import crawl, ofac
from registry.risk import OFAC_INDICATOR

# Shape of the Treasury's file as served on 2026-12-18.
_CURRENT_NS = "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/XML"


def _entry(sdn_type: str, id_number: str, remarks: str = "") -> str:
    return (
        f"<sdnEntry><uid>1</uid><lastName>X</lastName><sdnType>{sdn_type}</sdnType>"
        f"<remarks>{remarks}</remarks><idList><id><uid>2</uid>"
        "<idType>Vessel Registration Identification</idType>"
        f"<idNumber>{id_number}</idNumber></id></idList></sdnEntry>"
    )


def _doc(*entries: str, ns: str = _CURRENT_NS) -> bytes:
    xmlns = f' xmlns="{ns}"' if ns else ""
    return f'<?xml version="1.0"?><sdnList{xmlns}>{"".join(entries)}</sdnList>'.encode()


@pytest.mark.parametrize("ns", [_CURRENT_NS, "https://example.org/a-later-one", ""])
def test_extract_vessel_imos_any_namespace_finds_the_vessel(ns):
    assert ofac._extract_vessel_imos(_doc(_entry("Vessel", "IMO 7406784"), ns=ns)) == {7406784}


def test_extract_vessel_imos_skips_companies_and_other_numbers():
    doc = _doc(
        _entry("Entity", "IMO 5555555"),  # a shipping company also has an IMO number
        _entry("Vessel", "735057861"),  # an MMSI
        _entry("Vessel", "P-04-01049", remarks="formerly IMO 9187629;"),
    )
    assert ofac._extract_vessel_imos(doc) == {9187629}


def test_fetch_sanctioned_imos_near_empty_list_raises(monkeypatch):
    monkeypatch.setattr(
        ofac, "_fetch_sdn_xml", lambda timeout: _doc(_entry("Vessel", "IMO 7406784"))
    )
    with pytest.raises(ofac.SanctionsListError, match="1 vessel IMOs"):
        ofac.fetch_sanctioned_imos()


@pytest.mark.parametrize("failure", [OSError("down"), None])
def test_fetch_sanctioned_imos_unreadable_raises(monkeypatch, failure):
    def fetch(timeout):
        if failure:
            raise failure
        return b"<html>maintenance"

    monkeypatch.setattr(ofac, "_fetch_sdn_xml", fetch)
    with pytest.raises(ofac.SanctionsListError):
        ofac.fetch_sanctioned_imos()


@pytest.fixture
def pg_vessels(monkeypatch):
    """A PG temp table that shadows ``vessels``, on the one connection the crawler gets."""
    conn = psycopg2.connect("postgresql:///market_data")
    cur = conn.cursor()
    cur.execute("CREATE TEMP TABLE vessels (LIKE public.vessels)")
    listed = json.dumps([OFAC_INDICATOR])
    cur.executemany(
        "INSERT INTO vessels (imo, fetch_ok, risk_score, risk_indicators, ofac_sanctioned) "
        "VALUES (%s,%s,%s,%s,%s)",
        [
            (1000001, True, 35, '["Old tanker"]', False),  # listed, wrongly stored as clear
            (1000002, None, None, None, None),  # listed, never fetched from Equasis
            (1000003, True, 20, '["No P&I club on record"]', False),  # not listed
            (1000004, True, 100, listed, True),  # taken off the list
        ],
    )
    conn.commit()

    class Shared:
        """The real connection, except that the crawler cannot close it."""

        def __enter__(self):
            return conn.__enter__()

        def __exit__(self, *a):
            return conn.__exit__(*a)

        def cursor(self):
            return conn.cursor()

        def close(self):
            pass

    monkeypatch.setattr(crawl.psycopg2, "connect", lambda dsn: Shared())
    yield cur
    conn.close()


def _registry() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect(":memory:")
    c.execute(crawl._SCHEMA)
    c.execute(
        "INSERT INTO vessel_registry (imo, ofac_sanctioned) VALUES (1000001, false), (1000003, NULL)"
    )
    return c


def test_refresh_sanctions_flags_what_the_api_reads(pg_vessels):
    reg = _registry()

    assert crawl.refresh_sanctions(reg, {1000001, 1000002}) == 2

    pg_vessels.execute("SELECT imo, ofac_sanctioned, risk_score FROM vessels ORDER BY imo")
    assert pg_vessels.fetchall() == [
        (1000001, True, 100),
        (1000002, True, None),  # no registry data, so no score
        (1000003, False, 20),
        (1000004, False, None),  # its 100 came from the listing alone
    ]
    assert reg.execute(
        "SELECT imo, ofac_sanctioned FROM vessel_registry ORDER BY imo"
    ).fetchall() == [
        (1000001, True),
        (1000003, False),
    ]


def test_refresh_sanctions_empty_list_is_refused(pg_vessels):
    with pytest.raises(ValueError, match="empty"):
        crawl.refresh_sanctions(_registry(), set())


def test_run_unreadable_list_crawls_then_fails_and_stores_unknown(tmp_path, monkeypatch):
    ais = tmp_path / "ais.duckdb"
    with duckdb.connect(str(ais)) as c:
        c.execute("CREATE TABLE live_positions (mmsi BIGINT, imo BIGINT)")
        c.execute("INSERT INTO live_positions VALUES (111, 9111111)")

    def unreadable():
        raise ofac.SanctionsListError("format changed")

    stored = []
    monkeypatch.setattr(crawl, "fetch_sanctioned_imos", unreadable)
    monkeypatch.setattr(crawl, "get_ship_info", lambda imo: {"owner": "A", "flag": "Panama"})
    monkeypatch.setattr(crawl, "_upsert", lambda *a: stored.append((a[1], a[-1])))
    monkeypatch.setattr(crawl.time, "sleep", lambda s: None)

    with pytest.raises(ofac.SanctionsListError):
        crawl.run(ais_path=ais, reg_path=tmp_path / "reg.duckdb", limit=5)

    assert stored == [(9111111, None)]  # crawled, and the flag is unknown, not "clear"
