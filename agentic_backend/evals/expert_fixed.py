"""expert_fixed eval: the answer written from a case's recorded sources."""

from __future__ import annotations

import asyncio
from typing import Any

from evals.helpers.graph import load_sources
from evals.helpers.run import run
from evals.judges.expert_fixed import judges


async def run_expert_fixed(input: dict[str, Any]) -> dict[str, Any]:
    """Answer one query from the case's recorded pages, so Brave is never called."""
    from agents.expert.agent import write_expert_answer

    pages = load_sources(input["sources"])
    return {"answer": await write_expert_answer(input["query"], pages)}


if __name__ == "__main__":
    asyncio.run(
        run(
            eval_name="expert_fixed",
            task=run_expert_fixed,
            judges=judges(),
        )
    )
