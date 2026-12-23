"""What one research run spends and reads, and what it hands back."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from langgraph.types import StreamWriter

from agents.web_researcher.config import LIMITS, ResearchLimits
from agents.web_researcher.consts.progress import PROGRESS_NODE
from agents.web_researcher.sources import SOURCE_LISTS
from models import Candidate, Source, SourcePolicy
from services.page_reader import FETCH_CONCURRENCY
from shared.frames import ProgressFrame


@dataclass(frozen=True)
class Research:
    """One run's result: the whole pages for a specialist, short findings for the orchestrator.

    A failed search and a time limit are not errors: the answer is written from
    what was read.
    """

    pages: list[Source]
    findings: str
    searches: int
    failed_searches: int
    timed_out: bool


@dataclass
class ResearchRun:
    """One run's budget and everything its tools read.

    Built per call, so the tools are closures over their own record. `pages`
    keeps read order, which numbers the sources for every later step.
    """

    source_list: str
    writer: StreamWriter
    searches: int = 0
    failed_searches: int = 0
    empty_searches: int = 0
    unreadable_pages: int = 0
    # Set once, when the model tried to stop with results and no page read.
    sent_back_to_read: bool = False
    # Reads in flight: counted against `max_pages` before the fetch awaits, so
    # parallel reads cannot overshoot the cap.
    reserved: int = 0
    forecasters_searched: set[str] = field(default_factory=set)
    candidates: dict[str, Candidate] = field(default_factory=dict)
    pages: dict[str, Source] = field(default_factory=dict)
    # One in-flight read per URL: a second concurrent call waits, then finds
    # the page recorded.
    read_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    search_gate: asyncio.Semaphore = field(init=False)
    # `fetch_sources` bounds one call's own candidates only, so without this a
    # batch read would put `MAX_BATCH` GETs on one site at once.
    read_gate: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(FETCH_CONCURRENCY)
    )

    def __post_init__(self) -> None:
        """Size the search gate from this list's budget."""
        self.search_gate = asyncio.Semaphore(self.limits.max_search_concurrency)

    @property
    def limits(self) -> ResearchLimits:
        """Return this list's budget."""
        return LIMITS[self.source_list]

    @property
    def policy(self) -> SourcePolicy:
        """Return what this list searches and accepts."""
        return SOURCE_LISTS[self.source_list]

    def room_left(self) -> int:
        """Return how many more pages may be read, counting reads in flight."""
        return self.limits.max_pages - len(self.pages) - self.reserved

    def lock_for(self, url: str) -> asyncio.Lock:
        """Return the read lock for `url`, creating it on first use."""
        return self.read_locks.setdefault(url, asyncio.Lock())

    def progress(self, label: str) -> None:
        """Emit one progress frame; `label` must be code-produced (see consts)."""
        self.writer(ProgressFrame(node=PROGRESS_NODE, label=label))
