"""The researcher's `search` and `read` tools over one `ResearchRun`.

- `search` runs up to `MAX_BATCH` queries at once. On the news list a query
  searches every outlet; on the forecasters list it searches one forecaster's
  own domains, with their name prefixed. The searches are spent before any
  request starts, so parallel calls cannot overshoot the budget; a failed one is
  a message.
- `read` reads up to `MAX_BATCH` pages a search in this run returned, all at
  once, and shows each page's own byline and at most `MAX_SHOWN_CHARS` of its
  text. The whole page is recorded.

The allow-list is enforced twice: by `search_allowlisted` on the policy
searched and by `fetch_sources`' own check. A model can never make the service
fetch an arbitrary URL.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from dataclasses import replace
from urllib.parse import urlsplit

from langchain_core.tools import BaseTool, tool

from agents.web_researcher.config import MAX_BATCH, MAX_SHOWN_CHARS
from agents.web_researcher.consts.forecasters import FORECASTERS_BY_ID, Forecaster
from agents.web_researcher.consts.progress import (
    READ_PROGRESS_LABEL,
    SEARCH_PROGRESS_LABELS,
)
from agents.web_researcher.sources import FORECASTER_SOURCES
from agents.web_researcher.state import ResearchRun
from models import Candidate, Source, SourcePolicy
from services.page_reader import fetch_sources
from services.web_search import search_allowlisted
from shared.errors import SearchUnavailableError
from shared.tracing import start_span

UNKNOWN_FORECASTER_MESSAGE = "Unknown forecaster id. Use one of: {ids}."
EMPTY_QUERY_MESSAGE = "Every query was empty. Search again with focused queries."
EMPTY_URLS_MESSAGE = "No URLs were given. Pass URLs `search` returned."
NO_SEARCHES_LEFT_MESSAGE = (
    "No searches left. Do not search again; return your findings."
)
NO_RESULTS_MESSAGE = "No results on these sites for that query."
QUERY_HEADER = "Query: {query}"
URL_HEADER = "URL: {url}"
NOT_RUN_BATCH_MESSAGE = "Not run (at most {cap} queries per call): {queries}"
NOT_RUN_BUDGET_MESSAGE = "Not run (no searches left): {queries}"
NOT_READ_BATCH_MESSAGE = "Not read (at most {cap} URLs per call): {urls}"
SHOWN_CUT_NOTE = (
    "[First {shown:,} of {total:,} characters shown; the whole page is recorded.]"
)
UNKNOWN_URL_MESSAGE = "Only URLs returned by `search` in this research can be read."
UNREADABLE_MESSAGE = "That page could not be fetched or had no usable article text."
NO_SOURCES_LEFT_MESSAGE = (
    "No more sources can be read. Do not read more; return your findings."
)
SEARCH_FAILED_MESSAGE = (
    "That search failed. Try it once more, or continue with what you have."
)
DIRECT_MEDIA_HOSTS = frozenset({"youtube.com", "youtu.be"})
DIRECT_MEDIA_SUFFIXES = (
    ".mp3",
    ".m4a",
    ".wav",
    ".ogg",
    ".mp4",
    ".m4v",
    ".webm",
    ".mov",
    ".m3u8",
)
# A model-written `site:` names a site outside the forecaster's own domains,
# so the search can only come back empty (Phoenix, 2026-10-14: 6 of 21).
SITE_OPERATOR_RE = re.compile(r"-?\bsite:\S*", re.IGNORECASE)
logger = logging.getLogger(__name__)


def forecaster_policy(forecaster: Forecaster) -> SourcePolicy:
    """Return `FORECASTER_SOURCES` narrowed to one forecaster's domains, one batch."""
    return replace(
        FORECASTER_SOURCES,
        allowed_domains=forecaster.domains,
        batches=(forecaster.domains,),
    )


def is_written_candidate(candidate: Candidate) -> bool:
    """Reject direct media URLs without excluding written transcripts."""
    try:
        url = urlsplit(candidate.url)
    except ValueError:
        return False
    host = (url.hostname or "").lower().rstrip(".")
    return not (
        any(
            host == domain or host.endswith("." + domain)
            for domain in DIRECT_MEDIA_HOSTS
        )
        or url.path.lower().endswith(DIRECT_MEDIA_SUFFIXES)
    )


def _shown(source: Source, chars: int | None = None) -> str:
    """Return a recorded source as the tools show it: title, byline, URL, text.

    `chars` cuts the text a batch read shows the model (`MAX_SHOWN_CHARS`);
    the recorded source keeps every character.
    """
    text = source.text
    if chars is not None and len(text) > chars:
        text = f"{text[:chars]}\n{SHOWN_CUT_NOTE.format(shown=chars, total=len(text))}"
    return (
        f"--- SOURCE ---\nTitle: {source.title}\nByline: {source.author or 'none'}\n"
        f"URL: {source.url}\n\n{text}"
    )


def _clean_query(query: str) -> str:
    """Return a model-written query without `site:` operators or extra spaces."""
    return " ".join(SITE_OPERATOR_RE.sub(" ", query).split())


def _render_results(query: str, candidates: list[Candidate] | None) -> str:
    """Return one query's block: its header, then its results, or why there are none."""
    header = QUERY_HEADER.format(query=query)
    if candidates is None:
        return f"{header}\n{SEARCH_FAILED_MESSAGE}"
    if not candidates:
        return f"{header}\n{NO_RESULTS_MESSAGE}"
    return header + "\n" + "\n".join(f"{c.title} | {c.url}" for c in candidates)


def _annotate(url: str, message: str) -> str:
    """Return a message about one URL, headed by the URL it is about."""
    return f"{URL_HEADER.format(url=url)}\n{message}"


def build_tools(run: ResearchRun) -> list[BaseTool]:
    """Return this run's `search` and `read` tools, for its source list."""

    @tool("search")
    async def search_news(queries: list[str]) -> str:
        """Search the news outlets and think tanks with one to five focused queries at once.

        Write the queries in English. Each spends one search from a shared
        budget. Returns each query's results as `title | url` lines. Read
        pages with `read`.
        """
        return await _search(queries, run.policy, prefix="", forecaster=None)

    @tool("search")
    async def search_forecaster(forecaster: str, queries: list[str]) -> str:
        """Search one forecaster's own websites with one to five focused queries at once.

        `forecaster` is an id from your brief. The queries run together, and
        each spends one search from a shared budget. Returns each query's
        results as `title | url` lines. Read pages with `read`.
        """
        profile = FORECASTERS_BY_ID.get(forecaster.strip().lower())
        if profile is None:
            return UNKNOWN_FORECASTER_MESSAGE.format(ids=", ".join(FORECASTERS_BY_ID))
        return await _search(
            queries,
            forecaster_policy(profile),
            prefix=profile.search_name,
            forecaster=profile.id,
        )

    async def _search(
        queries: list[str],
        policy: SourcePolicy,
        *,
        prefix: str,
        forecaster: str | None,
    ) -> str:
        """Spend one search per distinct query and return each query's results."""
        # Model output: a blank query would fail `services.web_search.build_batch_query`
        # and surface as a 503 blaming Brave, and
        # a repeated one would spend a search on results the model has.
        asked = [query for query in dict.fromkeys(map(_clean_query, queries)) if query]
        if not asked:
            return EMPTY_QUERY_MESSAGE
        if run.searches >= run.limits.max_searches:
            return NO_SEARCHES_LEFT_MESSAGE
        batch, over_batch = asked[:MAX_BATCH], asked[MAX_BATCH:]
        room = run.limits.max_searches - run.searches
        taken, over_budget = batch[:room], batch[room:]
        # Spent before any request awaits: the tools are `async`, so calls
        # share one event loop and a parallel call sees this one's spend.
        run.searches += len(taken)
        if forecaster is not None:
            run.forecasters_searched.add(forecaster)
        run.progress(
            SEARCH_PROGRESS_LABELS[run.source_list].format(
                used=run.searches, cap=run.limits.max_searches
            )
        )
        with start_span("search_batch") as span:
            # Known before the gather: a batch the wall cap cancels still
            # records what was searched and what was cut (the searches are
            # already spent).
            span.set_attributes(
                {
                    "search.list": run.source_list,
                    "search.forecaster": forecaster or "",
                    "search.queries_asked": len(queries),
                    "search.queries_run": len(taken),
                    "search.over_batch": len(over_batch),
                    "search.over_budget": len(over_budget),
                }
            )
            found: list[list[Candidate] | None] = []
            try:
                found = list(
                    await asyncio.gather(
                        *(_search_one(policy, prefix, query) for query in taken)
                    )
                )
            finally:
                if found:
                    span.set_attributes(
                        {
                            "search.results": sum(
                                len(c) for c in found if c is not None
                            ),
                            "search.empty": sum(1 for c in found if c == []),
                            "search.failed": sum(1 for c in found if c is None),
                            "search.budget_left": run.limits.max_searches
                            - run.searches,
                        }
                    )
        blocks = [
            _render_results(query, candidates)
            for query, candidates in zip(taken, found, strict=True)
        ]
        if over_batch:
            blocks.append(
                NOT_RUN_BATCH_MESSAGE.format(
                    cap=MAX_BATCH, queries="; ".join(over_batch)
                )
            )
        if over_budget:
            blocks.append(NOT_RUN_BUDGET_MESSAGE.format(queries="; ".join(over_budget)))
        blocks.append(f"Searches left: {run.limits.max_searches - run.searches}.")
        return "\n\n".join(blocks)

    async def _search_one(
        policy: SourcePolicy, prefix: str, query: str
    ) -> list[Candidate] | None:
        """Run one already-spent search; return its candidates, or None when Brave failed.

        A failed search is a message to the model, not an error; `research_web`
        raises the outage when every search failed and nothing was read.
        """
        try:
            async with run.search_gate:
                candidates = await search_allowlisted(
                    f"{prefix} {query}".strip(), policy
                )
        except SearchUnavailableError:
            run.failed_searches += 1
            logger.warning("research search (%s) failed: %s", run.source_list, query)
            return None
        written = [
            candidate for candidate in candidates if is_written_candidate(candidate)
        ]
        if excluded := len(candidates) - len(written):
            with start_span("filter_media_candidates") as span:
                span.set_attribute("search.media_or_invalid_excluded", excluded)
        for candidate in written:
            run.candidates.setdefault(candidate.url, candidate)
        if not written:
            run.empty_searches += 1
        logger.info(
            "research search (%s): %s: %d written candidates",
            run.source_list,
            query,
            len(written),
        )
        return written

    @tool("read")
    async def read_pages(urls: list[str]) -> str:
        """Read one to five pages that `search` returned, all at once.

        Shows each page's byline when it has one, and its text up to a limit.
        Cite each page with exactly the URL shown above it.
        """
        asked = list(dict.fromkeys(urls))
        if not asked:
            return EMPTY_URLS_MESSAGE
        batch, over_batch = asked[:MAX_BATCH], asked[MAX_BATCH:]
        with start_span("read_batch") as span:
            # Known before the gather: a batch the wall cap cancels still
            # records what was asked and how many URLs the batch cap cut
            # (review thread).
            span.set_attributes(
                {
                    "read.urls_asked": len(urls),
                    "read.over_batch": len(over_batch),
                }
            )
            outcomes: list[tuple[str, str, bool]] = []
            try:
                outcomes = list(
                    await asyncio.gather(*(_read_one(url) for url in batch))
                )
            finally:
                if outcomes:
                    counts = Counter(outcome for _, outcome, _ in outcomes)
                    span.set_attributes(
                        {
                            "read.pages_read": counts["read"],
                            "read.already_read": counts["already_read"],
                            "read.unreadable": counts["unreadable"],
                            "read.refused": counts["refused"],
                            "read.no_room": counts["no_room"],
                            "read.cut": sum(1 for _, _, cut in outcomes if cut),
                            "read.room_left": run.room_left(),
                        }
                    )
        blocks = [text for text, _, _ in outcomes]
        if over_batch:
            blocks.append(
                NOT_READ_BATCH_MESSAGE.format(cap=MAX_BATCH, urls="; ".join(over_batch))
            )
        return "\n\n".join(blocks)

    async def _read_one(url: str) -> tuple[str, str, bool]:
        """Read one URL into the run; return what the model sees, the outcome, and whether the shown text was cut.

        The outcome is "read", "already_read", "unreadable", "refused" (an
        unknown URL), or "no_room" — split, because a cap reached
        is a decision the span rule asks for (review thread).
        """
        candidate = run.candidates.get(url)
        if candidate is None:
            return _annotate(url, UNKNOWN_URL_MESSAGE), "refused", False
        async with run.lock_for(url):
            source = run.pages.get(url)
            if source is not None:
                return (
                    _shown(source, MAX_SHOWN_CHARS),
                    "already_read",
                    len(source.text) > MAX_SHOWN_CHARS,
                )
            if run.room_left() <= 0:
                return _annotate(url, NO_SOURCES_LEFT_MESSAGE), "no_room", False
            run.reserved += 1
            try:
                # One gate for every read of the run (see `ResearchRun.read_gate`).
                async with run.read_gate:
                    fetched = await fetch_sources([candidate], run.policy)
            finally:
                run.reserved -= 1
            if not fetched:
                run.unreadable_pages += 1
                return _annotate(url, UNREADABLE_MESSAGE), "unreadable", False
            # Recorded under the URL the model asked for, which is the one
            # it will cite, even when a redirect changed `url`.
            source = replace(fetched[0], url=url)
            run.pages[url] = source
            run.progress(READ_PROGRESS_LABEL.format(count=len(run.pages)))
        return (
            _shown(source, MAX_SHOWN_CHARS),
            "read",
            len(source.text) > MAX_SHOWN_CHARS,
        )

    search = search_forecaster if run.source_list == "forecasters" else search_news
    return [search, read_pages]
