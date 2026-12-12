"""Which ETA calls issued before the 2026-12-12 signal rule already met it.

Since `SIGNAL_RULE_FROM` a vessel needs an AIS position received within the hour to get an ETA
(`eta_serving._HEARD_WITHIN_H`). Before, most calls came from older positions. The rule reads
only what was known at issue, so the published record applies it to the earlier calls instead
of restarting: the calls that meet it are listed here, by ledger id, and the API counts those
plus every call issued since. The ledger itself is not touched.

Run once, output committed: `python -m analytics.eta_ledger_heard`. It covers a closed period,
so a rerun gives the same list for as long as `ais_snapshots` keeps that history.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from analytics.eta_serving import _HEARD_WITHIN_H, _heard_mmsis

log = logging.getLogger(__name__)

#: Start of the published record: the stricter arrival definition.
LEDGER_EPOCH = datetime(2026, 11, 9, 6, 0, tzinfo=UTC)
#: Calls issued from here on meet the signal rule by construction (deployed 11:23 UTC).
SIGNAL_RULE_FROM = datetime(2026, 12, 12, 11, 23, tzinfo=UTC)

OUT = Path(__file__).resolve().parents[1] / "app" / "static" / "eta_ledger_heard.json"


def heard_call_ids(calls: pd.DataFrame, ais_query) -> list[int]:
    """Ledger ids of the calls whose vessel was heard within the hour before issue.

    ``calls``: ledger_id, issued_at (tz-aware), subject (the mmsi as text).
    """
    ids: list[int] = []
    for issued, g in calls.groupby("issued_at"):
        at = pd.Timestamp(issued).tz_convert("UTC").tz_localize(None).to_pydatetime()
        heard = _heard_mmsis(ais_query, at)
        if not heard:
            log.warning("no vessel heard in the hour before %s: %d calls excluded", at, len(g))
        ids += [
            int(i) for i, s in zip(g["ledger_id"], g["subject"], strict=True) if int(s) in heard
        ]
    return sorted(ids)


def run() -> None:
    """Build the list from the live ledger and AIS store, and write the JSON."""
    from loaders import ledger

    from analytics.eta_labels import _default_ais_query

    cols = ["ledger_id", "issued_at", "subject"]
    calls = pd.concat([ledger.load_scored("freight")[cols], ledger.pending("freight")[cols]])
    calls["issued_at"] = pd.to_datetime(calls["issued_at"], utc=True)
    calls = calls[(calls["issued_at"] >= LEDGER_EPOCH) & (calls["issued_at"] < SIGNAL_RULE_FROM)]
    ids = heard_call_ids(calls, _default_ais_query)
    OUT.write_text(
        json.dumps(
            {
                "from": LEDGER_EPOCH.isoformat(),
                "until": SIGNAL_RULE_FROM.isoformat(),
                "heard_within_h": _HEARD_WITHIN_H,
                "n_calls": len(calls),
                "ledger_ids": ids,
            },
            separators=(",", ":"),
        )
        + "\n"
    )
    log.info("%d of %d calls were heard within %g h", len(ids), len(calls), _HEARD_WITHIN_H)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    run()
