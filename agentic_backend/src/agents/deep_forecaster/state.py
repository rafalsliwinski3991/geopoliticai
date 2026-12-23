"""What a forecast carries between its steps.

`ForecastState` is the graph's typed state (brainstorm design principle 2):
each step returns a partial update and never mutates it. `ForecastRun` is the
graph's run context (`Runtime.context`): the step the forecast is in, which
`forecast()` names if the wall cap ends it. `ResearchOutcome` is how research
went, which the answer reports. State here is what LangGraph channels carry
between nodes; `ForecastRun` is a mutable work context bound to one invocation
and never written back into the graph (review thread, #142). The drafter's and
council's message models live in `models.py`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime

from langgraph.types import StreamWriter
from typing_extensions import NotRequired, TypedDict

from agents.deep_forecaster.consts.progress import PROGRESS_NODE
from agents.deep_forecaster.models import Analysis, Ballot, Claim, Language, Verdict
from models import Source
from shared.frames import ProgressFrame

logger = logging.getLogger(__name__)


def _utc_today() -> date:
    """Return today's date in UTC, the day a forecast is made."""
    return datetime.now(UTC).date()


@dataclass(frozen=True)
class ClaimTally:
    """The final round's count for one claim (Q7)."""

    claim: int
    verdict: Verdict
    votes_for: int
    against: int
    unsure: int
    voting: int


@dataclass(frozen=True)
class ResearchOutcome:
    """How research ended, which the answer's evidence line reports.

    A failed search and the time box are not errors (user decision
    2026-09-30): the forecast continues on what was read, and the answer
    says so instead of reading as a full research step.
    """

    searches: int
    failed_searches: int
    timed_out: bool


class ForecastState(TypedDict):
    """One forecast's state. The first four keys are input; each step adds its own."""

    question: str
    # The language of the user's message, which the orchestrator names.
    language: Language
    sources: list[Source]
    research: ResearchOutcome
    claims: NotRequired[list[Claim]]
    # Keyed by member number (1-7). A member missing from round 1 was dropped;
    # one missing from round 2 keeps its round-1 ballot (`council.final_ballots`).
    ballots_round_1: NotRequired[dict[int, Ballot]]
    ballots_round_2: NotRequired[dict[int, Ballot]]
    # Written by `tally`: each member's latest ballot (`council.final_ballots`),
    # which `write_analysis` and `verify` read instead of rebuilding it.
    final_ballots: NotRequired[dict[int, Ballot]]
    tally: NotRequired[list[ClaimTally]]
    analysis: NotRequired[Analysis]
    # Set by `verify` on the analysis's first defect and read by the writer's
    # one rewrite (brainstorm 2026Oct16 Q8); its presence means the rewrite
    # is spent. Written by code, never by a model.
    feedback: NotRequired[str]
    answer: NotRequired[str]


@dataclass
class ForecastRun:
    """The graph's run context: the step the forecast is in, and its "today".

    `today` is the forecast's as-of date: always the UTC date in the app; tests
    pin it (`PinnedRun`) so claim deadlines never age.
    """

    step: str = ""
    today: date = field(default_factory=_utc_today)

    def enter(self, label: str, writer: StreamWriter) -> None:
        """Record the step `label` names, log it, and announce it; `label` is a progress const."""
        self.step = label.removesuffix("...")
        logger.info("forecast step: %s", self.step)
        writer(ProgressFrame(node=PROGRESS_NODE, label=label))
