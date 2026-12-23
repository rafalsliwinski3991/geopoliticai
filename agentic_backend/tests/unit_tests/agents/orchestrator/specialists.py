"""Fakes for the three things the orchestrator's tools call."""

from __future__ import annotations

import importlib
import itertools
from dataclasses import dataclass, field
from typing import Any

import pytest
from langchain_core.messages import AIMessage

from agents.deep_forecaster.state import ResearchOutcome
from agents.web_researcher.state import Research
from models import Source

agent_module: Any = importlib.import_module("agents.orchestrator.agent")
researcher_tool: Any = importlib.import_module(
    "agents.orchestrator.tools.web_researcher"
)
expert_tool: Any = importlib.import_module("agents.orchestrator.tools.expert")
forecaster_tool: Any = importlib.import_module(
    "agents.orchestrator.tools.deep_forecaster"
)

NEWS_PAGE = Source("News", "https://bbc.com/a", "News text.")
FORECASTER_PAGE = Source("Essay", "https://fiia.fi/a", "Essay text.")
EXPERT_ANSWER = "Expert says [BBC](https://bbc.com/a)."
FORECAST_ANSWER = "Forecast: 5 of 7 for [FIIA](https://fiia.fi/a)."
SEARCHES = 3
FAILED_SEARCHES = 1
_call_ids = itertools.count()


def call(name: str, **args: Any) -> AIMessage:
    """Return an orchestrator reply that calls one tool."""
    return calls((name, args))


def calls(*requested: tuple[str, dict[str, Any]], text: str = "") -> AIMessage:
    """Return an orchestrator reply with `text` and these tool calls."""
    return AIMessage(
        content=text,
        tool_calls=[
            {
                "name": name,
                "args": args,
                "id": f"call-{next(_call_ids)}",
                "type": "tool_call",
            }
            for name, args in requested
        ],
    )


def research_news(question: str = "q") -> AIMessage:
    return call("web_researcher", question=question, sources="news")


def research_forecasters(question: str = "q") -> AIMessage:
    return call("web_researcher", question=question, sources="forecasters")


def ask_expert(question: str = "q") -> AIMessage:
    return call("expert", question=question)


def ask_forecaster(question: str = "q", language: str = "en") -> AIMessage:
    return call(
        "deep_forecaster", question=question, asked_with="forecast", language=language
    )


@dataclass
class FakeSpecialists:
    """Records what each tool asked for; a set `*_error` is raised instead."""

    pages: dict[str, list[Source]] = field(
        default_factory=lambda: {
            "news": [NEWS_PAGE],
            "forecasters": [FORECASTER_PAGE],
        }
    )
    research_error: Exception | None = None
    expert_error: Exception | None = None
    forecast_error: Exception | None = None
    researched: list[tuple[str, str]] = field(default_factory=list)
    written: list[tuple[str, list[Source]]] = field(default_factory=list)
    forecasts: list[tuple[str, list[Source], ResearchOutcome]] = field(
        default_factory=list
    )
    languages: list[str] = field(default_factory=list)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(researcher_tool, "research_web", self.research_web)
        monkeypatch.setattr(expert_tool, "write_expert_answer", self.write)
        monkeypatch.setattr(forecaster_tool, "forecast", self.forecast)

    async def research_web(
        self, question: str, source_list: str, writer: Any
    ) -> Research:
        self.researched.append((question, source_list))
        if self.research_error is not None:
            raise self.research_error
        return Research(
            pages=self.pages[source_list],
            findings=f"Findings from {source_list}.",
            searches=SEARCHES,
            failed_searches=FAILED_SEARCHES,
            timed_out=False,
        )

    async def write(self, question: str, pages: list[Source]) -> str:
        self.written.append((question, pages))
        if self.expert_error is not None:
            raise self.expert_error
        return EXPERT_ANSWER

    async def forecast(
        self,
        question: str,
        pages: list[Source],
        research: ResearchOutcome,
        language: str,
    ) -> str:
        self.forecasts.append((question, pages, research))
        self.languages.append(language)
        if self.forecast_error is not None:
            raise self.forecast_error
        return FORECAST_ANSWER
