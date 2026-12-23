"""Tool: the Delphi council's forecast on the stored forecasters' pages."""

from __future__ import annotations

from typing import Any, Literal

from langchain_core.tools import tool
from langgraph.types import Command

from agents.deep_forecaster import forecast
from agents.deep_forecaster.state import ResearchOutcome
from agents.orchestrator.tools.reply import (
    Runtime,
    build_reply,
    charge,
    record_call,
    refuse_specialist,
)
from agents.orchestrator.turn import ANSWERED, RESEARCHED, find_noted
from shared.errors import LLMInvocationError

NAME = "deep_forecaster"


@tool
async def deep_forecaster(
    question: str,
    asked_with: Literal["forecast", "predict", "probability", "odds", "delphi"],
    language: Literal["en", "pl"],
    runtime: Runtime,
) -> Command[Any]:
    """Run a Delphi forecast, only when the user explicitly asks for a forecast or prediction; a bare question about the future is not such a request.

    Call `web_researcher` with `sources="forecasters"` first, unless the stored
    pages already cover the question.

    Args:
        question: The user's question, with elided references resolved and nothing added, in the user's language.
        asked_with: The keyword for the word the user's latest message itself uses (a Polish word such as prognoza counts as forecast). If it contains none of them, use the expert instead.
        language: The language of the user's latest message: `pl` for Polish, `en` for English.
    """
    if not question.strip():
        raise LLMInvocationError("Model returned a tool call with no query.")
    pages = runtime.state.get("forecaster_pages", [])
    if refusal := refuse_specialist(runtime, NAME, "forecasters", pages):
        return refusal
    reused = "forecasters" not in find_noted(runtime.state["messages"], RESEARCHED)
    if reused:
        await charge(runtime, "forecast")
    research = ResearchOutcome(**runtime.state["forecaster_research"])
    answer = await forecast(question, pages, research, language)
    record_call(NAME, "answered", pages=len(pages), reused_pages=reused)
    return build_reply(runtime, NAME, answer, artifact={ANSWERED: NAME})
