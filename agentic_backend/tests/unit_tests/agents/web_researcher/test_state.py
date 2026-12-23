"""Unit tests for `agents.web_researcher.state`."""

from __future__ import annotations

import pytest

from agents.web_researcher.state import ResearchRun
from models import Source

FORECASTER_PAGES = 40


@pytest.mark.parametrize(
    ("recorded", "in_flight", "room"),
    [(38, 0, 2), (38, 1, 1), (38, 2, 0)],
    ids=["two free", "one read in flight", "full counting reads in flight"],
)
def test_reads_in_flight_count_against_the_page_cap(
    recorded: int, in_flight: int, room: int
) -> None:
    """Parallel reads must not overshoot the cap between the check and the fetch."""
    # Arrange
    run = ResearchRun("forecasters", lambda _: None)
    for number in range(recorded):
        url = f"https://fiia.fi/{number}"
        run.pages[url] = Source("t", url, "text")
    run.reserved = in_flight

    # Act
    left = run.room_left()

    # Assert
    assert run.limits.max_pages == FORECASTER_PAGES
    assert left == room


def test_each_url_has_one_read_lock() -> None:
    """Two calls for one page must not fetch it twice."""
    # Arrange
    run = ResearchRun("news", lambda _: None)

    # Act
    first = run.lock_for("https://bbc.com/1")
    again = run.lock_for("https://bbc.com/1")
    other = run.lock_for("https://bbc.com/2")

    # Assert
    assert again is first
    assert other is not first
