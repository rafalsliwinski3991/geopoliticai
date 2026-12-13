import importlib
from collections.abc import Sequence
from typing import Any, AsyncIterator

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from pydantic import BaseModel

from agents.expert import ask_expert
from agents.expert.calculation import CalculationDecision, CalculationRequest
from agents.expert.state import PipelineState, build_initial_pipeline_state
from models import Candidate, Source
from services.code_sandbox import CodeRun
from shared.errors import (
    CalculationFailedError,
    LLMInvocationError,
    NoSourcesError,
    SandboxUnavailableError,
)
from shared.frames import TokenFrame

expert = importlib.import_module("agents.expert")
graph_module: Any = importlib.import_module("agents.expert.graph")
retrieve_module = importlib.import_module("agents.expert.nodes.search_and_fetch")
calculation_module = importlib.import_module("agents.expert.calculation")
llm_module = importlib.import_module("services.llm")

QUESTION = "What is 2 + 3?"
CODE = "print(2 + 3)"
CORRECTED_CODE = "print(5)"
NO_CODE = "null"
SANDBOX_OK = CodeRun("ok", "5", "", 0, False, 1)
SANDBOX_CODE_ERROR = CodeRun("error", "", "NameError: x", 1, False, 1)
SANDBOX_TIMEOUT = CodeRun("timeout", "", "", None, False, 10_000)


@pytest.fixture(autouse=True)
def skip_calculation(monkeypatch: pytest.MonkeyPatch) -> None:
    async def decide(*args: Any, **kwargs: Any) -> CalculationDecision:
        return CalculationDecision(code=None)

    async def decide_with_reason(
        *args: Any, **kwargs: Any
    ) -> tuple[CalculationDecision, None, str]:
        return CalculationDecision(code=None), None, "no_explanation"

    monkeypatch.setattr(calculation_module, "ainvoke_structured", decide)
    monkeypatch.setattr(
        calculation_module, "ainvoke_structured_with_reason", decide_with_reason
    )


class ScriptedExpert:
    """One expert run's models and sandbox, scripted.

    Each model is a named fake, so its span is found by name. The sandbox returns
    or raises its outcomes in order and raises `IndexError` once they run out.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        decision: str,
        runs: Sequence[CodeRun | Exception] = (),
    ) -> None:
        self.decision_model = FakeListChatModel(
            name="decision_model", responses=[decision]
        )
        self.correction_model = FakeListChatModel(
            name="correction_model", responses=[CORRECTED_CODE]
        )
        self.answer_model = FakeListChatModel(
            name="answer_model", responses=["It is 5."]
        )
        self.runs = list(runs)
        monkeypatch.setattr(retrieve_module, "search_allowlisted", self.search)
        monkeypatch.setattr(retrieve_module, "fetch_sources", self.fetch)
        monkeypatch.setattr(calculation_module, "ainvoke_structured", self.structured)
        monkeypatch.setattr(
            calculation_module,
            "ainvoke_structured_with_reason",
            self.structured_with_reason,
        )
        monkeypatch.setattr(calculation_module, "run_code", self.run_code)
        monkeypatch.setattr(
            llm_module, "_build_client", lambda settings: self.answer_model
        )

    async def search(self, query: str, policy: Any) -> list[Candidate]:
        return [Candidate("title", "https://reuters.com/x", "reuters.com")]

    async def fetch(self, items: list[Candidate], policy: Any) -> list[Source]:
        return [Source("title", "https://reuters.com/x", "2 and 3")]

    async def structured(
        self,
        system_prompt: str,
        messages: list[BaseMessage],
        schema: type[BaseModel],
        *,
        config: RunnableConfig | None = None,
        settings: Any = None,
    ) -> BaseModel:
        if schema is CalculationDecision:
            reply = await self.decision_model.ainvoke(messages, config=config)
            return CalculationDecision(
                code=None if reply.text == NO_CODE else reply.text
            )
        reply = await self.correction_model.ainvoke(messages, config=config)
        return CalculationRequest(code=reply.text)

    async def structured_with_reason(
        self,
        system_prompt: str,
        messages: list[BaseMessage],
        schema: type[BaseModel],
        *,
        config: RunnableConfig | None = None,
        settings: Any = None,
    ) -> tuple[BaseModel, None, str]:
        result = await self.structured(
            system_prompt, messages, schema, config=config, settings=settings
        )
        return result, None, "no_explanation"

    async def run_code(self, code: str) -> CodeRun:
        outcome = self.runs.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def parent_names(spans: Sequence[ReadableSpan]) -> dict[str, str | None]:
    """Map each span's name to its parent's name."""
    names = {span.context.span_id: span.name for span in spans if span.context}
    return {
        span.name: names.get(span.parent.span_id) if span.parent else None
        for span in spans
    }


def step_names(spans: Sequence[ReadableSpan]) -> list[str]:
    """The workflow's steps in the order they started."""
    parents = parent_names(spans)
    steps = [span for span in spans if parents[span.name] == "run_expert_workflow"]
    return [span.name for span in sorted(steps, key=lambda span: span.start_time or 0)]


def test_build_graph_returns_the_studio_export() -> None:
    """Studio and callers must use the same compiled workflow."""
    # Arrange
    exported = graph_module.graph

    # Act
    compiled = expert.build_graph()

    # Assert
    assert compiled is exported


@pytest.mark.anyio
async def test_execution_streams_answer_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    async def candidates(query: str, policy: Any) -> list[Candidate]:
        return [Candidate("title", "https://reuters.com/x", "reuters.com")]

    async def sources(items: list[Candidate], policy: Any) -> list[Source]:
        return [Source("title", "https://reuters.com/x", "body")]

    monkeypatch.setattr(retrieve_module, "search_allowlisted", candidates)
    monkeypatch.setattr(retrieve_module, "fetch_sources", sources)
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    monkeypatch.setattr(
        llm_module,
        "_build_client",
        lambda settings: FakeListChatModel(responses=["Hello world."]),
    )
    compiled = graph_module.build_graph()
    state = build_initial_pipeline_state("question")
    config = graph_module.build_runtime_config()

    # Act
    chunks = [
        event.content
        async for event in compiled.astream(state, config=config, stream_mode="custom")
        if isinstance(event, TokenFrame)
    ]

    # Assert
    assert "".join(chunks) == "Hello world."


@pytest.mark.anyio
async def test_execution_propagates_llm_failure_after_partial_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    async def candidates(query: str, policy: Any) -> list[Candidate]:
        return [Candidate("title", "https://reuters.com/x", "reuters.com")]

    async def sources(items: list[Candidate], policy: Any) -> list[Source]:
        return [Source("title", "https://reuters.com/x", "body")]

    monkeypatch.setattr(retrieve_module, "search_allowlisted", candidates)
    monkeypatch.setattr(retrieve_module, "fetch_sources", sources)
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessageChunk, BaseMessage
    from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

    class FailingChatModel(BaseChatModel):
        @property
        def _llm_type(self) -> str:
            return "failing-test"

        def _generate(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: object,
        ) -> ChatResult:
            return ChatResult(
                generations=[ChatGeneration(message=AIMessageChunk(content="partial"))]
            )

        async def _astream(
            self,
            messages: list[BaseMessage],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: object,
        ) -> AsyncIterator[ChatGenerationChunk]:
            yield ChatGenerationChunk(message=AIMessageChunk(content="partial"))
            raise RuntimeError("provider failed")

    monkeypatch.setattr(
        llm_module, "_build_client", lambda settings: FailingChatModel()
    )
    compiled = graph_module.build_graph()
    state = build_initial_pipeline_state("question")
    config = graph_module.build_runtime_config()
    texts: list[str] = []

    # Act
    with pytest.raises(LLMInvocationError):
        async for event in compiled.astream(state, config=config, stream_mode="custom"):
            if isinstance(event, TokenFrame):
                texts.append(event.content)

    # Assert
    # Already-produced chunks are yielded before the exception surfaces, so no
    # partial output is lost.
    assert "partial" in texts


@pytest.mark.anyio
async def test_phoenix_shows_each_model_call_under_the_step_that_made_it(
    monkeypatch: pytest.MonkeyPatch, phoenix_spans: InMemorySpanExporter
) -> None:
    """A Phoenix trace alone must explain a run. The decision and the calculated
    answer were once hidden, and a model call outside its step cannot be told apart."""
    # Arrange
    ScriptedExpert(monkeypatch, decision=CODE, runs=[SANDBOX_OK])

    # Act
    await ask_expert(QUESTION)

    # Assert
    parents = parent_names(phoenix_spans.get_finished_spans())
    assert {
        name: parents.get(name)
        for name in (
            "search_and_fetch",
            "assess",
            "assess_calculation",
            "decision_model",
            "calculate",
            "run_calculation",
            "answer",
            "answer_model",
        )
    } == {
        "search_and_fetch": "run_expert_workflow",
        "assess": "run_expert_workflow",
        "assess_calculation": "assess",
        "decision_model": "assess",
        "calculate": "run_expert_workflow",
        "run_calculation": "calculate",
        "answer": "run_expert_workflow",
        "answer_model": "answer",
    }


@pytest.mark.anyio
async def test_phoenix_keeps_calculation_spans_without_private_payloads(
    monkeypatch: pytest.MonkeyPatch, phoenix_spans: InMemorySpanExporter
) -> None:
    """Model spans aid diagnosis, but sandbox code and stderr must stay private."""
    # Arrange
    ScriptedExpert(monkeypatch, decision=CODE, runs=[SANDBOX_CODE_ERROR, SANDBOX_OK])

    # Act
    await ask_expert(QUESTION)

    # Assert
    spans = phoenix_spans.get_finished_spans()
    span_names = {span.name for span in spans}
    private_values = (CODE, SANDBOX_CODE_ERROR.stderr, CORRECTED_CODE)
    leaked = [
        f"{span.name}:{key}"
        for span in spans
        for key, value in (span.attributes or {}).items()
        if any(private in str(value) for private in private_values)
    ]
    assert {"decision_model", "correction_model"} <= span_names
    assert leaked == []


@pytest.mark.anyio
async def test_a_skipped_calculation_leaves_no_calculate_step(
    monkeypatch: pytest.MonkeyPatch, phoenix_spans: InMemorySpanExporter
) -> None:
    """The trace shows the path the run took; a calculate step on a run that
    never reached the sandbox would misreport it."""
    # Arrange
    ScriptedExpert(monkeypatch, decision=NO_CODE)

    # Act
    await ask_expert(QUESTION)

    # Assert
    assert step_names(phoenix_spans.get_finished_spans()) == [
        "search_and_fetch",
        "assess",
        "answer",
    ]


@pytest.mark.anyio
async def test_the_correction_call_appears_under_the_calculate_step(
    monkeypatch: pytest.MonkeyPatch, phoenix_spans: InMemorySpanExporter
) -> None:
    """After a code error the trace must show the call that rewrote the code,
    where the failed run happened, not beside the first decision."""
    # Arrange
    ScriptedExpert(monkeypatch, decision=CODE, runs=[SANDBOX_CODE_ERROR, SANDBOX_OK])

    # Act
    await ask_expert(QUESTION)

    # Assert
    assert parent_names(phoenix_spans.get_finished_spans())["correction_model"] == (
        "calculate"
    )


@pytest.mark.anyio
async def test_expert_keeps_calculation_state_out_of_parent_checkpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The expert never pauses, so it need not persist generated code or sandbox results."""
    # Arrange
    ScriptedExpert(monkeypatch, decision=CODE, runs=[SANDBOX_OK])
    saver = InMemorySaver()
    config: RunnableConfig = {"configurable": {"thread_id": "expert-calculation"}}

    async def research(state: PipelineState) -> dict[str, str]:
        result = await ask_expert(state["query"])
        return {"answer": result["answer"]}

    builder: StateGraph[PipelineState, None, PipelineState, PipelineState] = StateGraph(
        PipelineState
    )
    parent = (
        builder.add_node("research", research)
        .add_edge(START, "research")
        .add_edge("research", END)
        .compile(checkpointer=saver)
    )

    # Act
    await parent.ainvoke(build_initial_pipeline_state(QUESTION), config=config)

    # Assert
    namespaces = {
        saved.config["configurable"]["checkpoint_ns"]
        async for saved in saver.alist(config)
    }
    assert namespaces == {""}


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("decision", "runs", "error", "failed_span", "failed_step"),
    [
        (" ", [], LLMInvocationError, "assess_calculation", "assess"),
        (
            CODE,
            [SANDBOX_TIMEOUT],
            CalculationFailedError,
            "run_calculation",
            "calculate",
        ),
        (
            CODE,
            [SandboxUnavailableError("down")],
            SandboxUnavailableError,
            "run_calculation",
            "calculate",
        ),
    ],
    ids=["blank decision", "terminal sandbox job", "sandbox unavailable"],
)
async def test_a_failed_step_marks_its_own_spans_as_errors(
    monkeypatch: pytest.MonkeyPatch,
    phoenix_spans: InMemorySpanExporter,
    decision: str,
    runs: list[CodeRun | Exception],
    error: type[Exception],
    failed_span: str,
    failed_step: str,
) -> None:
    """Phoenix's error view must point at the step that failed; the answer
    step must not start after it."""
    # Arrange
    ScriptedExpert(monkeypatch, decision=decision, runs=runs)

    # Act + Assert
    with pytest.raises(error):
        await ask_expert(QUESTION)
    spans = phoenix_spans.get_finished_spans()
    spans_by_name = {span.name: span for span in spans}
    statuses = {name: span.status.status_code for name, span in spans_by_name.items()}
    assert {failed_span: statuses[failed_span], failed_step: statuses[failed_step]} == {
        failed_span: StatusCode.ERROR,
        failed_step: StatusCode.ERROR,
    }
    assert spans_by_name[failed_span].events == ()
    assert "answer" not in statuses


class RecordingGraph:
    """A compiled-graph stand-in: records each input and returns or raises what it was given."""

    def __init__(
        self, result: dict[str, Any] | None = None, error: Exception | None = None
    ):
        self.inputs: list[Any] = []
        self._result = result
        self._error = error

    async def ainvoke(self, graph_input: Any) -> dict[str, Any]:
        self.inputs.append(graph_input)
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


@pytest.mark.anyio
async def test_ask_expert_returns_what_the_graph_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The orchestrator's tool reads `answer` and `sources` from the graph's own
    state, so the wrapper must hand that state back untouched."""
    # Arrange
    final_state = {
        "answer": "Reply.",
        "sources": [Source("t", "https://a.example/x", "x")],
    }
    fake_graph = RecordingGraph(result=final_state)
    monkeypatch.setattr(graph_module, "graph", fake_graph)

    # Act
    result = await ask_expert("q")

    # Assert
    assert fake_graph.inputs == [
        {"query": "q", "search_query": "q", "sources": [], "answer": ""}
    ]
    assert result == final_state


@pytest.mark.anyio
async def test_ask_expert_forwards_search_query_into_initial_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Polish question is searched in English, so the graph must receive both."""
    # Arrange
    fake_graph = RecordingGraph(result={"answer": "", "sources": []})
    monkeypatch.setattr(graph_module, "graph", fake_graph)

    # Act
    await ask_expert("Czym jest NATO?", search_query="What is NATO?")

    # Assert
    assert fake_graph.inputs == [
        {
            "query": "Czym jest NATO?",
            "search_query": "What is NATO?",
            "sources": [],
            "answer": "",
        }
    ]


@pytest.mark.anyio
async def test_ask_expert_lets_a_pipeline_error_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A graph failure must reach the API's error frame, not turn into an empty answer."""
    # Arrange
    monkeypatch.setattr(
        graph_module, "graph", RecordingGraph(error=NoSourcesError("no pages"))
    )

    # Act + Assert
    with pytest.raises(NoSourcesError, match="no pages"):
        await ask_expert("q")
