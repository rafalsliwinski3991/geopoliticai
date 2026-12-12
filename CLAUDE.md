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
  `make migrate-web`, `make migrate-agentic`, `make e2e-user`, `make logs-SERVICE`,
  `make test-mcp-server`; `make help` lists the rest.
- From `mcp_server/`: `uv sync --locked --dev`, `uv run pytest`, `uv run ruff check .`,
  `uv run ruff format --check .`, and `uv run mypy --strict src` (CI runs neither of the last two).
  Its container tests (`tests/container_tests/`) run only inside the image, and its peer tests
  (`tests/peer_tests/`) call the started runtime image from a second container, from the root:

  ```bash
  docker build --target test -t mcp-server-test mcp_server
  docker build -t mcp-server-runtime mcp_server
  docker network create --internal sandbox-test || true
  flags=(--read-only --init
    --tmpfs /dev/shm:size=1m,mode=0755
    --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add KILL
    --security-opt no-new-privileges:true
    --sysctl fs.mqueue.queues_max=0 --sysctl kernel.shmmni=0 --sysctl kernel.msgmni=0 --sysctl "kernel.sem=0 0 0 0"
    --network sandbox-test --memory 384m --memory-swap 384m --cpus 1 --pids-limit 256)
  docker run --rm "${flags[@]}" mcp-server-test
  docker run -d --name sandbox-server --network-alias mcp-server "${flags[@]}" mcp-server-runtime
  docker run --rm --network sandbox-test mcp-server-test .venv/bin/pytest tests/peer_tests
  docker rm -f sandbox-server
  ```
- CI (`tests.yml`) also runs `uv run python manage.py test --exclude-tag=integration` in
  `web_backend/`, `npm ci && npm test && npm run build` in `frontend/chat/`, and, from the root,
  `uvx ruff check deploy/ scripts/` and `uvx pytest deploy/tests scripts/tests`.
  Its `mcp-server-tests` job lints and unit-tests `mcp_server/`, runs the container and peer tests,
  and runs the client contract test against Compose's `mcp-server`.

## Layout

- `agentic_backend/` is the FastAPI app (import root `src/`), serving only the API. `web_backend/` is
  the Django service that owns accounts, admin, the public pages, and every user-keyed table.
  `frontend/chat/` is the chat SPA, served statically by nginx at `/chat`. The two Python services
  never import each other; they share only Postgres and the root `.env`, and agentic-backend reaches
  the sandbox over the internal `sandbox` network. Never propose an HTTP, gRPC, or queue adapter
  between the two services: none is deployed, and one would break the thread and quota paths.
- `mcp_server/` is a separate uv project, the code sandbox's MCP server (FastAPI hosting the MCP
  SDK); it never imports, and is never imported by, the other services. It answers its own container,
  where model-written code runs, nothing but `GET /health` (`app.LocalPeerGate`), so it must run with
  uvicorn's `--no-proxy-headers`.
- The root `docker-compose*.yml` files are the live stack (`build:` for dev, `image:` for production,
  which only pulls). The root `Dockerfile` and `requirements.txt` are unused compatibility files;
  re-export `requirements.txt` (command in its header) whenever `agentic_backend/uv.lock` changes.
- Files named `rs-*`, `.rs-harness-version`, and the scripts `scripts/log_metrics.py`,
  `scripts/check_conventions.py`, and `scripts/conventions_baseline.txt` are gitignored copies
  written by the rs-harness repository's `scripts/install.py`: a fresh clone or worktree runs it,
  and an update needs `--force`, since it will not overwrite an ignored file. Change them in
  rs-harness, since the next install overwrites an edit made here.

```text
orchestrator     START -> supervisor -> tools | END (a chat answer);  tools -> supervisor -> END
                 tools -> END (on run_reporter or run_document)
expert           entrypoint: search_and_fetch -> assess -> [calculate] -> stream answer
document_handler entrypoint: retrieve -> stream answer
reporter         START -> outline -> gate | END;  gate -> outline | write | END;  write -> END
deep_forecaster  START -> research -> draft_claims -> council_round_1 -> council_round_2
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

- `src/` has three layers. `shared/` (`config`, `tracing`, `frames`, `errors`, `text`) needs no provider key and makes no call to a provider; `tracing` only exports spans to Phoenix in the background. `services/` (`llm`, `web_search`, `page_reader`, `embeddings`, `code_sandbox`) talks to a provider or the sandbox and bounds each call with a timeout (`code_sandbox` runs code in `mcp_server/` over MCP; an unreachable or faulting sandbox is `SandboxUnavailableError`), while `document_reader` only reads an uploaded file and calls no provider; a provider failure becomes a `PipelineError` subclass, or, where the caller can still answer, the failed item is dropped and counted on a span. `api/` (`app`, `routes`, `documents`, `stream`, `rate_limit`, `auth`, `quota`) serves HTTP, and only `api/` imports an agent from outside `agents/` (the orchestrator's graph, state, and builders, the document agent's types and retrieval settings, and the reporter's resume classifier). Imports run `api` -> `agents` -> `services` -> `shared`. `models.py` imports nothing from the project, every layer may import it, and `db/` imports only `shared`. Nothing outside `api/` imports `api`.
- Besides the LangGraph checkpointer and store, the only Postgres access is the raw SQL in
  `db/web/sql.py` against Django-owned tables, whose schema only `web_backend`'s migrations change,
  and in `db/agentic/chunks.py`; the integration tests guard both.
- `agentic.document_chunks` belongs to Alembic (`0004`, `0005`). It holds a thread's uploaded document as
  text chunks with a pgvector `vector(1536)` embedding and the first and last PDF page of each chunk
  (`page_start`, `page_end`; NULL for a text file and for chunks stored before `0005`); the `vector` type lives in `public`, and the
  compose Postgres image (`postgres/Dockerfile`) is Alpine plus pgvector. Every read and the user's own
  delete are scoped by `thread_id` and `user_id`, since thread ids are client-chosen; a replace
  clears the thread's rows whoever wrote them, under an advisory lock on the thread id. The web backend's
  `chat.signals.THREAD_TABLES` lists it with the checkpointer's tables, so deleting a thread or a user
  deletes its chunks, and the integration suite fails when a `thread_id`-keyed table in the schema is
  missing from that list. `COUNT_LIVE_DOCUMENTS` still joins `chat_threads`, which keeps chunks
  stored before that cleanup from counting against the limit.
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
  the attributes on the `fetch_source`, `brave_search`, `deep_research`, `forecast_research`,
  and `evidence_positions` spans: they will decide whether to build a source corpus.

## Agents

- Each agent lives in `agentic_backend/src/agents/<name>/`: fixed editorial data in `consts/`,
  prompts in `prompts.py`, tuning in its config dataclasses (`LIMITS`, the `*_LLM_SETTINGS`). Nodes
  return partial state dicts without mutating state. Each `graph.py` has one verb-named entry
  function the orchestrator's tool calls (`ask_expert`, `research`, `forecast`, `report`).
- The orchestrator coordinates specialists via modular tools (`agents/orchestrator/tools/`) executed
  in a `ToolNode(ALL_TOOLS, handle_tool_errors=False)` that update the `expert_synthesis` and `forecast_data`
  channels on `OrchestratorState`, so a failing tool raises to the API's error frame.
- Routing: In supervisor Pass 1, conversational small talk is answered directly without tools. Geopolitical
  queries route to specialist tools: `deep` (`run_deep_expert`) only after an explicit request for depth, and
  same-topic follow-ups stay deep; `forecast` (`run_deep_forecaster`) only on an explicit forecast or prediction
  request, never sticky: a new question after a forecast is `geopolitical`, a question about the forecast `other`.
  `SUPERVISOR_SYSTEM_PROMPT` states each of these rules. A message in a language other than English or
  Polish gets a direct English refusal and no tool, whatever the earlier turns were.
- Next-steps footer: After specialist tool execution, supervisor Pass 2 generates a dynamic next-steps footer
  offering follow-up options with canonical turn costs from `shared/config.py`, falling back to `STATIC_NEXT_STEPS_MENU`
  on failure, emitted as a notice chunk.
- Expert: exactly three Brave batches (one failing is skipped, all failing is an error), allow-listed
  pages through trafilatura (HTML) or pypdf (PDF, the first pages, dropped when over the
  size cap), then a structured calculation decision and a streamed answer. A null decision skips
  the sandbox; only the first code error allows one correction. Other failed jobs raise
  `CalculationFailedError`, and infrastructure failures remain `SandboxUnavailableError`.
  It searches with the English `search_query` the orchestrator
  passes (the user's question, translated when it was Polish); the answer stays in the user's language.
- Deep expert: a `deepagents` agent built per turn, never at import. It searches through
  `services/web_search.py` with `EXPERT_SOURCES` and revises under deepagents' `RubricMiddleware`, whose grader
  sees only the question and the final draft (`graph.grader_view`). A spent search budget is a
  message to the model; the wall cap is a 504 (`capped_run.run_under_time_limits`, the same
  dedicated-task cancel as the forecaster's); an unsatisfied grader ships the last draft; a grader
  crash, no source read, or no cited source is an error. It computes with `run_python` in the code
  sandbox, at most `LIMITS.max_computations` calls a turn (a spent budget is a message); a sandbox
  outage is an error. `capped_run.NO_CHECKPOINTER_CONFIG` sets
  LangGraph's private `__pregel_checkpointer` key: re-check it on every langgraph upgrade.
- Deep forecaster: a fixed workflow with one backward edge. Only `research` is autonomous (a
  deepagents lead and scouts over written sources on the forecasters' sites), and it returns what
  the scouts' tools recorded, never the lead's text. The council, one paid model per vendor through
  OpenRouter, reads only the passages the drafter points at and votes in two Delphi rounds; in
  round 1 a member whose answer cannot be counted is asked once more with the problem named, and
  round 1 then needs `LIMITS.quorum` ballots (a `QuorumError` whose `outside` says whether every
  drop was a provider outage; a refused 4xx request is ours); code
  counts every verdict; the writer sees no URL and cites sources by number (`[anchor](source:N)`),
  and `verify` puts in the URLs. `verify` sends an analysis with a defect back to the writer once,
  with the defect named; a second defect, or an answer over the delivery cap, is a hard error. `draft_claims` re-drafts once
  the same way, inside the node, when a claim breaks a rule. The wall
  cap runs the forecast in its own task (`capped_run.run_under_time_limits`) and cancels it
  repeatedly, because smoke gate F3 saw a hung run outlive an in-frame `asyncio.timeout`.
  `nodes.research` registers a deepagents harness profile that switches the default
  `general-purpose` helper off for gpt-5-mini, process-wide; another agent on that model that
  wants the helper passes its own `general-purpose` spec, as the deep expert does.

- Document mode: a thread with an uploaded file is locked to it. The supervisor is given only
  `run_document` (`DOCUMENT_TOOLS`, with `SUPERVISOR_DOCUMENT_PROMPT`) instead of the research tools,
  so every question goes to `agents/document_handler` (`retrieve` rewrites the question from recent history,
  embeds it, and takes the nearest `RETRIEVAL.top_chunks` chunks, or `RETRIEVAL.whole_chunks` in reading order when the rewrite marks the question as about the whole document; `answer` streams a reply that copies each excerpt's ready-made citation,
  short and in the user's language, without the file name: `[p. 7]` or `[pp. 7–8]` (`[s. 7]` in Polish), or `[excerpt N]` (`[fragment N]`) when there are no pages). The graph never touches the database: `api/documents.py` hands it a search
  function through `OrchestratorContext.search_document`, as LangGraph's per-run `context=`. The turn
  ends after the tool (`_route_after_tools`), so there is no next-steps footer. A turn reads the
  thread's document name once, and a paused report cannot be resumed inside a document thread.

## API and streaming

- A request carries exactly one of `{query, thread_id}` or `{resume, thread_id}`. Every `/api/*`
  route except `GET /api/health` needs a bearer token minted at Django's `GET /accounts/token/`
  (`accounts_api`); `api/auth.py` answers a failed check with 401 and a foreign thread with 403.
- `POST /api/threads/{thread_id}/document?filename=` takes the file as the raw request body (no
  multipart: FastAPI would parse it before auth and the rate limit run), reads a PDF or UTF-8 text
  (`MAX_DOCUMENT_BYTES`, `MAX_DOCUMENT_PAGES`, `MAX_DOCUMENT_CHUNKS`), embeds it, claims the thread,
  and replaces any earlier document in one transaction; a user holds at most `MAX_DOCUMENTS_PER_USER`
  and may upload `UPLOAD_LIMIT_REQUESTS` files an hour. `DELETE` on the same path removes it and ends
  the mode. `GET` on a thread returns the document's name in `document`.
- Stream `custom`, `updates`, and `messages` with `subgraphs=True`; workflows emit `shared.frames.ProgressFrame`,
  `shared.frames.NoticeEvent`, and `shared.frames.TokenFrame` through a `StreamWriter`. Read custom events from every namespace (a subgraph's arrive under the child's)
  and `updates` from the root only.
- Expert and document answers stream custom `TokenFrame`s and tag their model streams `TAG_NOSTREAM`.
  Other streamed text comes from the AI messages of `api.stream.ANSWER_NODES` (`supervisor`, `write`);
  the supervisor returns a chat answer whole. The reporter's refusal, cancel, and revision-cap paths, the deep
  expert, and the forecaster deliver their answer whole as a `notice` event instead. The reporter's
  `outline`/`gate`, the deep expert, the forecaster, and `tools` may never join `ANSWER_NODES` (the text
  would print twice); the supervisor's footer starts with `shared.config.FOOTER_PREFIX` and is skipped. No
  forecaster node may be named `supervisor` or `write`.

## Quota

- `DAILY_RESEARCH_TURNS` caps one user's day and `DAILY_RESEARCH_TURNS_ALL_USERS` the site's
  (`shared/config.py`), counted in the Django-owned `quota` and `site_quota` tables per UTC day. Chat turns
  are free, a deep turn spends `DEEP_RESEARCH_TURN_COST`, a forecast `FORECAST_TURN_COST`, and any
  other research turn, a document question included, one unit; uploading is free. A costly turn refused before the site's charge
  touches neither counter; when the site's charge commits and the user's upsert
  then loses the race, the site's units stay spent and the user's counter is
  untouched. A turn that ends in an error frame gives the user's units back to
  the charge day, up to `MAX_DAILY_REFUND_UNITS` per user
  per UTC day (counted in process memory); a disconnect gives nothing back, and site units stay
  spent.
- `api/quota.py` holds these rules; `api.stream`'s `_generate` only calls `charge_turn` and `refund_turn`.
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
  agent's compiled graph has its own `test_graph.py`. Frontend unit tests are Vitest in
  `frontend/chat/`. Every test follows the `rs-unit-tests` skill, including its review-blocking
  `# Arrange`, `# Act`, and `# Assert` sections.
- `agentic_backend/tests/contract_tests/` needs a running `mcp-server`, so a bare `pytest` and
  `make test` leave it out: `docker compose up -d --build --wait mcp-server`, then from
  `agentic_backend/` `SANDBOX_MCP_URL=http://127.0.0.1:8100/mcp uv run pytest tests/contract_tests`.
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
  written in advance: conversations, typed replies, and recorded, synthetic pages that
  `replay_sources` puts in place of the expert's and the deep expert's retrieval, never fetched
  article text; `document_handler_fixed` answers from the case's `document`, chunked and embedded live and
  searched in memory. A live eval (`*_live`) needs the Brave key and reads today's pages:
  `expert_live` and `deep_expert_live` on hand-written questions about settled past events (the deep
  eval's expert baseline answers from up to `RETRIEVAL.keep_sources` of the pages the deep run
  read, in the order read, kept by `record_sources` under the URLs the deep expert cites and
  replayed by `replay_sources`), `deep_forecaster_live` on questions
  users asked, under the forecast's wall cap. The models are called live in both.
- A dataset is `{description, cases}`; a case has `name`, `description`, `input` (keys `query`,
  `messages`, `sources`, `replies`, `document`, which is `{filename, text}`), and, in a fixed eval only, `expected`, whose present keys are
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
- `deploy.yml` builds and pushes the `postgres`, `agentic-backend`, `web-backend`, `frontend`, and
  `mcp-server` images.
- `deploy/vps.py` is tested with `uvx pytest deploy/tests`. `vps.py backup` takes its off-site
  credentials from the VPS's `backup.env`, never from `.env`.
