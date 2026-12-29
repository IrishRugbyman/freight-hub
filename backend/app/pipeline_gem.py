"""The world's pipelines from Global Energy Monitor, joined to the lines this app already knew.

GEM publishes one project per pipeline, segment or expansion, with a status, a route when it has
one, and a page of sources. `pipeline_matches.json` says which of its projects are lines the
registry also has. Everything here is pure: rows in, rows out.

The file, by registry id: ``matches`` (``gem``: projects that are this line, so not listed a second
time; ``sections``: projects that make up this system but stay listed on their own), ``lines`` (a
route from another open source, for lines the GEM release does not draw), ``sites`` (one point, for
US storage hubs, from EIA's yearly survey of storage fields).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date
from pathlib import Path

from loaders.route_geometry import chain_segments, decode, km, legs_km, pack, route_kind

_FILE = json.loads((Path(__file__).parent / "pipeline_matches.json").read_text())
MATCHES: dict[str, dict[str, list[str]]] = _FILE["matches"]
LINES: dict[str, dict] = _FILE["lines"]
SITES: dict[str, list[float]] = _FILE["sites"]

GEM_CREDIT = "Global Energy Monitor"
# Registry statuses somebody read in a report. The rest came with a bulk import of GEM data.
_FROM_A_REPORT = ("operator", "press", "regulator")

# An older route is kept only if it can be the line: it passes near both recorded ends and is
# about as long. A name match put 100 of them on the wrong pipeline (found 2026-12-29).
_NEAR_END_KM = 40.0
_LENGTH_RATIO = (0.6, 1.6)
_MILES_TO_KM = 1.609344


def present(value: object) -> bool:
    """Neither None, nor empty, nor the NaN or NaT pandas puts for a missing value."""
    return value is not None and value != "" and value == value


def gem_state(status: str) -> str:
    """GEM's word, except that a line in operation is 'flowing' like everywhere in this app."""
    return "flowing" if status == "operating" else status


def _union_kind(projects: list[dict]) -> str:
    """The kind most of the drawn length has, the better one winning a tie."""
    length = {"route": 0.0, "sketch": 0.0, "straight": 0.0}
    for g in projects:
        length[g["route_kind"]] += g["length_km"] or 0.0
    half = sum(length.values()) / 2
    if length["route"] >= half:
        return "route"
    return "sketch" if length["route"] + length["sketch"] >= half else "straight"


def plausible(segments: list, ends: list[float] | None, length_km: float | None) -> bool:
    """Whether a route can be the pipeline: near both ends, and about as long as recorded."""
    points = [p for line in segments for p in line]
    if not points or (not ends and not length_km):
        return False
    if ends:
        for end in (ends[:2], ends[2:]):
            if min(km(end, p) for p in points) > _NEAR_END_KM:
                return False
    if length_km:
        low, high = _LENGTH_RATIO
        return low <= sum(legs_km(segments)) / length_km <= high
    return True


def _checked(kind: str, lines: list[str], length_km: float | None) -> str:
    """A well-drawn line that covers only a part (Yamal-Europe: 37%) is not the real route."""
    if kind != "route" or not length_km:
        return kind
    drawn = sum(legs_km([decode(text) for text in lines]))
    return "route" if drawn >= _LENGTH_RATIO[0] * length_km else "sketch"


def choose_route(
    row_id: str,
    projects: list[dict],
    old: list | None,
    ends: list[float] | None,
    length_km: float | None,
) -> dict:
    """What to draw for a registry line: ``geometry``, ``route`` (encoded lines), who drew it.

    A real GEM route first, then a real line from ``LINES``, then the older route if it is
    plausible, then a rough GEM line, then a straight one between the ends.
    """
    drawn = [g for g in projects if g["route"]]
    gem = None
    if drawn:
        lines = [text for g in drawn for text in json.loads(g["route"])]
        kind = _checked(_union_kind(drawn), lines, length_km)
        gem = {"geometry": kind, "route": lines, "route_source": GEM_CREDIT}
        if gem["geometry"] == "route":
            return gem
    other = LINES.get(row_id)
    if other:
        other = {**other, "route_source": other["source"]}
        if other["geometry"] == "route":
            return other
    if old and plausible(old, ends, length_km):
        # A government map of a grid is made of two-point pieces: join before judging.
        kind = route_kind(chain_segments(old))
        if kind != "straight":
            return {"geometry": kind, "route": pack(old), "route_source": None}
    if other or gem:
        return other or gem
    if row_id in SITES:
        return {"geometry": "site", "site": SITES[row_id], "route_source": "EIA"}
    if ends and ends[:2] != ends[2:]:
        return {"geometry": "straight", "route": pack([[ends[:2], ends[2:]]])}
    return {"geometry": "none"}


def choose_status(row: dict, project: dict | None) -> dict:
    """State of a registry line, and where that word comes from.

    ``status_source``: 'report' (read in an operator, press or regulator text), 'gem' (the GEM
    release), 'import' (the GEM data the registry copied in April 2026), 'none' (nobody says).
    """
    state = str(row["physical_state"])
    # A report that could not tell gives way to GEM: Keystone XL was "unknown", it is cancelled.
    if row.get("status_source") in _FROM_A_REPORT and not (project and state == "unknown"):
        if state == "unknown" and row["id"].endswith("-planned"):
            state = "proposed"  # the registry says so in the name only
        return {
            "physical_state": state,
            "status_source": "report",
            "status_date": row.get("last_evidence_update"),
            "evidence_text": row.get("evidence_text"),
            "evidence_url": row.get("evidence_url"),
        }
    if project:
        return {
            "physical_state": gem_state(project["status"]),
            "status_source": "gem",
            "status_date": project["release_month"],
            "evidence_text": None,  # the sentence of a report that is not the source here
            "evidence_url": None,
        }
    if "status_source" not in row:
        return {"physical_state": "unknown", "status_source": "none"}
    return {
        "physical_state": state,
        "status_source": "import",
        "status_date": row.get("last_evidence_update"),
    }


def attach(rows: Iterable[dict], gem: dict[str, dict]) -> list[dict]:
    """Registry rows with GEM's route, status and page. ``gem`` is project id -> loader row."""
    out = []
    for r in rows:
        match = MATCHES.get(r["id"], {})
        own = [gem[p] for p in match.get("gem", []) if p in gem]
        projects = own + [gem[p] for p in match.get("sections", []) if p in gem]
        ends = [r.get(k) for k in ("start_lat", "start_lon", "end_lat", "end_lon")]
        ends = [float(v) for v in ends] if all(present(v) for v in ends) else None
        length = float(r["length_km"]) if present(r.get("length_km")) else None
        if not length and present(r.get("length_miles")):
            length = float(r["length_miles"]) * _MILES_TO_KM
        raw = r.get("route_json")
        old = json.loads(raw) if isinstance(raw, str) and raw else None
        extra = {"wiki_url": own[0]["wiki_url"] if own else None}
        extra["merged_ids"] = [*r.get("merged_ids", []), *(_id(g) for g in own)]
        if own and not present(r.get("owner")):
            extra["owner"] = own[0]["owner"]
        # Where a report was read, no start year means it never ran: Nord Stream 2.
        reported = r.get("status_source") in _FROM_A_REPORT
        if own and not reported and not present(r.get("in_service")):
            extra["in_service"] = own[0]["in_service"]
        capacities = ("capacity_mbd", "capacity_bcm_yr", "capacity_bcfd")
        if own and not any(present(r.get(k)) and r[k] for k in capacities):
            extra |= {k: own[0][k] for k in ("capacity_mbd", "capacity_bcm_yr")}
        extra |= choose_status(r, own[0] if own else None)
        extra |= choose_route(r["id"], projects, old, ends, length)
        out.append({**r, "length_km": length, **extra})
    return out


def _id(project: dict) -> str:
    return f"gem-{project['project_id']}"


def _name(project: dict) -> str:
    """'System, segment', without the segment names that mean the whole system."""
    segment = project["segment"]
    if not present(segment) or "SYSTEM/NETWORK" in segment:
        return project["name"]
    return f"{project['name']}, {segment}"


def others(gem: dict[str, dict], taken: Iterable[str]) -> list[dict]:
    """One row per GEM project no registry row in ``taken`` already is."""
    used = {p for row_id in taken for p in MATCHES.get(row_id, {}).get("gem", [])}
    out = []
    for g in gem.values():
        if g["project_id"] in used:
            continue
        countries = json.loads(g["countries"]) or [""]
        lines = json.loads(g["route"]) if g["route"] else None
        length = float(g["length_km"]) if present(g["length_km"]) else None
        out.append(
            {
                "id": _id(g),
                "name": _name(g),
                "commodity": g["commodity"],
                "from_country": countries[0],
                "to_country": countries[-1],
                "transit_countries": json.dumps(countries[1:-1]),
                "geometry": _checked(g["route_kind"], lines, length) if lines else "none",
                "route": lines,
                "route_source": GEM_CREDIT,
                "physical_state": gem_state(g["status"]),
                "status_source": "gem",
                "status_date": g["release_month"],
                **{k: g[k] for k in ("capacity_mbd", "capacity_bcm_yr", "length_km")},
                **{k: g[k] for k in ("in_service", "owner", "wiki_url")},
            }
        )
    return out


def releases(gem: dict[str, dict]) -> dict[str, date]:
    """Month of the release behind each tracker's rows: ``gas`` and ``oil``."""
    name = {"ggit": "gas", "goit": "oil"}
    return {name[g["tracker"]]: g["release_month"] for g in gem.values()}
