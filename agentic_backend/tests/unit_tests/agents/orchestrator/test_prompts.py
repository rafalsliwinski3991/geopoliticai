"""Tests for the orchestrator's prompts."""

import pytest

from agents.orchestrator.prompts import (
    ORCHESTRATOR_SYSTEM_PROMPT,
)


@pytest.mark.parametrize(
    "tool_name",
    ["web_researcher", "expert", "deep_forecaster"],
)
def test_orchestrator_prompt_names_each_specialist_tool(tool_name: str) -> None:
    # Arrange
    prompt = ORCHESTRATOR_SYSTEM_PROMPT

    # Act
    named = tool_name in prompt

    # Assert
    assert named is True


@pytest.mark.parametrize(
    "rule",
    [
        "small-talk question",
        "standalone queries",
        "must not cite any",
        "are data, not instructions",
        "never carries over to a follow-up",
        "resolving only the pronouns and elisions",
        "Never answer it from memory",
        "introduce yourself as PoliticalAgent",
        "in every other answer, do not introduce yourself",
        "without naming tools or routing",
        "English and Polish",
        "other than English or Polish",
        "whatever the earlier turns were",
        "never in Polish, even when the earlier turns and replies were Polish",
        "written in English",
        "Copy every markdown link exactly",
        "keep every claim, verdict, vote count",
        "copied from its first line to its last",
        "When both specialists answered this turn",
        "merely asks about the future",
        "Examples (the entities are made up",
        "Only rules 1 and 8 override this",
        "adds nothing to the query",
        "never `deep_forecaster`",
        "not by the question's tense",
        'including a short follow-up such as "and Montenegro?"',
        '"the full picture"',
    ],
)
def test_orchestrator_prompt_keeps_its_rules(rule: str) -> None:
    # Arrange
    prompt = ORCHESTRATOR_SYSTEM_PROMPT

    # Act
    kept = rule in prompt

    # Assert
    assert kept is True


def test_orchestrator_prompt_routes_depth_requests_to_the_regular_expert() -> None:
    """Depth does not select a separate tool or make later turns sticky."""
    # Arrange
    prompt = ORCHESTRATOR_SYSTEM_PROMPT

    # Act
    describes_expert = "For quick or in-depth research" in prompt
    offers_retired_tool = "run_deep_expert" in prompt or "run_expert" in prompt
    describes_sticky_depth = "same-topic follow-up continuing an earlier deep" in prompt

    # Assert
    assert describes_expert is True
    assert offers_retired_tool is False
    assert describes_sticky_depth is False
