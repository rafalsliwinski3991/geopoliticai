import importlib
from collections.abc import Sequence
from typing import Any, AsyncIterator

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents.expert import ask_expert
from agents.expert.state import PipelineState, build_initial_pipeline_state
from models import Candidate, Source
from shared.errors import LLMInvocationError, NoSourcesError
from shared.frames import TokenFrame

expert = importlib.import_module("agents.expert")
graph_module: Any = importlib.import_module("agents.expert.graph")
retrieve_module = importlib.import_module("agents.expert.nodes.search_and_fetch")
llm_module = importlib.import_module("services.llm")

QUESTION = "What is 2 + 3?"


class ScriptedExpert:
    """One expert run's search, pages and answer model, scripted.

    The model is a named fake, so its span is found by name.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answer_model = FakeListChatModel(
            name="answer_model", responses=["It is 5."]
        )
        monkeypatch.setattr(retrieve_module, "search_allowlisted", self.search)
        monkeypatch.setattr(retrieve_module, "fetch_sources", self.fetch)
        monkeypatch.setattr(
            llm_module, "_build_client", lambda settings: self.answer_model
        )

    async def search(self, query: str, policy: Any) -> list[Candidate]:
        return [Candidate("title", "https://reuters.com/x", "reuters.com")]

    async def fetch(self, items: list[Candidate], policy: Any) -> list[Source]:
        return [Source("title", "https://reuters.com/x", "2 and 3")]


def parent_names(spans: Sequence[ReadableSpan]) -> dict[str, str | None]:
    """Map each span's name to its parent's name."""
    names = {span.context.span_id: span.name for span in spans if span.context}
    return {
        span.name: names.get(span.parent.span_id) if span.parent else None
        for span in spans
    }


def test_build_graph_returns_the_studio_export() -> None:
    """Studio and callers must use the same compiled workflow."""
    # Arrange
    exported = graph_module.graph

    # Act
    compiled = expert.build_graph()

    # Assert
    assert compiled is exported


def test_the_expert_answers_straight_from_the_fetched_pages() -> None:
    """No step between retrieval and the answer may run model-written code."""
    # Arrange
    compiled = expert.build_graph()

    # Act
    edges = {(edge.source, edge.target) for edge in compiled.get_graph().edges}

    # Assert
    assert edges == {
        (START, "search_and_fetch"),
        ("search_and_fetch", "answer"),
        ("answer", END),
    }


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
    from langchain_core.messages import AIMessageChunk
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


@pytest.mark.anyio
async def test_phoenix_shows_each_model_call_under_the_step_that_made_it(
    monkeypatch: pytest.MonkeyPatch, phoenix_spans: InMemorySpanExporter
) -> None:
    """A Phoenix trace alone must explain a run, and a model call outside its step
    cannot be told apart."""
    # Arrange
    ScriptedExpert(monkeypatch)

    # Act
    await ask_expert(QUESTION)

    # Assert
    parents = parent_names(phoenix_spans.get_finished_spans())
    assert {
        name: parents.get(name)
        for name in ("search_and_fetch", "answer", "answer_model")
    } == {
        "search_and_fetch": "run_expert_workflow",
        "answer": "run_expert_workflow",
        "answer_model": "answer",
    }


@pytest.mark.anyio
async def test_expert_keeps_page_text_out_of_parent_checkpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The expert never pauses, so it need not persist the pages it fetched."""
    # Arrange
    ScriptedExpert(monkeypatch)
    saver = InMemorySaver()
    config: RunnableConfig = {"configurable": {"thread_id": "expert-pages"}}

    async def research(state: PipelineState) -> dict[str, str]:
        result = await ask_expert(state["query"])
        return {"answer": result["answer"]}

    builder: StateGraph[PipelineState, None, PipelineState, PipelineState] = StateGraph(
        PipelineState
    )
    parent = (
        builder.add_node("research", research)
        .add_edge(START, "research")
        .add_edge("research", END)
        .compile(checkpointer=saver)
    )

    # Act
    await parent.ainvoke(build_initial_pipeline_state(QUESTION), config=config)

    # Assert
    namespaces = {
        saved.config["configurable"]["checkpoint_ns"]
        async for saved in saver.alist(config)
    }
    assert namespaces == {""}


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
