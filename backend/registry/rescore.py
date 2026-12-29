"""Recompute every stored risk score from what is already in the database.

A score used to be computed only when Equasis was read for that ship, so "in last 90 days" could
be half a year old and a corrected rule reached a ship only at its next fetch, months later. The
nightly crawl now ends with this pass. It makes no Equasis request. By hand:
``python -m registry.crawl --rescore-only``.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

import psycopg2
from app.db import analytics_db_path
from app.db import query as _db_query
from app.event_noise import GAP_COHORT_MIN, GAP_COHORT_SQL, cohort_set, drop_noise
from psycopg2.extras import execute_values

from registry.risk import clean_class_society, risk_score

logger = logging.getLogger(__name__)

EVENT_DAYS = 90
# GPS position jumps ("spoof") are left out. From 2026-11-02 to 12-22 the feed produced about
# 2,500 a week, 87% of them off Japan, in the Channel, the ARA ports, Gibraltar and the Danish
# straits, against 60 before and about one a day since 12-28: late positions, not ships. They would have
# added 15 points or more to 3,273 ships.
SCORED_EVENTS = ("gap", "sts", "loiter", "dark_voyage")


class EventsUnavailable(RuntimeError):
    """The AIS events could not be read, so no score can be recomputed."""


def load_event_counts(now: datetime) -> dict[int, dict[str, int]]:
    """Behaviour events of the last ``EVENT_DAYS`` days per MMSI and type, without known noise.

    Ship-to-ship contacts count once per partner: the detector writes the same pair again on
    every pass while the two lie together, up to 1,904 rows for one ship.

    Raises:
        EventsUnavailable: Nothing came back. ``query`` answers a locked or missing file with an
            empty frame, and scoring on that would clear the behaviour of the whole fleet.
    """
    cutoff = now - timedelta(days=EVENT_DAYS)
    path = analytics_db_path()
    df = _db_query(
        "SELECT * FROM ais_events WHERE start_ts >= ? "
        f"AND type IN ({', '.join('?' * len(SCORED_EVENTS))})",
        [cutoff, *SCORED_EVENTS],
        db=path,
    )
    if df.empty:
        raise EventsUnavailable(f"no AIS events in the last {EVENT_DAYS} days could be read")
    df = drop_noise(df, cohort_set(_db_query(GAP_COHORT_SQL, [cutoff, GAP_COHORT_MIN], db=path)))
    df = df[(df["type"] != "sts") | ~df.duplicated(["type", "mmsi", "mmsi2"])]
    counts: dict[int, dict[str, int]] = {}
    for (mmsi, kind), n in df.groupby(["mmsi", "type"]).size().items():
        counts.setdefault(int(mmsi), {})[str(kind)] = int(n)
    return counts


def rescore(pg: psycopg2.extensions.connection, events: dict[int, dict[str, int]]) -> int:
    """Rewrite the scores that changed in PG ``vessels``; returns how many did.

    Also empties the class societies that are a date or a number (``clean_class_society``).
    """
    with pg, pg.cursor() as cur:
        # Waits for the collector's bulk upsert, then holds writes for a second or two. Row locks
        # taken in another order than the collector's could deadlock. Readers are not blocked.
        cur.execute("LOCK TABLE vessels IN SHARE ROW EXCLUSIVE MODE")
        cur.execute(
            "SELECT imo, mmsi, ship_type, year_built, pi_club, class_society, paris_mou, tokyo_mou, "
            "detention_rate_pct, COALESCE(ofac_sanctioned, false), risk_score, "
            "risk_indicators FROM vessels WHERE fetch_ok"
        )
        rows = cur.fetchall()
        changed = []
        for (
            imo, mmsi, ship_type, built, club, society, paris, tokyo,
            detention, listed, old_score, old_indicators,
        ) in rows:  # fmt: skip
            score, fired = risk_score(
                imo=imo,
                ship_type=ship_type,
                year_built=built,
                pi_club=club,
                class_society=society,
                paris_mou=paris,
                tokyo_mou=tokyo,
                detention_rate_pct=detention,
                event_counts=events.get(mmsi, {}),
                ofac_sanctioned=listed,
            )
            indicators = json.dumps(fired)
            cleaned = clean_class_society(society)
            if (score, indicators, cleaned) != (old_score, old_indicators, society):
                changed.append((imo, score, indicators, cleaned))
        execute_values(
            cur,
            "UPDATE vessels v SET risk_score = n.score, risk_indicators = n.fired, "
            "class_society = n.society "
            "FROM (VALUES %s) AS n (imo, score, fired, society) WHERE v.imo = n.imo",
            changed,
            template="(%s::bigint, %s::int, %s::text, %s::text)",
            page_size=2000,
        )
    logger.info("Risk scores: %d of %d ships changed", len(changed), len(rows))
    return len(changed)
