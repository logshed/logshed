# External REST API v1 endpoints

The endpoints that scripts, dashboards and other programs can call with an API token: send logs, search and count them, read alerts and system figures, and start and end maintenance.

Create a token in **Settings > API & MCP Access**, and choose only the [scopes](../../API_SCOPES.md) it needs. Send it in the `Authorization` header:

```bash
curl -H "Authorization: Bearer ls_live_your_token" "http://<YOUR_SERVER_IP>:8080/api/v1/logs?limit=10"
```

- **Limits:** 120 requests a minute for each token, and 6,000 a minute for `POST /api/v1/ingest`. Over the limit, LogShed answers `429` with a `Retry-After` header.
- **Try it in the browser:** sign in to your own LogShed, open `/docs`, select **Authorize** and enter a token. Use the group **External API v1**: the other routes there belong to the web interface and can change in any release. `/docs` also shows the type of every field.

## All endpoints

| Endpoint | What it does | Scope |
| --- | --- | --- |
| [`POST /api/v1/ingest`](#send-logs) | Send logs | `logs:write` |
| [`GET /api/v1/logs`](#search-logs) | Search logs | `logs:read` |
| [`GET /api/v1/logs/count`](#count-logs) | Count logs, in total or by group | `logs:read` |
| [`GET /api/v1/logs/export`](#download-logs) | Download logs as a file | `logs:read` |
| [`GET /api/v1/logs/{id}/context`](#get-the-logs-around-one-log) | Get the logs around one log | `logs:read` |
| [`GET /api/v1/logs/facets`](#list-hosts-and-apps) | List hosts and apps | `logs:read` |
| [`GET /api/v1/alerts/history`](#read-alert-history) | Read alert history | `alerts:read` |
| [`POST /api/v1/maintenance/enable`](#start-maintenance) | Start maintenance | `maintenance:write` |
| [`POST /api/v1/maintenance/disable`](#end-maintenance) | End maintenance | `maintenance:write` |
| [`GET /api/v1/maintenance/status`](#check-maintenance) | Check maintenance | `maintenance:read` |
| [`GET /api/v1/system/metrics`](#read-system-metrics) | Read system metrics | `system:read` |
| [`GET /api/v1/system/version`](#check-the-version) | Check the version | `system:read` |
| [`POST /api/v1/system/prune`](#delete-old-logs) | Delete old logs | `system:write` |
| [`POST /api/v1/system/vacuum`](#compact-the-database) | Compact the database | `system:write` |
| [`GET /api/v1/auth/verify`](#check-a-token) | Check a token | any |

### Status codes

Success is `200`. Any endpoint can answer with these errors; an endpoint's own are listed with it.

| Status | Meaning |
| --- | --- |
| `401` | The token is missing, not valid or expired |
| `403` | The token does not have the scope |
| `422` | A parameter or field has a value that is not accepted. The log and alert endpoints also refuse a parameter they do not know, and list the ones they accept |
| `429` | Too many requests. Wait for the seconds in `Retry-After` |

## Logs

Except when you send logs, `message` and `raw` in every answer have passwords, tokens and other secrets masked.

### Filters

Search, count and download take the same filters, all optional:

| Parameter | Meaning |
| --- | --- |
| `query` | Search text, with the same [search terms](conventions.md#search-terms-and-stopped-searches) as the Console, including `app:`, `host:`, `source:` and `msg:` |
| `source` | Host name or address. Repeat it for more, up to 50 |
| `app_name` | App name. Repeat it for more, up to 50 |
| `severity` | This severity and worse: a name such as `error`, or a number from `0` (emergency) to `7` (debug) |
| `severity_max` | The same, as a number only. `severity` wins when both are sent |
| `from`, `to` | Start and end: an ISO 8601 time, or a relative time (see below) |

A relative time is one of these:

- a number with `s`, `m`, `h`, `d` or `w`, counted back from now: `30s`, `1h`, `7d`
- `today` or `since_midnight`: 00:00 today, in the server's time zone (`TZ`)
- `yesterday`: 00:00 yesterday, in the server's time zone

Search, count and download answer `503` when the database is busy, and `504` when the search takes over 2 minutes. For a `504`, narrow the time range or the search text.

### Send logs

`POST /api/v1/ingest` (scope `logs:write`)

The body is a JSON list of entries, one entry, or one entry per line (NDJSON). The [HTTP ingest guide](../../guides/http-ingest.md) lists the fields, limits and errors, with examples.

```json
{"status": "ok", "accepted": 2, "dropped": 0}
```

`dropped` counts the entries removed by your drop rules or lost because the queue was full.

### Search logs

`GET /api/v1/logs` (scope `logs:read`)

Takes the [filters](#filters) and these parameters. The newest logs come first.

| Parameter | Meaning |
| --- | --- |
| `limit` | Logs on a page: 1 to 1000, default 50 |
| `cursor` | The `next_cursor` of the page before, to get the next page |
| `include_raw` | `true` adds `raw`, the original line. Default `false` |

| Field in the answer | Meaning |
| --- | --- |
| `logs` | The logs on this page |
| `next_cursor` | Send it as `cursor` for the next page. `null` on the last page |
| `total` | How many logs match on all pages, counted up to 1001 |
| `total_capped` | `true` when `total` stopped at that cap. Use [count](#count-logs) for the exact number |
| `limit` | The limit that was used |
| `query_fallback_reason` | Set only when `query` was not valid search syntax and was searched as plain words |

A page with very long logs ends early, at about 8 MB of text. So read on until `next_cursor` is `null`, not until a page has fewer logs than `limit`.

### Count logs

`GET /api/v1/logs/count` (scope `logs:read`)

Takes the [filters](#filters) and these parameters:

| Parameter | Meaning |
| --- | --- |
| `group_by` | `severity`, `app` or `source`. Any other value gives only the total |
| `group_limit` | Most groups to return for `app` and `source`: 1 to 200, default 25 |

| Field in the answer | Meaning |
| --- | --- |
| `total` | The exact number of matching logs |
| `grouped_by` | The grouping that was used |
| `breakdown` | The count for each group |
| `truncated` | `true` when there are more groups than `group_limit` |
| `time_range` | The start and end that were used |
| `query_fallback_reason` | As in [search](#search-logs) |

### Download logs

`GET /api/v1/logs/export` (scope `logs:read`)

Takes the [filters](#filters) and `format`: `ndjson` (the default, one JSON object per line) or `csv`. The file has the newest 100,000 matching logs at most, with every field and `raw`.

- The header `X-LogShed-Export-Rows` says how many logs the file has, and `X-LogShed-Export-Capped` whether more matched.
- A download that fails part way is cut off without a proper end, so your program sees an error and not a short file.

### Get the logs around one log

`GET /api/v1/logs/{id}/context` (scope `logs:read`)

Returns the logs from the same host just before and after the log with this `id`.

| Parameter | Meaning |
| --- | --- |
| `lines` | Logs on each side: 1 to 50, default 10 |
| `same_app` | `true` for only logs from the same app. Default `false` |
| `include_raw` | `true` adds `raw`. Default `false` |

The answer has `target_id`, `target_log`, `before_logs` and `after_logs`. The status is `404` when there is no log with this `id`.

### List hosts and apps

`GET /api/v1/logs/facets` (scope `logs:read`)

Returns the names you can use as `source` and `app_name`. It takes no parameters.

| Field in the answer | Meaning |
| --- | --- |
| `sources`, `apps` | The hosts and the apps |
| `host_to_apps`, `app_to_hosts` | Which apps each host has, and the other way round |
| `truncated`, `limit` | `truncated` is `true` when a list was cut at `limit` (500) entries |
| `self_reported_sources` | Host names that devices gave themselves, with the addresses that sent them |
| `former_docker_aliases` | Old names of Docker hosts that were renamed or deleted |

## Alerts

### Read alert history

`GET /api/v1/alerts/history` (scope `alerts:read`)

Returns a list of alerts, AI digests and past maintenance windows, newest first. Secrets are masked in the sample log and the AI texts.

| Parameter | Meaning |
| --- | --- |
| `rule_id` | Only alerts from this rule |
| `limit` | Items to return: 1 to 100, default 20 |
| `offset` | Items to skip, for the next page |

The main fields of an item:

| Field | Meaning |
| --- | --- |
| `rule_name`, `triggered_at` | Which rule fired, and when |
| `trigger_count` | How many logs set it off, or how many sources went quiet |
| `sample_log` | One of those logs |
| `incident_summary` | The AI summary, if the rule asks for one |
| `event` | For a quiet-source rule: `silence` when sources went quiet, `recovery` when logs arrive again |
| `maintenance_...` | Only for a maintenance window: its start, end, target, and what started and ended it |

## Maintenance

These three endpoints also accept the web interface's session cookie; starting and ending then need the `X-Requested-With` header.

### Start maintenance

`POST /api/v1/maintenance/enable` (scope `maintenance:write`)

```json
{"duration_minutes": 30, "reason": "Updating the NAS", "target_host": "nas"}
```

| Field | Meaning |
| --- | --- |
| `duration_minutes` | Required: 1 to 1440 (one day) |
| `reason` | A note for the history |
| `target_app`, `target_host` | Only this app, this host, or this app on this host. `*` and `?` are wildcards |

- **With a target,** the target's logs set off no alert rule, and all other alerts are sent.
- **Without a target,** every alert notification is held back.

The answer has the `session_id`, which you need to end this session alone, and `until`, when it ends by itself. The status is `409` when 20 sessions are already running. Each text field takes up to 255 characters. The old field `log_handling` is still accepted, but `silence_alerts` is its only effect.

### End maintenance

`POST /api/v1/maintenance/disable` (scope `maintenance:write`)

Send `{"session_id": "..."}` to end one session, or no body to end all that were started on demand. The answer has `terminated_sessions` and `remaining_active_sessions`. The status is `404` when that session does not exist or has ended.

### Check maintenance

`GET /api/v1/maintenance/status` (scope `maintenance:read`)

| Field in the answer | Meaning |
| --- | --- |
| `active` | `true` while any maintenance is running, with or without a target |
| `silences_all_alerts` | `true` while one without a target is running, so no alert notification is sent |
| `until`, `remaining_seconds` | When the last of it ends, and the seconds left |
| `active_sessions_count`, `sessions` | The sessions started on demand, each with its `session_id`, target, reason and end |

## System

### Read system metrics

`GET /api/v1/system/metrics` (scope `system:read`)

One answer with everything a dashboard needs; the Home Assistant integration reads it too. It takes no parameters. Times are UTC. The error figures can be 12 seconds old, and the stored log total 15 seconds.

**LogShed itself**

| Field | Meaning |
| --- | --- |
| `status`, `version` | `ok`, and the installed version |
| `instance_id`, `server_name` | This LogShed's fixed ID, and its name from the settings |
| `loop_lag_ms`, `loop_lag_p95_ms`, `loop_lag_max_ms` | How late LogShed's internal timer runs, in milliseconds: the latest value, and the 95th percentile and highest of the last 60 seconds. High values mean LogShed is overloaded |

**Logs coming in**

| Field | Meaning |
| --- | --- |
| `ingest_rate` | Logs per second, over the last 5 seconds |
| `queue_depth` | Logs waiting to be stored |
| `dropped_logs` | Logs lost because the queue was full, since LogShed started |
| `dropped_by_filter` | Logs removed by your drop rules, since LogShed started |
| `udp_receive_errors` | Syslog packets lost before LogShed could read them. `null` when unknown |

**Errors**

| Field | Meaning |
| --- | --- |
| `error_count_1h`, `error_count_24h` | Logs with severity error or worse in the last hour and the last 24 hours |
| `severity_counts_24h` | The last 24 hours by severity: `emergency`, `alert`, `critical`, `error` and `warning` |
| `top_error_breakdown` | The apps (`top_apps`) and hosts (`top_hosts`) with the most errors in the last 24 hours, each with `name` and `count` |
| `new_error_patterns` | Kinds of error first seen in the last 24 hours: their `count`, and the newest 10 in `patterns`. A token without `logs:read` gets only the count. `null` when not available |

**Alerts and maintenance**

| Field | Meaning |
| --- | --- |
| `alert_state` | `active` is `true` when an alert rule fired in the last 15 minutes, and `recent_firing_count` says how often. `last_triggered_at` and `last_rule_name` give the last one, however old. Digests, maintenance and recovery notices do not count |
| `maintenance` | `active`, `until`, `remaining_seconds` and `active_sessions_count`, as in [Check maintenance](#check-maintenance) |

**Sources**

| Field | Meaning |
| --- | --- |
| `sources` | Each named host (`kind` is `alias`) and Docker host (`docker`) in **Settings > Sources**, with its `name`, `address` and `last_seen`. `last_seen` is `null` when no log has arrived since version 1.4.0 |
| `quiet_sources` | The sources your quiet-source alert rules report as quiet now, with `name`, `kind`, `app`, `last_seen` and the names of the `rules`. `null` when no such rule is on |

**Storage and certificate**

| Field | Meaning |
| --- | --- |
| `total_logs_count` | Logs stored |
| `db_size_bytes`, `db_size_mb` | Size of the database |
| `disk_free_bytes`, `disk_total_bytes`, `disk_used_percent` | The disk the database is on |
| `last_backup` | `created_at` and `size_bytes` of the newest backup. `null` when there is none, or its folder cannot be read |
| `syslog_tls` | The syslog TLS certificate: `not_after` is when it expires, `warn_from` when LogShed starts to warn, and `error` why it last failed to load or start. `null` when TLS is not set up |

### Check the version

`GET /api/v1/system/version` (scope `system:read`)

Returns `current_version`, `latest_version` and `update_available`. LogShed looks for a new release once an hour at most. `latest_version` is `null` when that check failed, or when update checks are off in the settings (`check_enabled` is then `false`).

### Delete old logs

`POST /api/v1/system/prune` (scope `system:write`)

Deletes the logs and alert history that are older than your retention period, then compacts the database. **It starts at once, with no preview or confirmation.** The answer says how much was deleted: `deleted_logs`, `deleted_history`, `deleted_metrics` and `deleted_ai_audit`.

- `409`: this or compaction is already running.
- `429`: also for 5 minutes after a run that succeeded.
- `500`: it failed. LogShed's own log says why.

### Compact the database

`POST /api/v1/system/vacuum` (scope `system:write`)

Gives the space of deleted data back to the disk. The answer has `previous_size_bytes`, `new_size_bytes` and `reclaimed_bytes`. The errors are those of [Delete old logs](#delete-old-logs), and `400` when the disk is too full to do it.

## Tokens

### Check a token

`GET /api/v1/auth/verify` (any valid token)

```json
{"valid": true, "name": "Dashboard", "scopes": ["logs:read"], "expires_at": null}
```

`expires_at` is `null` for a token that does not expire.
