# 3. The orchestrator starts research before a specialist

**Date:** 2026-12-23
**Status:** Accepted
**Source:** `docs/brainstorming/2026Dec23_brainstorm_v1_langchain-agents-refactor.md`
**Supersedes:** ADR 1 and ADR 2

## Context

The expert, the deep forecaster, the reporter, and the document handler each had their own path,
and the two that research each had their own search and reading code. A follow-up searched again
for pages the conversation had just read. A turn that needed both an answer and a forecast had no
path.

## Decision

The orchestrator is a LangChain `create_agent` with three tools: `web_researcher`, `expert`, and
`deep_forecaster`. Only `web_researcher` searches and reads. The orchestrator calls it for one source
list, `news` or `forecasters`, and then calls the specialist that writes from what was stored. The
conversation state holds the latest pages per list, and a new search replaces them. The orchestrator
writes every final answer and streams it. Code holds these rules:

- each specialist runs at most once per turn, `web_researcher` at most once per list;
- a specialist without pages from its own list returns an instruction to research first, and a
  turn that then ends without that research is an error;
- a turn that researches a list and ends without that list's specialist is an error;
- research has caps on searches, pages, model calls, and time;
- the quota is charged before the money is spent.

Every model call goes through OpenRouter. Provider calls for search and page reading stay in
`services/`, so ADR 1's per-agent copies are not used. ADR 2's model-driven search lives on in
`web_researcher`; its calculator does not.

The reporter, document mode, and calculations were removed. The tag `archive/pre-create-agent`
holds them.

## Consequences

- A follow-up can be answered from stored pages without a new search.
- The orchestrator rewrites the specialist's answer, so it can change a link or a vote count. The
  evals check both. This risk is accepted.
- A turn that fails after its forecast was written refunds the user, and the forecast stays in the
  conversation, where a follow-up can read it. This is accepted: `MAX_DAILY_REFUND_UNITS` caps
  refunds at one forecast per user per day.
- Whether a question is researched is the model's choice within the rules above, so cost and
  latency vary per question.
- Stored pages make checkpoints larger.
