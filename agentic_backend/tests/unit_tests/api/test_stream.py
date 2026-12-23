import asyncio
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, AsyncIterator, NoReturn
from unittest.mock import patch

import httpx
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.messages.tool import tool_call_chunk
from psycopg.errors import OperationalError

from agents.orchestrator import OrchestratorContext, build_initial_orchestrator_state
from agents.orchestrator.consts.progress import EXPERT_PROGRESS
from api import quota as quota_module
from api import rate_limit, stream
from api.app import app
from shared import config
from shared.config import (
    DAILY_RESEARCH_TURNS,
    DAILY_RESEARCH_TURNS_ALL_USERS,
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
from shared.frames import ProgressFrame, TokenFrame
from unit_tests.api.conftest import (
    CHARGE_DAY,
    RecordingQuota,
    _client_with_token,
    _events,
    _mint_token,
    _progress_labels,
    _turn_stream,
)

SSE_CLIENT = Path(__file__).parents[4] / "frontend" / "chat" / "src" / "lib" / "sse.ts"


@pytest.mark.anyio
async def test_unknown_legacy_field_is_ignored(client: httpx.AsyncClient) -> None:
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
    assert events[-1]["output"] == "Hello world."
    assert events[-1]["truncated"] is False


@pytest.mark.anyio
async def test_forwarded_progress_reaches_the_browser_verbatim(
    client: httpx.AsyncClient,
) -> None:
    """A tool's progress frame must arrive key for key, with nothing re-wrapped
    by `_generate`."""

    # Arrange
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        yield EXPERT_PROGRESS

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )
    # Assert
    events = _events(response.text)
    assert _progress_labels(events) == [
        "Thinking...",
        "Analysing the sources...",
    ]
    assert events[1] == {
        "type": "progress",
        "node": "expert",
        "label": "Analysing the sources...",
    }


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
                (),
                "messages",
                (AIMessage("Answer."), {"langgraph_node": "model"}),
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
async def test_a_stream_of_exactly_max_answer_chars_is_not_truncated(
    client: httpx.AsyncClient,
) -> None:
    """Nothing was dropped, so nothing may be labelled partial — a `>=`
    comparison would write `report-<date>-partial.md` for a complete report."""

    # Arrange
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
    assert not hasattr(stream, "EXPERT_PROGRESS")


@pytest.mark.anyio
async def test_astream_answer_forwards_an_unstreamed_answer_as_a_token() -> None:
    """A model that returns its answer whole, with no chunks first, must still
    reach the browser."""
    # Arrange
    expected = "Good morning! I am PoliticalAgent."

    class _FakeUnstreamedGraph:
        async def astream(self, *args: Any, **kwargs: Any) -> Any:
            yield (
                (),
                "messages",
                (AIMessage(content=expected), {"langgraph_node": "model"}),
            )

    state = build_initial_orchestrator_state("Hello!")

    # Act
    events = [
        event
        async for event in stream._astream_answer(_FakeUnstreamedGraph(), state, "t-1")
    ]

    # Assert
    assert events == [TokenFrame(content=expected)]


@pytest.mark.anyio
async def test_astream_answer_does_not_repeat_a_streamed_orchestrator_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chunks then the completed message from `orchestrator` must reach the browser once."""
    # Arrange

    metadata = {"langgraph_node": "model"}

    class _FakeStreamingGraph:
        async def astream(self, *args: Any, **kwargs: Any) -> Any:
            for message in (
                AIMessageChunk(content="Good ", id="a"),
                AIMessageChunk(content="morning.", id="a"),
                AIMessage(content="Good morning.", id="a"),
            ):
                yield ((), "messages", (message, metadata))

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
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        await context.charge("geopolitical")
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        await context.charge("geopolitical")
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
async def test_a_turn_that_fails_after_routing_still_increments_once(
    client: httpx.AsyncClient, quota: RecordingQuota
) -> None:
    """The charge happened once when routing counted the turn, and the error
    frame gives its unit back to the charge day: a failed turn must not eat
    the user's units."""

    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        await context.charge("geopolitical")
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        await context.charge("geopolitical")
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        await context.charge("geopolitical")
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        await context.charge("geopolitical")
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        await context.charge("geopolitical")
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        await context.charge("geopolitical")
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
async def test_stream_endpoint_binds_the_trace_user(client: httpx.AsyncClient) -> None:
    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any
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
        graph: Any, graph_input: Any, thread_id: str, context: Any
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


@pytest.mark.anyio
async def test_text_streamed_before_a_tool_call_is_taken_back(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A streaming model may write first and call a tool after; the browser has
    that text already, so it is told to drop it."""
    # Arrange
    metadata = {"langgraph_node": "model"}
    tool_call = tool_call_chunk(name="expert", args="{}", id="c", index=0)

    class _AnnouncingGraph:
        async def astream(self, *args: Any, **kwargs: Any) -> Any:
            for message in (
                AIMessageChunk(content="Let me look. ", id="a"),
                AIMessageChunk(content="", tool_call_chunks=[tool_call], id="a"),
                AIMessageChunk(content="More.", id="a"),
                AIMessageChunk(content="The answer.", id="b"),
            ):
                yield ((), "messages", (message, metadata))

    monkeypatch.setattr(app.state, "graph", _AnnouncingGraph())

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
    )

    # Assert
    events = _events(response.text)
    assert [e.get("content", e["type"]) for e in events[1:]] == [
        "progress",
        "Let me look. ",
        "reset",
        "progress",
        "The answer.",
        "result",
    ]
    assert events[-1]["output"] == "The answer."


@pytest.mark.anyio
async def test_text_taken_back_does_not_count_against_the_answers_cap(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Counted, a long announcement would leave the real answer cut short."""
    # Arrange
    metadata = {"langgraph_node": "model"}
    tool_call = tool_call_chunk(name="expert", args="{}", id="c", index=0)
    announcement = "x" * (config.MAX_ANSWER_CHARS - 1)

    class _TalkativeGraph:
        async def astream(self, *args: Any, **kwargs: Any) -> Any:
            for message in (
                AIMessageChunk(content=announcement, id="a"),
                AIMessageChunk(content="", tool_call_chunks=[tool_call], id="a"),
                AIMessageChunk(content="The answer.", id="b"),
            ):
                yield ((), "messages", (message, metadata))

    monkeypatch.setattr(app.state, "graph", _TalkativeGraph())

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
    )

    # Assert
    assert _events(response.text)[-1] == {
        "type": "result",
        "output": "The answer.",
        "truncated": False,
    }


@pytest.mark.anyio
async def test_a_specialists_text_below_the_root_is_not_the_answer() -> None:
    """A tool's own agent also has a `model` node."""

    # Arrange
    class _NestedGraph:
        async def astream(self, *args: Any, **kwargs: Any) -> Any:
            yield (
                ("tools:1",),
                "messages",
                (AIMessage(content="Draft."), {"langgraph_node": "model"}),
            )

    state = build_initial_orchestrator_state("q")

    # Act
    events = [
        event async for event in stream._astream_answer(_NestedGraph(), state, "t-1")
    ]

    # Assert
    assert events == []


async def _wait_forever() -> AsyncIterator[stream.StreamEvent]:
    """A turn stuck on a provider that never answers."""
    await asyncio.Event().wait()
    yield TokenFrame(content="unreachable")


async def _report_forever() -> AsyncIterator[stream.StreamEvent]:
    """A turn that keeps reporting progress and never finishes."""
    while True:
        await asyncio.sleep(0)
        yield ProgressFrame(node="n", label="Still working...")


@pytest.mark.anyio
@pytest.mark.parametrize(
    "endless", [_wait_forever, _report_forever], ids=["silent", "still reporting"]
)
async def test_a_turn_past_its_time_limit_ends_in_an_error_and_the_refund(
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    quota: RecordingQuota,
    endless: Callable[[], AsyncIterator[stream.StreamEvent]],
) -> None:
    """If the browser gives up first, the server sees a disconnect, which
    refunds nothing: the user would pay for an answer they never got."""

    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: OrchestratorContext
    ) -> AsyncIterator[stream.StreamEvent]:
        assert context.charge is not None
        await context.charge("forecast")
        async for event in endless():
            yield event

    monkeypatch.setattr(stream, "TURN_SECONDS", 0.05)

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    assert _events(response.text)[-1] == {
        "type": "error",
        "status": ResearchLimitError.status,
        "message": "This answer took too long and was stopped. Please try again.",
    }
    assert quota.refunds() == [("refund", 1, CHARGE_DAY, FORECAST_TURN_COST)]


@pytest.mark.anyio
async def test_a_timeout_inside_the_turn_is_not_reported_as_the_turns_limit(
    client: httpx.AsyncClient,
) -> None:
    """A dependency's own timeout is a failure to look into, not a slow answer."""

    # Arrange
    async def turn(
        graph: Any, graph_input: Any, thread_id: str, context: Any
    ) -> AsyncIterator[stream.StreamEvent]:
        raise TimeoutError
        yield TokenFrame(content="unreachable")

    # Act
    with patch("api.stream._astream_answer", turn):
        response = await client.post(
            "/api/run_pipeline/stream", json={"query": "x", "thread_id": "t-1"}
        )

    # Assert
    assert _events(response.text)[-1]["status"] == 500


def test_the_server_ends_a_turn_before_the_browser_gives_up() -> None:
    """The two limits live in two languages, and only this order refunds a slow turn."""
    # Arrange
    source = SSE_CLIENT.read_text(encoding="utf-8")
    limit = re.search(r"STREAM_TIMEOUT_MS = (\d+) \* 60 \* 1000;", source)
    assert limit is not None

    # Act
    browser_seconds = int(limit.group(1)) * 60

    # Assert
    assert stream.TURN_SECONDS < browser_seconds
