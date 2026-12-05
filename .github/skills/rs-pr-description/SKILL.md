---
name: rs-pr-description
description: "INVOKE THIS SKILL before writing or updating a pull-request body (gh pr create, gh pr edit, /ship, or a harness command): it sets the headings, the Summary visual, Merge Danger, Evidence, and the Source lines."
---

# Pull-request description

This skill owns a PR body's structure: which headings, in which order, and what goes under each. Load
the `rs-writing-for-people` skill too and write every sentence by it. Where the two disagree, this skill
wins on structure (headings, the Summary visual, the Merge Danger and Evidence lines) and
`rs-writing-for-people` wins on wording.

Summary, Evidence, and Merge Danger come from the `pr` skill in
[mattpocock/skills](https://github.com/mattpocock/skills) by Matt Pocock (MIT; see
`MATTPOCOCK-SKILLS-LICENSE`), which credits `show-me` by Dex Horthy in
[humanlayer/skills](https://github.com/humanlayer/skills) (MIT; see `HUMANLAYER-SKILLS-LICENSE`).

## Facts

Take every fact from what the caller supplies: the plan, the ledger or loop file, the diff, and the
commands run in this session. Never invent one. The body stands alone: a reviewer understands it
without opening the plan, the ledger, or the brainstorm, so say in plain words what they say and name
no plan or brainstorm path. A section with nothing to report is one line, such as "Audit clean.".
When the target repo has a glossary (`GLOSSARY.md`, `CONTEXT.md`, or
`UBIQUITOUS_LANGUAGE.md`, at the root or in `docs/`), use its terms.

## The body

Write the headings your variant keeps (see Variants), in this order:

```markdown
## Summary
<two to four plain sentences: what a user or developer sees change>

<one visual, by "Summary visual">

## Merge Danger
Door: <one-way | two-way>, <the triggering file, or "no one-way trigger">
Blast Radius: <none | module | service | consumers | users | data>. <optional short note>

## Why
<the problem this PR solves and why this approach, in one to three plain sentences>

## Evidence
Before: `<test>` FAILED (<failure line>)
After: `<test>` passed
<each gate command with its result; every live or smoke gate that failed or is still open; or "All gates green.">

## How to review it
1. `<path>`: <what to check there>
<one line per file, in the order a reviewer should read them: riskiest first, tests last>

## Review findings
<audit verdicts and every Minor kept; review findings on this PR's files and what was done with each;
each commit added after a failed check or a finding, as `<sha> <subject>`, with its cause; or "Audit clean.">

## Source

- Asana: <task URL>
- GitHub: Closes #<n>
- GitHub: Refs #<n>
- Aikido: <issue id> <issue link>
```

End the body with the pull-request attribution line the harness supplies, if it supplies one.

### Summary visual

Pick one visual, the smallest that makes the point, and put it under the sentences it supports.
Prefer a text tree:

- pseudocode for logic;
- a call tree for control flow;
- a component tree for UI structure;
- a shallow file tree for file responsibilities;
- a `diff` block of one of these when the shape already exists and the point is what changes.

```diff
 src/
 ├── commands/
+│   └── export.ts       # writes the CSV
 └── sessions/
```

Use a Mermaid sequence diagram only when three or more components interact. Keep it to participants
and arrows: you cannot preview it, and GitHub shows a syntax error as an error box.

### Merge Danger

**Door.** Judge it from the diff. It is one-way when the diff contains any of these triggers. Quote the
first triggering file:

- an added or changed database migration, or a script that backfills or rewrites stored data;
- deleted stored data: a dropped table or column, or a delete run against real data;
- a changed interface that callers outside this change rely on: a published library's exported API,
  an HTTP route or payload, a message or webhook payload, a CLI flag, or a format another tool parses;
- a renamed or removed environment variable or config key;
- a bumped published package version;
- an irreversible external effect: sending messages, charging money, or writing to a third-party API.

With no trigger, write `Door: two-way, no one-way trigger`. That line claims only that no listed
trigger is in the diff; add a note when you see a risk the list does not name.

**Blast Radius.** One word from this list. When several apply, take the last one that does:

| Word | When |
|---|---|
| `none` | only docs, comments, or tests change |
| `module` | one module or package of this repo |
| `service` | several modules of one deployable |
| `consumers` | callers outside this repo: clients, other services, CLI users |
| `users` | what end users see or do |
| `data` | stored data or its schema |

Add a short note after the word when the reader needs it to judge the risk.

### Evidence

- `Before:` quotes each failing test's name and failure line as they were recorded when the test first
  failed: the implementer's RED evidence, the ledger, or the loop file. When none was recorded, write
  `Before: not recorded`. A failure re-run or reconstructed for this line is not evidence.
- `After:` the same test passing. Write one Before/After pair per recorded test.
- A change with no behavior change (docs, config, generated code) writes
  `No behavior change; checked with <command>` in place of the pairs.
- Then each gate command with its result, and every live or smoke gate that failed or is still open.

### Source

`## Source` is a contract, not prose: `rs-gh-stack-merge` parses these lines to close the sources, and
lists any other line as manual. Keep the heading and the four line prefixes verbatim, one source per
line. The stack-layer and single-PR variants always write the section. A unit the user confirmed at the
checkpoint has no source gets the single line `- None (confirmed at checkpoint)`, which
`rs-gh-stack-merge` lists as manual. The loop and ad-hoc variants leave the section out.

## Variants

| Variant | Caller | Headings kept |
|---|---|---|
| Stack layer | `rs-implement-plan`, a stack | all seven, built from that unit |
| Single PR | `rs-implement-plan`, one PR | all seven, for the whole plan |
| Loop | `rs-implement-from-brainstorm-in-loop` | a placeholder while it runs; afterwards all but `## Source` |
| Ad-hoc | `/ship`, a PR opened by hand, any other tool | Summary, Merge Danger, Evidence, How to review it; Why when the reason is known; Review findings when a review ran |

**Stack layer.** A GitHub issue is `Closes` on the last unit that delivers it and `Refs` on every
earlier one. The caller says which later units list the same issue.

**Single PR.**
- "Why" covers the whole change.
- Evidence, "How to review it", and "Review findings" are grouped by unit, in plan order, each group
  headed by what that unit does in a few words.
- `## Source` lists every unit's sources, with every delivered issue as `Closes`.

**Loop.** Three writes:
1. While the loop runs, the body is only this placeholder:

   ```markdown
   Work in progress: this branch is still being built against the checklist below.

   | Item | Check | Owner |
   |---|---|---|
   | <item> | <command or user confirmation> | <agent or user> |
   ```

2. At loop exit, before the review, write the full body. "Why" states the problem the slice solves.
   Evidence has one line per checklist item with its check and its last result, followed by the
   Before/After pair for the test that turned the item green, taken from the loop file. "Review
   findings" says `Review pending.`
3. After the review fixes are committed, refresh the body. Evidence comes from the re-run checks, and
   "Review findings" lists the review's findings and what was done with each.

**Ad-hoc.** Evidence comes from tests run now. `Before:` stays `not recorded` unless a failure of that
test was seen earlier in this session.

## Repo templates and other tools

- A repo PR template is `pull_request_template.md` (any case) at the root, in `docs/`, or in
  `.github/`. When one exists, write Summary, Merge Danger, and Evidence first. Then fill in the
  template's headings, then the variant's other headings the template does not cover, and put
  `## Source` last. Tick a template checkbox only when a supplied fact supports it. A
  `PULL_REQUEST_TEMPLATE/` directory holds several templates; use one only when the user names it.
- Inside `/ship` or any other tool that writes a PR body, write these sections too. Use the ad-hoc
  variant unless a harness command supplied the data.
