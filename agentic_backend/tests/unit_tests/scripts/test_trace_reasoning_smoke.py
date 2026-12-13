"""The live smoke check must inspect the system it claims to verify."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import trace_reasoning_smoke as smoke

DIAGNOSTIC = "private synthetic diagnostic"
CONFIG = {"configurable": {"thread_id": "synthetic-thread"}}


def test_source_hash_changes_when_expert_model_settings_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A container with stale model settings must not masquerade as this checkout."""
    # Arrange
    before = smoke.source_hash()
    original = Path.read_bytes

    def read_changed(path: Path) -> bytes:
        content = original(path)
        if path.as_posix().endswith("/agents/expert/config.py"):
            return content + b"\n# changed synthetic setting"
        return content

    monkeypatch.setattr(Path, "read_bytes", read_changed)

    # Act
    after = smoke.source_hash()

    # Assert
    assert after != before


class ScriptedGraph:
    """Record stream settings and yield one event and two saved snapshots."""

    def __init__(self) -> None:
        self.stream_options: dict[str, Any] = {}

    async def astream(self, _input: Any, **kwargs: Any) -> AsyncIterator[Any]:
        self.stream_options = kwargs
        yield ("custom", {"content": DIAGNOSTIC})

    async def aget_state_history(self, _config: Any) -> AsyncIterator[Any]:
        yield SimpleNamespace(values={"messages": ["current"]})
        yield SimpleNamespace(values={"messages": [DIAGNOSTIC]})


@pytest.mark.anyio
async def test_graph_evidence_includes_stream_events_and_every_saved_snapshot() -> None:
    """A reason leaked to an earlier checkpoint or a stream must fail the smoke."""
    # Arrange
    graph = ScriptedGraph()

    # Act
    evidence = await smoke.capture_graph_evidence(graph, {"messages": []}, CONFIG)

    # Assert
    assert evidence.count(DIAGNOSTIC) == 2
    assert graph.stream_options["stream_mode"] == ["custom", "updates", "messages"]
    assert graph.stream_options["subgraphs"] is True
    assert graph.stream_options["config"] == CONFIG
