# Technical Specification: LogShed

LogShed is a lightweight, single-container, host-independent log aggregation, search, and AI-assisted troubleshooting application designed for home servers and self-hosted environments.

The specification is split into short pages under [`docs/spec/`](spec/), one folder per module, so that a developer or an AI coding assistant reads only the part a task touches.

---

## Specification Directory & Navigation

| Module | What it covers | Pages |
| :--- | :--- | :--- |
| **Architecture** | The single process and its supervised background workers, start-up states and recovery, privilege reduction, and how each setting gets its value. | [Process model and background workers](spec/architecture/processes.md)<br>[Start-up](spec/architecture/startup.md)<br>[Configuration: bootstrap variables and runtime settings](spec/architecture/configuration.md) |
| **Database** | SQLite in WAL mode, the schema and its migrations, the log store and its day files, FTS5 indexing, connections, pruning and backups. | [Database overview](spec/database/overview.md)<br>[Schema migrations v1 and v2](spec/database/migrations-v1-v2.md)<br>[Schema migration v3 (LogShed 1.3.0)](spec/database/migrations-v3.md)<br>[Schema migrations v4 to v6](spec/database/migrations-v4-v6.md)<br>[The log store](spec/database/log-store.md)<br>[Day files](spec/database/day-files.md)<br>[Full-text indexing and database connections](spec/database/indexing.md)<br>[Retention and storage metrics](spec/database/retention.md)<br>[Database backups](spec/database/backups.md) |
| **Ingestion pipeline** | The syslog listener (UDP, TCP, TLS), HTTP ingest, Docker tailing with `httpx`, the multiline assembler, the bounded queue, rule evaluation and LogShed's own logs. | [Syslog and HTTP ingest](spec/pipeline/syslog.md)<br>[Docker ingestion](spec/pipeline/docker.md)<br>[Queue, rules and storing logs](spec/pipeline/queue.md) |
| **AI analysis** | On-demand analysis, alert enrichment, follow-up conversations, prompts, provider clients and redaction before dispatch. | [AI analysis](spec/ai-engine/analysis.md)<br>[AI providers and redaction](spec/ai-engine/providers.md) |
| **Security** | Password and single sign-on, sessions, encrypted secrets, outbound address checks, token scopes, CSRF protection, rate limits and response headers. | [Sign-in and sessions](spec/security/sign-in.md)<br>[Stored secrets and outgoing connections](spec/security/secrets.md)<br>[API tokens and permissions](spec/security/api-tokens.md)<br>[Web protections](spec/security/web.md) |
| **API** | Rules for every route, the web UI routes under `/api`, the external REST API under `/api/v1`, the MCP server and the AI stream events. | [API conventions](spec/api/conventions.md)<br>[Log, pattern and saved view endpoints](spec/api/endpoints-logs.md)<br>[Alert and notification endpoints](spec/api/endpoints-alerts.md)<br>[Severity rule and drop rule endpoints](spec/api/endpoints-rules.md)<br>[Sign-in, token, alias, settings and Docker host endpoints](spec/api/endpoints-settings.md)<br>[System endpoints](spec/api/endpoints-system.md)<br>[External REST API v1 endpoints](spec/api/endpoints-v1.md)<br>[MCP server](spec/api/mcp.md)<br>[AI endpoints and stream events](spec/api/ai.md) |
| **Frontend** | The React app: navigation, each screen, the shared components, and the theme with its layout and accessibility rules. | [Frontend overview](spec/frontend/overview.md)<br>[Console: the live log stream](spec/frontend/console-stream.md)<br>[Console: search, filters and saved views](spec/frontend/console-search.md)<br>[Console: patterns, histogram, downloads and selection](spec/frontend/console-patterns.md)<br>[Console: log details and deleting logs](spec/frontend/log-details.md)<br>[Operations](spec/frontend/operations.md)<br>[AI analysis dialog](spec/frontend/ai-analysis.md)<br>[Storage](spec/frontend/storage.md)<br>[Settings](spec/frontend/settings.md)<br>[Shared components](spec/frontend/components.md)<br>[Theme and layout](spec/frontend/theme.md) |
| **Deployment** | The multi-stage Docker build, `entrypoint.sh` (user, group and Docker socket permissions), ports, volumes, health check, the Unraid template and remote Docker hosts. | [Deployment](spec/deployment.md) |

---

## Developer Workflow & Test Conventions

This specification describes what LogShed does. How to work on it lives in [`AGENTS.md`](../AGENTS.md) at the repository root: build and test commands, coding standards, dependency guardrails, and the backend test suite conventions (shared app fixture, low-cost Argon2id hashing, the `e2e` marker). Read it before changing code or tests.
