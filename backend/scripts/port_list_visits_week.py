"""One week of PREREG-port-list-visits.md, going on past a night without ships.

The locked `week_lists` stops when no ship is under way (2026-11-30 and 12-01, feed silent). This
calls it unchanged and gives such a night an empty list (docs/eta/PREREG-port-list-visits-amendments.md).

    python -m scripts.port_list_visits_week 2026-11-26 without OUT.pkl   # one version, as its own process
    python -m scripts.port_list_visits_week 2026-11-26 join WITHOUT.pkl WITH.pkl
"""

import logging
import sys

import pandas as pd
from analytics import port_list_nightly as nightly
from analytics import port_list_visits_judge as judge


def main() -> None:
    """Command line: see the module docstring."""
    week, what, *files = sys.argv[1:]
    start = pd.Timestamp(week)
    if what == "join":
        lists = pd.concat([pd.read_pickle(f) for f in files], ignore_index=True).astype(
            {"mmsi": "int64"}
        )
        assert list(lists["version"].unique()) == list(judge.VERSIONS)
        lists.to_pickle(judge._file(start))
        return
    build = nightly.build_list

    def build_or_empty(*args, **kwargs) -> pd.DataFrame:
        rows = build(*args, **kwargs)
        return rows if len(rows) else pd.DataFrame({"mmsi": pd.array([], dtype="int64")})

    nightly.build_list = build_or_empty
    judge.VERSIONS = (what,)
    judge.week_lists(start).to_pickle(files[0])


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
