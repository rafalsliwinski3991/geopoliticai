"""Unit tests for `evals.helpers.graph`."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from evals.helpers.graph import (
    dump_sources,
    load_messages,
    load_sources,
    replay_sources,
)
from models import Source, SourcePolicy

search_node: Any = importlib.import_module("agents.expert.nodes.search_and_fetch")

POLICY = SourcePolicy(
    allowed_domains=(),
    batches=(),
    deferred_domains=frozenset(),
    max_per_domain=0,
    min_source_chars=0,
    max_source_chars=0,
)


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
