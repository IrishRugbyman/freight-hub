"""Per-stage peak-memory tracing for the batch job (ROADMAP Phase 10.1).

The derived job runs under a cgroup ``MemoryMax``; systemd records one ``MemoryPeak`` for
the whole run, which cannot say which stage set it. This module reads the process's own
peak resident set (``VmHWM``) and resets it between stages, so every stage logs the peak
it reached by itself.

Linux only. Writing ``5`` to ``/proc/self/clear_refs`` resets ``VmHWM`` to the current
RSS (kernel >= 4.0). Elsewhere, or when /proc is unreadable, the peak reads as ``None``
and :func:`stage` logs the elapsed time alone: tracing never fails the job.

Scale: ``VmHWM`` is the process RSS. systemd's cgroup figure reads about 1.17x higher on
this job because it also counts page cache (``backend/CLAUDE.md``), so compare stages with
each other through this log and compare against the cap through ``MemoryPeak``.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

_STATUS = Path("/proc/self/status")
_CLEAR_REFS = Path("/proc/self/clear_refs")


def parse_kib(status_text: str, field: str) -> int | None:
    """Return a ``/proc/<pid>/status`` field in KiB (``VmHWM:   123 kB`` -> 123), or None."""
    prefix = f"{field}:"
    for line in status_text.splitlines():
        if line.startswith(prefix):
            parts = line[len(prefix) :].split()
            if parts and parts[0].isdigit():
                return int(parts[0])
            return None
    return None


def _read_kib(field: str) -> int | None:
    try:
        return parse_kib(_STATUS.read_text(), field)
    except OSError:
        return None


def peak_mb() -> float | None:
    """Peak RSS since the last :func:`reset_peak` (or process start), in MB."""
    kib = _read_kib("VmHWM")
    return None if kib is None else kib / 1024.0


def rss_mb() -> float | None:
    """Current RSS in MB."""
    kib = _read_kib("VmRSS")
    return None if kib is None else kib / 1024.0


def reset_peak() -> bool:
    """Reset the peak RSS mark to the current RSS. Returns False where unsupported."""
    try:
        _CLEAR_REFS.write_text("5")
    except OSError:
        return False
    return True


def _fmt(mb: float | None) -> str:
    return "n/a" if mb is None else f"{mb:.0f} MB"


# Peaks of the stages currently open, innermost last. A nested stage resets the kernel's
# mark on entry, which would erase what its enclosing stages had reached so far, so the
# mark is folded into every open stage first.
_open: list[float] = []


def _fold() -> None:
    mb = peak_mb()
    if mb is not None:
        for i, v in enumerate(_open):
            _open[i] = max(v, mb)


@contextmanager
def stage(name: str, logger: logging.Logger) -> Generator[None]:
    """Log ``<name>: <s>s, peak RSS <MB> (start <MB>, end <MB>)`` around a block.

    The peak is the block's own (the mark is reset on entry) and includes any stage
    nested inside it. The line is logged even when the block raises, so a stage that
    dies of memory still leaves its peak behind.
    """
    _fold()
    supported = reset_peak()
    start = rss_mb()
    _open.append(start or 0.0)
    t0 = time.perf_counter()
    try:
        yield
    finally:
        _fold()
        own = _open.pop()
        logger.info(
            "%s: %.1fs, peak RSS %s (start %s, end %s)",
            name,
            time.perf_counter() - t0,
            _fmt(own if supported else None),
            _fmt(start),
            _fmt(rss_mb()),
        )
