# GeopoliticAI

This application is one orchestrator agent with three tools. The orchestrator picks them, writes every
final answer, and streams it:

```text
START -> orchestrator -> END                               (small talk, or reworking an answer)
orchestrator -> web_researcher -> orchestrator             (reads pages from one source list)
orchestrator -> expert | deep_forecaster -> orchestrator   (writes from the pages that were read)
orchestrator -> END
```

`web_researcher` (`src/agents/web_researcher/`) is a `create_agent` with `search` and `read` tools
over one source list, `news` or `forecasters`. Its budget per list is in `config.LIMITS`. It stores
the whole pages in the conversation's state and returns short findings. The `expert`
(`src/agents/expert/`) is one model call without tools that writes a cited answer from the stored
news pages. The `deep_forecaster` (`src/agents/deep_forecaster/`) is a fixed StateGraph over the
stored forecaster pages:

```text
START -> draft_claims -> council_round_1 -> council_round_2 -> tally -> write_analysis -> verify -> END
                                                              verify -> write_analysis (once, on a defect)
```

The `web_researcher` runs at most once per source list per turn, and the `expert` and
`deep_forecaster` at most once per turn. A specialist called without pages from its own list
returns an instruction to research first. Research charges the quota when it starts; a specialist
charges only when it reuses stored pages. Search, page reading, and model failures reach the
client as error frames; there is no degraded answer.

In Phoenix, each model call has a span with its prompt, reply, and token counts, including cached
and written cache tokens. Custom spans (`orchestrator`, `orchestrator_tool`, `web_research`,
`write_expert_answer`, and the forecaster's) record the decisions code makes.

Shared retrieval and LLM boundaries are in `src/services/web_search.py`,
`src/services/page_reader.py` and `src/services/llm.py`. The API accepts `{query, thread_id}` and
persists conversation state in a required Postgres checkpointer. The static frontend welcomes
English and Polish users, keeps its thread id in `localStorage`, and provides a **New chat**
button.

With Compose, Postgres has a `pg_isready` healthcheck and the backend waits for
the database to become healthy. `DATABASE_URL` is required by the API;
Compose derives it from `POSTGRES_PASSWORD`.
The checkpointer uses the direct `psycopg[binary]` dependency, which does not
require a system `libpq` installation. There is no `prompt_logs` persistence
path or `src/database.py`. Postgres holds the LangGraph checkpoints. The API
runs the store's TTL sweeper only to expire legacy video notes. All seven
council seats use OpenRouter; forecast research uses written sources.

The streaming endpoint caps emitted answers at 50,000 characters, stamped with a `truncated` flag
on the `result`, while `_generate` drains the upstream stream after reaching the cap, before
emitting the result, so checkpoint writes can complete. A `reset` frame takes back the text sent so
far, because the model called a tool after writing it. Every `/api/*` route except
`GET /api/health` requires a bearer JWT minted by Django at `GET /accounts/token/` and verified by
`api/auth.py`, in development too. Production nginx applies Basic Auth to `/admin/` and
`/phoenix/`; `AUTH_REQUIRED=true` fails closed without credentials, while local development leaves
those two surfaces open.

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
for the API are `BRAVE_SEARCH_KEY`, `OPENROUTER_API_KEY`, `DATABASE_URL`, and `JWT_SIGNING_KEY`.
Compose supplies `DATABASE_URL` from `POSTGRES_PASSWORD`; the API refuses to
start without it. Never commit the populated file. Optional settings are
documented in the repository guidance files.

Run checks with `make lint` and `make test`.
