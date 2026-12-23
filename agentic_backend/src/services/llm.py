"""Model boundary: every model call goes through OpenRouter."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.utils.function_calling import convert_to_json_schema
from langchain_openrouter import ChatOpenRouter
from langgraph.constants import TAG_NOSTREAM
from pydantic import BaseModel, ValidationError

from shared.config import DEFAULT_LLM_SETTINGS, LOG_THREAD_ID, LLMSettings
from shared.errors import LLMInvocationError

DEFAULT_MAX_RETRIES = 2

SchemaT = TypeVar("SchemaT", bound=BaseModel)


def build_openrouter_model(
    settings: LLMSettings, *, user_facing: bool = False
) -> ChatOpenRouter:
    """Return an OpenRouter chat model.

    `ChatOpenRouter` rather than `ChatOpenAI` with a base URL, which drops the
    provider's cache-write count (probed 2026-12-23). Its timeout is in
    milliseconds. Only a `user_facing` model's tokens reach a
    `stream_mode="messages"` consumer; every other is tagged `TAG_NOSTREAM`.
    Inside a request, the thread id is the `session_id`, which keeps the
    conversation on the provider that holds its cached prompts.
    """
    return ChatOpenRouter(
        model=settings.model,
        temperature=settings.temperature,
        max_completion_tokens=settings.max_output_tokens,
        timeout=int(settings.timeout_seconds * 1000),
        max_retries=DEFAULT_MAX_RETRIES,
        reasoning={"effort": settings.reasoning_effort}
        if settings.reasoning_effort
        else None,
        tags=[] if user_facing else [TAG_NOSTREAM],
        session_id=LOG_THREAD_ID.get(),
    )


async def ainvoke_structured(
    system_prompt: str,
    messages: Sequence[BaseMessage],
    schema: type[SchemaT],
    *,
    config: RunnableConfig | None = None,
    settings: LLMSettings = DEFAULT_LLM_SETTINGS,
) -> SchemaT:
    """Return one schema-validated object from a model call that is never streamed."""
    payload = [SystemMessage(system_prompt), *messages]
    # `ChatOpenRouter` leaves nested objects open even with `strict=True`, which
    # OpenAI refuses, so the schema is closed here (probed 2026-12-23).
    chain = (
        build_openrouter_model(settings)
        .with_structured_output(
            convert_to_json_schema(schema, strict=True),
            method="json_schema",
            strict=True,
        )
        .with_config(tags=[TAG_NOSTREAM])
    )
    try:
        return schema.model_validate(await chain.ainvoke(payload, config=config))
    except ValidationError as exc:
        raise LLMInvocationError(
            "Structured model call returned no usable object."
        ) from exc
    except Exception as exc:  # noqa: BLE001 - single provider boundary
        raise LLMInvocationError("Structured model call failed.") from exc
