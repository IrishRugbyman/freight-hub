"""Route scripts write under the hourly job's lock, or the job's file swap drops their rows."""

from __future__ import annotations

import fcntl
import importlib.util
import re
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "pipelines"


def _helper():
    spec = importlib.util.spec_from_file_location("_analytics_db", SCRIPTS / "_analytics_db.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _lock_is_free(folder: Path) -> bool:
    with open(folder / ".analytics.lock", "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True


def test_connect_for_write_holds_the_lock_until_closed(tmp_path):
    con = _helper().connect_for_write(tmp_path / "a.duckdb")
    con.execute("CREATE TABLE t AS SELECT 1 x")
    assert not _lock_is_free(tmp_path)
    con.close()
    assert _lock_is_free(tmp_path)


def test_connect_for_write_failed_open_releases_the_lock(tmp_path):
    (tmp_path / "a.duckdb").write_text("not a database, and long enough to be read as one" * 100)
    with pytest.raises(Exception, match="valid DuckDB"):
        _helper().connect_for_write(tmp_path / "a.duckdb")
    assert _lock_is_free(tmp_path)


@pytest.mark.parametrize("script", sorted(SCRIPTS.glob("ingest_*.py")), ids=lambda p: p.stem)
def test_script_never_opens_the_file_for_writing_without_the_lock(script):
    for call in re.findall(r"duckdb\.connect\([^\n]*", script.read_text()):
        assert "read_only=True" in call, call
