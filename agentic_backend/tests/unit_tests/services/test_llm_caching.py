"""Unit tests for prompt caching at the model boundary (`services.llm`).

A provider reuses a prompt's prefix only when the next call reaches the same
provider, and only the spans show whether it did.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents.deep_forecaster.config import COUNCIL
from agents.deep_forecaster.council.members import member_client
from services.llm import build_openrouter_model
from shared.config import LOG_THREAD_ID, LLMSettings

SETTINGS = LLMSettings(model="openai/gpt-6-luna")
THREAD_ID = "thread-123"
PROMPT_TOKENS = 3_000
CACHED_TOKENS = 2_000
WRITTEN_TOKENS = 900
TOTAL_TOKENS = 3_010


@pytest.fixture(autouse=True)
def openrouter_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")


@pytest.fixture
def in_a_conversation() -> Iterator[None]:
    """Bind the thread id the way `api.stream` does for one request."""
    token = LOG_THREAD_ID.set(THREAD_ID)
    try:
        yield
    finally:
        LOG_THREAD_ID.reset(token)


def test_a_model_call_carries_the_conversations_session_id(
    in_a_conversation: None,
) -> None:
    """OpenRouter keeps one session on one provider, where the cache is."""
    # Arrange
    settings = SETTINGS

    # Act
    model = build_openrouter_model(settings)

    # Assert
    assert model.session_id == THREAD_ID


def test_a_call_outside_a_conversation_has_no_session() -> None:
    """Evals and Studio have no thread; a shared stand-in would pin them all
    to one provider."""
    # Arrange
    settings = SETTINGS

    # Act
    model = build_openrouter_model(settings)

    # Assert
    assert model.session_id is None


def test_a_council_member_carries_the_session_id(in_a_conversation: None) -> None:
    """Round 2 repeats round 1's passages, so it should find them cached."""
    # Arrange
    member = COUNCIL[0]

    # Act
    client = member_client(member, member.model)

    # Assert
    assert client.extra_body == {"session_id": THREAD_ID}


@pytest.mark.anyio
async def test_a_calls_span_records_cached_written_and_total_tokens(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write is billed above ordinary input, so both counts are needed to
    tell whether caching pays."""
    # Arrange
    model = build_openrouter_model(SETTINGS)

    async def reply(**kwargs: Any) -> dict[str, Any]:
        return {
            "id": "gen-1",
            "model": SETTINGS.model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Hi."},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": PROMPT_TOKENS,
                "completion_tokens": TOTAL_TOKENS - PROMPT_TOKENS,
                "total_tokens": TOTAL_TOKENS,
                "prompt_tokens_details": {
                    "cached_tokens": CACHED_TOKENS,
                    "cache_write_tokens": WRITTEN_TOKENS,
                },
            },
        }

    monkeypatch.setattr(model.client.chat, "send_async", reply)

    # Act
    await model.ainvoke("Hello")

    # Assert
    (span,) = phoenix_spans.get_finished_spans()
    attributes = dict(span.attributes or {})
    assert attributes["llm.token_count.total"] == TOTAL_TOKENS
    assert attributes["llm.token_count.prompt_details.cache_read"] == CACHED_TOKENS
    assert attributes["llm.token_count.prompt_details.cache_write"] == WRITTEN_TOKENS
