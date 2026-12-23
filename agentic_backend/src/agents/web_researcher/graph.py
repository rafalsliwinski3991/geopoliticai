"""`web_researcher`: an agent that searches one source list and reads its pages."""

from __future__ import annotations

import logging
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelCallLimitMiddleware,
    hook_config,
)
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langgraph.runtime import Runtime
from langgraph.types import StreamWriter

from agents.capped_run import invoke_capped
from agents.web_researcher.config import RESEARCH_LLM_SETTINGS
from agents.web_researcher.prompts import SYSTEM_PROMPTS
from agents.web_researcher.state import Research, ResearchRun
from agents.web_researcher.tools import build_tools
from services.llm import build_openrouter_model, require_finished
from shared.clock import get_utc_today
from shared.errors import LLMInvocationError, NoSourcesError, SearchUnavailableError
from shared.tracing import start_span

RESEARCH_FAILED_MESSAGE = "The research failed."
STOPPED_FINDINGS = "Research stopped at its {reason}; {pages} pages were read."
TIME_LIMIT = "time limit"
CALL_LIMIT = "model call limit"
READ_REMINDER = (
    "You have read no page yet. Call `read` on the most relevant results, "
    "then write your findings."
)
logger = logging.getLogger(__name__)


def build_model() -> BaseChatModel:
    """Return the researcher's model."""
    return build_openrouter_model(RESEARCH_LLM_SETTINGS)


class ReadBeforeFinishing(AgentMiddleware[AgentState[Any]]):
    """Send a researcher that found results but read none back to read, once."""

    def __init__(self, run: ResearchRun) -> None:
        """Watch this run's results and pages."""
        super().__init__()
        self.run = run

    @hook_config(can_jump_to=["model"])
    async def aafter_model(
        self, state: AgentState[Any], runtime: Runtime[None]
    ) -> dict[str, Any] | None:
        """Return the reminder when the model is about to stop too early."""
        reply = state["messages"][-1]
        if (
            getattr(reply, "tool_calls", None)
            or self.run.sent_back_to_read
            or self.run.pages
            or not self.run.candidates
        ):
            return None
        self.run.sent_back_to_read = True
        return {"messages": [HumanMessage(READ_REMINDER)], "jump_to": "model"}


def build_agent(run: ResearchRun) -> Any:
    """Construct the agent for one run; its tools close over the run's budget."""
    # `after_model` hooks run last to first: the counter must come after the
    # reminder here, or the reminder's jump would skip counting that call.
    middleware: list[AgentMiddleware[Any, Any]] = [
        ReadBeforeFinishing(run),
        ModelCallLimitMiddleware(
            run_limit=run.limits.max_model_calls, exit_behavior="error"
        ),
    ]
    return create_agent(
        build_model(),
        build_tools(run),
        system_prompt=SYSTEM_PROMPTS[run.source_list],
        middleware=middleware,
        name="web_researcher",
    )


async def _run_agent(run: ResearchRun, question: str) -> tuple[str, str]:
    """Return the agent's findings, and which limit ended it early ("" if none).

    A run a limit ends has no findings, only the pages its tools recorded.
    """
    # In the message, so the system prompt stays the same and cached.
    message = f"Today is {get_utc_today().isoformat()}.\n\n{question}"
    try:
        result, timed_out = await invoke_capped(
            build_agent(run),
            {"messages": [HumanMessage(message)]},
            limit_seconds=run.limits.wall_seconds,
            failure=RESEARCH_FAILED_MESSAGE,
        )
    except LLMInvocationError as exc:
        if not isinstance(exc.__cause__, ModelCallLimitExceededError):
            raise
        return "", CALL_LIMIT
    if timed_out:
        return "", TIME_LIMIT
    reply = result["messages"][-1]
    require_finished(reply)
    return str(reply.text), ""


async def research_web(
    question: str, source_list: str, writer: StreamWriter
) -> Research:
    """Research `question` on one source list; return what was read.

    Raises `SearchUnavailableError` when every search failed and
    `NoSourcesError` when nothing readable was found.
    """
    run = ResearchRun(source_list, writer)
    findings, stopped = "", ""
    with start_span("web_research") as span:
        try:
            findings, stopped = await _run_agent(run, question)
        finally:
            span.set_attributes(
                {
                    "research.list": source_list,
                    "research.model": RESEARCH_LLM_SETTINGS.model,
                    "research.searches_used": run.searches,
                    "research.search_cap": run.limits.max_searches,
                    "research.failed_searches": run.failed_searches,
                    "research.empty_searches": run.empty_searches,
                    "research.sources_read": len(run.pages),
                    "research.source_cap": run.limits.max_pages,
                    "research.unreadable_pages": run.unreadable_pages,
                    "research.search_budget_hit": run.searches
                    >= run.limits.max_searches,
                    "research.source_budget_hit": len(run.pages)
                    >= run.limits.max_pages,
                    "research.time_limit_hit": stopped == TIME_LIMIT,
                    "research.model_call_limit_hit": stopped == CALL_LIMIT,
                    "research.sent_back_to_read": run.sent_back_to_read,
                    "research.forecasters_searched": len(run.forecasters_searched),
                    "research.forecasters": sorted(run.forecasters_searched),
                    "research.search_concurrency": run.limits.max_search_concurrency,
                }
            )
    if not run.pages:
        if run.searches and run.failed_searches == run.searches:
            raise SearchUnavailableError("Every search for this research failed.")
        raise NoSourcesError("No readable page on this question was found.")
    logger.info(
        "research (%s): %d searches (%d failed), %d pages%s",
        source_list,
        run.searches,
        run.failed_searches,
        len(run.pages),
        f"; stopped at its {stopped}" if stopped else "",
    )
    return Research(
        pages=list(run.pages.values()),
        findings=findings
        or (
            STOPPED_FINDINGS.format(reason=stopped, pages=len(run.pages))
            if stopped
            else ""
        ),
        searches=run.searches,
        failed_searches=run.failed_searches,
        timed_out=stopped == TIME_LIMIT,
    )
