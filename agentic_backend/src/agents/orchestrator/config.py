"""Orchestrator agent's own hardcoded config.

Same rule as `agents/expert/config.py`: edited here directly, passed
explicitly into node calls, never read from the environment.
"""

from __future__ import annotations

from shared.config import LLMSettings

# The orchestrator writes every final answer, a whole forecast included, so its
# ceiling and timeout are those of a long answer.
ORCHESTRATOR_LLM_SETTINGS: LLMSettings = LLMSettings(
    model="openai/gpt-6-luna",
    temperature=None,
    timeout_seconds=180.0,
    max_output_tokens=16_384,
    reasoning_effort="low",
)

# The most model calls one turn may make. Both specialists take five (two
# searches, two specialists, the answer); the rest is room to correct itself.
MAX_MODEL_CALLS = 8

# A chat turn is two messages and a research turn six (the question, two tool
# calls with their results, the answer). Counting messages bounds the number of
# exchanges, not their size: a cheap bound, deliberately, not a cost budget.
HISTORY_WINDOW_MESSAGES = 40
