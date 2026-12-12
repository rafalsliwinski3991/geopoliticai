"""Decide whether a calculation would help answer the question."""

from langchain_core.runnables import RunnableConfig
from langgraph.types import StreamWriter

from agents.expert.calculation import choose_calculation
from agents.expert.consts.progress import ASSESS_PROGRESS
from agents.expert.nodes.answer import build_research_prompt
from agents.expert.state import ExpertState


async def assess(
    state: ExpertState, config: RunnableConfig, writer: StreamWriter
) -> dict[str, str | None]:
    """Decide from the retrieved evidence whether a calculation would help."""
    writer(ASSESS_PROGRESS)
    code = await choose_calculation(build_research_prompt(state), config=config)
    return {"code": code}
