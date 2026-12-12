"""Answer composition from fetched sources and any calculation result."""

import json
import logging
from typing import AsyncIterator, Optional

from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs
from langgraph.constants import TAG_NOSTREAM
from langgraph.types import StreamWriter

from agents.expert.calculation import delimit_calculation
from agents.expert.config import ANSWER_LLM_SETTINGS
from agents.expert.prompts import ANSWER_SYSTEM_PROMPT
from agents.expert.state import ExpertState, PipelineState
from models import Source
from services.llm import astream_text, collect_text
from shared.errors import NoSourcesError
from shared.frames import TokenFrame

logger = logging.getLogger(__name__)


def _sources_block(sources: list[Source]) -> str:
    """Render fetched sources for the prompt."""
    return "\n\n".join(
        "<SOURCE>\n"
        + json.dumps(
            {"title": source.title, "url": source.url, "text": source.text},
            ensure_ascii=False,
        ).replace("<", r"\u003c")
        + "\n</SOURCE>"
        for source in sources
    )


def build_research_prompt(state: PipelineState) -> str:
    """Present the original question with the fetched source evidence."""
    sources = state["sources"]
    if not sources:
        raise NoSourcesError("Answer node reached with no sources.")
    return (
        f"Question: {state['query']}\n\nSource documents:\n\n{_sources_block(sources)}"
    )


async def answer(
    state: ExpertState,
    config: Optional[RunnableConfig] = None,
    *,
    writer: StreamWriter = lambda _: None,
) -> dict[str, str]:
    """Write the finished answer from fetched sources in one streamed call."""
    human_prompt = build_research_prompt(state)
    calculation = state.get("calculation")
    if calculation is not None:
        human_prompt += "\n\n" + delimit_calculation(
            "calculation",
            code=calculation.code,
            stdout=calculation.result.stdout,
            truncated=calculation.result.truncated,
        )
    logger.info(
        "answer: %d sources, prompt %d chars", len(state["sources"]), len(human_prompt)
    )

    async def stream() -> AsyncIterator[str]:
        async for chunk in astream_text(
            ANSWER_SYSTEM_PROMPT,
            human_prompt,
            config=merge_configs(config, {"tags": [TAG_NOSTREAM]}),
            settings=ANSWER_LLM_SETTINGS,
        ):
            writer(TokenFrame(content=chunk))
            yield chunk

    return {"answer": await collect_text(stream())}
