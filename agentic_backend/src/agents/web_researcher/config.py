"""Tuning for `web_researcher`: each source list's budget and the model that spends it."""

from __future__ import annotations

from dataclasses import dataclass

from shared.config import LLMSettings

# Queries or URLs one tool call runs, so one call cannot spend the whole budget.
MAX_BATCH = 5
# A read shows the model this much of each page; the whole page is stored.
MAX_SHOWN_CHARS = 14_000

RESEARCH_LLM_SETTINGS = LLMSettings(
    model="openai/gpt-6-luna",
    temperature=None,
    timeout_seconds=60.0,
    max_output_tokens=16_384,
    reasoning_effort="low",
)


@dataclass(frozen=True)
class ResearchLimits:
    """One research run's budget.

    `max_search_concurrency` keeps parallel Brave requests under the production
    key's limit of at least 8 per second (checked 2026-10-20): a news query is
    three requests and a forecaster query is one. `wall_seconds` ends research
    with whatever was read.
    """

    max_searches: int
    max_pages: int
    max_model_calls: int
    wall_seconds: float
    max_search_concurrency: int


LIMITS: dict[str, ResearchLimits] = {
    "news": ResearchLimits(
        max_searches=4,
        max_pages=16,
        max_model_calls=14,
        wall_seconds=240.0,
        max_search_concurrency=2,
    ),
    "forecasters": ResearchLimits(
        max_searches=10,
        max_pages=40,
        max_model_calls=20,
        wall_seconds=240.0,
        max_search_concurrency=8,
    ),
}
