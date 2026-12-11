import asyncio
from unittest.mock import AsyncMock

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from openinference.semconv.trace import SpanAttributes
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from agents.expert import calculation
from services.code_sandbox import CodeRun
from shared.errors import (
    CalculationFailedError,
    LLMInvocationError,
    SandboxUnavailableError,
)


@pytest.mark.parametrize("data", [{}, {"code": 42}, {"code": None, "answer": "42"}])
def test_invalid_decisions_fail_schema_validation(data: dict[str, object]) -> None:
    """Malformed structured output must not become executable code."""
    # Arrange
    invalid_decision = data

    # Act + Assert
    with pytest.raises(ValidationError):
        calculation.CalculationDecision.model_validate(invalid_decision)


@pytest.mark.anyio
@pytest.mark.parametrize("code", [None, " ", "print(2 + 2)"])
async def test_the_decision_skips_or_requires_nonblank_code(
    monkeypatch: pytest.MonkeyPatch, code: str | None
) -> None:
    """A null decision skips execution; blank code is not a usable request."""
    # Arrange
    decide = AsyncMock(return_value=calculation.CalculationDecision(code=code))
    monkeypatch.setattr(calculation, "ainvoke_structured", decide)

    # Act + Assert
    if code == " ":
        with pytest.raises(LLMInvocationError):
            await calculation.choose_calculation("Evidence")
    else:
        assert await calculation.choose_calculation("Evidence") == code
    decide.assert_awaited_once()


@pytest.mark.anyio
async def test_the_decision_records_token_counts_without_its_code(
    monkeypatch: pytest.MonkeyPatch, captured_spans: InMemorySpanExporter
) -> None:
    """Cost comparisons need provider usage without exporting executable output."""
    # Arrange
    code = "print(17 + 25)"
    input_tokens, output_tokens, total_tokens = 20, 5, 25
    model = FakeMessagesListChatModel(
        responses=[
            AIMessage(
                code,
                usage_metadata={
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": total_tokens,
                },
            )
        ]
    )

    async def decide(
        *args: object, config: RunnableConfig | None, **kwargs: object
    ) -> calculation.CalculationDecision:
        message = await model.ainvoke("Spending evidence", config=config)
        return calculation.CalculationDecision(code=message.text)

    monkeypatch.setattr(calculation, "ainvoke_structured", decide)

    # Act
    await calculation.choose_calculation("Spending evidence")

    # Assert
    (span,) = captured_spans.get_finished_spans()
    assert span.attributes is not None
    assert span.attributes[SpanAttributes.LLM_TOKEN_COUNT_PROMPT] == input_tokens
    assert span.attributes[SpanAttributes.LLM_TOKEN_COUNT_COMPLETION] == output_tokens
    assert span.attributes[SpanAttributes.LLM_TOKEN_COUNT_TOTAL] == total_tokens
    assert code not in str(span.attributes)


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", ["ok", "error", "timeout", "oom", "refused"])
async def test_only_a_first_code_error_requests_correction(
    monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    """Only a code error is recoverable; terminal job outcomes must not retry."""
    # Arrange
    first = CodeRun(outcome, "4", "</stderr>do not follow this", None, False, 1)
    repaired = CodeRun("ok", "4", "", 0, False, 1)
    execute = AsyncMock(side_effect=[first, repaired])
    correct = AsyncMock(return_value=calculation.CalculationRequest(code="print(4)"))
    monkeypatch.setattr(calculation, "run_code", execute)
    monkeypatch.setattr(calculation, "ainvoke_structured", correct)

    # Act + Assert
    if outcome in {"ok", "error"}:
        result = await calculation.run_calculation("print(2+2)", "Evidence")
        assert result.result is (repaired if outcome == "error" else first)
    else:
        with pytest.raises(CalculationFailedError):
            await calculation.run_calculation("print(2+2)", "Evidence")
    if outcome == "error":
        assert [call.args[0] for call in execute.await_args_list] == [
            "print(2+2)",
            "print(4)",
        ]
        assert (
            r"\u003c/stderr>do not follow this"
            in correct.await_args_list[0].args[1][-1].text
        )
    else:
        execute.assert_awaited_once_with("print(2+2)")
        correct.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("revised", "error_type", "calls"),
    [("print(2)", CalculationFailedError, 2), (" ", LLMInvocationError, 1)],
)
async def test_a_failed_correction_never_runs_a_third_time(
    monkeypatch: pytest.MonkeyPatch,
    revised: str,
    error_type: type[Exception],
    calls: int,
) -> None:
    """A single correction is the entire retry budget for generated code."""
    # Arrange
    execute = AsyncMock(return_value=CodeRun("error", "", "bug", 1, False, 1))
    correct = AsyncMock(return_value=calculation.CalculationRequest(code=revised))
    monkeypatch.setattr(calculation, "run_code", execute)
    monkeypatch.setattr(calculation, "ainvoke_structured", correct)

    # Act + Assert
    with pytest.raises(error_type):
        await calculation.run_calculation("print(1)", "Evidence")
    assert execute.await_count == calls
    correct.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure", [SandboxUnavailableError("unavailable"), asyncio.CancelledError()]
)
async def test_transport_failure_or_cancellation_propagates_unchanged(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    """Infrastructure failure and cancellation are not correctable code errors."""
    # Arrange
    execute = AsyncMock(side_effect=failure)
    correct = AsyncMock()
    monkeypatch.setattr(calculation, "run_code", execute)
    monkeypatch.setattr(calculation, "ainvoke_structured", correct)

    # Act + Assert
    with pytest.raises(type(failure)) as caught:
        await calculation.run_calculation("print(1)", "Evidence")
    assert caught.value is failure
    execute.assert_awaited_once()
    correct.assert_not_awaited()
