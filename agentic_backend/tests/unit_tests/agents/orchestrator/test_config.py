"""Tests for the orchestrator's own config."""

import pytest

from agents.orchestrator.config import FOOTER_LLM_SETTINGS, SUPERVISOR_LLM_SETTINGS
from shared.config import LLMSettings


@pytest.mark.parametrize(
    ("settings", "effort"),
    [(SUPERVISOR_LLM_SETTINGS, "none"), (FOOTER_LLM_SETTINGS, "none")],
    ids=["supervisor", "footer"],
)
def test_orchestrator_calls_use_the_replacement_model_and_supported_reasoning(
    settings: LLMSettings, effort: str
) -> None:
    """The retired model and the old footer effort both cause provider errors."""
    # Arrange: the parametrized settings for the supervisor or footer.

    # Act
    options = (settings.model, settings.reasoning_effort, settings.temperature)

    # Assert
    assert options == ("gpt-5.4-mini", effort, None)


def test_footer_settings_leave_room_for_reasoning_and_the_reply() -> None:
    """At 250 tokens the reasoning used them all and the reply came back empty."""
    # Arrange
    minimum = 1_000

    # Act
    ceiling = FOOTER_LLM_SETTINGS.max_output_tokens

    # Assert
    assert ceiling >= minimum
