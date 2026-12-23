"""web_researcher_fixed eval: what the researcher reads and finds in a case's recorded pages."""

from __future__ import annotations

import asyncio
from typing import Any

from evals.helpers.graph import dump_sources, load_sources, replay_web
from evals.helpers.run import run
from evals.judges.web_researcher_fixed import judges


async def run_web_researcher_fixed(input: dict[str, Any]) -> dict[str, Any]:
    """Research one query on the case's pages, so Brave is never called."""
    from agents.web_researcher.graph import research_web

    searched: set[str] = set()
    with replay_web(load_sources(input["sources"]), searched):
        found = await research_web(input["query"], input["source_list"], lambda _: None)
    return {
        "findings": found.findings,
        "sources": dump_sources(found.pages),
        "forecasters": sorted(searched),
    }


if __name__ == "__main__":
    asyncio.run(
        run(
            eval_name="web_researcher_fixed",
            task=run_web_researcher_fixed,
            judges=judges(),
        )
    )
