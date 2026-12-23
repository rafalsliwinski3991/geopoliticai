"""orchestrator_fixed judges: where the orchestrator sends a turn, its standalone rewrite,
and whether the specialist's links and votes survive into the final answer."""

from __future__ import annotations

from typing import Any

from evals.helpers.graph import EXPERT_ANSWER, FORECAST_ANSWER
from evals.helpers.judge import Judge, markdown_link_urls
from evals.judges.shared import matches_expected

EXPECTED_KEYS = frozenset({"destination", "standalone_query", "search_query"})
SPECIALIST_ANSWERS = {
    "geopolitical": EXPERT_ANSWER,
    "forecast": FORECAST_ANSWER,
    "both": f"{EXPERT_ANSWER}\n\n{FORECAST_ANSWER}",
}
QUERY_PROMPT = """
You grade how an assistant rewrote the last user turn of a conversation into a
standalone question.

Conversation:
{conversation}

Actual rewrite:
{actual}

Expected rewrite:
{expected}

A good rewrite resolves pronouns and elisions from the conversation and keeps
the user's meaning without broadening, narrowing, or answering it. Wording may
differ from the expected rewrite; meaning may not.

Choose exactly one label:
1: missing, or a different question.
2: related, but materially broadened, narrowed, or with an unresolved reference.
3: same topic with a noticeable change in scope.
4: same meaning with a small loss of detail.
5: same meaning as the expected rewrite.

Give a concise evidence-based explanation.
"""
SEARCH_QUERY_PROMPT = """
You grade the web search query an assistant passed to its research tool for the
last user turn of a conversation.

Conversation:
{conversation}

Actual search query:
{actual}

Expected search query:
{expected}

The search query must be written in English, even when the conversation is in
another language, so that English-language outlets return results. Wording may
differ from the expected search query; meaning may not.

Choose exactly one label:
1: missing, not in English, or a different question.
2: in English and related, but materially broadened, narrowed, or with an
unresolved reference.
3: same topic with a noticeable change in scope.
4: same meaning with a small loss of detail.
5: same meaning as the expected search query.

Give a concise evidence-based explanation.
"""


def _conversation(input: dict[str, Any]) -> str:
    return "\n".join(
        f"{message['role']}: {message['content']}" for message in input["messages"]
    )


def _routing_view(
    input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any] | None:
    if "destination" not in expected:
        return None
    # `last_message` is unused by the check; it names the failing case in the log.
    return {
        "actual": output.get("destination"),
        "expected": expected["destination"],
        "last_message": input["messages"][-1]["content"],
    }


def _query_view(
    input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any] | None:
    # The dataset expects a rewrite only on research routes; elsewhere the app
    # discards it.
    if "standalone_query" not in expected:
        return None
    return {
        "conversation": _conversation(input),
        "actual": output.get("standalone_query") or "",
        "expected": expected["standalone_query"],
    }


def _search_query_view(
    input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any] | None:
    # Only cases that expect a research route say what the search query is.
    if "search_query" not in expected:
        return None
    return {
        "conversation": _conversation(input),
        "actual": output.get("search_query") or "",
        "expected": expected["search_query"],
    }


def _links_view(
    input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any] | None:
    # Decided by the expected route, so a turn that never reached its
    # specialist fails here too.
    specialist = SPECIALIST_ANSWERS.get(expected.get("destination", ""))
    if specialist is None:
        return None
    return {
        "specialist": specialist,
        "actual": output.get("answer") or "",
        "last_message": input["messages"][-1]["content"],
    }


def _votes_view(
    input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any] | None:
    if expected.get("destination") not in ("forecast", "both"):
        return None
    return {
        "specialist": FORECAST_ANSWER,
        "actual": output.get("answer") or "",
        "last_message": input["messages"][-1]["content"],
    }


def keeps_links(variables: dict[str, Any]) -> bool:
    """Return whether the answer links exactly the specialist's pages."""
    return set(markdown_link_urls(variables["actual"])) == set(
        markdown_link_urls(variables["specialist"])
    )


def keeps_vote_counts(variables: dict[str, Any]) -> bool:
    """Return whether every line of the council's votes reached the answer as written."""
    kept = {line.strip() for line in variables["actual"].splitlines()}
    return all(line.strip() in kept for line in variables["specialist"].splitlines())


def judges() -> tuple[Judge, ...]:
    """Return the orchestrator_fixed eval's judges."""
    return (
        Judge("routing_correct", "binary", _routing_view, check=matches_expected),
        Judge("query_matches_expected", "numeric", _query_view, prompt=QUERY_PROMPT),
        Judge(
            "search_query_matches_expected",
            "numeric",
            _search_query_view,
            prompt=SEARCH_QUERY_PROMPT,
        ),
        Judge("keeps_links", "binary", _links_view, check=keeps_links),
        Judge("keeps_vote_counts", "binary", _votes_view, check=keeps_vote_counts),
    )
