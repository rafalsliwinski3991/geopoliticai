# Notes

Facts about this repository's AI harnesses that cannot be read off the
filesystem. `make inventory` fails when a Claude command or skill has no
counterpart under OpenCode, Copilot, or Antigravity; this file explains the deliberate
exceptions and everything else it cannot check. Keep only what a directory listing cannot tell you: a reason, a
deliberate absence, a launch incantation.

## Guidance files

`CLAUDE.md` is the single source of truth. `AGENTS.md` and
`.github/copilot-instructions.md` are pointers at it, so no harness reads a
second, drifting copy of the repository map.

## Skills

Claude Code's `.claude/skills/` is canonical. `.opencode/skills/` and
`.agents/skills/` hold symlinks into it, created by `make link-skills`, so they
cannot drift. OpenCode-only and Antigravity-only skills may be added in their
respective directories as real directories and are left untouched by that target.

`swarm` is excluded from all non-Claude harnesses (`SKIP_SKILLS` in the
`Makefile`, read by `sync-copilot` and `link-skills` alike). It needs the
`@langchain/quickjs` code interpreter and a `swarm_task` PTC tool, which none of
them provides; loading it there would offer the model tools that do not exist.
`e2e` is excluded from copies and links, but Copilot CLI discovers it directly
in `.claude/skills/`. It uses this repo's Compose stack and is user-invoked.

`disable-model-invocation: true` is honoured by Claude Code only. OpenCode and
Antigravity load every skill they find and keep no invocation flag.

The TypeScript quickstarts were deleted from all harnesses: this repository is
Python, and `frontend/chat/` is React without LangChain.

## Commands

OpenCode loads both `.opencode/command/` and `.opencode/commands/`. This
repository uses the singular form only; the plural directory was removed after
two commands existed in both with different bodies and undefined precedence. The
two generic review commands it also held (`review`, `plan-review`) are replaced
by the `rs-code-review` and `rs-improve-plan` ports, not dropped.

OpenCode command copies are the Claude originals with `argument-hint` and
`allowed-tools` (neither of which OpenCode reads) replaced by `agent: build`
and `model: opencode-go/glm-5.3-flash`. Their bodies match apart from the
steps that name a tool, path, or helper only Claude has, which each port
writes for its own harness (the `question` tool, `.opencode/` paths).

`rs-implement-plan` goes further: OpenCode's
version has its own body, which dispatches the `.opencode/agents/` workers
(`plan-implementer`, `plan-retry`, `plan-unit-auditor`, `plan-final-review`),
so its behaviour is kept in step with Claude's by hand.

No port carries a harness note above its body. Where a Claude command
dispatches one of its subagents, the OpenCode and Copilot versions of
`rs-code-review`, `rs-improve-plan`, and `rs-plan-from-brainstorm`, and
Copilot's `rs-implement-plan`, make that pass themselves, because neither
harness keeps static lens agent files. Antigravity defines and invokes every
subagent at runtime with `define_subagent` and `invoke_subagent`
(`Model: "inherit"`). For `rs-improve-codebase`, Claude Code, OpenCode, and
Copilot each have their own `architecture-scout` and `structure-scout`
(`.claude/agents/`, `.opencode/agents/`, `.github/agents/`), while Antigravity
defines and invokes both read-only scouts at runtime the same way.
All three non-Claude ports also write the page locally where Claude Code
publishes an artifact, as `rs-explain-plan` and `rs-guidebook` do.

`make inventory` checks only that a port exists under each harness, never
whether its body still matches the Claude original. That match is verified by
hand and by the Harness Audit workflow; a passing check is not evidence of it.
Agents are not checked: each harness keeps a deliberately different set.

## Session artifacts

`rs-brainstorming` writes `docs/brainstorming/<YYYYMonDD>_brainstorm_v<N>_<topic-slug>.md`.
`rs-plan-from-brainstorm` writes `docs/plans/<date>_plan_<topic-slug>_v<N>.md`,
reusing the brainstorm's date with its own topic slug.

## Copilot

Copilot CLI reads `.claude/skills/`, `.claude/agents/`, and `.claude/commands/`
as well as `.github/skills/` and `.agents/skills/`. Project skills under
`.github/skills/` take precedence. `make sync-copilot` copies the shared skills
there and generates a CLI skill for each Copilot prompt, so CLI uses the
Copilot workflow rather than the Antigravity skill of the same name.
`swarm` is disabled for CLI in `.github/copilot/settings.json` because it needs
the QuickJS PTC runtime. Invoke `/e2e` explicitly to generate or run E2E tests.

Claude commands are ported to `.github/prompts/<name>.prompt.md` for VS Code.
CLI does not load these prompt files directly: each generated
`.github/skills/<name>/SKILL.md` reads its corresponding prompt and passes the
user's arguments. Prompt frontmatter is VS Code metadata, not CLI permissions.
Copilot runs helpers as custom agents in `.github/agents/` through its `agent` tool; only
`rs-improve-codebase`'s port uses them so far.

`make sync-copilot` rebuilds `.github/skills/` from scratch rather than copying
over it, so a skill deleted from `.claude/skills/` disappears downstream too.
Anything hand-written under `.github/skills/` is destroyed with it: edit
`.claude/skills/` or `.github/prompts/` and re-run the target.
`.github/prompts/` is maintained by hand. CLI also reads project MCP servers
from `.mcp.json`; other integrations, such as Asana, need their own configured
server. Use `/env` to check what the current session loaded.
CLI loads project settings and MCP servers only after the repository is trusted;
restart or reload the session after changing the harness.

`make link-skills` prunes only symlinks, leaving OpenCode-only and
Antigravity-only real directories in place, and refuses to link a canonical
skill whose name is already taken by one of them. Linking over it would put the
symlink inside that directory, where it dangles and `make inventory` reports
the skill as missing.

## Antigravity

Antigravity reads workspace rules from `AGENTS.md` (which symlinks to `CLAUDE.md`)
and workspace skills from `.agents/skills/<name>/SKILL.md`. Because Antigravity
treats every skill in `.agents/skills/` as both a slash command (`/rs-*`) and a
model-discoverable skill (`.agents/workflows/` is deprecated), the fourteen
`rs-*` commands live as real directories `.agents/skills/rs-*/SKILL.md` alongside
the symlinks `make link-skills` creates for the shared `.claude/skills/` skills.
Antigravity command skills keep only `name` and `description` in YAML frontmatter
and use Antigravity's native tools (`ask_question`, `define_subagent`,
`invoke_subagent`, `read_file`, `write_file`, `edit_file`, `run_command`,
`search_web`), writing run logs to `docs/harness_logs/antigravity/` and GitHub
comments with the `ANTIGRAVITY: <MODEL_NAME> ->` prefix.
