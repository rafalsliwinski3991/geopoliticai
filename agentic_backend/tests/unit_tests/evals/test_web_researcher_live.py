"""Unit tests for `evals.web_researcher_live`; no Brave search or model call happens."""

from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import patch

import pytest

from agents.web_researcher.state import Research
from evals.web_researcher_live import run_web_researcher_live
from models import Source


@pytest.mark.anyio
async def test_the_live_researcher_returns_its_findings_pages_and_day() -> None:
    """The judges read the pages the run read, and need the day to grade "this year"."""
    # Arrange
    page = Source(title="T", url="https://news.example/a", text="body", author="Ann")
    asked: list[tuple[str, str]] = []

    async def research_web(question: str, source_list: str, writer: Any) -> Research:
        asked.append((question, source_list))
        return Research([page], "Found.", 1, failed_searches=0, timed_out=False)

    # Act
    with (
        patch("agents.web_researcher.graph.research_web", research_web),
        patch("shared.clock.get_utc_today", lambda: date(2026, 12, 23)),
    ):
        output = await run_web_researcher_live(
            {"query": "q", "source_list": "forecasters"}
        )

    # Assert
    assert asked == [("q", "forecasters")]
    assert output == {
        "findings": "Found.",
        "sources": [
            {
                "title": "T",
                "url": "https://news.example/a",
                "text": "body",
                "author": "Ann",
            }
        ],
        "today": "2026-12-23",
    }
