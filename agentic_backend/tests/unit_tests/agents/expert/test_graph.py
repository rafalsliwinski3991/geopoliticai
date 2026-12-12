import importlib
from typing import Any, AsyncIterator

import pytest

from agents.expert import ask_expert
from agents.expert.calculation import CalculationDecision
from agents.expert.state import build_initial_pipeline_state
from models import Candidate, Source
from shared.errors import LLMInvocationError, NoSourcesError
from shared.frames import TokenFrame

expert = importlib.import_module("agents.expert")
graph_module: Any = importlib.import_module("agents.expert.graph")
retrieve_module = importlib.import_module("agents.expert.nodes.search_and_fetch")
calculation_module = importlib.import_module("agents.expert.calculation")
llm_module = importlib.import_module("services.llm")


@pytest.fixture(autouse=True)
def skip_calculation(monkeypatch: pytest.MonkeyPatch) -> None:
    async def decide(*args: Any, **kwargs: Any) -> CalculationDecision:
        return CalculationDecision(code=None)

    monkeypatch.setattr(calculation_module, "ainvoke_structured", decide)


def test_build_graph_returns_the_studio_export() -> None:
    """Studio and callers must use the same compiled workflow."""
    # Arrange
    exported = graph_module.graph

    # Act
    compiled = expert.build_graph()

    # Assert
    assert compiled is exported


@pytest.mark.anyio
async def test_execution_streams_answer_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    async def candidates(query: str, policy: Any) -> list[Candidate]:
        return [Candidate("title", "https://reuters.com/x", "reuters.com")]

    async def sources(items: list[Candidate], policy: Any) -> list[Source]:
        return [Source("title", "https://reuters.com/x", "body")]

    monkeypatch.setattr(retrieve_module, "search_allowlisted", candidates)
    monkeypatch.setattr(retrieve_module, "fetch_sources", sources)
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    monkeypatch.setattr(
        llm_module,
        "_build_client",
        lambda settings: FakeListChatModel(responses=["Hello world."]),
    )
    compiled = graph_module.build_graph()
    state = build_initial_pipeline_state("question")
    config = graph_module.build_runtime_config()

    # Act
    chunks = [
        event.content
        async for event in compiled.astream(state, config=config, stream_mode="custom")
        if isinstance(event, TokenFrame)
    ]

    # Assert
    assert "".join(chunks) == "Hello world."


@pytest.mark.anyio
async def test_execution_propagates_llm_failure_after_partial_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    async def candidates(query: str, policy: Any) -> list[Candidate]:
        return [Candidate("title", "https://reuters.com/x", "reuters.com")]

    async def sources(items: list[Candidate], policy: Any) -> list[Source]:
        return [Source("title", "https://reuters.com/x", "body")]

    monkeypatch.setattr(retrieve_module, "search_allowlisted", candidates)
    monkeypatch.setattr(retrieve_module, "fetch_sources", sources)
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessageChunk, BaseMessage
    from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

    class FailingChatModel(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "failing-test"

        def _generate(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: object,
        ) -> ChatResult:
            return ChatResult(
                generations=[ChatGeneration(message=AIMessageChunk(content="partial"))]
            )

        async def _astream(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: object,
        ) -> AsyncIterator[ChatGenerationChunk]:
            yield ChatGenerationChunk(message=AIMessageChunk(content="partial"))
            raise RuntimeError("provider failed")

    monkeypatch.setattr(
        llm_module, "_build_client", lambda settings: FailingChatModel()
    )
    compiled = graph_module.build_graph()
    state = build_initial_pipeline_state("question")
    config = graph_module.build_runtime_config()
    texts: list[str] = []

    # Act
    with pytest.raises(LLMInvocationError):
        async for event in compiled.astream(state, config=config, stream_mode="custom"):
            if isinstance(event, TokenFrame):
                texts.append(event.content)

    # Assert
    # Already-produced chunks are yielded before the exception surfaces, so no
    # partial output is lost.
    assert "partial" in texts


class RecordingGraph:
    """A compiled-graph stand-in: records each input and returns or raises what it was given."""

    def __init__(
        self, result: dict[str, Any] | None = None, error: Exception | None = None
    ):
        self.inputs: list[Any] = []
        self._result = result
        self._error = error

    async def ainvoke(self, graph_input: Any) -> dict[str, Any]:
        self.inputs.append(graph_input)
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


@pytest.mark.anyio
async def test_ask_expert_returns_what_the_graph_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The orchestrator's tool reads `answer` and `sources` from the graph's own
    state, so the wrapper must hand that state back untouched."""
    # Arrange
    final_state = {
        "answer": "Reply.",
        "sources": [Source("t", "https://a.example/x", "x")],
    }
    fake_graph = RecordingGraph(result=final_state)
    monkeypatch.setattr(graph_module, "graph", fake_graph)

    # Act
    result = await ask_expert("q")

    # Assert
    assert fake_graph.inputs == [
        {"query": "q", "search_query": "q", "sources": [], "answer": ""}
    ]
    assert result == final_state


@pytest.mark.anyio
async def test_ask_expert_forwards_search_query_into_initial_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Polish question is searched in English, so the graph must receive both."""
    # Arrange
    fake_graph = RecordingGraph(result={"answer": "", "sources": []})
    monkeypatch.setattr(graph_module, "graph", fake_graph)

    # Act
    await ask_expert("Czym jest NATO?", search_query="What is NATO?")

    # Assert
    assert fake_graph.inputs == [
        {
            "query": "Czym jest NATO?",
            "search_query": "What is NATO?",
            "sources": [],
            "answer": "",
        }
    ]


@pytest.mark.anyio
async def test_ask_expert_lets_a_pipeline_error_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A graph failure must reach the API's error frame, not turn into an empty answer."""
    # Arrange
    monkeypatch.setattr(
        graph_module, "graph", RecordingGraph(error=NoSourcesError("no pages"))
    )

    # Act + Assert
    with pytest.raises(NoSourcesError, match="no pages"):
        await ask_expert("q")
