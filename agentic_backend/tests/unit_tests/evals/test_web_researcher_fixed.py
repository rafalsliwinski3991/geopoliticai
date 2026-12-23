"""Unit tests for `evals.web_researcher_fixed`: the real agent with a scripted model."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage

import agents.web_researcher.graph as graph_module
from agents.web_researcher.consts.forecasters import FORECASTERS_BY_ID
from evals.helpers.run import DATASETS_DIR, load_examples
from evals.web_researcher_fixed import run_web_researcher_fixed
from unit_tests.agents.scripted import ScriptedModel

PAGE = {"title": "Report", "url": "https://news.example/a", "text": "Talks stalled."}
UNREAD = {"title": "Other", "url": "https://news.example/b", "text": "Football."}
CASES = load_examples(DATASETS_DIR / "web_researcher_fixed.json")


def call(name: str, **args: Any) -> AIMessage:
    return AIMessage(
        "", tool_calls=[{"name": name, "args": args, "id": f"call-{name}"}]
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("source_list", "search", "forecasters"),
    [
        ("news", call("search", queries=["talks"]), []),
        (
            "forecasters",
            call("search", forecaster="gomart", queries=["talks"]),
            ["gomart"],
        ),
    ],
    ids=["news", "forecasters"],
)
async def test_a_case_runs_on_its_recorded_pages(
    monkeypatch: pytest.MonkeyPatch,
    source_list: str,
    search: AIMessage,
    forecasters: list[str],
) -> None:
    """The judges need what was read, not what was offered, and whose sites were
    searched, which the agent's own result does not say."""
    # Arrange
    model = ScriptedModel(
        responses=[search, call("read", urls=[PAGE["url"]]), AIMessage("Stalled.")]
    )
    monkeypatch.setattr(graph_module, "build_model", lambda: model)
    case = {"query": "q", "source_list": source_list, "sources": [PAGE, UNREAD]}

    # Act
    output = await run_web_researcher_fixed(case)

    # Assert
    assert output == {
        "findings": "Stalled.",
        "sources": [{**PAGE, "author": ""}],
        "forecasters": forecasters,
    }


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["metadata"]["name"])
def test_every_case_expects_pages_and_forecasters_that_exist(
    case: dict[str, Any],
) -> None:
    """A mistyped URL or id could never be matched, so the case would always fail."""
    # Arrange
    recorded = {page["url"] for page in case["input"]["sources"]}

    # Act
    unknown_pages = set(case["output"]["read"]) - recorded
    unknown_ids = set(case["output"].get("forecasters", [])) - set(FORECASTERS_BY_ID)

    # Assert
    assert unknown_pages == set()
    assert unknown_ids == set()
