"""Progress copy the orchestrator's own tools emit.

`config.py` holds tunable settings; this holds product surface, per the repo's
`consts/` rule. `api.stream._generate` encodes the frame into an SSE frame
verbatim, so everything here must stay a hardcoded literal: nothing
model-produced or user-produced may ever reach this channel.
"""

from shared.frames import ProgressFrame

EXPERT_PROGRESS = ProgressFrame(node="expert", label="Analysing the sources...")
