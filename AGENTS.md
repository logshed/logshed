# LogShed - Instructions for AI Coding Agents

These are the project rules for any AI coding agent working in this repository (and they are a fair summary for human contributors too). Each rule says why it exists, so apply the reason to cases the rule does not name.

## Project Map
- `backend/app/api`: HTTP routes (web UI routes under `/api`, the external REST API under `/api/v1`).
- `backend/app/core`: ingest pipeline, configuration, security, redaction, outbound address checks, database migrations.
- `backend/app/services`: background workers and domain logic (alerts, AI engine, notifications, storage).
- `backend/app/collectors`: syslog server and Docker log collectors.
- `backend/app/mcp`: the MCP server.
- `frontend/src/components`, `frontend/src/api` (typed API client), `frontend/src/utils`; tests in `frontend/src/test`.
- `backend/tools/api_types.py` writes `frontend/src/api/generated.ts`, the API's request and response types, from the Pydantic models; `frontend/src/types.ts` gives them the names the frontend uses.
- `docs/spec/`: the technical specification, indexed by `docs/SPEC.md`. Read only the modules your task touches.

## Commands
- Python: always the project venv (`.venv/bin/python`, `.venv/bin/pytest`), never the system Python. Inspect installed packages with `.venv/bin/pip show <pkg>`, or `uv pip show <pkg>` in a venv built with `uv`.
- Backend tests: `.venv/bin/pytest backend/tests/ -n auto` (in parallel, one worker per CPU core; about a third faster on 3 cores). One file or one test runs in one process, which is simpler to debug: `.venv/bin/pytest backend/tests/test_schema.py`.
- Backend lint: `.venv/bin/ruff check backend` (rules in `ruff.toml`; CI runs it).
- Frontend tests: `cd frontend && npm test`. Lint: `cd frontend && npm run lint` (ESLint with the React hooks rules; rules in `frontend/eslint.config.js`, and CI runs it). Build: `cd frontend && npm run build` (runs `tsc`, then bundles to `backend/app/static`).
- `test_spa_serves_index_html_for_frontend_routes` needs the frontend built first.
- After changing a Pydantic model the API sends or receives: `.venv/bin/python backend/tools/api_types.py`, then `npm run build`, which reports each place the frontend or the demo no longer fits. `test_api_types.py` fails while `generated.ts` is out of date, so a model cannot change without the frontend's types.
- Timing benchmarks (excluded by default; compare figures before and after a change on the same machine): `.venv/bin/pytest backend/tests/ -m benchmark -s`.
- End-to-end tests: `.venv/bin/pytest backend/tests/ -m e2e`. They cost money or build Docker images; read "Paid API Calls and Secrets" before running them.

## Definition of Done
- Both test suites pass, `ruff check backend` and `npm run lint` are clean and the frontend builds (commands above).
- `docs/spec/` and the user docs (`docs/*.md`, `README.md`) describe any change to what LogShed does, its API or its configuration.
- Anything users will notice has an entry in `CHANGELOG.md` under the unreleased version, in its section (`Added`, `Changed`, `Fixed`, `Security`). A change that needs action when upgrading also gets an `Upgrade Notes` entry.
- New or changed backend code has tests in `backend/tests/`; a bug fix has a test that fails without the fix.

## Paid API Calls and Secrets
- **The default test run makes no outbound calls.** `pytest.ini` excludes the `e2e` and `benchmark` markers, and the unit tests replace the AI SDKs and Docker with mocks. Keep it that way: a test that needs a live provider, Docker build or other external service is marked `@pytest.mark.e2e`.
- **`-m e2e` spends the developer's money and time.** `backend/tests/test_live_ai_models.py` calls OpenAI, Anthropic, Google Gemini and OpenRouter with the keys in `.env` or the environment, and `TestDockerLiveContainer` in `test_deployment.py` builds a Docker image. Ask the developer before running any of them.
- **Do not assume the developer can pay for every provider.** Many contributors have keys for one provider, free tiers only, or no keys at all. Ask which providers they can use, run only those tests (`-k`), and keep to the few calls that the check needs.
- **A test without its key skips; a key without credit or quota fails** with the provider's error (for example `429`, "insufficient quota" or a billing message). That is the developer's plan, not a LogShed bug: report it, and do not change code or tests to make it pass. Overloaded providers (`503`, `504`, "high demand") are also not LogShed faults; retry later.
- **Before choosing model names for a live check or a test,** list the provider's current models (free: OpenAI `GET /v1/models` shows each model's `shutdown_date`, Anthropic `GET /v1/models`, Gemini `GET /v1/models`, OpenRouter `GET /api/v1/models` shows `expiration_date`). Pick models with no shutdown or expiration date.
- **Never print, log or commit keys.** `.env` is gitignored; refer to keys by variable name only (`OPENAI_API_KEY`, `CLAUDE_API_KEY` or `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_KEY`).

## Backend Test Conventions
`backend/tests/conftest.py` keeps the backend suite fast (about a minute). Know these before writing or debugging tests:
- **Shared FastAPI app:** In tests, `create_app()` returns a cached instance (one per CORS origin set, `ENABLE_API_DOCS` value and built-frontend presence), because building the app costs about 0.12 s and hundreds of tests use one. Never change the returned app (routes, middleware, mounts or `app.state`); call `create_app.uncached()` when a test needs its own instance. `app.dependency_overrides` is cleared after each test.
- **Pre-migrated databases:** `run_migrations(path)` on a file that does not exist yet copies a database migrated once per run (about 25 s saved). Any other call runs the real migrations: extra arguments, an existing file, or `MIGRATIONS`, `MIGRATION_NEEDS` or `get_connection` patched. Call `run_migrations.uncached(path)` to run them anyway.
- **Low-cost Argon2id:** `hash_password()` uses minimal Argon2id cost parameters in tests. Production-cost hashes still verify, but tests must not assert the production cost parameters on hashes made by `hash_password()`.
- **No real waiting:** Tests never sit out production timeouts or backoffs (SQLite `busy_timeout`, retry delays, batch windows). Worker delays are class attributes that tests lower (for example `QueueConsumer.RETRY_BACKOFF`, `DailyDigestWorker.CHECK_INTERVAL`); patch the value down or inject the condition. Check new slow tests with `--durations=20`.
- **No fixed sleep before an assert:** it fails on a slow CI runner. Wait for the condition with `wait_until`, or for the work itself (`AlertEvaluator.stop()`, or `SyslogParseQueue.close()` outside tests of the ingest-room wait and TCP pausing, which closing skips); check that something does not happen with `stays_true` (both helpers in `tests/wait_helpers.py`).
- **No network:** `conftest.py` answers host name lookups without DNS: a public name such as `discord.com` resolves to a public address; single labels and local or reserved suffixes (`.lan`, `.local`, `.invalid`) do not resolve; IP literals and `localhost` go to the real resolver. A test that needs other answers patches `_socket.getaddrinfo` (patching `socket.getaddrinfo` would also replace the notifier's connect-time address guard).
- **Lifespan tests:** a test that runs the app lifespan uses the `free_syslog_port` fixture and `ENABLE_DOCKER=false`, and stubs `DockerCollectorPool.start` when Docker hosts exist.
- **Close what you open:** `pytest.ini` turns a `ResourceWarning` (an unclosed SQLite connection, file or socket) into an error, and `conftest.py` fails the run if one is still unclosed at the end. Open test databases with `open_db` (`tests/db_helpers.py`), and stop or close the workers a test creates. Run with `PYTHONTRACEMALLOC=12` to see where a leaked connection was opened.
- **Async mocks:** Give `AsyncMock.side_effect` an async function, never a coroutine object such as `asyncio.sleep(10)` (it is never awaited and leaks a `RuntimeWarning` into unrelated tests).
- **Timing margins:** CI runners are slower than a laptop. Give clock-based tests generous margins, or use a fake clock.

## Frontend Test Conventions
- **Pool:** Vitest's `vmThreads` pool runs each file in its own VM context in a few worker threads, rather than a process per file. The files share their worker's process, so:
  - `window.location` cannot be replaced: spy on `reloadPage` (`src/utils/reloadPage.ts`) instead.
  - Setting `process.env.TZ` does nothing in a worker thread. Set the browser's time zone with `setBrowserTimeZone` (`src/test/browserTimeZone.ts`), which fails if the zone did not change, and add the file to `BROWSER_ZONE_TEST_FILES` in `vite.config.ts`, which runs those files in the `forks` pool.
  - Read a test that fails only in this pool as a test that depends on the pool, and fix the test.
- A test file that uses no DOM starts with `// @vitest-environment node`, which skips building a jsdom for it. `src/test/setup.ts` runs for every file, so it checks for `window` before using it.
- No `act(...)` warnings on stderr: await the state updates a test causes.
- Use fake timers (`vi.useFakeTimers()`, `vi.advanceTimersByTimeAsync`) instead of real waits for debounces, retries and redirect timers, and restore real timers in a `finally`.
- Build the API objects a test mocks with the builders in `src/test/apiFixtures.ts` (`makeAlertRule({ name: 'x' })`): each returns every field the server sends, with the backend's defaults, so a changed model fails `tsc` once there instead of in every test. Give a test the values the server would send for its case (for example `ai_enabled: true` where it needs the AI settings).
- Replace the `src/api/*` functions (`vi.spyOn` or `vi.mock`) rather than `fetch`; stub `fetch` only in tests of the API client or the sign-in flow.
- Tests that download a file use `src/test/downloadStubs.ts`.

## Architecture
- **Runtime:** Python 3.14 (the Docker image and CI) with `asyncio`, FastAPI and SQLite (WAL mode and FTS5); React, Vite and Tailwind CSS for the frontend, bundled into `backend/app/static`.
- **Single process:** one container, one OS process, running supervised `asyncio` tasks: `SyslogServer`, `DockerCollectorPool` (one `DockerTailer` per Docker host), `QueueConsumer`, `FTSIndexWorker`, `PruneWorker`, `StorageMetricsWorker`, `TopSourcesWorker`, `ModelRefreshWorker`, `DropFilterWorker`, `MaintenanceSweepWorker`, `SourceActivityWorker`, `DailyDigestWorker` and `LoopLagMonitor` (started in `backend/app/main.py`). Never run more than one uvicorn worker (`--workers 1`): the ingest queue, rate limiters and drop counters live in process memory and would silently disagree across processes.
- **Database:** stdlib `sqlite3` through `asyncio.to_thread()`, with thread-local connections (for reads and writes) reused by `run_db_query` (`backend/app/api/deps.py`). Stored logs are read and written only through the log store (`backend/app/services/log_store.py`), because the way logs are stored changes under it. Its helpers `services/log_query.py` and `services/fts_indexer.py`, the day-file layout (`core/day_files.py`), the migrations and the backup also run SQL on `logs`; put new log queries in the store, not in them. `test_only_the_store_runs_sql_on_logs` fails when any other module names `logs` or `logs_fts` in SQL (it cannot see a table name built at run time). The schema version is `PRAGMA user_version`, set by the migrations in `backend/app/core/migrations.py`. Full-text indexing runs apart from ingestion in `FTSIndexWorker` (target catch-up under 1 s), with its progress in `fts_index_state`. No external database servers.
- **Docker access:** talk to the Docker Engine API with `httpx` (`httpx.HTTPTransport(uds=...)` for the Unix socket), respecting `DOCKER_HOST` (a socket or `tecnativa/docker-socket-proxy`).
- **Security baseline:** the container drops privileges with `gosu` to the user in `PUID` and `PGID` (default 1000:1000); native auth with Argon2id password hashes and HTTP-only `SameSite=Lax` session cookies.

## Public Contracts
Users and their tools rely on these, so keep changes backward compatible: `/api/v1/*`, the MCP tool names and argument schemas, the HTTP ingest format, the syslog formats, environment variable names and `unraid-template.xml`. When a path is renamed, keep the old one as a hidden alias (`include_in_schema=False`), as the alert rule export and import routes do. The web UI routes under `/api` ship with the frontend and may change together with it.

## Migrations
- Never change a migration that has shipped in a release; add `migrate_vN` and register it in `MIGRATIONS`. Each migration and its `user_version` bump run in one transaction.
- Add a test that upgrades a database from the previous version.
- Keep the FTS5 triggers consistent with the `logs` table.

## Security Choke Points
New code goes through these, never around them:
- Text sent to an AI provider passes through `core/redactor.py`.
- Every outbound URL (notifications, Docker hosts, AI base URLs) gets the address checks in `core/net_guard.py`, and notification URLs also the notifier's URL and redirect checks.
- Patterns written by users run on the `regex` package with its per-match timeout, through `core/regex_validator.py`. LogShed's own patterns stay on `re`.
- Stored secrets are encrypted with `encrypt_value` (`core/security.py`).
- Every new endpoint requires authentication; `/api/v1` endpoints also require an API token scope.
- Mutating requests require the `X-Requested-With` CSRF header (Bearer token requests are exempt).

## Event Loop and Ingest Hot Path
- No blocking I/O on the event loop: database work goes through `asyncio.to_thread()` or `run_db_query`.
- Code that runs for every received log line runs thousands of times per second: keep it small, and measure before and after changing it (`-m benchmark`).

## Time
- Store timestamps in UTC.
- Show and read times in the server's time zone (`TZ`), not the browser's; several past bugs came from mixing the two.

## New Settings
- A new environment variable goes into `docs/CONFIGURATION.md`, which lists every variable LogShed reads, and into the spec that describes what it changes (for a setting, the list in `docs/spec/architecture.md` section 1.1).
- Add it to `.env.example` when a Compose user would commonly set it, and to `unraid-template.xml` only when an Unraid user should decide it at install (today user and group IDs, time zone, the backup before upgrades and the log level): every template variable is a field on Unraid's install form, so the form stays short.
- `backend/tests/test_settings_lists.py` fails when a variable the code or `entrypoint.sh` reads is missing from `docs/CONFIGURATION.md`, or when any of these lists names a variable nothing reads.

## Dependencies
- **No new dependencies without the maintainer's approval.** Approved: everything already in `backend/requirements*.txt` and `frontend/package.json`. In particular `fastapi`, `uvicorn`, `httpx`, `argon2-cffi`, `cryptography`, `google-genai`, `openai`, `anthropic`, `mcp`, `pydantic`, `apprise`, `regex`, `@tanstack/react-virtual`, `recharts`, `lucide-react`, the backend dev dependency `pytest-xdist` (parallel test runs; not in the image), and the frontend dev dependency `swagger-ui-dist` (the build copies its bundle to `/docs-assets/` for the self-hosted `/docs` page). `regex` is only for user-written alert and drop rule patterns, because it supports a per-match timeout. `httpx2` is the HTTP library inside the `openai`, `anthropic` and `google-genai` SDKs; LogShed imports it only to catch their transport errors, and makes its own requests with `httpx`.
- **Standard library first:** for anything else, reach for `sqlite3`, `json`, `dataclasses`, `pathlib`, `logging` and `typing` before an external package.
- **Never add:** `aiosqlite`, the `docker` or `aiodocker` SDKs (use `httpx`, above), ORMs such as `sqlalchemy`, or data-science libraries such as `pandas`, `numpy` and `scipy`. They are heavy for a single small container and duplicate what the code already does.

## Code, Text and Commits
- **Match the surrounding code:** naming, comment density and idiom. Ruff lints the backend; no formatter is configured, so do not run `ruff format`.
- **UI components:** before creating or modifying any file under `frontend/src/components/`, read `docs/spec/frontend.md` Section 4 ("Theme & Visual Styling"). Screens are built from the shared components in `components/common/` (`Button`, `TextField`, `SelectDropdown`, `MultiSelectDropdown`, `Card` and the rest) and the colour roles in `frontend/src/index.css`, never stock Tailwind colours or new inline styles for a control.
- **Hook dependencies:** a dependency left out of a React hook's list on purpose gets `// eslint-disable-next-line react-hooks/exhaustive-deps -- <why>` on the line before the list, so the reason stays next to it.
- **No plan or backlog IDs** (such as `BL-12`, `B-23`, `S-14`, `WP3` or `Item #4`) in code, comments, docstrings, test names, `describe` blocks or commit messages. They mean nothing to future readers; say what the code does instead.
- **No em dashes** (the character U+2014) anywhere: code, UI text, error messages, tests and docs. Use ` - `, commas or parentheses. Avoid curly quotes and other typographic symbols in code strings.
- **Dialect-neutral English** in everything users read (UI text, messages, tooltips, docs): avoid words spelled differently in US and British English (*-ize/-ise*, *-ization/-isation*, *-or/-our*, *license/licence*, *defense/defence*). Use words with one spelling, such as *redaction* for *sanitization*, *validation* for *standardization*, *efficiency* for *optimization*, *rely on* for *in favor of*. Code, SQL keywords (SQLite `OPTIMIZE`), library identifiers, HTTP headers and protocol terms keep their required spelling.
- **Commit messages:** one line, `Type: what is now true, in plain words` (types: `Fix`, `Feat`, `Refactor`, `Docs`, `Chore`, `Perf`, `Security`).
