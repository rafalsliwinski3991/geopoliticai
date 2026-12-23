"""expert_live eval: the expert, live on Brave and today's pages, on settled past events."""

from __future__ import annotations

import asyncio
from typing import Any

from evals.helpers.graph import dump_sources
from evals.helpers.run import run
from evals.judges.expert_live import judges

# The research wall (240 s) and the expert's model (120 s), with room for its
# retries.
TIMEOUT_SECONDS = 420


async def run_expert_live(input: dict[str, Any]) -> dict[str, Any]:
    """Answer one query live; return the answer and the pages the expert read."""
    from agents.expert.agent import write_expert_answer
    from agents.web_researcher.graph import research_web

    found = await research_web(input["query"], "news", lambda _: None)
    answer = await write_expert_answer(input["query"], found.pages)
    return {"answer": answer, "sources": dump_sources(found.pages)}


if __name__ == "__main__":
    asyncio.run(
        run(
            eval_name="expert_live",
            task=run_expert_live,
            judges=judges(),
            timeout=TIMEOUT_SECONDS,
        )
    )
