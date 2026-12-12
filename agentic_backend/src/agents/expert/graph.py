"""Graph construction for the expert agent."""

from __future__ import annotations

from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.func import entrypoint
from langgraph.pregel import Pregel
from langgraph.types import StreamWriter

from agents.expert.calculation import choose_calculation, run_calculation
from agents.expert.consts.progress import ASSESS_PROGRESS, CALCULATE_PROGRESS
from agents.expert.nodes import answer, search_and_fetch
from agents.expert.nodes.answer import build_research_prompt
from agents.expert.state import PipelineState, build_initial_pipeline_state
from shared.tracing import init_tracing


@entrypoint()
async def run_expert_workflow(
    state: PipelineState, config: RunnableConfig, writer: StreamWriter
) -> dict[str, Any]:
    """Gather sources, optionally calculate, then stream and return the answer."""
    retrieved = await search_and_fetch(state)
    gathered: PipelineState = {**state, "sources": retrieved["sources"]}
    prompt = build_research_prompt(gathered)
    writer(ASSESS_PROGRESS)
    code = await choose_calculation(prompt, config=config)
    calculation = None
    if code is not None:
        writer(CALCULATE_PROGRESS)
        calculation = await run_calculation(code, prompt, config=config)
    return {
        **gathered,
        **await answer(gathered, config=config, calculation=calculation, writer=writer),
    }


def build_graph() -> Any:
    """Return the compiled expert workflow."""
    return graph


def build_runtime_config(*, thread_id: str | None = None) -> dict[str, dict[str, Any]]:
    """Build runtime configuration shared by entrypoints."""
    configurable: dict[str, Any] = {}
    if thread_id is not None:
        if not thread_id.strip():
            raise ValueError("thread_id must not be empty when provided.")
        configurable["thread_id"] = thread_id
    return {"configurable": configurable}


# `langgraph dev` imports this module and nothing else, so module scope is
# Studio's only hook for Phoenix tracing. `init_tracing()` is idempotent and
# never raises, so this is not orchestration leaking back into construction.
init_tracing()
graph = cast("Pregel[Any, None, PipelineState, Any]", run_expert_workflow)


async def ask_expert(query: str, search_query: str | None = None) -> dict[str, Any]:
    """Run the expert pipeline on `query` and return the graph's final state."""
    result: dict[str, Any] = await graph.ainvoke(
        build_initial_pipeline_state(query, search_query=search_query)
    )
    return result
