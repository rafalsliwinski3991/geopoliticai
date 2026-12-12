"""Unit tests for `evals.helpers.graph`."""

from __future__ import annotations

import importlib
from typing import Any, TypedDict

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from evals.helpers.graph import (
    dump_sources,
    load_messages,
    load_sources,
    pending_pause,
    replay_sources,
)
from models import OutlinePause, Source, SourcePolicy

search_node: Any = importlib.import_module("agents.expert.nodes.search_and_fetch")

POLICY = SourcePolicy(
    allowed_domains=(),
    batches=(),
    deferred_domains=frozenset(),
    max_per_domain=0,
    min_source_chars=0,
    max_source_chars=0,
)
_PAUSE = {
    "outline": ["A"],
    "notice": "",
    "revisions_used": 0,
    "revisions_allowed": 3,
}


def test_load_sources_builds_source_objects() -> None:
    # Act
    sources = load_sources([{"title": "t", "url": "u", "text": "x"}])

    # Assert
    assert sources == [Source(title="t", url="u", text="x")]


@pytest.mark.anyio
async def test_replay_sources_patches_expert_retrieval() -> None:
    # Arrange
    recorded = [Source(title="t", url="https://news.example/a", text="text")]
    original_search = search_node.search_allowlisted
    original_fetch = search_node.fetch_sources

    # Act
    with replay_sources(recorded):
        candidates = await search_node.search_allowlisted("q", POLICY)
        fetched = await search_node.fetch_sources(candidates, POLICY)

    # Assert
    assert [(c.title, c.url, c.domain) for c in candidates] == [
        ("t", "https://news.example/a", "recorded")
    ]
    assert fetched == recorded
    assert search_node.search_allowlisted is original_search
    assert search_node.fetch_sources is original_fetch


@pytest.mark.anyio
async def test_replay_sources_raises_when_no_sources_recorded() -> None:
    # Act + Assert
    with (
        replay_sources(None),
        pytest.raises(RuntimeError, match="no recorded sources"),
    ):
        await search_node.search_allowlisted("q", POLICY)
    with (
        replay_sources(None),
        pytest.raises(RuntimeError, match="no recorded sources"),
    ):
        await search_node.fetch_sources([], POLICY)


class _PauseState(TypedDict):
    value: str


def _pause_graph(value: Any) -> Any:
    def _node(state: _PauseState) -> dict[str, str]:
        result = interrupt(value)
        return {"value": str(result)}

    builder = StateGraph(_PauseState)
    builder.add_node("pause", _node)
    builder.add_edge(START, "pause")
    builder.add_edge("pause", END)
    return builder.compile(checkpointer=InMemorySaver())


@pytest.mark.anyio
async def test_pending_pause_returns_dict_interrupt_value() -> None:
    # Arrange
    graph = _pause_graph(_PAUSE)
    config = {"configurable": {"thread_id": "t1"}}
    await graph.ainvoke({}, config)

    # Act
    pause = await pending_pause(graph, config)

    # Assert
    assert pause == OutlinePause.model_validate(_PAUSE)


@pytest.mark.anyio
async def test_pending_pause_returns_none_after_resume() -> None:
    # Arrange
    graph = _pause_graph(_PAUSE)
    config = {"configurable": {"thread_id": "t2"}}
    await graph.ainvoke({}, config)

    # Act
    await graph.ainvoke(Command(resume="go"), config)
    pause = await pending_pause(graph, config)

    # Assert
    assert pause is None


@pytest.mark.anyio
async def test_pending_pause_rejects_a_value_that_is_not_a_pause() -> None:
    # Arrange
    graph = _pause_graph("paused!")
    config = {"configurable": {"thread_id": "t3"}}
    await graph.ainvoke({}, config)

    # Act / Assert
    with pytest.raises(ValidationError):
        await pending_pause(graph, config)


def test_load_sources_reads_an_optional_author() -> None:
    # Act
    sources = load_sources(
        [
            {"title": "t", "url": "u", "text": "x", "author": "A. Writer"},
            {"title": "t2", "url": "u2", "text": "x2"},
        ]
    )
    # Assert
    assert [s.author for s in sources] == ["A. Writer", ""]


def test_load_messages_maps_user_and_assistant() -> None:
    # Arrange
    raw = [
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there"},
    ]

    # Act
    messages = load_messages(raw)

    # Assert
    assert [type(message) for message in messages] == [HumanMessage, AIMessage]
    assert [message.content for message in messages] == ["Hello", "Hi there"]


def test_an_unknown_message_role_is_refused() -> None:
    # Arrange: "human" is the old LangChain spelling; datasets say "user".
    raw = [{"role": "human", "content": "Hello"}]

    # Act + Assert
    with pytest.raises(ValueError, match="unknown message role 'human'"):
        load_messages(raw)


def test_dump_sources_writes_what_load_sources_reads() -> None:
    """A dataset written from a run must load back as the same pages, author included."""
    # Arrange
    pages = [
        Source(title="A", url="https://x.example/a", text="a text", author="Ann"),
        Source(title="B", url="https://x.example/b", text="b text"),
    ]

    # Act
    loaded = load_sources(dump_sources(pages))

    # Assert
    assert loaded == pages
