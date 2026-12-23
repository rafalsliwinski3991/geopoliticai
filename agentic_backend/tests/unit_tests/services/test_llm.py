import json
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any, cast

import httpx
import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableLambda
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.constants import END, START, TAG_NOSTREAM
from langgraph.graph import StateGraph
from pydantic import BaseModel
from typing_extensions import TypedDict

from services import llm
from services.llm import build_chat_model
from shared.config import DEFAULT_LLM_SETTINGS, LLMSettings
from shared.errors import LLMInvocationError


class _Result(BaseModel):
    value: str


class _State(TypedDict):
    value: str


async def _text_stream(chunks: Sequence[str]) -> AsyncIterator[str]:
    for chunk in chunks:
        yield chunk


class _StreamingFake:
    def __init__(self, chunks: Sequence[str] | None = None) -> None:
        self.messages: list[BaseMessage] | None = None
        self.chunks = chunks or ["answer"]

    async def astream(self, messages: Sequence[BaseMessage], config: Any = None) -> Any:
        self.messages = list(messages)
        for chunk in self.chunks:
            yield AIMessage(chunk)


@pytest.mark.anyio
async def test_astream_text_still_prepends_one_system_and_one_human_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    fake = _StreamingFake()
    monkeypatch.setattr(llm, "_build_client", lambda settings: fake)

    # Act + Assert
    assert [chunk async for chunk in llm.astream_text("system", "human")] == ["answer"]
    assert fake.messages is not None
    assert [message.type for message in fake.messages] == ["system", "human"]
    assert [message.content for message in fake.messages] == ["system", "human"]


@pytest.mark.anyio
async def test_astream_messages_prepends_the_system_prompt_to_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    fake = _StreamingFake()
    monkeypatch.setattr(llm, "_build_client", lambda settings: fake)
    history = [HumanMessage("earlier"), AIMessage("reply")]

    # Act
    [chunk async for chunk in llm.astream_messages("system", history)]

    # Assert
    assert fake.messages is not None
    assert fake.messages == [SystemMessage("system"), *history]


@pytest.mark.anyio
async def test_astream_messages_wraps_provider_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    class FailingFake:
        async def astream(
            self, messages: Sequence[BaseMessage], config: Any = None
        ) -> Any:
            raise RuntimeError("provider failed")
            yield  # pragma: no cover

    monkeypatch.setattr(llm, "_build_client", lambda settings: FailingFake())

    # Act + Assert
    with pytest.raises(LLMInvocationError, match="Model call failed\\."):
        [chunk async for chunk in llm.astream_messages("system", [])]


@pytest.mark.anyio
async def test_collected_chunks_are_joined_and_stripped() -> None:
    # Arrange
    chunks = _text_stream(["  Padded ", "answer \n"])

    # Act
    text = await llm.collect_text(chunks)

    # Assert
    assert text == "Padded answer"


@pytest.mark.anyio
async def test_a_blank_stream_raises_the_default_empty_answer_message() -> None:
    # Arrange
    chunks = _text_stream(["  ", "\n"])

    # Act + Assert
    with pytest.raises(LLMInvocationError, match="Model returned an empty answer\\."):
        await llm.collect_text(chunks)


@pytest.mark.anyio
async def test_a_blank_stream_raises_the_caller_empty_message() -> None:
    # Arrange
    chunks = _text_stream([])

    # Act + Assert
    with pytest.raises(LLMInvocationError, match="Model returned an empty report\\."):
        await llm.collect_text(chunks, empty_message="Model returned an empty report.")


@pytest.mark.anyio
async def test_ainvoke_structured_wraps_provider_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    class FailingFake:
        def with_structured_output(
            self, schema: type[_Result], *, method: str, strict: bool
        ) -> RunnableLambda[Any, Any]:
            return RunnableLambda(
                lambda _messages: (_ for _ in ()).throw(RuntimeError())
            )

    monkeypatch.setattr(llm, "_build_structured_client", lambda settings: FailingFake())

    # Act + Assert
    with pytest.raises(LLMInvocationError, match="Structured model call failed\\."):
        await llm.ainvoke_structured("system", [], _Result)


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

        async def ainvoke(
            self, _messages: Sequence[BaseMessage], config: Any = None
        ) -> _Result:
            return _Result(value="classified")

    class FakeClient:
        def with_structured_output(
            self, schema: type[_Result], *, method: str, strict: bool
        ) -> FakeStructuredChain:
            return FakeStructuredChain()

    monkeypatch.setattr(llm, "_build_structured_client", lambda settings: FakeClient())

    async def classify(_state: _State) -> _State:
        result = await llm.ainvoke_structured("system", [], _Result)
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


def test_build_chat_model_returns_a_non_streaming_chat_open_ai(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    settings = LLMSettings(
        model="gpt-5.4-mini",
        temperature=1.0,
        timeout_seconds=120.0,
        max_output_tokens=16_384,
    )

    # Act
    client = build_chat_model(settings)

    # Assert
    assert isinstance(client, ChatOpenAI)
    assert client.streaming is False
    assert client.model_name == "gpt-5.4-mini"


@pytest.mark.anyio
async def test_gpt_5_4_mini_can_reason_and_call_a_function_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chat Completions rejects this combination before the supervisor can route."""
    # Arrange
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://openai.test/v1")
    monkeypatch.delenv("LC_OUTPUT_VERSION", raising=False)
    settings = LLMSettings(
        model="gpt-5.4-mini", reasoning_effort="low", temperature=None
    )
    requests: list[httpx.Request] = []

    @tool
    def lookup(query: str) -> str:
        """Look up the query."""
        return query

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path != "/v1/responses":
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Function tools require Responses when reasoning is enabled.",
                        "type": "invalid_request_error",
                        "param": "reasoning_effort",
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "resp_test",
                "object": "response",
                "model": settings.model,
                "status": "completed",
                "created_at": 1,
                "output": [
                    {
                        "type": "function_call",
                        "id": "fc_test",
                        "call_id": "call_test",
                        "name": "lookup",
                        "arguments": '{"query":"test"}',
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        monkeypatch.setattr(
            llm,
            "ChatOpenAI",
            lambda **kwargs: ChatOpenAI(http_async_client=http, **kwargs),
        )
        client = build_chat_model(settings).bind_tools([lookup])

        # Act
        reply = await client.ainvoke("Look up test.")

    # Assert
    (request,) = requests
    assert request.url.path == "/v1/responses"
    body = json.loads(request.content)
    assert body["reasoning"] == {"effort": "low"}
    assert body["tools"][0]["name"] == "lookup"
    assert body["store"] is False
    assert body["include"] == ["reasoning.encrypted_content"]
    assert isinstance(reply, AIMessage)
    assert [(call["name"], call["args"]) for call in reply.tool_calls] == [
        ("lookup", {"query": "test"})
    ]


@pytest.mark.parametrize(
    "build", [build_chat_model, llm._build_client], ids=["non-streaming", "streaming"]
)
def test_chat_clients_pass_explicit_reasoning_without_a_temperature(
    monkeypatch: pytest.MonkeyPatch, build: Callable[[LLMSettings], ChatOpenAI]
) -> None:
    """Streaming a report must not silently switch to the provider's no-reasoning default."""
    # Arrange
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    settings = LLMSettings(
        model="gpt-5.4-mini", reasoning_effort="medium", temperature=None
    )

    # Act
    client = build(settings)

    # Assert
    assert client.reasoning_effort == "medium"
    assert client.temperature is None


def test_build_chat_model_leaves_reasoning_effort_unset_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    monkeypatch.setenv("OPENAI_API_KEY", "test")

    # Act
    client = build_chat_model(DEFAULT_LLM_SETTINGS)

    # Assert
    assert client.reasoning_effort is None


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


def test_the_openrouter_models_tokens_never_reach_the_answer_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent's own model is named `model`, like the supervisor's, so only the
    tag keeps its working text out of the chat."""
    # Arrange
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    # Act
    model = llm.build_openrouter_model(LLMSettings(model="openai/gpt-6-luna"))

    # Assert
    assert model.tags == [TAG_NOSTREAM]
