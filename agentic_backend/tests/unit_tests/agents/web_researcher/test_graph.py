"""Unit tests for `agents.web_researcher.graph`: the agent, its budgets and its errors."""

from __future__ import annotations

import dataclasses
from datetime import date
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

import agents.web_researcher.graph as graph_module
import agents.web_researcher.tools as tools_module
from agents.web_researcher.config import LIMITS
from agents.web_researcher.graph import research_web
from agents.web_researcher.sources import NEWS_SOURCES
from models import Candidate, Source, SourcePolicy
from shared.errors import LLMInvocationError, NoSourcesError, SearchUnavailableError
from unit_tests.agents.scripted import ScriptedModel

QUESTION = "What is happening in Sudan?"
PAGE = "https://bbc.com/sudan"
FINDINGS = "Talks stalled."
NEWS_SEARCHES = 4
NEWS_PAGES = 16
NEWS_MODEL_CALLS = 14
URLS_PER_CALL = 5


class FakeWeb:
    """Search returns `results_per_query` new pages; every page reads."""

    def __init__(self, results_per_query: int = 1) -> None:
        self.results_per_query = results_per_query
        self.searches: list[tuple[str, SourcePolicy]] = []
        self.failing = False

    async def search(self, query: str, policy: SourcePolicy) -> list[Candidate]:
        self.searches.append((query, policy))
        if self.failing:
            raise SearchUnavailableError("down")
        first = (len(self.searches) - 1) * self.results_per_query
        return [
            Candidate("t", page_url(first + number), "bbc.com")
            for number in range(self.results_per_query)
        ]

    async def fetch(
        self, candidates: list[Candidate], policy: SourcePolicy
    ) -> list[Source]:
        return [Source(c.title, c.url, "Article text.") for c in candidates]


def page_url(number: int) -> str:
    return PAGE if number == 0 else f"{PAGE}-{number}"


def call(name: str, args: dict[str, Any], number: int = 0) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args, "id": f"call-{number}"}],
    )


def search(queries: list[str], number: int = 0) -> AIMessage:
    return call("search", {"queries": queries}, number)


def read(urls: list[str], number: int = 0) -> AIMessage:
    return call("read", {"urls": urls}, number)


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> FakeWeb:
    fake = FakeWeb()
    monkeypatch.setattr(tools_module, "search_allowlisted", fake.search)
    monkeypatch.setattr(tools_module, "fetch_sources", fake.fetch)
    return fake


def script(monkeypatch: pytest.MonkeyPatch, responses: list[Any]) -> ScriptedModel:
    model = ScriptedModel(responses=responses)
    monkeypatch.setattr(graph_module, "build_model", lambda: model)
    return model


@pytest.mark.anyio
async def test_research_returns_the_pages_read_and_the_findings(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """The specialist reads the whole pages; the orchestrator reads the short findings."""
    # Arrange
    script(
        monkeypatch,
        [search(["Sudan talks"]), read([PAGE], 1), AIMessage(FINDINGS)],
    )

    # Act
    research = await research_web(QUESTION, "news", lambda _: None)

    # Assert
    assert [page.url for page in research.pages] == [PAGE]
    assert research.findings == FINDINGS
    assert (research.searches, research.failed_searches, research.timed_out) == (
        1,
        0,
        False,
    )


@pytest.mark.anyio
async def test_a_news_search_reads_the_whole_news_list(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """The news list is searched as one, with the question as the model wrote it."""
    # Arrange
    script(
        monkeypatch,
        [search(["Sudan talks"]), read([PAGE], 1), AIMessage(FINDINGS)],
    )

    # Act
    await research_web(QUESTION, "news", lambda _: None)

    # Assert
    assert web.searches == [("Sudan talks", NEWS_SOURCES)]


@pytest.mark.anyio
async def test_the_news_researcher_stops_searching_after_four_searches(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """Every search is a paid Brave request against one question's budget."""
    # Arrange
    queries = [f"query {number}" for number in range(NEWS_SEARCHES + 1)]
    script(
        monkeypatch,
        [search(queries), read([PAGE], 1), AIMessage(FINDINGS)],
    )

    # Act
    research = await research_web(QUESTION, "news", lambda _: None)

    # Assert
    assert len(web.searches) == NEWS_SEARCHES
    assert research.searches == NEWS_SEARCHES


@pytest.mark.anyio
async def test_the_news_researcher_reads_at_most_sixteen_pages(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """Every page is resent to the model and the specialist, so the cap bounds the cost."""
    # Arrange
    web.results_per_query = URLS_PER_CALL
    urls = [page_url(number) for number in range(NEWS_PAGES + URLS_PER_CALL - 1)]
    reads = [
        read(urls[start : start + URLS_PER_CALL], start)
        for start in range(0, len(urls), URLS_PER_CALL)
    ]
    queries = [f"query {number}" for number in range(NEWS_SEARCHES)]
    script(monkeypatch, [search(queries), *reads, AIMessage(FINDINGS)])

    # Act
    research = await research_web(QUESTION, "news", lambda _: None)

    # Assert
    assert len(research.pages) == NEWS_PAGES


@pytest.mark.anyio
async def test_a_researcher_that_never_finishes_is_stopped_and_keeps_its_pages(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """A model that keeps calling tools must not spend without end."""
    # Arrange
    reads = [read([PAGE], number) for number in range(1, NEWS_MODEL_CALLS)]
    model = script(monkeypatch, [search(["Sudan talks"]), *reads])

    # Act
    research = await research_web(QUESTION, "news", lambda _: None)

    # Assert
    assert len(model.prompts) == NEWS_MODEL_CALLS
    assert [page.url for page in research.pages] == [PAGE]
    assert (
        research.findings
        == "Research stopped at its model call limit; 1 pages were read."
    )


@pytest.mark.anyio
async def test_forecaster_research_past_its_time_limit_keeps_the_pages_read(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """A slow run still has writing to forecast from, and the answer says it was cut."""
    # Arrange
    monkeypatch.setitem(
        LIMITS,
        "forecasters",
        dataclasses.replace(LIMITS["forecasters"], wall_seconds=0.2),
    )
    forecaster_search = call(
        "search", {"forecaster": "gabuev", "queries": ["Russia China"]}
    )
    script(monkeypatch, [forecaster_search, read([PAGE], 1), None])

    # Act
    research = await research_web(QUESTION, "forecasters", lambda _: None)

    # Assert
    assert [page.url for page in research.pages] == [PAGE]
    assert research.timed_out
    assert research.findings == "Research stopped at its time limit; 1 pages were read."


@pytest.mark.anyio
async def test_a_researcher_that_stops_before_reading_is_sent_back_to_read(
    monkeypatch: pytest.MonkeyPatch,
    web: FakeWeb,
    phoenix_spans: InMemorySpanExporter,
) -> None:
    """A live forecast failed after nine searches because the model never read a
    result, though there were results to read."""
    # Arrange
    model = script(
        monkeypatch,
        [
            search(["Sudan talks"]),
            AIMessage("I found some pages."),
            read([PAGE], 1),
            AIMessage(FINDINGS),
        ],
    )

    # Act
    research = await research_web(QUESTION, "news", lambda _: None)

    # Assert
    assert [page.url for page in research.pages] == [PAGE]
    assert research.findings == FINDINGS
    assert "read" in model.prompts[2][-1].text
    (span,) = [
        s for s in phoenix_spans.get_finished_spans() if s.name == "web_research"
    ]
    assert dict(span.attributes or {})["research.sent_back_to_read"] is True


@pytest.mark.anyio
async def test_the_researcher_is_told_todays_date(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """A model guesses the year from its training data, so "this year" searched
    for the wrong one. The date is in the message, not in the cached prompt."""
    # Arrange
    monkeypatch.setattr(graph_module, "get_utc_today", lambda: date(2026, 12, 23))
    model = script(
        monkeypatch, [search(["Sudan talks"]), read([PAGE], 1), AIMessage(FINDINGS)]
    )

    # Act
    await research_web(QUESTION, "news", lambda _: None)

    # Assert
    system, asked = model.prompts[0]
    assert asked.text == "Today is 2026-12-23.\n\nWhat is happening in Sudan?"
    assert "2026-12-23" not in system.text


@pytest.mark.anyio
async def test_the_reminder_to_read_does_not_get_past_the_model_call_limit(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """The reminder jumps back to the model, and once skipped the counter on its
    way, so a run made one call more than its budget."""
    # Arrange
    monkeypatch.setitem(
        LIMITS, "news", dataclasses.replace(LIMITS["news"], max_model_calls=2)
    )
    model = script(
        monkeypatch,
        [search(["Sudan talks"]), AIMessage("I found some pages."), read([PAGE], 1)],
    )

    # Act + Assert
    with pytest.raises(NoSourcesError):
        await research_web(QUESTION, "news", lambda _: None)
    assert len(model.prompts) == 2


@pytest.mark.anyio
async def test_research_that_reads_nothing_is_a_missing_sources_error(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """With no page there is nothing to cite, so the turn must not be answered.
    The model is sent back to read once, never twice."""
    # Arrange
    model = script(
        monkeypatch,
        [
            search(["Sudan talks"]),
            AIMessage("Nothing to read."),
            AIMessage("Still nothing."),
        ],
    )

    # Act + Assert
    with pytest.raises(NoSourcesError):
        await research_web(QUESTION, "news", lambda _: None)
    assert len(model.prompts) == 3


@pytest.mark.anyio
async def test_research_whose_every_search_failed_is_a_search_outage(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """An outage must be reported as one, not as a question nobody wrote about."""
    # Arrange
    web.failing = True
    script(monkeypatch, [search(["Sudan talks"]), AIMessage("Search failed.")])

    # Act + Assert
    with pytest.raises(SearchUnavailableError):
        await research_web(QUESTION, "news", lambda _: None)


@pytest.mark.anyio
async def test_one_failed_search_of_two_is_not_a_search_outage(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """Search worked, so the user is told that nothing usable was found, not to
    come back when the service is up."""

    # Arrange
    async def fail_the_first(query: str, policy: SourcePolicy) -> list[Candidate]:
        web.failing = query == "first"
        return await web.search(query, policy)

    monkeypatch.setattr(tools_module, "search_allowlisted", fail_the_first)
    script(
        monkeypatch,
        [search(["first", "second"]), AIMessage("None."), AIMessage("None.")],
    )

    # Act + Assert
    with pytest.raises(NoSourcesError):
        await research_web(QUESTION, "news", lambda _: None)


@pytest.mark.anyio
async def test_a_researcher_that_never_searches_found_no_sources(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """No search failed because none ran, which is no outage either."""
    # Arrange
    script(monkeypatch, [AIMessage("I know this already.")])

    # Act + Assert
    with pytest.raises(NoSourcesError):
        await research_web(QUESTION, "news", lambda _: None)
    assert web.searches == []


@pytest.mark.anyio
async def test_a_model_failure_is_an_llm_error(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """A provider failure ends the turn with its status instead of a partial answer."""
    # Arrange
    script(monkeypatch, [RuntimeError("provider down")])

    # Act + Assert
    with pytest.raises(LLMInvocationError):
        await research_web(QUESTION, "news", lambda _: None)


@pytest.mark.anyio
async def test_findings_the_provider_cut_off_are_an_llm_error(
    monkeypatch: pytest.MonkeyPatch, web: FakeWeb
) -> None:
    """Half the findings would send the orchestrator on with half the picture."""
    # Arrange
    cut = AIMessage("Talks st", response_metadata={"finish_reason": "length"})
    script(monkeypatch, [search(["Sudan talks"]), read([PAGE], 1), cut])

    # Act + Assert
    with pytest.raises(LLMInvocationError):
        await research_web(QUESTION, "news", lambda _: None)


@pytest.mark.anyio
async def test_the_research_span_records_what_the_run_spent(
    monkeypatch: pytest.MonkeyPatch,
    web: FakeWeb,
    phoenix_spans: InMemorySpanExporter,
) -> None:
    """A Phoenix trace alone must say what was searched, read and cut short."""
    # Arrange
    script(
        monkeypatch,
        [search(["Sudan talks"]), read([PAGE], 1), AIMessage(FINDINGS)],
    )

    # Act
    await research_web(QUESTION, "news", lambda _: None)

    # Assert
    (span,) = [
        s for s in phoenix_spans.get_finished_spans() if s.name == "web_research"
    ]
    attributes = dict(span.attributes or {})
    assert {
        key: attributes[key]
        for key in (
            "research.list",
            "research.searches_used",
            "research.search_cap",
            "research.sources_read",
            "research.source_cap",
            "research.time_limit_hit",
            "research.model_call_limit_hit",
        )
    } == {
        "research.list": "news",
        "research.searches_used": 1,
        "research.search_cap": NEWS_SEARCHES,
        "research.sources_read": 1,
        "research.source_cap": NEWS_PAGES,
        "research.time_limit_hit": False,
        "research.model_call_limit_hit": False,
    }
