---
name: rs-implement-from-brainstorm-in-loop
description: Implement a brainstorm's design in a loop that ends when the user's definition of done holds, on a draft pull request reviewed each iteration
---

Input: the arguments the user passed after `/rs-implement-from-brainstorm-in-loop`.

Implement a brainstorm's design in a loop that ends when the user's definition of done holds. The first argument is the artifact path (`docs/brainstorming/*.md`); the rest, if any, names the slice to build. You write the code, the tests, and the loop file.

The loop file is `docs/harness_logs/antigravity/<YYYYMonDD>_<slug>/loop.md` (gitignored; `<slug>` is the artifact's topic slug). It holds the definition of done and one entry per iteration, and is exempt from `docs/harness_logs/TEMPLATE.md`: no header, no metrics table. Trust it and `git log` over your recollection. If it already exists, read it and check out the branch it records. If it records no pull request URL, Step 3 stopped partway: finish it from where it stopped. Make the seed commit only if the branch has no commit past the base. Push, and open the draft pull request unless `gh pr view loop/<slug>` already finds one. Record the URL, run the agent checks, then go to Step 4. Otherwise resume at Step 4.

---

## Step 1 — Read

Read the artifact in full and the code its decisions touch. Settled decisions are fixed. Carried flags are yours to resolve by reading, or to put to the user in Step 2. The slice is the argument's, else the whole Target design. Stop and ask if the artifact does not exist, if it has no Target design and no slice was given, or if the slice matches nothing in it.

## Step 2 — Clarify and define done

Ask before writing code. Use `ask_question` or a numbered chat list, and put every question in one round. Give each question a worked example, your recommended answer, and what each answer changes.

1. **Scope.** The slice, restated in one line, and what is out of scope.
2. **Definition of done.** Propose a checklist from the artifact. Each item is a **check**: a command whose exit code decides, or an observable the user confirms by name. Examples: `make test` exits 0; the project's focused test command passes; "the user reads the new response and agrees". An item nobody can check ("works well") goes back for rewording until it is checkable.
3. **Budget.** Maximum iterations (recommend 8).
4. **Base and delivery.** Ask explicitly for the base branch: `loop/<slug>` starts from it and a draft pull request against it opens once the branch is cut (recommend the repo's default branch). When the loop exits, turn the draft pull request over for final review?
5. **Open flags.** Each carried flag you could not resolve by reading.

Then restate scope, the checklist as a table (item, check, owner: agent or user), the budget, the base branch, and delivery. Wait for the user's explicit approval. The approved checklist is the loop's exit; only the user changes it afterwards.

Recommend the `/goal` slash command with the one-line condition to set, so Antigravity holds the loop open until the goal is achieved.

## Step 3 — Branch and loop file

If `.agents/skills/rs-pr-description/SKILL.md` is missing, stop and report that it must be copied with this skill; never write a PR body without it.

Stop and ask if the working tree has uncommitted changes or `loop/<slug>` already exists. Otherwise cut `loop/<slug>` from the approved base branch. Create the loop file with the approved table, the budget, the branch name, and an empty iteration log. Then make one empty seed commit (`git commit --allow-empty -m "Start loop: <slug>"`), push with `git push -u origin loop/<slug>`, and open one draft pull request. First write the body to a file in the scratchpad. The body is the loop placeholder from `.agents/skills/rs-pr-description/SKILL.md`: work in progress plus the checklist table. Then run `gh pr create --draft --base <base> --head loop/<slug> --title "<the slice's goal, in a few words>" --body-file <file>`, where `<base>` is the approved base. Record its URL in the loop file. The draft PR belongs to the loop itself, not to the delivery choice in Step 2: review runs on it whether or not the user later asks for delivery.

Run every agent check once and log its result. Each should fail now. If one already passes, stop and ask the user to reword or drop it before Step 4; it cannot close the loop as is.

## Step 4 — Loop

Repeat until the exit test (item 6) passes:

1. Pick the smallest slice that turns one unmet checklist item green.
2. Red: write the failing test by `.agents/skills/rs-unit-tests/SKILL.md` and watch it fail.
3. Green: write the smallest code that passes it, then run the narrowest check that covers it.
4. Gate: run the target repository's documented test and lint gates for each area touched. When they pass, commit. Log a suite that cannot run as not run, never as passed.
5. Log the iteration: what changed, each new test's name and its failure line from item 2, and each check's command with its result.
6. Exit test: run every agent check now, and ask the user for a verdict on each unmet user check, quoting the reply in the log. The loop exits when each agent check passes in this run and the user has confirmed each user check in their own words. Otherwise start the next iteration.

An item is met when its check ran in the current iteration and passed; the log quotes the command and the result.

Stop and report when the budget is spent, or when two consecutive iterations turn no agent check green (user checks do not count toward this). Say what you tried, and ask the user whether to change the checklist, extend the budget, or take another approach.

## Step 5 — Close

1. Push so the draft PR carries every iteration. Read `.agents/skills/rs-pr-description/SKILL.md` and `.agents/skills/rs-writing-for-people/SKILL.md`, and replace the placeholder with the loop variant's full body, built from the loop file and `git diff <base>...HEAD`, applied with `gh pr edit <url> --body-file <file>`. Then run `/rs-code-review` on it, fix the findings it posts — each arrives as a PR comment: apply it with the loop's red-green workflow, or hand it to `/rs-address-feedback` — and re-run every checklist check.
2. Update `CLAUDE.md` when the application codebase changed, as it requires.
3. Re-run the Step 4 gate, then commit the review fixes and any `CLAUDE.md` change. Ask the user to confirm each user check again against this committed version. Push, then refresh the description by the loop variant in `.agents/skills/rs-pr-description/SKILL.md`: Evidence from the checks re-run here, "Review findings" from the `/rs-code-review` findings and what was done with each.
4. When the user asked for delivery, verify the tree is clean and mark the draft pull request ready for review against the chosen base.
5. Report: the checklist table with evidence, the branch, the pull request URL.
