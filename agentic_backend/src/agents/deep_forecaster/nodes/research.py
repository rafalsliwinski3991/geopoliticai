"""The research step (graph node 1): the forecasters' own writing on the question.

`web_researcher` does the searching and reading on its `forecasters` list; the
node passes on the pages it recorded, never its findings.
"""

from __future__ import annotations

from typing import Any

from langgraph.runtime import Runtime

from agents.deep_forecaster.consts.progress import RESEARCH_LABEL
from agents.deep_forecaster.state import ForecastRun, ForecastState, ResearchOutcome
from agents.web_researcher.graph import research_web


async def research(
    state: ForecastState, runtime: Runtime[ForecastRun]
) -> dict[str, Any]:
    """Collect the forecasters' writing on the question; return what was read."""
    runtime.context.enter(RESEARCH_LABEL, runtime.stream_writer)
    found = await research_web(state["question"], "forecasters", runtime.stream_writer)
    return {
        "sources": found.pages,
        "research": ResearchOutcome(
            searches=found.searches,
            failed_searches=found.failed_searches,
            timed_out=found.timed_out,
        ),
    }
