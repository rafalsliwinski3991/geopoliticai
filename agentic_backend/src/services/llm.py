"""OpenAI boundary: one streamed plain-text chain and one structured call."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from typing import TypeVar

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_openai import ChatOpenAI
from langgraph.constants import TAG_NOSTREAM
from opentelemetry.trace import Span
from pydantic import BaseModel

from shared.config import DEFAULT_LLM_SETTINGS, LLMSettings
from shared.errors import LLMInvocationError
from shared.tracing import provider_summary, record_decision_reason, tracing_enabled

DEFAULT_MAX_RETRIES = 2
EMPTY_ANSWER_MESSAGE = "Model returned an empty answer."
TRACE_REASON_FIELD = "trace_reason"

SchemaT = TypeVar("SchemaT", bound=BaseModel)


def _build_client(settings: LLMSettings) -> ChatOpenAI:
    """Return the configured streaming chat client."""
    return ChatOpenAI(
        model=settings.model,
        temperature=settings.temperature,
        max_completion_tokens=settings.max_output_tokens,
        timeout=settings.timeout_seconds,
        max_retries=DEFAULT_MAX_RETRIES,
        streaming=True,
        reasoning_effort=settings.reasoning_effort,
    )


def _build_structured_client(
    settings: LLMSettings, *, use_responses_api: bool | None = None
) -> ChatOpenAI:
    """Return a non-streaming client for one structured-output call.

    `streaming=True` would make even `ainvoke` stream internally, which puts
    the router's own tool-call chunks into any `stream_mode="messages"`
    consumer. This call is never the user's answer, so it never streams.
    """
    return ChatOpenAI(
        model=settings.model,
        temperature=settings.temperature,
        max_completion_tokens=settings.max_output_tokens,
        timeout=settings.timeout_seconds,
        max_retries=DEFAULT_MAX_RETRIES,
        streaming=False,
        reasoning_effort=settings.reasoning_effort,
        use_responses_api=use_responses_api,
        store=False if use_responses_api else None,
        include=["reasoning.encrypted_content"] if use_responses_api else None,
    )


def build_chat_model(settings: LLMSettings) -> ChatOpenAI:
    """Return a non-streaming client for an agent that drives its own tool loop.

    Public because `deepagents.create_deep_agent` takes the model object itself
    rather than a call through this module. Non-streaming for the same reason
    as `_build_structured_client`: none of these calls is the user's answer.
    """
    # GPT-5.4 mini rejects tools with active reasoning on Chat Completions.
    # Keep tool loops stateless and replay encrypted reasoning with tool results.
    needs_responses = (
        settings.model == "gpt-5.4-mini" or settings.model.startswith("gpt-5.4-mini-")
    ) and settings.reasoning_effort not in (None, "none")
    return _build_structured_client(
        settings, use_responses_api=True if needs_responses else None
    )


async def astream_messages(
    system_prompt: str,
    messages: Sequence[BaseMessage],
    *,
    config: RunnableConfig | None = None,
    settings: LLMSettings = DEFAULT_LLM_SETTINGS,
) -> AsyncIterator[str]:
    """Stream plain-text chunks for a system prompt plus a message history."""
    payload = [SystemMessage(system_prompt), *messages]
    try:
        async for chunk in _build_client(settings).astream(payload, config=config):
            content = chunk.content
            if isinstance(content, str) and content:
                yield content
    except Exception as exc:  # noqa: BLE001 - single provider boundary
        raise LLMInvocationError("Model call failed.") from exc


async def astream_text(
    system_prompt: str,
    human_prompt: str,
    *,
    config: RunnableConfig | None = None,
    settings: LLMSettings = DEFAULT_LLM_SETTINGS,
) -> AsyncIterator[str]:
    """Stream plain-text chunks for one system/human prompt pair."""
    async for chunk in astream_messages(
        system_prompt,
        [HumanMessage(human_prompt)],
        config=config,
        settings=settings,
    ):
        yield chunk


async def collect_text(
    chunks: AsyncIterator[str], *, empty_message: str = EMPTY_ANSWER_MESSAGE
) -> str:
    """Return a streamed answer joined and stripped; raise when nothing is left."""
    text = "".join([chunk async for chunk in chunks]).strip()
    if not text:
        raise LLMInvocationError(empty_message)
    return text


async def ainvoke_structured(
    system_prompt: str,
    messages: Sequence[BaseMessage],
    schema: type[SchemaT],
    *,
    config: RunnableConfig | None = None,
    settings: LLMSettings = DEFAULT_LLM_SETTINGS,
) -> SchemaT:
    """Return one schema-validated object from a non-streamed model call.

    Tagged `TAG_NOSTREAM`, so `astream(stream_mode="messages")` never
    registers this call: routing is the app's own reasoning, not the user's
    answer. Verified against langgraph 1.0.1 —
    `langgraph/pregel/_messages.py` skips registration for a tagged run.
    """
    payload = [SystemMessage(system_prompt), *messages]
    chain = (
        _build_structured_client(settings)
        .with_structured_output(schema, method="json_schema", strict=True)
        .with_config(tags=[TAG_NOSTREAM])
    )
    try:
        result = await chain.ainvoke(payload, config=config)
    except Exception as exc:  # noqa: BLE001 - single provider boundary
        raise LLMInvocationError("Structured model call failed.") from exc
    if not isinstance(result, schema):
        raise LLMInvocationError("Structured model call returned no usable object.")
    return result


async def ainvoke_structured_with_reason(
    system_prompt: str,
    messages: Sequence[BaseMessage],
    schema: type[SchemaT],
    *,
    config: RunnableConfig | None = None,
    settings: LLMSettings = DEFAULT_LLM_SETTINGS,
) -> tuple[SchemaT, str | None, str]:
    """Request a diagnostic in the same response, validating the original data alone."""
    diagnostic_schema = schema.model_json_schema()
    diagnostic_schema["properties"][TRACE_REASON_FIELD] = {
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "description": "A short diagnostic explanation of this decision or correction.",
    }
    diagnostic_schema["required"].append(TRACE_REASON_FIELD)
    payload = [SystemMessage(system_prompt), *messages]
    chain = (
        _build_structured_client(settings)
        .with_structured_output(
            diagnostic_schema, method="json_schema", strict=True, include_raw=True
        )
        .with_config(tags=[TAG_NOSTREAM])
    )
    try:
        result = await chain.ainvoke(payload, config=config)
        raw = result.get("raw")
        data = result.get("parsed")
        if not isinstance(data, dict) and isinstance(raw, AIMessage):
            data = json.loads(raw.text)
        if not isinstance(data, dict):
            raise ValueError("No structured output")
        data = data.copy()
        requested = data.pop(TRACE_REASON_FIELD, None)
        value = schema.model_validate(data)
    except Exception as exc:  # noqa: BLE001 - single provider boundary
        raise LLMInvocationError("Structured model call failed.") from exc

    summary = provider_summary(raw) if isinstance(raw, AIMessage) else None
    if summary:
        return value, summary, "provider"
    if isinstance(requested, str) and requested.strip():
        return value, requested.strip(), "prompted"
    return value, None, "no_explanation"


async def ainvoke_structured_traced(
    system_prompt: str,
    messages: Sequence[BaseMessage],
    schema: type[SchemaT],
    *,
    span: Span,
    prefix: str,
    config: RunnableConfig | None = None,
    settings: LLMSettings = DEFAULT_LLM_SETTINGS,
) -> SchemaT:
    """Record a diagnostic only when tracing is enabled."""
    if not tracing_enabled():
        return await ainvoke_structured(
            system_prompt, messages, schema, config=config, settings=settings
        )
    value, explanation, source = await ainvoke_structured_with_reason(
        system_prompt, messages, schema, config=config, settings=settings
    )
    record_decision_reason(span, prefix, explanation, source)
    return value
