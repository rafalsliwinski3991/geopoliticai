"""Graph construction for the document agent."""

from __future__ import annotations

from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.func import entrypoint
from langgraph.pregel import Pregel
from langgraph.runtime import Runtime
from langgraph.types import StreamWriter

from agents.document_handler.nodes import answer, retrieve
from agents.document_handler.state import (
    DocumentContext,
    DocumentSearch,
    DocumentState,
    build_initial_document_state,
)
from shared.tracing import init_tracing


@entrypoint(context_schema=DocumentContext)
async def run_document_workflow(
    state: DocumentState,
    runtime: Runtime[DocumentContext],
    config: RunnableConfig,
    writer: StreamWriter,
) -> dict[str, Any]:
    """Retrieve context-scoped excerpts and stream the cited answer."""
    retrieved = await retrieve(state, runtime, config=config)
    gathered: DocumentState = {
        **state,
        "search_query": retrieved["search_query"],
        "language": retrieved["language"],
        "chunks": retrieved["chunks"],
    }
    return {**gathered, **await answer(gathered, config=config, writer=writer)}


def build_graph() -> Any:
    """Return the compiled document workflow."""
    return graph


# `langgraph dev` imports this module and nothing else, so module scope is
# Studio's only hook for Phoenix tracing.
init_tracing()
# LangGraph 1.2.12's decorator return annotation omits the configured context.
graph = cast("Pregel[Any, DocumentContext, DocumentState, Any]", run_document_workflow)


async def ask_document(
    query: str, history: list[str], search: DocumentSearch
) -> dict[str, Any]:
    """Answer `query` from the thread's document and return the final state."""
    result: dict[str, Any] = await graph.ainvoke(
        build_initial_document_state(query, history),
        context=DocumentContext(search=search),
    )
    return result
