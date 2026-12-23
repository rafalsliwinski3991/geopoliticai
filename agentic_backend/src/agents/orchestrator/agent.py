"""The orchestrator: a `create_agent` that picks tools and writes every answer."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatResult

from agents.orchestrator.config import (
    HISTORY_WINDOW_MESSAGES,
    MAX_MODEL_CALLS,
    ORCHESTRATOR_LLM_SETTINGS,
)
from agents.orchestrator.prompts import ORCHESTRATOR_SYSTEM_PROMPT
from agents.orchestrator.state import OrchestratorContext, OrchestratorState
from agents.orchestrator.tools import ALL_TOOLS
from agents.orchestrator.turn import (
    ANSWERED,
    NEEDS_RESEARCH,
    RESEARCHED,
    SPECIALISTS,
    find_noted,
    get_current_turn,
)
from services.llm import build_openrouter_model, require_finished
from shared.errors import LLMInvocationError
from shared.tracing import init_tracing, start_span


class _UnbuiltModel(BaseChatModel):
    """Holds `create_agent`'s model slot until a call brings the real one.

    Building a real client needs a key, and building the graph must not.
    """

    @property
    def _llm_type(self) -> str:
        return "unbuilt"

    def _generate(self, *args: Any, **kwargs: Any) -> ChatResult:
        raise NotImplementedError


def build_model() -> BaseChatModel:
    """Return the orchestrator's model; its tokens are the streamed answer."""
    return build_openrouter_model(ORCHESTRATOR_LLM_SETTINGS, user_facing=True)


def _cancel_unanswered_tool_calls(unanswered: dict[str, str]) -> list[ToolMessage]:
    """Close each tool call the thread never answered, and forget them."""
    cancellations = [
        ToolMessage(
            content=f"Tool execution for {name} was cancelled.",
            tool_call_id=call_id,
        )
        for call_id, name in unanswered.items()
    ]
    unanswered.clear()
    return cancellations


def window_history(messages: list[AnyMessage]) -> list[AnyMessage]:
    """Return the history the orchestrator is sent.

    - A conversation from before the cutover keeps its specialists' answers in
      `artifact["text"]`, which replaces the placeholder content.
    - A tool call an interrupted turn never answered gets a cancellation.
    - Only the last `HISTORY_WINDOW_MESSAGES` are kept, never starting on a
      tool result whose call was cut off.
    """
    sanitized: list[AnyMessage] = []
    unanswered: dict[str, str] = {}
    for message in messages:
        if isinstance(message, HumanMessage):
            sanitized.extend(_cancel_unanswered_tool_calls(unanswered))
        elif isinstance(message, AIMessage):
            for requested in message.tool_calls:
                if call_id := requested.get("id"):
                    unanswered[call_id] = requested["name"]
        elif isinstance(message, ToolMessage):
            unanswered.pop(message.tool_call_id, None)
            artifact = message.artifact
            if isinstance(artifact, dict) and "text" in artifact:
                message = message.model_copy(update={"content": artifact["text"]})
        sanitized.append(message)
    sanitized.extend(_cancel_unanswered_tool_calls(unanswered))

    window = sanitized[-HISTORY_WINDOW_MESSAGES:]
    while window and isinstance(window[0], ToolMessage):
        window = window[1:]
    return window


class OrchestratorRules(AgentMiddleware[OrchestratorState, OrchestratorContext]):
    """The rules code holds around each of the orchestrator's model calls."""

    async def awrap_model_call(
        self,
        request: ModelRequest[OrchestratorContext],
        handler: Callable[
            [ModelRequest[OrchestratorContext]], Awaitable[ModelResponse[Any]]
        ],
    ) -> ModelResponse[Any]:
        """Window the history, call the model, and refuse an unusable reply."""
        turn = get_current_turn(request.messages)
        calls_made = sum(isinstance(message, AIMessage) for message in turn)
        window = window_history(list(request.messages))
        with start_span("orchestrator") as span:
            span.set_attributes(
                {
                    "orchestrator.model": ORCHESTRATOR_LLM_SETTINGS.model,
                    "orchestrator.model_call": calls_made + 1,
                    "orchestrator.history_messages": len(window),
                }
            )
            if calls_made >= MAX_MODEL_CALLS:
                span.set_attribute("orchestrator.refused", "model_call_cap")
                raise LLMInvocationError("Model did not finish the turn.")
            try:
                response = await handler(
                    request.override(
                        model=build_model(),
                        messages=window,
                        # Two calls at once would both pass the once-per-turn checks.
                        model_settings={"parallel_tool_calls": False},
                    )
                )
            except Exception as exc:  # noqa: BLE001 - single provider boundary
                raise LLMInvocationError("Model call failed.") from exc
            reply = response.result[0]
            assert isinstance(reply, AIMessage)
            require_finished(reply)
            if reply.invalid_tool_calls:
                span.set_attribute("orchestrator.refused", "unparseable_tool_call")
                raise LLMInvocationError(
                    "Model returned a tool call it could not parse."
                )
            if reply.tool_calls:
                span.set_attributes(
                    {
                        "orchestrator.tool": reply.tool_calls[0]["name"],
                        "orchestrator.dropped_calls": len(reply.tool_calls) - 1,
                    }
                )
                response.result[0] = reply.model_copy(
                    update={"tool_calls": reply.tool_calls[:1]}
                )
                return response
            if not reply.text.strip():
                span.set_attribute("orchestrator.refused", "empty_answer")
                raise LLMInvocationError("Model returned an empty answer.")
            messages = request.messages
            researched = find_noted(messages, RESEARCHED)
            if find_noted(messages, NEEDS_RESEARCH) - researched:
                span.set_attribute("orchestrator.refused", "unresearched_answer")
                raise LLMInvocationError(
                    "Model answered without the research it was told to do."
                )
            # Research is charged as the answer or forecast it is for, so the
            # turn may not end without it.
            needed = {SPECIALISTS[sources] for sources in researched}
            if needed - find_noted(messages, ANSWERED):
                span.set_attribute("orchestrator.refused", "unused_research")
                raise LLMInvocationError(
                    "Model answered without the specialist its research was for."
                )
            span.set_attribute("orchestrator.tool", "")
        return response


def build_graph(checkpointer: Any | None = None) -> Any:
    """Construct and compile the orchestrator agent.

    The checkpointer is supplied by the caller, never built here:
    `make test` and `langgraph dev` must keep working with no database. A tool's
    failure raises to the API's error frame and its refund.
    """
    return create_agent(
        _UnbuiltModel(),
        ALL_TOOLS,
        system_prompt=ORCHESTRATOR_SYSTEM_PROMPT,
        middleware=[OrchestratorRules()],
        state_schema=OrchestratorState,
        context_schema=OrchestratorContext,
        checkpointer=checkpointer,
        name="orchestrator",
    )


def build_runtime_config(*, thread_id: str) -> dict[str, dict[str, Any]]:
    """Build runtime configuration for one conversation turn.

    `thread_id` is required, not optional: a checkpointed graph has no meaning
    without the thread it checkpoints into.
    """
    if not thread_id.strip():
        raise ValueError("thread_id must not be empty.")
    return {"configurable": {"thread_id": thread_id}}


# `langgraph dev` imports this module and nothing else, so module scope is
# Studio's only hook for Phoenix tracing. `init_tracing()` is idempotent and
# never raises.
init_tracing()
graph = build_graph()
