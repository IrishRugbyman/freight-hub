"""IMF PortWatch: daily ships through the main straits, for the ones our own AIS does not hear.

A different source from the live map: the IMF counts ships from satellite and shore AIS, for every
strait since 2019, and publishes a week at a time, two days after it ends. Its numbers are shown
under its name and never mixed with ours. Ships that sail with AIS off are missing from it.
"""

from __future__ import annotations

from datetime import date

import pandas as pd

SOURCE_URL = "https://portwatch.imf.org"
# The citation its FAQ asks for (read 2026-12-17). Commercial reuse needs the IMF's permission.
SOURCE_LABEL = "Sources: Kpler; UN Global Platform; IMF PortWatch"

# Our strait keys and the names PortWatch gives them.
STRAITS = {
    "hormuz": "Strait of Hormuz",
    "suez": "Suez Canal",
    "bab_el_mandeb": "Bab el-Mandeb Strait",
    "cape_good_hope": "Cape of Good Hope",
    "panama": "Panama Canal",
    "bosphorus_dardanelles": "Bosporus Strait",
    "gibraltar": "Gibraltar Strait",
    "dover_channel": "Dover Strait",
    "singapore_malacca": "Malacca Strait",
    "taiwan_strait": "Taiwan Strait",
}

# Ship types charted. Tankers include gas carriers.
CHART_TYPES = ("tanker", "dry_bulk", "container")


def weekly_mean(daily: pd.DataFrame) -> pd.DataFrame:
    """Mean per day of each full week, dated by its last day (Sunday).

    A week with fewer than seven days on record is left out: PortWatch publishes whole weeks, so
    a short one is the first of the window or a hole, and its mean would not compare.
    """
    if daily.empty:
        return daily
    weeks = daily.resample("W-SUN")
    full = weeks.count().min(axis=1) == 7
    return weeks.mean()[full]


def daily_transits(strait: str, start: date | None = None) -> pd.DataFrame:
    """Ships a day through one strait, one column per type in ``CHART_TYPES``, both directions."""
    from loaders import load_portwatch_transits

    name = STRAITS[strait]
    return pd.DataFrame(
        {kind: load_portwatch_transits(kind, start=start).get(name) for kind in CHART_TYPES}
    )
