# Changelog

All notable changes to LogShed will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.5.0] - Unreleased

### Upgrade Notes

- **`/redoc` opens Swagger UI.** The ReDoc page is gone: `/redoc` now redirects to `/docs`, which documents the same API and can also send requests. Update any bookmark.
- **Outbound addresses are no longer checked at each connection** (see Security). Notification targets, Docker hosts added in the web UI and AI base URLs are checked when saved, and notification targets again before each send; `DOCKER_HOST` and `DOCKER_ADDITIONAL_HOSTS` are no longer checked at all, as they come from the container's own settings. The start-up log lines about an HTTP proxy and about Apprise's lookup pool are gone with the check.
- **Notifications no longer follow redirects.** A notification target whose server answers with a redirect (for example from `http://` to `https://`) now fails, and its test says delivery was rejected. Point the URL at the final address, or add `redirect=yes` to it (`?redirect=yes`, or `&redirect=yes` after other options) to follow redirects again; LogShed does not check where they lead.
- **AI fallback models and the thinking level are gone.** Each analysis, alert diagnosis and follow-up uses the one model chosen for its provider; if it fails, there is no second try on another model. The upgrade deletes saved fallback models and the thinking level (Settings > Advanced), and a configuration file exported from 1.4 still imports, leaving them out with a note. `LOGSHED_AI_THINKING_LEVEL` and `LOGSHED_AI_THINKING_BUDGET` are ignored, with a warning at start-up: remove them. Google Gemini keeps its key and model. Also gone: the Claude refusal fallback (a request Claude declines now fails instead of being answered by another Claude model), and the temperature of 0.2 LogShed sent to models that are not reasoning models (OpenAI-compatible and local servers now use their own default).
- **The local Docker host's switch, alias and excluded containers are no longer in `/api/settings`.** They are kept with the host, like every other Docker host's, and change in Settings > Sources (`PUT /api/docker/hosts/1`); `GET /api/settings` no longer returns `enable_docker`, `docker_source_alias` and `docker_exclude_containers`, and `POST /api/settings` ignores them. The web UI already worked this way. `DOCKER_SOURCE_ALIAS` and `DOCKER_EXCLUDE_CONTAINERS` are read only when LogShed creates its database, as before; the docs now say so.
- **The legacy MCP SSE transport (`/api/v1/mcp/sse` and `/api/v1/mcp/messages`) is deprecated and will be removed in LogShed 2.0.0.** Existing clients keep working with a one-time warning in the server log. Point MCP clients at Streamable HTTP (`/api/v1/mcp`, or `mcp-proxy --transport=streamablehttp` for Claude Desktop).
- **Static ReDoS pattern checks are gone.** Alert and drop rule regular expressions are no longer rejected for nested-quantifier complexity when saved. Patterns remain bounded by the 1,000-character length limit, syntax check, 50 ms per-match timeout (`USER_REGEX_TIMEOUT_MS`), automatic disable after 20 timeouts in 5 minutes and the preview time cap.
- **Maintenance windows no longer drop error logs (`drop_errors`).** Active sessions and saved schedules using `drop_errors` are upgraded to `silence_alerts`, and error logs during maintenance are now stored as usual while alerts remain silenced. The REST API (`POST /api/v1/maintenance/enable`) and MCP (`enable_maintenance`) keep accepting `log_handling: "drop_errors"` and apply it as `silence_alerts`, so existing scripts, automations and older Home Assistant integration versions keep working. Use drop rules to discard recurring noisy logs.
- **A quiet-source alert rule cannot go back to LogShed 1.4.** A configuration file with one imports into 1.4.x with that rule refused and the rest imported, but 1.4.x's **Import** of an alert rule file turns its type into a threshold rule that would alert on every log from its hosts (every log, when it names none): export alert rules for 1.4.x without quiet-source rules. In 1.5.0 that import refuses a rule of a type it does not know instead.
- **The standalone Purge Now and Compact Database buttons are gone from the Storage page** (along with the web UI's `POST /api/system/vacuum` route). Retention deletes expired day files automatically every night, lowering retention still offers **Save and Delete Now**, day files compact automatically after large partial deletes (see Changed), and `logs.db` compacts once automatically when the logs from before 1.4.0 are all gone (if the disk is too full then, `POST /api/v1/system/vacuum` compacts it later). The external API routes `POST /api/v1/system/prune` and `POST /api/v1/system/vacuum` remain unchanged for scripts and the Home Assistant integration.

### Added
- **Syslog over IPv6.** The syslog listener now takes UDP and TCP over IPv6 as well as IPv4, on the same port, so IPv6-only hosts can send logs (GitHub issue #5). IPv4 senders keep their plain address, so existing aliases and host filters still match. IPv6 needs IPv6 on the container's network (for example Unraid's `br0` with IPv6, or a Compose network with `enable_ipv6: true`); a container with no IPv6 at all logs one warning at start and listens on IPv4 only, as before. Host aliases are now saved in the form IPv6 senders arrive in (compressed and lower case), and the upgrade rewrites saved ones, so an alias typed as `2001:DB8:0::1` matches `2001:db8::1`. **UDP lost** counts IPv6 drops too, and the Sources alias list shortens a long address instead of pushing the row's buttons out of view.
- **Scheduled database backups.** Storage > Database Backups now has an optional **Scheduled backups** setting (off by default): choose **Daily** or **Weekly** (with day of week and server local time) and **Keep last N** (1 to 30, managed by count rather than the 30-day expiry). Scheduled backups save settings, rules and history without stored logs by default (`without_logs`, small and fast), with an opt-in **Include stored logs in scheduled backups** checkbox to archive every day file as well. Each scheduled run respects the shared operation lock and free-space floor, and reports its last run time and any failure in the card; a failed run is not retried, and the next runs at the next scheduled time. Configuration export and import include the backup schedule settings.
- **Retry failed AI analyses from History.** Failed AI alert entries in Rules & History show a red indicator dot beside the **AI Alert** badge and include a **Retry analysis** button (`POST /api/alerts/history/{history_id}/retry-ai`), with an expandable **Model & Provider Settings** picker to retry with a different provider or model without changing global Settings. Retrying rebuilds the rule's matching logs from storage around the trigger time, applies best-effort secret redaction, and replaces the failure details in place (enabling Follow-up Discussion). When fewer logs remain than originally matched (for example after retention), LogShed notes how many were found; if no matching logs remain, the rule was deleted, or AI is disabled in Settings, it refuses clearly.
- **Skip link and `/` shortcut on the Console.** A **Skip to log list** link is now the first focusable element on the Console, pressing `/` outside a form field or dialog focuses the search box, and the Console's keyboard shortcuts (`/`, arrows, Space, Enter, Esc) are listed in the search help popover.
- **Plain-word search fallback notice.** When a search query cannot be parsed as search syntax (such as `NOT error`, unbalanced quotes or brackets, or an incomplete column filter), LogShed now reports why in `query_fallback_reason` (`/api/logs`, `/api/v1/logs`, `/api/v1/logs/count`, and MCP `query_logs` / `count_logs`) and shows `"Searched as plain words: ..."` under the Console search box.
- **Home Assistant (sensors only) API token preset.** Settings > API & MCP Access now offers a **Home Assistant (sensors only)** preset (`system:read`) alongside the full **Home Assistant** preset, so sensors-only tokens no longer need Custom scopes.
- **15 and 30 minute presets for on-demand maintenance.** On-Demand Maintenance now offers **15 Min** and **30 Min** quick presets alongside 1, 4, 8 and 24 hours.
- **Per-host and per-app alert rule thresholds.** Threshold rules now have a **Count matches** setting (**Together**, **Per host**, **Per app**, or **Per host and app**). When grouped, each host or app keeps its own sliding window and cooldown (capped at 256 active buckets and 200,000 counted matches per rule; the cooldowns are kept across restarts; when more than 10 hosts or apps fire at once, the first 10 notify and the rest are recorded in History only, without AI), notifications name which host or app fired, and History records it so **Inspect in Console** filters to that source even without AI enrichment.
- **Alert rules that only record to History.** An alert rule's **Target Channel** now ends with **None (History only)**: the rule's firings are recorded in Incident History as usual, with their AI analysis when the rule has it, but no notification is sent. Useful for events you want on record without a message each time. The rules list shows these rules as **History only**, the Presets dialog offers the same choice once a notification target exists, and **Test** says a matching History-only rule sends nothing. Existing rules keep notifying. The API takes it as `notify: false` on the alert rule (`/api/alerts/rules` and preset install), and rule exports and configuration exports carry it; files from earlier versions import as notifying.
- **Alerts when a source goes quiet.** A new alert rule type, **Quiet Source**, tells you when a host alias, Docker host, address or app has sent no logs for a window you choose (5 minutes to 7 days): a router whose log forwarding broke, a NAS that is down, a Docker host that lost its connection. Sources going quiet together share one notification, each quiet spell is reported once, and an optional second notice says when logs arrive again; both are recorded in Incident History. After LogShed starts, and after a maintenance window covering a source, each source gets one full window first, and sources already quiet when you create the rule are watched from their next log, so a device retired long ago sends nothing. While LogShed itself cannot see logs arrive (storing paused or failing, its queue backed up, its clock jumped) nothing counts as quiet. The preset **A source has sent nothing for 30 minutes** watches every source, and **List sources** in the form shows what a rule watches and when each source last sent a log. `GET /api/v1/system/metrics` and MCP `get_system_metrics` report the sources quiet now (`quiet_sources`). See `docs/RULES_GUIDE.md`, Quiet Sources.

### Changed
- **LogShed's own tooltips, and less text on every page.** Tooltips now look like the rest of LogShed and appear at once, when you point at something or reach it with Tab, and close with Esc; on a phone, a tap opens those on things that are not buttons (a tap on a button still just presses it). The navbar's health figures can now be reached with Tab. Pages open on their controls: how a card or a setting works has moved behind a **?** beside its title or label (point at it, tap it or press Enter on it), and page subtitles, notes and empty-page messages are shorter. The Rules & History tabs head their lists **Alert Rules** and **Drop Rules** (were Configured Alert Rules and Ingestion Drop Rules). Cut-off names and messages in lists still show their full text on hover, as before.
- **AI instructions and fallback note explain which headings make the three diagnosis cards.** Settings > Application (the help of AI System Instructions) and the AI dialog's Full LLM Prompt view now note that `## Summary`, `## Root Cause` and `## Actionable Remediation` split an answer into three cards, and an answer without those headings now explains why it is shown as one block and how to get the three cards back.
- **Faster first load on the Console.** The Console's volume chart (with Recharts), log detail drawer, and download dialog now load only when opened, cutting the initial JavaScript bundle nearly in half (from ~271 kB to ~144 kB gzip).
- **History is now the last sub-tab in Rules & History.** The Rules & History sub-tabs now read **Alert Rules**, **Drop Rules**, **Maintenance**, **History** so History sits after everything that writes to it. The `/rules/maintenance` and `/rules/history` URLs are unchanged.
- **Seconds in the Console's custom From and To fields.** The Console's custom time inputs now show and accept seconds (`step="1"`), so clicking a sub-minute volume histogram bar shows the exact start and end times and editing either field keeps seconds. Maintenance windows and delete-by-range inputs keep minute precision.
- **Clearer severity labels in the Console.** The Console's severity picker button and active filter pills now use plain wording (**Error or worse**, **Warn or worse**, **Emerg only**, **Debug (all)**) instead of `Error+ (0-3)`, while the open dropdown lists the full wording (**Error (3) and more severe**).
- **Alert rule form clarifies Threshold Count and warns when no notification target exists.** Threshold Count now states that the rule fires when that many or more logs match within the window, and Target Channel warns with a link to Settings > Notifications when no notification target is configured or enabled.
- **Settings > Sources counts a log lost to a full ingest queue as heard**, as it already did for a log a drop rule discards: the source sent it, so its Last seen moves.
- **Deleting some of a day's logs gives the disk space back.** Once deletes from the Storage page or the Console have left at least a quarter of a day file empty, LogShed compacts that file in the background just after the delete, checking free disk space first, and the Storage page shows its new size. Today's and yesterday's files, which may still receive logs, are compacted by the nightly cleanup once they are older; a file with less empty space keeps it until the file expires.
- **The AI analysis appears as the model writes it.** Run AI Analysis used to show only "Querying" and a timer until the whole answer was back. The Summary, Root Cause Analysis and Actionable Remediation cards now fill in as the text arrives, formatted as it comes, as follow-up replies already did; the token counts and follow-ups appear when it is done. Alert diagnoses and `POST /api/ai/diagnose` are unchanged.
- **AI runs on two clients**: Google Gemini, OpenAI, OpenRouter and OpenAI-compatible servers go through one OpenAI-style client (Gemini at its OpenAI-compatible address), Anthropic Claude through its own. Every OpenAI-style request asks the model for a low reasoning effort (sent again without it to a model that does not take one), so models that think at length by default stay quick; nothing else is set per model, and Claude runs at its defaults. Settings > Application has one model field per provider, typed or chosen after **Look Up Models**; the list is no longer refreshed in the background and no longer shows OpenRouter prices or context sizes. The container image no longer includes the Google Gen AI SDK.
- **The sign-in page says what LogShed is for**: "All your homelab logs. One container.", as on logshed.dev, instead of "Single-Process Log Aggregator & Ops Console".
- **Apprise 2.3**: More notification services, among them WhatsApp through AWS End User Messaging, Azure Communication Services email (`acs://`) and Instagram direct messages.
- **A notification to several targets goes to all of them at once**, instead of one after another, so a slow or unreachable target no longer delays the others.
- **Regular expressions are no longer refused for complexity when saving a rule.** The pattern length limit (1,000 characters) and syntax check stay, and slow patterns remain bounded by the 50 ms per-match timeout (`USER_REGEX_TIMEOUT_MS`), the 20-timeouts-in-5-minutes automatic disable and the preview time cap.
- **MCP settings and guide now use Streamable HTTP (`/api/v1/mcp`).** Settings > API & MCP Access and `docs/MCP_GUIDE.md` show `/api/v1/mcp` and Streamable HTTP client snippets (`--transport=streamablehttp` for `mcp-proxy`). The legacy SSE transport (`/api/v1/mcp/sse`, `/api/v1/mcp/messages`) is hidden from `/docs`, logs a one-time deprecation warning when used, and will be removed in 2.0.0.
- **Maintenance windows silence alerts only.** The Mode picker and "Silence alerts and drop error logs" option are removed from on-demand maintenance and schedules, and maintenance history no longer shows a dropped-log count. API and MCP requests that send `log_handling: "drop_errors"` still succeed and are applied as `silence_alerts`.
- **The Storage page's trend chart is titled Storage & Volume Trend** (was 30-Day Storage & Volume Trend, which a newer install does not yet have). Its help says the hourly snapshots are kept 30 days whatever the log retention, so with retention under 30 days the line levels off once old days are deleted.
- **Top Sources says its window is in whole hours**: "20,000 logs since 5 Dec 20:00 (whole hours)". The count runs from the start of the hour 23 hours ago up to now, so it starts between 23 and 24 hours before now; the help gives the time it was last updated.
- **The Console chart's caption says whether filters narrow the count**: "Logs: n" with no search, severity, host or app filter, and "Matching logs: n" with any of them (was "Log volume, all logs kept", which did not change with a filter). The axis shows the time range.

### Fixed
- **Search help and clear buttons span the full height of the search box.** Hovering or clicking above or below the `?` and `X` icons inside the Console search box now highlights and triggers them instead of focusing the input.
- **Console desktop column headings line up with the checkbox and Reset widths button.** The uppercase monospace headings (`TIMESTAMP`, `SEV`, `HOST / IP`, `APP / CONTAINER`, `MESSAGE`, `ACTIONS`) now trim their descender box (`text-trim`) so their capitals align with the Select All checkbox and Reset widths button at 100%, 125% and 150% zoom.
- **A slow catch-up from an earlier pause no longer reopens the live stream in a hidden tab.** If a tab hid again and paused before a slow catch-up request finished, that late response no longer resumes the stream until the tab becomes visible.
- **Quick Filters have room on phones.** On a phone with a filter set, the Quick Filters chips shared a line with Filters, the match count, Reset and the stream controls, and shrank to a faded sliver that looked disabled. The count and Reset now go on a row of their own while filters are set, with a pill for each active filter that removes just that one, so the chips keep their room and stay where they are.
- **Phone log rows no longer split words.** The message in a phone row broke anywhere, so `203.0.113.77` could show as `203.0.1` and `13.77` on two lines. It now breaks at spaces and splits only a word longer than the line.
- **The "New: Log volume chart" notice no longer covers the first log on a phone.** It floated over the top of the log list, so tapping the first log hit the notice until it was closed. On phones it is now a slim band above the list.
- **Missed logs no longer show twice after going back to the Console.** Returning to a Console page from the browser's back-forward cache, scrolled back after its stream had paused in the background, could fetch the missed logs twice and list and count them twice in the "new logs at top" banner. They are now fetched once.
- **Form dialogs ask before throwing away what you typed.** Add or Edit Maintenance Schedule, Host Alias, Docker Host and Notification Target, and Generate or Edit API Token, closed on Escape, the close button or Cancel and lost the form. Like the alert and drop rule dialogs, they now ask first (Keep Editing or Discard Changes) when something was changed.
- **Enter ticks the only match in host and app pickers.** In the multi-choice lists (rule Hosts and Apps, the Console filters, Delete Logs), typing until one entry is left, such as `filterl` for `filterlog`, and pressing Enter did nothing, or added the typed text as a new pattern. Enter now ticks that entry (shaded to show it), clears the search and keeps the list open. Typed text is still added when it matches no entry or several. A capped Console list's note now says "Type a name, then choose Add to add others".
- **Docker container logs strip their own leading timestamp and Python logger headers, and rule builders start from the full stored message.** Docker container logs now strip a container's own leading timestamp (such as `[2026-12-02 13:15:54 UTC]`) and Python/Bazarr logger headers (setting severity from the level word) when stored, keeping the full line in Raw Container Output as syslog already does. Create Alert Rule's From log box and Create Drop Rule's Sample Log Message start from the whole stored message (including leading level words like `ERROR:` or `[warn]`, so rules match what is stored; the drop rule's pattern still leaves out a leading level or time so it keeps matching later lines). The log drawer's Message Payload stays cleaned to match the Console rows (including cleaning the prefix of logs that end with a JSON metadata object, up to 160 characters), with the unparsed record directly underneath in Raw.
- **Settings stay in force when the database is briefly unreadable.** If LogShed could not read its settings (a locked or failing disk), it used the environment and defaults for the next 10 seconds, so trusted proxies, secure cookies, MCP and the Docker options could switch off with no log line. It now keeps the last settings it read and logs a warning.
- **The Console's live logs follow the search as a reload does.** A search for an address showed new live logs from a host with a name, which vanished on reload because search finds a host by its name; it no longer does. A query that search reads as plain words (`error OR` while it is typed, `NOT error`, an unbalanced quote) filtered live logs as if the operator were not there; it now needs every word, as search does, and a search of only punctuation such as `-` no longer shows every live log.
- **API docs**: `/docs` no longer lists a "Serve Spa" `GET /{full_path}` operation; it is the route that serves the web interface, not part of the API.
- **Nostr notification URLs can now be saved.** Saving a `nostr://` notification target failed because its secret key was looked up as a host name (and echoed in the error message). Nostr validation now checks only its relay hosts, and unresolvable non-network hosts are no longer echoed in error text.
- **The Console's Select All and Deselect All buttons are as tall as Auto-Scroll beside them** (26 px, were 30 px).
- **Hovering a bar in the Console's volume chart no longer draws a white box round its column.** The column is shaded as before, without the border Recharts added by default.

### Security
- **Updated dependencies**, including Apprise 2.3 with its fix for GHSA-rmjg-h4cf-m74j.
- **Outbound addresses are checked when they are saved, not at each connection.** Notification targets, Docker hosts and AI base URLs are still refused when they are, or resolve to, a cloud metadata, link-local or (for notifications) loopback address, and notification targets are checked again before each send. LogShed no longer checks the address each connection reaches, so a host name whose DNS answer changes after the check (DNS rebinding) is not caught. Only a signed-in administrator can set these addresses, and that session already reaches every log and secret LogShed holds, while the check wrapped the process's resolver, HTTP clients and redirect handling and refused some proxied setups. An AI base URL given as a host name is now checked when saved, as Docker hosts and notification targets already were, and so is one typed for a model list refresh; an email URL's `smtp=` server and a Nostr URL's `relay=` hosts are checked with the rest of the URL. Destinations a remote server picks when LogShed connects (an AI provider's redirect, a Matrix server's delegation) are not checked.

## [1.4.1] - 2026-11-30

### Changed

- **Reverse proxy docs: iPhone refreshes that hang after a lock.** The reverse proxy notes in [Configuration](docs/CONFIGURATION.md) say to turn off HTTP/3 for LogShed's host and send `Alt-Svc: clear` if reloading LogShed on an iPhone hangs after it has been locked.

### Fixed

- **Syslog from senders that put a space between date and time.** An RFC 5424 line such as `<14>1 2026-11-29 14:07:38 omada-controller Omada ...` (as an Omada controller sends) no longer gets the time of day as its host, a timestamp of midnight and the host as its app. Logs already stored keep the fields they were given.
- **Phones asked to sign in again after waking.** When a phone wakes and reloads LogShed, its first requests can fail for a few seconds without reaching the server. LogShed showed the sign-in form at the first failure although the session was still valid; it now keeps showing "Loading LogShed..." and asks again for about 15 seconds, at once when the page comes back to the front or the phone back online.
- **A Console live stream that died without an error now reconnects.** An iPhone that locked while connected over HTTP/3 could keep the stream looking open after unlocking, with no new logs and no "disconnected" note. The server's 15-second ping is now an event the page sees, and after 40 seconds with nothing at all the Console fetches the logs it missed and connects again.
- **The Console's live stream resumes after unlocking an iPhone.** When a phone had been locked for a while, the Console could show no new logs after unlocking until the page was refreshed: the stream had been paused as the page came back and was never resumed, so the 40-second check above never ran.

## [1.4.0] - 2026-11-30

### Upgrade Notes

Read these before updating from 1.3.x. The first start backs up the database without the stored logs, upgrades it (schema 4) and from then on stores logs in one file per day.

- **Copy `/data` yourself if you may go back to 1.3.x.** The backup LogShed makes before this upgrade holds your settings, rules, alert history, tokens and saved views, but no logs. Changing the image back is not enough (1.3.x cannot run the upgraded database or read the re-encrypted secrets): going back means restoring that backup, which starts with no logs, or your own copy of `/data` made before updating. See "Going back to an older version" in [Configuration](docs/CONFIGURATION.md).
- **`PUID` or `PGID` of `0` stops LogShed.** It prints an error naming the variable and exits (a restart policy repeats it), where 1.3.x only warned. Set both to a non-root user before updating, for example 1000 or the owner of `/data`; the first start hands the files in `/data` to that user. A Docker socket owned by group `0` can still be read.
- **Logs are stored in one file per day.** New logs go to `logs-YYYY-MM-DD-UTC.db` files beside `logs.db`, which keeps your settings, history and the logs from before the upgrade until retention removes them. A backup script must copy every file in `/data`, and tools that read `logs.db` directly (`sqlite3`, Datasette, Grafana) no longer see new logs. The upgrade copies no logs, but its backup must leave 10% of the disk free (2 to 20 GiB), or LogShed waits in recovery mode.
- **Retention deletes whole days.** A day (UTC) of logs is deleted once all of it is older than your retention, so a log can stay up to a day longer, and a log counts by the day it arrived, not the time a device wrote in it. The cleanup runs at start-up and a few minutes after each midnight UTC.
- **Everyone signs in again once.** Session cookies and stored secrets now use separate keys derived from your `.secret_key` or `LOGSHED_SECRET_KEY`, which you keep as before.
- **A proxy on loopback must be listed in `TRUSTED_PROXIES`.** A reverse proxy or tunnel sharing the container's network (a sidecar, or one on the host with `network_mode: host`) needs `TRUSTED_PROXIES=127.0.0.1,::1` (read `TRUSTED_PROXIES` in Configuration first), or LogShed sees every client as `127.0.0.1` and ignores its `X-Forwarded-Proto` (set `COOKIE_SECURE=true` instead). Source installs add `--no-proxy-headers` to the `uvicorn` command, as the image does.
- **HTTP ingest through a trusted proxy records the sender's address**, not the proxy's (a proxy listed in `TRUSTED_PROXIES` or trusted by `TRUST_DOCKER_PROXIES`). Move aliases, rules, maintenance targets and saved views set on the proxy's address for these logs, or send `source_ip`.
- **A maintenance window with a host or app covers only that target**, and other alerts are sent as usual. If an automation relies on a targeted window to silence everything, remove its target.
- **No logs are received during the upgrade.** Syslog senders see refused connections (TCP) or lose messages (UDP); a large database takes a few minutes. The web interface shows the progress, and `/api/health` answers `200` with `"status": "upgrading"` (or `"migration_failed"`), so an uptime monitor must read `status` to see it.
- **Logs stored before 1.4.0 keep their host names**, so container and syslog logs from one machine stay mixed there until retention removes them.
- **Source installs** need Python 3.14. The Docker image already has it.
- **Browsers**: Chrome or Edge 111, Safari 16.4 or Firefox 128 or later. Safari on iOS 15 may not work.

### Added
- **Log volume chart**: The Console can chart the logs the search selects over time, by severity. Click a bar to zoom in, and Zoom out or the browser's Back button to return.
- **Download logs**: Save the current search or the ticked rows as CSV or NDJSON (up to 100,000 logs, each severity also by name), optionally with secrets masked. Scripts can use `GET /api/v1/logs/export`, which always masks them.
- **JSON logs as a tree** in the log drawer, with a copy button on each value.
- **Resizable Console columns**: Drag the edge of the Timestamp, Host or App heading.
- **Last seen per source**: Settings > Sources shows when each host alias and Docker host last sent a log, and lists devices without an alias by the name they report, with a Make it the alias button.
- **Top sources**: The Storage page shows the five hosts and apps that sent the most logs in the last 24 hours, with links to their logs and to a drop rule.
- **Alert rules for some hosts**: A Host Filter by name, address or pattern.
- **Regex or plain text for alert rules**: New rules match plain text unless you tick Match as a regular expression; existing rules keep matching as before.
- **Check a rule against the last 24 hours**: Alert and drop rule dialogs count the recent logs a rule would have matched, and show the newest five.
- **Use selection as pattern**: Select part of a log message to make it a rule's pattern.
- **Reset all counters** for alert and drop rules, and Reset counter to 0 on an alert rule.
- **Severity filter in Targeted Log Deletion**, to delete a host's Info or Debug logs and keep its errors.
- **Maintenance options in the web interface**: Windows and schedules can drop error logs and be limited to a host or app.
- **Database backups**: LogShed backs up the database before every upgrade that changes it (turn this off on the Storage page or with `AUTO_BACKUP_ON_MIGRATION=false`). The Storage page lists, downloads, deletes and makes backups, and `python -m app.cli backup` makes one. Backups are kept 30 days.
- **Restore command**: `python -m app.cli restore <archive>`, run while LogShed is stopped, checks a backup and puts it in place, keeping the replaced files.
- **Upgrade progress and recovery mode**: The web interface shows the upgrade's progress. If the backup or upgrade fails, LogShed notifies you and waits, receiving no logs and not retrying on a restart, until you choose to retry, upgrade without a backup or go back; `reset-admin` works meanwhile.
- **Log Files on the Storage page**: How many days are kept, their size and when the oldest is deleted; open it for each day's file, with its size and when retention deletes it.
- **Export and import the whole configuration**: Settings > Advanced writes every saved setting, rule and list to a JSON file (secrets only if you choose, under a password) and imports the sections you tick.
- **OpenRouter as an AI provider**, with prices and context sizes; every provider's model list can be searched.
- **Metrics API**: `/api/v1/system/metrics` and MCP give when each source last sent a log and the newest backup, for Home Assistant integration 1.1.0.

### Changed
- **Smaller, faster log storage**: Logs take a little over half the disk space they did, and searches and counts over many days are much faster. Retention deletes a day's file, so the space comes back at once without Compact Database. The database size shown everywhere includes the day files.
- **Keeps up during a log flood**: Pages, searches and the API stay responsive, and a Console that skips live updates says so (every log is still stored).
- **The MCP switch waits for Save Changes**: On Settings > API & MCP Access, the MCP switch now waits for Save Changes like the other switches, instead of saving when clicked.
- **Log drawer actions open on top of it**, so the drawer stays on the same log.
- **One look for each control**: Buttons, fields, checkboxes and cards look the same on every screen, and hover highlights appear only with a mouse.
- **MCP**: Clients on the 2026-07-28 protocol revision can connect. A tool failing inside LogShed returns only its name; the details go to LogShed's log.
- **Apprise 2.2**: More notification services.
- **Gemini on the stable API**: If your saved model fails over, pick another under AI Provider.
- **Deletes read filters as searches do**: An unreadable `from` or `to` returns `422` (was `400`), and a blank one is ignored.

### Fixed
- **Slow refresh behind a reverse proxy**: An idle Console tab no longer stalls the next page refresh behind an HTTP/2 proxy such as Nginx Proxy Manager.
- **Settings saves only what you changed**, so it no longer sets back a value changed elsewhere.
- **Container and syslog logs from one machine stay apart** in filters, host lists and deletes, including container logs of a deleted or renamed Docker host.
- **Compact no longer fills the container's disk**: Its temporary copy goes to `/data/.tmp` instead of `docker.img` on Unraid, and it refuses when there is not enough space.
- **AI analysis with older Claude models** works again with Thinking off, and unknown AI providers are refused when saved through the API.
- **AI prompts give dates and local times**: The log lines an alert rule sends to the AI give each date and time in UTC and in the server's time zone (`TZ`), as Analyze with AI does, instead of the UTC time alone that the instructions said would come with a local one, and the lines of both now always carry the date. `TZ` defaults to `UTC`: set it to your own zone to get local times.
- **AI alert analyses use your AI System Instructions**: An alert rule sent the built-in instructions even when Settings held your own, while its Incident History showed yours as sent. It now sends the ones saved in Settings.
- **The MCP prompt `safe_service_upgrade` keeps the upgrade's errors**: It started maintenance with `drop_errors`, so errors from a failed upgrade were never stored and its check for them always passed. It now silences alerts only, looks for errors from the service since maintenance started, and reports them instead of calling the upgrade healthy.
- **Working directories are no longer masked as passwords**: Secret masking (the REST API, MCP, AI prompts and masked downloads) took a `PWD=/home/...` working directory, as sudo logs it, for a password. A bare `PWD` whose value starts with `/` or `~` is now left alone; `MYSQL_PWD=` and other prefixed keys are still masked.
- **Search with brackets**: A bracketed group beside a word or filter, such as `(error OR timeout) host:pve-node2`, found nothing. It now runs as if joined by AND, also beside words such as `user=root`, in the Console, the live stream, the API and MCP, and the search help shows it.
- **A rare crash** when LogShed stopped, or paused for a Compact, while writing logs.
- **No log storm in a UDP flood**: Dropped datagrams log one line every 10 seconds, not one each.
- **Interface**: Explain with AI in the log drawer no longer ticks rows, the alert rule dialog opens with the cursor in Rule Name as the drop rule dialog does, Custom in the Generate API Token dialog no longer starts with every scope ticked when you arrow to it past Full Access, the alert and Console severity lists end in `Emergency (0) only` and `Debug (7): every level` instead of "and more severe", and the drop rule list starts at `Debug (7) only`, pressing Shift after ticking a row or clicking a button, tab or the logo no longer outlines it in Chrome, a Shift-click on a ticked row unticks the range back to the last row clicked, the paused Console on an iPhone no longer jumps when a finger stops a scroll and then moves (on touch screens new logs now wait in the new logs banner until you return to the top), notification targets are stacked on a phone and fit their card on a computer instead of scrolling sideways, drop and alert rule cards show their badges on a row below the name and wrap long names, as maintenance schedule names and session reasons now do, long names and links in AI answers wrap on a phone instead of running off the screen and links in them are underlined, underscores in names and paths in AI answers no longer turn part of them italic, the log drawer's times no longer wrap in the middle of a number, chart dates read day first (`17 Nov`, not `11/17`), the Storage trend chart uses the server's time zone, drop rule errors stay until closed, an iPhone no longer zooms into text boxes, the update badge fits a phone and opens the new release's notes, and fonts, contrast, alignment, hover highlights, badge borders and the +1h button's voice control name are as intended.

### Security
- **A device can no longer pose as another host**: A name a syslog sender reports for itself is marked self-reported, and never shown when an alias, Docker host or LogShed uses it.
- **Loopback proxies trusted only when listed**, so a client behind a sidecar or tunnel cannot change its address to get past the login limit.
- **Separate keys, and a slow derivation for passphrases**: Cookies and stored secrets use separate keys, and a `LOGSHED_SECRET_KEY` passphrase goes through scrypt instead of one SHA-256.
- **Signing out signs out everywhere**: Signing out, a password change, `reset-admin` and `restore` end every session, and open live streams close.

## [1.3.1] - 2026-11-12

### Upgrade Notes

No database change, so going back to 1.3.0 only needs the older image.

- **Drop rules with a comma.** A comma in a drop rule's host or app now separates two names. Check any rule whose host or app holds a comma (only a syslog tag or host alias can). After going back to 1.3.0, a rule with several hosts or apps matches nothing until you edit it.
- **Short search words match whole words.** In history search, the REST API and MCP, a word of one or two letters now matches only that word: `io` no longer finds "ioctl". End it with `*` (`io*`) to match longer words as before.
- **Three unused web routes are gone** (`GET /api/alerts/rules/{rule_id}` and two hidden aliases). The web interface never used them; scripts should use the REST API (`/api/v1`).
- **Source installs** need Node.js 24 to build the web interface. The Docker image already has it.

### Added
- **More presets**: 15 new alert presets (failing disks, failed backups, UPS on battery, certificate renewals, crashes, overheating and more) and 9 new drop presets for common homelab noise, with a Category filter. See the [Rules Guide](docs/RULES_GUIDE.md).
- **Drop rules for several hosts or apps**: One drop rule can name several hosts and apps, picked from lists or typed as patterns.
- **Sponsor links**: Settings > About and the README link to GitHub Sponsors and Buy Me a Coffee.

### Changed
- **Faster searches on large databases**: A search looks through the newest logs first. At 50 million logs, `nginx 499` takes about 1 s instead of 18 s, with the same results. A search you abandon while typing stops on the server too, and any search stops after 2 minutes with a hint to narrow it.
- **Faster everywhere else**: The web interface loads quicker (compressed files, and less to download on the first visit), and the Host and App filter lists, Delete All, the metrics behind the Home Assistant integration, redaction, and Docker and syslog intake all do less work.
- **Keyboard use**: In the Console, the arrow keys move through log rows, Enter opens one and Space ticks it; the outline on that row shows only while you use the keyboard. Dialogs keep focus inside, and Esc closes only the one on top.
- **LogShed's own dropdowns**: Every dropdown now looks and works the same in every browser.
- **Notification links**: With `APP_URL` set, the link in an alert notification opens that incident instead of the Incident History list.
- **Clearer `docker logs`**: LogShed's own start-up and status messages show with a time and level.
- **The LogShed name**: The navbar and the sign-in page write it as logshed.dev does, in one bold word next to the logo.
- **Navbar figures explained**: The Rate tooltip says what event loop lag is and what a healthy figure looks like, and the [Forwarding Logs Guide](docs/SENDING_LOGS.md#reading-the-navbar-health-figures) explains Rate, Queue, Lost, UDP lost, loop lag and the amber dot.

### Fixed
- **No lost logs under load**: Busy TCP syslog senders are slowed down instead of losing lines (in a test, 50 connections lost 425,632 of 705,138 lines before, and none now), and logs arriving during a large delete or prune are no longer lost.
- **Encryption key kept**: If `/data/.secret_key` cannot be read, LogShed stops with an error naming it, instead of writing a new key and losing every stored secret.
- **Newer databases refused**: LogShed no longer starts on a database a newer version has upgraded, where it could fail in odd places. See "Going back to an older version" in [Configuration](docs/CONFIGURATION.md).
- **Docker logs**: A container started while LogShed was reconnecting keeps its first lines, and a garbled stream logs one warning instead of one per byte.
- **Severity words**: Messages starting with Error, Warning or Notice no longer lose their first word.
- **Claude refusals**: When a Claude model declines an analysis, a fallback model answers instead.
- **Targeted Log Deletion** reads its custom range in the server time zone, like the rest of LogShed.
- **Maintenance schedules** with an invalid start time are refused instead of breaking the maintenance status everywhere.
- **Logo outline**: Clicking the LogShed logo in the navbar no longer leaves a blue outline around it; the outline shows only when you reach it with the keyboard.
- **Console**: Host aliases show on the first page, the arrow keys pause auto-scroll, a custom time range no longer pushes the list down, swiping on a phone no longer reloads the page, the paused list no longer jumps on a phone while you scroll as new logs arrive, the Paused button and the new logs banner reach the top while logs keep arriving, rows on a phone have a visible line between them, the log details on a phone show the message without scrolling, the search box's help and clear icons line up with its search icon, a log's details stay open under the AI dialog opened from them, focus outlines and the sky blue accents look as intended, a ticked row stays highlighted (brighter) under the mouse, the row under the mouse is easier to see, with a lighter background and a grey left edge, and resting the mouse on a message no longer shows a tooltip that repeats it (click the row for the full message).
- **Screen readers**: With AI on, each Console row reads as one item, and the filter buttons say how many filters are active.
- **AI answers** with very deeply nested lists display instead of failing.

### Security
- **More secrets redacted**: Quoted passwords holding an escaped quote, `Authorization: Token` and `ApiKey` headers, Telegram bot tokens, and the top message of Log Storm alerts.
- **AI prompts**: A log line holding three backticks can no longer break out of the logs in an alert's AI prompt.
- **MCP**: Streams close as soon as their token is revoked, and request bodies over 1 MiB are refused.
- **Alerts**: A crafted log line can no longer stall LogShed for minutes when it fires an alert (finding the IP address in it was slow).
- **Limits**: Rule imports apply the same limits as the editor (at most 500 rules per file), and a delete by log IDs takes at most 20,000.

## [1.3.0] - 2026-11-09

### Upgrade Notes

Read these before updating from 1.2.x. The first start migrates the database to schema version 3, so back up `/data` first if you may want to return to 1.2.x.

- **Alert history now follows retention, from the first start.** Alert firings, daily digests and AI analyses older than the retention period (14 days unless you changed it) are deleted when LogShed starts, then daily. To keep more, raise retention on the Storage page before updating.
- **The built-in API docs need a login.** The `/docs`, `/redoc` and `/openapi.json` pages, which were public in 1.2.x, now need the web login (or an API token for `/openapi.json`). `ENABLE_API_DOCS=false` turns them off.
- **Alert rule patterns with a backslash are now regular expressions.** Patterns such as `\bKilled` or `error \d+` start matching. To match a literal backslash, write `\\`. See the [Rules Guide](docs/RULES_GUIDE.md).
- **Slow or risky rule patterns.** A rule whose pattern keeps timing out is switched off automatically and an error is logged, and saving or importing a rule refuses patterns prone to catastrophic backtracking.
- **New default AI models and a thinking level.** The defaults are `claude-sonnet-5-5` and `gpt-6.1-sol` (a stored `gpt-4o`, which OpenAI shuts down on 2027-01-14, is removed once). Other models you chose are kept. The thinking token budget is now a Thinking Level (Off, Low, Medium, High), converted from your saved budget.
- **UDP receive buffer.** LogShed asks for an 8 MiB UDP buffer. On a default Linux host it gets less and logs a warning at each start: run `sysctl -w net.core.rmem_max=8388608` on the host, or see [UDP or TCP syslog](docs/SENDING_LOGS.md#udp-or-tcp-syslog).
- **File permissions.** New files in `/data` are no longer readable by other users on the host. Backups that run as root are not affected; see [Backing Up `/data`](docs/CONFIGURATION.md#backing-up-data) for other backup users.
- **`PUID` or `PGID` set to `0`** still works but logs a warning; a later release will refuse to start. Set them to a non-root user (for example 1000).
- **Stricter browser security.** `CORS_ORIGINS=*` is ignored (list each origin), and a Content-Security-Policy blocks scripts that a reverse proxy injects into LogShed pages.
- **"Systemd Session Chatter" drop preset.** The fixed preset does not update rules installed from the old one, which never matched; reinstall it or edit the rule.
- **Source installs** must run `pip install -r backend/requirements.txt` again (new `regex` and `mcp` packages). The Docker image already has them.

### Added
- **REST API and API tokens**: A versioned API (`/api/v1`) for scripts and tools such as Home Assistant: query and count logs, read alerts and system status, run maintenance and storage tasks. Tokens with scopes are managed in Settings > API & MCP Access; see the [API Token Scopes Guide](docs/API_SCOPES.md).
- **MCP server for AI assistants**: Claude Desktop, Cursor and other MCP clients can search your logs, check alerts and start maintenance windows. Off by default; see the [MCP Guide](docs/MCP_GUIDE.md).
- **HTTP log ingest**: Send logs from scripts, Vector or Fluent Bit with `POST /api/v1/ingest`. See [HTTP Ingest](docs/SENDING_LOGS.md#http-ingest-api).
- **Several Docker hosts**: Collect container logs from remote Docker daemons (TCP, socket proxy or TLS) as well as the local one, managed with the new Settings > Sources page alongside syslog host aliases.
- **Better maintenance windows**: Run several windows at once, start them from the web UI, API or MCP, extend one by an hour, and optionally drop incoming error logs instead of only silencing alerts. Each window is recorded in Incident History.
- **AI follow-up questions**: Ask follow-up questions about an AI diagnosis, from the analysis window or Incident History.
- **Rule order**: Drag drop rules and alert rules into the order they are checked.
- **From alerts to logs and back**: "Inspect in Console" opens the logs around an alert with the triggering log highlighted, and "Create Alert Rule" starts a rule from any log.
- **Quicker filtering**: A "Today" time preset, relative times and severity names in links and the API, `app:`, `host:` and `msg:` in history search, a search syntax help button, and pinned saved views on the Quick Filters bar. Saved views can be renamed.
- **Load and loss indicators**: The navbar shows UDP messages the kernel dropped ("UDP lost") and warns when LogShed is near its processing limit.
- **First-run help**: A new install shows the syslog port and a test command in the Console.
- **Docker label names**: A `logshed.alias` or `logshed.name` container label, or the Compose service name, sets the app name shown for a container.
- **OpenAI-compatible providers**: Presets for OpenRouter, Ollama, LM Studio, Groq, Mistral and DeepSeek base URLs.

### Changed
- **Retention preview**: Lowering retention or purging now shows what will be deleted (logs, history and AI records) and asks first.
- **Faster under load**: Rule checks, syslog parsing, multiline assembly and the live stream do much less work per log, so busy setups keep up more easily.
- **Console updates**: Quick Filter chips are ranked by log count, the log detail drawer steps through logs with "Newer" and "Older" (or the arrow and J and K keys), the active saved view is shown on the Views button, and AI buttons are hidden when AI is off.
- **Clearer wording**: Severity filters read "Warning (4) and more severe", and the navbar "Dropped" counter is now "Lost" (logs LogShed could not queue; drop rules are counted separately).
- **Clock skew**: Log timestamps up to 5 minutes ahead of the received time are kept (was 60 seconds), so a device with a slightly fast clock keeps its own times.
- **Promote a fallback model**: The up arrow on the first fallback model makes it the primary.
- **`reset-admin`** asks for the new password twice instead of taking it on the command line.

### Fixed
- **Blank log lines**: Standalone blank lines emitted by Docker containers or syslog senders (such as Radarr error spacing) are ignored instead of recording empty INFO rows, while blank lines inside multi-line stack traces are kept intact. Regular expression drop rules can also match empty messages.
- **Telegram notifications**: Saving or testing a Telegram channel no longer fails with a server error, because the colon in the bot token was read as a port. Thanks to [@marcomosa](https://github.com/marcomosa) ([#2](https://github.com/logshed/logshed/pull/2)).
- **Docker logs after a daemon restart**: When a Docker host closed its event stream cleanly, for example while the daemon restarted, LogShed stopped collecting that host's container logs until LogShed itself restarted. It now reconnects.
- **API token dialogs**: The page behind them is now dimmed to the top edge.
- **AI analysis on phones**: A finished analysis opens at its top instead of where you pressed Run.
- **Console filters**: Severity and Time are highlighted while they filter, like Host and App, and each can be cleared on its own.
- **Renaming a host**: Drop rules, running maintenance windows and saved views that name the host by its old alias now follow the new one, instead of silently no longer matching it.
- **Deleting a host alias**: Drop rules, running maintenance windows and saved views that named the alias now use the host's IP address, which its logs show again.
- **AI with current models**: Analyses failed with Claude Opus 4.7 and later (including all Claude 5 models), OpenAI reasoning models (o-series, GPT-5 and later) and Gemini 4 models, because LogShed sent settings these models refuse.
- **Saved AI settings**: Saving Settings no longer stores the default model of every provider, so defaults now follow LogShed's updates.
- **Alert rules**: Busy rate rules (for example 100 logs per second over 5 minutes) now fire, and editing a drop rule can clear its host or app filter.
- **Logs no longer get stuck**: One log the database refused could stop LogShed storing any logs until a restart.
- **Lost log lines**: The first lines a Docker container writes after starting, and the extra lines of a multi-line UDP syslog message, are no longer lost.
- **Server time zone everywhere**: Incident details, maintenance times, the digest schedule and the date pickers use the server time zone like the log stream, and recurring maintenance windows follow daylight saving.
- **Live search matches history search**: The live stream handles `AND`, `OR`, `NOT` and word starts the same way as history search.
- **Compact Database**: One compact now shrinks the file after deleting all logs (it needed two).
- **Redaction**: Words such as "indexing pass:" are no longer masked as passwords.
- **Syslog**: LogShed retries when the syslog port is busy at startup, and shutdown no longer hangs while TCP senders are connected.
- **Phones and accessibility**: Pinch to zoom works again, touch targets are larger, helper text has AA contrast, and every page has proper headings and labels.
- Many smaller fixes to the Console, rules, notifications, settings and the daily digest.

### Security
- **Rule patterns cannot freeze LogShed**: Patterns run with a real time limit per match.
- **Login rate limiting**: Parallel password guesses can no longer get around the limit.
- **Redactor**: Catches many more secret formats (JSON keys, cookies, webhook URLs, cloud and Git tokens, private keys) and cannot be stalled by crafted log lines.
- **Outbound address checks**: Docker, AI and notification connections refuse cloud metadata addresses, including through DNS rebinding.
- **Hardening**: Security headers on every response, private file permissions in `/data`, a limit of 20 TCP syslog connections per source address, and the API docs behind the login.

---

## [1.2.1] - 2026-10-08

### Added
- **Container Timezone Propagation to UI & AI Prompts**: Resolves the container's configured `TZ` environment variable (defaulting to UTC) to expose the IANA timezone name, local abbreviation (such as BST, EDT, or UTC), and minute offset via the system settings API.
- **Dual UTC & Local Timeline Annotations in AI Prompts**: Formats AI analysis prompt log lines with dual timestamps `[HH:MM:SS UTC (HH:MM:SS Local)]` alongside explicit timeline context in system instructions, ensuring AI root-cause diagnosis references match both UTC database records and local homelab container clocks without operator confusion.

### Fixed
- **Log Detail Modal Timestamp Discrepancy**: Corrected the timestamp offset in the Log Detail slide-over modal where raw UTC strings were rendered without local offset conversion. Structured metadata cards now display the formatted local/homelab timestamp with timezone abbreviation badge alongside an explicit secondary UTC reference line.
- **Surrounding Context Log Timestamps**: Surrounding context log snippets in the detail view are now formatted in the configured homelab timezone instead of displaying raw UTC slices.

---

## [1.2.0] - 2026-10-07

### Added
- **Universal Notification Targets (80+ Services via Apprise & Webhooks)**: Multi-channel alerting dispatcher supporting over 80 notification services (including Discord, Gotify, Telegram, Ntfy, Pushover, Slack, Email, and custom webhooks) using standard URL formats, with at-rest encryption and asynchronous background dispatch.
- **Real-Time Ingestion Alert Engine**: High-performance in-memory rule evaluation engine (`AlertEvaluator`) running directly inside the ingestion pipeline, supporting pattern matching, severity thresholds, multi-application filters, sliding-window event counts, and cooldown suppression.
- **Automated AI Incident Diagnosis**: Automated incident inspection triggered directly on alert events, generating structured summaries, culprit IP indicators, and remediation steps with multi-model failover and an application-level toggle to bypass AI features when not needed.
- **Anthropic Claude AI Provider**: Native integration for Anthropic Claude models via the official SDK, featuring automated token usage extraction, fault-tolerant error handling, and configurable reasoning budget support for Claude 3.7+ and Claude 4/5 models.
- **Log Storm & Velocity Spike Detection**: Dedicated rate alert rule type monitoring log velocity (logs per second) over sliding windows, with in-memory frequency inspection to identify culprit services, hosts, and repetitive log patterns during volume spikes.
- **Ingestion Drop Rules (Log Chatter Filtering)**: In-memory pre-filtering engine evaluating source hosts, container/application names, and message patterns to discard repetitive log noise before SQLite storage and FTS5 indexing, with drop counters and severity thresholds.
- **Global & Scheduled Maintenance Windows**: Maintenance window management to silence outgoing alert notifications during planned host updates or container restarts while continuing log ingestion, supporting recurring schedules and on-demand duration presets.
- **24-Hour Analytical Daily Digest**: Scheduled daily analytical rollup covering total logs ingested, storage deltas, top services, and error distributions, recorded directly in Incident History even without configured notification channels, and dispatched via push notifications with deep links to filtered log views.
- **Standalone Rule Presets & JSON Backup**: Ready-to-use canary alert presets (including SSH brute force, reverse-proxy auth floods, sudo escalation, kernel OOM events, and log storms) with single-click activation, alongside clean JSON export and import for rule sharing and backups.
- **Scoped Data Deletion & Database Compaction**: Targeted log deletion by host, application, time range, and search query, alongside an on-demand database compaction tool coordinating disk safety checks and SQLite VACUUM to reclaim storage.
- **Saved Filter Views & URL Sync**: Saved filter views on the Console filter bar and mobile drawer with pinned view support, 1-tap activation, and URL query parameter sync for bookmarking and sharing.
- **Log Inspection Chronological Navigation**: Next and Previous controls in the log detail modal to navigate through the active filtered log stream chronologically, plus quick shortcuts to create drop rules directly from log payloads.
- **Decoupled Asynchronous FTS5 Indexing**: Supervised background worker (`FTSIndexWorker`) decoupling SQLite full-text search indexing from raw ingestion, maintaining high-throughput ingestion without holding write locks during text indexing.

### Changed
- **Unified Rules & History Hub**: Consolidated Alert Rules, Ingestion Drop Rules, Historical Incidents, and Maintenance Schedules into a unified 4-tab hub with dedicated URL routes, responsive mobile layouts, local time formatting, and detailed incident history inspect views presenting prompt envelopes, model badges, and token consumption breakdowns.
- **Multi-Provider AI State Preservation & Live Model Refresh**: Isolated configuration states across AI providers (Google Gemini, OpenAI, Anthropic Claude, and OpenAI-Compatible), persisting each provider's encrypted credentials, primary model, custom base URL, and fallback sequence independently in database storage. Preserves configurations across provider switches without mixing model lists, supports live model refreshes with unsaved keys directly from the input, and consolidates missing API key alerts with inline retry actions.
- **Dynamic AI Model Discovery & Selection**: Broadened model family discovery for Google Gemini (including 4.x) and OpenAI (such as o-series reasoning models), excluded point-in-time dated snapshots and dedicated search API variants to present clean canonical model lists, and filtered non-text preview variants.
- **High-Throughput Chunked Batch Ingestion**: Upgraded queue batch inserts to use multi-row insert statements with returned generated IDs and thread-local read connection reuse to reduce SQLite lock contention and query overhead.
- **Frontend Code Splitting & Performance**: Route-level lazy loading for settings, storage, and rules panels (~362 kB initial bundle), alongside debounced search-as-you-type and throttled scroll listeners for smooth high-speed streaming.
- **Dynamic Host Alias Resolution**: Host aliases and IP addresses resolve dynamically across the UI, live SSE streams, and targeted deletion without requiring page reloads or unindexed table scans.
- **Streamlined Storage Management Panel**: Focused the Storage panel on disk metrics, retention policies, and database maintenance, moving incident and audit logs to the unified History hub.
- **AI Diagnostics & Structured Data Context**: Preserves RFC 5424 structured data blocks (such as OpenTelemetry context) and includes severity codes in AI prompt streams for accurate diagnostic context, while retaining raw model outputs in summary views when section headers are absent.
- **Database Migration Consolidation**: Streamlined SQLite `migrate_v2` upgrade path from v1.1.0 to v1.2.0 by defining final table schemas directly across `drop_rules`, `saved_views`, `notification_channels`, `alert_rules`, `alert_history`, and `fts_index_state`, removing redundant incremental schema alterations while preserving historical AI audit log backfill.
- **Comprehensive Documentation Suite**: Restructured documentation into dedicated guides covering alerting rules, noise drop rules, configuration variables, and syslog forwarding for Linux, Docker, OPNsense, Proxmox, pfSense, UniFi, Synology, and Home Assistant.

### Fixed
- **Search Performance & ReDoS Protection**: Evaluated FTS queries via subquery to prevent quadratic table scans, enforced bounded regex search execution timeout (default 0.1s) and 16,384-character bounds, permitted safe disjoint alternations, and added substring pre-matching to guard against catastrophic backtracking.
- **Collector Stream Integrity**: Syslog TCP octet-counting framing verification, persistent line buffering across Docker multiplexed stream chunks, and parsing support for logfmt, Redis/Valkey, and Maintainerr structured payloads.
- **Mobile & UI Polish**: Added mobile clipboard fallbacks, expanded touch targets, unsaved changes warnings in modal dialogs, fixed storage trend chart Y-axis formatting, and retained consistent left borders across log stream rows and desktop headers to eliminate horizontal shifts during checkbox selection.

### Security
- **SSRF & Webhook Hardening**: Comprehensive destination validation for webhook targets, blocking loopback, Docker socket, private ranges, cloud metadata IPs, and outbound HTTP redirects to internal hosts.
- **Automatic Secret Redaction in Outbound Alerts**: Sample log snippets, alert titles, and AI diagnosis summaries pass through the secret redactor before outbound notification dispatch to prevent credential leaks.
- **Subsecond Session Revocation**: Immediate session revocation upon credential updates and verified client IP checking against trusted proxies for secure cookie flags.

### Removed
- **Legacy Modules & Deprecated Endpoints**: Removed deprecated service module `security_presets.py`, superseded standalone AI audit API wrappers and interfaces, replaced by unified history, and added migration notices for instances running from the deprecated personal container registry.

---

## [1.1.0] - 2026-09-16

### Added
- **AI Fast Failover**: Automatic multi-provider failover across secondary models when encountering rate limits, timeouts, or downtime.
- **Dynamic AI Model Discovery**: Dynamic discovery and caching of available models for Google Gemini, OpenAI, and Ollama/compatible endpoints.
- **Reasoning / Thinking Budget**: Configurable reasoning token budget for extended thinking models (e.g. Gemini Thinking, OpenAI reasoning).
- **Live Streaming AI Diagnosis**: Real-time SSE streaming for AI diagnosis tokens and progress updates in the analysis modal.
- **AI Diagnosis Rate Limiting**: In-memory sliding-window rate limiter (10 req/min per session) on AI diagnosis endpoints to prevent runaway API usage.
- **Storage Management Panel**: Dedicated tab for database metrics, WAL checkpoint status, manual VACUUM, and retention pruning settings.
- **Responsive Mobile Layout**: Mobile navigation drawer, responsive search/filter controls, touch-friendly card layouts, and pull-to-refresh.
- **Browser History & URL Routing**: Deep-linking and back/forward navigation across Console, Host Aliases, Storage, and Settings tabs via HTML5 History API.
- **Update Checks & Notifications**: Background checks against GitHub Container Registry for new stable releases, with a toggle in Settings and a navbar update notification badge.
- **Settings "About LogShed"**: Added an About card in Settings displaying the installed version, copyright information, documentation links, and update status.
- **Unsaved Changes Guard**: Confirmation prompt when navigating away from Settings with unsaved changes, plus `beforeunload` browser tab protection.
- **Sticky Settings Action Bar**: Floating action bar in Settings with save/discard controls and real-time status feedback.
- **Expanded Ingestion Formats**: Added parser support for ISO 8601, slash dates, comma-separated milliseconds, named timezones, and content-based severity promotion.
- **Expanded Secret Redactor Patterns**: Added detection and scrubbing for Slack webhooks, generic secret assignments, `sshpass` flags, and Docker registry auth tokens.
- **CSRF Request Protection**: Custom request header validation middleware protecting mutating API endpoints against Cross-Site Request Forgery.
- **Secure CLI Password Prompt**: Made the `--password` flag optional in `reset-admin` CLI, falling back to secure terminal prompting via `getpass`.
- **Automated Release Publishing**: Workflow integration to extract release notes from CHANGELOG.md and publish GitHub releases upon stable tag pushes.

### Changed
- **Log Stream Rendering Performance**: Precompiled search patterns, cached virtual row rendering, and precomputed timestamp formatting to eliminate lag during high-frequency log streams.
- **Log Stream Display Cleaning**: Stripped redundant timestamps, duplicate severity prefixes, and timezone noise from log view while preserving raw payloads.
- **Database & Query Improvements**: Switched queue consumer to a persistent SQLite connection and streamlined recursive CTE queries for facet filtering.
- **Decoupled AI Service Architecture**: Extracted a dedicated AI service layer handling context preparation, token accounting, and multi-provider dispatching.
- **Navigation Structure**: Separated Settings and Storage into dedicated navigation tabs.
- **AI Modal Compact Settings**: Collapsed model selection into an accordion to give more screen space to log context and analysis.
- **Retention Override Safeguards**: Locked retention slider with an advisory badge when `MAX_RETENTION_DAYS` is set via environment variable, automatically clamping down to 30 days if the variable is removed.
- **Internal Log Ingestion**: Stored internal application logs unredacted in SQLite per specification, preserving raw data while redacting on-demand for AI prompts.
- **Terminal Escape Sequence Stripping**: Stripped ANSI escape codes and formatting sequences from Docker log streams.
- **Typography Consistency**: Replaced em dashes with standard hyphens across all documentation and comments.
- **Documentation & Architecture Alignment**: Aligned technical specifications, LLM instructions, environment configuration template, and README with the v1.1.0 application architecture.

### Fixed
- **Custom Time Filter Timezone Alignment**: Formatted datetime-local input values in client-local time instead of UTC slicing, ensuring time values selected in the browser's native picker match the displayed input text across non-UTC client timezones.
- **Syslog TCP Persistent Connections & Resource Limits**: Enabled TCP keepalive (`SO_KEEPALIVE`) on accepted client sockets, disabled TCP inactivity timeout by default (`SYSLOG_TCP_INACTIVITY_TIMEOUT=0`), and raised concurrent Syslog TCP connection limit to 250 (`SYSLOG_MAX_TCP_CONNECTIONS`).
- **Syslog Multiline Traceback Assembly**: Fixed multi-line Python tracebacks over UDP and TCP splitting into separate records or being misattributed to `unknown`.
- **Multiline Assembler Buffer Bounds**: Enforced stream memory caps (500 lines / 256 KB) and a 5-second lifetime limit to prevent unbounded buffer growth on unclosed multiline streams.
- **Docker TTY Buffer Limit**: Capped TTY stream buffers to 64 KB with warning truncation when container output lacks newlines.
- **RFC 5424 Syslog Parser Loop**: Fixed infinite loop when syslog structured data contains unclosed brackets.
- **FTS5 Search Query Validation**: Robust parsing, quoting, and syntax fallback for search-as-you-type and column filters, eliminating SQLite operational errors on partial queries.
- **Password Change Re-Authentication**: Cleared session cookies on admin password change and triggered an immediate login redirect with notice banner instead of an orphaned session.
- **Mobile Layout & Form Usability**: Prevented mobile browsers from auto-zooming on input focus, prevented quick filter pill wrapping on narrow screens, and auto-reset single-log selection on mobile modal close.
- **AI Modal Prompt Cursor Jumping**: Fixed cursor jumping to the end of the textarea when editing the first line in Full Prompt mode.
- **Login Form Password Selection**: Automatically highlights and selects password field contents on failed login for quick retyping.
- **Secret Redactor Special Characters**: Fixed connection string regex to handle passwords containing `@` symbols.
- **API Parameter Validation**: Added ISO-8601 validation for log query datetimes and IP format validation for host alias creation.
- **Password Verification Concurrency**: Offloaded Argon2id verification to worker threads to keep authentication from blocking the asyncio event loop.
- **Model Filtering**: Filtered out non-text models from AI model selection dropdowns.

---

## [1.0.0] - 2026-09-08

### Added
- Initial release of LogShed: lightweight, single-process log aggregator tailored for homelab environments.
- Dual ingestion engine:
  - Syslog server (UDP & TCP on port 1514) supporting RFC 3164 (BSD) and RFC 5424 (IETF) standards with transparent and octet-counted framing.
  - Docker Engine API collector streaming logs directly from `/var/run/docker.sock` (or TCP proxy).
- SQLite storage backend running in Write-Ahead Logging (WAL) mode with external-content FTS5 full-text search indexing.
- Keyed multi-line stream assembler grouping Python tracebacks and Java exceptions by source stream into single coherent log rows.
- Fast real-time log dashboard with virtual scrolling, built with React 18, Vite, and Tailwind CSS.
- Multi-facet host and application filtering with full-text search syntax (`severity:error`, prefix wildcard queries).
- On-demand AI root-cause analysis supporting Google Gemini, OpenAI, and local LLMs (Ollama / vLLM / LocalAI).
- Automatic client-side and server-side credential/secret redaction (passwords, tokens, API keys, IP addresses) before AI dispatch.
- Dynamic Host Alias Manager allowing friendly IP-to-hostname mappings with retroactive updates across existing database rows.
- Automated daily database pruning worker with configurable log retention periods (default: 14 days, up to 365 days) and freelist reuse.
- Native multi-architecture container images (`linux/amd64` and `linux/arm64`).
- Unraid Community Applications template (`unraid-template.xml`) with cache-pool POSIX locking recommendations.

[1.5.0]: https://github.com/logshed/logshed/compare/v1.4.1...HEAD
[1.4.1]: https://github.com/logshed/logshed/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/logshed/logshed/compare/v1.3.1...v1.4.0
[1.3.1]: https://github.com/logshed/logshed/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/logshed/logshed/compare/v1.2.1...v1.3.0
[1.2.1]: https://github.com/logshed/logshed/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/logshed/logshed/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/logshed/logshed/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/logshed/logshed/releases/tag/v1.0.0


