import importlib
from typing import Any, AsyncIterator

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents.document_handler import DocumentContext, ask_document, build_graph
from agents.document_handler.nodes.retrieve import RewrittenQuery
from agents.document_handler.state import Chunk, build_initial_document_state
from services import llm
from shared.frames import TokenFrame

retrieve_module = importlib.import_module("agents.document_handler.nodes.retrieve")
answer_module = importlib.import_module("agents.document_handler.nodes.answer")

QUESTION = "What does it say about fees?"
EMBEDDING = [0.25, 0.5]
CHUNK: Chunk = {
    "filename": "terms.txt",
    "index": 3,
    "page_start": None,
    "page_end": None,
    "text": "Fees are 5 percent.",
}


class RecordingSearch:
    """A search function that remembers every embedding it was asked about."""

    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = chunks
        self.embeddings: list[list[float]] = []

    async def __call__(self, embedding: list[float], limit: int) -> list[Chunk]:
        self.embeddings.append(embedding)
        return self.chunks


@pytest.fixture(autouse=True)
def scripted_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every model and the embedder are replaced; nothing here calls a provider."""

    async def rewrite(*args: Any, **kwargs: Any) -> RewrittenQuery:
        return RewrittenQuery(
            search_query="fee schedule", language="en", scope="passages"
        )

    async def embed(text: str) -> list[float]:
        return EMBEDDING

    async def stream(*args: Any, **kwargs: Any) -> AsyncIterator[str]:
        yield "Fees are 5 percent "
        yield "[terms.txt, chunk 3]."

    monkeypatch.setattr(retrieve_module, "ainvoke_structured", rewrite)
    monkeypatch.setattr(retrieve_module, "embed_query", embed)
    monkeypatch.setattr(answer_module, "astream_text", stream)


@pytest.mark.anyio
async def test_the_search_function_reaches_the_node_through_the_context() -> None:
    """The thread's search is not graph state; it must arrive per run through the context."""
    # Arrange
    search = RecordingSearch([CHUNK])

    # Act
    await build_graph().ainvoke(
        build_initial_document_state(QUESTION, []),
        context=DocumentContext(search=search),
    )

    # Assert
    assert search.embeddings == [EMBEDDING]


@pytest.mark.anyio
async def test_the_document_stream_writes_each_answer_slice() -> None:
    """Delivering each slice as a custom frame keeps the standalone and nested streams alike."""
    # Arrange
    graph = build_graph()
    search = RecordingSearch([CHUNK])

    # Act
    tokens = [
        event.content
        async for event in graph.astream(
            build_initial_document_state(QUESTION, []),
            context=DocumentContext(search=search),
            stream_mode="custom",
        )
        if isinstance(event, TokenFrame)
    ]

    # Assert
    assert tokens == ["Fees are 5 percent ", "[terms.txt, chunk 3]."]


@pytest.mark.anyio
async def test_ask_document_returns_the_answer_and_the_chunks() -> None:
    """The orchestrator's tool shows the answer and keeps the chunks as its artifact."""
    # Arrange
    search = RecordingSearch([CHUNK])

    # Act
    result = await ask_document(QUESTION, [], search)

    # Assert
    assert result["answer"] == "Fees are 5 percent [terms.txt, chunk 3]."
    assert result["chunks"] == [CHUNK]


def test_the_context_can_be_described_for_studio() -> None:
    """`langgraph dev` asks for the context schema; a bare Callable field once broke it."""
    # Arrange
    graph = build_graph()

    # Act
    schema = graph.get_context_jsonschema()

    # Assert
    assert "search" not in schema.get("properties", {})


@pytest.mark.anyio
async def test_phoenix_places_document_calls_under_their_graph_nodes(
    monkeypatch: pytest.MonkeyPatch, phoenix_spans: InMemorySpanExporter
) -> None:
    """A trace distinguishes the query rewrite from the streamed answer."""
    # Arrange
    rewrite_model = FakeListChatModel(
        name="rewrite_model",
        responses=[
            '{"search_query":"fee schedule","language":"en","scope":"passages"}'
        ],
    )
    answer_model = FakeListChatModel(name="answer_model", responses=["5% [excerpt 3]."])

    async def rewrite(
        system_prompt: str,
        messages: list[BaseMessage],
        schema: type[RewrittenQuery],
        *,
        config: RunnableConfig | None = None,
        settings: Any = None,
    ) -> RewrittenQuery:
        reply = await rewrite_model.ainvoke(messages, config=config)
        return schema.model_validate_json(reply.text)

    monkeypatch.setattr(retrieve_module, "ainvoke_structured", rewrite)
    monkeypatch.setattr(answer_module, "astream_text", llm.astream_text)
    monkeypatch.setattr(llm, "_build_client", lambda settings: answer_model)

    # Act
    await ask_document(QUESTION, [], RecordingSearch([CHUNK]))

    # Assert
    spans = phoenix_spans.get_finished_spans()
    names = {span.context.span_id: span.name for span in spans if span.context}
    assert {
        span.name: names.get(span.parent.span_id) if span.parent else None
        for span in spans
        if span.name in {"rewrite_model", "document_search", "answer_model"}
    } == {
        "rewrite_model": "retrieve",
        "document_search": "retrieve",
        "answer_model": "answer",
    }
