# 1. Agents may own their provider code

**Date:** 2026-12-12
**Status:** Superseded by [ADR 3](0003-orchestrator-researches-before-a-specialist.md)
**Source:** `docs/brainstorming/2026Dec12_brainstorm_v1_expert-v2-create-agent.md`, Q15

## Context

CLAUDE.md puts every call to a provider in `src/services/`, and agents import services. The
expert_v2 agent needs new web search (Brave) and page reading (httpx, trafilatura, pypdf). The
old `services/web_search.py` and `services/page_reader.py` stay unchanged because the deep
forecaster still uses them.

## Decision

expert_v2 keeps its Brave search and page-reading code inside `agents/expert_v2/` rather than
in `services/`. These modules keep the services' rules: a timeout on every call, a
`PipelineError` subclass on failure, and the `brave_search` and `fetch_source` spans.
CLAUDE.md's `agentic_backend` layer paragraph is amended to allow this.

## Consequences

- One agent's whole behaviour can be read in one directory.
- For a while there are two search and fetch implementations: the old services, used by the
  forecaster, and v2's own.
- Before the forecaster can reuse v2's code, that code must move into `services/`; another
  agent must not import from `agents/expert_v2/`.
