"""The turn cutoff against migrated Postgres and real saved graph state."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from importlib import import_module
from uuid import uuid4

import httpx
import jwt
import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agents.orchestrator.graph import build_runtime_config
from agents.reporter.state import OutlineDraft, ResumeIntent
from api import app as app_module
from api import documents, rate_limit, stream
from db.web.sql import claim_thread, find_owned_thread_created_at
from models import OutlinePause

pytestmark = pytest.mark.anyio

CUTOFF = datetime(2000, 1, 1, tzinfo=UTC)
OLD_CREATED_AT = datetime(1999, 12, 31, tzinfo=UTC)
SIGNING_KEY = "integration-only-thread-cutoff-signing-key"
OLD_QUESTION = "What did the forecaster say?"
OLD_ANSWER = "The outlook changed. [Video](https://www.youtube.com/watch?v=example)"
OLD_FOOTER = "\n\n---\n**What next?**\n- Deep research (10 research turns)"
REPORT = "The approved report."


@pytest.fixture
async def account(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[httpx.AsyncClient, int, str]]:
    monkeypatch.setenv("JWT_SIGNING_KEY", SIGNING_KEY)
    monkeypatch.setenv("THREAD_WRITE_CUTOFF", CUTOFF.isoformat())
    monkeypatch.setattr(app_module, "init_environment", lambda: None)
    monkeypatch.setattr(app_module, "init_tracing", lambda: None)
    monkeypatch.setattr(app_module, "require_env", lambda: None)
    rate_limit._rate_limit_store.clear()
    rate_limit._upload_store.clear()

    app = app_module.app
    async with app_module.lifespan(app):
        pool = app.state.pool
        prefix = f"cutoff-{uuid4().hex}"
        async with pool.connection() as conn:
            row = await (
                await conn.execute(
                    """
                    INSERT INTO users_user (
                        password, is_superuser, is_staff, is_active, date_joined,
                        email, first_name, last_name
                    )
                    VALUES ('test', FALSE, FALSE, TRUE, NOW(), %s, '', '')
                    RETURNING id
                    """,
                    (f"{prefix}@example.com",),
                )
            ).fetchone()
        assert row is not None
        user_id: int = row["id"]
        token = jwt.encode(
            {
                "user_id": str(user_id),
                "token_type": "access",
                "exp": datetime.now(UTC) + timedelta(minutes=5),
            },
            SIGNING_KEY,
            algorithm="HS256",
        )
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
                headers={"Authorization": f"Bearer {token}"},
            ) as client:
                yield client, user_id, prefix
        finally:
            async with pool.connection() as conn:
                rows = await (
                    await conn.execute(
                        "SELECT id FROM chat_threads WHERE user_id = %s", (user_id,)
                    )
                ).fetchall()
                for thread in rows:
                    await app.state.graph.checkpointer.adelete_thread(thread["id"])
                for statement in (
                    "DELETE FROM agentic.document_chunks WHERE user_id = %s",
                    "DELETE FROM chat_threads WHERE user_id = %s",
                    "DELETE FROM quota WHERE user_id = %s",
                    "DELETE FROM users_user WHERE id = %s",
                ):
                    await conn.execute(statement, (user_id,))


async def archive_thread(thread_id: str) -> None:
    async with app_module.app.state.pool.connection() as conn:
        await conn.execute(
            "UPDATE chat_threads SET created_at = %s WHERE id = %s",
            (OLD_CREATED_AT, thread_id),
        )


async def seed_history(user_id: int, thread_id: str) -> None:
    app = app_module.app
    assert await claim_thread(
        app.state.pool, thread_id=thread_id, user_id=user_id, title=OLD_QUESTION
    )
    await app.state.graph.aupdate_state(
        build_runtime_config(thread_id=thread_id),
        {
            "messages": [
                HumanMessage(OLD_QUESTION),
                ToolMessage(
                    content="Forecast completed.",
                    artifact={"text": OLD_ANSWER},
                    name="run_deep_forecaster",
                    tool_call_id="historical-forecast",
                ),
                AIMessage(OLD_FOOTER),
            ]
        },
        as_node="supervisor",
    )


@pytest.fixture
def report_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    supervisor = import_module("agents.orchestrator.nodes.supervisor")
    outline = import_module("agents.reporter.nodes.outline")

    async def draft(*args: object, **kwargs: object) -> OutlineDraft:
        return OutlineDraft(sections=["Outlook"], notice="")

    async def approve(text: str, pause: OutlinePause) -> ResumeIntent:
        return ResumeIntent(action="approve", instruction="")

    class ReportRouter(FakeListChatModel):
        def bind_tools(self, *args: object, **kwargs: object) -> "ReportRouter":
            return self

        async def ainvoke(self, *args: object, **kwargs: object) -> AIMessage:
            return AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "run_reporter",
                        "args": {"topic": "Outlook"},
                        "id": "call-report",
                    }
                ],
            )

    monkeypatch.setattr(
        supervisor, "_build_supervisor_client", lambda: ReportRouter(responses=[""])
    )
    monkeypatch.setattr(outline, "ainvoke_structured", draft)
    monkeypatch.setattr(stream, "classify_resume_intent", approve)
    monkeypatch.setattr(
        "services.llm._build_client",
        lambda settings: FakeListChatModel(responses=[REPORT]),
    )


async def start_report(client: httpx.AsyncClient, thread_id: str) -> None:
    response = await client.post(
        "/api/run_pipeline/stream",
        json={"thread_id": thread_id, "query": "Write a report."},
    )
    assert response.status_code == 200
    pauses = [
        frame
        for line in response.text.splitlines()
        if line.startswith("data: ")
        and (frame := json.loads(line.removeprefix("data: ")))["type"] == "pause"
    ]
    assert [frame["outline"] for frame in pauses] == [["Outlook"]]


async def test_only_the_owner_can_read_the_creation_time(
    account: tuple[httpx.AsyncClient, int, str],
) -> None:
    """The migrated column supplies an aware timestamp without exposing it to others."""
    # Arrange
    _, user_id, thread_id = account
    pool = app_module.app.state.pool
    assert await claim_thread(pool, thread_id=thread_id, user_id=user_id, title="New")

    # Act
    own = await find_owned_thread_created_at(pool, thread_id=thread_id, user_id=user_id)
    foreign = await find_owned_thread_created_at(
        pool, thread_id=thread_id, user_id=user_id + 1
    )

    # Assert
    assert own is not None and own.utcoffset() is not None and own >= CUTOFF
    assert foreign is None


async def test_old_history_is_returned_as_saved(
    account: tuple[httpx.AsyncClient, int, str],
) -> None:
    """Rejecting an old turn leaves its old menu and source links readable as written."""
    # Arrange
    client, user_id, thread_id = account
    await seed_history(user_id, thread_id)
    await archive_thread(thread_id)

    # Act
    denied = await client.post(
        "/api/run_pipeline/stream", json={"thread_id": thread_id, "query": "Continue."}
    )

    # Assert
    assert denied.status_code == 410
    history = await client.get(f"/api/threads/{thread_id}")
    assert history.json()["messages"] == [
        {"role": "user", "text": OLD_QUESTION},
        {"role": "assistant", "text": OLD_ANSWER + OLD_FOOTER},
    ]


async def test_an_old_paused_report_cannot_resume(
    account: tuple[httpx.AsyncClient, int, str], report_provider: None
) -> None:
    """An old approval leaves the saved checkpoint and pending interrupt unchanged."""
    # Arrange
    client, user_id, thread_id = account
    await seed_history(user_id, thread_id)
    await start_report(client, thread_id)
    await archive_thread(thread_id)
    graph = app_module.app.state.graph
    config = build_runtime_config(thread_id=thread_id)
    before = await graph.aget_state(config)

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"thread_id": thread_id, "resume": "Approve"}
    )

    # Assert
    assert response.status_code == 410
    assert await graph.aget_state(config) == before


async def test_a_new_report_can_pause_and_resume(
    account: tuple[httpx.AsyncClient, int, str], report_provider: None
) -> None:
    """The cutoff leaves a new report's normal saved approval path writable."""
    # Arrange
    client, user_id, thread_id = account
    await seed_history(user_id, thread_id)
    await start_report(client, thread_id)

    # Act
    response = await client.post(
        "/api/run_pipeline/stream", json={"thread_id": thread_id, "resume": "Approve"}
    )

    # Assert
    assert response.status_code == 200
    assert {
        "type": "result",
        "output": REPORT,
        "kind": "report",
        "truncated": False,
    } in [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


async def test_old_thread_document_actions_still_work(
    account: tuple[httpx.AsyncClient, int, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn gate does not prevent managing documents on an archived thread."""
    # Arrange
    client, user_id, thread_id = account
    await seed_history(user_id, thread_id)
    await archive_thread(thread_id)
    path = f"/api/threads/{thread_id}/document"

    async def embed(texts: list[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * 1535 for _ in texts]

    monkeypatch.setattr(documents, "embed_texts", embed)

    # Act
    upload = await client.post(path, params={"filename": "notes.txt"}, content=b"Notes")
    removal = await client.delete(path)

    # Assert
    assert upload.json() == {"filename": "notes.txt", "chunks": 1}
    assert removal.status_code == 204
    assert (await client.get(f"/api/threads/{thread_id}")).json()["document"] is None
