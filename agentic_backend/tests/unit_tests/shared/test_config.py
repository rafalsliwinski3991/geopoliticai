import contextvars
import io
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from shared.config import (
    _REPO_ROOT_ENV,
    DAILY_RESEARCH_TURNS,
    DAILY_RESEARCH_TURNS_ALL_USERS,
    DEEP_RESEARCH_TURN_COST,
    DEFAULT_LLM_SETTINGS,
    FORECAST_TURN_COST,
    MAX_DAILY_REFUND_UNITS,
    LLMSettings,
    LogContextFilter,
    bind_log_context,
    get_trace_endpoint,
    init_environment,
    read_thread_write_cutoff,
)

NOISY_LOGGERS = ("httpx", "httpcore", "openai", "urllib3")


def test_trace_endpoint_reads_the_phoenix_collector_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tracing sends spans only to the Phoenix the operator names."""
    # Arrange
    monkeypatch.setenv("PHOENIX_COLLECTOR_ENDPOINT", "http://phoenix/v1/traces")
    # Act
    endpoint = get_trace_endpoint()
    # Assert
    assert endpoint == "http://phoenix/v1/traces"


def test_trace_endpoint_is_none_when_phoenix_is_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unset endpoint is how tracing stays off in tests and local runs."""
    # Arrange
    monkeypatch.delenv("PHOENIX_COLLECTOR_ENDPOINT", raising=False)
    # Act
    endpoint = get_trace_endpoint()
    # Assert
    assert endpoint is None


def test_the_cutoff_is_a_fixed_utc_instant(monkeypatch: pytest.MonkeyPatch) -> None:
    """A UTC offset pins an operator value to one instant without host-local drift."""
    # Arrange
    monkeypatch.setenv("THREAD_WRITE_CUTOFF", "2026-12-11T18:30:45+01:00")

    # Act
    cutoff = read_thread_write_cutoff()

    # Assert
    assert cutoff is not None
    assert cutoff.isoformat() == "2026-12-11T17:30:45+00:00"


@pytest.mark.parametrize(
    "raw",
    ["", "   ", None],
    ids=["empty", "blank", "missing"],
)
def test_an_unset_cutoff_disables_the_gate(
    monkeypatch: pytest.MonkeyPatch, raw: str | None
) -> None:
    """Missing local configuration keeps development and tests ungated."""
    # Arrange
    if raw is None:
        monkeypatch.delenv("THREAD_WRITE_CUTOFF", raising=False)
    else:
        monkeypatch.setenv("THREAD_WRITE_CUTOFF", raw)

    # Act
    cutoff = read_thread_write_cutoff()

    # Assert
    assert cutoff is None


@pytest.mark.parametrize(
    "raw",
    ["2026-12-11T18:30:45", "not-a-timestamp", "2026-02-30T18:30:45+01:00"],
    ids=["naive", "malformed", "invalid-date"],
)
def test_an_invalid_cutoff_is_rejected(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    """Malformed cutoff configuration fails before a database pool can open."""
    # Arrange
    monkeypatch.setenv("THREAD_WRITE_CUTOFF", raw)

    # Act + Assert
    with pytest.raises(ValueError, match="THREAD_WRITE_CUTOFF"):
        read_thread_write_cutoff()


def test_default_llm_settings_values() -> None:
    # Assert
    assert DEFAULT_LLM_SETTINGS.model == "gpt-4o-mini"
    assert DEFAULT_LLM_SETTINGS.temperature == 0.0
    assert DEFAULT_LLM_SETTINGS.timeout_seconds == 60.0
    assert DEFAULT_LLM_SETTINGS.max_output_tokens == 16_384
    assert DEFAULT_LLM_SETTINGS.reasoning_effort is None


def test_llm_settings_is_overridable_per_call_site() -> None:
    # Act
    overridden = LLMSettings(
        model="gpt-4o", temperature=0.7, timeout_seconds=30.0, max_output_tokens=1024
    )
    # Assert
    assert overridden.model == "gpt-4o"
    assert overridden.temperature == 0.7
    assert overridden.timeout_seconds == 30.0
    assert overridden.max_output_tokens == 1024
    assert DEFAULT_LLM_SETTINGS.model == "gpt-4o-mini"


def test_reasoning_effort_is_overridable_per_call_site() -> None:
    # Act
    overridden = LLMSettings(model="gpt-5-mini", reasoning_effort="low")

    # Assert
    assert overridden.reasoning_effort == "low"
    assert DEFAULT_LLM_SETTINGS.reasoning_effort is None


def test_repo_root_env_resolves_to_the_repo_root() -> None:
    """`.env` stays at the repo root, four directories above this file.

    `shared/config.py` is one level below `src/`; a move that changes its depth
    would otherwise break every entrypoint's environment loading silently.
    """
    assert _REPO_ROOT_ENV == Path(__file__).resolve().parents[4] / ".env"


def _record() -> logging.LogRecord:
    return logging.LogRecord("t", logging.INFO, __file__, 1, "msg", None, None)


def test_log_filter_uses_placeholders_when_unbound() -> None:
    # Arrange
    record = _record()

    # Act
    kept = contextvars.copy_context().run(LogContextFilter().filter, record)

    # Assert
    assert kept is True
    assert record.thread_id == "-"  # type: ignore[attr-defined]
    assert record.user_id == "-"  # type: ignore[attr-defined]


def test_log_filter_stamps_bound_ids() -> None:
    # Arrange
    record = _record()

    def run() -> None:
        bind_log_context(thread_id="t-1", user_id=7)
        LogContextFilter().filter(record)

    # Act
    contextvars.copy_context().run(run)

    # Assert
    assert record.thread_id == "t-1"  # type: ignore[attr-defined]
    assert record.user_id == 7  # type: ignore[attr-defined]


@pytest.fixture
def restore_root_logging(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("shared.config.load_dotenv", lambda *args, **kwargs: None)
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    noisy = {name: logging.getLogger(name).level for name in NOISY_LOGGERS}
    yield
    for name, noisy_level in noisy.items():
        logging.getLogger(name).setLevel(noisy_level)
    for handler in root.handlers:
        if handler not in handlers:
            handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


def test_init_environment_formats_every_line_with_the_context(
    restore_root_logging: None,
) -> None:
    # Arrange
    init_environment()
    stream = io.StringIO()
    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)

    def run() -> None:
        bind_log_context(thread_id="t-1", user_id=7)
        logging.getLogger("services.web_search").warning("hello there")

    # Act
    contextvars.copy_context().run(run)

    # Assert
    line = stream.getvalue()
    assert "services.web_search" in line
    assert "[thread=t-1 user=7]" in line
    assert "hello there" in line


def test_forecast_cost_fits_inside_the_daily_quota() -> None:
    # Assert: pins §4.1's unchecked first-insert branch — the advisory headroom
    # read and the site ceiling stay safe only while the cost fits both limits.
    assert (
        1
        < FORECAST_TURN_COST
        <= min(DAILY_RESEARCH_TURNS, DAILY_RESEARCH_TURNS_ALL_USERS)
    )


def test_deep_cost_fits_inside_the_daily_quota() -> None:
    # Assert: pins §4.2's unchecked first-insert branch — the advisory headroom
    # read and the site ceiling stay safe only while the cost fits both limits.
    assert (
        1
        < DEEP_RESEARCH_TURN_COST
        <= min(DAILY_RESEARCH_TURNS, DAILY_RESEARCH_TURNS_ALL_USERS)
    )


def test_the_daily_refund_cap_is_one_forecast() -> None:
    """One forecast's worth is the day's refund cap: less would strand a user
    whose only turn of the day failed, more would let a user who can force
    failures multiply one forecast's units into several."""

    # Assert
    assert MAX_DAILY_REFUND_UNITS == FORECAST_TURN_COST


def test_the_api_accepts_council_access_without_a_native_gemini_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Google council seat uses OpenRouter just like the other vendors."""
    # Arrange
    from shared.config import require_env

    for key in (
        "OPENAI_API_KEY",
        "BRAVE_SEARCH_KEY",
        "JWT_SIGNING_KEY",
        "OPENROUTER_API_KEY",
    ):
        monkeypatch.setenv(key, "test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    # Act + Assert
    assert require_env() is None


def test_the_api_requires_openrouter_for_the_council(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without OpenRouter, none of the seven seats can vote."""
    # Arrange
    from shared.config import require_env

    for key in ("OPENAI_API_KEY", "BRAVE_SEARCH_KEY", "JWT_SIGNING_KEY"):
        monkeypatch.setenv(key, "test")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    # Act + Assert
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        require_env()
