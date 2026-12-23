"""The date every agent works from."""

from __future__ import annotations

from datetime import UTC, date, datetime


def get_utc_today() -> date:
    """Return today's date in UTC."""
    return datetime.now(UTC).date()
