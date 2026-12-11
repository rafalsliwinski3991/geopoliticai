"""Decide and run at most one calculation, with one correction for a code error."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs
from openinference.instrumentation import suppress_tracing
from openinference.semconv.trace import SpanAttributes
from opentelemetry.trace import Span
from pydantic import BaseModel, ConfigDict

from agents.expert.config import ANSWER_LLM_SETTINGS
from agents.expert.prompts import (
    CALCULATION_CORRECTION_PROMPT,
    CALCULATION_DECISION_PROMPT,
)
from services.code_sandbox import CodeRun, run_code
from services.llm import ainvoke_structured
from shared.errors import (
    CalculationFailedError,
    LLMInvocationError,
    SandboxUnavailableError,
)
from shared.tracing import start_span


class CalculationDecision(BaseModel):
    """A complete Python request, or null when no calculation is useful."""

    model_config = ConfigDict(extra="forbid")

    code: str | None


class CalculationRequest(BaseModel):
    """Corrected Python for a failed calculation."""

    model_config = ConfigDict(extra="forbid")

    code: str


@dataclass(frozen=True)
class Calculation:
    """The executed code and its successful sandbox result."""

    code: str
    result: CodeRun


class _TokenUsage(BaseCallbackHandler):
    def __init__(self, span: Span) -> None:
        self.span = span

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        for generations in response.generations:
            for generation in generations:
                if isinstance(generation, ChatGeneration) and isinstance(
                    generation.message, AIMessage
                ):
                    usage = generation.message.usage_metadata
                    if usage is not None:
                        self.span.set_attributes(
                            {
                                SpanAttributes.LLM_TOKEN_COUNT_PROMPT: usage[
                                    "input_tokens"
                                ],
                                SpanAttributes.LLM_TOKEN_COUNT_COMPLETION: usage[
                                    "output_tokens"
                                ],
                                SpanAttributes.LLM_TOKEN_COUNT_TOTAL: usage[
                                    "total_tokens"
                                ],
                            }
                        )
                        return


@contextmanager
def trace_private_calculation_call(
    name: str, config: RunnableConfig | None
) -> Iterator[tuple[Span, RunnableConfig]]:
    """Keep usage and timing, but don't export prompts, outputs, or exceptions."""
    with start_span(name, record_exception=False) as span, suppress_tracing():
        span.set_attribute(SpanAttributes.LLM_MODEL_NAME, ANSWER_LLM_SETTINGS.model)
        yield span, merge_configs(config, {"callbacks": [_TokenUsage(span)]})


def delimit_calculation(tag: str, **fields: str | bool) -> str:
    """Encode untrusted strings without allowing them to close the wrapper."""
    data = json.dumps(fields, ensure_ascii=False).replace("<", "\\u003c")
    return f"<{tag}>\n{data}\n</{tag}>"


def _validate_code(code: str) -> str:
    if not code.strip():
        raise LLMInvocationError("The model returned an unusable calculation.")
    return code


async def choose_calculation(
    prompt: str, *, config: RunnableConfig | None = None
) -> str | None:
    """Return useful nonblank code or skip the sandbox."""
    with trace_private_calculation_call("assess_calculation", config) as (
        span,
        call_config,
    ):
        span.set_attribute("calculation.model", ANSWER_LLM_SETTINGS.model)
        try:
            decision = await ainvoke_structured(
                CALCULATION_DECISION_PROMPT,
                [HumanMessage(prompt)],
                CalculationDecision,
                config=call_config,
                settings=ANSWER_LLM_SETTINGS,
            )
            code = None if decision.code is None else _validate_code(decision.code)
        except LLMInvocationError:
            span.set_attribute("calculation.outcome", "invalid_decision")
            raise
        span.set_attribute("calculation.outcome", "skip" if code is None else "execute")
        return code


async def run_calculation(
    code: str, prompt: str, *, config: RunnableConfig | None = None
) -> Calculation:
    """Run code and allow one correction only for a job's code error."""
    with start_span("run_calculation", record_exception=False) as span:
        started = perf_counter()
        span.set_attribute("calculation.model", ANSWER_LLM_SETTINGS.model)
        outcome = "failed"
        reason = "sandbox_job"
        attempts = 1
        try:
            result = await run_code(code)
            if result.outcome == "error":
                reason = "correction"
                span.set_attribute("calculation.retry_reason", "code_error")
                with trace_private_calculation_call("correct_calculation", config) as (
                    _,
                    call_config,
                ):
                    correction = await ainvoke_structured(
                        CALCULATION_CORRECTION_PROMPT,
                        [
                            HumanMessage(prompt),
                            HumanMessage(
                                delimit_calculation(
                                    "failed_calculation",
                                    code=code,
                                    stderr=result.stderr,
                                    truncated=result.truncated,
                                )
                            ),
                        ],
                        CalculationRequest,
                        config=call_config,
                        settings=ANSWER_LLM_SETTINGS,
                    )
                code = _validate_code(correction.code)
                attempts += 1
                reason = "sandbox_job"
                result = await run_code(code)
            outcome = result.outcome
            if outcome != "ok":
                raise CalculationFailedError()
            return Calculation(code=code, result=result)
        except SandboxUnavailableError:
            outcome = "unavailable"
            raise
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        finally:
            span.set_attribute("calculation.attempts", attempts)
            span.set_attribute("calculation.outcome", outcome)
            span.set_attribute("calculation.reason", reason)
            span.set_attribute(
                "calculation.duration_ms", (perf_counter() - started) * 1000
            )
