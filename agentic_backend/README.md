# GeopoliticAI

This application puts an orchestrator in front of the two-node expert agent.
The orchestrator routes geopolitical turns to a nested expert, report requests
to a reporter that pauses at an outline the user approves, revises, or cancels
by typing a reply, and other turns to its own conversational answer:

```text
START -> supervisor -> END                     (a chat answer)
                    \-> tools -> supervisor -> END (run_expert, run_deep_expert, run_deep_forecaster)
                    \-> tools -> END               (run_reporter, run_document)
```

The expert remains independently available in LangGraph Studio. Its graph is:

```text
START -> search_and_fetch -> answer -> END
```

`search_and_fetch` runs three batched Brave queries, fetches up to ten
allow-listed pages, and extracts article text with trafilatura. `answer` sends
the retrieved text to one streamed OpenAI plain-text call. Search, extraction,
and model failures are surfaced to clients; the expert has no degraded answer.

A user can attach one PDF or UTF-8 text file to a thread with
`POST /api/threads/{thread_id}/document?filename=` (the raw file as the body; at most 25 MB,
500 PDF pages and 1,500 chunks) and remove it with `DELETE` on the same path. The file is split
into chunks of at most 800 tokens, embedded with `text-embedding-3-small`, and stored in
`agentic.document_chunks` (pgvector, so integration tests need a Postgres built from
`postgres/Dockerfile`). While a thread has a file, the supervisor offers only the `run_document`
tool: it rewrites the question, takes the six nearest chunks (twenty, in reading order, for a question about the whole document), and streams an answer cited by page, `[p. 7]` (`[s. 7]` in Polish), or
`[excerpt N]` for a text file or a document stored before pages were recorded. A document question costs one quota unit and uploading is free, limited
to 10 uploads an hour per user and 5 documents per user. The `document_handler_fixed` eval covers it.

Agent-specific code lives under `src/agents/`; shared retrieval and LLM
boundaries are in `src/services/web_search.py`, `src/services/page_reader.py` and `src/services/llm.py`. The API accepts exactly
one of `{query, thread_id}` or `{resume, thread_id}`, the resume carrying the
reply to a paused outline, and persists conversation state in a required
Postgres checkpointer. The static frontend welcomes English and Polish users, keeps its thread id in
`localStorage`, and provides a **New chat** button.

With Compose, Postgres has a `pg_isready` healthcheck and the backend waits for
the database to become healthy. `DATABASE_URL` is required by the API;
Compose derives it from `POSTGRES_PASSWORD`.
The checkpointer uses the direct `psycopg[binary]` dependency, which does not
require a system `libpq` installation. There is no `prompt_logs` persistence
path or `src/database.py`. Postgres holds the LangGraph checkpoints. The API
runs the store's TTL sweeper only to expire legacy video notes. All seven
council seats use OpenRouter; forecast research uses written sources.

The streaming endpoint caps emitted answers at 50,000 characters, stamped with
a `truncated` flag on the `result`, while `_generate` drains the upstream
stream after reaching the cap, before emitting the result, so checkpoint
writes can complete; the reporter clips its stored report to the same
`MAX_ANSWER_CHARS = 50_000`, bounding what is stored in the thread, not what is
delivered. Every `/api/*`
route except `GET /api/health` requires a bearer JWT minted by Django at
`GET /accounts/token/` and verified by `api/auth.py`, in development too. Production
nginx applies Basic Auth to `/admin/` and `/phoenix/`; `AUTH_REQUIRED=true` fails
closed without credentials, while local development leaves those two surfaces
open.

## Getting started

```bash
uv sync --locked --dev
cp ../.env.example ../.env  # populate at the repo root, not under agentic_backend/
langgraph dev
```

There is a single canonical `.env` at the repo root; `shared/config.py` resolves it
by absolute path regardless of working directory, `langgraph.json`'s `env`
field points at `../.env`, and Docker Compose's `env_file: .env` reads the
same file. There is no separate `agentic_backend/.env`. Required environment variables
for the API are `OPENAI_API_KEY`, `BRAVE_SEARCH_KEY`, `OPENROUTER_API_KEY`, `DATABASE_URL`, and `JWT_SIGNING_KEY`.
Compose supplies `DATABASE_URL` from `POSTGRES_PASSWORD`; the API refuses to
start without it. Never commit the populated file. Optional settings are
documented in the repository guidance files.

Run checks with `make lint` and `make test`.
