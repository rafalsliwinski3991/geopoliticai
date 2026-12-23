"""web_researcher_live eval: the researcher on Brave and today's pages, on both source lists."""

from __future__ import annotations

import asyncio
from typing import Any

from evals.helpers.graph import dump_sources
from evals.helpers.run import run
from evals.judges.web_researcher_live import judges

# The research wall (240 s), with room to stop.
TIMEOUT_SECONDS = 300


async def run_web_researcher_live(input: dict[str, Any]) -> dict[str, Any]:
    """Research one query live; return the findings, the pages read, and the day it ran."""
    from agents.web_researcher.graph import research_web
    from shared.clock import get_utc_today

    found = await research_web(input["query"], input["source_list"], lambda _: None)
    return {
        "findings": found.findings,
        "sources": dump_sources(found.pages),
        "today": get_utc_today().isoformat(),
    }


if __name__ == "__main__":
    asyncio.run(
        run(
            eval_name="web_researcher_live",
            task=run_web_researcher_live,
            judges=judges(),
            timeout=TIMEOUT_SECONDS,
        )
    )
