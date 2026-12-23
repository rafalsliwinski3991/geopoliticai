"""What every tool does: answer the orchestrator, charge, and record why."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.prebuilt import ToolRuntime
from langgraph.types import Command

from agents.orchestrator.state import OrchestratorContext, OrchestratorState
from agents.orchestrator.turn import ANSWERED, NEEDS_RESEARCH, find_noted
from shared.tracing import start_span

Runtime = ToolRuntime[OrchestratorContext, OrchestratorState]

NEEDS_RESEARCH_REPLY = (
    "No {sources} pages are stored. Call web_researcher with sources='{sources}' first."
)
ANSWERED_REPLY = (
    "The {name} has already answered this turn; write the final answer from its result."
)


def build_reply(
    runtime: Runtime,
    name: str,
    content: str,
    *,
    update: dict[str, Any] | None = None,
    artifact: dict[str, str] | None = None,
) -> Command[Any]:
    """Return the tool's result, with any state it stores."""
    message = ToolMessage(
        content,
        tool_call_id=runtime.tool_call_id or "",
        name=name,
        artifact=artifact or {},
    )
    return Command(update={**(update or {}), "messages": [message]})


async def charge(runtime: Runtime, destination: str) -> None:
    """Charge the turn for `destination`, when the run counts turns."""
    if runtime.context is not None and runtime.context.charge is not None:
        await runtime.context.charge(destination)


def record_call(name: str, outcome: str, **attributes: Any) -> None:
    """Record what a tool decided on its own span."""
    with start_span("orchestrator_tool") as span:
        span.set_attributes(
            {"tool.name": name, "tool.outcome": outcome}
            | {f"tool.{key}": value for key, value in attributes.items()}
        )


def refuse_specialist(
    runtime: Runtime, name: str, sources: str, pages: object
) -> Command[Any] | None:
    """Return why a specialist cannot run now, or None when it can.

    It runs once per turn, and only with pages of its own list.
    """
    if name in find_noted(runtime.state["messages"], ANSWERED):
        record_call(name, "refused_repeat")
        return build_reply(runtime, name, ANSWERED_REPLY.format(name=name))
    if not pages:
        record_call(name, "needs_research")
        return build_reply(
            runtime,
            name,
            NEEDS_RESEARCH_REPLY.format(sources=sources),
            artifact={NEEDS_RESEARCH: sources},
        )
    return None
