"""Pipeline errors: each carries the HTTP status a delivery layer reports."""

from __future__ import annotations

from typing import ClassVar


class PipelineError(RuntimeError):
    """A failure the client must see, never a degraded answer.

    `status` is the HTTP code a delivery layer reports for this failure.
    It lives on the class so adding an error type cannot leave a lookup
    table behind.
    """

    status: ClassVar[int] = 500


class SearchUnavailableError(PipelineError):
    """Every Brave request attempted for this run failed."""

    status: ClassVar[int] = 503


class NoSourcesError(PipelineError):
    """No allow-listed page survived search, fetch, and extraction."""

    status: ClassVar[int] = 422


class LLMInvocationError(PipelineError):
    """The model call failed or returned nothing usable."""

    status: ClassVar[int] = 502


class CalculationFailedError(PipelineError):
    """A sandbox job did not produce the calculation needed for the answer."""

    status: ClassVar[int] = 502

    def __init__(self) -> None:
        """Report a job failure without exposing sandbox details."""
        super().__init__("The calculation could not be completed.")


class ReportNotPendingError(PipelineError):
    """A resume arrived for a thread with no report awaiting a decision.

    Probe finding: `Command(resume=...)` on an un-paused thread emits nothing at
    all, which the empty-output branch would report as `502 "The model returned
    an empty answer."` — a model failure blamed for a routing problem.
    """

    status: ClassVar[int] = 409


class ResearchLimitError(PipelineError):
    """A deep research turn or a forecast ran past a wall-time cap.

    A hard error, never a degraded answer (brainstorm 2026Sep28). The search
    cap is a soft stop instead (plan review): it returns a message to the model
    and never raises.
    """

    status: ClassVar[int] = 504


class QuotaExceededError(PipelineError):
    """A research turn the user's or the site's daily quota cannot pay for."""

    status: ClassVar[int] = 429


class DocumentUnreadableError(PipelineError):
    """The uploaded file is not a PDF or UTF-8 text file, or holds no readable text."""

    status: ClassVar[int] = 422


class DocumentTooLargeError(PipelineError):
    """The uploaded file is over the byte, page, or chunk cap."""

    status: ClassVar[int] = 413


class DocumentLimitError(PipelineError):
    """The user already holds the most documents a user may keep."""

    status: ClassVar[int] = 409


class NoDocumentError(PipelineError):
    """A document question reached a thread that has no document."""

    status: ClassVar[int] = 409


class SandboxUnavailableError(PipelineError):
    """The code sandbox could not be reached, failed internally, or answered nothing usable."""

    status: ClassVar[int] = 503
