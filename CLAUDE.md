# CLAUDE.md

<!--
Maintainers: a line belongs here only if agents need it across tasks and cannot learn it from the
code, its config, or another guidance file. Name a constant instead of copying its value. Changes to
harness tooling (commands, skills, agents, plugins) need no update here. AGENTS.md is a symlink to
this file, so OpenCode, Copilot, and Antigravity read it too: name no tool or path that only one harness has.
-->

## Working rules

- Make the smallest correct change. Reuse a local pattern, the standard library, or an installed
  dependency before writing code; fix a shared root cause once; leave unrelated code alone and
  remove only what your change made unused.
- Pipeline failures raise a `PipelineError` subclass (`shared/errors.py`) whose `status` the API reports.
  Answer with the error, never with a degraded fallback.
- A behaviour change needs a focused test that goes red when the logic regresses. Run the narrowest
  check until it passes, then the area's suite below.
- Keep all module-level constants together after the imports, before any function or class.
- The root `.env` supplies the API, tests, Studio, and Compose. Never read, print, or modify it, and
  never commit a secret.

## Commands

- From `agentic_backend/`: `uv sync --locked --dev`, `make test`, `make lint` (ruff and
  `mypy --strict`; CI does not run it), `make format`, `langgraph dev`, `make test-integration`
  (needs a Postgres with pgvector, migrated by `make migrate-web` and `make migrate-agentic`), and `make loadtest`
  (the API against faked providers; README, "Load tests").
- From the root: `make test-web-backend` (needs the dev Postgres), `make test-web-integration`,
  `make migrate-web`, `make migrate-agentic`, `make e2e-user`, `make logs-SERVICE`; `make help`
  lists the rest.
- CI (`tests.yml`) also runs `uv run python manage.py test --exclude-tag=integration` in
  `web_backend/`, `npm ci && npm test && npm run build` in `frontend/chat/`, and, from the root,
  `uvx ruff check deploy/ scripts/` and `uvx pytest deploy/tests scripts/tests`.

## Layout

- `agentic_backend/` is the FastAPI app (import root `src/`), serving only the API. `web_backend/` is
  the Django service that owns accounts, admin, the public pages, and every user-keyed table.
  `frontend/chat/` is the chat SPA, served statically by nginx at `/chat`. The two Python services
  never import each other; they share only Postgres and the root `.env`. Never propose an HTTP, gRPC, or queue adapter
  between the two services: none is deployed, and one would break the thread and quota paths.
- The root `docker-compose*.yml` files are the live stack (`build:` for dev, `image:` for production,
  which only pulls). The root `Dockerfile` and `requirements.txt` are unused compatibility files;
  re-export `requirements.txt` (command in its header) whenever `agentic_backend/uv.lock` changes.
- Files named `rs-*`, `.rs-harness-version`, and the scripts `scripts/log_metrics.py`,
  `scripts/check_conventions.py`, and `scripts/conventions_baseline.txt` are gitignored copies
  written by the rs-harness repository's `scripts/install.py`: a fresh clone or worktree runs it,
  and an update needs `--force`, since it will not overwrite an ignored file. Change them in
  rs-harness, since the next install overwrites an edit made here.

```text
orchestrator     create_agent: model <-> tools (web_researcher, expert, deep_forecaster) -> END;
                      it writes every final answer
web_researcher   create_agent with `search` and `read` over one source list
expert           one model call, no tools, over stored news pages
deep_forecaster  START -> draft_claims -> council_round_1 -> council_round_2
                      -> tally -> write_analysis -> verify -> END
                      verify -> write_analysis (once, on a defect)
```

## Naming

- Python functions are verb-first (`start_span`), except tests, which the `rs-unit-tests`
  skill names as sentences, and a pure getter whose siblings are nouns (`quota_day` beside
  `quota_used`). Types
  and test fakes are nouns (`ExtractedPage`, `RecordingQuota`), module constants are UPPER_SNAKE
  (`TRACER_NAME`), and no name ends in `_helper` or `_util`.
- Span names are snake_case (`fetch_source`); span attribute keys are dotted with a domain prefix
  (`source.outcome`).
- TypeScript functions are camelCase and verb-first (`warnOnStaleTests`); an e2e spec and its
  generated test share one kebab-case stem that starts with its group: `agent-`, `ui-`, `auth-`
  or `site-`.
- An eval's script, dataset, and judges file share one name: its agent, then `_fixed` when the
  agent's inputs are written in advance or `_live` when it searches and reads today's pages
  (`expert_fixed`, `expert_live`).

## agentic_backend

- `src/` has three layers. `shared/` (`config`, `tracing`, `frames`, `errors`, `text`, `clock`) needs no provider key and makes no call to a provider; `tracing` only exports spans to Phoenix in the background. `services/` (`llm`, `web_search`, `page_reader`) talks to a provider and bounds each call with a timeout; a provider failure becomes a `PipelineError` subclass, or, where the caller can still answer, the failed item is dropped and counted on a span. `api/` (`app`, `routes`, `stream`, `rate_limit`, `auth`, `quota`) serves HTTP, and only `api/` imports an agent from outside `agents/` (the orchestrator's graph, state, and builders). Imports run `api` -> `agents` -> `services` -> `shared`. `models.py` imports nothing from the project, every layer may import it, and `db/` imports only `shared`. Nothing outside `api/` imports `api`.
- Besides the LangGraph checkpointer and store, the only Postgres access is the raw SQL in
  `db/web/sql.py` against Django-owned tables, whose schema only `web_backend`'s migrations change;
  the integration tests guard it. Deleting a thread or a user deletes the rows of
  `web_backend`'s `chat.signals.THREAD_TABLES`, and the integration suite fails when a
  `thread_id`-keyed table is missing from that list.
- The checkpointer's and the store's tables live in the `agentic` schema. Alembic
  (`make migrate-agentic`) creates the schema and moves tables into it; each library's `setup()`
  creates its tables at startup through the pool's `search_path` (`agentic,public`). Run
  `make migrate-agentic` before starting the service: startup refuses while `public.checkpoints`
  exists or `agentic` is not the current schema.
- Every custom type stored in a checkpoint must be in `api.app.CHECKPOINT_SERDE`'s msgpack allow-list
  (only `models.Source` today), and a new field on it needs a default. A field change is a rollback
  hazard a database snapshot does not cover: the previous image's `Source(**fields)` raises on the
  unknown field, and JsonPlusSerializer silently reads back `None` in place of each `Source`.
- The API keeps the store's `api.app.STORE_TTL` sweeper for legacy video notes. No graph receives
  the store. See README, "Conversation workflow cutover", for the removal condition.
- `build_graph()` works without a checkpointer (tests, Studio), and `api/auth.py` reads
  `JWT_SIGNING_KEY` at call time. API startup requires `shared.config.REQUIRED_ENV_VARS` and `DATABASE_URL`.
- Record every decision agent code makes (a retry, a drop, a cap reached, a verdict) as attributes
  on a custom span: counts, outcomes, reasons, timings, and the model that answered, so a Phoenix
  trace alone explains a run. Open each span with `shared.tracing.start_span`, which parents it on the
  current LangChain run's span (that tracer never makes its spans current) and adds `user.id`. Keep
  the attributes on the `fetch_source`, `brave_search`, `web_research`,
  and `evidence_positions` spans: they will decide whether to build a source corpus.

## Agents

- Each agent lives in `agentic_backend/src/agents/<name>/`: fixed editorial data in `consts/`,
  prompts in `prompts.py`, tuning in its config dataclasses (`LIMITS`, the `*_LLM_SETTINGS`).
  The orchestrator's tools call one entry each: `research_web`, `write_expert_answer`, `forecast`.
  Graph nodes live in `nodes/<node_name>.py`, return partial state dicts, and never mutate state.
- Only the orchestrator is checkpointed. The specialists run without a checkpointer
  (`capped_run.NO_CHECKPOINTER_CONFIG`, or `checkpointer=False`), so their intermediate work stays
  out of checkpoints.
- `OrchestratorState` keeps the latest pages per source list (`news_pages`, `forecaster_pages`)
  for the whole conversation; a new search replaces them. A follow-up may reuse them.
- Tools live in `agents/orchestrator/tools/`. A tool's failure raises to the API's error frame;
  `create_agent` turns only a bad tool call into a message. Each tool charges the turn before it
  spends.
- Code holds these rules (`tools/reply.py`, `orchestrator/agent.py`'s `OrchestratorRules`):
  `web_researcher` runs once per source list per turn and each specialist once per turn; a
  specialist without pages of its own list returns an instruction to research first; a turn that
  answers without that research, or without the specialist its research was for, is an error.
- Routing lives in `ORCHESTRATOR_SYSTEM_PROMPT`: small talk and rework of an earlier answer take no
  tool; a geopolitical question is researched on `news` and written by the `expert`; the
  `deep_forecaster` runs only on an explicit forecast request, never sticky; any language other
  than English or Polish gets an English refusal and no tool.
- The orchestrator's final answer is the one the user reads, so it may alter a specialist's links or
  vote counts; the evals check both (ADR 3).
- `web_researcher`: `config.LIMITS` caps each list's searches, pages, model calls, and wall time.
  It stores whole pages and returns short findings. A model that stops with results and no page
  read is sent back once. A limit ends the run with what was read; no readable page is
  `NoSourcesError`, and every search failing is `SearchUnavailableError`. The
  `expert` answers in the user's language; research questions are English.
- Deep forecaster: a fixed workflow with one backward edge, over the pages the caller passes in.
  The council, one paid model per vendor through OpenRouter, reads only the passages the drafter
  points at and votes in two Delphi rounds; the orchestrator names the answer's language (`en` or
  `pl`) and code holds the drafter and the writer to it, since pages in another language pulled
  them over; in round 1 a member whose answer cannot be counted is
  asked once more with the problem named, and round 1 then needs `LIMITS.quorum` ballots (a
  `QuorumError` whose `outside` says whether every drop was a provider outage; a refused 4xx
  request is ours); code counts every verdict; the writer sees no URL and cites sources by number
  (`[anchor](source:N)`), and `verify` puts in the URLs. `verify` sends an analysis with a defect
  back to the writer once, with the defect named; a second defect, or an answer over the delivery
  cap, is a hard error. `draft_claims` re-drafts once the same way, inside the node, when a claim
  breaks a rule. The wall cap runs the forecast in its own task
  (`capped_run.run_under_time_limits`) and cancels it repeatedly, because smoke gate F3 saw a hung
  run outlive an in-frame `asyncio.timeout`.
- Every model call goes through OpenRouter. `services.llm` builds the models, except the council's,
  which `council/members.py` builds. Both send the thread id as `session_id`, which keeps a
  conversation on the provider holding its cached prompts; put a prompt's fixed text first and its
  changing text last.

## API and streaming

- A request is `{query, thread_id}`. Every `/api/*` route except `GET /api/health` needs a bearer
  token minted at Django's `GET /accounts/token/` (`accounts_api`); `api/auth.py` answers a failed
  check with 401 and a foreign thread with 403.
- Stream `custom` and `messages` with `subgraphs=True`. Agents emit `shared.frames.ProgressFrame`
  through a `StreamWriter`; read custom events from every namespace and messages from the root only.
- The answer is the text of `api.stream.ANSWER_NODES` (`model`, the orchestrator's model node). Every
  other model is built with `TAG_NOSTREAM`. Text the orchestrator writes before a tool call is taken
  back with a `reset` frame.
- `api.stream.TURN_SECONDS` ends a slow turn with a 504 and its refund. It must stay above one
  route's research and forecast wall caps together, and below the browser's `STREAM_TIMEOUT_MS`
  (`frontend/chat/src/lib/sse.ts`), whose abort refunds nothing.

## Quota

- `DAILY_RESEARCH_TURNS` caps one user's day and `DAILY_RESEARCH_TURNS_ALL_USERS` the site's
  (`shared/config.py`), counted in the Django-owned `quota` and `site_quota` tables per UTC day. Chat turns
  are free. `web_researcher` charges when research starts: one unit for `news`,
  `FORECAST_TURN_COST` for `forecasters`, and the specialist that uses it charges nothing more. A
  specialist reusing stored pages charges the same itself. A turn may therefore charge twice; a
  failed one refunds the larger charge first. A costly turn refused before the site's charge
  touches neither counter; when the site's charge commits and the user's upsert
  then loses the race, the site's units stay spent and the user's counter is
  untouched. A turn that ends in an error frame gives the user's units back to
  the charge day, up to `MAX_DAILY_REFUND_UNITS` per user
  per UTC day (counted in process memory); a disconnect gives nothing back, and site units stay
  spent.
- `api/quota.py` holds these rules; `api.stream`'s `_generate` only calls `charge_turn` and
  `refund_turn`, and passes `charge` to the tools on `OrchestratorContext`.
- A quota number has copies in `web_backend/templates/pages/landing.html` (the daily limit is
  drift-tested, the forecast's cost is not) and `e2e/test_specs/ui-daily-limit-is-50.md`.

## web_backend

- A separate uv project. Apps live in `web_backend/<app>/` and their tests in
  `web_backend/tests/<app>/`. Business rules live in each app's `services.py`; admin classes, views,
  mail backends, and management commands only call a service and show its result.
- Canonical, Open Graph, and JSON-LD tags are built from `settings.SITE_ORIGIN`; fonts are
  self-hosted under `/static/site/fonts/`; nginx 301s `www` to the apex and marks `/chat` `noindex`.
- The `checkpointer` app only reads the checkpointer's tables, in staff-only raw-SQL admin pages; the
  only SQL that deletes from them is in the `chat` app.
- All Django mail is queued through `MAILERS["default"]` and sent by `emails.services.send_batch()`
  through `MAILERS["smtp"]` when the host crontab runs `manage.py send_queued_emails` (README,
  "Queued email"). Every queue rule lives in `emails/services.py`; the hourly cap's value is
  `settings.EMAIL_MAX_PER_HOUR`.

## Tests

- In `agentic_backend/`, unit tests mirror the source: `src/<path>/<name>.py` is tested in
  `tests/unit_tests/<path>/test_<name>.py`, every test directory has an `__init__.py`, and each
  agent's compiled graph has its own `test_graph.py`. Two agents are tested through their graphs in
  `test_agent.py` instead: the orchestrator, with its `turn.py` and `tools/`, and the expert. Frontend unit tests are Vitest in
  `frontend/chat/`. Every test follows the `rs-unit-tests` skill, including its review-blocking
  `# Arrange`, `# Act`, and `# Assert` sections.
- End-to-end tests are a Playwright project in `e2e/`; run its commands from there. People edit only
  the plain-English specs in `e2e/test_specs/`. The `e2e/tests/*.spec.ts` files are generated from
  them by `/e2e`, which only the user invokes (README, "End-to-end tests"). Outside that workflow,
  an agent edits the spec and asks the user to regenerate the test. The tests hit the real Compose stack on four parallel workers, each its own test user, spending
  their quota (`make e2e-user` creates the users and refills them), and check shapes only. Every
  test imports `test` from `e2e/fixtures.ts`, never from `@playwright/test`.

## Evals

- `agentic_backend/evals/` holds one script per eval, run from `agentic_backend/` as
  `uv run python -m evals.<name>`; `make evals-fixed`, `make evals-live`, and `make evals` (both) run
  them by kind. A new eval joins `FIXED_EVALS` or `LIVE_EVALS` in `agentic_backend/Makefile`;
  `evals.yml` reads those lists and runs each eval as its own parallel job.
- The runner reads an eval's kind from its name. A fixed eval (`*_fixed`) feeds the agent inputs
  written in advance: conversations and recorded, synthetic pages, never fetched article text;
  `record_specialists` stands in for the orchestrator's specialists and `replay_web` for the
  researcher's search and page fetches. A live eval (`*_live`) needs the Brave key and reads today's
  pages: `web_researcher_live` on both source lists, `expert_live` on hand-written questions about
  settled past events, and `deep_forecaster_live` on questions users asked, under the forecast's wall
  cap. The models are called live in both.
- A dataset is `{description, cases}`; a case has `name`, `description`, `input` (keys `query`,
  `messages`, `sources`, `source_list`), and, in a fixed eval only, `expected`, whose present keys are
  the checks; `test_datasets.py` fails on a key the eval's judges do not list in `EXPECTED_KEYS`. A
  failed live run is a report row judged by `finished_or_outside` (`outside` only for a provider
  outage), not a crash.
- Evals report to Phoenix only; each experiment's traces land in that experiment's own project
  (Phoenix's experiment runner sets it), never in the app's. The CI run reaches the VPS Phoenix
  through nginx Basic Auth, with the header in `PHOENIX_CLIENT_HEADERS` on the eval steps only.
- Evals are advisory: outside pytest (their helpers are unit-tested), run in CI only by the
  dispatch-only `evals.yml` (`type`: fixed, live, or all), and exit non-zero on a crash, a judge
  error, or a low judge average.

## Deploy

- Production deploys only through the dispatch-only `deploy.yml`, from `main` or a tag, and
  `rollback.yml` restores an earlier release with its matching database snapshot. The README's
  "Deploy order" and "Production deploy" sections hold the steps.
- `deploy.yml` builds and pushes the `postgres`, `agentic-backend`, `web-backend`, and `frontend`
  images.
- `deploy/vps.py` is tested with `uvx pytest deploy/tests`. `vps.py backup` takes its off-site
  credentials from the VPS's `backup.env`, never from `.env`.
