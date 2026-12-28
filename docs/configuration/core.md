# Retention, time zone and other basic settings

The variables for the container itself, how long logs are kept, the MCP server and rarely changed options. Most installs need only `PUID`, `PGID` and `TZ`. See [Configuring LogShed](overview.md) for how variables and the web interface work together.

## Core settings

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `PORT` | `8080` | Docker Compose only | Port inside the container for the web interface, REST API, MCP and HTTP ingest, over IPv4 and IPv6. | 1.0.0 |
| `DATA_DIR` | `/data` | Docker Compose only | Folder for the database, encryption key and your own rule presets. See [The data folder](data-folder.md). | 1.0.0 |
| `PUID` | `1000` | Docker Compose only | User ID LogShed runs as. The files in `/data` are handed to this user at every start. `0` (root) is refused. | 1.0.0 |
| `PGID` | `1000` | Docker Compose only | Group ID LogShed runs as. `0` (root) is refused. | 1.0.0 |
| `TZ` | `UTC` | Docker Compose only | Your time zone, for example `America/New_York` or `Europe/London`. Used for syslog timestamps without a zone, maintenance schedules and the daily digest. | 1.0.0 |
| `APP_URL` | *(empty)* | Web interface or Compose | The address you open LogShed at, for example `https://logs.example.com`. Used in notification links, MCP URLs and single sign-on. Must start with `http://` or `https://` and have no path after the host. In the web interface: **Settings > Application > Public Instance URL**. | 1.1.0 |
| `INTERNAL_LOG_LEVEL` | `WARNING` | Web interface or Compose | Which of LogShed's own messages are stored as logs: `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` or `DISABLED` (the numbers `10` to `50` of the standard levels also work). Called `LOGSHED_INTERNAL_LOG_LEVEL` before 2.0.0; that name still works. | 1.1.0 |

If the container stops at once with `LogShed refuses to start`, `PUID` or `PGID` is set to `0`. Set both to a user that is not root.

New database files in `/data` can be read only by that user and group, not by other users on the host.

### LogShed's own messages

`docker logs logshed` shows LogShed's messages at `INFO` and above, with times in your `TZ`. `INTERNAL_LOG_LEVEL` does not change that. It decides which of them you can also find in the Console, under the host `logshed`.

Alert rules can match these stored messages, except those about alerting, notifications and AI analysis. Skipping those stops a rule from triggering itself.

LogShed does not collect its own container's output through Docker, so messages are not stored twice. It knows itself by the host name Docker gives the container, and by the names `logshed`, `log-shed` and `log_shed`, so other containers with those names are skipped too. If you give the container another name and also set `hostname` or use host networking, add that name to the excluded containers.

### Monitor LogShed

Point an uptime monitor such as Uptime Kuma at `http://<YOUR_SERVER_IP>:8080/api/health` and have it look for `"status":"ok"` in the answer. It needs no sign-in. The status code alone is not enough: LogShed also answers `200` while an upgrade runs or waits for you. Other addresses, such as `/health`, answer with the web page even when something is wrong.

For figures such as the number of logs received, use `GET /api/v1/system/metrics` with an API token that has the `system:read` scope. It answers in JSON. See the [REST API](../spec/api/endpoints-v1.md).

## Storage and retention

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `MAX_RETENTION_DAYS` | *(empty)* | Web interface or Compose | How many days logs are kept, a whole number from `1` to `36500`. When empty, the slider on the **Storage** page decides: 14 days by default, from 1 to 30. | 1.0.0 |
| `AUTO_BACKUP_ON_MIGRATION` | `true` | Web interface or Compose | Back up the database before an upgrade that changes its structure. Set to `false` only if the disk has no room for a backup. In the web interface: **Back up the database before upgrades** on the **Storage** page. See [Database Backups](backups.md#database-backups). | 1.4.0 |
| `DB_PATH` | *(empty)* | Docker Compose only | Another path for the database file. Kept for old installs; use `DATA_DIR` instead. | 1.0.0 |
| `SECRET_KEY_PATH` | *(empty)* | Docker Compose only | Another path for the encryption key file. Kept for old installs; use `DATA_DIR` instead. | 1.0.0 |

**To keep logs longer than 30 days**, set `MAX_RETENTION_DAYS`. It sets the retention itself, not only the upper limit, and locks the slider.

> [!WARNING]
> Each of these deletes logs and alert history as soon as LogShed starts, without asking:
> - **Removing `MAX_RETENTION_DAYS`**, or giving it a value LogShed cannot use, such as `0` or `90d`. The value last saved on the **Storage** page applies again: 14 days if you never changed it, 30 at most.
> - **Setting it to fewer days than you keep now.**
>
> If you may still want the older logs, [make a backup](backups.md#make-a-backup-now) first and download it.

**When logs are deleted.** LogShed cleans up at start-up and a few minutes after midnight UTC. It deletes a whole UTC day at once, so a log can stay up to a day longer than the retention. **Log Files** on the **Storage** page shows when each day goes.

If you lower the slider and that would delete anything, LogShed first shows what, then lets you choose **Save and Delete Now** or **Delete at Next Daily Cleanup**. The retention also applies to alert history.

## Model Context Protocol (MCP)

These control the server that lets AI clients query your logs. To set it up, see [Connect an AI assistant (MCP)](../mcp/setup.md).

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `ENABLE_MCP` | `false` | Web interface or Compose | Turns the MCP server on. In the web interface: **Settings > API & MCP Access**. Called `LOGSHED_ENABLE_MCP` before 2.0.0; that name still works. | 1.3.0 |
| `MCP_ALLOW_QUERY_TOKEN` | `false` | Docker Compose only | Accepts the API token in the URL (`?token=`), for MCP clients that cannot send an `Authorization: Bearer` header. | 1.3.0 |

> [!WARNING]
> Leave `MCP_ALLOW_QUERY_TOKEN` off if your client can send headers. URLs are written to reverse proxy access logs, so the token would end up there too. LogShed logs a warning while a token in the URL is used.

## Advanced

You rarely need these.

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `ENABLE_API_DOCS` | `true` | Docker Compose only | Serves the interactive API documentation at `/docs` and `/openapi.json`. Both need you to be signed in; `/openapi.json` also accepts any valid API token. | 1.3.0 |
| `CORS_ORIGINS` | *(empty)* | Docker Compose only | Comma-separated web addresses of other sites whose pages may call LogShed from a browser. `*` is ignored with an error in the log, because it would let any website send requests as you. Such requests may send only the `Content-Type`, `X-Requested-With` and `Authorization` headers. | 1.0.0 |
| `SQLITE_TMPDIR` | `/data/.tmp` | Docker Compose only | Folder for the database's temporary files. Set it only to put them on another disk. The folder must exist and be writable by `PUID`, or the files go to `/var/tmp` inside the container. See [The data folder](data-folder.md). | 1.4.0 |
| `LOGSHED_IMAGE_REPO` | `logshed/logshed` | Docker Compose only | Image repository on `ghcr.io` checked for new versions. | 1.1.0 |
| `LOGSHED_VERSION` | *(the installed version)* | Docker Compose only | Replaces the version number LogShed reports, for example under **About LogShed**. Leave it unset: the update check and backups use it too. | 1.0.0 |
| `ENVIRONMENT` | `production` | Docker Compose only | For people working on LogShed. `development` accepts requests from a local frontend server (`localhost` ports 5173, 8080 and 3000) and adds tracebacks to AI errors in the log. | 1.0.0 |
| `DEBUG` | `false` | Docker Compose only | Adds tracebacks to AI errors in the log. | 1.0.0 |
