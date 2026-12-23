"""Tests for the orchestrator's own config."""

from agents.orchestrator.config import ORCHESTRATOR_LLM_SETTINGS


def test_the_orchestrator_writes_with_the_openrouter_luna_slug() -> None:
    """A slug without its vendor prefix is unknown to OpenRouter."""
    # Act
    options = (
        ORCHESTRATOR_LLM_SETTINGS.model,
        ORCHESTRATOR_LLM_SETTINGS.reasoning_effort,
        ORCHESTRATOR_LLM_SETTINGS.temperature,
    )

    # Assert
    assert options == ("openai/gpt-6-luna", "low", None)


def test_the_orchestrator_has_room_to_write_out_a_whole_forecast() -> None:
    """It copies the forecast out, and `verify` allows one of 50,000 characters:
    about 18,000 tokens in Polish."""
    # Arrange
    minimum = 18_000

    # Act
    ceiling = ORCHESTRATOR_LLM_SETTINGS.max_output_tokens

    # Assert
    assert ceiling >= minimum
