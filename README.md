# geopoliticai

An English- and Polish-language geopolitical research assistant built on LangGraph, live at
[politicalagent.eu](https://politicalagent.eu). Its sourced answers read only pages it fetched
from two fixed lists: named publications and institutes for news, and written sources from twelve
forecasters' own sites for forecasts.

## What it is

The API runs one orchestrator agent with three tools. The orchestrator picks them, writes every final
answer, and streams it:

```text
START -> orchestrator -> END                               (small talk, or reworking an answer)
orchestrator -> web_researcher -> orchestrator             (reads pages from one source list)
orchestrator -> expert | deep_forecaster -> orchestrator   (writes from the pages that were read)
orchestrator -> END
```

- `web_researcher` is an agent with `search` and `read` tools. A run on the news list makes at most
  4 searches and reads at most 16 pages. A run on the forecasters' list makes at most 10 searches
  and reads at most 40 pages. It reads HTML with trafilatura and PDFs with pypdf, stores the whole
  pages in the conversation, and returns short findings.
- `expert` is a model call without tools that writes a cited answer from the stored news pages.
- `deep_forecaster` is a fixed workflow over the stored forecaster pages, in which a council of
  seven models from different vendors votes on dated claims in two Delphi rounds.

The conversation keeps only the latest pages per list, so a follow-up can reuse them and a new
search replaces them. News research costs one research turn and forecaster research costs 20; a
question that needs both costs 21. When a follow-up reuses stored pages, the `expert` charges one
turn and the `deep_forecaster` charges 20. Small talk is free. A turn that cannot read a single
page, or that ends without the research it needed, is an error and never an unsourced answer.

Every model call goes through OpenRouter. Each conversation sends its thread id as `session_id`,
which keeps it on one provider so repeated prompt prefixes are cached.

Conversation threads are persisted by a required Postgres LangGraph checkpointer. The API request
body is `{query, thread_id}`, with the query normalized and capped at 2,000 characters. The
frontend keeps the thread id in `localStorage` across reloads and its **New chat** control mints a
new thread.

The API requires `BRAVE_SEARCH_KEY`, `OPENROUTER_API_KEY`, `DATABASE_URL`, and `JWT_SIGNING_KEY`.
Compose derives `DATABASE_URL` from `POSTGRES_PASSWORD`, gives Postgres a
`pg_isready` healthcheck, and starts the backend only after Postgres is healthy.
The app declares `psycopg[binary]` directly for the checkpointer; no system
`libpq` installation is required. There is no `prompt_logs` persistence path or
`database.py` module. Postgres holds the LangGraph checkpoints. The API still
runs the store's expiry sweeper for previously written video notes.

The stream caps emitted answers at 50,000 characters, but `_generate` continues
draining an over-limit upstream stream before emitting the capped result so the
checkpoint can complete. Every `/api/*` route except `GET /api/health` requires
a bearer JWT minted by Django at `GET /accounts/token/` and verified by `api/auth.py`. Production nginx
applies Basic Auth to `/admin/` and `/phoenix/`; there `AUTH_REQUIRED=true`
fails closed when `AUTH_USER` or `AUTH_PASSWORD` is missing, while local
development leaves those two surfaces open.

The maintained application lives under `agentic_backend/`. `agentic_backend/README.md` documents setup,
the API contract, and the static English frontend; `agentic_backend/src/` is the Python
import root. The FastAPI app exposes `GET /api/health`,
`POST /api/run_pipeline/stream`, and the `/api/threads` read routes, with no
synchronous pipeline route; it serves no HTML, and nginx serves the chat SPA
at `/chat`. The streaming endpoint emits SSE `progress`, `token`, `reset`, `result`, and `error`
events, with `result` carrying `truncated`, which makes the chat page say the answer was cut.
`reset` takes back the text sent so far, because the model called a tool after writing it.

A second service, `web_backend/`, hosts the Django identity service: accounts
(allauth, email-only with mandatory verification), the admin, and the
application tables. Its dev port is `ACCOUNTS_PORT` (default 8083). From the
host, `make migrate-web` runs its migrations (always first, before anything in
`agentic_backend` touches the database), `make createsuperuser` creates an
admin user, and `make test-web-backend` runs its suite against the dev
Postgres. The two services share the database and the root `.env` but never
each other's code.

## Deploy order (three migration systems share one database)

Production runs these steps automatically, in this order, in `deploy/vps.py deploy`
(called by `.github/workflows/deploy.yml`); the list below is why the order matters
and what to run by hand in development.

Django's `migrate`, Alembic, and the checkpointer's `setup()` touch disjoint
parts of the schema, but the checkpointer uses `CREATE INDEX CONCURRENTLY`,
which cannot run inside a transaction — so the order is explicit and not
incidental:

0. on the deploy that first ships `0002_checkpointer_to_agentic`, stop the
   running `agentic-backend` first (`docker compose stop agentic-backend`):
   the old image has no `search_path`, so once the tables move it fails every
   query, and if it restarts its `setup()` recreates an empty set in `public`
   that the new image then refuses to boot over
1. `docker compose run --rm web-backend .venv/bin/python manage.py migrate`, then
   `docker compose run --rm web-backend .venv/bin/python manage.py createcachetable` —
   the `DatabaseCache` table allauth's rate limiter reads on the first login
   (the root `make migrate-web` target runs both)
2. `make migrate-agentic` — Alembic creates the `agentic` schema and relocates
   LangGraph's four checkpointer tables out of `public` into it (guarded both
   ways: on a fresh database it is all no-ops; when both copies exist it
   `RAISE`s instead of guessing)
3. start `agentic-backend` (its lifespan runs `checkpointer.setup()`; a startup
   assertion first refuses to boot if `public.checkpoints` still exists, with
   the message: "`public.checkpoints still exists, so the checkpointer schema
   has not been migrated. Run 'make migrate-agentic' BEFORE starting this
   service.`" — starting first builds an empty second set of tables in
   `agentic` and hides the real history)
4. start `frontend`

Alembic `0006` drops `agentic.document_chunks`, the table of the removed document mode. The
deploy's snapshot, taken first, is the only copy. Alembic `0004` still creates the `vector`
extension on a fresh database, so the role needs `CREATE EXTENSION vector` (Compose's
`POSTGRES_USER` is the cluster superuser). The old `web-backend` still deletes from that table, so
between `0006` and the final `up` deleting a conversation or an account fails and rolls back; it
works again once the new `web-backend` runs.

Do not add a migrate-on-start hook to the `web-backend` container: two
replicas would race. Before the Basic Auth cutover (`users-auth/07`), run the
pre-launch purge with a `pg_dump` in hand: `purge_prelaunch_threads --dry-run`,
read the count, then `--apply` — deleted checkpointer rows are recoverable only
from that dump.

**Operator-side spend caps (not code, and not optional):** configure a hard spend cap in the Brave
dashboard and a credit limit on the production OpenRouter key, which pays for every model call,
before going live. They are the only control that still holds when the application-layer quota
(`DAILY_RESEARCH_TURNS` and its site-wide ceiling) is wrong. Keep the OpenRouter balance positive:
a negative balance returns 402, which fails every turn. Record the configured figures here next to
the deploy order.

The chat SPA's build stage (`npm ci`) reaches a registry at deploy time, which
today's `COPY index.html` build never did. A registry outage, a yanked
transitive dependency or a Node EOL bump breaks only that stage — the
mitigation is not in the Dockerfile: **every release's `:<sha>` image stays in
the registry, and `rollback.yml` restarts the last good one.**

## Production deploy (OVH VPS)

Deploys are manual: Actions → **Deploy** → Run workflow on `main`. The workflow runs
every test job, pushes `ghcr.io/rafalsliwinski3991/geopoliticai-<service>:<sha>` and
`:latest`, copies the compose files and `deploy/vps.py` into
`/srv/geopoliticai/releases/<sha>/`, and runs `deploy/vps.py deploy`. That runs, in order,
`pg_dump` to `/srv/backups/pre-<sha>-<UTC>.sql.gz`, Django `migrate` + `createcachetable`,
Alembic, and `up --wait`; then it curls `https://politicalagent.eu/api/health` and records the
release (`releases.log`, `current`). The last five releases and their snapshots are kept.

### Conversation workflow cutover

Before deploying the workflow cutover, suspend ordinary write traffic without
blocking health probes and drain or cancel admitted streams. Select the cutoff
from the production database clock after the last admitted write. Set
`THREAD_WRITE_CUTOFF` to that fixed UTC instant (for example,
`2026-12-11T17:30:45Z`) in the API's Compose environment. Blank disables the
gate for local development; never run the cutover release in production with
the gate off.

Let the normal deploy take its snapshot. Before reopening writes, confirm the
API startup log shows the recorded instant and the database clock is at or
after it. With an authorized smoke account, verify that old history remains
readable and old queries are refused. Threads created exactly at the boundary
can run turns. Keep the same cutoff on restarts.

To roll back, use the dispatch-only rollback with the previous image and its
matching database snapshot; post-snapshot writes can be lost. Clearing the
cutoff on the new image is not a rollback. When rolling forward again, agree
and record a new boundary before admitting writes.

Keep the retired video credential available to the rollback baseline until
the rollback window closes. Once the baseline can no longer write video
notes, wait at least the store TTL and one successful sweep and verify no
live notes remain before removing the sweeper. Database backups keep their
existing retention policy.

### One-time VPS bootstrap (manual, in this order)

1. Install Docker Engine and the Compose plugin
   (https://docs.docker.com/engine/install/ubuntu/); the deploy script runs on
   the VPS's preinstalled `python3` — 3.9 or newer (the script uses
   `list[str]` annotations and `str.removesuffix`).
2. `sudo adduser --disabled-password --gecos '' deploy && sudo usermod -aG docker deploy`;
   `sudo install -d -o deploy -g deploy /srv/geopoliticai /srv/backups`;
   `sudo install -d /var/www/certbot`.
3. On your machine: `ssh-keygen -t ed25519 -N '' -C github-actions-deploy -f vps_deploy`.
   Append `vps_deploy.pub` to `/home/deploy/.ssh/authorized_keys`. In GitHub → Settings →
   Secrets → Actions add `VPS_HOST` (`politicalagent.eu`), `VPS_USER` (`deploy`),
   `VPS_SSH_KEY` (the contents of `vps_deploy`) and `VPS_KNOWN_HOSTS`
   (`ssh-keyscan -H politicalagent.eu`). Delete the local private key afterwards.
4. As `deploy`: `docker login ghcr.io -u rafalsliwinski3991` with a classic token that
   has only `read:packages`.
5. Write `/srv/geopoliticai/.env` by hand (`chmod 600`), from `.env.example`, with
   production values: `DJANGO_ALLOWED_HOSTS=politicalagent.eu,www.politicalagent.eu`,
   `DJANGO_CSRF_TRUSTED_ORIGINS=https://politicalagent.eu,https://www.politicalagent.eu`,
   `AUTH_USER`, `AUTH_PASSWORD`, and every key the API requires.
6. Before the first deploy (nginx cannot start without a certificate):
   `sudo snap install --classic certbot && sudo ln -sf /snap/bin/certbot /usr/bin/certbot`
   (the snap is certbot's recommended install and has `reconfigure`, added in 2.3.0),
   then `sudo certbot certonly --standalone -d politicalagent.eu -d www.politicalagent.eu`.
7. Run the first deploy. Then switch renewals to the nginx webroot, with no downtime:
   `sudo certbot reconfigure --cert-name politicalagent.eu --webroot -w /var/www/certbot --deploy-hook "docker exec geopoliticai-frontend-1 nginx -s reload"`,
   and confirm with `sudo certbot renew --dry-run`.
8. After the first deploy, open github.com → your profile → Packages and confirm the four
   `geopoliticai-*` packages are **private** and linked to this repository.

Phoenix is at `https://politicalagent.eu/phoenix/`, behind the same
`AUTH_USER`/`AUTH_PASSWORD` as `/admin/`.

### Rolling back

A deploy that fails after its files reach the VPS rolls itself back: it restores that
deploy's snapshot and restarts the previous release. For a bug found later, run
Actions → **Rollback** with the `target=` and `confirm=` values printed in the summary
of the deploy you want to undo. It restores the database to just before that deploy:
**everything written since is deleted**. Code and data go back together; there are no
reverse migrations.

Rehearse this once on purpose before real users arrive: deploy a commit whose
`/api/health` fails and watch the automatic rollback.

### Nightly off-site backup

`python3 deploy/vps.py backup` uploads a `pg_dump` to OVH Object Storage bucket `dramatic-wieman`
(Paris 3-AZ, `https://s3.eu-west-par.io.cloud.ovh.net`). One-time setup, as `deploy`:

1. Confirm in the OVH panel that the VPS is **not** in the Paris region.
2. Create an S3 user for the bucket and write `/srv/geopoliticai/backup.env` (`chmod 600`):
   `AWS_ACCESS_KEY_ID=…` and `AWS_SECRET_ACCESS_KEY=…` (the image is pinned by
   digest to aws-cli 2.22.35 for OVH compatibility; see `AWS_CLI` in `vps.py`).
3. Expire copies after 14 days: save
   `{"Rules":[{"ID":"expire-nightly","Status":"Enabled","Filter":{"Prefix":"nightly/"},"Expiration":{"Days":14}}]}`
   as `lifecycle.json` and run
   `docker run --rm --env-file /srv/geopoliticai/backup.env -v "$PWD:/w" amazon/aws-cli:2.22.35@sha256:6977c83ae3dc99f28fcf8276b9ea5eec33833cd5be40574b34112e98113ec7a2 s3api put-bucket-lifecycle-configuration --bucket dramatic-wieman --lifecycle-configuration file:///w/lifecycle.json --endpoint-url https://s3.eu-west-par.io.cloud.ovh.net --region eu-west-par`.
4. `crontab -e`:
   `15 3 * * * python3 /srv/geopoliticai/current/vps.py backup >> /srv/backups/nightly.log 2>&1 || curl -fsS https://hc-ping.com/<uuid>/fail`,
   replacing the URL with a dead-man's-switch ping you create on healthchecks.io (or
   similar). Without it, a backup that stops working — an expired S3 key, a full
   disk — goes unnoticed until a restore is needed.
5. After the first night, restore the newest copy into a scratch database once to
   prove it works.

### Queued email

Every email Django sends (allauth signup confirmation, password reset…) is stored
in the `emails_email` table and sent later by a batch job — nothing goes straight
out over SMTP. The batch sends at most 20 mails per run and never more than
`EMAIL_MAX_PER_HOUR` (default 100) in any 60 minutes; add the key to `.env` next
to the other `EMAIL_*` lines.

One-time VPS step, as `deploy` (`crontab -e`) — needed in the same deploy window
as enabling the queue, or verification mails will be stored but never sent:

```
* * * * * cd /srv/geopoliticai/current && docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T web-backend .venv/bin/python manage.py send_queued_emails >> /srv/backups/emails.log 2>&1
```

Check the OVH panel for the mailbox's real hourly limit and set
`EMAIL_MAX_PER_HOUR` accordingly (a forum post reports 200 per hour per mailbox).

### End-to-end tests

Playwright tests in `e2e/` drive the real app under Docker Compose at `http://localhost:8082`. Each chat
test spends the test user's daily research units (`DAILY_RESEARCH_TURNS` in `agentic_backend/src/shared/config.py`). Specs are plain English in
`e2e/test_specs/`; the tests in `e2e/tests/` are generated from them.

One-time setup:

1. Add `E2E_EMAIL` and `E2E_PASSWORD` to the root `.env`. Use letters and digits only in the password:
   the leak check compares it literally.
2. `make up`, then `docker compose up -d --force-recreate web-backend` so the container reads the new
   variables.
3. `make e2e-user` creates (or resets) four test users, one per Playwright worker: `E2E_EMAIL` and its
   `+2`, `+3` and `+4` siblings (`e2e+2@example.com`), all with `E2E_PASSWORD`. It refuses unless `DEBUG` is on.
4. `cd e2e && npm ci && npx playwright install chromium`. `@playwright/cli` (used by `/e2e` walks)
   ships on a pre-release Playwright core, never on a final release, so it runs a newer core than
   `@playwright/test`; the skew is deliberate.

Tests run on four workers in parallel (`E2E_WORKERS` in `e2e/users.ts`, `E2E_USER_COUNT` in
`web_backend/users/services.py`; keep them equal). Each worker logs in as its own user, so tests on different
workers never share a research meter, a sidebar or a daily quota; one worker's tests still run one at a time.

Running, from `e2e/`:

- `npx playwright test` runs the login setup and every test; results land in `test-results/` and
  `playwright-report/`.
- `npx playwright show-report` opens the HTML report.
- `bash check-no-password.sh` fails if the password reached any trace, result or report file.

If a run hits a 429 (quota spent), `make e2e-user` refills every test user's quota.

In Claude Code or Copilot CLI, `/e2e new "<prompt>"`, `/e2e run [name]` and `/e2e update <name>` write, run and explain
tests from the specs.

In GitHub Actions, dispatch the `E2E` workflow by hand before a deploy; nothing waits for it. It builds the
stack from the dispatched commit with a throwaway `.env` and a random test password, runs the suite, and
uploads the `playwright-report` artifact (report, traces and screenshots, kept 14 days) even when red;
download it from the run's page. It needs the `BRAVE_SEARCH_KEY` secret in the `dev` environment, next to
the OpenRouter key. It tests the dev configuration (`docker-compose.override.yml`), not
the release images, production nginx or production cookie settings.

### Evals

Dispatch the `Evals` workflow by hand. Pick `type` when dispatching: `fixed` (the default;
inputs written in advance, a few minutes), `live` (Brave and today's pages, up to about 90 minutes),
or `all`. To run only some evals, fill `evals` with their names, comma-separated and without
spaces (`expert_fixed,deep_forecaster_live`); it overrides `type`. It reports to the production Phoenix at
`https://politicalagent.eu/phoenix/`; each run's datasets and experiments appear there, and each
experiment's traces sit in that experiment's own project. Besides the OpenRouter and
Brave keys it needs two secrets in the `dev` environment: `PHOENIX_COLLECTOR_ENDPOINT`
(`https://politicalagent.eu/phoenix/v1/traces`) and `PHOENIX_CLIENT_HEADERS`, the `/phoenix/` Basic
Auth login written as `Authorization=Basic%20<base64 of AUTH_USER:AUTH_PASSWORD>` (the `%20` is
required: the Phoenix client drops a header with a bare space, and its calls then get 401). That
login is also the outer gate of `/admin/`, a risk we accept: a leaked secret opens `/phoenix/`, while
`/admin/` still asks for a Django staff login. Run it only
after a deploy that carries nginx's 50 MB limit on `/phoenix/`: before that, large trace uploads fail
with 413. Locally, run `make evals-fixed`, `make evals-live`, or `make evals` from `agentic_backend/`;
it reads `PHOENIX_COLLECTOR_ENDPOINT` (and `PHOENIX_CLIENT_HEADERS`, for the VPS) from the root `.env`.

### Load tests

`agentic_backend/loadtests/` load-tests the API over real HTTP with [Locust](https://locust.io), without
spending anything: the FastAPI app, auth, the rate limit, the quota charge, the orchestrator, research and
expert agents, LangGraph streaming and checkpointing, and trafilatura's page extraction all run as in
production, while the models, Brave, the page fetches and the Django tables are faked in the
server's process (`loadtests/fakes.py`), with an in-memory checkpointer. No key, database or Docker is
needed.

Each Locust user (`loadtests/locustfile.py`) owns one thread and repeats a round of four requests: a
chat turn, a research turn (the researcher searches and reads five pages, the expert writes from
them, the orchestrator streams the answer), the sidebar list, and the thread's history. A round starts at most every
10 s, which keeps a user under the per-user rate limit. A streamed turn counts as a success only when
its stream ends in a `result` frame, and its time to the first answer token is a `TTFT` row of its own.

Run from `agentic_backend/`:

- `make loadtest` starts the faked server (`loadtests.server`, `realistic` profile: each faked call
  waits about as long as production's providers) on a free port with a random signing key, runs
  Locust headless against it with 50 users started over 5 s for a minute, prints Locust's summary,
  and stops the server.
- `make loadtest LOADTEST_ARGS="--users 100 --spawn-rate 20 --run-time 2m --max-p95 12"` passes
  flags: `--profile instant` (drop every fake delay, so the numbers measure this service's own CPU)
  and `--max-p95 SECONDS` are ours; every other flag is Locust's (`uv run locust --help`), such as
  `--json-file`, `--csv`, or `--html` for its report.
- The run exits 1 when any request failed or any row's p95 is over `--max-p95`.
- `uv run python -m loadtests.compare results/users-*.json` puts several runs' `--json-file results/users-<N>`
  outputs side by side as Markdown tables. Locust stores times rounded (to 100 ms above 1 s), so a
  p99 can read slightly above the exact max.

The `Load tests` workflow (`.github/workflows/loadtests.yml`, on a pull request that touches
`agentic_backend/src/`, `loadtests/` or `uv.lock`, or by hand) runs 50, 100 and 150 users one after
another, writes those tables to the job summary, and uploads Locust's HTML reports.

To use Locust's web UI, start the server with a key and point Locust at it:

```bash
export JWT_SIGNING_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(48))')
uv run python -m loadtests.server --port 8765 --profile realistic &
uv run locust -f loadtests/locustfile.py --host http://127.0.0.1:8765
```

The API's own limits still apply: each research turn spends one of the user's 50 daily units and one
of the site's 2,500.

### After the SEO launch (one-time, then upkeep)

User actions after the `seo-blog` deploy:

1. Confirm `blog@politicalagent.eu` exists — the blog's subscribe link and the privacy
   notice both name it.
2. Paste the three post drafts from `docs/blog/` into `/admin/`: fill `summary`
   (≤160 characters), set `published_at`, and tick `is_published`.
3. Verify the domain in Google Search Console with a DNS TXT record and submit
   `https://politicalagent.eu/sitemap.xml`; import the property into Bing Webmaster
   Tools from Search Console.
4. Re-run the manual checks below after each nginx or settings change:

   - `curl -sI https://www.politicalagent.eu/x` → `301` to `https://politicalagent.eu/x`
   - `curl -sI https://politicalagent.eu/` shows `Strict-Transport-Security: max-age=31536000`
   - `curl -sI https://politicalagent.eu/chat` shows `X-Robots-Tag: noindex`
   - `https://politicalagent.eu/sitemap.xml` uses only `politicalagent.eu` URLs
   - Google Rich Results Test on one post after pasting it
   - Lighthouse shows no request to `fonts.googleapis.com`


:)

## Removed features

The report writer (outline, approval, and written report), document mode (file upload and questions
about the file), and the code sandbox with the expert's calculations were removed. The last version
that has them is the tag `archive/pre-create-agent`. To read or restore one:

```bash
git fetch origin tag archive/pre-create-agent
git checkout archive/pre-create-agent -- agentic_backend/src/agents/reporter   # for example
```

Restored code needs rewiring to the orchestrator's tools. Stored documents are not in the tag: they
were in the table that Alembic `0006` drops.

## License

[MIT](LICENSE).
