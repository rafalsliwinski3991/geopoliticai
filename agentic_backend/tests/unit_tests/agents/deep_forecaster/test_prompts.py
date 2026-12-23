"""Unit tests for `agents.deep_forecaster.prompts`."""

from agents.deep_forecaster import prompts
from agents.deep_forecaster.prompts import (
    _UNTRUSTED_RULE,
    DRAFT_CLAIMS_PROMPT,
    DRAFT_CLAIMS_RETRY_INSTRUCTIONS,
    MEMBER_SYSTEM_PROMPT,
    RETRY_INSTRUCTIONS,
    ROUND_TWO_INSTRUCTIONS,
    WRITE_SYSTEM_PROMPT,
)


def test_every_template_fills_with_its_documented_fields() -> None:
    # Raises nothing and leaves no `{`.
    reask = prompts.REASK_PROMPT.format(
        why="its reason was empty", rejected="Claim 1: for — Reason 1. (Sources 1)"
    )
    assert "{" not in reask, reask


def test_the_write_prompt_fills_with_today_and_carries_the_untrusted_rule() -> None:
    filled = WRITE_SYSTEM_PROMPT.format(today="30 September 2026")
    assert "{" not in filled, filled
    assert _UNTRUSTED_RULE in WRITE_SYSTEM_PROMPT
    assert DRAFT_CLAIMS_PROMPT.format(today="30 September 2026")
    assert _UNTRUSTED_RULE in MEMBER_SYSTEM_PROMPT
    assert "Round 2" in ROUND_TWO_INSTRUCTIONS


def test_the_member_prompt_states_its_limits_and_the_cite_rule() -> None:
    """The member prompt carries the two limits code enforces and points at the
    passages' "Cite only:" line, so a refusal in a re-ask names a rule the
    member read when it answered."""
    # Arrange
    # Act
    filled = MEMBER_SYSTEM_PROMPT.format(
        today="30 September 2026", max_reason_chars=600, max_evidences=5
    )
    # Assert
    assert "at most 600 characters" in filled
    assert "at most 5" in filled
    assert "Cite only:" in filled
    assert "{" not in filled, filled


def test_the_write_prompt_asks_for_source_numbers() -> None:
    """The writer cites `[anchor](source:N)`: it never sees a URL to copy."""
    # Act + Assert
    assert "(source:3)" in WRITE_SYSTEM_PROMPT
    assert "Copy the URL" not in WRITE_SYSTEM_PROMPT


def test_the_retry_instructions_fill_with_the_defect() -> None:
    """The rewrite prompt fills with the defect and leaks no template braces."""
    # Arrange
    defect = "claim 9 is missing"

    # Act
    filled = RETRY_INSTRUCTIONS.format(defect=defect)

    # Assert
    assert defect in filled
    assert "{" not in filled


def test_the_retry_instructions_take_the_defect() -> None:
    """The redraft text fills with the defect and leaks no template braces."""
    # Arrange
    defect = "claim 2 is due in the past"

    # Act
    filled = DRAFT_CLAIMS_RETRY_INSTRUCTIONS.format(defect=defect)

    # Assert
    assert defect in filled
    assert "{" not in filled


def test_the_write_prompt_writes_in_the_questions_language() -> None:
    """The reader of a Polish question gets a Polish overview and discussions."""
    # Arrange
    prompt = WRITE_SYSTEM_PROMPT

    # Act
    stated = "language of the Question (English or Polish)" in prompt

    # Assert
    assert stated is True


def test_the_draft_prompt_writes_claims_in_the_questions_language() -> None:
    """Claim statements become the verdict headings, so a Polish question needs Polish claims."""
    # Arrange
    prompt = " ".join(DRAFT_CLAIMS_PROMPT.split())

    # Act
    stated = "language of the question (English or Polish)" in prompt

    # Assert
    assert stated is True


def test_the_member_prompt_writes_reasons_in_the_claims_language() -> None:
    """Council members otherwise answer a Polish claim in English and the vote reads mixed."""
    # Arrange
    prompt = " ".join(MEMBER_SYSTEM_PROMPT.split())

    # Act
    stated = "in the language of the claims (English or Polish)" in prompt

    # Assert
    assert stated is True


def test_the_writer_prompt_asks_for_the_questions_language_field() -> None:
    """Code prints the headings and vote list in the writer's `language`, so it must be asked for."""
    # Arrange
    prompt = " ".join(WRITE_SYSTEM_PROMPT.split())

    # Act
    stated = "`language`: `pl` when the Question is in Polish, otherwise `en`" in prompt

    # Assert
    assert stated is True
