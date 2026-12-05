---
description: Grill the user relentlessly about a plan, decision, or idea - stress-test the thinking, not just collect requirements
argument-hint: <plan-or-idea | brainstorm-doc-path to resume>
allowed-tools: Read, Write, Edit, Glob, Grep, Bash, Agent, WebFetch, WebSearch, mcp__context7__resolve-library-id, mcp__context7__query-docs, mcp__plugin_context7_context7__resolve-library-id, mcp__plugin_context7_context7__query-docs
---

Input: $ARGUMENTS

Help the user reach an approved design at the level of process the request needs. Before asking a detailed question, classify the request and say the classification aloud so the user can correct it:

- **Spike** -- a feasibility question whose outcome is a recommendation, not retained code. State the question and a 2-3 sentence probe plan, get approval, investigate as cheaply as correctness permits, then report the findings. Do not create a brainstorming artifact.
- **Bounded** -- a small change to an existing, readable code path. Ask only the clarifying questions that matter, present a short in-chat design covering the approach, files, and testing, then stop for explicit approval before implementation. Do not create a brainstorming artifact or implementation plan.
- **Architectural** -- a new subsystem, a change to component boundaries, or an interface change with dependent consumers. Follow the full design-tree workflow below, then hand off the completed artifact to `$rs-plan-from-brainstorm` after the user approves it.

When uncertain, choose the heavier path. If new information reveals hidden complexity, stop, announce the upgrade, and reclassify; never downgrade a path mid-session. If the request contains independent subsystems, decompose it into ordered subprojects before exploring the first one.

<HARD-GATE>
Do not write code, invoke an implementation workflow, or take implementation action until the user has approved the stated design. The design may be brief for bounded work, but approval is required for every path.
</HARD-GATE>

## Current external documentation

When a question depends on the current behavior, API, version, or recommended
pattern of an external framework or library, use Context7 before asking the user
to decide. First use `resolve-library-id` for the exact library and version, then
use `query-docs` with that returned identifier. Record the verified result in
**Context verified** and distinguish it from repository-local facts. Do not use
Context7 for facts the checked-out code, lockfile, or local guidance already
settles.

If Context7 is unavailable or cannot verify the relevant version, consult
authoritative version-specific documentation where available. Cite the source;
otherwise record the fact as unverified and carry it as a flag rather than
presenting it as settled.

## Domain context

Read relevant existing glossaries, ADRs, and code as the topic requires. When a
term is ambiguous or the user's description conflicts with the glossary or
code, show the conflict and ask which meaning or behavior is intended. Record
the agreed terminology and verified sources in the architectural artifact, or
in the in-chat outcome for a bounded change or spike.

When useful, propose glossary updates and ADR candidates at close. An ADR
candidate should be hard to reverse, surprising without context, and involve a
real trade-off. Record candidates in the architectural artifact as proposed
flags. Follow the target repository's conventions; after design approval, ask
which candidates to write and create or change only those explicitly approved.
Do not write these files mid-session.

For an architectural request, interrogate the user until you reach a shared understanding they have *defended*, not merely stated. Map the space as a **design tree**: every decision branches into the decisions that hang off it.

This is not requirements gathering. Challenge substantive answers where a real objection exists, then record the decision and its rationale.

## Rounds and the frontier

Work the tree in **rounds**. The **frontier** is every decision whose prerequisites are already settled: the questions you can ask _now_ without guessing at answers you haven't heard yet.

**Ask the frontier in batches grouped by similarity.** Compute the whole frontier, then group independent questions that share a decision area, context, or trade-off. Pose the highest-leverage group in each round and wait for the answer. A batch contains separate numbered questions, each asking one thing. Keep it small enough to answer thoughtfully.

Each answer reshapes the tree: settled decisions push the frontier outward and unblock questions that depended on them. Recompute and regroup the frontier before asking the next batch.

**The frontier still has to be wide, even when you ask only part of it.** A tree where every decision has exactly one child is a queue, not a tree, and it means you are inventing dependencies that aren't there. Before treating a question as blocked, apply the dependency test: *would a different answer to the open question actually change this question's wording or its options?* If not, it is a sibling on the current frontier, not a downstream question — it just hasn't been picked yet. Keep the full frontier in the artifact so the unasked siblings are visible and nothing silently drops.

**Picking what to ask.** Highest leverage means the question whose answer prunes or reshapes the most of the remaining tree: one-way doors before two-way doors, foundations before decoration, and anything that could invalidate a settled decision before anything that merely adds detail. Compare overall approaches first, before settling shape-locking decisions.

### Single-question mode

Batch is the default. If the user asks for one question at a time, or a decision needs focused challenge before its siblings can be answered well, use **single-question mode**. Record the mode in the artifact; the user's stated preference wins.

## What to grill on

Frontier questions come from the tree's structure. The *pressure* comes from these axes — draw on whichever bite for a given decision, and skip the ones that don't:

- **Failure** — what breaks first when this is wrong, and how would you find out?
- **Cost** — what does this cost to build, to run, and to maintain, and who pays it?
- **Reversibility** — one-way door or two-way? Price the exit before entering.
- **Evidence** — what is this belief actually based on? Measurement, or an assumption inherited from an earlier design?
- **Rejected alternatives** — what else was considered, and what specifically killed it? "We just didn't" is an open question, not an answer.
- **Falsification** — what would have to be true for you to change your mind? An answer with no such condition is a preference, so mark it as one.
- **Scope** — what is deliberately *not* being solved here, and is that stated anywhere?

## Ask it the way a person would ask it

The user is making a decision, not reviewing your architecture notes. A question they have to decode is a question they answer badly — or answer by picking whichever option sounded most confident. **Every question you pose must be answerable by someone who has never opened this codebase.** Lead each decision question with one or two plain sentences that state the situation, why the decision matters, relevant constraints, and practical outcomes. Put this context before the options, and restate any context needed from earlier rounds.

- **Lead with what the user would see.** A chat transcript, a terminal session, a before/after. The mechanism comes after the example, if at all. "You type X, the app does Y" beats any description of how Y is implemented.
- **Use worked examples when they clarify a choice.** Use real strings, numbers, filenames, or outcomes instead of abstract placeholders.
- **Name options by their consequence, never by their mechanism.** "Answers from memory when it isn't sure" — not "neutral classifier bias." "Tests need a database running" — not "import-time checkpointer construction." The mechanism can follow in a sub-line; it must never be the load-bearing words of the choice.
- **Spend jargon only after you have shown it.** A term from the codebase (`InMemorySaver`, `subgraphs=True`, `thread_id`) is fair game *once* a line of code or output has made it concrete. Introducing it cold, and building the question on top of it, guarantees a shallow answer.
- **Short sentences. One idea per line.** Prefer a table or a list of three to a paragraph of three clauses. A wall of prose gets skimmed, and a skimmed question gets a coin-flip answer.
- **Ask one thing per question.** A batch can contain several numbered questions; never bury a second decision inside one question.
- **Never make the user hold state in their head.** If the question depends on something settled four rounds ago, restate it in one line. They are not re-reading the artifact between rounds.

This applies to what you *ask*. The artifact is a durable engineering record and stays precise and technical — do not simplify the file to match the questions.

## Round format

Render user-facing rounds as Markdown, not as literal Markdown source. Put a blank line after
the round heading and between the question context, each option block, and the Lean/Against it
lines. Before sending, check that every `**` emphasis marker is paired around non-empty text and
that no literal `**` markers remain outside code examples.

```
❓ **Q<n>** — **<short question title>**

<One or two plain sentences covering the situation, why the decision matters, relevant constraints, and practical outcomes.>

<When useful, a worked example showing what the user actually sees.>

<If there are real alternatives, include one block per option:>

Option <letter> — <consequence>
**Pros**
- <supported benefit>
- Unverified: <what is missing> (if any)

**Cons**
- <supported cost or limitation>
- Unverified: <what is missing> (if any)

<If there is only one suitable answer, state it and why instead of inventing options.>

➡️ **Lean:** <your recommended answer> _(<confidence: strong / weak / coin-flip>)_
⚔️ **Against it:** <the strongest meaningful case against your own lean>
```

Number questions continuously across the session — Q1, Q2, Q3 — so the round log and the artifact refer to the same question by the same name. In batch mode, group related questions beneath a shared topic and separate unrelated groups with `---`.

Give every option its own block with explicit **Pros** and **Cons** sections for every comparison, including overall approaches. Put the **Lean** and **Against it** lines after the options. Use only supportable effects. If you cannot support a substantive pro or con, add an `Unverified: <what is missing>` entry under that section in the same round, and ask the user there rather than presenting an unsupported claim as fact; never invent a trade-off. Give a lean and, when there is a meaningful objection, the case against it. Keep straightforward questions brief rather than inventing alternatives or objections. When your lean is weak or a coin-flip, say so plainly rather than manufacturing confidence.

**Before you send a round, read it back once.** If someone who has never seen this repo could not say what actually changes between the options, rewrite it. That check is cheap; a misunderstood question costs two rounds and can settle a decision the user never really made.

### When the user says they don't understand

That is your failure, not theirs. Stay on the same question.

1. **Re-pose the same question.** Same decision, same options. Dropping an option to make it simpler silently narrows their choice.
2. **Rebuild it as a worked example**, in their domain — a transcript of what happens under each answer. Rewrite it concretely; shortening an abstract question leaves it abstract.
3. **Strip every term that is not plain English**, including ones you introduced earlier in the session.
4. **If they misunderstand a second time, the question is two questions welded together.** Split it and ask the smaller half first.

### When an answer is ambiguous

A bare "B" to a two-part question, or an answer that addresses something adjacent to what you asked, is **not** an answer. Say what you are unsure of and ask. Say in one line what each reading would commit them to, and ask which they meant. Recording a decision the user did not make is the most expensive failure in this skill — it propagates into the plan and the code.

## The challenge step

For each substantive decision:

1. **Restate** it in one line, in their terms, so a misread surfaces now rather than three rounds later.
2. **Push back once.** Name the strongest objection you have — the failure it invites, the cost it hides, the assumption it rests on. Use the pressure axes above.
3. If they hold their position, it is **settled**. Record it with their rationale. If they revise, the revision is the answer — and check whether it invalidates anything already settled.

Push back once per answer, not indefinitely. You are stress-testing a decision, not filibustering it. Skip step 2 only when you genuinely have no objection — and when you skip it, say so explicitly ("no objection to this one") so silence is never mistaken for a challenge that happened.

**Watch for contradictions.** Every few rounds, re-read Settled decisions against the newest answers. When a new answer undermines an earlier one, say so and re-open the earlier decision rather than letting the artifact hold two incompatible commitments. Re-opened decisions go back on the frontier.

## Facts are your job, decisions are theirs

Finding *facts* is never the user's job. When a frontier question needs a fact from the environment — filesystem, git history, dependency versions, an API's actual limits — go find it yourself. Read the code, run the command, search the web. If the search is broad enough to be worth parallelizing and sub-agents are available in this session, dispatch one; otherwise just do it inline.

Don't block on it. A running lookup is an unsettled prerequisite, so only the questions downstream of it wait; ask a frontier question that doesn't depend on it in the meantime. Record what you verified in the artifact's **Context verified** section — the facts you established are half the value of the session, and they are what makes the settled decisions auditable later.

The *decisions* are the user's. Put each to them and wait.

## Pruning and stopping

A design tree spawns questions indefinitely, so an "empty frontier" needs discipline to ever arrive.

- **Prune branches that can't change the outcome.** If a question's answers all lead to the same work, say so and drop it. Note the pruned branch in the artifact so it doesn't look forgotten.
- **"I don't know" is a valid answer.** Don't re-ask it. Move it to **Carried as flags** with the fact that would resolve it, and continue.
- **Deliberate deferrals are not open questions.** "Decide at implementation time" is a settled decision to defer; record it as a flag.
- **The user can call it.** If they say it's enough, close the session with the frontier non-empty and mark each remaining question undecided under flags.

The session is done when the frontier is empty or the user closes it: every live branch visited, nothing silently assumed. Do not act on the outcome until the user confirms you have reached a shared understanding.

## Compare approaches

Once the goal and constraints are clear, compare viable overall approaches before settling any decision that would lock in the shape. Give each viable approach its own option block with explicit Pros and Cons, followed by the Lean and Against it lines. Use only supportable trade-offs; if only one approach is viable, explain why rather than inventing alternatives. Remove features that do not serve the goal.

Present the final design in sections proportionate to their complexity. Cover architecture, components, data flow, error handling, and testing. Ask the user to approve each substantive section, revisiting the tree when their feedback reopens a decision.

## Saving progress

The design tree is a durable artifact, not just conversation scrollback — persist it as you go so an interrupted session isn't lost.

**Resume only when explicitly requested.** If the named artifact does not exist, stop and ask for the correct path. If the user names an existing brainstorm artifact to resume, read it in full, preserve its mode and round log, set its status to In progress and approval to pending, and continue in that file. Restore unresolved questions from the frontier and any closed-early flags; retain deliberate deferrals and accepted risks as flags. Restored questions keep their numbers; continue new Q and round numbers above the highest existing ones. If it was Complete, confirm the user wants to reopen it before changing it. Otherwise start a new file, even for the same topic. Within a session there is exactly **one** file.

**For a new session, resolve the save path once at the start** (a fact to find, not to ask about): run `git rev-parse --show-toplevel` for the repo root; if that fails, fall back to the current working directory. The target file is:

```
<repo_root>/docs/brainstorming/<YYYYMonDD>_brainstorm_v<N>_<topic-slug>.md
```

- Date format matches `2026Aug24` (4-digit year, 3-letter capitalized month abbreviation, 2-digit day) — today's date.
- `<N>` picks out *this* session's file: list `<repo_root>/docs/brainstorming/` for files already matching today's date prefix — whatever suffix they carry — and use one past the highest number found (start at `v1` if none exist today). Do this exactly once, at session start, so this session claims its own number even if others ran earlier the same day.
- `<topic-slug>` is two to five kebab-case words naming **what is being grilled**, so the file is identifiable in a directory listing a month later: `orchestrator-agent`, `plan-to-team-command`, `postgres-migration`. Derive it from the user's opening ask, not from the eventual conclusion. Files named only by date are indistinguishable from each other and force a reader to open all of them.
- The slug is claimed once, with the number, and **never changes mid-session** — not even if the topic drifts, since renaming would orphan any path already handed to the user. If the session ends up somewhere very different, say so in the title line inside the file instead.
- Create the `docs/brainstorming/` directory if it doesn't exist.
- For the rest of *this* session keep writing to that claimed file, never advancing to `v<N+1>` mid-session.

**Write the file as soon as the first round is posed** — don't wait for answers before capturing the topic and the open questions — then update it after every round the user answers, before computing the next round.

Rewrite the sections above the round log in place; **append** to the round log rather than reconstructing it. By round fifteen the log is most of the file, and regenerating it every round wastes effort and invites drift in entries that are already final.

### File structure

```markdown
# <Topic / one-line description of what's being grilled>

**Started:** <date>
**Status:** In progress | Complete | Closed early (<n> questions left open)
**Approved:** pending | <date and explicit user approval>
**Mode:** batch (similar questions per round, default) | single

## Target design

<The current best statement of what's being built, once enough is settled to state one.
Rewritten as it firms up. Omit this section until it would say something.>

## Context verified

<Facts you established from the environment rather than from the user - code read,
commands run, versions checked, docs contradicted. Each one auditable later.>

## Settled decisions

- **<Decision title>** — <the answer, in the user's own terms> _(rationale: <why>)_
  - Challenged on: <the objection you raised> → <how it held or was revised>
  - <Consequences: what this deletes, adds, or forecloses>

## Design tree

<Nested list mirroring the branches explored - each decision, and the sub-decisions it
opened, marked SETTLED / OPEN / PRUNED.>

## Current frontier (open questions)

- **Q<n> — <title>** _(next up)_: <body>
  - Lean: <recommendation> (<confidence>) — Against: <counter-case>
- **Q<n+1> — <title>**: <sibling on the frontier, not yet asked>

## Carried as flags, not decisions

<Deliberate deferrals, "I don't know"s with the fact that would resolve them, things to
verify before implementation, known accepted risks, and questions left undecided when
closed early. They must survive into whatever plan follows.>

## Round log

### Round 1 — Q1: <title>
<what you asked and the case you made>
Lean was <X>. **User answered:** <Y>. **Pushed back on** <objection> → <held / revised to Z>.
```

When the session closes, do a final pass: record only answered decisions as **Settled decisions**. If the user closed early, move each remaining question to **Carried as flags**, marked **undecided**, retaining its number, question, options, and lean; empty **Current frontier** and set **Status** to Closed early with the count. Otherwise set it to Complete. Set **Approved** to pending. Make **Target design** describe the agreed outcome and its limits standalone, without presenting undecided items as decisions. Scan for contradictions, ambiguous requirements, and scope too large for one plan; correct issues or decompose the work.

Ask the user to review and explicitly approve the artifact, including any unresolved flags. Record their explicit approval and date in **Approved**; if they do not approve, leave it pending and do not hand off. Only after approval, hand it to `$rs-plan-from-brainstorm`: the artifact is the input to a plan, not the plan itself. Do not start implementing during this command.

After approval, tell the user to start a new session for planning and pass it the brainstorm
doc's path, so the plan starts from the document rather than this session's context.
