"""A PostgreSQL outage is an error on registry pages, never an empty registry."""

from __future__ import annotations

import psycopg2
import pytest
from app import db
from app.errors import PgUnavailable

_DEAD_DSN = "postgresql://127.0.0.1:1/market_data"


@pytest.fixture
def pg_down(monkeypatch):
    monkeypatch.setattr(db, "_PG_DSN", _DEAD_DSN)


def test_pg_query_unreachable_server_raises_pg_unavailable(pg_down):
    with pytest.raises(PgUnavailable):
        db.pg_query("SELECT 1 AS x")


def test_pg_query_bad_sql_raises_instead_of_reading_as_empty():
    with pytest.raises(psycopg2.ProgrammingError):
        db.pg_query("SELECT no_such_column FROM vessels LIMIT 1")


@pytest.mark.parametrize(
    "path",
    ["/api/analytics/high-risk-positions", "/api/analytics/risk-events", "/api/fleet"],
)
def test_registry_endpoint_during_outage_is_503(client, pg_down, path):
    r = client.get(path)
    assert r.status_code == 503
    assert r.json() == {"detail": "vessel registry unavailable"}


def test_map_during_outage_still_serves_positions(client, pg_down):
    r = client.get("/api/vessels")
    assert r.status_code == 200
    assert len(r.json()) > 0
