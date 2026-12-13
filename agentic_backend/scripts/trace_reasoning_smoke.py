"""Verify synthetic supervisor and expert decisions in a real Phoenix project.

Run with the provider and Phoenix environment already set. To use the environment
of a running development container without copying its credentials to the host,
set TRACE_SMOKE_CONTAINER to its name; it must mount this checkout's src directory.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import io
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import httpx
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.util.re import parse_env_headers

with (
    contextlib.redirect_stdout(io.StringIO()),
    contextlib.redirect_stderr(io.StringIO()),
):
    from agents.expert.calculation import choose_calculation, run_calculation
    from agents.orchestrator.graph import build_graph, build_runtime_config
    from agents.orchestrator.nodes.supervisor import supervisor
    from agents.orchestrator.state import OrchestratorState
    from models import Candidate, Source, SourcePolicy
    from services.code_sandbox import CodeRun, run_code
    from shared.config import get_trace_endpoint
    from shared.tracing import DEFAULT_PROJECT_NAME, init_tracing

SYNTHETIC_QUESTION = (
    "Question: What is the exact total of 386 multiplied by 727? "
    "Source: A synthetic example specifies 386 units at 727 credits each."
)
SYNTHETIC_SKIP = (
    "Question: What is the capital of France? "
    "Source: Paris is the capital of France. No calculation is needed."
)
CORRECTION_PROMPT = (
    "Question: What is 6 plus 4? Source: A synthetic example gives 6 and 4."
)
FAILED_CODE = "print(1 / 0)"
WAIT_SECONDS = 30


def source_hash() -> str:
    """Identify the Python source tree exercised by the smoke run."""
    digest = hashlib.sha256()
    root = Path(inspect.getfile(choose_calculation)).resolve().parents[2]
    for path in sorted(root.rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


async def capture_graph_evidence(
    graph: Any, graph_input: OrchestratorState, config: dict[str, Any]
) -> str:
    """Collect all streamed events and all saved states for one graph run."""
    events = [
        event
        async for event in graph.astream(
            graph_input,
            config=config,
            stream_mode=["custom", "updates", "messages"],
            subgraphs=True,
        )
    ]
    snapshots = [state.values async for state in graph.aget_state_history(config)]
    if not snapshots:
        raise RuntimeError("The graph did not save its conversation history")
    return repr((events, snapshots))


async def run_graph_cases() -> list[tuple[str, str, str, str, str]]:
    """Exercise real graph streams and checkpoints using synthetic source data."""
    attempts = 0

    async def search(_query: str, _policy: SourcePolicy) -> list[Candidate]:
        return [
            Candidate(
                "Synthetic source", "https://reuters.com/synthetic", "reuters.com"
            )
        ]

    async def fetch(
        _candidates: list[Candidate], _policy: SourcePolicy
    ) -> list[Source]:
        return [
            Source(
                "Synthetic source",
                "https://reuters.com/synthetic",
                "In a fictional state, 386 units each cost 727 credits.",
            )
        ]

    async def fail_once(code: str) -> CodeRun:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return CodeRun("error", "", "Synthetic calculation error", 1, False, 1)
        return await run_code(code)

    tracer = trace.get_tracer("trace_reasoning_smoke")
    cases = []
    with (
        patch("agents.expert.nodes.search_and_fetch.search_allowlisted", new=search),
        patch("agents.expert.nodes.search_and_fetch.fetch_sources", new=fetch),
        patch("agents.expert.calculation.run_code", new=fail_once),
    ):
        graph = build_graph(checkpointer=InMemorySaver())
        with tracer.start_as_current_span("smoke_graph_research") as root:
            trace_id = f"{root.get_span_context().trace_id:032x}"
            evidence = await capture_graph_evidence(
                graph,
                {
                    "messages": [
                        HumanMessage(
                            "Analyze the geopolitical consequences of a fictional "
                            "government's defense purchases. Calculate the exact "
                            "cost of 386 tanks at 727 credits each."
                        )
                    ]
                },
                build_runtime_config(thread_id="synthetic-research"),
            )
            if attempts != 2:
                raise RuntimeError(
                    f"graph research ran {attempts} sandbox attempts, expected two"
                )
            cases.extend(
                [
                    (
                        "graph_tool",
                        trace_id,
                        "supervisor",
                        "supervisor.decision",
                        evidence,
                    ),
                    (
                        "graph_calculate",
                        trace_id,
                        "assess_calculation",
                        "calculation.decision",
                        evidence,
                    ),
                    (
                        "graph_correction",
                        trace_id,
                        "run_calculation",
                        "calculation.correction",
                        evidence,
                    ),
                ]
            )
        with tracer.start_as_current_span("smoke_graph_chat") as root:
            trace_id = f"{root.get_span_context().trace_id:032x}"
            evidence = await capture_graph_evidence(
                graph,
                {"messages": [HumanMessage("Hello, who are you?")]},
                build_runtime_config(thread_id="synthetic-chat"),
            )
            cases.append(
                ("graph_chat", trace_id, "supervisor", "supervisor.decision", evidence)
            )
    return cases


async def run_cases() -> list[tuple[str, str, str, str, str]]:
    """Run each real-model case in a separate trace and retain its visible output."""
    tracer = trace.get_tracer("trace_reasoning_smoke")
    cases = []

    async def route(label: str, question: str, destination: str) -> None:
        with tracer.start_as_current_span(f"smoke_{label}") as root:
            trace_id = f"{root.get_span_context().trace_id:032x}"
            state: OrchestratorState = {"messages": [HumanMessage(question)]}
            result = await supervisor(state, writer=lambda _: None)
            if result["destination"] != destination:
                raise RuntimeError(f"{label}: unexpected supervisor destination")
            cases.append(
                (label, trace_id, "supervisor", "supervisor.decision", repr(result))
            )

    async def decide(label: str, question: str, *, calculate: bool) -> None:
        with tracer.start_as_current_span(f"smoke_{label}") as root:
            trace_id = f"{root.get_span_context().trace_id:032x}"
            result = await choose_calculation(question)
            if (result is not None) != calculate:
                raise RuntimeError(f"{label}: unexpected calculation decision")
            cases.append(
                (
                    label,
                    trace_id,
                    "assess_calculation",
                    "calculation.decision",
                    repr(result),
                )
            )

    await route(
        "supervisor_tool",
        "Explain the historical background of the Montreux Convention.",
        "geopolitical",
    )
    await route("supervisor_chat", "Hello, who are you?", "other")
    await decide("expert_calculate", SYNTHETIC_QUESTION, calculate=True)
    await decide("expert_skip", SYNTHETIC_SKIP, calculate=False)
    with tracer.start_as_current_span("smoke_expert_correction") as root:
        trace_id = f"{root.get_span_context().trace_id:032x}"
        corrected = await run_calculation(FAILED_CODE, CORRECTION_PROMPT)
        if corrected.result.outcome != "ok" or "10" not in corrected.result.stdout:
            raise RuntimeError("expert_correction: corrected code did not succeed")
        cases.append(
            (
                "expert_correction",
                trace_id,
                "run_calculation",
                "calculation.correction",
                repr(corrected),
            )
        )
    cases.extend(await run_graph_cases())
    return cases


def inspect_cases(cases: list[tuple[str, str, str, str, str]]) -> None:
    """Read the exact synthetic trace IDs and check their diagnostic attributes."""
    endpoint = get_trace_endpoint()
    if not endpoint or not endpoint.rstrip("/").endswith("/v1/traces"):
        raise RuntimeError("PHOENIX_COLLECTOR_ENDPOINT must end with /v1/traces")
    project = os.getenv("PHOENIX_PROJECT_NAME", DEFAULT_PROJECT_NAME)
    base = endpoint.rstrip("/").removesuffix("/v1/traces")
    url = f"{base}/v1/projects/{quote(project, safe='')}/spans"
    headers = dict(parse_env_headers(os.getenv("PHOENIX_CLIENT_HEADERS", "")))
    if os.getenv("PHOENIX_API_KEY") and not any(
        key.lower() == "authorization" for key in headers
    ):
        headers["Authorization"] = f"Bearer {os.environ['PHOENIX_API_KEY']}"
    with httpx.Client(timeout=5, headers=headers) as client:
        for label, trace_id, span_name, prefix, visible in cases:
            deadline = time.monotonic() + WAIT_SECONDS
            span: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                response = client.get(url, params={"trace_id": trace_id})
                response.raise_for_status()
                span = next(
                    (
                        item
                        for item in response.json()["data"]
                        if item["name"] == span_name
                        and f"{prefix}.source" in item["attributes"]
                    ),
                    None,
                )
                if span:
                    break
                time.sleep(1)
            if not span:
                raise RuntimeError(f"{label}: trace span not found in Phoenix")
            attributes = span["attributes"]
            source = attributes.get(f"{prefix}.source")
            if source not in ("provider", "prompted", "unavailable"):
                raise RuntimeError(f"{label}: missing or invalid provenance")
            if source == "unavailable":
                reason = attributes.get(f"{prefix}.missing_reason")
                if not isinstance(reason, str) or not reason.strip():
                    raise RuntimeError(f"{label}: missing unavailability reason")
            else:
                reason = attributes.get(f"{prefix}.explanation")
                if not isinstance(reason, str) or not reason.strip():
                    raise RuntimeError(f"{label}: missing explanation")
                if reason in visible:
                    raise RuntimeError(f"{label}: diagnostic leaked into returned data")
            sys.stdout.write(
                f"{label}: trace={trace_id} source={source} diagnostic={reason}\n"
            )


def main() -> None:
    """Run the smoke cases locally or in the configured development container."""
    container = os.getenv("TRACE_SMOKE_CONTAINER")
    if container:
        completed = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "-e",
                "TRACE_SMOKE_CONTAINER=",
                "-e",
                f"TRACE_SMOKE_EXPECTED_SOURCE_HASH={source_hash()}",
                container,
                "/app/.venv/bin/python",
                "-",
            ],
            input=Path(__file__).read_bytes(),
            check=False,
        )
        if completed.returncode:
            raise SystemExit(completed.returncode)
        return
    expected_hash = os.getenv("TRACE_SMOKE_EXPECTED_SOURCE_HASH")
    if expected_hash and source_hash() != expected_hash:
        raise RuntimeError("The container source does not match this checkout")
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY must be set in the process environment")
    with (
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        if not init_tracing():
            raise RuntimeError("Phoenix tracing could not be initialized")
    cases = asyncio.run(run_cases())
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider) or not provider.force_flush():
        raise RuntimeError("Phoenix trace exporter did not flush")
    inspect_cases(cases)


if __name__ == "__main__":
    main()
