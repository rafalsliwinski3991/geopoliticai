"""Supervisor routing explanations remain diagnostic-only."""

from __future__ import annotations

import asyncio
import importlib
from typing import Any, cast

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Span

from agents.orchestrator.state import OrchestratorState
from agents.orchestrator.tools import DOCUMENT_TOOLS, RESEARCH_TOOLS
from shared import tracing
from unit_tests.agents.orchestrator.conftest import ScriptedChatModel

supervisor = importlib.import_module("agents.orchestrator.nodes.supervisor")

TOOL_CALL: dict[str, Any] = {
    "name": "run_expert",
    "args": {"query": "Explain the treaty"},
    "id": "call-1",
    "type": "tool_call",
}
REASON = "The question asks for geopolitical research."


@pytest.mark.parametrize(
    "tools", [RESEARCH_TOOLS, DOCUMENT_TOOLS], ids=["research", "document"]
)
def test_traced_tool_schemas_request_an_optional_diagnostic(
    monkeypatch: pytest.MonkeyPatch, tools: Any
) -> None:
    """The extra field belongs to the model's schema, not the actual tools."""
    # Arrange
    captured: list[Any] = []

    class RecordingModel:
        def bind_tools(self, bound: Any, **_: Any) -> RecordingModel:
            captured.extend(bound)
            return self

        def with_config(self, **_: Any) -> RecordingModel:
            return self

    monkeypatch.setattr(tracing, "_initialized", True)
    monkeypatch.setattr(supervisor, "build_chat_model", lambda _: RecordingModel())

    # Act
    supervisor._build_supervisor_client(tools)

    # Assert
    assert len(captured) == len(tools)
    for schema in captured:
        params = schema["function"]["parameters"]
        assert params["properties"]["trace_reason"]["type"] == "string"
        assert "trace_reason" not in params.get("required", [])
    for tool in tools:
        assert "trace_reason" not in tool.args


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("content", "reason", "source"),
    [
        ([{"type": "reasoning", "reasoning": REASON}], None, "provider"),
        ("", REASON, "prompted"),
    ],
    ids=["provider summary", "requested explanation"],
)
async def test_tool_routing_records_the_reason_without_changing_the_tool_call(
    phoenix_spans: InMemorySpanExporter,
    monkeypatch: pytest.MonkeyPatch,
    content: Any,
    reason: str | None,
    source: str,
) -> None:
    """Diagnostic text must never become tool arguments or conversation history."""
    # Arrange
    tool_call = {**TOOL_CALL, "args": {**TOOL_CALL["args"]}}
    if reason is not None:
        tool_call["args"]["trace_reason"] = reason
    model = ScriptedChatModel([AIMessage(content=content, tool_calls=[tool_call])])
    monkeypatch.setattr(supervisor, "_build_supervisor_client", lambda: model)
    state: OrchestratorState = {"messages": [HumanMessage("Explain the treaty")]}

    # Act
    result = await supervisor.supervisor(state, writer=lambda _: None)

    # Assert
    assert result == {
        "messages": [AIMessage(content="", tool_calls=[TOOL_CALL])],
        "destination": "geopolitical",
    }
    assert len(model.invocations) == 1
    span = next(s for s in phoenix_spans.get_finished_spans() if s.name == "supervisor")
    assert span.attributes is not None
    assert span.attributes["supervisor.decision.source"] == source
    assert span.attributes["supervisor.decision.explanation"] == REASON


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reason", [None, "", 42], ids=["missing", "blank", "malformed"]
)
async def test_an_unusable_tool_reason_is_removed_and_marked_missing(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch, reason: Any
) -> None:
    """Malformed model-supplied diagnostics must not reach the specialist tool."""
    # Arrange
    tool_call = {**TOOL_CALL, "args": {**TOOL_CALL["args"], "trace_reason": reason}}
    model = ScriptedChatModel([AIMessage(content="", tool_calls=[tool_call])])
    monkeypatch.setattr(supervisor, "_build_supervisor_client", lambda: model)
    state: OrchestratorState = {"messages": [HumanMessage("Explain the treaty")]}

    # Act
    result = await supervisor.supervisor(state, writer=lambda _: None)

    # Assert
    assert result["messages"] == [AIMessage(content="", tool_calls=[TOOL_CALL])]
    span = next(s for s in phoenix_spans.get_finished_spans() if s.name == "supervisor")
    assert span.attributes is not None
    assert span.attributes["supervisor.decision.source"] == "unavailable"
    assert span.attributes["supervisor.decision.missing_reason"] == "no_explanation"


@pytest.mark.anyio
async def test_chat_routing_records_a_gap_without_changing_the_answer(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat reply cannot safely be split into answer and prompted explanation."""
    # Arrange
    model = ScriptedChatModel([AIMessage(content="Hello there.")])
    monkeypatch.setattr(supervisor, "_build_supervisor_client", lambda: model)
    state: OrchestratorState = {"messages": [HumanMessage("Hello")]}

    # Act
    result = await supervisor.supervisor(state, writer=lambda _: None)

    # Assert
    assert result == {"messages": [AIMessage("Hello there.")], "destination": "other"}
    assert len(model.invocations) == 1
    span = next(s for s in phoenix_spans.get_finished_spans() if s.name == "supervisor")
    assert span.attributes is not None
    assert span.attributes["supervisor.decision.source"] == "unavailable"
    assert (
        span.attributes["supervisor.decision.missing_reason"] == "not_safely_separable"
    )


@pytest.mark.anyio
async def test_chat_routing_keeps_a_provider_summary_out_of_the_answer(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Provider reasoning blocks are diagnostic, not part of the chat reply."""
    # Arrange
    model = ScriptedChatModel(
        [
            AIMessage(
                content=[
                    {"type": "reasoning", "reasoning": REASON},
                    {"type": "text", "text": "Hello there."},
                ]
            )
        ]
    )
    monkeypatch.setattr(supervisor, "_build_supervisor_client", lambda: model)
    state: OrchestratorState = {"messages": [HumanMessage("Hello")]}

    # Act
    result = await supervisor.supervisor(state, writer=lambda _: None)

    # Assert
    assert result == {"messages": [AIMessage("Hello there.")], "destination": "other"}
    span = next(s for s in phoenix_spans.get_finished_spans() if s.name == "supervisor")
    assert span.attributes is not None
    assert span.attributes["supervisor.decision.source"] == "provider"
    assert span.attributes["supervisor.decision.explanation"] == REASON


@pytest.mark.anyio
async def test_tracing_off_leaves_the_routing_prompt_and_output_unchanged(
    captured_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Disabled tracing must not request or record diagnostic text."""
    # Arrange
    model = ScriptedChatModel([AIMessage(content="", tool_calls=[TOOL_CALL])])
    monkeypatch.setattr(supervisor, "_build_supervisor_client", lambda: model)
    state: OrchestratorState = {"messages": [HumanMessage("Explain the treaty")]}

    # Act
    result = await supervisor.supervisor(state, writer=lambda _: None)

    # Assert
    assert result["messages"] == [AIMessage(content="", tool_calls=[TOOL_CALL])]
    assert model.invocations[0][0].text == supervisor.SUPERVISOR_SYSTEM_PROMPT
    span = next(
        s for s in captured_spans.get_finished_spans() if s.name == "supervisor"
    )
    assert span.attributes is not None
    assert "supervisor.decision.source" not in span.attributes


@pytest.mark.anyio
async def test_cancellation_of_a_routing_call_is_not_converted_to_a_trace_gap(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Client cancellation must not be swallowed as a diagnostic failure."""

    # Arrange
    class CancelledModel:
        async def ainvoke(self, *_: Any, **__: Any) -> AIMessage:
            raise asyncio.CancelledError

    monkeypatch.setattr(supervisor, "_build_supervisor_client", CancelledModel)
    state: OrchestratorState = {"messages": [HumanMessage("Hello")]}

    # Act + Assert
    with pytest.raises(asyncio.CancelledError):
        await supervisor.supervisor(state, writer=lambda _: None)


def test_recording_a_reason_never_propagates_a_span_error() -> None:
    """A broken telemetry backend must not fail the user's request."""

    # Arrange
    class BrokenSpan:
        def set_attribute(self, *_: object) -> None:
            raise RuntimeError("export failed")

    # Act + Assert
    tracing.record_decision_reason(
        cast(Span, BrokenSpan()), "supervisor", REASON, "prompted"
    )
