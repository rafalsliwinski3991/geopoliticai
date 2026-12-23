from collections.abc import Sequence
from typing import Any, cast

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableLambda
from langgraph.constants import END, START, TAG_NOSTREAM
from langgraph.graph import StateGraph
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel
from typing_extensions import TypedDict

from services import llm
from shared.config import LLMSettings
from shared.errors import LLMInvocationError
from shared.tracing import start_span

SETTINGS = LLMSettings(model="openai/gpt-6-luna")


class _Result(BaseModel):
    value: str


class _Item(BaseModel):
    value: str
    note: str | None = None


class _Nested(BaseModel):
    items: list[_Item]


class _State(TypedDict):
    value: str


def script_provider(
    monkeypatch: pytest.MonkeyPatch, content: str, finish_reason: str
) -> list[dict[str, Any]]:
    """Answer every OpenRouter request with one reply; return the requests sent."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    model = llm.build_openrouter_model(LLMSettings(model="openai/gpt-5.4-mini"))
    requests: list[dict[str, Any]] = []

    async def reply(**kwargs: Any) -> dict[str, Any]:
        requests.append(kwargs)
        return {
            "id": "gen-1",
            "model": "openai/gpt-5.4-mini",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish_reason,
                }
            ],
        }

    monkeypatch.setattr(model.client.chat, "send_async", reply)
    monkeypatch.setattr(llm, "build_openrouter_model", lambda settings: model)
    return requests


@pytest.mark.anyio
async def test_ainvoke_structured_wraps_provider_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    class FailingFake:
        def with_structured_output(
            self,
            schema: type[_Result],
            *,
            method: str,
            strict: bool,
            include_raw: bool,
        ) -> RunnableLambda[Any, Any]:
            return RunnableLambda(
                lambda _messages: (_ for _ in ()).throw(RuntimeError())
            )

    monkeypatch.setattr(llm, "build_openrouter_model", lambda settings: FailingFake())

    # Act + Assert
    with pytest.raises(LLMInvocationError, match="Structured model call failed\\."):
        await llm.ainvoke_structured("system", [], _Result, settings=SETTINGS)


@pytest.mark.anyio
async def test_ainvoke_structured_is_tagged_nostream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    configured_tags: list[list[str]] = []

    class FakeStructuredChain:
        def with_config(self, *, tags: list[str]) -> "FakeStructuredChain":
            configured_tags.append(tags)
            return self

        async def ainvoke(self, _messages: Sequence[BaseMessage]) -> dict[str, Any]:
            return {"raw": AIMessage(""), "parsed": {"value": "classified"}}

    class FakeClient:
        def with_structured_output(
            self,
            schema: type[_Result],
            *,
            method: str,
            strict: bool,
            include_raw: bool,
        ) -> FakeStructuredChain:
            return FakeStructuredChain()

    monkeypatch.setattr(llm, "build_openrouter_model", lambda settings: FakeClient())

    async def classify(_state: _State) -> _State:
        result = await llm.ainvoke_structured("system", [], _Result, settings=SETTINGS)
        return {"value": result.value}

    builder = StateGraph(_State, input_schema=_State, output_schema=_State)
    builder.add_node("classify", cast(Any, classify), input_schema=_State)
    builder.add_edge(START, "classify")
    builder.add_edge("classify", END)
    graph = builder.compile()

    # Act
    frames = [
        frame
        async for frame in graph.astream(
            cast(_State, {"value": ""}), stream_mode="messages"
        )
    ]

    # Assert
    assert configured_tags == [[TAG_NOSTREAM]]
    assert frames == []

    control_model = FakeListChatModel(responses=["visible"])

    async def untagged(_state: _State) -> _State:
        response = await control_model.ainvoke([HumanMessage("control")])
        return {"value": str(response.content)}

    control_builder = StateGraph(_State, input_schema=_State, output_schema=_State)
    control_builder.add_node("untagged", cast(Any, untagged), input_schema=_State)
    control_builder.add_edge(START, "untagged")
    control_builder.add_edge("untagged", END)
    control_graph = control_builder.compile()
    control_frames = [
        frame
        async for frame in control_graph.astream(
            cast(_State, {"value": ""}), stream_mode="messages"
        )
    ]

    assert control_frames


@pytest.mark.anyio
async def test_a_structured_request_closes_every_object_in_its_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI's strict mode refuses a schema with one open nested object, which
    failed every forecast while the flat test schemas passed."""
    # Arrange
    requests = script_provider(
        monkeypatch, '{"items": [{"value": "a", "note": null}]}', "stop"
    )

    # Act
    result = await llm.ainvoke_structured("system", [], _Nested, settings=SETTINGS)

    # Assert
    sent = requests[0]["response_format"]["json_schema"]
    item = sent["schema"]["properties"]["items"]["items"]
    assert sent["name"] == "_Nested"
    assert sent["strict"] is True
    assert sent["schema"]["additionalProperties"] is False
    assert item["additionalProperties"] is False
    assert item["required"] == ["value", "note"]
    assert result == _Nested(items=[_Item(value="a")])


@pytest.mark.anyio
@pytest.mark.parametrize("finish_reason", ["length", "error", "content_filter"])
async def test_a_cut_off_structured_reply_is_an_error_even_when_it_parses(
    monkeypatch: pytest.MonkeyPatch, finish_reason: str
) -> None:
    """LangChain closes truncated JSON, so a forecast would silently lose its
    last claims or end mid-sentence."""
    # Arrange
    truncated = (
        '{"items": [{"value": "a", "note": null}, {"value": "b", "note": "cut he'
    )
    script_provider(monkeypatch, truncated, finish_reason)

    # Act + Assert
    with pytest.raises(LLMInvocationError, match=finish_reason):
        await llm.ainvoke_structured("system", [], _Nested, settings=SETTINGS)


@pytest.mark.anyio
async def test_a_structured_reply_that_does_not_fit_its_schema_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A finished reply can still be unusable, and no caller checks it again."""
    # Arrange
    script_provider(monkeypatch, '{"unexpected": 1}', "stop")

    # Act + Assert
    with pytest.raises(LLMInvocationError, match="no usable object"):
        await llm.ainvoke_structured("system", [], _Nested, settings=SETTINGS)


@pytest.mark.parametrize("finish_reason", ["stop", "tool_calls", None])
def test_a_finished_reply_passes(finish_reason: str | None) -> None:
    """Fakes and some providers send no reason, which is no sign of a cut."""
    # Arrange
    reply = AIMessage("Done.", response_metadata={"finish_reason": finish_reason})

    # Act + Assert (a refusal would raise)
    llm.require_finished(reply)


def test_a_cut_off_reply_is_recorded_on_the_callers_span(
    phoenix_spans: InMemorySpanExporter,
) -> None:
    """The trace must say why the turn failed, whichever agent was writing."""
    # Arrange
    reply = AIMessage("Half an", response_metadata={"finish_reason": "length"})

    # Act
    with pytest.raises(LLMInvocationError), start_span("write_expert_answer"):
        llm.require_finished(reply)

    # Assert
    (span,) = phoenix_spans.get_finished_spans()
    assert dict(span.attributes or {})["model.cut_off"] == "length"


def test_the_openrouter_model_bounds_each_call_in_milliseconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`ChatOpenRouter` counts in milliseconds; seconds passed straight through
    would end every call at once."""
    # Arrange
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    settings = LLMSettings(model="openai/gpt-6-luna", timeout_seconds=60.0)

    # Act
    model = llm.build_openrouter_model(settings)

    # Assert
    assert model.request_timeout == 60_000


def test_the_openrouter_model_stops_retrying_after_150_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`ChatOpenRouter` reads `max_retries` as 150-second windows, so two meant
    five minutes of silence for a user when a provider was down."""
    # Arrange
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    # Act
    model = llm.build_openrouter_model(LLMSettings(model="openai/gpt-6-luna"))

    # Assert
    retries = model.client.sdk_configuration.retry_config
    assert retries.backoff.max_elapsed_time == 150_000


@pytest.mark.parametrize(
    ("effort", "sent"), [("low", {"effort": "low"}), (None, None)], ids=["set", "unset"]
)
def test_the_token_cap_and_the_reasoning_effort_reach_the_model(
    monkeypatch: pytest.MonkeyPatch, effort: str | None, sent: dict[str, str] | None
) -> None:
    """A cap that is not sent lets one answer cost any amount, and an effort sent
    as null is not the provider's default."""
    # Arrange
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    settings = LLMSettings(
        model="openai/gpt-6-luna", max_output_tokens=1_234, reasoning_effort=effort
    )

    # Act
    model = llm.build_openrouter_model(settings)

    # Assert
    request = model._default_params
    assert request["max_completion_tokens"] == 1_234
    assert request.get("reasoning") == sent


def test_the_openrouter_models_tokens_never_reach_the_answer_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent's own model is named `model`, like the orchestrator's, so only the
    tag keeps its working text out of the chat."""
    # Arrange
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    # Act
    model = llm.build_openrouter_model(LLMSettings(model="openai/gpt-6-luna"))

    # Assert
    assert model.tags == [TAG_NOSTREAM]


def test_a_user_facing_models_tokens_do_reach_the_answer_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The orchestrator's answer is streamed to the browser as it is written."""
    # Arrange
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    # Act
    model = llm.build_openrouter_model(
        LLMSettings(model="openai/gpt-6-luna"), user_facing=True
    )

    # Assert
    assert model.tags == []
