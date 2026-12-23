"""Answer composition from fetched sources."""

import logging
from typing import AsyncIterator, Optional

from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs
from langgraph.constants import TAG_NOSTREAM
from langgraph.types import StreamWriter

from agents.expert.agent import render_pages
from agents.expert.config import ANSWER_LLM_SETTINGS
from agents.expert.prompts import ANSWER_SYSTEM_PROMPT
from agents.expert.state import PipelineState
from services.llm import astream_text, collect_text
from shared.errors import NoSourcesError
from shared.frames import TokenFrame

logger = logging.getLogger(__name__)


def build_research_prompt(state: PipelineState) -> str:
    """Present the original question with the fetched source evidence."""
    sources = state["sources"]
    if not sources:
        raise NoSourcesError("Answer node reached with no sources.")
    return f"Question: {state['query']}\n\nSource documents:\n\n{render_pages(sources)}"


async def answer(
    state: PipelineState,
    config: Optional[RunnableConfig] = None,
    *,
    writer: StreamWriter = lambda _: None,
) -> dict[str, str]:
    """Write the finished answer from fetched sources in one streamed call."""
    human_prompt = build_research_prompt(state)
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
