"""Whole turns through the endpoint and the real orchestrator graph.

The orchestrator's model is scripted and the three specialists are faked, so
these hold the rules that span the graph, the stream, and the quota.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from api import quota as quota_module
from api import stream
from api.app import app
from shared.config import FORECAST_TURN_COST, MAX_DAILY_REFUND_UNITS
from shared.errors import LLMInvocationError, NoSourcesError
from unit_tests.agents.orchestrator.specialists import (
    FakeSpecialists,
    agent_module,
    ask_expert,
    ask_forecaster,
    calls,
    research_forecasters,
    research_news,
)
from unit_tests.agents.scripted import ScriptedModel
from unit_tests.api.conftest import CHARGE_DAY, RecordingQuota, _events

FINAL = "Final [BBC](https://bbc.com/a)."
BOTH_COST = FORECAST_TURN_COST + 1
BOTH = [
    research_news(),
    ask_expert(),
    research_forecasters(),
    ask_forecaster(),
    AIMessage(FINAL),
]


@pytest.fixture
def specialists(monkeypatch: pytest.MonkeyPatch) -> FakeSpecialists:
    fake = FakeSpecialists()
    fake.install(monkeypatch)
    return fake


async def post_turn(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, replies: list[Any]
) -> list[dict[str, Any]]:
    """Post one turn against the real graph; return the frames the browser gets."""
    model = ScriptedModel(responses=list(replies))
    monkeypatch.setattr(agent_module, "build_model", lambda: model)
    monkeypatch.setattr(
        app.state, "graph", agent_module.build_graph(InMemorySaver()), raising=False
    )
    async with client:
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "q", "thread_id": "t-1"}
        )
    return _events(response.text)


@pytest.mark.anyio
async def test_a_greeting_streams_the_answer_and_charges_nothing(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    specialists: FakeSpecialists,
) -> None:
    """Chat turns are free."""
    # Arrange
    replies = [AIMessage("Hello!")]

    # Act
    frames = await post_turn(client, monkeypatch, replies)

    # Assert
    assert [f["type"] for f in frames] == ["progress", "progress", "token", "result"]
    assert frames[-1]["output"] == "Hello!"
    assert quota.calls == []


@pytest.mark.anyio
async def test_a_research_turn_answers_with_the_orchestrators_text(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    specialists: FakeSpecialists,
) -> None:
    """Neither the findings nor the expert's draft is the answer."""
    # Arrange
    replies = [research_news(), ask_expert(), AIMessage(FINAL)]

    # Act
    frames = await post_turn(client, monkeypatch, replies)

    # Assert
    assert frames[-1] == {"type": "result", "output": FINAL, "truncated": False}
    assert [f["content"] for f in frames if f["type"] == "token"] == [FINAL]
    assert "Analysing the sources..." in [f.get("label") for f in frames]
    assert [call[-1] for call in quota.charged()] == [1]


@pytest.mark.anyio
async def test_text_written_before_a_tool_call_is_taken_back(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    specialists: FakeSpecialists,
) -> None:
    """A model may announce what it is about to do; the answer must not start
    with that."""
    # Arrange
    announced = calls(
        ("web_researcher", {"question": "q", "sources": "news"}),
        text="Let me look that up.",
    )

    # Act
    frames = await post_turn(
        client, monkeypatch, [announced, ask_expert(), AIMessage(FINAL)]
    )

    # Assert
    assert frames[-1]["output"] == FINAL


@pytest.mark.anyio
async def test_an_analysis_and_a_forecast_together_cost_both_prices(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    specialists: FakeSpecialists,
) -> None:
    """Each list's research is paid for on its own."""
    # Arrange
    replies = BOTH

    # Act
    await post_turn(client, monkeypatch, replies)

    # Assert
    assert [call[-1] for call in quota.charged()] == [1, FORECAST_TURN_COST]
    assert quota.refunds() == []


@pytest.mark.anyio
async def test_an_unaffordable_forecast_is_refused_before_any_research(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    specialists: FakeSpecialists,
) -> None:
    """Research costs money the user's quota does not cover."""

    # Arrange
    async def nearly_spent(pool: Any, *, user_id: int) -> int:
        return 45

    monkeypatch.setattr(quota_module, "quota_used", nearly_spent)

    # Act
    frames = await post_turn(client, monkeypatch, [research_forecasters()])

    # Assert
    assert frames[-1]["type"] == "error"
    assert frames[-1]["status"] == 429
    assert specialists.researched == []
    assert quota.calls == []


@pytest.mark.anyio
async def test_a_forecast_refused_after_the_analysis_gives_the_first_unit_back(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    specialists: FakeSpecialists,
) -> None:
    """The turn produced no answer, so nothing it charged may stay spent."""

    # Arrange
    async def nearly_spent(pool: Any, *, user_id: int) -> int:
        return 45

    monkeypatch.setattr(quota_module, "quota_used", nearly_spent)

    # Act
    frames = await post_turn(client, monkeypatch, BOTH)

    # Assert
    assert frames[-1]["status"] == 429
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, 1)]


@pytest.mark.anyio
async def test_a_failed_turn_gives_back_what_its_research_charged(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    specialists: FakeSpecialists,
) -> None:
    """A research failure ends in an error frame with today's refund rule."""
    # Arrange
    specialists.research_error = NoSourcesError("nothing readable")

    # Act
    frames = await post_turn(client, monkeypatch, [research_news()])

    # Assert
    assert frames[-1] == {
        "type": "error",
        "status": NoSourcesError.status,
        "message": "nothing readable",
    }
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, 1)]


@pytest.mark.anyio
async def test_a_failed_turn_with_two_charges_refunds_the_larger_one_first(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    specialists: FakeSpecialists,
) -> None:
    """The daily refund cap is one forecast, so refunding the single unit first
    would block the forecast's refund."""
    # Arrange
    specialists.forecast_error = LLMInvocationError("council failed")

    # Act
    await post_turn(client, monkeypatch, BOTH)

    # Assert
    assert MAX_DAILY_REFUND_UNITS < BOTH_COST
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, FORECAST_TURN_COST)]


def test_only_the_orchestrators_model_node_writes_the_answer() -> None:
    """A second node in this set would print a specialist's text twice."""
    # Arrange
    expected = frozenset({"model"})

    # Act
    nodes = stream.ANSWER_NODES

    # Assert
    assert nodes == expected
