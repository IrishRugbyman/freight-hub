"""What the pipelines page decides about the World Monitor registry: twins, events, lost capacity.

Pure functions, no database.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date

# The registry joins two lists: about 150 hand-kept lines and a larger import. 42 lines are in
# both, and 3 US lines are also in RexTag's list. kept id -> id of its twin, judged one by one on
# 2026-12-29 from name, endpoints, length, year and capacity; the hand-kept record wins because it
# carries the status and the events.
# NOT twins, so left alone: a system and its sections (Enbridge mainline and lines, Druzhba,
# ESPO phases, Keystone, Power of Siberia, Kazakhstan-China, Central Asia-China line C), the two
# TurkStream strings, the parallel "Progress" line of 1988, the two Abqaiq-Yanbu lines.
TWINS: dict[str, str] = {
    "baku-novorossiysk-northern": "baku-novorossiysk-oil-pipeline-az",
    "blue-stream": "blue-stream-gas-pipeline-ru",
    "bps-2": "baltic-pipeline-system-2-ru",
    "btc": "baku-tbilisi-ceyhan-pipeline-az",
    "chad-cameroon-cotco": "chad-cameroon-oil-pipeline-td",
    "colombia-cano-limon-covenas": "ca-o-lim-n-cove-as-oil-pipeline-co",
    "colombia-ocensa": "ocensa-oil-pipeline-co",
    "cpc": "caspian-pipeline-kz",
    "east-west-saudi": "east-west-crude-oil-pipeline-sa",
    "flanagan-south": "flanagan-south-oil-pipeline-us",
    "franpipe": "franpipe-gas-pipeline-no",
    "gasbol": "gasbol-gas-pipeline-bo",
    "greater-nile-petroleum": "greater-nile-oil-pipeline-ss",
    "habshan-fujairah": "bab-habshan-fujairah-oil-pipeline-ae",
    "india-mundra-bhatinda": "mundra-bhatinda-pipeline-in",
    "india-salaya-mathura": "salaya-mathura-oil-pipeline-in",
    "janaf-adria": "adria-oil-pipeline-hr",
    "iran-neka-tehran": "neka-ray-oil-pipelines-pipeline-1-ir",
    "iran-pakistan-gas-planned": "iran-pakistan-pipeline-ir",
    "kirkuk-ceyhan": "kirkuk-ceyhan-oil-pipeline-iq",
    "kpc-gas-pipeline-us": "kpc-pipeline",
    "langeled": "langeled-gas-pipeline-no",
    "meg-maghreb-europe": "maghreb-europe-gas-pipeline-dz",
    "megal-pipeline": "megal-gas-pipeline-de",
    "mountainwest-gas-pipeline-us": "mountainwest-pipeline",
    "mozambique-rompco": "mozambique-south-africa-gas-pipeline-mz",
    "myanmar-china-crude": "sino-myanmar-oil-pipeline-sino-myanmar-oil-pipeline-myanmar--mm",
    "myanmar-china-gas": "sino-myanmar-gas-pipeline-trunk-line-myanmar-segment-mm",
    "progress-urengoy-uzhhorod": "urengoy-pomary-uzhgorod-gas-pipeline-ru",
    "russia-omsk-pavlodar": "omsk-pavlodar-oil-pipeline-ru",
    "seaway": "seaway-oil-pipeline-system-us",
    "sote-ecuador": "sote-oil-pipeline-ec",
    "spearhead": "spearhead-oil-pipeline-us",
    "spse": "nato-pipeline-system-south-european-oil-pipeline-marseille-b-fr",
    "statpipe": "statpipe-gas-pipeline-no",
    "tal-trieste-ingolstadt": "transalpine-oil-pipeline-it",
    "tanap": "trans-anatolian-gas-pipeline-main-line-phase-0-and-1-ge",
    "tap": "trans-adriatic-gas-pipeline-tr",
    "trans-andino": "trans-andean-oil-pipeline-ar",
    "trans-mountain": "trans-mountain-oil-pipeline-ca",
    "transwestern-gas-pipeline-us": "transwestern-pipeline",
    "west-east-1": "west-east-gas-pipeline-1-cn",
    "west-east-2": "west-east-gas-pipeline-2-cn",
    "west-east-3": "west-east-gas-pipeline-3-cn",
    "zeepipe": "zeepipe-gas-pipeline-zeepipe-i-no",
}

# Taken from the twin when the kept record has none.
_BORROWED = ("route_json", "owner", "length_miles", "states_served", "capacity_bcfd")


def _missing(value: object) -> bool:
    """None, or the NaN pandas puts in its place."""
    return value is None or value != value


def merge_twins(rows: Iterable[dict]) -> list[dict]:
    """One row per real pipeline, in the given order.

    A twin is dropped only when its kept record is present too, so a change of ids at the source
    can bring a double back but never lose a line. The kept row gains ``merged_ids`` and
    ``also_listed_as``.
    """
    rows = [dict(r) for r in rows]
    by_id = {r["id"]: r for r in rows}
    dropped = {twin for kept, twin in TWINS.items() if kept in by_id and twin in by_id}
    for r in rows:
        r["merged_ids"], r["also_listed_as"] = [], []
        twin = TWINS.get(r["id"])
        if twin in dropped:
            other = by_id[twin]
            for field in _BORROWED:
                if _missing(r.get(field)):
                    r[field] = other.get(field)
            r["merged_ids"], r["also_listed_as"] = [twin], [other["name"]]
    return [r for r in rows if r["id"] not in dropped]


# Reading order of the list: what is wrong first, then what runs, then what may come.
_STATES = ("offline", "reduced", "flowing", "unknown", "construction", "proposed")
_BCM_PER_MBD = 58.0  # a year of 1 mb/d of oil holds about the energy of 58 bcm of gas
_BCM_PER_BCFD = 10.3


def listing_order(p) -> tuple[int, float]:
    """Sort key: by state, then the largest first, oil and gas compared by energy."""
    rank = _STATES.index(p.physical_state) if p.physical_state in _STATES else len(_STATES)
    size = max(
        p.capacity_bcm_yr or 0.0,
        (p.capacity_mbd or 0.0) * _BCM_PER_MBD,
        (p.capacity_bcfd or 0.0) * _BCM_PER_BCFD,
    )
    return rank, -size


# An outage that began earlier is a closed line, not lost supply (Kirkuk-Haifa shut in 1948,
# IPSA-2 in 1990, the Brent system is being taken apart).
LOST_SINCE = date(2021, 1, 1)


def lost_capacity(pipelines: Iterable, since: date = LOST_SINCE) -> dict:
    """Capacity of the lines that went offline since ``since`` and have not come back.

    A line counts when it is recorded offline, has carried commercial flow (it has a start year:
    Nord Stream 2 has none), and an open event since then gives a size. The size is the event's
    own figure, the largest one when several events describe the same outage, not the nameplate:
    Ukraine transit is recorded at 15 bcm/yr, what still flowed, against 32. Every other offline
    line is named in ``left_out``.
    """
    counted, left_out = [], []
    for p in pipelines:
        if p.physical_state != "offline":
            continue
        field = "capacity_bcm_yr" if p.commodity == "gas" else "capacity_mbd"
        sizes = [
            getattr(e, field) or 0.0
            for e in p.events
            if e.end is None and date.fromisoformat(e.start) >= since
        ]
        size = max(sizes, default=0.0)
        if p.in_service is None or size <= 0:
            left_out.append(p.name)
        else:
            counted.append((p, size))
    return {
        "since": since.isoformat(),
        "gas_bcm_yr": round(sum(s for p, s in counted if p.commodity == "gas"), 1),
        "oil_mbd": round(sum(s for p, s in counted if p.commodity != "gas"), 2),
        "counted": [p.name for p, _ in counted],
        "left_out": left_out,
    }
