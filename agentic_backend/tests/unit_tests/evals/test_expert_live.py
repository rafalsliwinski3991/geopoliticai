"""Unit tests for `evals.expert_live`; no Brave search or model call happens."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from agents.web_researcher.state import Research
from evals.expert_live import run_expert_live
from models import Source


@pytest.mark.anyio
async def test_the_live_expert_returns_its_answer_and_the_pages_it_read() -> None:
    """The judges check links and faithfulness against the pages the run read, so the output must carry them."""
    # Arrange
    page = Source(title="T", url="https://news.example/a", text="body", author="Ann")

    async def research_web(question: str, source_list: str, writer: Any) -> Research:
        return Research([page], "", searches=1, failed_searches=0, timed_out=False)

    async def write_expert_answer(question: str, pages: list[Source]) -> str:
        assert pages == [page]
        return "An answer."

    # Act
    with (
        patch("agents.web_researcher.graph.research_web", research_web),
        patch("agents.expert.agent.write_expert_answer", write_expert_answer),
    ):
        output = await run_expert_live({"query": "q"})

    # Assert
    assert output == {
        "answer": "An answer.",
        "sources": [
            {
                "title": "T",
                "url": "https://news.example/a",
                "text": "body",
                "author": "Ann",
            }
        ],
    }
