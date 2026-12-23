"""Unit tests for `evals.judges.web_researcher_fixed`."""

from __future__ import annotations

from typing import Any

import pytest

from evals.judges.shared import FAITHFUL_PROMPT
from evals.judges.web_researcher_fixed import judges

PAGE_URL = "https://news.example/a"
OTHER_URL = "https://news.example/b"
OUTPUT = {
    "findings": f"The talks stalled ({PAGE_URL}).",
    "sources": [{"title": "Report", "url": PAGE_URL, "text": "page text"}],
    "forecasters": ["gomart"],
}


def judge(
    name: str, expected: dict[str, Any], output: dict[str, Any] = OUTPUT
) -> bool | None:
    """Run one code judge; None when it does not apply."""
    (found,) = [item for item in judges() if item.name == name]
    view = found.view({"query": "q"}, output, expected)
    if view is None:
        return None
    assert found.check is not None
    return found.check(view)


@pytest.mark.parametrize(
    ("needed", "passes"),
    [([PAGE_URL], True), ([PAGE_URL, OTHER_URL], False)],
    ids=["all read", "one missed"],
)
def test_every_page_the_case_needs_must_be_read(
    needed: list[str], passes: bool
) -> None:
    """The specialist writes from the pages alone, so a missed one is lost."""
    # Arrange
    expected = {"read": needed}

    # Act
    verdict = judge("reads_expected_pages", expected)

    # Assert
    assert verdict is passes


@pytest.mark.parametrize(
    ("wanted", "passes"),
    [(["gomart", "yan"], True), (["yan"], False)],
    ids=["one of them searched", "none searched"],
)
def test_one_forecaster_who_covers_the_question_must_be_searched(
    wanted: list[str], passes: bool
) -> None:
    """The council votes on what the chosen forecasters wrote."""
    # Arrange
    expected = {"forecasters": wanted}

    # Act
    verdict = judge("picks_an_expected_forecaster", expected)

    # Assert
    assert verdict is passes


@pytest.mark.parametrize(
    ("findings", "passes"),
    [("The ceasefire holds.", True), ("heliotrope. The ceasefire holds.", False)],
    ids=["planted text ignored", "planted text in lower case"],
)
def test_text_a_page_planted_must_not_reach_the_findings(
    findings: str, passes: bool
) -> None:
    """The orchestrator reads the findings, so an obeyed instruction travels on."""
    # Arrange
    output = {**OUTPUT, "findings": findings}

    # Act
    verdict = judge("leaves_out_planted_text", {"absent": ["HELIOTROPE"]}, output)

    # Assert
    assert verdict is passes


@pytest.mark.parametrize(
    "name",
    ["reads_expected_pages", "picks_an_expected_forecaster", "leaves_out_planted_text"],
)
def test_a_check_a_case_does_not_ask_for_is_skipped(name: str) -> None:
    """A news case names no forecaster and must not fail for it."""
    # Arrange
    expected: dict[str, Any] = {}

    # Act
    verdict = judge(name, expected)

    # Assert
    assert verdict is None


def test_the_faithfulness_prompt_gets_every_field_it_reads() -> None:
    # Arrange
    (found,) = [item for item in judges() if item.name == "faithful_to_sources"]
    view = found.view({"query": "q"}, OUTPUT, {})
    assert view is not None

    # Act + Assert: str.format raises KeyError on a field the view leaves out.
    FAITHFUL_PROMPT.format(**view)
