"""Fleet Explorer query layer: the PG ``vessels`` master joined to the ships AIS hears.

One SQL statement per answer. The live ships (DuckDB) go in as one JSON text, so PostgreSQL filters,
sorts and pages; reading 10,000 rows into pandas to show 100 took 0.4 s.

A ship is listed when Equasis gave us its page (``fetch_ok``) or when it is on the OFAC list:
270 of the 450 sanctioned ships we know have no registry page, and hiding them hid the ones that
matter most. All filters are bound parameters, never string interpolation of user input.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pandas as pd

from . import db
from .common import fresh_cutoff, iso
from .live import live_visible
from .schemas import (
    FleetFacetItem,
    FleetFacets,
    FleetKPIs,
    FleetResponse,
    FleetRow,
    FleetShip,
    FleetSummary,
)

_PAGE_SIZE = 100

_SORT_COLS = {
    "ship_name",
    "flag",
    "ship_type",
    "year_built",
    "gross_tonnage",
    "dwt",
    "owner",
    "class_society",
    "pi_club",
    "detention_rate_pct",
    "paris_mou",
    "tokyo_mou",
    "sog",
    "region",
    "segment",
    "risk_score",
    "last_heard",
}

# Equasis ship_type substrings behind each coarse type group. "ore" is matched as "ore carrier"
# / "ore/oil" only, because a bare "ore" also hits "Offshore Supply Ship".
_TYPE_GROUPS: dict[str, tuple[str, ...]] = {
    "tanker": ("%tanker%",),
    "bulk": ("%bulk%", "%ore carrier%", "%ore/oil%", "%aggregates carrier%", "%limestone%"),
}

# A ship in the live frame has a time it was last heard; for the others ``ais_last_seen`` is the
# collector's last write, up to a day after the ship went silent.
_LIVE_COLUMNS = {
    "imo": "bigint",
    "mmsi": "bigint",
    "name": "text",
    "lat": "float8",
    "lon": "float8",
    "sog": "float8",
    "region": "text",
    "kind": "text",
    "segment": "text",
    "updated_ts": "timestamp",
}

_SHIPS = f"""
    SELECT v.imo, COALESCE(v.ship_name, l.name, v.ais_name) AS ship_name, v.flag, v.flag_code,
           v.call_sign, v.gross_tonnage, NULLIF(v.dwt, 0) AS dwt, v.ship_type, v.year_built,
           v.ship_status, v.owner, v.ism_manager, v.ship_manager, v.class_society, v.pi_club,
           v.detention_rate_pct, v.paris_mou, v.tokyo_mou, v.uscg_targeting,
           COALESCE(v.risk_score, CASE WHEN v.ofac_sanctioned THEN 100 END) AS risk_score,
           v.risk_indicators, COALESCE(v.ofac_sanctioned, false) AS ofac_sanctioned,
           COALESCE(v.fetch_ok, false) AS in_registry, v.fetched_ts,
           COALESCE(l.mmsi, v.mmsi) AS mmsi, COALESCE(l.name, v.ais_name) AS live_name,
           l.lat, l.lon, l.sog, l.region, COALESCE(l.kind, v.kind) AS kind,
           COALESCE(l.segment, v.segment) AS segment,
           COALESCE(l.updated_ts, v.ais_last_seen) AS last_heard,
           COALESCE(l.updated_ts > %(fresh)s, false) AS live
    FROM vessels v
    LEFT JOIN json_to_recordset(%(live_ships)s)
        AS l({", ".join(f"{c} {t}" for c, t in _LIVE_COLUMNS.items())}) ON l.imo = v.imo
    WHERE (v.fetch_ok OR v.ofac_sanctioned)
"""  # noqa: S608 - only column names of this module


@dataclass
class FleetFilters:
    """The filters of the fleet list, its menus and its CSV (query parameters of all three)."""

    q: str | None = None
    flag: str | None = None
    owner: str | None = None
    class_society: str | None = None
    pi_club: str | None = None
    paris_mou: str | None = None
    tokyo_mou: str | None = None
    kind: str | None = None
    segment: str | None = None
    built_min: int | None = None
    built_max: int | None = None
    dwt_min: int | None = None
    dwt_max: int | None = None
    detention_min: float | None = None
    risk_min: int | None = None
    live_only: bool = False
    ofac_only: bool = False
    types: str | None = None


def type_patterns(types: str | None) -> tuple[list[str], list[str]] | None:
    """Lower-case ``LIKE`` patterns and AIS kinds of the coarse type groups, or None for no restriction.

    ``types`` is a comma-separated subset of ``tanker`` / ``bulk``. ``None``, empty, ``all`` or
    only-unknown tokens mean no restriction, so a typo widens the table rather than blanking it.
    """
    groups = [g for g in _TYPE_GROUPS if g in {t.strip().lower() for t in (types or "").split(",")}]
    if not groups:
        return None
    return [p for g in groups for p in _TYPE_GROUPS[g]], groups


def _contains(text: str) -> str:
    """An ``ILIKE`` pattern matching ``text`` anywhere, its own wildcards taken literally."""
    for ch in "\\%_":
        text = text.replace(ch, "\\" + ch)
    return f"%{text}%"


# Filter name -> condition on the columns of _SHIPS. The value is bound under the same name.
_CONDITIONS = {
    "q": "(ship_name ILIKE %(q)s OR live_name ILIKE %(q)s OR imo::text LIKE %(q)s "
    "OR mmsi::text LIKE %(q)s)",
    "flag": "flag = %(flag)s",
    "owner": "owner ILIKE %(owner)s",
    "class_society": "class_society = %(class_society)s",
    "pi_club": "pi_club = %(pi_club)s",
    "paris_mou": "paris_mou = %(paris_mou)s",
    "tokyo_mou": "tokyo_mou = %(tokyo_mou)s",
    "kind": "lower(kind) = lower(%(kind)s)",
    "segment": "lower(segment) = lower(%(segment)s)",
    "built_min": "year_built >= %(built_min)s",
    "built_max": "year_built <= %(built_max)s",
    "dwt_min": "dwt >= %(dwt_min)s",
    "dwt_max": "dwt <= %(dwt_max)s",
    "detention_min": "detention_rate_pct >= %(detention_min)s",
    "risk_min": "risk_score >= %(risk_min)s",
    "live_only": "live",
    "ofac_only": "ofac_sanctioned",
    # Without a registry page there is no ship type, only what the ship says over AIS.
    "types": "(lower(ship_type) LIKE ANY(%(types)s) OR (ship_type IS NULL AND kind = ANY(%(kinds)s)))",
}


def _conditions(f: FleetFilters) -> tuple[dict[str, str], dict[str, Any]]:
    """Active conditions by filter name, and the parameters they use."""
    params: dict[str, Any] = {
        name: value
        for name, value in vars(f).items()
        if value is not None and value is not False and value != ""
    }
    for name in ("q", "owner"):
        if name in params:
            text = " ".join(params[name].split())
            params[name] = _contains(text)
            if not text:
                del params[name]
    if groups := type_patterns(params.pop("types", None)):
        params["types"], params["kinds"] = groups
    return {name: sql for name, sql in _CONDITIONS.items() if name in params}, params


def _where(conditions: dict[str, str], leave_out: str | None = None) -> str:
    return " AND ".join(["true", *(sql for name, sql in conditions.items() if name != leave_out)])


def _live_params(imo: int | None = None) -> dict[str, Any]:
    """The ships AIS heard in the last 24 h (or only ``imo``), the latest report per IMO.

    One JSON text: psycopg2 writes a list value by value, 0.15 s for the 40,000 of them.
    """
    df = live_visible()
    ships = "[]"
    if not df.empty:
        rows = df[df["imo"].between(1_000_000, 9_999_999) if imo is None else df["imo"] == imo]
        rows = rows.sort_values("updated_ts").drop_duplicates("imo", keep="last")
        ships = rows[list(_LIVE_COLUMNS)].to_json(
            orient="records", date_format="iso", date_unit="us", double_precision=6
        )
    return {"fresh": fresh_cutoff(), "live_ships": ships}


def _records(df: pd.DataFrame) -> list[dict[str, Any]]:
    """Rows as dicts with None for every missing value, times as ISO text, indicators as a list."""
    records = df.astype(object).where(df.notna(), None).to_dict("records")
    for r in records:
        r["last_heard"] = iso(r["last_heard"])
        r["fetched_ts"] = iso(r["fetched_ts"])
        r["risk_indicators"] = json.loads(r["risk_indicators"] or "null")
    return records


def _order_by(sort: str, order: str) -> str:
    col = sort if sort in _SORT_COLS else "ship_name"
    return f"{col} {'DESC' if order.lower() == 'desc' else 'ASC'} NULLS LAST, imo"


def query_fleet(
    f: FleetFilters, sort: str = "ship_name", order: str = "asc", page: int = 1
) -> FleetResponse:
    """One page of the fleet list; ``summary`` describes the whole filtered set.

    A page past the end gives the last one: a shared link outlives the filter it was made with.
    """
    conditions, params = _conditions(f)
    params |= _live_params() | {
        "size": _PAGE_SIZE,
        "page": max(1, page),
        "year": datetime.now(UTC).year,
    }
    df = db.pg_query(
        f"""
        WITH ships AS ({_SHIPS}),
        filtered AS MATERIALIZED (SELECT * FROM ships WHERE {_where(conditions)}),
        summary AS (
            SELECT count(*) AS n_total, sum(dwt) AS n_dwt,
                   round(avg(%(year)s - year_built), 1)::float8 AS n_age,
                   LEAST(%(page)s, GREATEST(1, ceil(count(*) / %(size)s::float8)))::int AS n_page,
                   (SELECT json_agg(t) FROM (
                        SELECT flag AS value, count(*) FROM filtered WHERE flag IS NOT NULL
                        GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 5) t) AS n_flags,
                   (SELECT json_agg(t) FROM (
                        SELECT owner AS value, count(*) FROM filtered WHERE owner IS NOT NULL
                        GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 5) t) AS n_owners
            FROM filtered
        )
        SELECT * FROM summary LEFT JOIN (
            SELECT * FROM filtered ORDER BY {_order_by(sort, order)}
            LIMIT %(size)s OFFSET (SELECT n_page - 1 FROM summary) * %(size)s
        ) page ON true
        ORDER BY {_order_by(sort, order)}
        """,  # noqa: S608 - conditions and sort columns come from this module's tables
        params,
    )
    first = df.iloc[0]
    total = int(first["n_total"])
    return FleetResponse(
        total=total,
        page=int(first["n_page"]),
        page_size=_PAGE_SIZE,
        summary=FleetSummary(
            total=total,
            total_dwt=None if pd.isna(first["n_dwt"]) else int(first["n_dwt"]),
            avg_age_years=None if pd.isna(first["n_age"]) else float(first["n_age"]),
            top_flags=[FleetFacetItem(**t) for t in first["n_flags"] or []],
            top_owners=[FleetFacetItem(**t) for t in first["n_owners"] or []],
        ),
        rows=[FleetRow(**r) for r in _records(df)] if total else [],
    )


def query_ship(imo: int) -> FleetShip | None:
    """One listed ship with the fields only its card shows, or None when it is not listed."""
    df = db.pg_query(
        f"""
        WITH ships AS ({_SHIPS})
        SELECT s.*, (SELECT count(*) FROM vessels o
                     WHERE o.fetch_ok AND o.owner = s.owner) AS owner_ships
        FROM ships s WHERE imo = %(imo)s
        """,  # noqa: S608
        _live_params(imo) | {"imo": imo},
    )
    return None if df.empty else FleetShip(**_records(df)[0])


def query_facets(f: FleetFilters) -> FleetFacets:
    """Every menu's values with the number of ships each would list.

    A menu is counted under all the other filters but not its own, so picking a value shows as
    many ships as the menu announced, and the other values stay there to switch to.
    """
    fields = {
        "flags": "flag",
        "class_societies": "class_society",
        "pi_clubs": "pi_club",
        "paris_mou": "paris_mou",
        "tokyo_mou": "tokyo_mou",
    }
    conditions, params = _conditions(f)
    chosen = {col: conditions.pop(col) for col in fields.values() if col in conditions}
    counts = " UNION ALL ".join(
        f"SELECT '{menu}' AS menu, {col} AS value, count(*) AS count FROM ships "  # noqa: S608
        f"WHERE {_where(chosen, leave_out=col)} AND {col} IS NOT NULL GROUP BY {col}"
        for menu, col in fields.items()
    )
    df = db.pg_query(
        f"WITH ships AS MATERIALIZED (SELECT {', '.join(fields.values())} "  # noqa: S608
        f"FROM ({_SHIPS}) s WHERE {_where(conditions)}) {counts} ORDER BY count DESC, value",
        params | _live_params(),
    )
    menus: dict[str, list[FleetFacetItem]] = {menu: [] for menu in fields}
    for menu, value, count in df.itertuples(index=False):
        menus[menu].append(FleetFacetItem(value=value, count=count))
    return FleetFacets(**menus)


def query_kpis() -> FleetKPIs:
    """The tiles above the list, counted over the ships the list holds (every ship type)."""
    row = db.pg_query(
        """
        WITH ships AS (
            SELECT COALESCE(fetch_ok, false) AS in_registry,
                   COALESCE(ofac_sanctioned, false) AS listed,
                   COALESCE(risk_score, CASE WHEN ofac_sanctioned THEN 100 END) AS score
            FROM vessels WHERE fetch_ok OR ofac_sanctioned
        )
        SELECT count(*) FILTER (WHERE in_registry) AS total_registry,
               count(score) FILTER (WHERE in_registry) AS scored,
               count(*) FILTER (WHERE score >= 25) AS elevated,
               count(*) FILTER (WHERE score >= 50) AS high_risk,
               count(*) FILTER (WHERE score >= 75) AS critical,
               count(*) FILTER (WHERE listed) AS ofac_count,
               count(*) FILTER (WHERE listed AND NOT in_registry) AS ofac_unregistered,
               round(avg(score) FILTER (WHERE in_registry), 1)::float8 AS avg_risk_score
        FROM ships
        """
    ).iloc[0]
    counts = {k: int(v) for k, v in row.items() if k != "avg_risk_score"}
    total, average = counts["total_registry"], row["avg_risk_score"]
    return FleetKPIs(
        as_of=iso(datetime.now(UTC).replace(tzinfo=None)) or "",
        avg_risk_score=None if pd.isna(average) else float(average),
        pct_scored=round(counts["scored"] / total * 100, 1) if total else 0.0,
        **counts,
    )


def export_csv(f: FleetFilters, sort: str = "ship_name", order: str = "asc") -> str:
    """The filtered fleet list as CSV: same ships and order as the page, unpaged."""
    conditions, params = _conditions(f)
    df = db.pg_query(
        f"WITH ships AS ({_SHIPS}) SELECT * FROM ships WHERE {_where(conditions)} "  # noqa: S608
        f"ORDER BY {_order_by(sort, order)}",
        params | _live_params(),
    )
    for col in ("mmsi", "dwt", "gross_tonnage", "year_built", "risk_score"):
        df[col] = pd.to_numeric(df[col]).astype("Int64")
    return df.drop(columns=["fetched_ts"]).to_csv(index=False)
