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
    record_specialists,
)
from models import Source

researcher_tool: Any = importlib.import_module(
    "agents.orchestrator.tools.web_researcher"
)
expert_tool: Any = importlib.import_module("agents.orchestrator.tools.expert")


def test_load_sources_builds_source_objects() -> None:
    # Act
    sources = load_sources([{"title": "t", "url": "u", "text": "x"}])

    # Assert
    assert sources == [Source(title="t", url="u", text="x")]


@pytest.mark.anyio
async def test_recorded_specialists_keep_each_question_and_do_no_work() -> None:
    """The routing eval must judge the orchestrator without searching, and needs
    the question each specialist was handed."""
    # Arrange
    asked: dict[str, str] = {}

    # Act
    with record_specialists(asked):
        found = await researcher_tool.research_web("english", "news", print)
        await expert_tool.write_expert_answer("asked", found.pages)

    # Assert
    assert asked == {"news": "english", "expert": "asked"}


@pytest.mark.anyio
async def test_the_recorded_expert_answers_the_question_it_was_given() -> None:
    """Off-topic material made the orchestrator refuse to cite it, which the link
    check then read as lost links."""
    # Arrange
    question = "What sanctions has the EU imposed on Iran?"

    # Act
    with record_specialists({}):
        answer = await expert_tool.write_expert_answer(question, [])

    # Assert
    assert question in answer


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
