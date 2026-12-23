"""Unit tests for `evals.orchestrator_fixed`: the real graph with a scripted model."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage

from evals.orchestrator_fixed import run_orchestrator_fixed
from unit_tests.agents.orchestrator.specialists import (
    agent_module,
    ask_expert,
    ask_forecaster,
    research_forecasters,
    research_news,
)
from unit_tests.agents.scripted import ScriptedModel

CONVERSATION = [
    {"role": "user", "content": "What did NATO agree?"},
    {"role": "assistant", "content": "A 5% target."},
    {"role": "user", "content": "And who objected?"},
]


async def route(monkeypatch: pytest.MonkeyPatch, replies: list[Any]) -> Any:
    model = ScriptedModel(responses=replies)
    monkeypatch.setattr(agent_module, "build_model", lambda: model)
    output = await run_orchestrator_fixed({"messages": CONVERSATION})
    return output, model


@pytest.mark.anyio
async def test_an_expert_turn_reports_both_questions_the_orchestrator_wrote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The judges grade the standalone rewrite and the English search question
    separately, and the orchestrator writes each into a different call."""
    # Arrange
    replies = [
        research_news("Who objected to the 5% target?"),
        ask_expert("Who objected to 5%?"),
        AIMessage("Spain."),
    ]

    # Act
    output, model = await route(monkeypatch, replies)

    # Assert
    assert output == {
        "destination": "geopolitical",
        "standalone_query": "Who objected to 5%?",
        "search_query": "Who objected to the 5% target?",
        "answer": "Spain.",
    }
    assert [m.text for m in model.prompts[0][1:]] == [
        "What did NATO agree?",
        "A 5% target.",
        "And who objected?",
    ]


@pytest.mark.anyio
async def test_a_forecast_turn_reports_the_forecasters_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A forecast is a destination of its own, judged on the forecaster's question."""
    # Arrange
    replies = [
        research_forecasters("Will the target be met?"),
        ask_forecaster("Will it be met?"),
        AIMessage("Unlikely."),
    ]

    # Act
    output, _ = await route(monkeypatch, replies)

    # Assert
    assert output == {
        "destination": "forecast",
        "standalone_query": "Will it be met?",
        "search_query": "Will the target be met?",
        "answer": "Unlikely.",
    }


@pytest.mark.anyio
async def test_a_turn_answered_without_a_tool_is_reported_as_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chat turns have no rewrite to judge."""
    # Arrange
    replies = [AIMessage("Hello! How can I help you today?")]

    # Act
    output, _ = await route(monkeypatch, replies)

    # Assert
    assert output == {
        "destination": "other",
        "standalone_query": "",
        "search_query": "",
        "answer": "Hello! How can I help you today?",
    }
