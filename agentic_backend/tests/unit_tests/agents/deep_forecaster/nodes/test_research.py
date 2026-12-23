"""Unit tests for `agents.deep_forecaster.nodes.research`."""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from typing import Any

import pytest

from agents.deep_forecaster.consts.progress import RESEARCH_LABEL
from agents.deep_forecaster.state import ForecastRun, ResearchOutcome
from agents.web_researcher.state import Research
from models import Source
from shared.errors import NoSourcesError
from shared.frames import ProgressFrame

research_module: Any = importlib.import_module("agents.deep_forecaster.nodes.research")

QUESTION = "Will the ceasefire hold?"
PAGE = Source("t", "https://fiia.fi/a", "text")


def _runtime(events: list[object]) -> SimpleNamespace:
    return SimpleNamespace(context=ForecastRun(), stream_writer=events.append)


@pytest.mark.anyio
async def test_research_reads_the_forecasters_and_passes_their_pages_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The council reads whole pages and the answer reports how research went."""
    # Arrange
    asked: list[tuple[str, str]] = []

    async def fake_research(question: str, source_list: str, writer: Any) -> Research:
        asked.append((question, source_list))
        return Research([PAGE], "findings", 3, 1, True)

    monkeypatch.setattr(research_module, "research_web", fake_research)
    events: list[object] = []

    # Act
    update = await research_module.research({"question": QUESTION}, _runtime(events))

    # Assert
    assert asked == [(QUESTION, "forecasters")]
    assert update == {
        "sources": [PAGE],
        "research": ResearchOutcome(searches=3, failed_searches=1, timed_out=True),
    }
    assert events == [ProgressFrame(node="deep_forecaster", label=RESEARCH_LABEL)]


@pytest.mark.anyio
async def test_research_that_reads_nothing_ends_the_forecast(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A council with no writing to read would vote on nothing."""

    # Arrange
    async def fake_research(question: str, source_list: str, writer: Any) -> Research:
        raise NoSourcesError("none")

    monkeypatch.setattr(research_module, "research_web", fake_research)

    # Act + Assert
    with pytest.raises(NoSourcesError):
        await research_module.research({"question": QUESTION}, _runtime([]))
