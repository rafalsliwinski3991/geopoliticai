import asyncio
import importlib
import json
import os
from collections.abc import AsyncIterator
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, call

import httpx
import pytest
from langchain_core.messages import HumanMessage
from starlette.types import Message

from agents.expert import calculation
from agents.expert.consts.sources import EXPERT_SOURCES
from api import documents
from api.app import app
from evals.helpers.graph import load_sources, replay_sources
from loadtests.fakes import (
    ANSWER_TEXT,
    CHAT_ANSWER,
    FakeChatModel,
    InMemoryWebDb,
    LatencyProfile,
    build_article_html,
    fake_backend,
)
from loadtests.turns import (
    CHAT_QUERY,
    RESEARCH_QUERY,
    STREAM_PATH,
    THREADS_PATH,
    find_turn_error,
    mint_token,
    parse_frame,
)
from services.code_sandbox import CodeRun
from services.page_reader import _extract_page
from shared.errors import LLMInvocationError, SandboxUnavailableError

POOL = None
DAY = date(2026, 10, 27)
LIMIT = 2
USERS = 6
ROUNDS = 2


def test_the_supervisor_fake_routes_a_research_query_to_the_expert() -> None:
    """The research turn must reach `run_expert`, or the load never touches
    search, page extraction, or the quota charge."""
    # Arrange
    supervisor = FakeChatModel().bind_tools([])

    # Act
    reply = supervisor.invoke([HumanMessage(RESEARCH_QUERY)])

    # Assert
    assert [call["name"] for call in reply.tool_calls] == ["run_expert"]


def test_the_supervisor_fake_answers_small_talk_itself() -> None:
    """A query without the research keyword is a free chat turn."""
    # Arrange
    supervisor = FakeChatModel().bind_tools([])

    # Act
    reply = supervisor.invoke([HumanMessage("Hello there")])

    # Assert
    assert (reply.text, reply.tool_calls) == (CHAT_ANSWER, [])


@pytest.mark.anyio
async def test_a_streamed_routing_call_keeps_its_tool_call() -> None:
    """Under `stream_mode="messages"` LangChain streams the supervisor's
    `ainvoke`; a fake that streamed only text would lose the call, and every
    research turn would fail as an empty chat answer."""
    # Arrange
    supervisor = FakeChatModel().bind_tools([])
    chunks = [
        chunk async for chunk in supervisor.astream([HumanMessage(RESEARCH_QUERY)])
    ]

    # Act
    merged = sum(chunks[1:], chunks[0])

    # Assert
    assert [call["name"] for call in merged.tool_calls] == ["run_expert"]


@pytest.mark.anyio
async def test_the_fake_article_survives_extraction() -> None:
    """A page trafilatura cuts below the expert's minimum is dropped, and a turn
    with no page left fails with no sources."""
    # Arrange
    html = build_article_html("Ceasefire talks")

    # Act
    page = await _extract_page(html)

    # Assert
    assert page.text is not None
    assert len(page.text) >= EXPERT_SOURCES.min_source_chars


@pytest.mark.anyio
async def test_the_fake_quota_refuses_a_unit_past_the_limit() -> None:
    """Like the conditional upsert, the fake must refuse at the cap, or a load
    run would never show the 429s production gives."""
    # Arrange
    db = InMemoryWebDb()
    for _ in range(LIMIT):
        await db.increment_quota(POOL, user_id=1, day=DAY, limit=LIMIT)

    # Act
    refused = await db.increment_quota(POOL, user_id=1, day=DAY, limit=LIMIT)

    # Assert
    assert refused is None


@pytest.mark.anyio
async def test_a_fake_refund_never_goes_below_zero() -> None:
    """A refund larger than what was spent leaves the counter at zero, as the
    SQL's GREATEST does."""
    # Arrange
    db = InMemoryWebDb()
    await db.increment_quota(POOL, user_id=1, day=DAY, limit=LIMIT)

    # Act
    await db.refund_quota(POOL, user_id=1, day=DAY, cost=LIMIT)

    # Assert
    assert db.used[(1, DAY)] == 0


@pytest.mark.anyio
async def test_another_users_thread_is_not_claimed() -> None:
    """A thread belongs to its first claimer, so the endpoint's 403 path stays
    reachable under load."""
    # Arrange
    db = InMemoryWebDb()
    await db.claim_thread(POOL, thread_id="t", user_id=1, title="first")

    # Act
    claimed = await db.claim_thread(POOL, thread_id="t", user_id=2, title="second")

    # Assert
    assert claimed is False


@pytest.mark.anyio
@pytest.mark.parametrize("user_id", [1, 2], ids=["owner", "foreign user"])
async def test_only_the_owner_can_read_the_creation_time(user_id: int) -> None:
    """The fake preserves the same cutoff input and ownership rule as Postgres."""
    # Arrange
    created_at = datetime(2026, 12, 11, 12, tzinfo=UTC)
    db = InMemoryWebDb(owners={"t": (1, "First", created_at)})

    # Act
    found = await db.find_owned_thread_created_at(POOL, thread_id="t", user_id=user_id)

    # Assert
    assert found == (created_at if user_id == 1 else None)


def test_leaving_the_fake_backend_restores_the_real_graph() -> None:
    """The fakes patch module globals; a test or a run that leaked them would
    send every later caller to the fake models."""
    # Arrange
    real_graph = app.state.graph
    with fake_backend(LatencyProfile()):
        pass

    # Act
    restored = app.state.graph

    # Assert
    assert restored is real_graph


async def _send_turn(
    client: httpx.AsyncClient, token: str, thread_id: str, query: str
) -> str | None:
    async with client.stream(
        "POST",
        STREAM_PATH,
        json={"query": query, "thread_id": thread_id},
        headers={"Authorization": f"Bearer {token}"},
    ) as response:
        if response.status_code != 200:
            return f"http {response.status_code}"
        last: dict[str, object] = {}
        async for line in response.aiter_lines():
            frame = parse_frame(line)
            if frame is not None:
                last = frame
    return find_turn_error(last)


async def _send_get(client: httpx.AsyncClient, token: str, path: str) -> str | None:
    response = await client.get(path, headers={"Authorization": f"Bearer {token}"})
    return None if response.status_code == 200 else f"http {response.status_code}"


async def _run_user(client: httpx.AsyncClient, user_id: int) -> list[str | None]:
    """One load user's rounds, as the locustfile sends them; one error per request."""
    token = mint_token(user_id, os.environ["JWT_SIGNING_KEY"])
    thread_id = f"load-{user_id}"
    errors = []
    for _ in range(ROUNDS):
        errors.append(await _send_turn(client, token, thread_id, CHAT_QUERY))
        errors.append(await _send_turn(client, token, thread_id, RESEARCH_QUERY))
        errors.append(await _send_get(client, token, THREADS_PATH))
        errors.append(await _send_get(client, token, f"{THREADS_PATH}/{thread_id}"))
    return errors


def _asgi_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


@pytest.mark.anyio
async def test_every_request_of_concurrent_users_succeeds_on_the_fakes() -> None:
    """Concurrent users on separate threads must not see each other's state:
    every chat, research, list, and history request of every user succeeds."""
    # Arrange
    with fake_backend(LatencyProfile()):
        async with _asgi_client() as client:
            # Act
            per_user = await asyncio.gather(
                *(_run_user(client, user_id) for user_id in range(1, USERS + 1))
            )

    # Assert
    assert per_user == [[None] * ROUNDS * 4] * USERS


@pytest.mark.anyio
async def test_each_research_turn_charges_its_own_user_one_unit() -> None:
    """The fakes drive the real `quota.charge_turn`: each user pays one unit per
    research turn and nothing for chat, however the turns interleave."""
    # Arrange
    with fake_backend(LatencyProfile()) as db:
        async with _asgi_client() as client:
            # Act
            await asyncio.gather(
                *(_run_user(client, user_id) for user_id in range(1, USERS + 1))
            )

    # Assert
    assert sorted(db.used.values()) == [ROUNDS] * USERS
    assert sum(db.site_used.values()) == USERS * ROUNDS


@pytest.mark.anyio
@pytest.mark.parametrize(
    "outcome",
    [None, "error", "timeout", "unavailable", "decision-error"],
    ids=[
        "research",
        "corrected-calculation",
        "refund",
        "sandbox-unavailable",
        "decision-error",
    ],
)
async def test_research_reaches_asgi_send_before_the_model_finishes(
    monkeypatch: pytest.MonkeyPatch, outcome: str | None
) -> None:
    """Answer chunks arrive before completion without leaking intermediate payloads."""
    # Arrange
    answer_module = importlib.import_module("agents.expert.nodes.answer")
    release = asyncio.Event()
    waiting = asyncio.Event()
    frames: list[dict[str, object]] = []
    code = "print(core + related)"
    corrected = "print(3.5 + 1.5)"
    first = "The figure is "
    last = "21 [source](https://www.bbc.com/loadtest/0)."
    query = RESEARCH_QUERY
    replay: AbstractContextManager[None] = nullcontext()
    if outcome == "error":
        dataset = Path(__file__).parents[3] / "evals/datasets/expert_fixed.json"
        case = next(
            case["input"]
            for case in json.loads(dataset.read_text())["cases"]
            if case["name"] == "expert-summit-spending-disagreement"
        )
        recorded = load_sources(case["sources"])
        replay = replay_sources(recorded)
        query = f"Please research this in depth: {case['query']}"
        last = f"5% [communiqué]({recorded[0].url})."

    async def stream(system: str, prompt: str, **kwargs: object) -> AsyncIterator[str]:
        if outcome == "error":
            assert corrected in prompt and "5.0\\nPRIVATE_STDOUT" in prompt
            assert code not in prompt and "PRIVATE_STDERR" not in prompt
        yield first
        waiting.set()
        await release.wait()
        yield last

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        if message["type"] != "http.response.body" or not message.get("body"):
            return
        event = parse_frame(message["body"].decode().strip())
        assert event is not None
        frames.append(event)
        if event == {"type": "token", "content": first}:
            await waiting.wait()
            assert not release.is_set()
            release.set()

    async def receive() -> Message:
        if body:
            return {"type": "http.request", "body": body.pop()}
        await asyncio.Future()
        raise AssertionError("Unexpected receive")

    token = mint_token(1, os.environ["JWT_SIGNING_KEY"])
    body = [json.dumps({"query": query, "thread_id": "timed-expert"}).encode()]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "scheme": "http",
        "method": "POST",
        "path": STREAM_PATH,
        "query_string": b"",
        "headers": [
            (b"authorization", f"Bearer {token}".encode()),
            (b"content-type", b"application/json"),
        ],
    }
    execute = AsyncMock()
    if outcome is not None:
        execute.return_value = CodeRun(
            outcome, "PRIVATE_STDOUT", "PRIVATE_STDERR", 0, False, 1
        )
        decision = AsyncMock(return_value=calculation.CalculationDecision(code=code))
        if outcome == "error":
            execute.side_effect = [
                execute.return_value,
                CodeRun("ok", "5.0\nPRIVATE_STDOUT", "", 0, False, 1),
            ]
            decision.side_effect = [
                decision.return_value,
                calculation.CalculationRequest(code=corrected),
            ]
        elif outcome == "decision-error":
            decision.side_effect = LLMInvocationError("Decision failed")
        elif outcome == "unavailable":
            execute.side_effect = SandboxUnavailableError("Sandbox unavailable")
        monkeypatch.setattr(calculation, "ainvoke_structured_traced", decision)
    monkeypatch.setattr(calculation, "run_code", execute)
    monkeypatch.setattr(answer_module, "astream_text", stream)

    # Act
    with fake_backend(LatencyProfile()) as db, replay:
        async with asyncio.timeout(5):
            await app(scope, receive, send)

    # Assert
    assert sum(db.site_used.values()) == 1
    expected_error = {"timeout": 502, "decision-error": 502, "unavailable": 503}.get(
        outcome or ""
    )
    assert sum(db.used.values()) == (0 if expected_error is not None else 1)
    assert [frame["label"] for frame in frames if frame.get("node") == "expert"] == (
        ["Assessing sources..."]
        + (["Calculating..."] if outcome in {"error", "timeout", "unavailable"} else [])
    )
    tokens = [str(frame["content"]) for frame in frames if frame["type"] == "token"]
    if expected_error is not None:
        assert tokens == []
        assert frames[-1]["type"] == "error" and frames[-1]["status"] == expected_error
    else:
        assert release.is_set()
        assert tokens == [first, last, f"\n\n---\n{ANSWER_TEXT}"]
        assert frames[-1]["output"] == "".join(tokens)
    assert not any(private in str(frames) for private in ("PRIVATE_", code, corrected))
    if outcome is None:
        execute.assert_not_awaited()
    elif outcome == "error":
        assert execute.await_args_list == [call(code), call(corrected)]
        assert decision.await_count == 2
        assert "3.5 percent" in decision.await_args_list[0].args[1][0].text
    elif outcome == "decision-error":
        execute.assert_not_awaited()
        decision.assert_awaited_once()
    else:
        execute.assert_awaited_once_with(code)


@pytest.mark.anyio
async def test_document_page_citations_reach_http_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Page-range citations survive HTTP delivery while the document name stays private."""
    # Arrange
    retrieve = importlib.import_module("agents.document_handler.nodes.retrieve")
    answer = importlib.import_module("agents.document_handler.nodes.answer")
    embed = AsyncMock(return_value=[0.1])
    search = AsyncMock(
        return_value=[
            {
                "filename": "fees.pdf",
                "index": 1,
                "page_start": 7,
                "page_end": 8,
                "text": "The fee is 5%.",
            }
        ]
    )
    expected = "The fee is 5% [pp. 7–8]."

    async def stream(system: str, prompt: str, **kwargs: object) -> AsyncIterator[str]:
        assert "Cite as: [pp. 7–8]" in prompt
        assert "fees.pdf" not in prompt
        yield "The fee is 5% "
        yield "[pp. 7–8]."

    monkeypatch.setattr(retrieve, "embed_query", embed)
    monkeypatch.setattr(answer, "astream_text", stream)
    token = mint_token(1, os.environ["JWT_SIGNING_KEY"])

    # Act
    with fake_backend(LatencyProfile()) as db, monkeypatch.context() as patches:
        patches.setattr(
            documents, "read_document_name", AsyncMock(return_value="fees.pdf")
        )
        patches.setattr(documents, "_search_chunks", search)
        async with _asgi_client() as client:
            response = await client.post(
                STREAM_PATH,
                json={"query": "What is the fee?", "thread_id": "document-1"},
                headers={"Authorization": f"Bearer {token}"},
            )

    # Assert
    assert response.status_code == 200
    frames = [
        frame for line in response.text.splitlines() if (frame := parse_frame(line))
    ]
    assert [frame["content"] for frame in frames if frame["type"] == "token"] == [
        "The fee is 5% ",
        "[pp. 7–8].",
    ]
    assert frames[-1]["type"] == "result" and frames[-1]["output"] == expected
    assert sum(db.used.values()) == 1
    search.assert_awaited_once()


@pytest.mark.anyio
async def test_a_thread_read_on_the_fakes_has_no_document() -> None:
    """The fake backend has no chunk table; the thread read must not reach the real pool."""
    # Arrange
    token = mint_token(1, os.environ["JWT_SIGNING_KEY"])
    headers = {"Authorization": f"Bearer {token}"}

    # Act
    with fake_backend(LatencyProfile()) as db:
        await db.claim_thread(POOL, thread_id="load-1", user_id=1, title="first")
        async with _asgi_client() as client:
            response = await client.get(f"{THREADS_PATH}/load-1", headers=headers)

    # Assert
    assert response.json()["document"] is None
