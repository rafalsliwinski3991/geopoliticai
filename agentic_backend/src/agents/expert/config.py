"""Expert agent's own hardcoded config, separate from its editorial policy.

Editorial policy (which domains and paywall handling) lives in
`agents/web_researcher/consts/`. This module holds the model's settings,
edited here directly rather than read from the environment.
"""

from __future__ import annotations

from shared.config import LLMSettings

EXPERT_LLM_SETTINGS = LLMSettings(
    model="openai/gpt-6-luna",
    temperature=None,
    timeout_seconds=120.0,
    max_output_tokens=16_384,
    reasoning_effort="low",
)
