"""Unit tests for `agents.orchestrator.agent`: the orchestrator and its three tools."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from agents.deep_forecaster.state import ResearchOutcome
from agents.orchestrator.agent import build_graph, window_history
from agents.orchestrator.config import HISTORY_WINDOW_MESSAGES, MAX_MODEL_CALLS
from agents.orchestrator.prompts import ORCHESTRATOR_SYSTEM_PROMPT
from agents.orchestrator.state import (
    OrchestratorContext,
    build_initial_orchestrator_state,
)
from models import Source
from shared.errors import LLMInvocationError, NoSourcesError
from unit_tests.agents.orchestrator.specialists import (
    EXPERT_ANSWER,
    FAILED_SEARCHES,
    FORECAST_ANSWER,
    FORECASTER_PAGE,
    NEWS_PAGE,
    SEARCHES,
    FakeSpecialists,
    agent_module,
    ask_expert,
    ask_forecaster,
    call,
    calls,
    research_forecasters,
    research_news,
)
from unit_tests.agents.scripted import ScriptedModel

FINAL = "Final [BBC](https://bbc.com/a)."


@pytest.fixture
def specialists(monkeypatch: pytest.MonkeyPatch) -> FakeSpecialists:
    fake = FakeSpecialists()
    fake.install(monkeypatch)
    return fake


class Conversation:
    """One thread of the real graph, with a scripted orchestrator model."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, replies: list[Any]) -> None:
        self.model = ScriptedModel(responses=replies)
        self.charges: list[str] = []
        monkeypatch.setattr(agent_module, "build_model", lambda: self.model)
        self.graph = build_graph(checkpointer=InMemorySaver())

    async def ask(self, query: str = "q") -> dict[str, Any]:
        state: dict[str, Any] = await self.graph.ainvoke(
            build_initial_orchestrator_state(query),
            {"configurable": {"thread_id": "t-1"}},
            context=OrchestratorContext(charge=self._charge),
        )
        return state

    async def _charge(self, destination: str) -> None:
        self.charges.append(destination)


def recorded(spans: InMemorySpanExporter, key: str) -> list[dict[str, Any]]:
    """Return the attributes of each finished span that recorded `key`, in order."""
    return [
        dict(span.attributes)
        for span in spans.get_finished_spans()
        if span.attributes and key in span.attributes
    ]


def tool_results(state: dict[str, Any]) -> list[str]:
    return [m.text for m in state["messages"] if isinstance(m, ToolMessage)]


@pytest.mark.anyio
async def test_a_greeting_is_answered_without_a_tool_or_a_charge(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """Small talk is free, so nothing may be researched for it."""
    # Arrange
    chat = Conversation(monkeypatch, [AIMessage("Hello!")])

    # Act
    state = await chat.ask("hi")

    # Assert
    assert state["messages"][-1].text == "Hello!"
    assert specialists.researched == []
    assert chat.charges == []
    assert chat.model.prompts[0][0].text == ORCHESTRATOR_SYSTEM_PROMPT


@pytest.mark.anyio
async def test_a_question_is_researched_written_by_the_expert_then_answered(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """The expert writes from the pages the researcher stored, and the
    orchestrator writes the answer the user reads."""
    # Arrange
    chat = Conversation(
        monkeypatch,
        [research_news("in English"), ask_expert("as asked"), AIMessage(FINAL)],
    )

    # Act
    state = await chat.ask()

    # Assert
    assert specialists.researched == [("in English", "news")]
    assert specialists.written == [("as asked", [NEWS_PAGE])]
    assert state["news_pages"] == [NEWS_PAGE]
    assert tool_results(state) == ["Findings from news.", EXPERT_ANSWER]
    assert state["messages"][-1].text == FINAL


@pytest.mark.anyio
async def test_a_question_is_charged_once_when_its_research_starts(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """The research spends the money, so it is paid for first; the expert that
    uses it costs nothing more."""
    # Arrange
    chat = Conversation(monkeypatch, [research_news(), ask_expert(), AIMessage(FINAL)])

    # Act
    await chat.ask()

    # Assert
    assert chat.charges == ["geopolitical"]


@pytest.mark.anyio
async def test_a_forecast_is_charged_at_its_research_and_gets_how_it_went(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """The forecast's evidence line reports failed searches, which only the
    researcher knows."""
    # Arrange
    chat = Conversation(
        monkeypatch,
        [research_forecasters(), ask_forecaster("will it?"), AIMessage(FINAL)],
    )

    # Act
    state = await chat.ask()

    # Assert
    assert chat.charges == ["forecast"]
    assert specialists.forecasts == [
        (
            "will it?",
            [FORECASTER_PAGE],
            ResearchOutcome(SEARCHES, FAILED_SEARCHES, timed_out=False),
        )
    ]
    assert tool_results(state)[-1] == FORECAST_ANSWER


@pytest.mark.anyio
async def test_a_follow_up_reuses_stored_pages_and_charges_the_specialist(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """A follow-up needs no new search, but writing the answer is still paid for."""
    # Arrange
    chat = Conversation(
        monkeypatch,
        [
            research_news(),
            ask_expert(),
            AIMessage(FINAL),
            ask_expert("and next?"),
            AIMessage(FINAL),
        ],
    )
    await chat.ask()
    chat.charges.clear()

    # Act
    await chat.ask("and next?")

    # Assert
    assert specialists.researched == [("q", "news")]
    assert specialists.written[-1] == ("and next?", [NEWS_PAGE])
    assert chat.charges == ["geopolitical"]


@pytest.mark.anyio
async def test_a_forecast_from_stored_pages_is_charged_at_the_forecaster(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """Without this charge, repeating a forecast on stored pages would be free."""
    # Arrange
    chat = Conversation(
        monkeypatch,
        [
            research_forecasters(),
            ask_forecaster(),
            AIMessage(FINAL),
            ask_forecaster(),
            AIMessage(FINAL),
        ],
    )
    await chat.ask()
    chat.charges.clear()

    # Act
    await chat.ask()

    # Assert
    assert chat.charges == ["forecast"]
    assert len(specialists.forecasts) == 2


@pytest.mark.anyio
async def test_a_new_search_replaces_that_lists_pages_and_keeps_the_others(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """Only the latest pages of each list are kept, so a conversation does not
    grow without bound."""
    # Arrange
    newer = Source("Newer", "https://dw.com/b", "Newer text.")
    chat = Conversation(
        monkeypatch,
        [
            research_news(),
            ask_expert(),
            research_forecasters(),
            ask_forecaster(),
            AIMessage(FINAL),
            research_news(),
            ask_expert(),
            AIMessage(FINAL),
        ],
    )
    await chat.ask()
    specialists.pages["news"] = [newer]

    # Act
    state = await chat.ask()

    # Assert
    assert state["news_pages"] == [newer]
    assert state["forecaster_pages"] == [FORECASTER_PAGE]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "ask", [ask_expert, ask_forecaster], ids=["expert", "forecaster"]
)
async def test_a_specialist_without_its_pages_asks_for_research_first(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists, ask: Any
) -> None:
    """With no page of its own list it could only answer from memory, and it
    must not be charged for refusing."""
    # Arrange
    source = "news" if ask is ask_expert else "forecasters"
    research = research_news if ask is ask_expert else research_forecasters
    chat = Conversation(monkeypatch, [ask(), research(), ask(), AIMessage(FINAL)])

    # Act
    state = await chat.ask()

    # Assert
    assert tool_results(state)[0] == (
        f"No {source} pages are stored. "
        f"Call web_researcher with sources='{source}' first."
    )
    assert len(chat.charges) == 1


@pytest.mark.anyio
async def test_an_answer_that_skips_the_research_it_was_told_to_do_fails(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """An orchestrator that ignores the instruction would answer with no source."""
    # Arrange
    chat = Conversation(monkeypatch, [ask_expert(), AIMessage("From memory.")])

    # Act + Assert
    with pytest.raises(LLMInvocationError):
        await chat.ask()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "replies",
    [
        [research_news()],
        [research_forecasters()],
        [research_news(), ask_expert(), research_forecasters()],
    ],
    ids=["news only", "forecasters only", "the second of two lists"],
)
async def test_an_answer_without_the_specialist_its_research_was_for_fails(
    monkeypatch: pytest.MonkeyPatch,
    specialists: FakeSpecialists,
    replies: list[AIMessage],
) -> None:
    """The research was charged as an answer or a forecast the user never got;
    only an error gives that back."""
    # Arrange
    chat = Conversation(monkeypatch, [*replies, AIMessage("From the findings.")])

    # Act + Assert
    with pytest.raises(LLMInvocationError):
        await chat.ask()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("research", "ask"),
    [(research_news, ask_expert), (research_forecasters, ask_forecaster)],
    ids=["news", "forecasters"],
)
async def test_each_list_is_researched_once_per_turn(
    monkeypatch: pytest.MonkeyPatch,
    specialists: FakeSpecialists,
    research: Any,
    ask: Any,
) -> None:
    """A second search of the same list would pay twice for one answer."""
    # Arrange
    chat = Conversation(monkeypatch, [research(), research(), ask(), AIMessage(FINAL)])

    # Act
    await chat.ask()

    # Assert
    assert len(specialists.researched) == 1
    assert len(chat.charges) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("research", "ask"),
    [(research_news, ask_expert), (research_forecasters, ask_forecaster)],
    ids=["expert", "forecaster"],
)
async def test_each_specialist_runs_once_per_turn(
    monkeypatch: pytest.MonkeyPatch,
    specialists: FakeSpecialists,
    research: Any,
    ask: Any,
) -> None:
    """A repeat would spend a second answer or forecast for one charge."""
    # Arrange
    chat = Conversation(monkeypatch, [research(), ask(), ask(), AIMessage(FINAL)])

    # Act
    await chat.ask()

    # Assert
    assert len(specialists.written) + len(specialists.forecasts) == 1


@pytest.mark.anyio
async def test_only_the_first_of_two_tool_calls_in_one_reply_runs(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """Parallel calls would both pass the once-per-turn checks."""
    # Arrange
    both = calls(
        ("web_researcher", {"question": "a", "sources": "news"}),
        ("web_researcher", {"question": "b", "sources": "news"}),
    )
    chat = Conversation(monkeypatch, [both, ask_expert(), AIMessage(FINAL)])

    # Act
    await chat.ask()

    # Assert
    assert specialists.researched == [("a", "news")]
    assert chat.model.bound[0]["parallel_tool_calls"] is False


@pytest.mark.anyio
async def test_the_forecast_is_written_in_the_language_the_orchestrator_names(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """Only the orchestrator sees the user's message without pages in another
    language beside it, so its choice reaches the forecaster."""
    # Arrange
    chat = Conversation(
        monkeypatch,
        [research_forecasters(), ask_forecaster(language="pl"), AIMessage(FINAL)],
    )

    # Act
    await chat.ask()

    # Assert
    assert specialists.languages == ["pl"]


@pytest.mark.anyio
async def test_a_forecast_needs_the_word_the_user_asked_with(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """A costly forecast must not start from a model's guess that one was wanted."""
    # Arrange
    guessed = call("deep_forecaster", question="q", asked_with="analysis")
    chat = Conversation(
        monkeypatch, [research_forecasters(), guessed, AIMessage(FINAL)]
    )

    # Act + Assert
    with pytest.raises(LLMInvocationError):
        await chat.ask()
    assert specialists.forecasts == []


@pytest.mark.anyio
async def test_an_orchestrator_that_never_stops_calling_tools_fails(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """A model stuck in a loop must end the turn, not spend until the timeout."""
    # Arrange
    chat = Conversation(
        monkeypatch,
        [research_news()] + [ask_expert() for _ in range(MAX_MODEL_CALLS - 1)],
    )

    # Act + Assert
    with pytest.raises(LLMInvocationError):
        await chat.ask()
    assert len(chat.model.prompts) == MAX_MODEL_CALLS


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reply",
    [
        RuntimeError("provider down"),
        AIMessage("  "),
        AIMessage("The ceasefire will ", response_metadata={"finish_reason": "error"}),
        AIMessage(
            "",
            invalid_tool_calls=[
                {"name": "expert", "args": "{", "id": "c", "error": "bad json"}
            ],
        ),
        call("web_researcher", question="  ", sources="news"),
    ],
    ids=[
        "provider failure",
        "empty answer",
        "answer cut off",
        "unparseable call",
        "blank question",
    ],
)
async def test_an_unusable_reply_is_an_llm_error(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists, reply: Any
) -> None:
    """The turn ends with an error frame and a refund, never a half answer."""
    # Arrange
    chat = Conversation(monkeypatch, [reply])

    # Act + Assert
    with pytest.raises(LLMInvocationError):
        await chat.ask()
    assert specialists.researched == []


@pytest.mark.anyio
@pytest.mark.parametrize("blank", [ask_expert, ask_forecaster])
async def test_a_blank_question_to_a_specialist_is_an_llm_error(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists, blank: Any
) -> None:
    """With pages stored nothing else stops it: the specialist would be paid to
    answer nothing."""
    # Arrange: the first turn stores both lists' pages.
    stored = [
        research_news(),
        ask_expert(),
        research_forecasters(),
        ask_forecaster(),
        AIMessage(FINAL),
    ]
    chat = Conversation(monkeypatch, [*stored, blank("  ")])
    await chat.ask()
    charged = list(chat.charges)

    # Act + Assert
    with pytest.raises(LLMInvocationError):
        await chat.ask()
    assert chat.charges == charged


@pytest.mark.anyio
async def test_a_refused_repeat_is_recorded_with_the_tool_that_refused(
    monkeypatch: pytest.MonkeyPatch,
    specialists: FakeSpecialists,
    phoenix_spans: InMemorySpanExporter,
) -> None:
    """A trace alone must say why a tool the model called did no work."""
    # Arrange
    chat = Conversation(
        monkeypatch, [research_news(), ask_expert(), ask_expert(), AIMessage(FINAL)]
    )

    # Act
    await chat.ask()

    # Assert
    outcomes = [
        (span["tool.name"], span["tool.outcome"])
        for span in recorded(phoenix_spans, "tool.outcome")
    ]
    assert outcomes == [
        ("web_researcher", "researched"),
        ("expert", "answered"),
        ("expert", "refused_repeat"),
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("replies", "reason"),
    [
        ([AIMessage("  ")], "empty_answer"),
        ([ask_expert(), AIMessage("From memory.")], "unresearched_answer"),
        ([research_news(), AIMessage("From the findings.")], "unused_research"),
    ],
    ids=["empty", "research skipped", "specialist skipped"],
)
async def test_a_refused_answer_is_recorded_with_its_reason(
    monkeypatch: pytest.MonkeyPatch,
    specialists: FakeSpecialists,
    phoenix_spans: InMemorySpanExporter,
    replies: list[AIMessage],
    reason: str,
) -> None:
    """The user sees one message for all of these; only the trace tells them apart."""
    # Arrange
    chat = Conversation(monkeypatch, list(replies))

    # Act
    with pytest.raises(LLMInvocationError):
        await chat.ask()

    # Assert
    last_call = recorded(phoenix_spans, "orchestrator.model_call")[-1]
    assert last_call["orchestrator.refused"] == reason


@pytest.mark.anyio
async def test_a_dropped_second_tool_call_is_counted(
    monkeypatch: pytest.MonkeyPatch,
    specialists: FakeSpecialists,
    phoenix_spans: InMemorySpanExporter,
) -> None:
    """The model asked for two tools and one ran; without the count the trace
    looks as if it asked for one."""
    # Arrange
    both = calls(
        ("web_researcher", {"question": "q", "sources": "news"}),
        ("web_researcher", {"question": "q", "sources": "forecasters"}),
    )
    chat = Conversation(monkeypatch, [both, ask_expert(), AIMessage(FINAL)])

    # Act
    await chat.ask()

    # Assert
    dropped = [
        span.get("orchestrator.dropped_calls")
        for span in recorded(phoenix_spans, "orchestrator.model_call")
    ]
    assert dropped == [1, 0, None]


@pytest.mark.anyio
async def test_a_tools_pipeline_error_reaches_the_caller(
    monkeypatch: pytest.MonkeyPatch, specialists: FakeSpecialists
) -> None:
    """The API reports the error's own status; an error turned into a tool
    result would be answered around."""
    # Arrange
    specialists.research_error = NoSourcesError("nothing readable")
    chat = Conversation(monkeypatch, [research_news()])

    # Act + Assert
    with pytest.raises(NoSourcesError):
        await chat.ask()


def test_an_unanswered_tool_call_is_closed_before_the_next_question() -> None:
    """A provider rejects a history holding a call with no result, which an
    interrupted turn leaves behind."""
    # Arrange
    history: list[AnyMessage] = [
        HumanMessage("first"),
        research_news(),
        HumanMessage("second"),
    ]

    # Act
    window = window_history(history)

    # Assert
    assert [type(m) for m in window] == [
        HumanMessage,
        AIMessage,
        ToolMessage,
        HumanMessage,
    ]
    assert window[2].text == "Tool execution for web_researcher was cancelled."


def test_an_answer_from_before_the_cutover_is_read_from_its_artifact() -> None:
    """Old conversations kept the answer there and a placeholder as the message,
    so a follow-up would refer to an answer the model cannot see."""
    # Arrange
    asked = call("run_expert", query="q")
    result = ToolMessage(
        "The answer was shown to the user.",
        tool_call_id=asked.tool_calls[0]["id"],
        artifact={"text": "Old analysis."},
    )

    # Act
    window = window_history([HumanMessage("q"), asked, result])

    # Assert
    assert window[-1].text == "Old analysis."


def test_the_history_window_never_starts_with_a_tool_result() -> None:
    """A result whose call was cut off is rejected by the provider."""
    # Arrange
    asked = research_news()
    result = ToolMessage("found", tool_call_id=asked.tool_calls[0]["id"])
    filler: list[AnyMessage] = [
        HumanMessage(str(n)) for n in range(HISTORY_WINDOW_MESSAGES - 1)
    ]

    # Act
    window = window_history([HumanMessage("q"), asked, result, *filler])

    # Assert
    assert window == filler
