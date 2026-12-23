"""Tool: the expert's cited answer from the stored news pages."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import tool
from langgraph.types import Command

from agents.expert.agent import write_expert_answer
from agents.orchestrator.consts.progress import EXPERT_PROGRESS
from agents.orchestrator.tools.reply import (
    Runtime,
    build_reply,
    charge,
    record_call,
    refuse_specialist,
)
from agents.orchestrator.turn import ANSWERED, RESEARCHED, find_noted
from shared.errors import LLMInvocationError

NAME = "expert"


@tool
async def expert(question: str, runtime: Runtime) -> Command[Any]:
    """Write a cited answer from the stored news pages.

    Call `web_researcher` with `sources="news"` first, unless the stored pages
    already cover the question.

    Args:
        question: The user's question as a standalone question, in the user's language.
    """
    if not question.strip():
        raise LLMInvocationError("Model returned a tool call with no query.")
    pages = runtime.state.get("news_pages", [])
    if refusal := refuse_specialist(runtime, NAME, "news", pages):
        return refusal
    # A turn that searched has already paid; one reusing stored pages pays here.
    reused = "news" not in find_noted(runtime.state["messages"], RESEARCHED)
    if reused:
        await charge(runtime, "geopolitical")
    runtime.stream_writer(EXPERT_PROGRESS)
    answer = await write_expert_answer(question, pages)
    record_call(NAME, "answered", pages=len(pages), reused_pages=reused)
    return build_reply(runtime, NAME, answer, artifact={ANSWERED: NAME})
