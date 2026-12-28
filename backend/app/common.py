"""Small helpers shared by the API modules: freshness cutoffs, value coercion, geometry."""

from __future__ import annotations

import contextlib
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import db

# Straits whose own transit count is not published: we hear few or none of the ships that pass, so
# the count follows our reception and not the traffic. Checked against IMF PortWatch on 2026-12-28
# (CHANGELOG): a quarter or fewer of the tankers on the old feed at Suez, Panama, Hormuz and the
# Bosphorus and half at the Cape, and next to none anywhere here on the new one. Bab el-Mandeb was
# never heard. The site shows PortWatch for them instead (``portwatch.py``).
TRANSITS_WITHHELD = (
    "suez",
    "hormuz",
    "panama",
    "cape_good_hope",
    "bosphorus_dardanelles",
    "bab_el_mandeb",
)

# When the collector moved from aisstream.io to Open Waters (UTC), which hears other places. What
# the old feed heard says nothing about where ships are heard now, nor what is usual there.
# The frontend's `lib/feedChange.ts` holds the same date.
FEED_SINCE = datetime(2026, 12, 24, 3, 58)


def on_this_feed(since: datetime) -> datetime:
    """Start of a window that began at ``since``, cut to the days heard on the current feed."""
    return max(since, FEED_SINCE)


def baseline_window(now_ts: datetime, days: int) -> tuple[datetime, int]:
    """Start and length in days of a "what is usual" window that holds one feed only.

    0 days while the feed is less than a week old: there is nothing to compare with yet. Stops and
    transits take a day or two to register on a new feed, so the average of its first days is far
    too low (Santos: 0 to 2 ships at anchor on 2026-12-24, 19 the day after).
    """
    since = now_ts - timedelta(days=days)
    if since >= FEED_SINCE:
        return since, days
    kept = (now_ts - FEED_SINCE).days
    return FEED_SINCE, kept if kept >= 7 else 0


def write_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` via a sibling tempfile and ``os.replace``.

    Readers never observe a half-written file; on failure the tempfile is removed.
    """
    path.parent.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def fresh_cutoff() -> datetime:
    """Naive-UTC instant before which a vessel is stale (dark), per ``db.STALE_HOURS``."""
    return datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=db.STALE_HOURS)


def visible_cutoff() -> datetime:
    """Naive-UTC instant before which a vessel is hidden, per ``db.VISIBLE_HOURS``."""
    return datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=db.VISIBLE_HOURS)


def valid_imo(v) -> int | None:
    """Return int IMO if valid, else None. Handles pandas NA/NaN/None."""
    if v is None:
        return None
    s = str(v)
    if s in ("nan", "None", "NA", "<NA>", ""):
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


def str_or_none(v) -> str | None:
    """Return string value or None, treating NaN/NA/None as None."""
    if v is None:
        return None
    s = str(v)
    return None if s in ("nan", "None", "NA", "<NA>", "") else s


def laden_by_mmsi() -> dict[int, str | None]:
    """``vessel_state.laden`` for every vessel, keyed by MMSI (None where unclassified).

    One columnar read, zipped into a dict: the table holds ~39k rows, and an
    ``iterrows`` loop over it cost ~1 s per request on six endpoints.
    """
    df = db.query("SELECT mmsi, laden FROM vessel_state", db=db.analytics_db_path())
    if df.empty:
        return {}
    return {
        int(m): str_or_none(v)
        for m, v in zip(df["mmsi"].tolist(), df["laden"].tolist(), strict=True)
    }


def iso(ts) -> str | None:
    """ISO-8601 string for a timestamp-like value; ``None`` passes through."""
    if ts is None:
        return None
    return ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
