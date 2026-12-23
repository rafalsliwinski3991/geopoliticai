"""`/api/run_pipeline/stream`: the request model, the stream helpers and the endpoint."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, AsyncGenerator

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage
from psycopg import AsyncConnection
from psycopg.rows import DictRow
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field, ValidationError, field_validator

from agents.orchestrator import (
    OrchestratorContext,
    build_initial_orchestrator_state,
    build_runtime_config,
)
from api.auth import Identity, require_identity
from api.quota import Charge, charge_turn, refund_turn
from api.rate_limit import enforce_rate_limit
from db.web.sql import (
    MAX_THREAD_ID_LENGTH,
    THREAD_ID_PATTERN,
    claim_thread,
    find_owned_thread_created_at,
    title_from,
)
from shared.config import MAX_ANSWER_CHARS, bind_log_context
from shared.errors import PipelineError, QuotaExceededError, ResearchLimitError
from shared.frames import (
    NODE_EVENT,
    ErrorFrame,
    ProgressFrame,
    ResetFrame,
    ResultFrame,
    TokenFrame,
    encode_frame,
)
from shared.text import squash_whitespace
from shared.tracing import bind_trace_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

MAX_QUERY_LENGTH = 2_000
# The two frames the delivery layer owns, because both are facts about
# delivery rather than about a node: this one fires before the graph is
# touched at all (so it survives a failure inside `_turn_input`), and
# ANSWER_PROGRESS fires when the first character is about to reach the
# browser. Every *node*-scoped label now lives with its node, in that agent's
# `consts/progress.py`, and arrives here as a forwarded custom event.
THINKING_PROGRESS = ProgressFrame(node="orchestrator", label="Thinking...")
ANSWER_PROGRESS = ProgressFrame(node="answer", label="Writing the answer...")

# The orchestrator writes every answer, in the `model` node of its agent. The
# specialists' own models are tagged `TAG_NOSTREAM` and run below the root.
ANSWER_NODES = frozenset({"model"})

# One whole turn's limit, under the browser's 20 minutes (`STREAM_TIMEOUT_MS` in
# `sse.ts`): past that the server would see a disconnect, which refunds nothing.
TURN_SECONDS = 19 * 60.0
TURN_LIMIT_MESSAGE = "This answer took too long and was stopped. Please try again."


@dataclass(frozen=True)
class _Discarded:
    """The text streamed so far preceded a tool call, so it is not the answer."""


StreamEvent = ProgressFrame | TokenFrame | _Discarded


class RunPipelineRequest(BaseModel):
    """Request payload for one conversation turn."""

    query: str = Field(
        ..., max_length=MAX_QUERY_LENGTH, description="A new conversation turn"
    )
    thread_id: str = Field(
        ...,
        min_length=1,
        max_length=MAX_THREAD_ID_LENGTH,
        pattern=THREAD_ID_PATTERN,
        description="Conversation thread this turn belongs to",
    )

    @field_validator("query")
    @classmethod
    def _normalize(cls, value: str) -> str:
        cleaned = squash_whitespace(value)
        if not cleaned:
            raise ValueError("Must not be empty.")
        return cleaned


async def _astream_answer(
    graph: Any,
    graph_input: Any,
    thread_id: str,
    context: OrchestratorContext | None = None,
) -> AsyncGenerator[StreamEvent, None]:
    """Run the orchestrator graph, yielding typed stream events.

    Two stream modes, filtered differently on purpose:

    * `custom` carries progress. **The namespace filter must NOT be applied
      here**: an event emitted inside a subgraph arrives under the child's
      namespace.
    * `messages` carries the orchestrator's text, from the root only.

    The `custom` branch must be dispatched **before** the `messages` unpacking
    below: a custom event is a frame model or a dict that `NODE_EVENT` accepts,
    and `message, metadata = data` would raise on the first one.
    """
    config = build_runtime_config(thread_id=thread_id)
    streamed: set[str | None] = set()
    calling_tools: set[str | None] = set()
    async for namespace, mode, data in graph.astream(
        graph_input,
        config=config,
        context=context,
        stream_mode=["custom", "messages"],
        subgraphs=True,
    ):
        if mode == "custom":
            try:
                event = NODE_EVENT.validate_python(data)
            except ValidationError:
                # Not a frame a node writes: a custom event this layer does not
                # know, or a malformed fake. Dropped here, so `_generate` never
                # sees it.
                continue
            yield event
            continue
        message, metadata = data
        if (
            namespace
            or metadata.get("langgraph_node") not in ANSWER_NODES
            or not isinstance(message, AIMessage)
        ):
            continue
        if message.tool_calls or getattr(message, "tool_call_chunks", None):
            # A model may write before it calls a tool. That text was already
            # sent, so it is taken back.
            if message.id not in calling_tools:
                calling_tools.add(message.id)
                if message.id in streamed:
                    yield _Discarded()
            continue
        if message.id in calling_tools:
            continue
        # A completed message after its own chunks would repeat the answer.
        if message.__class__ is AIMessage and message.id in streamed:
            continue
        if text := message.text:
            streamed.add(message.id)
            yield TokenFrame(content=text)


async def _limit_turn(
    events: AsyncIterator[StreamEvent],
) -> AsyncGenerator[StreamEvent, None]:
    """Pass `events` on, and fail the turn once `TURN_SECONDS` have passed.

    Each wait gets the time that is left. One timeout around the whole loop
    would span its `yield`s and could cancel the reader instead.
    """
    deadline = asyncio.get_running_loop().time() + TURN_SECONDS
    while True:
        limit = asyncio.timeout_at(deadline)
        try:
            async with limit:
                event = await anext(events)
        except StopAsyncIteration:
            return
        except TimeoutError as exc:
            if not limit.expired():
                raise
            raise ResearchLimitError(TURN_LIMIT_MESSAGE) from exc
        yield event


@router.post("/run_pipeline/stream")
async def run_pipeline_stream_endpoint(
    payload: RunPipelineRequest,
    request: Request,
    identity: Identity = Depends(require_identity),
) -> StreamingResponse:
    """Run the pipeline and stream progress and answer frames over SSE."""
    bind_log_context(thread_id=payload.thread_id, user_id=identity.user_id)
    bind_trace_user(identity.user_id)
    enforce_rate_limit(request, identity)
    # No checkpoint read happens here: see `_turn_input`.
    pool: AsyncConnectionPool[AsyncConnection[DictRow]] = request.app.state.pool
    graph = request.app.state.graph
    # No pre-routing quota check here: before the orchestrator runs, the endpoint
    # cannot tell a chargeable research turn from a free chat turn, and a door
    # check that guesses would 429 turns that cost nothing.
    # `charge`, called by a tool before it spends anything, is the sole
    # authority, refusing a research turn as a mid-stream 429 error frame.
    thread_id, user_id = payload.thread_id, identity.user_id
    cutoff = getattr(request.app.state, "thread_write_cutoff", None)
    if not await claim_thread(
        pool, thread_id=thread_id, user_id=user_id, title=title_from(payload.query)
    ):
        raise HTTPException(status_code=403, detail="That conversation is not yours.")
    if cutoff is not None:
        created_at = await find_owned_thread_created_at(
            pool, thread_id=thread_id, user_id=user_id
        )
        if created_at is None:
            raise HTTPException(
                status_code=403, detail="That conversation is not yours."
            )
        if created_at < cutoff:
            raise HTTPException(
                status_code=410,
                detail="This conversation is read-only. Start a new conversation to continue.",
            )

    async def _generate() -> AsyncGenerator[str, None]:
        parts: list[str] = []
        consumed = 0
        clipped = False
        # What this turn took from the user's own counter, one entry per paid
        # step. Every error frame below refunds them (brainstorm 2026Oct16
        # Q1); a disconnect does not.
        charges: list[Charge] = []

        async def charge(destination: str) -> None:
            charges.append(
                await charge_turn(pool, user_id=user_id, destination=destination)
            )

        async def refund() -> None:
            # The larger first: the daily refund cap is one forecast, which a
            # single unit refunded before it would push past.
            for taken in sorted(charges, key=lambda c: c.cost, reverse=True):
                await refund_turn(pool, user_id=user_id, charge=taken)

        try:
            yield encode_frame(THINKING_PROGRESS)
            async for event in _limit_turn(
                _astream_answer(
                    graph,
                    build_initial_orchestrator_state(payload.query),
                    payload.thread_id,
                    OrchestratorContext(charge=charge),
                )
            ):
                match event:
                    case ProgressFrame():
                        # Forwarded as the node wrote it: a literal from an
                        # agent's `consts/progress.py` (§1).
                        yield encode_frame(event)
                    case _Discarded():
                        parts.clear()
                        consumed, clipped = 0, False
                        yield encode_frame(ResetFrame())
                    case TokenFrame(content=text):
                        if not parts:
                            yield encode_frame(ANSWER_PROGRESS)
                        remaining = MAX_ANSWER_CHARS - consumed
                        if remaining <= 0:
                            # Upstream is still drained (this is `continue`, not `break`)
                            # so checkpoint writes finish — the pre-existing behaviour.
                            clipped = True
                            continue
                        chunk = text[:remaining]
                        if len(chunk) < len(text):
                            clipped = True
                        parts.append(chunk)
                        consumed += len(chunk)
                        yield encode_frame(TokenFrame(content=chunk))
            output = "".join(parts).strip()
            if not output:
                await refund()
                yield encode_frame(
                    ErrorFrame(
                        status=502, message="The model returned an empty answer."
                    )
                )
                return
            yield encode_frame(ResultFrame(output=output, truncated=clipped))
        except QuotaExceededError as exc:
            # A refused step: no warning log (it is not a failure of the
            # pipeline). An earlier step of the same turn may have been paid.
            await refund()
            yield encode_frame(ErrorFrame(status=exc.status, message=str(exc)))
        except PipelineError as exc:
            logger.warning("Streaming pipeline failed: %s", exc)
            await refund()
            yield encode_frame(ErrorFrame(status=exc.status, message=str(exc)))
        except Exception:
            logger.exception("Streaming pipeline failed unexpectedly.")
            await refund()
            yield encode_frame(
                ErrorFrame(
                    status=500,
                    message="An unexpected error occurred. Please try again.",
                )
            )

    return StreamingResponse(
        _generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
