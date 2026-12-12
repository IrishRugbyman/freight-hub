"""Exceptions the API maps to HTTP responses (see ``app.main``)."""

from __future__ import annotations


class PgUnavailable(RuntimeError):
    """PostgreSQL could not be reached, as opposed to answering with no rows."""
