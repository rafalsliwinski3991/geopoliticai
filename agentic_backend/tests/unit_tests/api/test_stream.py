import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, AsyncIterator, NoReturn
from unittest.mock import patch

import httpx
import pytest
from langchain_core.messages import AIMessage
from psycopg.errors import OperationalError

from agents.orchestrator import build_graph, build_initial_orchestrator_state
from agents.orchestrator.consts.progress import SEARCH_PROGRESS
from agents.orchestrator.state import OrchestratorContext
from api import quota as quota_module
from api import rate_limit, stream
from api.app import app
from shared import config
from shared.config import (
    DAILY_RESEARCH_TURNS,
    DAILY_RESEARCH_TURNS_ALL_USERS,
    FOOTER_PREFIX,
    FORECAST_TURN_COST,
    MAX_DAILY_REFUND_UNITS,
    LogContextFilter,
)
from shared.errors import (
    LLMInvocationError,
    NoSourcesError,
    PipelineError,
    ResearchLimitError,
    SearchUnavailableError,
)
from shared.frames import NoticeEvent, ProgressFrame, TokenFrame
from unit_tests.agents.orchestrator.conftest import ScriptedChatModel
from unit_tests.api.conftest import (
    CHARGE_DAY,
    RecordingQuota,
    _client_with_token,
    _events,
    _mint_token,
    _progress_labels,
    _turn_stream,
)


@pytest.mark.anyio
async def test_unknown_legacy_field_is_ignored(client: httpx.AsyncClient) -> None:
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        # Arrange
        yield TokenFrame(content="answer")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream",
            json={"query": "x", "thread_id": "t-1", "info" + "sphere": "legacy"},
        )
    # Assert
    assert response.status_code == 200
    assert _events(response.text)[-1]["type"] == "result"


@pytest.mark.anyio
async def test_sync_route_is_gone(client: httpx.AsyncClient) -> None:
    # Arrange
    # Arrange
    # Act
    response = await client.post(
        "/api/run_pipeline", json={"query": "x", "thread_id": "t-1"}
    )
    # Assert
    assert response.status_code == 404


@pytest.mark.anyio
async def test_stream_progress_tokens_result(client: httpx.AsyncClient) -> None:
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        # Arrange
        yield TokenFrame(content="Hello ")
        yield TokenFrame(content="world.")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    assert [event["type"] for event in events] == [
        "progress",
        "progress",
        "token",
        "token",
        "result",
    ]
    assert _progress_labels(events) == [
        "Thinking...",
        "Writing the answer...",
    ]
    assert all(
        event.get("label") != "Searching and reading sources..." for event in events
    )
    assert events[-1]["output"] == "Hello world."
    assert events[-1]["truncated"] is False


@pytest.mark.anyio
async def test_forwarded_progress_reaches_the_browser_verbatim(
    client: httpx.AsyncClient,
) -> None:
    """A node's progress payload is forwarded as the SSE frame itself.

    Replaces `test_expert_route_emits_the_search_frame`: the "Searching and
    reading sources..." frame is now emitted by `classify` through its writer
    and must arrive key for key, with nothing re-wrapped by `_generate`.
    """

    # Arrange
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield SEARCH_PROGRESS

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    assert _progress_labels(events) == [
        "Thinking...",
        "Searching and reading sources...",
    ]
    assert events[1] == {
        "type": "progress",
        "node": "search_and_fetch",
        "label": "Searching and reading sources...",
    }


@pytest.mark.anyio
async def test_a_notice_is_the_answer_and_emits_no_answer_progress(
    client: httpx.AsyncClient,
) -> None:
    """A finished forecast arrives whole; nothing is being written."""

    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield NoticeEvent(text="A finished forecast.")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    assert _progress_labels(events) == ["Thinking..."]
    assert events[-1]["type"] == "result"
    assert events[-1]["output"] == "A finished forecast."


@pytest.mark.anyio
@pytest.mark.parametrize(
    "custom_event",
    [
        pytest.param(
            {"type": "route", "destination": "geopolitical"}, id="unknown type"
        ),
        pytest.param(
            {"type": "progress", "node": "classify"}, id="progress without a label"
        ),
    ],
)
async def test_an_unknown_custom_event_is_skipped(
    monkeypatch: pytest.MonkeyPatch, custom_event: dict[str, Any]
) -> None:
    """A custom event that is not a frame is dropped by `_astream_answer`, never forwarded.

    Forwarded, it reached `_generate`'s slicing, where `value[:remaining]` on a
    dict killed the turn with a TypeError inside the SSE generator.
    """

    # Arrange
    class _FakeGraph:
        async def astream(
            self, graph_input: Any, config: Any, **kwargs: Any
        ) -> AsyncIterator[tuple[Any, str, Any]]:
            yield ((), "custom", custom_event)
            yield (
                ("",),
                "messages",
                (AIMessage("Answer."), {"langgraph_node": "supervisor"}),
            )

    # Act
    events = [
        event
        async for event in stream._astream_answer(
            _FakeGraph(), build_initial_orchestrator_state("q"), "t-1"
        )
    ]

    # Assert
    assert events == [TokenFrame(content="Answer.")]


@pytest.mark.anyio
async def test_an_empty_notice_sends_no_token(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty notice is no answer, so it sends no token and no answer progress.

    The guard sits in `_astream_answer`, so this drives the endpoint over a fake
    graph that yields only the empty notice. Without the guard the browser would
    see a "Writing the answer..." step and an empty token for a turn with nothing
    to write.
    """

    # Arrange
    class _FakeGraph:
        async def astream(
            self, graph_input: Any, config: Any, **kwargs: Any
        ) -> AsyncIterator[tuple[Any, str, Any]]:
            yield ((), "custom", NoticeEvent(text=""))

    monkeypatch.setattr(app.state, "graph", _FakeGraph())

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
    )

    # Assert
    events = _events(response.text)
    assert _progress_labels(events) == ["Thinking..."]
    assert all(event["type"] != "token" for event in events)
    assert events[-1] == {
        "type": "error",
        "status": 502,
        "message": "The model returned an empty answer.",
    }


@pytest.mark.anyio
async def test_a_stream_of_exactly_max_answer_chars_is_not_truncated(
    client: httpx.AsyncClient,
) -> None:
    """Nothing was dropped, so nothing may be labelled partial — a `>=`
    comparison would write `report-<date>-partial.md` for a complete report."""

    # Arrange
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield TokenFrame(content="a" * (config.MAX_ANSWER_CHARS - 10))
        yield TokenFrame(content="b" * 10)

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    assert events[-1]["type"] == "result"
    assert len(events[-1]["output"]) == config.MAX_ANSWER_CHARS
    assert events[-1]["truncated"] is False


@pytest.mark.anyio
async def test_stream_caps_answer_size(client: httpx.AsyncClient) -> None:
    # Arrange
    fully_consumed = False

    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        # Arrange
        nonlocal fully_consumed
        yield TokenFrame(content="x" * (config.MAX_ANSWER_CHARS + 1000))
        yield TokenFrame(content="ignored after the cap")
        fully_consumed = True

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    assert events[-1]["type"] == "result"
    assert len(events[-1]["output"]) == config.MAX_ANSWER_CHARS
    assert events[-1]["truncated"] is True
    assert fully_consumed


@pytest.mark.anyio
async def test_stream_error_has_no_result(client: httpx.AsyncClient) -> None:
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        # Arrange
        raise NoSourcesError("nothing usable")
        yield TokenFrame(content="never")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    # The thinking progress frame precedes the graph, so it survives a failure.
    assert [event["type"] for event in events] == ["progress", "error"]
    assert events[-1]["message"] == "nothing usable"


@pytest.mark.anyio
async def test_thread_id_is_required(client: httpx.AsyncClient) -> None:
    # Arrange
    # Arrange
    # Act
    response = await client.post("/api/run_pipeline/stream", json={"query": "x"})
    # Assert
    assert response.status_code == 422


@pytest.mark.anyio
async def test_thread_id_shape_is_validated(client: httpx.AsyncClient) -> None:
    # Arrange
    # Arrange
    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "../../etc"}
    )
    # Assert
    assert response.status_code == 422


@pytest.mark.anyio
async def test_query_validation(client: httpx.AsyncClient) -> None:
    """A turn is one non-empty query; a `resume` reply is no longer a turn."""
    # Act + Assert
    assert (
        await client.post(
            "/api/run_pipeline/stream", json={"query": "", "thread_id": "t-1"}
        )
    ).status_code == 422
    assert (
        await client.post(
            "/api/run_pipeline/stream",
            json={"query": "x" * 3000, "thread_id": "t-1"},
        )
    ).status_code == 422
    assert (await client.post("/api/run_pipeline/stream", json={})).status_code == 422
    assert (
        await client.post(
            "/api/run_pipeline/stream",
            json={"resume": "approve", "thread_id": "t-1"},
        )
    ).status_code == 422


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error", "status"),
    [
        (NoSourcesError("none"), 422),
        (SearchUnavailableError("down"), 503),
        (LLMInvocationError("bad"), 502),
    ],
)
async def test_stream_reports_error_status_per_type(
    client: httpx.AsyncClient, error: PipelineError, status: int
) -> None:
    # Arrange
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        raise error
        yield TokenFrame(content="never")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    assert [event["type"] for event in events] == ["progress", "error"]
    assert events[-1]["status"] == status
    assert events[-1]["message"] == str(error)


def test_search_progress_no_longer_lives_in_api() -> None:
    """The frame is emitted by `classify` and merely forwarded; the constant
    in `api/stream.py` is dead and must not be quietly left behind."""

    # Assert
    assert not hasattr(stream, "SEARCH_PROGRESS")


def _patch_expert_evidence_and_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from models import Candidate, Source

    search_module = importlib.import_module("agents.expert.nodes.search_and_fetch")
    llm_module = importlib.import_module("services.llm")

    async def candidates(query: str, policy: Any) -> list[Candidate]:
        return [Candidate("title", "https://reuters.com/x", "reuters.com")]

    async def sources(items: list[Candidate], policy: Any) -> list[Source]:
        return [Source("title", "https://reuters.com/x", "The values are 17 and 25.")]

    monkeypatch.setattr(search_module, "search_allowlisted", candidates)
    monkeypatch.setattr(search_module, "fetch_sources", sources)
    monkeypatch.setattr(
        llm_module,
        "_build_client",
        lambda settings: FakeListChatModel(responses=["Hello world."]),
    )


@pytest.mark.anyio
async def test_a_depth_answer_with_a_calculation_charges_one_unit(
    monkeypatch: pytest.MonkeyPatch,
    client: httpx.AsyncClient,
    quota: RecordingQuota,
) -> None:
    """Calculating is part of the ordinary expert turn, not a second paid turn."""
    # Arrange
    import importlib

    from agents.expert.calculation import CalculationDecision
    from services.code_sandbox import CodeRun

    calculation = importlib.import_module("agents.expert.calculation")
    supervisor = importlib.import_module("agents.orchestrator.nodes.supervisor")
    query = "Give me an in-depth analysis of the spending totals."
    code = "print(17 + 25)"
    runs: list[str] = []

    async def decide(*args: Any, **kwargs: Any) -> CalculationDecision:
        return CalculationDecision(code=code)

    async def run(code: str) -> CodeRun:
        runs.append(code)
        return CodeRun("ok", "42", "", 0, False, 1)

    expert = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "run_expert",
                "args": {"query": query, "search_query": "spending totals"},
                "id": "depth-answer",
            }
        ],
    )
    _patch_expert_evidence_and_answer(monkeypatch)
    supervisor_model = ScriptedChatModel([expert])
    footer_model = ScriptedChatModel([AIMessage("Next steps")])
    monkeypatch.setattr(calculation, "ainvoke_structured", decide)
    monkeypatch.setattr(calculation, "run_code", run)
    monkeypatch.setattr(
        supervisor, "_build_supervisor_client", lambda: supervisor_model
    )
    monkeypatch.setattr(supervisor, "_build_footer_client", lambda: footer_model)
    monkeypatch.setattr(app.state, "graph", build_graph(), raising=False)
    research_cost = 1
    expected_answer = "Hello world.\n\n---\nNext steps"

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": query, "thread_id": "t-1"}
    )

    # Assert
    events = _events(response.text)
    tokens = "".join(event["content"] for event in events if event["type"] == "token")
    assert tokens == expected_answer
    assert events[-1]["type"] == "result"
    assert events[-1]["output"] == expected_answer
    assert runs == [code]
    assert quota.calls == [
        ("site", DAILY_RESEARCH_TURNS_ALL_USERS, research_cost),
        ("user", 1, CHARGE_DAY, DAILY_RESEARCH_TURNS, research_cost),
    ]


@pytest.mark.parametrize(
    ("destination", "expected"),
    [("geopolitical", "Hello world."), ("other", "Hello world.")],
)
@pytest.mark.anyio
async def test_astream_answer_streams_the_answer_of_either_branch(
    monkeypatch: pytest.MonkeyPatch, destination: str, expected: str
) -> None:
    """The one test that actually executes `_astream_answer`.

    Covers `subgraphs=True`, the three-tuple unpacking, the custom-mode
    forwarding, the `langgraph_node` filter across the answer nodes, the
    `AIMessage` narrowing, and `message.text` together; every other test
    here patches it out. The geopolitical case is the regression guard for
    nested-subgraph streaming: without `subgraphs=True` it yields nothing at
    all.
    """
    # Arrange
    import importlib

    from agents.expert.calculation import CalculationDecision

    calculation_module = importlib.import_module("agents.expert.calculation")
    supervisor_module = importlib.import_module("agents.orchestrator.nodes.supervisor")
    graph_module = importlib.import_module("agents.orchestrator.graph")

    async def decide(*args: Any, **kwargs: Any) -> CalculationDecision:
        return CalculationDecision(code=None)

    _patch_expert_evidence_and_answer(monkeypatch)
    monkeypatch.setattr(calculation_module, "ainvoke_structured", decide)

    calls = {
        "geopolitical": {
            "name": "run_expert",
            "args": {"query": "question"},
            "id": "call-1",
        },
    }
    supervisor_fake = ScriptedChatModel(
        [
            AIMessage(content="", tool_calls=[calls[destination]])
            if destination in calls
            else AIMessage(content="Hello world.")
        ]
    )
    footer_fake = ScriptedChatModel([AIMessage("1. Next steps")])
    monkeypatch.setattr(
        supervisor_module, "_build_supervisor_client", lambda: supervisor_fake
    )
    monkeypatch.setattr(supervisor_module, "_build_footer_client", lambda: footer_fake)

    state = build_initial_orchestrator_state("question")
    graph = graph_module.build_graph()

    # Act
    events = [event async for event in stream._astream_answer(graph, state, "t-1")]
    # Assert
    tokens = "".join(event.content for event in events if isinstance(event, TokenFrame))
    assert tokens == expected
    if destination == "geopolitical":
        assert SEARCH_PROGRESS in events
    if destination == "other":
        assert [event for event in events if isinstance(event, ProgressFrame)] == []


@pytest.mark.anyio
async def test_astream_answer_forwards_unstreamed_supervisor_chat_as_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the supervisor emits an unstreamed chat AIMessage without prior token chunks,
    _astream_answer must forward the completed message as a token while skipping footer notices.
    """
    # Arrange
    from langchain_core.messages import AIMessage

    expected_token = "Good morning! I am GeopoliticAI's supervisor assistant."
    footer_text = f"{FOOTER_PREFIX}**What next?**\n- Ask a follow-up (1 research turn)"

    class _FakeUnstreamedGraph:
        async def astream(self, *args: Any, **kwargs: Any) -> Any:
            yield (
                (),
                "messages",
                (
                    AIMessage(content=expected_token),
                    {"langgraph_node": "supervisor"},
                ),
            )
            yield (
                (),
                "messages",
                (
                    AIMessage(content=footer_text),
                    {"langgraph_node": "supervisor"},
                ),
            )

    state = build_initial_orchestrator_state("Hello!")

    # Act
    events = [
        event
        async for event in stream._astream_answer(_FakeUnstreamedGraph(), state, "t-1")
    ]

    # Assert
    tokens = [event.content for event in events if isinstance(event, TokenFrame)]
    assert tokens == [expected_token]


@pytest.mark.anyio
async def test_astream_answer_does_not_repeat_a_streamed_supervisor_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chunks then the completed message from `supervisor` must reach the browser once."""
    # Arrange
    from langchain_core.messages import AIMessage, AIMessageChunk

    metadata = {"langgraph_node": "supervisor"}

    class _FakeStreamingGraph:
        async def astream(self, *args: Any, **kwargs: Any) -> Any:
            yield ((), "messages", (AIMessageChunk(content="Good "), metadata))
            yield ((), "messages", (AIMessageChunk(content="morning."), metadata))
            yield ((), "messages", (AIMessage(content="Good morning."), metadata))

    # Act
    events = [
        event
        async for event in stream._astream_answer(
            _FakeStreamingGraph(), build_initial_orchestrator_state("Hi"), "t-1"
        )
    ]

    # Assert
    assert [event.content for event in events if isinstance(event, TokenFrame)] == [
        "Good ",
        "morning.",
    ]


@pytest.mark.anyio
async def test_stream_without_a_token_is_401_and_the_graph_is_never_touched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One test asserts the negative: no header, no graph, no 200."""
    # Arrange
    # Arrange
    rate_limit._rate_limit_store.clear()
    app.state.pool = None
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )

    async def boom(*args: Any, **kwargs: Any) -> NoReturn:
        raise AssertionError("the graph must not be reached without a token")

    monkeypatch.setattr(stream, "claim_thread", boom)
    monkeypatch.setattr(stream, "_astream_answer", boom)

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
    )
    # Assert
    assert response.status_code == 401


@pytest.mark.anyio
async def test_stream_with_an_expired_token_is_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    # Arrange
    rate_limit._rate_limit_store.clear()
    app.state.pool = None
    client = _client_with_token(_mint_token(user_id=1, expired=True))

    async def boom(*args: Any, **kwargs: Any) -> NoReturn:
        raise AssertionError("the graph must not be reached with an expired token")

    monkeypatch.setattr(stream, "claim_thread", boom)
    monkeypatch.setattr(stream, "_astream_answer", boom)

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
    )
    # Assert
    assert response.status_code == 401


@pytest.mark.anyio
async def test_another_users_thread_is_403_and_the_graph_is_never_invoked(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The thread ownership check runs before anything expensive happens."""

    # Arrange
    # Arrange
    async def deny(*args: Any, **kwargs: Any) -> bool:
        return False

    async def boom(*args: Any, **kwargs: Any) -> NoReturn:
        raise AssertionError("the graph must not run for someone else's thread")

    monkeypatch.setattr(stream, "claim_thread", deny)
    monkeypatch.setattr(stream, "_astream_answer", boom)

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
    )
    # Assert
    assert response.status_code == 403


@pytest.mark.anyio
async def test_an_old_turn_is_refused_before_work_starts(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
) -> None:
    """An owned thread created before the UTC cutoff cannot start a turn."""
    # Arrange
    cutoff = datetime(2026, 12, 11, 17, 30, tzinfo=UTC)
    app.state.thread_write_cutoff = cutoff

    async def find_created_at(*args: Any, **kwargs: Any) -> datetime:
        return datetime(2026, 12, 11, 17, 29, tzinfo=UTC)

    async def boom(*args: Any, **kwargs: Any) -> NoReturn:
        raise AssertionError("an old turn must not reach the pipeline")

    monkeypatch.setattr(stream, "find_owned_thread_created_at", find_created_at)
    monkeypatch.setattr(stream, "_astream_answer", boom)
    monkeypatch.setattr(stream, "build_orchestrator_context", boom)

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-old"}
    )

    # Assert
    assert response.status_code == 410
    assert response.json() == {
        "detail": "This conversation is read-only. Start a new conversation to continue."
    }
    assert quota.calls == []


@pytest.mark.anyio
async def test_a_foreign_thread_does_not_reveal_its_cutoff_status(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even with the cutoff enabled, the response exposes no foreign thread age."""
    # Arrange
    app.state.thread_write_cutoff = datetime(2026, 12, 11, 17, 30, tzinfo=UTC)

    async def deny_claim(*args: Any, **kwargs: Any) -> bool:
        return False

    async def no_owned_timestamp(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(stream, "claim_thread", deny_claim)
    monkeypatch.setattr(stream, "find_owned_thread_created_at", no_owned_timestamp)

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-foreign"}
    )

    # Assert
    assert response.status_code == 403
    assert response.json() == {"detail": "That conversation is not yours."}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "created_at",
    [
        datetime(2026, 12, 11, 17, 30, tzinfo=UTC),
        datetime(2026, 12, 11, 17, 31, tzinfo=UTC),
    ],
    ids=["at cutoff", "after cutoff"],
)
async def test_a_thread_at_or_after_the_cutoff_can_run(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    created_at: datetime,
) -> None:
    """A thread at or after the fixed boundary remains writable."""
    # Arrange
    app.state.thread_write_cutoff = datetime(2026, 12, 11, 17, 30, tzinfo=UTC)

    async def find_created_at(*args: Any, **kwargs: Any) -> datetime:
        return created_at

    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield TokenFrame(content="allowed")

    monkeypatch.setattr(stream, "find_owned_thread_created_at", find_created_at)

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-new"}
        )

    # Assert
    assert response.status_code == 200
    assert _events(response.text)[-1]["output"] == "allowed"


@pytest.mark.anyio
async def test_the_21st_research_turn_is_429_mid_stream(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """The cap is enforced in the counted branch: a research turn over it is
    refused with a 429 error frame on an HTTP 200, never a result."""

    # Arrange
    # The caller's own cap is the one already reached; the site still has
    # headroom for the refusal (the autouse `quota` fixture).
    quota.user_has_room = False

    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield stream._Counted(destination=None)
        yield TokenFrame(content="never")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    assert response.status_code == 200
    events = _events(response.text)
    assert events[-1]["type"] == "error"
    assert events[-1]["status"] == 429
    assert all(event["type"] != "result" for event in events)


@pytest.mark.anyio
async def test_a_chat_routed_turn_proceeds_at_the_cap(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, quota: RecordingQuota
) -> None:
    """Chat is free (Q5b): an exhausted user may still chat, and the counted
    branch — the only place a turn is refused — never fires."""

    # Arrange
    # Arrange
    async def exhausted(pool: Any, *, user_id: int) -> int:
        return DAILY_RESEARCH_TURNS

    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield TokenFrame(content="Hello.")

    monkeypatch.setattr(quota_module, "quota_used", exhausted)
    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream",
            json={"query": "chat please", "thread_id": "t-1"},
        )
    # Assert
    assert response.status_code == 200
    assert _events(response.text)[-1]["type"] == "result"
    assert quota.calls == []


@pytest.mark.anyio
async def test_a_turn_refused_by_the_site_ceiling_does_not_charge_the_user(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """The site increment commits before the user's: a turn the site refuses
    costs the caller nothing, with no advisory read that a race could open."""

    # Arrange
    # The site is already at its ceiling; the caller still has headroom.
    quota.site_has_room = False

    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield stream._Counted(destination=None)
        yield TokenFrame(content="never")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    assert events[-1]["type"] == "error"
    assert events[-1]["status"] == 429
    assert events[-1]["message"] == "The site has used today's research capacity."
    assert all(event["type"] != "result" for event in events)
    assert quota.charged() == []


@pytest.mark.anyio
async def test_a_chat_routed_turn_does_not_increment_the_quota(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """`other` is not a research destination; the increment never fires."""

    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield TokenFrame(content="Hello.")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream",
            json={"query": "chat please", "thread_id": "t-1"},
        )
    # Assert
    assert response.status_code == 200
    assert _events(response.text)[-1]["type"] == "result"
    assert quota.calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("destination", ["geopolitical", "document"])
async def test_a_research_routed_turn_increments_exactly_once(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    destination: str,
) -> None:
    """Counting rides the `classify` updates frame, once, in _generate.

    This test fails against a `_generate` that never grew the `counted`
    branch, which is the whole point: implementing only the _astream_answer
    half ships an unlimited quota with a green suite.
    """
    # Arrange
    from langchain_core.messages import AIMessageChunk

    supervisor_update = {"supervisor": {"destination": destination}}
    seen_inputs: list[Any] = []

    class _FakeGraph:
        async def astream(
            self, graph_input: Any, config: Any, **kwargs: Any
        ) -> AsyncIterator[tuple[Any, str, Any]]:
            seen_inputs.append(graph_input)
            # updates mode, empty namespace first — as langgraph delivers it
            yield ("", "updates", supervisor_update)
            # the answer arrives via messages mode as chunks
            yield (
                ("",),
                "messages",
                (AIMessageChunk(content="Answer."), {"langgraph_node": "supervisor"}),
            )

    monkeypatch.setattr(app.state, "graph", _FakeGraph())

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
    )
    # Assert
    assert response.status_code == 200
    events = _events(response.text)
    assert events[-1]["type"] == "result"
    # The site entry comes first: a turn the site refuses costs the user nothing.
    assert quota.calls == [
        ("site", DAILY_RESEARCH_TURNS_ALL_USERS, 1),
        ("user", 1, CHARGE_DAY, DAILY_RESEARCH_TURNS, 1),
    ]


@pytest.mark.anyio
async def test_a_turn_that_fails_after_routing_still_increments_once(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """The charge happened once when routing counted the turn, and the error
    frame gives its unit back to the charge day: a failed turn must not eat
    the user's units."""

    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield stream._Counted(destination=None)
        raise NoSourcesError("down")
        yield TokenFrame(content="never")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    assert response.status_code == 200
    events = _events(response.text)
    assert events[-1]["type"] == "error"
    assert quota.charged() == [("user", 1, CHARGE_DAY, DAILY_RESEARCH_TURNS, 1)]
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, 1)]


@pytest.mark.anyio
async def test_a_turn_at_the_cap_ends_with_a_429_error_frame(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """A concurrent turn took the last one before this turn's increment."""

    # Arrange
    quota.user_has_room = False

    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield stream._Counted(destination=None)
        yield TokenFrame(content="free answer")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    assert events[-1]["type"] == "error"
    assert events[-1]["status"] == 429
    assert all(event["type"] != "result" for event in events)


@pytest.mark.anyio
async def test_a_client_that_disconnects_mid_stream_is_still_counted(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """The count lands at the classify frame, before any token is spent.

    Counting on the `expert` or `reporter` frame passes every other test here
    and still leaves the quota bypassable by hanging up once tokens start:
    abort the fetch mid-answer and the turn was free. This test pins the
    counting to the earliest frame.
    """

    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield stream._Counted(destination=None)
        yield TokenFrame(content="partial answer")
        # (in production the run continues long past the first token)

    # Act
    with patch("api.stream._astream_answer", turn):
        async with client.stream(
            "POST", "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        ) as response:
            # Read only until tokens reach the browser, then hang up: the
            # result never arrives, and the turn is still paid for.
            async for line in response.aiter_lines():
                if line.startswith("data: ") and '"token"' in line:
                    break
    # Assert
    assert quota.charged() == [("user", 1, CHARGE_DAY, DAILY_RESEARCH_TURNS, 1)]
    assert quota.refunds() == []


@pytest.mark.anyio
async def test_a_cancelled_response_is_still_counted(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """A response abandoned mid-run is still counted, and refunds nothing.

    `ASGITransport` only hands the body back once the app has finished, so
    breaking out of `aiter_lines` above reads a finished buffer. The disconnect
    a browser really causes is the cancellation of the app's task while the
    run is still streaming — and that cancellation gives no units back.
    """

    # Arrange — the run signals past the counted frame, then hangs until the
    # cancellation reaches it.
    past_the_count = asyncio.Event()

    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield stream._Counted(destination=None)
        yield TokenFrame(content="partial answer")
        past_the_count.set()
        await asyncio.Event().wait()  # never set: the run hangs until cancelled

    async def abandon() -> None:
        with patch("api.stream._astream_answer", turn):
            async with client.stream(
                "POST",
                "/api/run_pipeline/stream",
                json={"query": "x", "thread_id": "t-1"},
            ):
                pass  # the body never completes; the task is cancelled instead

    # Act — cancel the response while the run is still streaming.
    abandoned = asyncio.create_task(abandon())
    await past_the_count.wait()
    abandoned.cancel()
    with pytest.raises(asyncio.CancelledError):
        await abandoned

    # Assert
    assert quota.charged() == [("user", 1, CHARGE_DAY, DAILY_RESEARCH_TURNS, 1)]
    assert quota.refunds() == []


@pytest.mark.anyio
async def test_unexpected_stream_failure_log_names_the_thread_and_user(
    client: httpx.AsyncClient,
) -> None:
    # Arrange
    # Arrange: a handler with the production filter, so the assertion runs on
    # the same path a real log line takes.
    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Collect()
    handler.addFilter(LogContextFilter())
    api_logger = logging.getLogger("api")
    api_logger.addHandler(handler)

    async def boom(
        graph: Any, graph_input: Any, thread_id: str
    ) -> AsyncIterator[stream.StreamEvent]:
        raise RuntimeError("graph exploded")
        yield TokenFrame(content="never")

    # Act
    try:
        with patch("api.stream._astream_answer", boom):
            await client.post(
                "/api/run_pipeline/stream",
                json={"query": "x", "thread_id": "thread-corr-1"},
            )
    finally:
        api_logger.removeHandler(handler)

    # Assert
    failure = next(
        r
        for r in records
        if r.getMessage() == "Streaming pipeline failed unexpectedly."
    )
    assert failure.thread_id == "thread-corr-1"  # type: ignore[attr-defined]
    assert failure.user_id == 1  # type: ignore[attr-defined]


@pytest.mark.anyio
async def test_a_geopolitical_turn_still_spends_one(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield stream._Counted(destination="geopolitical")
        yield TokenFrame(content="never")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    assert response.status_code == 200
    assert quota.calls == [
        ("site", DAILY_RESEARCH_TURNS_ALL_USERS, 1),
        ("user", 1, CHARGE_DAY, DAILY_RESEARCH_TURNS, 1),
    ]


@pytest.mark.anyio
async def test_a_geopolitical_turn_skips_the_headroom_read(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A one-unit turn is never refused by the headroom, so it never reads it."""

    # Arrange
    reads: list[int] = []

    async def read(pool: Any, *, user_id: int) -> int:
        reads.append(user_id)
        return 0

    monkeypatch.setattr(quota_module, "quota_used", read)

    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield stream._Counted(destination="geopolitical")
        yield TokenFrame(content="never")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    assert response.status_code == 200
    assert reads == []
    assert _events(response.text)[-1]["type"] == "result"


@pytest.mark.anyio
async def test_a_forecast_reaches_the_browser_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real graph: the forecast arrives as one `notice`, never a token,
    and the counted event carries the destination."""

    # Arrange
    import importlib

    from langchain_core.messages import AIMessage

    supervisor_module = importlib.import_module("agents.orchestrator.nodes.supervisor")
    forecast_tool_module = importlib.import_module(
        "agents.orchestrator.tools.deep_forecaster"
    )
    graph_module = importlib.import_module("agents.orchestrator.graph")

    FORECAST_ANSWER = "Forecast answer [a](https://reuters.com/x)."

    async def fake_forecast(query: str, store: Any = None) -> str:
        return FORECAST_ANSWER

    supervisor_fake = ScriptedChatModel(
        [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "run_deep_forecaster",
                        "args": {"question": "q", "asked_with": "forecast"},
                        "id": "call-forecast",
                    }
                ],
            )
        ]
    )
    footer_fake = ScriptedChatModel([AIMessage("1. Next steps")])
    monkeypatch.setattr(
        supervisor_module, "_build_supervisor_client", lambda: supervisor_fake
    )
    monkeypatch.setattr(supervisor_module, "_build_footer_client", lambda: footer_fake)
    monkeypatch.setattr(forecast_tool_module, "forecast", fake_forecast)
    graph = graph_module.build_graph()

    # Act
    events = [
        event
        async for event in stream._astream_answer(
            graph, build_initial_orchestrator_state("q"), "t-1"
        )
    ]
    # Assert
    assert stream._Counted(destination="forecast") in events
    assert [event.text for event in events if isinstance(event, NoticeEvent)] == [
        FORECAST_ANSWER,
        "\n\n---\n1. Next steps",
    ]
    assert [event for event in events if isinstance(event, TokenFrame)] == []


@pytest.mark.anyio
async def test_no_forecaster_node_is_an_answer_node() -> None:
    # Arrange
    from agents.deep_forecaster.graph import build_graph

    # Assert
    forecaster_nodes = (
        set(build_graph().get_graph().nodes) - {"__start__", "__end__"}
    ) | {"deep_forecaster"}
    assert forecaster_nodes & stream.ANSWER_NODES == set()


@pytest.mark.anyio
async def test_stream_endpoint_binds_the_trace_user(client: httpx.AsyncClient) -> None:
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield TokenFrame(content="answer")

    calls: list[int] = []

    def spy(user_id: int) -> None:
        calls.append(user_id)

    # Act
    with (
        patch("api.stream.bind_trace_user", spy),
        patch("api.stream._astream_answer", turn),
    ):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    assert response.status_code == 200
    assert calls == [1]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error", "status"),
    [
        (NoSourcesError("no usable sources"), 422),
        (SearchUnavailableError("every search failed"), 503),
        (LLMInvocationError("the council died"), 502),
        (ResearchLimitError("the forecast ran out of time"), 504),
    ],
    ids=["no sources 422", "outage 503", "model 502", "time limit 504"],
)
async def test_a_forecast_failure_reaches_the_browser_and_refunds(
    client: httpx.AsyncClient, quota: RecordingQuota, error: PipelineError, status: int
) -> None:
    """A forecast the user paid 20 units for must not eat the charge when it
    fails: every error frame gives the units back, or a user with a
    reproducible failure (a topic with no sources) pays for every retry and
    simply stops using forecasts."""

    # Arrange — the counted forecast frame streams, then the case's error raises.
    turn = _turn_stream("forecast", error=error)

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    events = _events(response.text)
    assert events[-1]["type"] == "error"
    assert events[-1]["status"] == status
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, FORECAST_TURN_COST)]
    # Site units never come back: the site ceiling is touched once, by the
    # turn's own charge, never by the refund.
    assert quota.site_calls() == [
        ("site", DAILY_RESEARCH_TURNS_ALL_USERS, FORECAST_TURN_COST)
    ]


@pytest.mark.anyio
async def test_an_unexpected_failure_gives_the_units_back(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """The generic 500 path is still an error frame: a counted turn that dies
    of a bug gives its one unit back like any other failed turn."""

    # Arrange — the counted turn streams, then dies of a bug.
    turn = _turn_stream(None, error=RuntimeError("graph exploded"))

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    events = _events(response.text)
    assert events[-1]["type"] == "error"
    assert events[-1]["status"] == 500
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, 1)]
    # Site units never come back: the site ceiling is touched once, by the
    # turn's own charge, never by the refund.
    assert quota.site_calls() == [("site", DAILY_RESEARCH_TURNS_ALL_USERS, 1)]


@pytest.mark.anyio
async def test_an_empty_answer_gives_the_units_back(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """An answer that produced no text is the 502 path: the charge is given
    back before the error frame reaches the browser."""

    # Arrange — the counted frame streams, then the stream ends with no answer.
    turn = _turn_stream(None)

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    events = _events(response.text)
    assert events[-1]["type"] == "error"
    assert events[-1]["status"] == 502
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, 1)]
    # Site units never come back: the site ceiling is touched once, by the
    # turn's own charge, never by the refund.
    assert quota.site_calls() == [("site", DAILY_RESEARCH_TURNS_ALL_USERS, 1)]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "events",
    [
        [TokenFrame(content="The answer.")],
        [TokenFrame(content="x" * (config.MAX_ANSWER_CHARS + 1))],
    ],
    ids=["answer", "truncated"],
)
async def test_an_answered_turn_keeps_its_charge(
    client: httpx.AsyncClient, quota: RecordingQuota, events: list[stream.StreamEvent]
) -> None:
    """Only an error frame gives units back: a turn that delivered something, a
    full answer or a long clipped one, keeps its charge."""

    # Arrange
    turn = _turn_stream(None, *events)

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    assert response.status_code == 200
    assert quota.refunds() == []
    assert quota.charged() == [("user", 1, CHARGE_DAY, DAILY_RESEARCH_TURNS, 1)]


@pytest.mark.anyio
async def test_a_failed_free_turn_refunds_nothing(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """Nothing was taken, so nothing is given back: a chat-path failure that
    never reached the counted branch must not even look at the counters."""

    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        raise NoSourcesError("down")
        yield TokenFrame(content="never")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    events = _events(response.text)
    assert events[-1]["type"] == "error"
    assert events[-1]["status"] == 422
    assert quota.calls == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "destination", "cost"),
    [
        ("headroom", "forecast", FORECAST_TURN_COST),
        ("site ceiling", "forecast", FORECAST_TURN_COST),
        ("lost race", "forecast", FORECAST_TURN_COST),
    ],
    ids=[
        "headroom forecast",
        "site ceiling forecast",
        "lost race forecast",
    ],
)
async def test_a_refused_turn_refunds_nothing(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    kind: str,
    destination: str,
    cost: int,
) -> None:
    """A turn refused with a 429 was never counted, so a refund would double
    the user's units: every refusal path gives nothing back."""

    # Arrange — each refusal fires before the user's own counter is charged.
    if kind == "headroom":
        # One short of affordable: the advisory pre-read refuses first.
        async def nearly_exhausted(pool: Any, *, user_id: int) -> int:
            return DAILY_RESEARCH_TURNS - cost + 1

        monkeypatch.setattr(quota_module, "quota_used", nearly_exhausted)
    elif kind == "site ceiling":
        # The caller has headroom; the site-wide ceiling is spent.
        quota.site_has_room = False
    else:  # lost race
        # The pre-read sees a fresh day; a concurrent turn wins the upsert.
        async def fresh(pool: Any, *, user_id: int) -> int:
            return 0

        monkeypatch.setattr(quota_module, "quota_used", fresh)
        quota.user_has_room = False

    turn = _turn_stream(destination)

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    events = _events(response.text)
    assert events[-1]["type"] == "error"
    assert events[-1]["status"] == 429
    site_charge = ("site", DAILY_RESEARCH_TURNS_ALL_USERS, cost)
    charged_turn = ("user", 1, CHARGE_DAY, DAILY_RESEARCH_TURNS, cost)
    if kind == "headroom":
        expected_calls: list[tuple[Any, ...]] = []
    elif kind == "site ceiling":
        expected_calls = [site_charge]
    else:
        expected_calls = [site_charge, charged_turn]
    assert quota.calls == expected_calls
    assert quota.refunds() == []


@pytest.mark.anyio
async def test_a_failed_refund_keeps_the_original_error(
    client: httpx.AsyncClient,
    quota: RecordingQuota,
) -> None:
    """A refund the database refuses is logged and swallowed: the user is
    about to see the turn's real error, and the refund's failure must not
    replace it."""

    # Arrange
    quota.refund_error = OperationalError("db down")
    error = NoSourcesError("no usable sources")
    turn = _turn_stream("forecast", error=error)

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    events = _events(response.text)
    assert events[-1] == {"type": "error", "status": 422, "message": str(error)}


@pytest.mark.anyio
async def test_the_cap_counts_units(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
) -> None:
    """The cap is measured in units, not failed turns: twenty one-unit
    failures spend it and the twenty-first gives nothing back — a cap in
    turns would have refunded twenty forecasts' worth."""

    # Arrange — the transport rate limit is not this rule's subject, and 21
    # turns inside one window would 429 before the cap could.
    monkeypatch.setattr(stream, "enforce_rate_limit", lambda *args: None)

    # Act — one failed turn at a time, twenty times, then the twenty-first.
    refunded_bodies: list[str] = []
    with patch(
        "api.stream._astream_answer", _turn_stream(None, error=NoSourcesError("none"))
    ):
        for _ in range(MAX_DAILY_REFUND_UNITS):
            refunded_turn = await client.post(
                "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
            )
            refunded_bodies.append(refunded_turn.text)
        capped = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    assert [_events(body)[-1]["status"] for body in refunded_bodies] == [
        422
    ] * MAX_DAILY_REFUND_UNITS
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, 1)] * MAX_DAILY_REFUND_UNITS
    assert _events(capped.text)[-1]["status"] == 422
    # Site units never come back: each of the 21 turns is charged to the site
    # by its own charge, and no refund touches it.
    assert quota.site_calls() == [("site", DAILY_RESEARCH_TURNS_ALL_USERS, 1)] * (
        MAX_DAILY_REFUND_UNITS + 1
    )


@pytest.mark.anyio
async def test_the_cap_is_per_user(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """The cap is one user's bookkeeping: the first user spends theirs and the
    second still gets a full day's refunds."""

    # Arrange
    other = _client_with_token(_mint_token(user_id=2))

    # Act
    with patch(
        "api.stream._astream_answer",
        _turn_stream("forecast", error=NoSourcesError("none")),
    ):
        at_the_cap = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
        capped = await other.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-2"}
        )

    # Assert
    assert _events(at_the_cap.text)[-1]["status"] == 422
    assert _events(capped.text)[-1]["status"] == 422
    assert quota.refunds() == [
        ("refund", 1, CHARGE_DAY, FORECAST_TURN_COST),
        ("refund", 2, CHARGE_DAY, FORECAST_TURN_COST),
    ]
    # Site units never come back: each turn charges the site ceiling itself,
    # and no refund touches it.
    assert (
        quota.site_calls()
        == [("site", DAILY_RESEARCH_TURNS_ALL_USERS, FORECAST_TURN_COST)] * 2
    )


@pytest.mark.anyio
async def test_the_cap_resets_on_the_next_day(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, quota: RecordingQuota
) -> None:
    """A new UTC day is a new cap: yesterday's refund bookkeeping is dropped,
    so the user who spent it getting one failed forecast back is whole again."""

    # Arrange — nothing refunded yet, and tomorrow's date at hand.
    tomorrow = CHARGE_DAY + timedelta(days=1)

    # Act — today's failed forecast spends the whole day's cap.
    with patch(
        "api.stream._astream_answer",
        _turn_stream("forecast", error=NoSourcesError("none")),
    ):
        before_midnight = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    assert _events(before_midnight.text)[-1]["status"] == 422
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, FORECAST_TURN_COST)]
    assert (1, CHARGE_DAY) in quota_module._refunded_units

    # Arrange — midnight UTC passes.
    monkeypatch.setattr(quota_module, "quota_day", lambda: tomorrow)

    # Act — the next day's first failure is refunded again.
    with patch(
        "api.stream._astream_answer",
        _turn_stream("forecast", error=NoSourcesError("none")),
    ):
        after_midnight = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    assert _events(after_midnight.text)[-1]["status"] == 422
    assert quota.refunds() == [
        ("refund", 1, CHARGE_DAY, FORECAST_TURN_COST),
        ("refund", 1, tomorrow, FORECAST_TURN_COST),
    ]
    assert (1, CHARGE_DAY) not in quota_module._refunded_units
    # Site units never come back: each turn charges the site ceiling itself,
    # and no refund touches it.
    assert (
        quota.site_calls()
        == [("site", DAILY_RESEARCH_TURNS_ALL_USERS, FORECAST_TURN_COST)] * 2
    )


DOCUMENT_CONTEXT = OrchestratorContext(filename="terms.txt")


@pytest.mark.anyio
async def test_the_stream_gives_the_graph_the_threads_document_context(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The graph only learns about the upload through the context the stream builds for the turn."""
    # Arrange
    seen: list[Any] = []

    async def context_for_thread(*args: Any, **kwargs: Any) -> OrchestratorContext:
        return DOCUMENT_CONTEXT

    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        seen.append(context)
        yield TokenFrame(content="answer")

    monkeypatch.setattr(stream, "build_orchestrator_context", context_for_thread)

    # Act
    with patch("api.stream._astream_answer", turn):
        await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    assert seen == [DOCUMENT_CONTEXT]


@pytest.mark.anyio
async def test_astream_passes_the_context_to_the_graph() -> None:
    """`_astream_answer` must hand the context to `graph.astream`, or every thread runs as research."""
    # Arrange
    received: dict[str, Any] = {}

    class _FakeGraph:
        async def astream(self, *args: Any, **kwargs: Any) -> Any:
            received.update(kwargs)
            return
            yield

    # Act
    [
        event
        async for event in stream._astream_answer(
            _FakeGraph(),
            build_initial_orchestrator_state("q"),
            "t-1",
            context=DOCUMENT_CONTEXT,
        )
    ]

    # Assert
    assert received["context"] is DOCUMENT_CONTEXT


@pytest.mark.anyio
async def test_a_failed_document_turn_gives_the_unit_back(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """A document turn that errors is refunded like any other failed turn."""

    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any = None
    ) -> AsyncIterator[stream.StreamEvent]:
        yield stream._Counted(destination="document")
        raise LLMInvocationError("down")
        yield TokenFrame(content="never")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    assert _events(response.text)[-1]["type"] == "error"
    assert quota.charged() == [("user", 1, CHARGE_DAY, DAILY_RESEARCH_TURNS, 1)]
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, 1)]
