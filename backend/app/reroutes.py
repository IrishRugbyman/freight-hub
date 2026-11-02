"""What counts as a real reroute: destination identity, flap suppression, serve-time filter.

Pure data plus pure functions (no FastAPI, no DB handle of its own), so the batch job
(``analytics/detect.py``, ``analytics/cleanup_noise.py``) and the API read the same
definition. ``app/ports.canonical_port`` is built for descriptive aggregation and is
lenient (an unknown string comes back title-cased); a reroute needs the opposite
question, "is this still the same place?", which ``destination_key`` answers.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from functools import lru_cache

import pandas as pd

from .ports import _PORT_ALIAS, _PORT_CANON, canonical_port, norm_dest, split_route

# ISO 3166-1 alpha-2 codes: the only valid first two letters of a UN/LOCODE.
_ISO2_CODES = (
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO "
    "BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ "
    "DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP "
    "GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG "
    "KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML "
    "MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE "
    "PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL "
    "SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM "
    "US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW "
)
_ISO2 = frozenset(_ISO2_CODES.split())
_LOCODE_PREFIX_RE = re.compile(r"^([A-Z]{2}) ?([A-Z]{3})(?: |$)")
_CANON_NAMES = frozenset(_PORT_CANON)
# Longer aliases are place names ("ANTWERP"), not LOCODEs; a token that merely starts with
# one ("ANTWERPEN", "VLISSINGENOOST") belongs to that port.
_NAME_PREFIXES = tuple(
    sorted(
        ((a, c) for a, c in _PORT_ALIAS.items() if len(a) >= 6 and a.isalpha()),
        key=lambda ac: -len(ac[0]),
    )
)

# Unresolved free text typed character by character ("JP CHB OFF" -> "JP CHB OFFS") must not
# count as a change: require this Levenshtein distance between two *unresolved* keys.
MIN_UNRESOLVED_EDIT_DIST = 3
# A -> B -> A inside this window is the destination field being edited, not a double reroute.
FLAP_WINDOW = timedelta(hours=6)


def clean_destination(raw: object) -> str:
    """Strip AIS field padding from a raw destination.

    The AIS destination field is 20 six-bit characters padded with ``@`` (value 0).
    Everything after the first ``@`` is padding or a corrupted tail ("KRINC@@@@@@C"), so it
    is cut there. Non-printable characters and surrounding whitespace are dropped too.
    """
    if not raw or not isinstance(raw, str):
        return ""
    head = raw.split("@", 1)[0]
    return "".join(ch for ch in head if ch.isprintable()).strip()


@lru_cache(maxsize=65536)
def destination_key(raw: str | None) -> tuple[str, bool] | None:
    """Identity of the place an AIS destination names, as ``(key, resolved)``.

    ``resolved`` is True when the key is a curated port or a country-valid UN/LOCODE, False
    when it is only the normalised free text (two spellings may still be one place, so
    callers should be careful about declaring a change). None when the string names no place
    at all (blank, padding, "FOR ORDERS", "TBN").

    Berth, terminal and suffix differences fold into the port: "NLRTM", "NL RTM",
    "ROTTERDAM MERWEHAVEN", "ROTTERDAM  EXXONMN" and "NLRTM BO" are all "Rotterdam";
    "JP CHB OFF" and "JP CHB C" are both "JPCHB"; "A>B" keys on B.
    """
    cleaned = clean_destination(raw)
    if not cleaned:
        return None
    if "/" in cleaned and not any(sep in cleaned for sep in (">", "<", " TO ", " VIA ")):
        # "JP YOK D/NNX": a berth after a slash, not an origin/destination route
        cleaned = cleaned.split("/", 1)[0].strip()
    _, dest = split_route(cleaned)
    port = canonical_port(dest)
    if port is None:
        return None
    if port in _CANON_NAMES:
        return port, True
    norm = norm_dest(dest or "")
    m = _LOCODE_PREFIX_RE.match(norm)
    if m and m.group(1) in _ISO2:
        loc = m.group(1) + m.group(2)
        return _PORT_ALIAS.get(loc, loc), True
    for token in norm.split():
        if token in _PORT_ALIAS:
            return _PORT_ALIAS[token], True
        for alias, canon in _NAME_PREFIXES:
            if token.startswith(alias):
                return canon, True
    return norm.replace(" ", ""), False


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance (strings here are short, O(n*m) is fine)."""
    if not a or not b:
        return max(len(a), len(b))
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        curr = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                curr[j] = prev[j - 1]
            else:
                curr[j] = 1 + min(prev[j], curr[j - 1], prev[j - 1])
        prev = curr
    return prev[-1]


def edit_distance_at_least(a: str, b: str, limit: int) -> bool:
    """``edit_distance(a, b) >= limit``, abandoning the table as soon as the answer is known.

    The row minimum of the Levenshtein table never decreases, so once it reaches ``limit``
    the final distance cannot fall below it. Most pairs are unrelated strings and stop after
    a few rows instead of filling the whole table.
    """
    if abs(len(a) - len(b)) >= limit:
        return True
    if not a or not b:
        return max(len(a), len(b)) >= limit
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        curr = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                curr[j] = prev[j - 1]
            else:
                curr[j] = 1 + min(prev[j], curr[j - 1], prev[j - 1])
        if min(curr) >= limit:
            return True
        prev = curr
    return prev[-1] >= limit


def is_real_destination_change(old: object, new: object) -> bool:
    """True when ``old`` -> ``new`` names a different port after canonicalisation.

    False for the same port with a different suffix/berth/padding, for either side naming no
    place, and for two unresolved free-text keys that differ by fewer than
    ``MIN_UNRESOLVED_EDIT_DIST`` characters.
    """
    a = destination_key(old if isinstance(old, str) else None)
    b = destination_key(new if isinstance(new, str) else None)
    if a is None or b is None or a[0] == b[0]:
        return False
    if not (a[1] or b[1]):
        return edit_distance_at_least(a[0], b[0], MIN_UNRESOLVED_EDIT_DIST)
    return True


# Select list that lets DuckDB pull the two destinations out of ``ais_events.details`` so the
# API need not parse ~115k JSON strings per request (that parse was most of a 4 s request).
# ``TRY`` turns a malformed document into NULL, which ``destination_key`` reads as "no place"
# exactly as the Python parser's ``return False`` did; a non-string value is NULL for the same
# reason ``is_real_destination_change`` treats it as no destination.
REROUTE_DEST_SQL = (
    "TRY(CASE WHEN json_type(details, '$.old_destination') = 'VARCHAR' "
    "THEN json_extract_string(details, '$.old_destination') END) AS old_destination, "
    "TRY(CASE WHEN json_type(details, '$.new_destination') = 'VARCHAR' "
    "THEN json_extract_string(details, '$.new_destination') END) AS new_destination"
)


def _details_destinations(details: object) -> tuple[object, object]:
    """``(old_destination, new_destination)`` of a stored details document, else (None, None)."""
    try:
        d = json.loads(details) if isinstance(details, str) else dict(details or {})
    except (ValueError, TypeError):
        return None, None
    return d.get("old_destination"), d.get("new_destination")


def reroute_details_are_real(details: object) -> bool:
    """Per-event test for a stored ``ais_events.details`` JSON of a reroute row."""
    return is_real_destination_change(*_details_destinations(details))


def flap_event_ids(rows: Iterable[tuple[str, int, datetime, object, object]]) -> set[str]:
    """Event ids that belong to an A -> B -> A flap and should be dropped as a pair.

    ``rows`` are ``(event_id, mmsi, ts, old_destination, new_destination)`` of reroutes that
    already pass ``is_real_destination_change``. Per vessel, in time order: when a reroute
    returns to the port the previous reroute left, within ``FLAP_WINDOW``, both go. A chain
    A->B, B->A, A->B inside the window therefore removes the first pair and keeps the last.
    """
    by_mmsi: dict[int, list[tuple[datetime, str, str, str]]] = {}
    for event_id, mmsi, ts, old, new in rows:
        a, b = destination_key(old), destination_key(new)
        if a is None or b is None:
            continue
        by_mmsi.setdefault(int(mmsi), []).append((ts, event_id, a[0], b[0]))
    drop: set[str] = set()
    for evs in by_mmsi.values():
        evs.sort(key=lambda e: e[0])
        kept: list[tuple[datetime, str, str, str]] = []
        for ts, event_id, old_k, new_k in evs:
            if kept:
                p_ts, p_id, p_old, p_new = kept[-1]
                if new_k == p_old and old_k == p_new and ts - p_ts < FLAP_WINDOW:
                    drop.update((p_id, event_id))
                    kept.pop()
                    continue
            kept.append((ts, event_id, old_k, new_k))
    return drop


def real_reroutes(df: pd.DataFrame) -> pd.DataFrame:
    """Serve-time filter for rows of ``ais_events`` with ``type = 'reroute'``.

    Needs ``details``, or the ``old_destination`` / ``new_destination`` columns that
    ``REROUTE_DEST_SQL`` extracts (preferred: no JSON parsing); applies the flap rule too
    when ``event_id``, ``mmsi`` and ``start_ts`` are present. Safe on an already-clean table
    (the batch cleanup makes it a no-op).
    """
    if df.empty:
        return df
    if {"old_destination", "new_destination"} <= set(df.columns):
        olds, news = df["old_destination"].tolist(), df["new_destination"].tolist()
    else:
        pairs = [_details_destinations(d) for d in df["details"].tolist()]
        olds, news = [p[0] for p in pairs], [p[1] for p in pairs]
    keep = [is_real_destination_change(o, n) for o, n in zip(olds, news, strict=True)]
    out = df[keep]
    if out.empty or not {"event_id", "mmsi", "start_ts"} <= set(out.columns):
        return out
    rows = [
        (str(event_id), int(mmsi), ts, old, new)
        for event_id, mmsi, ts, old, new in zip(
            out["event_id"].tolist(),
            out["mmsi"].tolist(),
            pd.to_datetime(out["start_ts"]).dt.to_pydatetime().tolist(),
            [o for o, k in zip(olds, keep, strict=True) if k],
            [n for n, k in zip(news, keep, strict=True) if k],
            strict=True,
        )
    ]
    flaps = flap_event_ids(rows)
    return out[~out["event_id"].astype(str).isin(flaps)] if flaps else out


def real_reroute_counts(df: pd.DataFrame) -> dict[int, int]:
    """Per-vessel count of real reroutes in raw ``ais_events`` reroute rows.

    The one definition behind every risk score that counts reroutes. ``df`` needs
    ``mmsi`` and ``details`` (plus ``event_id`` / ``start_ts`` for flap suppression).
    """
    kept = real_reroutes(df)
    if kept.empty:
        return {}
    return {int(m): int(n) for m, n in kept.groupby("mmsi").size().items()}
