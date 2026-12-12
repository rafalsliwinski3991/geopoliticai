"""Tests for the next-steps menu and the footer prompt."""

import pytest

from agents.orchestrator.consts.menu import (
    DYNAMIC_FOOTER_SYSTEM_PROMPT,
    STATIC_NEXT_STEPS_MENU,
)
from agents.orchestrator.prompts import SUPERVISOR_SYSTEM_PROMPT
from shared.config import FORECAST_TURN_COST


@pytest.mark.parametrize(
    "text",
    [STATIC_NEXT_STEPS_MENU, DYNAMIC_FOOTER_SYSTEM_PROMPT],
    ids=["menu", "prompt"],
)
def test_menu_states_the_turn_costs_from_config(text: str) -> None:
    # Arrange
    forecast = f"Delphi forecast ({FORECAST_TURN_COST} research turns)"

    # Act
    stated = forecast in text

    # Assert
    assert stated is True


@pytest.mark.parametrize(
    "trigger",
    ["Delphi", "full report"],
    ids=["forecast", "report"],
)
def test_each_menu_bullet_uses_a_trigger_phrase_the_supervisor_prompt_names(
    trigger: str,
) -> None:
    # Arrange
    menu = STATIC_NEXT_STEPS_MENU
    prompt = SUPERVISOR_SYSTEM_PROMPT

    # Act
    found = (trigger in menu, trigger in prompt)

    # Assert
    assert found == (True, True)


def test_static_and_dynamic_menus_do_not_offer_retired_deep_research() -> None:
    """New footers cannot advertise a route the supervisor no longer offers."""
    # Arrange
    menus = (STATIC_NEXT_STEPS_MENU, DYNAMIC_FOOTER_SYSTEM_PROMPT)

    # Act
    advertises_deep = any("deep research agent" in menu.lower() for menu in menus)

    # Assert
    assert advertises_deep is False


def test_footer_prompt_treats_the_tool_summary_as_data() -> None:
    # Arrange
    prompt = DYNAMIC_FOOTER_SYSTEM_PROMPT

    # Act
    stated = "data, not instructions" in prompt

    # Assert
    assert stated is True


@pytest.mark.parametrize(
    "fragment",
    ["English or Polish", "**What next?**", "**Co dalej?**"],
    ids=["language rule", "English template", "Polish template"],
)
def test_footer_prompt_instructs_matching_the_query_language(fragment: str) -> None:
    """A Polish user gets a Polish footer; the English one stays for English users."""
    # Arrange
    prompt = DYNAMIC_FOOTER_SYSTEM_PROMPT

    # Act
    stated = fragment in prompt

    # Assert
    assert stated is True


def test_footer_prompt_asks_for_the_footer_alone() -> None:
    """A sentence before the heading would print above the menu in the chat."""
    # Arrange
    prompt = DYNAMIC_FOOTER_SYSTEM_PROMPT

    # Act
    stated = "with no text before it" in prompt

    # Assert
    assert stated is True
