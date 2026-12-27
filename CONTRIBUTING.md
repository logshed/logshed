# Contributing to LogShed

Thank you for your interest in contributing to LogShed! Whether you are fixing a bug, improving documentation, or proposing a feature, these guidelines will help you get started.

## Project Scope

LogShed is a self-hosted log aggregator and syslog server built for home labs and personal servers. It runs as a single container with zero external database dependencies.

Before starting work on a large new feature, please open a [Feature Request](https://github.com/logshed/logshed/issues/new?template=feature_request.yml) first so we can confirm it fits the project scope.

## Local Development Setup

Prerequisites: **Python 3.14+** and **Node.js 24+**.

```bash
# 1. Clone the repository
git clone https://github.com/logshed/logshed.git
cd logshed

# 2. Set up the Python virtual environment and install backend dependencies
python3.14 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt -r backend/requirements-dev.txt   # app and test dependencies

# 3. Install frontend dependencies, lint, run tests, and build static assets
cd frontend
npm install
npm run lint
npm test
npm run build
cd ..

# 4. Lint the backend and run its test suite
.venv/bin/ruff check backend
.venv/bin/pytest backend/tests/ -v

# 5. Start the local development server (DATA_DIR keeps the database in ./data instead of /data)
DATA_DIR=./data .venv/bin/python -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8080 --reload --no-proxy-headers
```

## Architecture & Coding Guidelines

- **Single-Process Model:** LogShed runs a single OS process (`--workers 1`) with supervised `asyncio` background tasks. In-memory ingestion queues, rate limiters, and drop counters are process-local.
- **Standard Library First:** Database access uses Python's built-in `sqlite3` (WAL mode + FTS5) with `asyncio.to_thread()`. Do not introduce ORMs (`sqlalchemy`), async SQLite wrappers (`aiosqlite`), or Docker SDK packages (`docker` / `aiodocker`).
- **Dependencies:** Do not add new third-party Python or npm dependencies without discussing them in an issue first.
- **Testing:** New or changed backend code should include unit or integration tests in `backend/tests/`. Tests must run offline and deterministically without real sleep delays; tests that require live Docker builds or external services must be marked with `@pytest.mark.e2e`.
- **Style & Copy:** Keep UI text and documentation clear and concise. Avoid em dashes (` - ` with spaces instead) and prefer words with identical US and British English spellings in user-facing text.
- **Accessibility:** Everything in the web interface must work from the keyboard, with a visible focus, a name on every control and AA contrast in both themes. The details are under "Accessibility Baseline" in [the theme spec](docs/spec/frontend/theme.md), and users read about it in [Keyboard and accessibility](docs/accessibility.md).
- **AI Coding Agents:** If you use an AI coding agent, point it at [`AGENTS.md`](AGENTS.md), which holds the project rules. End-to-end tests (`-m e2e`) build Docker images and call paid AI providers with your own keys, so run only the ones your keys and plans cover.

## Submitting a Pull Request

1. Create a new branch from `main`.
2. Make your changes and add tests that cover what you added or changed.
3. Lint the backend (`.venv/bin/ruff check backend`) and the frontend (`cd frontend && npm run lint`), run both test suites (`.venv/bin/pytest backend/tests/ -v` and `cd frontend && npm test`) and build the frontend (`cd frontend && npm run build`).
4. Open a Pull Request against `main` and fill out the PR template.

## Terms for Contributions

LogShed is distributed under the [GNU AGPL-3.0](LICENSE). By opening a pull request you confirm that:

- you wrote the contribution, or have the right to submit it; and
- it may be distributed as part of LogShed under the AGPL-3.0.

You keep the copyright to your work.
