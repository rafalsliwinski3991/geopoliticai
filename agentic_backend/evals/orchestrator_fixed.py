"""orchestrator_fixed eval: the orchestrator routes and rewrites recorded conversations,
then relays a recorded specialist answer."""

from __future__ import annotations

import asyncio
from typing import Any

from evals.helpers.graph import load_messages, load_sources, record_specialists
from evals.helpers.run import run
from evals.judges.orchestrator_fixed import judges


async def run_orchestrator_fixed(input: dict[str, Any]) -> dict[str, Any]:
    """Evaluate one turn's routing: which specialists, and the questions they were handed.

    A turn with both reports the expert's questions; its forecast is judged on
    the final answer. A case's `sources` are what the stand-in researcher reads.
    """
    from agents.orchestrator.agent import build_graph

    asked: dict[str, str] = {}
    with record_specialists(asked, load_sources(input.get("sources", []))):
        result = await build_graph().ainvoke(
            {"messages": load_messages(input["messages"])}
        )
    if "deep_forecaster" in asked and "expert" in asked:
        destination, specialist, sources = "both", "expert", "news"
    elif "deep_forecaster" in asked:
        destination, specialist, sources = "forecast", "deep_forecaster", "forecasters"
    elif "expert" in asked:
        destination, specialist, sources = "geopolitical", "expert", "news"
    else:
        destination, specialist, sources = "other", "", ""

    return {
        "destination": destination,
        "standalone_query": asked.get(specialist, ""),
        "search_query": asked.get(sources, ""),
        "answer": result["messages"][-1].text,
    }


if __name__ == "__main__":
    asyncio.run(
        run(
            eval_name="orchestrator_fixed",
            task=run_orchestrator_fixed,
            judges=judges(),
        )
    )
