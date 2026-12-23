"""Specialist tools for the supervisor orchestrator."""

from agents.orchestrator.tools.deep_forecaster import run_deep_forecaster
from agents.orchestrator.tools.expert import run_expert

ALL_TOOLS = [run_expert, run_deep_forecaster]

__all__ = [
    "ALL_TOOLS",
    "run_deep_forecaster",
    "run_expert",
]
