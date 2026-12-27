# MCP tools, resources and prompts

What an assistant [connected to LogShed](setup.md) can do. You do not need to know these names to use it: ask in your own words, and the assistant picks the tools. This page helps when you write your own prompts or agents, or want to know what a token allows.

## Tools

| Tool | What it does | Scope |
|---|---|---|
| `query_logs` | Searches logs, newest first. | `logs:read` |
| `count_logs` | Counts matching logs, in total or per severity, app or host. | `logs:read` |
| `get_log_context` | Shows the lines before and after one log. | `logs:read` |
| `list_services` | Lists the hosts and apps in your logs, and which app runs on which host. | `logs:read` |
| `get_recent_alerts` | Lists recent alerts with a sample line and any AI summary, and past maintenance windows. | `alerts:read` |
| `get_system_metrics` | Shows error counts, log rate, disk use, alert state and more. | `system:read` |
| `enable_maintenance` | Starts a [maintenance window](../rules/maintenance-windows.md). | `maintenance:write` |
| `disable_maintenance` | Ends one maintenance window, or all of them. | `maintenance:write` |

Log text, alert samples and AI summaries have passwords and tokens blanked out where LogShed can spot them.

A tool refuses an argument it does not have and lists the ones it accepts.

### Search and count logs

`query_logs` and `count_logs` take the same filters, all optional:

| Argument | Meaning |
|---|---|
| `query` | Words to search for. See below. |
| `apps`, `sources` | Lists of app names, and of host names or IP addresses. |
| `severity` or `severity_max` | This severity or worse: a name such as `"error"`, or a number from 0 (Emergency) to 7 (Debug). `severity_max` takes only a number. |
| `from_time`, `to_time` | A date and time, or a relative time such as `"1h"`, `"24h"` or `"since_midnight"`. |

In `query`, every word must match, and a word of three or more letters also matches longer words that start with it (`time` finds `timeout`). Shorter words match only as whole words, unless they end in `*`. Put a phrase in double quotes. Combine words with `AND`, `OR`, `NOT` and brackets, and search one field with `app:`, `host:` or `msg:`, for example `host:pve1 AND msg:refused`. If LogShed cannot read the query as written, it searches for the plain words and says why in `query_fallback_reason`.

`query_logs` also takes:

- `limit`: logs per page, 50 by default and at most 200.
- `cursor`: for the next page, pass the `next_cursor` from the last answer. It is `null` on the last page.
- `include_raw`: also return the original, unparsed line.
- `fields`: return only these fields.

The answer's `total` stops counting at 1001 (`total_capped` is then true). Use `count_logs` for an exact number. A search that runs longer than 2 minutes is stopped: ask for a shorter time range.

`count_logs` also takes `group_by` (`severity`, `app` or `source`) and `group_limit` (25 groups by default, at most 200). If there are more groups, `truncated` is true, but `total` still counts everything. Logs without an app name are listed as `(no app name)`.

### Look around a log

`get_log_context` needs a `log_id` from a search result. `lines` sets how many lines to show on each side (10 by default, at most 50), and `same_app` leaves out other apps. It takes `include_raw` and `fields` too.

### List hosts and apps

`list_services` takes no arguments. It returns at most 500 hosts and 500 apps, and sets `truncated` if there are more.

### Read alerts and system state

`get_recent_alerts` takes `limit` (10 by default, at most 50).

`get_system_metrics` takes no arguments. It returns:

- the log rate, the queue and the number of dropped logs
- errors in the last hour and 24 hours, and the apps and hosts with the most errors
- new error patterns from the last 24 hours, and sources that are quiet now
- when each configured host last sent a log
- alert and maintenance state, database size, disk use and the newest backup

Some live figures are missing when Claude Desktop connects [through Docker on the same machine](clients.md#claude-desktop-same-machine-docker).

### Start and end maintenance

`enable_maintenance` takes, all optional:

- `duration_minutes`: 1 to 1440, 30 by default.
- `target_host`, `target_app`: hold back alerts for this host or app only. Without either, every alert is held back.
- `reason`: a note shown in LogShed.

Text can be up to 255 characters, and up to 20 windows can run at once. There is also `log_handling`, which you can leave out: its only effect is `silence_alerts`, and the older value `drop_errors` now does the same. The answer has a `session_id`.

`disable_maintenance` takes that `session_id`. **Without one, it ends every window that was started by hand, from a script or by an assistant**, not only its own.

## Resources

Some clients can also attach these read-only summaries to a chat:

| Resource | Contents | Scope |
|---|---|---|
| `logshed://system/metrics` | The same as `get_system_metrics`. | `system:read` |
| `logshed://services` | The same as `list_services`. | `logs:read` |
| `logshed://alerts/active` | Whether maintenance is active, and the 5 newest entries in the alert history. | `alerts:read` |

## Prompts

Prompts are ready-made instructions. Clients that support them usually list them in a menu.

**`investigate_incident`** looks for the cause of recent errors: it checks the system state, searches for errors, reads the lines around the worst ones, checks related alerts, and reports a likely cause with suggested fixes. You can give it an `app_name` and a `time_window` (`1h` by default). A read-only token is enough.

**`safe_service_upgrade`** guides an assistant that upgrades a service for you. It checks the service's logs, holds back that service's alerts, waits for the upgrade, looks for new errors, and ends the maintenance window. Give it the `service_name` and, if you like, `duration_minutes` (30 by default). It needs `maintenance:write`. LogShed does not do the upgrade itself: you, or an assistant with access to your server, must do that part.
