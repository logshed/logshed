# MCP tools, resources and prompts

What an assistant connected to LogShed can call and read.

## Available MCP Tools Reference

LogShed registers eight dedicated tools with your AI assistant:

| Tool Name | Parameters | Purpose |
|---|---|---|
| `get_system_metrics` | None | Retrieves live homelab telemetry: current log ingestion rate, `udp_receive_errors` (UDP datagrams the kernel discarded because the receive buffer was full since syslog started, or `null` when unknown), the event loop lag over the last 60 seconds (`loop_lag_ms`, `loop_lag_p95_ms`, `loop_lag_max_ms`), 1-hour and 24-hour error totals, 24-hour counts per severity from emergency to warning (`severity_counts_24h`), top error applications and hosts, active alert rule states, disk usage, maintenance status, the configured sources (host aliases and enabled Docker hosts) with when each last sent a log (`sources`), the time and size of the newest backup (`last_backup`, or `null`), and the new error patterns of the last 24 hours (`new_error_patterns`: a count and the newest ten, templates redacted). The response includes `live_counters_available`; it is `false` over stdio, where the live ingestion counters are `null`. |
| `list_services` | None | Returns distinct application names (`app_name`) and host sources (`source_alias` / `source_ip`) currently sending logs to LogShed, along with host-to-app relationship maps. At most 500 hosts and 500 apps are returned; `truncated` is `true` when the lists were capped (use `count_logs` with `group_by` to explore further). |
| `count_logs` | `query`, `apps`, `sources`, `severity`, `severity_max`, `from_time`, `to_time`, `group_by`, `group_limit` | Counts logs matching filters with optional grouping (`severity`, `app`, `source`; aliases `level`, `app_name`, `source_alias`, `host`). Fast and token-efficient for checking error volume and trends without fetching full payloads. Logs without an app name group as `(no app name)`, which `apps` also accepts. App and source grouping returns at most `group_limit` groups (default 25, max 200) and sets `truncated` when more exist, while `total` still counts every matching log. Reports `query_fallback_reason` when a query fell back to plain words. Supports relative time (`"1h"`, `"24h"`, `"since_midnight"`) and named severity (`"error"`, `"warning"`). |
| `query_logs` | `query`, `apps`, `sources`, `severity`, `severity_max`, `from_time`, `to_time`, `limit`, `cursor`, `include_raw`, `fields` | Searches logs using SQLite FTS5 syntax. Column filters accept `app:` (or `app_name:`), `host:` or `source:` (or `source_alias:`) and `msg:` (or `message:`), for example `host:pve1 AND msg:refused`. Words of three or more characters match as the start of a word; shorter words match only the whole word unless they end in `*`. A search still running after 2 minutes is stopped with an error asking for a narrower time range or terms. Compact by default (omits redundant raw syslog packets, facility and receive time to reduce token usage). `limit` defaults to 50 (max 200). Results are newest first; when the response contains `next_cursor`, pass it back as `cursor` to fetch the next page (`null` on the last page). `total` counts all matching logs up to 1001 (`total_capped` is true at the cap), and `query_fallback_reason` says when a query fell back to plain words. There is no `offset` parameter. Supports field projection (`fields`; names that are not log fields are silently dropped), named severities (`"error"`, `"warning"`, `"info"`), and relative time bounds (`"1h"`, `"24h"`, `"since_midnight"`). |
| `get_log_context` | `log_id`, `lines`, `same_app`, `include_raw`, `fields` | Fetches surrounding chronological log entries (up to 50 lines before and after) around a specific log ID to inspect complete stack traces and request flows. Compact by default. |
| `get_recent_alerts` | `limit` (default 10, max 50) | Retrieves historical incident firing records (newest first), triggering sample log lines, and previous AI root-cause summaries. Text is redacted. Maintenance windows appear as `Maintenance Window` entries with `maintenance_*` start, end, trigger, type, target, and dropped-count fields. |
| `enable_maintenance` | `duration_minutes`, `reason`, `log_handling`, `target_app`, `target_host` | Starts an on-demand maintenance window to silence alert notifications during planned restarts. Returns a tracking `session_id`. `duration_minutes` must be 1 to 1440 (default 30), `log_handling` accepts `silence_alerts` (default) and deprecated `drop_errors` (applied as `silence_alerts`), and `reason`, `target_app` and `target_host` are limited to 255 characters, the same limits as `POST /api/v1/maintenance/enable`; invalid values return a tool error. At most 20 sessions can be active at once. With `target_app`, `target_host` or both, the window covers only its target: the target's logs count towards no alert rule, and other alerts are sent as usual. Without a target it holds back every alert notification. |
| `disable_maintenance` | `session_id` | Deactivates an active maintenance session (or all active sessions if `session_id` is omitted). Returns `terminated_sessions`, `remaining_active_sessions`, `active` and `server_time`, like `POST /api/v1/maintenance/disable`. An unknown or already ended `session_id` is an error. |

## Built-In Resources & Prompts

In addition to tools, LogShed exposes read-only MCP resources and investigation prompts:

### MCP Resources
- `logshed://system/metrics`: Live JSON snapshot of current server telemetry and error distributions.
- `logshed://services`: Real-time directory of active applications and host sources.
- `logshed://alerts/active`: Current maintenance state (`maintenance_active`, `maintenance_until`, `log_handling`) and the 5 most recent incident history entries.

### MCP Prompts
- `investigate_incident` (optional `app_name`, `time_window` default `"1h"`): A structured diagnostic workflow that guides the AI agent through a systematic 5-step triage sequence:
  1. Querying system metrics and error velocity.
  2. Searching error logs with SQLite FTS5.
  3. Fetching surrounding log context for the most critical or recurring errors.
  4. Checking related alert firings.
  5. Reporting the root cause with recommended remediation steps.
- `safe_service_upgrade` (`service_name`, optional `duration_minutes` default 30): A deployment workflow that checks the service's recent logs, starts a `silence_alerts` maintenance window targeted at the service (alerts stay quiet, every log is kept), waits for the upgrade, looks for errors from the service since the window started (`severity_max=3`) and reads their context, checks the newest lines for a clean start, and ends the maintenance window. Any error it finds is reported, and the upgrade is not called healthy.
