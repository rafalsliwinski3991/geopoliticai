import importlib
from typing import Any, AsyncIterator

import pytest

from models import Source
from shared.errors import NoSourcesError

answer_module = importlib.import_module("agents.expert.nodes.answer")


@pytest.mark.anyio
async def test_no_sources_raises() -> None:
    # Act + Assert
    with pytest.raises(NoSourcesError):
        await answer_module.answer(
            {"query": "x", "search_query": "x", "sources": [], "answer": ""}
        )


@pytest.mark.anyio
async def test_stream_chunks_join(monkeypatch: pytest.MonkeyPatch) -> None:
    # Arrange
    async def stream(
        system_prompt: str,
        human_prompt: str,
        *,
        config: Any = None,
        settings: Any = None,
    ) -> AsyncIterator[str]:
        yield "Hello "
        yield "world."

    monkeypatch.setattr(answer_module, "astream_text", stream)
    state = {
        "query": "x",
        "search_query": "x",
        "sources": [Source("t", "https://bbc.com/x", "body")],
        "answer": "",
    }
    # Act + Assert
    assert await answer_module.answer(state) == {"answer": "Hello world."}
