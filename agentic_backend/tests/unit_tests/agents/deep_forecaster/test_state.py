"""Unit tests for `agents.deep_forecaster.state`."""

from __future__ import annotations

import logging

import pytest

from agents.deep_forecaster.consts.progress import RESEARCH_LABEL
from agents.deep_forecaster.state import ForecastRun
from shared.frames import ProgressFrame


def test_enter_records_logs_and_announces_the_step(
    caplog: pytest.LogCaptureFixture,
    events: list[object],
) -> None:
    # Act
    run = ForecastRun()
    with caplog.at_level(logging.INFO, logger="agents.deep_forecaster.state"):
        run.enter(RESEARCH_LABEL, events.append)
    # Assert
    assert run.step == "Planning the research"
    assert any(
        "forecast step: Planning the research" in r.message for r in caplog.records
    )
    assert events == [ProgressFrame(node="deep_forecaster", label=RESEARCH_LABEL)]
