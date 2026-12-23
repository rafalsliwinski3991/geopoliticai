"""Unit tests for `evals.judges.web_researcher_live`."""

from __future__ import annotations

from evals.judges.web_researcher_live import (
    COVERS_PROMPT,
    SHOWN_PAGE_CHARS,
    judges,
)

PAGE_URL = "https://news.example/a"
OUTPUT = {
    "finished": True,
    "findings": f"Sanctions were adopted ({PAGE_URL}).",
    "sources": [
        {"title": "Report", "url": PAGE_URL, "text": "x" * SHOWN_PAGE_CHARS + "tail"}
    ],
    "today": "2026-12-23",
}


def test_every_judge_but_the_outcome_skips_a_run_that_did_not_finish() -> None:
    """A Brave outage must not also fail the judges that read the pages."""
    # Arrange
    failed = {"finished": False, "side": "outside", "cause": "SearchUnavailableError"}
    others = [judge for judge in judges() if judge.name != "finished_or_outside"]

    # Act
    views = [judge.view({"query": "q"}, failed, {}) for judge in others]

    # Assert
    assert views == [None, None, None]


def test_the_coverage_prompt_holds_the_day_and_the_start_of_each_page() -> None:
    """Without the day the judge cannot tell this year's pages from old ones;
    whole pages would cost far more than the subject and the date need."""
    # Arrange
    (covers,) = [item for item in judges() if item.name == "pages_cover_the_question"]
    view = covers.view({"query": "What this year?"}, OUTPUT, {})
    assert view is not None

    # Act
    prompt = COVERS_PROMPT.format(**view)

    # Assert
    assert "Today is 2026-12-23." in prompt
    assert "What this year?" in prompt
    assert PAGE_URL in prompt
    assert "tail" not in prompt
