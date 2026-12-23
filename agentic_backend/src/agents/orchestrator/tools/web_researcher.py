"""Tool: search one source list and store the pages for a specialist."""

from __future__ import annotations

from typing import Any, Literal

from langchain_core.tools import tool
from langgraph.types import Command

from agents.orchestrator.tools.reply import Runtime, build_reply, charge, record_call
from agents.orchestrator.turn import RESEARCHED, find_noted
from agents.web_researcher.graph import research_web
from shared.errors import LLMInvocationError

NAME = "web_researcher"
# Which state channel each list's pages go to, and what its research costs.
PAGE_CHANNELS = {"news": "news_pages", "forecasters": "forecaster_pages"}
DESTINATIONS = {"news": "geopolitical", "forecasters": "forecast"}
REPEATED_REPLY = (
    "The {sources} list was already searched this turn; "
    "call the specialist that reads it."
)


@tool
async def web_researcher(
    question: str, sources: Literal["news", "forecasters"], runtime: Runtime
) -> Command[Any]:
    """Search one approved source list, read its pages, and store them for a specialist.

    Args:
        question: What to research, as one standalone question in English.
        sources: `news` for the `expert`, `forecasters` for the `deep_forecaster`.
    """
    if not question.strip():
        raise LLMInvocationError("Model returned a tool call with no query.")
    if sources in find_noted(runtime.state["messages"], RESEARCHED):
        record_call(NAME, "refused_repeat", sources=sources)
        return build_reply(runtime, NAME, REPEATED_REPLY.format(sources=sources))
    await charge(runtime, DESTINATIONS[sources])
    found = await research_web(question, sources, runtime.stream_writer)
    record_call(NAME, "researched", sources=sources, pages=len(found.pages))
    update: dict[str, Any] = {PAGE_CHANNELS[sources]: found.pages}
    if sources == "forecasters":
        update["forecaster_research"] = {
            "searches": found.searches,
            "failed_searches": found.failed_searches,
            "timed_out": found.timed_out,
        }
    return build_reply(
        runtime, NAME, found.findings, update=update, artifact={RESEARCHED: sources}
    )
