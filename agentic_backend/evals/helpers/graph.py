"""Graph-running helpers shared by the evals: recorded pages, messages, and specialists."""

from __future__ import annotations

import importlib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from typing import Any
from unittest.mock import patch

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage

from agents.web_researcher.consts.forecasters import FORECASTERS
from agents.web_researcher.state import Research
from models import Candidate, Source, SourcePolicy

# Each tool module imports the work it calls by name, so that is where it is
# patched. The package's attribute of the same name is the tool itself.
TOOLS_MODULE = "agents.orchestrator.tools"
RESEARCHER_TOOLS_MODULE = "agents.web_researcher.tools"
# The two roles a dataset conversation may hold, and the message each becomes.
MESSAGE_TYPES: dict[str, type[HumanMessage] | type[AIMessage]] = {
    "user": HumanMessage,
    "assistant": AIMessage,
}
# What the stand-in specialists answer. The orchestrator rewrites these, and the
# eval checks that their links and vote counts reach the final answer.
# It names the question, or the orchestrator rightly refuses to cite off-topic text.
EXPERT_ANSWER = (
    "Two outlets address the question “{question}” and disagree. One reports that "
    "the matter is still open "
    "[Recorded outlet](https://recorded.example/open). The other reports that a "
    "decision has already been taken [Another outlet](https://recorded.example/decided)."
)
_VOTES = (
    ("ACCEPTED", "5 of 7 voted for, 1 against, 1 unsure.", "ffffauf"),
    ("REJECTED", "2 of 7 voted for, 4 against, 1 unsure.", "faaauaf"),
    ("UNRESOLVED", "3 of 7 voted for, 3 against, 1 unsure.", "fafaufa"),
)
_STANCES = {"f": "for", "a": "against", "u": "unsure"}
FORECAST_ANSWER = "## How the council voted\n\nMembers voting: 7 of 7." + "".join(
    f"\n\n### Claim {claim}: {verdict}\n{tally}\n\n"
    + "\n".join(
        f"- Member {member}: {_STANCES[vote]} — Recorded reason {claim}.{member}. "
        f"([Source {claim}](https://recorded.example/source-{claim}))"
        for member, vote in enumerate(votes, start=1)
    )
    for claim, (verdict, tally, votes) in enumerate(_VOTES, start=1)
)


def load_sources(raw: Sequence[dict[str, Any]]) -> list[Source]:
    """Build recorded sources from dataset JSON; `author` is optional."""
    return [
        Source(
            title=item["title"],
            url=item["url"],
            text=item["text"],
            author=item.get("author", ""),
        )
        for item in raw
    ]


def load_messages(raw: Sequence[Mapping[str, str]]) -> list[AnyMessage]:
    """Build chat messages from dataset JSON: `{"role": "user" | "assistant", "content": str}`."""
    messages: list[AnyMessage] = []
    for item in raw:
        message_type = MESSAGE_TYPES.get(item["role"])
        if message_type is None:
            raise ValueError(
                f"unknown message role {item['role']!r}: use user or assistant"
            )
        messages.append(message_type(item["content"]))
    return messages


@contextmanager
def record_specialists(
    asked: dict[str, str], pages: Sequence[Source] = ()
) -> Iterator[None]:
    """Stand in for the orchestrator's three tools' work and record their questions.

    The orchestrator eval judges routing, so nothing is searched and no
    specialist model runs. `asked` gets the question each one was handed,
    keyed by the researcher's source list or the specialist's name. `pages` are
    what the researcher reads, its findings their text; without them it reads
    one page about the question.
    """

    async def research_web(question: str, source_list: str, writer: Any) -> Research:
        asked[source_list] = question
        read = list(pages) or [
            Source(
                "Recorded page",
                "https://recorded.example/",
                f"One page was read about: {question}",
            )
        ]
        return Research(
            pages=read,
            findings="\n\n".join(page.text for page in read),
            searches=1,
            failed_searches=0,
            timed_out=False,
        )

    async def write_expert_answer(question: str, pages: list[Source]) -> str:
        asked["expert"] = question
        return EXPERT_ANSWER.format(question=question)

    async def forecast(
        question: str, pages: list[Source], research: Any, language: str
    ) -> str:
        asked["deep_forecaster"] = question
        return FORECAST_ANSWER

    stubs = (
        ("web_researcher", "research_web", research_web),
        ("expert", "write_expert_answer", write_expert_answer),
        ("deep_forecaster", "forecast", forecast),
    )
    with ExitStack() as stack:
        for module, name, stub in stubs:
            target = importlib.import_module(f"{TOOLS_MODULE}.{module}")
            stack.enter_context(patch.object(target, name, stub))
        yield


@contextmanager
def replay_web(pages: Sequence[Source], searched: set[str]) -> Iterator[None]:
    """Stand in for Brave and the page fetches: every search finds all of `pages`.

    `searched` gets the id of each forecaster whose sites were searched.
    """
    pages_by_url = {page.url: page for page in pages}

    async def search_allowlisted(query: str, policy: SourcePolicy) -> list[Candidate]:
        searched.update(
            forecaster.id
            for forecaster in FORECASTERS
            if forecaster.domains == policy.allowed_domains
        )
        return [Candidate(page.title, page.url, "recorded.example") for page in pages]

    async def fetch_sources(
        candidates: Sequence[Candidate], policy: SourcePolicy
    ) -> list[Source]:
        return [pages_by_url[candidate.url] for candidate in candidates]

    target = importlib.import_module(RESEARCHER_TOOLS_MODULE)
    with (
        patch.object(target, "search_allowlisted", search_allowlisted),
        patch.object(target, "fetch_sources", fetch_sources),
    ):
        yield


def dump_sources(sources: Sequence[Source]) -> list[dict[str, str]]:
    """Write sources as dataset JSON, the shape `load_sources` reads."""
    return [asdict(source) for source in sources]
