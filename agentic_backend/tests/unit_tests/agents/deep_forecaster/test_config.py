"""Unit tests for `agents.deep_forecaster.config`."""

from agents.deep_forecaster.config import (
    CLAIMS_LLM_SETTINGS,
    LIMITS,
    RESEARCH_LLM_SETTINGS,
    WRITE_LLM_SETTINGS,
)


def test_the_step_budgets_leave_slack_under_the_wall() -> None:
    # Assert: research + claims + 2 * member (round 1 and its re-ask)
    # + member (round 2) + write.
    assert (
        LIMITS.research_seconds
        + LIMITS.claims_seconds
        + 3 * LIMITS.member_seconds
        + LIMITS.write_seconds
        <= LIMITS.wall_seconds - 30
    )
    assert LIMITS.wall_seconds < 15 * 60


def test_the_research_lead_uses_its_configured_model() -> None:
    # Arrange
    settings = RESEARCH_LLM_SETTINGS

    # Act
    actual = (settings.model, settings.reasoning_effort)

    # Assert
    assert actual == ("gpt-5.4-mini", "low")


def test_the_write_call_times_out_with_its_step() -> None:
    assert WRITE_LLM_SETTINGS.timeout_seconds == LIMITS.write_seconds


def test_forecast_synthesis_does_not_call_the_retired_model() -> None:
    """A successful research step must not be followed by a retired-model error."""
    # Arrange
    settings = (CLAIMS_LLM_SETTINGS, WRITE_LLM_SETTINGS)

    # Act
    models = tuple(item.model for item in settings)

    # Assert
    assert models == ("gpt-5.4-mini", "gpt-5.4-mini")


def test_the_drafter_gets_one_redraft() -> None:
    """Two tries in all: the first draft and one redraft with the defect named."""
    # Act
    attempts = LIMITS.draft_attempts

    # Assert
    assert attempts == 2
