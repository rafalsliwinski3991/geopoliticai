"""Reporter agent's own hardcoded config.

Same rule as `agents/expert/config.py` and `agents/orchestrator/config.py`:
edited here directly, passed explicitly into node calls, never read from the
environment.
"""

from __future__ import annotations

from shared.config import LLMSettings

# The outline reads the whole thread (brainstorm Q15), so it needs a large
# window and native structured output.
OUTLINE_LLM_SETTINGS = LLMSettings(
    model="gpt-5.4-mini",
    temperature=None,
    timeout_seconds=120.0,
    max_output_tokens=8_192,
    reasoning_effort="medium",
)

# The report's output budget covers both reasoning and visible text.
# Deep synthesis needs more than the default timeout; nginx allows 600s of
# silence between frames and the browser aborts at 15 minutes, so 300s
# leaves room to report a failure.
REPORT_LLM_SETTINGS = LLMSettings(
    model="gpt-5.4-mini",
    temperature=None,
    timeout_seconds=300.0,
    max_output_tokens=32_768,
    reasoning_effort="medium",
)

# Sorting one typed line while the thread is paused. Same shape as the
# orchestrator's classifier: short, cheap, deterministic, user waiting on it.
INTENT_LLM_SETTINGS = LLMSettings(
    model="gpt-4o-mini",
    temperature=0.0,
    timeout_seconds=20.0,
    max_output_tokens=512,
)

# Newest-first character budget for the transcript. ~400k characters is roughly
# 100k tokens, leaving room for the prompt and the reasoning budget.
# Truncation is silent by decision (Q7A) and is the real
# safety net now that the reporter reads the whole thread (Q15). The number was
# put to the user and confirmed; the worst case it admits is ~700k input tokens
# for one report driven to the revision cap.
MAX_TRANSCRIPT_CHARS = 400_000

# Each revision round costs exactly one outline call (measured), so per-round
# cost is bounded. Hitting this *ends the run* (see `nodes/outline.py`) rather
# than merely declining to call the model again — a cap that only stops the
# model call leaves the pause unresolvable and `revisions` unbounded (measured).
# Q4 left the cap undecided and the brainstorm flagged it as needing a number.
MAX_REVISION_ROUNDS = 5
