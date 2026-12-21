# Core, storage, MCP and advanced settings

The environment variables for the container, retention, the MCP server and rarely changed options.

## Core Settings

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `PORT` | `8080` | Docker Compose only | HTTP listening port for the web dashboard, REST API, MCP and HTTP ingest, on every IPv4 and IPv6 address of the container (IPv4 only when the container has no IPv6). | 1.0.0 |
| `DATA_DIR` | `/data` | Docker Compose only | Path to persistent storage directory for the SQLite database, encryption key, and custom rule presets. | 1.0.0 |
| `PUID` | `1000` | Docker Compose only | User ID used for internal execution after privilege dropping via `gosu`. Use a non-root user: `0` (also `00` and so on) makes LogShed refuse to start, with an error that names the variable. The files in `/data` are handed to this user on start. New database files are created with `umask 027`, so they are not world-readable on the host bind mount. | 1.0.0 |
| `PGID` | `1000` | Docker Compose only | Group ID used for internal execution after privilege dropping via `gosu`. Use a non-root group: `0` makes LogShed refuse to start, like `PUID=0`. | 1.0.0 |
| `TZ` | `UTC` | Docker Compose only | Container timezone identifier (for example, `UTC`, `America/New_York`, `Europe/London`). | 1.0.0 |
| `APP_URL` | *(empty)* | Web UI or Compose | Public base URL of the LogShed instance (for example, `https://logs.example.com`), configured in **Settings > Application > Public Instance URL** or via `APP_URL`. Used for Single Sign-On redirect URIs, alert notification links and MCP URLs. Must be a root `http://` or `https://` URL with no sub-path. | 1.1.0 |
| `INTERNAL_LOG_LEVEL` | `WARNING` | Web UI or Compose | Log level for LogShed internal diagnostic logging (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`, or `DISABLED`; the numbers `10` to `50` of the standard levels also work). Logs from alerting, notifications and AI analysis are stored but never evaluated by alert rules, so a rule cannot trigger itself. Called `LOGSHED_INTERNAL_LOG_LEVEL` before 2.0.0; that name still works. | 1.1.0 |

**What `docker logs` shows, and what is stored.** LogShed prints its own messages at `INFO` and above (database migrations, listeners and workers starting and stopping, warnings and errors) to the container's console, beside uvicorn's lines. Each line has the time in the server's time zone (`TZ`), the level and the part of LogShed that wrote it, for example `2026-11-09 15:04:05 INFO     app.core.migrations: Migrating from 2 to 3`. `INTERNAL_LOG_LEVEL` does not change what is printed: it sets which of these messages are also stored as logs (host `logshed`). The Docker collector never reads LogShed's own container (one named `logshed`, `log-shed` or `log_shed` in any letter case, or whose ID matches the container's host name, which Docker sets by default), so console lines are not stored a second time.

## Storage and Retention

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `MAX_RETENTION_DAYS` | `30` | Web UI or Compose | Log retention in days (a whole number of at least `1`; a value above `36500` counts as `36500`). While the variable is set, it is both the retention and the slider's ceiling, and the slider on the **Storage** page is locked. Without it, choose 1 to 30 days on the **Storage** page. The value saved there is never overwritten, so it applies again (capped at 30 days) once you remove the variable. | 1.0.0 |
| `AUTO_BACKUP_ON_MIGRATION` | `true` | Web UI or Compose | Back up the database before an upgrade changes its schema (see [Database Backups](backups.md#database-backups)). Set to `false` to upgrade without a backup, for example when the disk has no room for one. When set, it wins over the checkbox on the Storage page, which is then locked; when not set, the checkbox decides (on by default). | 1.4.0 |
| `DB_PATH` | *(empty)* | Docker Compose only | Custom SQLite database file path. Supported for backward compatibility; prefer `DATA_DIR`. | 1.0.0 |
| `SECRET_KEY_PATH` | *(empty)* | Docker Compose only | Custom path to the persisted encryption key file. Supported for backward compatibility; prefer `DATA_DIR`. | 1.0.0 |

## Model Context Protocol (MCP)

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `ENABLE_MCP` | `false` | Web UI or Compose | Master switch to activate the integrated Model Context Protocol (MCP) server endpoints and tools (`true` or `false`). Called `LOGSHED_ENABLE_MCP` before 2.0.0; that name still works. | 1.3.0 |
| `MCP_ALLOW_QUERY_TOKEN` | `false` | Docker Compose only | Accept the API token in the URL query string (`?token=`) on MCP routes (`true` or `false`). Off by default because URLs are written to reverse proxy access logs. Prefer the `Authorization: Bearer` header; turn this on only for MCP clients that cannot send headers and can only be given a URL. A warning is logged while a token in the URL is used. | 1.3.0 |

## Advanced

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `ENVIRONMENT` | `production` | Docker Compose only | Runtime mode (`production` or `development`). `development` adds the localhost development CORS origins (ports 5173, 8080 and 3000) and includes tracebacks in AI failure logs. Use this, not `DEBUG`, for a local frontend dev server. | 1.0.0 |
| `DEBUG` | `false` | Docker Compose only | Includes tracebacks in AI failure logs (`true` or `false`). Since 1.3.0 it no longer trusts localhost development origins; use `ENVIRONMENT=development` for that. | 1.0.0 |
| `CORS_ORIGINS` | *(empty)* | Docker Compose only | Comma-separated list of permitted origins for cross-origin resource sharing requests. List each trusted origin. A `*` entry is ignored and an error is logged, because with credentials it would let any website send logged-in requests. Cross-origin requests may send only the `Content-Type`, `X-Requested-With` and `Authorization` headers. | 1.0.0 |
| `ENABLE_API_DOCS` | `true` | Docker Compose only | Serves the interactive API documentation (`/docs`) and `/openapi.json`; `/redoc` (ReDoc, until 1.5.0) redirects to `/docs`. The pages need the web login (without one, `/docs` redirects to the login page and `/openapi.json` returns `401`); `/openapi.json` also accepts any valid API token in `Authorization: Bearer`. Swagger UI is served by LogShed itself, so it works offline. Set to `false` to turn them off. | 1.3.0 |
| `LOGSHED_VERSION` | *(runtime build)* | Docker Compose only | Override the version string displayed in the web dashboard header. | 1.0.0 |
| `LOGSHED_IMAGE_REPO` | `logshed/logshed` | Docker Compose only | Container image repository checked for version updates. | 1.1.0 |
| `SQLITE_TMPDIR` | `/data/.tmp` | Docker Compose only | Folder for SQLite's temporary files (see [Data Persistence Paths](data-folder.md)). The image sets it, and the container moves it beside the database when `DATA_DIR` or `DB_PATH` change. Set it only to put these files on another disk; the folder must exist and be writable by `PUID`, or SQLite falls back to `/var/tmp` inside the container. | 1.4.0 |
