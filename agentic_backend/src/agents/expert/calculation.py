"""Decide and run at most one calculation, with one correction for a code error."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from time import perf_counter

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from opentelemetry.trace import Status, StatusCode
from pydantic import BaseModel, ConfigDict

from agents.expert.config import ANSWER_LLM_SETTINGS
from agents.expert.prompts import (
    CALCULATION_CORRECTION_PROMPT,
    CALCULATION_DECISION_PROMPT,
)
from services.code_sandbox import CodeRun, run_code
from services.llm import ainvoke_structured, ainvoke_structured_with_reason
from shared.errors import (
    CalculationFailedError,
    LLMInvocationError,
    SandboxUnavailableError,
)
from shared.tracing import record_decision_reason, start_span, tracing_enabled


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
    with start_span("assess_calculation", record_exception=False) as span:
        span.set_attribute("calculation.model", ANSWER_LLM_SETTINGS.model)
        try:
            if tracing_enabled():
                decision, explanation, source = await ainvoke_structured_with_reason(
                    CALCULATION_DECISION_PROMPT,
                    [HumanMessage(prompt)],
                    CalculationDecision,
                    config=config,
                    settings=ANSWER_LLM_SETTINGS,
                )
                record_decision_reason(
                    span, "calculation.decision", explanation, source
                )
            else:
                decision = await ainvoke_structured(
                    CALCULATION_DECISION_PROMPT,
                    [HumanMessage(prompt)],
                    CalculationDecision,
                    config=config,
                    settings=ANSWER_LLM_SETTINGS,
                )
            code = None if decision.code is None else _validate_code(decision.code)
        except LLMInvocationError:
            span.set_attribute("calculation.outcome", "invalid_decision")
            span.set_status(Status(StatusCode.ERROR))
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
                messages = [
                    HumanMessage(prompt),
                    HumanMessage(
                        delimit_calculation(
                            "failed_calculation",
                            code=code,
                            stderr=result.stderr,
                            truncated=result.truncated,
                        )
                    ),
                ]
                if tracing_enabled():
                    (
                        correction,
                        explanation,
                        source,
                    ) = await ainvoke_structured_with_reason(
                        CALCULATION_CORRECTION_PROMPT,
                        messages,
                        CalculationRequest,
                        config=config,
                        settings=ANSWER_LLM_SETTINGS,
                    )
                    record_decision_reason(
                        span, "calculation.correction", explanation, source
                    )
                else:
                    correction = await ainvoke_structured(
                        CALCULATION_CORRECTION_PROMPT,
                        messages,
                        CalculationRequest,
                        config=config,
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
            if outcome != "ok":
                span.set_status(Status(StatusCode.ERROR))
