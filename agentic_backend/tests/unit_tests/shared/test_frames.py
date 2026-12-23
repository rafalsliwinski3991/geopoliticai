import pytest
from pydantic import ValidationError

from agents.deep_forecaster.consts import progress as deep_forecaster_progress
from agents.orchestrator.consts.progress import SEARCH_PROGRESS
from agents.web_researcher.consts import progress as researcher_progress
from api import stream
from shared.frames import (
    NODE_EVENT,
    ErrorFrame,
    Frame,
    NoticeEvent,
    ProgressFrame,
    ResultFrame,
    TokenFrame,
    encode_frame,
)


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        pytest.param(
            ProgressFrame(node="classify", label="Thinking..."),
            'data: {"type": "progress", "node": "classify", "label": "Thinking..."}\n\n',
            id="progress",
        ),
        pytest.param(
            TokenFrame(content="Hello"),
            'data: {"type": "token", "content": "Hello"}\n\n',
            id="token",
        ),
        pytest.param(
            ResultFrame(output="Done.", truncated=False),
            'data: {"type": "result", "output": "Done.", "truncated": false}\n\n',
            id="result",
        ),
        pytest.param(
            ErrorFrame(status=502, message="The model returned an empty answer."),
            'data: {"type": "error", "status": 502, '
            '"message": "The model returned an empty answer."}\n\n',
            id="error",
        ),
    ],
)
def test_each_frame_encodes_to_the_old_bytes(frame: Frame, expected: str) -> None:
    """The browser parses these exact bytes, so a reordered key or a stray null breaks the stream."""
    # Arrange
    # The frame and its expected bytes come from the parameters.

    # Act
    encoded = encode_frame(frame)

    # Assert
    assert encoded == expected


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        pytest.param(
            {"type": "progress", "node": "classify", "label": "Thinking..."},
            ProgressFrame(node="classify", label="Thinking..."),
            id="progress dict",
        ),
        pytest.param(
            ProgressFrame(node="classify", label="Thinking..."),
            ProgressFrame(node="classify", label="Thinking..."),
            id="progress frame",
        ),
        pytest.param(
            {"type": "notice", "text": "The answer."},
            NoticeEvent(text="The answer."),
            id="notice dict",
        ),
        pytest.param(
            TokenFrame(content="First slice."),
            TokenFrame(content="First slice."),
            id="specialist token",
        ),
    ],
)
def test_a_node_event_reads_a_frame_or_a_dict(
    event: object, expected: ProgressFrame | NoticeEvent | TokenFrame
) -> None:
    """A node writes a frame object and a test fake writes the plain dict; both read as one frame."""
    # Arrange
    # The event and its expected frame come from the parameters.

    # Act
    parsed = NODE_EVENT.validate_python(event)

    # Assert
    assert parsed == expected


def test_an_unknown_node_event_is_refused() -> None:
    """A custom event that is not a known frame is refused, so `_astream_answer` can drop it."""
    # Arrange
    event = {"type": "route", "destination": "geopolitical"}

    # Act + Assert
    with pytest.raises(ValidationError):
        NODE_EVENT.validate_python(event)


@pytest.mark.parametrize(
    ("progress", "expected"),
    [
        pytest.param(
            stream.THINKING_PROGRESS,
            'data: {"type": "progress", "node": "supervisor", '
            '"label": "Thinking..."}\n\n',
            id="api thinking",
        ),
        pytest.param(
            stream.ANSWER_PROGRESS,
            'data: {"type": "progress", "node": "answer", '
            '"label": "Writing the answer..."}\n\n',
            id="api answer",
        ),
        pytest.param(
            SEARCH_PROGRESS,
            'data: {"type": "progress", "node": "search_and_fetch", '
            '"label": "Searching and reading sources..."}\n\n',
            id="orchestrator search",
        ),
        pytest.param(
            ProgressFrame(
                node=deep_forecaster_progress.PROGRESS_NODE,
                label=deep_forecaster_progress.RESEARCH_LABEL,
            ),
            'data: {"type": "progress", "node": "deep_forecaster", '
            '"label": "Planning the research..."}\n\n',
            id="deep forecaster research",
        ),
        pytest.param(
            ProgressFrame(
                node=researcher_progress.PROGRESS_NODE,
                label=researcher_progress.SEARCH_PROGRESS_LABELS["forecasters"].format(
                    used=1, cap=8
                ),
            ),
            'data: {"type": "progress", "node": "web_researcher", '
            '"label": "Searching the forecasters\' sites (1 of 8)..."}\n\n',
            id="researcher search",
        ),
        pytest.param(
            ProgressFrame(
                node=researcher_progress.PROGRESS_NODE,
                label=researcher_progress.READ_PROGRESS_LABEL.format(count=3),
            ),
            'data: {"type": "progress", "node": "web_researcher", '
            '"label": "Reading sources (3 so far)..."}\n\n',
            id="researcher read",
        ),
        pytest.param(
            ProgressFrame(
                node=deep_forecaster_progress.PROGRESS_NODE,
                label=deep_forecaster_progress.CLAIMS_LABEL,
            ),
            'data: {"type": "progress", "node": "deep_forecaster", '
            '"label": "Drafting the claims..."}\n\n',
            id="deep forecaster claims",
        ),
        pytest.param(
            ProgressFrame(
                node=deep_forecaster_progress.PROGRESS_NODE,
                label=deep_forecaster_progress.ROUND_LABEL.format(round=1),
            ),
            'data: {"type": "progress", "node": "deep_forecaster", '
            '"label": "Council voting, round 1 of 2..."}\n\n',
            id="deep forecaster council round",
        ),
        pytest.param(
            ProgressFrame(
                node=deep_forecaster_progress.PROGRESS_NODE,
                label=deep_forecaster_progress.WRITE_LABEL,
            ),
            'data: {"type": "progress", "node": "deep_forecaster", '
            '"label": "Writing the analysis..."}\n\n',
            id="deep forecaster write",
        ),
        pytest.param(
            ProgressFrame(
                node=deep_forecaster_progress.PROGRESS_NODE,
                label=deep_forecaster_progress.REWRITE_LABEL,
            ),
            'data: {"type": "progress", "node": "deep_forecaster", '
            '"label": "Rewriting the analysis..."}\n\n',
            id="deep forecaster rewrite",
        ),
        pytest.param(
            ProgressFrame(
                node=deep_forecaster_progress.PROGRESS_NODE,
                label=deep_forecaster_progress.VERIFY_LABEL,
            ),
            'data: {"type": "progress", "node": "deep_forecaster", '
            '"label": "Checking the answer..."}\n\n',
            id="deep forecaster verify",
        ),
    ],
)
def test_every_progress_literal_encodes_as_before(
    progress: ProgressFrame, expected: str
) -> None:
    """The browser shows each progress label as it arrives, so its node, label and key order stay fixed."""
    # Arrange
    # The progress frame and its expected bytes come from the parameters.

    # Act
    encoded = encode_frame(progress)

    # Assert
    assert encoded == expected
