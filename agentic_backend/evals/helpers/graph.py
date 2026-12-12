"""Graph-running helpers shared by the evals: recorded pages, recorded messages, and paused threads."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from typing import Any
from unittest.mock import patch

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage

from models import Candidate, OutlinePause, Source, SourcePolicy

# The node imports both functions by name, so they are patched where it looks them up.
SEARCH_NODE_MODULE = "agents.expert.nodes.search_and_fetch"
# The two roles a dataset conversation may hold, and the message each becomes.
MESSAGE_TYPES: dict[str, type[HumanMessage] | type[AIMessage]] = {
    "user": HumanMessage,
    "assistant": AIMessage,
}


def load_sources(raw: Sequence[dict[str, Any]]) -> list[Source]:
    """Build recorded sources from dataset JSON; `author` is optional."""
    return [
        Source(
            title=item["title"],
            url=item["url"],
            text=item["text"],
            author=item.get("author", ""),
        )
        for item in raw
    ]


def load_messages(raw: Sequence[Mapping[str, str]]) -> list[AnyMessage]:
    """Build chat messages from dataset JSON: `{"role": "user" | "assistant", "content": str}`."""
    messages: list[AnyMessage] = []
    for item in raw:
        message_type = MESSAGE_TYPES.get(item["role"])
        if message_type is None:
            raise ValueError(
                f"unknown message role {item['role']!r}: use user or assistant"
            )
        messages.append(message_type(item["content"]))
    return messages


def load_document(raw: Mapping[str, str]) -> tuple[str, str]:
    """Return a case's document as `(filename, text)` from dataset JSON."""
    return raw["filename"], raw["text"]


def rank_by_cosine(
    query: Sequence[float], vectors: Sequence[Sequence[float]], limit: int
) -> list[int]:
    """Return the positions of the `limit` vectors nearest `query`, nearest first."""

    def similarity(vector: Sequence[float]) -> float:
        dot = sum(a * b for a, b in zip(query, vector))
        return dot / (math.hypot(*query) * math.hypot(*vector))

    ranked = sorted(range(len(vectors)), key=lambda i: -similarity(vectors[i]))
    return ranked[:limit]


@contextmanager
def replay_sources(recorded: list[Source] | None) -> Iterator[None]:
    """Replace the expert's live retrieval with a case's recorded pages.

    Every search returns the whole recorded set (brainstorm Q5b), so fixed
    evals test answer behavior without calling Brave.
    """

    def sources() -> list[Source]:
        if recorded is None:
            raise RuntimeError(
                "The expert was called, but this example has no recorded sources."
            )
        return recorded

    async def search_allowlisted(query: str, policy: SourcePolicy) -> list[Candidate]:
        return [
            Candidate(title=source.title, url=source.url, domain="recorded")
            for source in sources()
        ]

    async def fetch_sources(
        candidates: Sequence[Candidate], policy: SourcePolicy
    ) -> list[Source]:
        # Return only requested URLs so the recorded retrieval mirrors the
        # expert's actual candidate selection.
        wanted = {candidate.url for candidate in candidates}
        return [source for source in sources() if source.url in wanted]

    with (
        patch(f"{SEARCH_NODE_MODULE}.search_allowlisted", search_allowlisted),
        patch(f"{SEARCH_NODE_MODULE}.fetch_sources", fetch_sources),
    ):
        yield


def dump_sources(sources: Sequence[Source]) -> list[dict[str, str]]:
    """Write sources as dataset JSON, the shape `load_sources` reads."""
    return [asdict(source) for source in sources]


async def pending_pause(graph: Any, config: dict[str, Any]) -> OutlinePause | None:
    """Return the value a paused thread waits on, or None (mirrors `api.stream._pending_pause`)."""
    interrupts = (await graph.aget_state(config)).interrupts
    if not interrupts:
        return None
    return OutlinePause.model_validate(interrupts[0].value)
