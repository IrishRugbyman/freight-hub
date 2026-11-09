"""Build `analytics/data/unlocode_seaports.csv`, the destination resolver's gazetteer.

A row is a UN/LOCODE location with the seaport function. Its coordinates come from one of
two sources, in this order, and the source is recorded in `coord_source`:

1. `unlocode`: the official list's own coordinates.
2. `sea-ports`: the open marchah/sea-ports dataset (MIT), keyed by the same LOCODE.

A location that neither source locates is left out, so it stays unresolved. The previous
build filled such locations from any port sharing their name, which put 2,302 of 14,511
ports in another country (Felixstowe in Norway, Barcelona in Albania, Southampton in
Bermuda). A wrong point is worse than no point: it issues a confident ETA to the wrong sea.

Inputs are read from disk so a run is reproducible:

    curl -o code-list.csv \
      https://raw.githubusercontent.com/datasets/un-locode/main/data/code-list.csv
    curl -o ports.json \
      https://raw.githubusercontent.com/marchah/sea-ports/master/lib/ports.json
    .venv/bin/python scripts/build_gazetteer.py code-list.csv ports.json
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections.abc import Iterable
from pathlib import Path

_OUT = Path(__file__).resolve().parents[1] / "analytics" / "data" / "unlocode_seaports.csv"

_COORD = re.compile(r"^(\d{2})(\d{2})([NS]) (\d{3})(\d{2})([EW])$")

#: Position 1 of the UN/LOCODE function classifier marks a port.
_SEAPORT_FUNCTION = "1"


def parse_coordinates(raw: str | None) -> tuple[float, float] | None:
    """UN/LOCODE `DDMMN DDDMME` as (lat, lon), or None when blank or out of range."""
    m = _COORD.match((raw or "").strip())
    if m is None:
        return None
    if int(m[2]) >= 60 or int(m[5]) >= 60:
        return None
    lat = int(m[1]) + int(m[2]) / 60.0
    lon = int(m[4]) + int(m[5]) / 60.0
    if lat > 90.0 or lon > 180.0:
        return None
    return (
        round(lat if m[3] == "N" else -lat, 4),
        round(lon if m[6] == "E" else -lon, 4),
    )


def _seaports_point(entry: dict | None) -> tuple[float, float] | None:
    """(lat, lon) of a sea-ports entry, whose `coordinates` are [lon, lat]."""
    coords = (entry or {}).get("coordinates")
    if not isinstance(coords, list) or len(coords) != 2:
        return None
    lon, lat = float(coords[0]), float(coords[1])
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return round(lat, 4), round(lon, 4)


def build_rows(unlocode: Iterable[dict], seaports: dict[str, dict]) -> list[dict]:
    """Gazetteer rows from the UN/LOCODE records and the sea-ports dataset (pure)."""
    rows: list[dict] = []
    seen: set[str] = set()
    for r in unlocode:
        country, location = (r.get("Country") or "").strip(), (r.get("Location") or "").strip()
        if (
            not country
            or not location
            or not (r.get("Function") or "").startswith(_SEAPORT_FUNCTION)
        ):
            continue
        locode = country + location
        if locode in seen:
            continue
        point, source = parse_coordinates(r.get("Coordinates")), "unlocode"
        if point is None:
            point, source = _seaports_point(seaports.get(locode)), "sea-ports"
        if point is None:
            continue
        seen.add(locode)
        rows.append(
            {
                "locode": locode,
                "name": r.get("NameWoDiacritics") or r["Name"],
                "lat": point[0],
                "lon": point[1],
                "coord_source": source,
            }
        )
    return sorted(rows, key=lambda x: x["locode"])


def main() -> None:
    """Read the two source files and write the gazetteer."""
    parser = argparse.ArgumentParser(description="Build the seaport gazetteer.")
    parser.add_argument("unlocode_csv", type=Path)
    parser.add_argument("seaports_json", type=Path)
    parser.add_argument("--out", type=Path, default=_OUT)
    args = parser.parse_args()

    with open(args.unlocode_csv, newline="", encoding="utf-8") as f:
        records = list(csv.DictReader(f))
    seaports = json.loads(args.seaports_json.read_text(encoding="utf-8"))
    rows = build_rows(records, seaports)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["locode", "name", "lat", "lon", "coord_source"])
        writer.writeheader()
        writer.writerows(rows)
    n_official = sum(1 for r in rows if r["coord_source"] == "unlocode")
    print(f"{len(rows)} seaports: {n_official} unlocode, {len(rows) - n_official} sea-ports")


if __name__ == "__main__":
    main()
