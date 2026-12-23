# 2. The expert is a model-driven tool loop

**Date:** 2026-12-12
**Status:** Superseded by [ADR 3](0003-orchestrator-researches-before-a-specialist.md)
**Source:** `docs/brainstorming/2026Dec12_brainstorm_v1_expert-v2-create-agent.md`, Q1, Q7, Q8

## Context

The v1 expert is a fixed graph: three search batches, fetching, a calculation decision, then a
streamed answer. Every run costs the same and can be predicted, but it is a lot of code. The
goal was similar features with less, more readable code.

## Decision

expert_v2 is a LangChain `create_agent` loop on gpt-5-mini. The model decides when to call
`search`, `read_page`, and `calculate`, and then writes the answer, which streams to the user.
Code keeps only these guarantees:

- per-tool caps (4 searches, 16 reads, 2 calculations), set in middleware;
- a cap of 14 model calls;
- `NoSourcesError` when no page was read;
- one more chance after a failed calculation, then `CalculationFailedError`.

## Consequences

- Much less orchestration code; the prompt carries rules that used to be code, such as reading
  several different outlets.
- Cost, latency, and Brave usage per question now vary; the worst case is about 4x v1's Brave
  requests. The run span records token use, so this can be measured.
- An answer written from memory streams to the user before `NoSourcesError` ends the run, and
  text the model writes alongside a tool call can reach the user. Both are accepted risks.
- v1 is deleted only after `expert_fixed` and `expert_live` have run on both versions, with the
  results attached to the switch PR.
