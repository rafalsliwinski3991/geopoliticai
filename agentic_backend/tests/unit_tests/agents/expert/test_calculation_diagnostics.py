"""Calculation diagnostics cannot change executable code or leak to the answer."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents.expert import calculation
from services import llm
from services.code_sandbox import CodeRun
from shared.errors import LLMInvocationError

REASON = "The figures require arithmetic."
CODE = "print(2 + 2)"
CORRECTED_CODE = "print(4)"


class ScriptedStructuredModel:
    """Return one structured reply and reject any unexpected additional call."""

    def __init__(
        self,
        result: Any,
        *,
        summary: str | None = None,
        failure: BaseException | None = None,
        parsing_error: bool = False,
    ) -> None:
        self.result = result
        self.summary = summary
        self.failure = failure
        self.parsing_error = parsing_error
        self.calls: list[list[Any]] = []
        self.schema: Any = None
        self.include_raw = False

    def with_structured_output(
        self, schema: Any, **kwargs: Any
    ) -> ScriptedStructuredModel:
        self.schema = schema
        self.include_raw = kwargs.get("include_raw", False)
        return self

    def with_config(self, **_: Any) -> ScriptedStructuredModel:
        return self

    async def ainvoke(self, messages: list[Any], **_: Any) -> Any:
        self.calls.append(messages)
        if len(self.calls) > 1:
            raise AssertionError("Unexpected additional model call")
        if self.failure:
            raise self.failure
        if not self.include_raw:
            return self.result
        content: Any = json.dumps(self.result)
        if self.summary:
            content = [
                {"type": "reasoning", "reasoning": self.summary},
                {"type": "text", "text": content},
            ]
        return {
            "raw": AIMessage(content=content),
            "parsed": None if self.parsing_error else self.result,
            "parsing_error": ValueError("invalid diagnostic")
            if self.parsing_error
            else None,
        }


@pytest.mark.anyio
@pytest.mark.parametrize("code", [None, CODE], ids=["skip", "calculate"])
async def test_calculation_decisions_record_a_reason_without_changing_code(
    phoenix_spans: InMemorySpanExporter,
    monkeypatch: pytest.MonkeyPatch,
    code: str | None,
) -> None:
    """A traced decision returns only code, including when the sandbox is skipped."""
    # Arrange
    model = ScriptedStructuredModel({"code": code, "trace_reason": REASON})
    monkeypatch.setattr(llm, "_build_structured_client", lambda *_args, **_kw: model)

    # Act
    result = await calculation.choose_calculation("Synthetic evidence")

    # Assert
    assert result == code
    assert len(model.calls) == 1
    assert model.schema["properties"]["trace_reason"]["anyOf"] == [
        {"type": "string"},
        {"type": "null"},
    ]
    span = next(
        s for s in phoenix_spans.get_finished_spans() if s.name == "assess_calculation"
    )
    assert span.attributes is not None
    assert span.attributes["calculation.decision.source"] == "prompted"
    assert span.attributes["calculation.decision.explanation"] == REASON


@pytest.mark.anyio
async def test_provider_summary_takes_precedence_over_a_requested_explanation(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The source label distinguishes a provider summary from generated rationale."""
    # Arrange
    summary = "Provider summary"
    model = ScriptedStructuredModel(
        {"code": CODE, "trace_reason": REASON}, summary=summary
    )
    monkeypatch.setattr(llm, "_build_structured_client", lambda *_args, **_kw: model)

    # Act
    result = await calculation.choose_calculation("Synthetic evidence")

    # Assert
    assert result == CODE
    assert len(model.calls) == 1
    span = next(
        s for s in phoenix_spans.get_finished_spans() if s.name == "assess_calculation"
    )
    assert span.attributes is not None
    assert span.attributes["calculation.decision.source"] == "provider"
    assert span.attributes["calculation.decision.explanation"] == summary


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reason", [None, "", 42, ["bad"]], ids=["missing", "blank", "number", "list"]
)
async def test_unusable_explanations_do_not_invalidate_a_calculation(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch, reason: Any
) -> None:
    """A malformed diagnostic must not turn valid code into a failed request."""
    # Arrange
    model = ScriptedStructuredModel({"code": CODE, "trace_reason": reason})
    monkeypatch.setattr(llm, "_build_structured_client", lambda *_args, **_kw: model)

    # Act
    result = await calculation.choose_calculation("Synthetic evidence")

    # Assert
    assert result == CODE
    assert len(model.calls) == 1
    span = next(
        s for s in phoenix_spans.get_finished_spans() if s.name == "assess_calculation"
    )
    assert span.attributes is not None
    assert span.attributes["calculation.decision.source"] == "unavailable"
    assert span.attributes["calculation.decision.missing_reason"] == "no_explanation"


@pytest.mark.anyio
async def test_a_missing_diagnostic_field_does_not_discard_valid_code(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A diagnostic parser error must not hide a valid original decision."""
    # Arrange
    model = ScriptedStructuredModel({"code": CODE}, parsing_error=True)
    monkeypatch.setattr(llm, "_build_structured_client", lambda *_args, **_kw: model)

    # Act
    result = await calculation.choose_calculation("Synthetic evidence")

    # Assert
    assert result == CODE
    assert len(model.calls) == 1
    span = next(
        s for s in phoenix_spans.get_finished_spans() if s.name == "assess_calculation"
    )
    assert span.attributes is not None
    assert span.attributes["calculation.decision.missing_reason"] == "no_explanation"


@pytest.mark.anyio
async def test_invalid_code_remains_a_model_error_with_tracing_enabled(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Making diagnostics tolerant must not make the executable result tolerant."""
    # Arrange
    model = ScriptedStructuredModel({"code": 42, "trace_reason": REASON})
    monkeypatch.setattr(llm, "_build_structured_client", lambda *_args, **_kw: model)

    # Act + Assert
    with pytest.raises(LLMInvocationError):
        await calculation.choose_calculation("Synthetic evidence")


@pytest.mark.anyio
async def test_a_code_correction_records_its_reason_without_executing_it(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only corrected code reaches the sandbox or the later answer."""
    # Arrange
    model = ScriptedStructuredModel({"code": CORRECTED_CODE, "trace_reason": REASON})
    monkeypatch.setattr(llm, "_build_structured_client", lambda *_args, **_kw: model)
    execute = AsyncMock(
        side_effect=[
            CodeRun("error", "", "synthetic error", 1, False, 1),
            CodeRun("ok", "4", "", 0, False, 1),
        ]
    )
    monkeypatch.setattr(calculation, "run_code", execute)

    # Act
    result = await calculation.run_calculation(CODE, "Synthetic evidence")

    # Assert
    assert result.code == CORRECTED_CODE
    assert [call.args[0] for call in execute.await_args_list] == [CODE, CORRECTED_CODE]
    assert len(model.calls) == 1
    span = next(
        s for s in phoenix_spans.get_finished_spans() if s.name == "run_calculation"
    )
    assert span.attributes is not None
    assert span.attributes["calculation.correction.source"] == "prompted"
    assert span.attributes["calculation.correction.explanation"] == REASON


@pytest.mark.anyio
async def test_tracing_off_uses_the_original_calculation_schema(
    captured_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ordinary decision request must not gain diagnostic fields."""
    # Arrange
    model = ScriptedStructuredModel(calculation.CalculationDecision(code=CODE))
    monkeypatch.setattr(llm, "_build_structured_client", lambda *_args, **_kw: model)

    # Act
    result = await calculation.choose_calculation("Synthetic evidence")

    # Assert
    assert result == CODE
    assert model.schema is calculation.CalculationDecision
    assert not model.include_raw
    assert len(model.calls) == 1
    span = next(
        s for s in captured_spans.get_finished_spans() if s.name == "assess_calculation"
    )
    assert span.attributes is not None
    assert "calculation.decision.source" not in span.attributes


@pytest.mark.anyio
async def test_cancellation_of_a_traced_decision_propagates(
    phoenix_spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancellation is not a missing diagnostic or a provider failure."""
    # Arrange
    model = ScriptedStructuredModel(None, failure=asyncio.CancelledError())
    monkeypatch.setattr(llm, "_build_structured_client", lambda *_args, **_kw: model)

    # Act + Assert
    with pytest.raises(asyncio.CancelledError):
        await calculation.choose_calculation("Synthetic evidence")
