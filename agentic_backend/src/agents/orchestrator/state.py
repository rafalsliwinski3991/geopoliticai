"""The orchestrator agent's conversation state and per-turn context."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from langchain.agents import AgentState
from langchain_core.messages import HumanMessage
from typing_extensions import NotRequired

from models import Source
from shared.text import squash_whitespace

# Takes the research destination ("geopolitical" or "forecast"), and raises when
# the user or the site has no room for it.
ChargeTurn = Callable[[str], Awaitable[None]]


class OrchestratorState(AgentState[Any]):
    """One conversation: its messages and the latest pages read per source list.

    Only the latest pages of each list are kept; a new search replaces them.
    """

    news_pages: NotRequired[list[Source]]
    forecaster_pages: NotRequired[list[Source]]
    # How the search behind `forecaster_pages` went, as `ResearchOutcome`'s
    # fields in a plain dict: the checkpoint serializer refuses unlisted types.
    forecaster_research: NotRequired[dict[str, Any]]


@dataclass
class OrchestratorContext:
    """One turn's run context. Without `charge` (Studio, evals) nothing is counted."""

    charge: ChargeTurn | None = None


def build_initial_orchestrator_state(query: str) -> dict[str, Any]:
    """Return the input for one turn: exactly one new human message.

    The `add_messages` reducer appends this to whatever the checkpointer
    already holds for the thread, so a turn never re-sends history.
    """
    normalized = squash_whitespace(query or "")
    if not normalized:
        raise ValueError("Query must not be empty.")
    return {"messages": [HumanMessage(normalized)]}
