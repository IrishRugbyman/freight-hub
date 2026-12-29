"""Write access to ``freight_analytics.duckdb`` that the hourly job cannot undo.

``analytics.build`` copies the live file, works on the copy, then renames it over the original.
Anything written to the original in between is lost with no error: 16 US routes went that way on
2026-06-22 (written 00:02 to 00:07, during the 00:00 run). The timers run under ``flock`` on
``.analytics.lock``; a script that writes has to hold the same lock.
"""

from __future__ import annotations

import fcntl
from pathlib import Path

import duckdb


class LockedConnection:
    """A DuckDB connection that holds the analytics lock until it is closed."""

    def __init__(self, path: str | Path):
        """Wait for the lock, then open ``path`` for writing."""
        path = Path(path)
        self._lock = open(path.parent / ".analytics.lock", "a")  # noqa: SIM115
        try:
            try:
                fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("Waiting for the analytics job to finish...", flush=True)
                fcntl.flock(self._lock, fcntl.LOCK_EX)
            # Opened after the wait: the job may have just put a new file at this path.
            self._con = duckdb.connect(str(path))
        except BaseException:
            self._lock.close()
            raise

    def __getattr__(self, name: str):
        """Everything else is the DuckDB connection's."""
        return getattr(self._con, name)

    def close(self) -> None:
        """Flush to the database file, then release the lock."""
        self._con.close()
        self._lock.close()


def connect_for_write(path: str | Path) -> LockedConnection:
    """Open the analytics file for writing under the lock. Call ``close()`` when done."""
    return LockedConnection(path)
