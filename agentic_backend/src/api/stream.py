"""`/api/run_pipeline/stream`: the request model, the stream helpers and the endpoint."""

from __future__ import annotations

import logging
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
    build_initial_orchestrator_state,
    build_runtime_config,
)
from agents.orchestrator.state import OrchestratorContext
from api.auth import Identity, require_identity
from api.documents import build_orchestrator_context
from api.quota import Charge, charge_turn, refund_turn
from api.rate_limit import enforce_rate_limit
from db.web.sql import (
    MAX_THREAD_ID_LENGTH,
    THREAD_ID_PATTERN,
    claim_thread,
    find_owned_thread_created_at,
    title_from,
)
from shared.config import FOOTER_PREFIX, MAX_ANSWER_CHARS, bind_log_context
from shared.errors import PipelineError, QuotaExceededError
from shared.frames import (
    NODE_EVENT,
    ErrorFrame,
    NoticeEvent,
    ProgressFrame,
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
THINKING_PROGRESS = ProgressFrame(node="supervisor", label="Thinking...")
ANSWER_PROGRESS = ProgressFrame(node="answer", label="Writing the answer...")

# `supervisor` answers a chat turn: it returns the answer whole as one
# `AIMessage`. Its other `AIMessage`, the footer after a tool, already reached
# the browser as a notice and is skipped by its `FOOTER_PREFIX`.
#
# `"tools"` must NEVER be added to this set, and neither may any node of a
# specialist: the forecaster delivers its text as a `notice` from inside its
# tool, so adding its node would print it twice. No forecaster node may be
# named `supervisor` for the same reason.
ANSWER_NODES = frozenset({"supervisor"})

# `other` — a chat answer from the supervisor — is absent on purpose (Q5b):
# chat turns stay free.
RESEARCH_DESTINATIONS = frozenset({"geopolitical", "forecast", "document"})


@dataclass(frozen=True)
class _Counted:
    """The supervisor routed the turn to a research branch."""

    destination: str | None


StreamEvent = ProgressFrame | NoticeEvent | TokenFrame | _Counted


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

    Three stream modes, three jobs — and they are filtered differently on
    purpose:

    * `custom` carries whatever a node chose to tell the browser. **The
      namespace filter must NOT be applied here**: an event emitted inside a
      subgraph arrives under the child's namespace.
    * `updates` carries the supervisor's routing decision, from the root only.
    * `messages` carries the supervisor's chat answer; expert and document
      tokens come through `custom`.

    The `custom` branch must be dispatched **before** the `messages` unpacking
    below: a custom event is a frame model or a dict that `NODE_EVENT` accepts,
    and `message, metadata = data` would raise on the first one.
    """
    config = build_runtime_config(thread_id=thread_id)
    streamed_nodes: set[str] = set()
    counted = False
    async for namespace, mode, data in graph.astream(
        graph_input,
        config=config,
        context=context,
        stream_mode=["custom", "updates", "messages"],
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
            # A branch that delivers the turn's answer whole instead of
            # streaming it: the deep forecaster's finished answer and the
            # supervisor's footer. It goes out as a token, not as a frame of its own, because
            # it *is* the answer: it has to reach `parts`, the `MAX_ANSWER_CHARS`
            # accounting and `result.output` like any other.
            if isinstance(event, NoticeEvent) and not event.text:
                continue
            yield event
            continue
        if mode == "updates":
            if namespace or not isinstance(data, dict):
                continue
            decision = data.get("supervisor")
            if not counted and isinstance(decision, dict):
                destination = decision.get("destination")
                if destination in RESEARCH_DESTINATIONS:
                    counted = True
                    yield _Counted(destination=destination)
            continue
        message, metadata = data
        node = metadata.get("langgraph_node")
        if node not in ANSWER_NODES:
            continue
        if not isinstance(message, AIMessage):
            continue
        # A node that streams chunks also returns the completed message, which
        # would repeat the answer. The supervisor's completed footer already
        # arrived as a notice event; its completed chat answer is the only
        # copy, so it is forwarded as tokens.
        if message.__class__ is AIMessage and (
            node in streamed_nodes
            or (node == "supervisor" and message.text.startswith(FOOTER_PREFIX))
        ):
            continue
        text = message.text
        if text:
            streamed_nodes.add(node)
            yield TokenFrame(content=text)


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
    # No pre-routing quota check here: before the supervisor runs, the endpoint
    # cannot tell a chargeable research turn from a free chat turn, and a door
    # check that guesses would 429 turns that cost nothing.
    # `increment_quota` in the counted branch below is the sole authority,
    # refusing a research turn as a mid-stream 429 error frame.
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
        # What this turn took from the user's own counter, and from which quota
        # day; None until `charge_turn` succeeds. Every error frame below refunds
        # it (brainstorm 2026Oct16 Q1); a disconnect does not.
        charge: Charge | None = None

        async def refund() -> None:
            if charge is not None:
                await refund_turn(pool, user_id=identity.user_id, charge=charge)

        try:
            yield encode_frame(THINKING_PROGRESS)
            context = await build_orchestrator_context(
                pool, thread_id=payload.thread_id, user_id=identity.user_id
            )
            async for event in _astream_answer(
                graph,
                build_initial_orchestrator_state(payload.query),
                payload.thread_id,
                context=context,
            ):
                match event:
                    case ProgressFrame():
                        # Forwarded as the node wrote it: a literal from an
                        # agent's `consts/progress.py` (§1).
                        yield encode_frame(event)
                    case _Counted(destination=destination):
                        charge = await charge_turn(
                            pool, user_id=identity.user_id, destination=destination
                        )
                    case TokenFrame(content=text) | NoticeEvent(text=text):
                        # A `notice` arrives whole, so nothing is left to
                        # announce as being written.
                        if isinstance(event, TokenFrame) and not parts:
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
            # A refused turn: nothing was charged to the user, nothing to refund,
            # and no warning log (it is not a failure of the pipeline).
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
