"""Unit tests for `evals.judges.orchestrator_fixed` code checks and views."""

from __future__ import annotations

import pytest

from evals.helpers.graph import EXPERT_ANSWER, FORECAST_ANSWER
from evals.judges.orchestrator_fixed import (
    QUERY_PROMPT,
    SEARCH_QUERY_PROMPT,
    _query_view,
    _routing_view,
    _search_query_view,
    judges,
)

CONVERSATION = {
    "messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello there"},
    ]
}


def test_routing_is_checked_only_when_expected() -> None:
    # Arrange: a case that leaves `destination` out must not be graded on it.
    output = {"destination": "other"}

    # Act
    unchecked = _routing_view(CONVERSATION, output, {"standalone_query": "q"})
    checked = _routing_view(CONVERSATION, output, {"destination": "other"})

    # Assert
    assert unchecked is None
    assert checked == {
        "actual": "other",
        "expected": "other",
        "last_message": "hello there",
    }


def test_the_rewrite_is_checked_only_when_expected() -> None:
    # Arrange: the dataset expects a rewrite only on the research routes.
    output = {"standalone_query": "What is the target?"}

    # Act
    unchecked = _query_view(CONVERSATION, output, {"destination": "report"})
    checked = _query_view(
        CONVERSATION,
        output,
        {"destination": "deep", "standalone_query": "What is the 5% target?"},
    )

    # Assert
    assert unchecked is None
    assert checked == {
        "conversation": "user: hi\nassistant: hello there",
        "actual": "What is the target?",
        "expected": "What is the 5% target?",
    }


def test_the_search_query_is_not_checked_unless_expected() -> None:
    # Arrange: only cases that expect a research route carry a search query.
    output = {"search_query": "What is the target?"}

    # Act
    view = _search_query_view(CONVERSATION, output, {"destination": "other"})

    # Assert
    assert view is None


def test_the_search_query_is_checked_when_expected() -> None:
    # Arrange
    output = {"search_query": "What is the target?"}
    expected = {"destination": "geopolitical", "search_query": "What is the 5% target?"}

    # Act
    view = _search_query_view(CONVERSATION, output, expected)

    # Assert
    assert view == {
        "conversation": "user: hi\nassistant: hello there",
        "actual": "What is the target?",
        "expected": "What is the 5% target?",
    }


def test_a_missing_search_query_is_checked_as_empty() -> None:
    # Arrange: the model called the research tool without a search query.
    expected = {"destination": "geopolitical", "search_query": "What is the target?"}

    # Act
    view = _search_query_view(CONVERSATION, {}, expected)

    # Assert
    assert view is not None
    assert view["actual"] == ""


def test_every_query_prompt_field_is_supplied() -> None:
    # Arrange
    variables = _query_view(
        CONVERSATION, {"standalone_query": "q"}, {"standalone_query": "e"}
    )
    assert variables is not None

    # Act + Assert: str.format raises KeyError on a field the view leaves out.
    QUERY_PROMPT.format(**variables)


def test_every_search_query_prompt_field_is_supplied() -> None:
    # Arrange
    variables = _search_query_view(
        CONVERSATION, {"search_query": "q"}, {"search_query": "e"}
    )
    assert variables is not None

    # Act + Assert: str.format raises KeyError on a field the view leaves out.
    SEARCH_QUERY_PROMPT.format(**variables)


def judge(name: str, destination: str, answer: str) -> bool | None:
    """Run one code judge on a final answer; None when it does not apply."""
    (found,) = [item for item in judges() if item.name == name]
    expected = {"destination": destination}
    view = found.view(CONVERSATION, {"answer": answer}, expected)
    if view is None:
        return None
    assert found.check is not None
    return found.check(view)


@pytest.mark.parametrize(
    ("destination", "specialist_answer"),
    [
        ("geopolitical", EXPERT_ANSWER),
        ("forecast", FORECAST_ANSWER),
        ("both", f"{EXPERT_ANSWER}\n\n{FORECAST_ANSWER}"),
    ],
    ids=["expert", "forecaster", "both"],
)
def test_an_answer_relayed_unchanged_keeps_its_links(
    destination: str, specialist_answer: str
) -> None:
    """The orchestrator rewrites the specialist's answer, so copying it must pass."""
    # Arrange
    answer = specialist_answer

    # Act
    kept = judge("keeps_links", destination, answer)

    # Assert
    assert kept is True


@pytest.mark.parametrize(
    "answer",
    [
        EXPERT_ANSWER.replace(
            "https://recorded.example/decided", "https://other.example/"
        ),
        EXPERT_ANSWER.split(" The other reports")[0],
        "",
    ],
    ids=["changed", "dropped", "no answer"],
)
def test_a_lost_or_invented_link_fails(answer: str) -> None:
    """A link the reader cannot follow to its page is the worst rewrite error."""
    # Arrange
    destination = "geopolitical"

    # Act
    kept = judge("keeps_links", destination, answer)

    # Assert
    assert kept is False


@pytest.mark.parametrize(
    "answer",
    [
        FORECAST_ANSWER.replace(
            "5 of 7 voted for, 1 against", "6 of 7 voted for, 0 against"
        ),
        FORECAST_ANSWER.replace("- Member 4: ", "- Another member: "),
        "The council accepted the first claim.",
    ],
    ids=["count changed", "member renamed", "summarised"],
)
def test_a_changed_or_summarised_vote_fails(answer: str) -> None:
    """Code counted the votes; a model retelling them may not."""
    # Arrange
    destination = "forecast"

    # Act
    kept = judge("keeps_vote_counts", destination, answer)

    # Assert
    assert kept is False


@pytest.mark.parametrize(
    ("name", "answer"),
    [("keeps_links", FORECAST_ANSWER), ("keeps_vote_counts", EXPERT_ANSWER)],
    ids=["expert left out", "forecast left out"],
)
def test_a_mixed_answer_missing_one_part_fails(name: str, answer: str) -> None:
    """The user asked for both, and paid for both."""
    # Arrange
    destination = "both"

    # Act
    kept = judge(name, destination, answer)

    # Assert
    assert kept is False


def test_an_introduction_above_the_copied_votes_passes() -> None:
    """The orchestrator may frame the answer as long as the votes are intact."""
    # Arrange
    answer = f"Here is the forecast.\n\n{FORECAST_ANSWER}"

    # Act
    kept = judge("keeps_vote_counts", "forecast", answer)

    # Assert
    assert kept is True


@pytest.mark.parametrize(
    ("name", "destination"),
    [
        ("keeps_links", "other"),
        ("keeps_vote_counts", "other"),
        ("keeps_vote_counts", "geopolitical"),
    ],
)
def test_the_relay_checks_skip_turns_with_nothing_to_relay(
    name: str, destination: str
) -> None:
    """A chat turn has no specialist answer to compare with."""
    # Arrange
    answer = "Hello."

    # Act
    kept = judge(name, destination, answer)

    # Assert
    assert kept is None
