"""Execute the calculation selected in the assessment."""

from langchain_core.runnables import RunnableConfig
from langgraph.types import StreamWriter

from agents.expert.calculation import Calculation, run_calculation
from agents.expert.consts.progress import CALCULATE_PROGRESS
from agents.expert.nodes.answer import build_research_prompt
from agents.expert.state import ExpertState


async def calculate(
    state: ExpertState, config: RunnableConfig, writer: StreamWriter
) -> dict[str, Calculation]:
    """Execute the selected calculation with the evidence needed for correction."""
    writer(CALCULATE_PROGRESS)
    code = state["code"]
    assert code is not None
    result = await run_calculation(code, build_research_prompt(state), config=config)
    return {"calculation": result}
