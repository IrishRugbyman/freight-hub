"""The crew's own arrival time, as a date.

AIS sends month, day, hour and minute in UTC and no year. The collector stores it as sent,
"MM-DD HH:MM", in `ais_snapshots.eta` (every 10 minutes, from 2026-12-22) and
`live_positions.eta` (latest only).
"""

from __future__ import annotations

import re
from datetime import datetime

_RAW = re.compile(r"(\d{2})-(\d{2}) (\d{2}):(\d{2})")


def parse_reported_eta(raw: object, as_of: datetime) -> datetime | None:
    """The reported time in the year that puts it nearest ``as_of``, or None if not a time.

    Both naive UTC. Hour 24 and minute 60 are AIS for "not available". The result can lie
    before ``as_of``: crews often leave the last voyage's time in place, and whether such a
    one counts is for the caller to say.
    """
    m = _RAW.fullmatch(raw) if isinstance(raw, str) else None
    if m is None:
        return None
    month, day, hour, minute = map(int, m.groups())
    found = []
    for year in (as_of.year - 1, as_of.year, as_of.year + 1):
        try:
            found.append(datetime(year, month, day, hour, minute))
        except ValueError:  # no such time, or 29 February in another year
            continue
    return min(found, key=lambda t: abs(t - as_of), default=None)
