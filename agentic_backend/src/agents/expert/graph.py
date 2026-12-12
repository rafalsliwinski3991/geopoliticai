"""Graph construction for the expert agent."""

from __future__ import annotations

from typing import Any, Literal

from langgraph.graph import END, START, StateGraph

from agents.expert.nodes import answer, assess, calculate, search_and_fetch
from agents.expert.state import ExpertState, PipelineState, build_initial_pipeline_state
from shared.tracing import init_tracing


def route_after_assess(state: ExpertState) -> Literal["calculate", "answer"]:
    """Go straight to the answer if the model did not request a calculation."""
    return "answer" if state["code"] is None else "calculate"


def _compile_graph() -> Any:
    pipeline = StateGraph(
        ExpertState, input_schema=PipelineState, output_schema=PipelineState
    )
    pipeline.add_node("search_and_fetch", search_and_fetch)
    pipeline.add_node("assess", assess)
    pipeline.add_node("calculate", calculate)
    pipeline.add_node("answer", answer)
    pipeline.add_edge(START, "search_and_fetch")
    pipeline.add_edge("search_and_fetch", "assess")
    pipeline.add_conditional_edges("assess", route_after_assess)
    pipeline.add_edge("calculate", "answer")
    pipeline.add_edge("answer", END)
    # No interrupt needs this state; generated code and sandbox output stay out of checkpoints.
    return pipeline.compile(name="run_expert_workflow", checkpointer=False)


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
graph = _compile_graph()


async def ask_expert(query: str, search_query: str | None = None) -> dict[str, Any]:
    """Run the expert pipeline on `query` and return the graph's final state."""
    result: dict[str, Any] = await graph.ainvoke(
        build_initial_pipeline_state(query, search_query=search_query)
    )
    return result
