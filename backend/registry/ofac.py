"""OFAC Specially Designated Nationals (SDN) vessel screener.

Downloads the public OFAC SDN XML list from the US Treasury, extracts vessel entries,
and returns the set of IMO numbers that appear on the list.

Source: https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/sdn.xml
(public, no auth required; updated regularly by the Treasury)

This module is deliberately free of side effects - it returns data, never writes to DB.
The caller (crawl.py) decides how to store results.
"""

from __future__ import annotations

import io
import logging
import re
import xml.etree.ElementTree as ET
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)

_SDN_URL = "https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/sdn.xml"

_IMO_RE = re.compile(r"\bIMO\s*[:#]?\s*(\d{7})\b", re.IGNORECASE)

# The list held 1,556 vessel entries on 2026-12-18. Far fewer means we misread it.
MIN_VESSEL_IMOS = 500


class SanctionsListError(RuntimeError):
    """The SDN list could not be fetched or read, so no vessel can be called clear."""


def _fetch_sdn_xml(timeout: int = 30) -> bytes:
    req = Request(_SDN_URL, headers={"User-Agent": "freight-api-ofac-screen/1.0"})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _local(tag: object) -> str:
    """Tag name without its XML namespace."""
    return str(tag).rsplit("}", 1)[-1]


def _extract_vessel_imos(xml_bytes: bytes) -> set[int]:
    """Parse OFAC SDN XML and return the set of vessel IMOs on the list.

    Tags are matched by local name: the Treasury changed the document's namespace, and a
    parser tied to the old one read zero vessels every night without an error.
    """
    imos: set[int] = set()
    for _, entry in ET.iterparse(io.BytesIO(xml_bytes)):
        if _local(entry.tag) != "sdnEntry":
            continue
        sdn_type = next((el.text for el in entry if _local(el.tag) == "sdnType"), None)
        if (sdn_type or "").strip().lower() == "vessel":
            for el in entry.iter():
                if el.text:
                    imos.update(int(m) for m in _IMO_RE.findall(el.text))
        entry.clear()
    return imos


def fetch_sanctioned_imos(timeout: int = 30) -> set[int]:
    """Download the OFAC SDN list and return the vessel IMOs on it.

    Raises:
        SanctionsListError: on a network or parse failure, or when the list holds under
            ``MIN_VESSEL_IMOS`` vessels. The caller must treat that as unknown, not clear.
    """
    try:
        imos = _extract_vessel_imos(_fetch_sdn_xml(timeout=timeout))
    except (OSError, ET.ParseError) as e:
        raise SanctionsListError(f"OFAC SDN list not readable: {e}") from e
    if len(imos) < MIN_VESSEL_IMOS:
        raise SanctionsListError(
            f"OFAC SDN list gave {len(imos)} vessel IMOs, at least {MIN_VESSEL_IMOS} expected: "
            "its format has probably changed"
        )
    log.info("OFAC SDN: %d vessel IMOs extracted", len(imos))
    return imos
