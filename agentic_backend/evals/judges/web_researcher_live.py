"""web_researcher_live judges: the run finished, true findings, pages that cover the question."""

from __future__ import annotations

from typing import Any

from evals.helpers.judge import Judge
from evals.judges.shared import (
    FAITHFUL_PROMPT,
    build_outcome_judge,
    cites_only_read_pages,
    skip_unless_finished,
    view_findings_support,
    view_findings_urls,
)

EXPECTED_KEYS: frozenset[str] = frozenset()
# Enough of a page to tell its subject and its date.
SHOWN_PAGE_CHARS = 1_500
COVERS_PROMPT = """
You check whether a researcher read the right web pages for a question. Another
writer answers it from these pages alone.

Today is {today}.

Question:
{question}

The start of each page that was read:
{pages}

Judge only whether the pages, taken together, bear on this question: its actors,
its subject, and the period it asks about. "This year" means the year of
today's date. Do not judge the pages' accuracy or quality. Some pages may be off
the subject, as long as others cover it.

Choose exactly one label:
pass: the pages hold material on the question, for the right period.
fail: they are about something else, or about the wrong period.

Give a concise explanation.
"""


def _covers_view(
    input: dict[str, Any], output: dict[str, Any], expected: dict[str, Any]
) -> dict[str, Any] | None:
    return {
        "today": output["today"],
        "question": input["query"],
        "pages": "\n\n".join(
            f"PAGE {source['url']}\n{source['title']}\n{source['text'][:SHOWN_PAGE_CHARS]}"
            for source in output["sources"]
        ),
    }


def judges() -> tuple[Judge, ...]:
    """Return the web_researcher_live eval's judges."""
    return (
        build_outcome_judge(),
        Judge(
            "cites_only_read_pages",
            "binary",
            skip_unless_finished(view_findings_urls),
            check=cites_only_read_pages,
        ),
        Judge(
            "faithful_to_sources",
            "numeric",
            skip_unless_finished(view_findings_support),
            prompt=FAITHFUL_PROMPT,
        ),
        Judge(
            "pages_cover_the_question",
            "binary",
            skip_unless_finished(_covers_view),
            prompt=COVERS_PROMPT,
        ),
    )
