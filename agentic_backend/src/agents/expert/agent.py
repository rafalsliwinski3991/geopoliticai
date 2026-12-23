"""The expert: writes a cited answer from pages the researcher stored.

A `create_agent` with no tools, so it can only write. It runs without a
checkpointer: fetched page text stays out of the conversation's checkpoints.
"""

from __future__ import annotations

import json

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from agents.expert.config import EXPERT_LLM_SETTINGS
from agents.expert.prompts import ANSWER_SYSTEM_PROMPT
from models import Source
from services.llm import build_openrouter_model, require_finished
from shared.clock import get_utc_today
from shared.errors import LLMInvocationError, NoSourcesError
from shared.tracing import start_span

EXPERT_FAILED_MESSAGE = "The expert's answer failed."


def build_model() -> BaseChatModel:
    """Return the expert's model."""
    return build_openrouter_model(EXPERT_LLM_SETTINGS)


def render_pages(pages: list[Source]) -> str:
    """Render each page as one JSON record the answer can cite by its URL."""
    return "\n\n".join(
        "<SOURCE>\n"
        + json.dumps(
            {"title": page.title, "url": page.url, "text": page.text},
            ensure_ascii=False,
        ).replace("<", r"\u003c")
        + "\n</SOURCE>"
        for page in pages
    )


def build_expert_prompt(question: str, pages: list[Source]) -> str:
    """Put the pages first and the question last, so follow-ups reuse the cache."""
    return (
        f"Source documents:\n\n{render_pages(pages)}\n\n"
        f"Today is {get_utc_today().isoformat()}.\n\nQuestion: {question}"
    )


async def write_expert_answer(question: str, pages: list[Source]) -> str:
    """Return the cited answer to `question` from `pages`."""
    if not pages:
        raise NoSourcesError("The expert was given no page to write from.")
    agent = create_agent(
        build_model(),
        system_prompt=ANSWER_SYSTEM_PROMPT,
        checkpointer=False,
        name="expert",
    )
    prompt = build_expert_prompt(question, pages)
    with start_span("write_expert_answer") as span:
        span.set_attributes(
            {
                "expert.model": EXPERT_LLM_SETTINGS.model,
                "expert.pages": len(pages),
                "expert.prompt_chars": len(prompt),
            }
        )
        try:
            result = await agent.ainvoke({"messages": [HumanMessage(prompt)]})
        except Exception as exc:  # noqa: BLE001 - single provider boundary
            raise LLMInvocationError(EXPERT_FAILED_MESSAGE) from exc
        reply = result["messages"][-1]
        require_finished(reply)
        answer = str(reply.text).strip()
        span.set_attribute("expert.answer_chars", len(answer))
    if not answer:
        raise LLMInvocationError(EXPERT_FAILED_MESSAGE)
    return answer
