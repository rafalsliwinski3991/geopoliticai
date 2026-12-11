"""Answer composition (graph node 2)."""

import json
import logging
from typing import Any, AsyncIterator

from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs
from langgraph.constants import TAG_NOSTREAM
from langgraph.types import StreamWriter

from agents.expert.calculation import (
    Calculation,
    delimit_calculation,
    trace_private_calculation_call,
)
from agents.expert.config import ANSWER_LLM_SETTINGS
from agents.expert.prompts import ANSWER_SYSTEM_PROMPT
from agents.expert.state import PipelineState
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
    state: PipelineState,
    config: RunnableConfig | None = None,
    *,
    calculation: Calculation | None = None,
    writer: StreamWriter | None = None,
) -> dict[str, Any]:
    """Write the finished answer from fetched sources in one streamed call."""
    human_prompt = build_research_prompt(state)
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

    async def stream(call_config: RunnableConfig) -> AsyncIterator[str]:
        async for chunk in astream_text(
            ANSWER_SYSTEM_PROMPT,
            human_prompt,
            config=call_config,
            settings=ANSWER_LLM_SETTINGS,
        ):
            if writer is not None:
                writer(TokenFrame(content=chunk))
            yield chunk

    tagged_config = merge_configs(config, {"tags": [TAG_NOSTREAM]})
    if calculation is None:
        return {"answer": await collect_text(stream(tagged_config))}
    with trace_private_calculation_call("answer_with_calculation", tagged_config) as (
        _,
        call_config,
    ):
        return {"answer": await collect_text(stream(call_config))}
