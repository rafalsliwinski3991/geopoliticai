"""The orchestrator's tools."""

from agents.orchestrator.tools.deep_forecaster import deep_forecaster
from agents.orchestrator.tools.expert import expert
from agents.orchestrator.tools.web_researcher import web_researcher

ALL_TOOLS = [web_researcher, expert, deep_forecaster]

__all__ = ["ALL_TOOLS", "deep_forecaster", "expert", "web_researcher"]
