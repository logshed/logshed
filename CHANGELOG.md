# Changelog

All notable changes to LogShed will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.0] - Unreleased

### Upgrade Notes

Read these before updating from 1.5.x. The first start backs up your settings, rules and history without the stored logs (`logshed-backup-upgrade-1.5-to-2.0.0-settings-<time>.tar.gz` in `/data/backups/`) and upgrades the database. See "Going back to an older version" in [Configuration](docs/CONFIGURATION.md).

- **Environment variables now win over settings saved in the web UI.** In 1.5.x a value saved in Settings (Public Instance URL, trusted proxies, timeouts, MCP, the internal log level, single sign-on and the other settings both places can set) won over the matching variable in Docker Compose. Now a variable that is set wins, and the web UI shows that field locked with a **Locked by** badge naming the variable. The saved value is kept and applies again once you remove the variable. At the first start LogShed logs a warning for each variable that overrides a different saved value: remove the variable to manage that setting in the web UI. `MAX_RETENTION_DAYS` is no longer saved as the retention at startup, so removing it brings back the retention you chose on the Storage page (at most 30 days).
- **`DOCKER_HOST`, `ENABLE_DOCKER` and `DOCKER_EXCLUDE_CONTAINERS` now win over Primary Docker's settings.** In 1.5.x these were read only when the database was created, apart from `ENABLE_DOCKER=false`, so changing `DOCKER_HOST` to a socket proxy later did nothing. Now each one that is set wins over the URL, switch or excluded containers saved for Primary Docker in Settings > Sources and locks that field. `ENABLE_DOCKER=true` turns on a Primary Docker you switched off there. The saved values are kept and apply again once you remove the variable, and at each start LogShed logs a warning for each variable that overrides a different saved value. The example Compose files no longer set `DOCKER_HOST`, since the Docker socket is the default: remove it from yours to change the URL in the web UI.
- **Unraid: clear Internal Log Level to choose it in Settings.** The template used to fill `LOGSHED_INTERNAL_LOG_LEVEL` with `WARNING`, which now locks Settings > Application > Internal Log Severity Threshold at WARNING. The template now names the variable `INTERNAL_LOG_LEVEL` and leaves it empty, and Unraid adds it beside the old one rather than renaming it, so the container's Edit page shows two **Internal Log Level** fields. The old `LOGSHED_INTERNAL_LOG_LEVEL` keeps its value and still applies. To choose the level in Settings, remove the old field and leave the new one empty. To keep a level fixed in the container, move its value to the new field and remove the old one.
- **A blank `LOGSHED_SECRET_KEY` is now ignored.** If the variable is set to spaces only, LogShed now uses the key file in `/data` (creating one if there is none), so secrets stored under the old blank key can no longer be read: set a real key or remove the variable, then enter your AI keys, notification URLs, single sign-on client secret and Docker host client keys again (see Security).
- **Logs from before 1.4.0 must be kept or deleted.** If `logs.db` still holds logs received before LogShed 1.4.0 (a database upgraded from 1.3.x whose retention has not removed them yet), LogShed stops after the upgrade at a screen that asks you to keep them (converted into the daily log files, the recommended choice) or delete them, and receives no logs until you choose. It sends one notification when it stops there, and `/api/health` answers `200` with `"status": "legacy_logs"`. Keeping them needs free disk space for the copies and for compacting `logs.db` afterwards; the screen shows the figures. Converted logs that were sent through the HTTP ingest API are shown as syslog. LogShed's upgrade backups do not hold these logs (a backup made with logs does): to keep a copy, stop the container and copy `/data` before you choose. See "Logs from before 1.4.0" in [Configuration](docs/CONFIGURATION.md#logs-from-before-140).
- **The legacy MCP SSE transport is gone** (deprecated in 1.5.0). A client still set up for `/api/v1/mcp/sse` with the SSE transport gets `410 Gone` and cannot connect, and LogShed logs one warning naming the fix: point the client at Streamable HTTP, `/api/v1/mcp` (`mcp-proxy --transport=streamablehttp` for Claude Desktop). Clients already on Streamable HTTP, including those that use the `/api/v1/mcp/sse` address, are not affected.
- **Everyone signs in again once.** Session cookies now use AES-256-GCM, and cookies from 1.5.x are not read, so each browser shows the sign-in screen after the update. API tokens, the MCP server and the Home Assistant integration are not affected. Stored AI keys, notification URLs and Docker client keys are re-encrypted during the upgrade and keep working; the upgrade backup holds them as 1.5.x stored them, so going back works as for any upgrade.
- **Patterns are mined from the last 7 days after the update.** The new Patterns view (see Added) groups the stored logs of the last 7 days in the background, using at most about half of one CPU core while it runs and pausing while received logs wait to be stored: a second or two for a home lab, a few minutes for tens of millions of logs. New logs are grouped first, so their patterns do not wait for it. The pattern counts are kept in `logs.db`, and backups without the logs leave them out: after restoring one, LogShed mines whatever logs it holds again.
- **A reverse proxy may now reach LogShed over IPv6.** The web port listens on IPv6 as well as IPv4 (see Added). On a Docker network with IPv6 turned on (not Docker's default), a proxy such as Nginx Proxy Manager can now connect to LogShed's IPv6 address, which an IPv4-only `TRUSTED_PROXIES` list (or `TRUST_DOCKER_PROXIES`, which covers `172.16.0.0/12` only) does not match: LogShed then sees every visitor as the proxy, so the sign-in limit is shared and session cookies lose the `Secure` flag. Add the proxy's IPv6 address or its network to `TRUSTED_PROXIES` (for example `TRUSTED_PROXIES=172.18.0.5,fd00:5e7:1::5`).
- **Rules that match the start of a line with its own timestamp.** A line from a container, or a syslog message, that starts with its own timestamp is now stored without that timestamp, the level word after it, and process and thread ids around it (`2026-12-03 11:13:48 WARNING (MainThread) [homeassistant.core] Error: y` is stored as `[homeassistant.core] Error: y`). An alert or drop rule whose text pattern looks for any of these (`ERROR`, `[warn]`, `MainThread`, a date) stops matching new lines: use the rule's severity setting instead. The level word now sets the severity, which can go down as well as up: that line was stored as an error before, because of the `Error:` later in it, and is now a warning, so an alert on errors no longer fires for it. Logs already stored, and lines without a leading timestamp, are not changed; the raw line keeps the whole text.

### Added
- **Single sign-on with OpenID Connect** ([GitHub issue 9](https://github.com/logshed/logshed/issues/9)). Sign in through Authelia, Authentik, Pocket ID, Keycloak or another OpenID Connect provider, so MFA, passkeys and revoking access are handled in one place: fill in the issuer URL, client ID and secret in the new **Settings > Security > Single Sign-On** card (or set `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET`), with the Public Instance URL set in **Settings > Application**, and register the redirect URI the card shows at the provider. **Enable Single Sign-On** turns SSO on or off without losing saved settings, and **Test** checks that LogShed can reach the provider even while SSO is toggled off. The login page then shows **Sign in with <provider>** beside the password form. Allowed groups limit who may sign in, a switch removes the password form, and another goes straight to the provider. The admin password stays the way back in: the card's switch turns password sign-in off only once a sign-in with the provider has worked (and back on when you change the provider settings), `OIDC_DISABLE_PASSWORD_LOGIN=false` on the container always turns it back on, recovery mode, a configuration export with secrets and `reset-admin` still use it, and incomplete or disabled OIDC settings leave password sign-in on. **Network & Reverse Proxy** and **Change Admin Password** have moved to the Security tab, and **Public Instance URL** has moved to the Application tab. See [Single Sign-On](docs/SINGLE_SIGN_ON.md).
- **Syslog over TLS (RFC 5425).** Set `SYSLOG_TLS_CERT_FILE` and `SYSLOG_TLS_KEY_FILE` and LogShed also listens for syslog over TLS on port 6514 (`SYSLOG_TLS_PORT`), for senders on a VPS, a remote site or an untrusted VLAN. `SYSLOG_TLS_CLIENT_CA_FILE` makes senders present a client certificate; without it anyone who can reach the port can send. A renewed certificate is picked up without a restart; a renewal that cannot be loaded yet is tried again every 5 minutes, and certificate files that are not there when LogShed starts are tried every 30 seconds. The Ingestion health panel (click the rate) shows the port and when the certificate expires, or why the listener is off; the health dot turns amber from 14 days before expiry (the last third of a shorter-lived certificate's life), when the listener is off or when a renewal could not be loaded. LogShed logs an expiry warning once a day, and the LogShed's Own Failures alert preset catches it, a failed renewal and a listener still off after 5 minutes. With a client CA, each sender is named by its certificate (its first DNS name, else its CN) wherever it connects from, in place of the `HOSTNAME` it sends, and a host alias in Settings > Sources can name certificate names beside addresses, so a VPS or a router on a dynamic address keeps its name. Each certificate name has its own Last seen there, and a host named by certificate names only counts for quiet-source alert rules and the Home Assistant Longest Silent Source and Quiet Sources sensors like any other host alias. Sending Logs has set-up steps for rsyslog, syslog-ng and OPNsense; the image exposes `6514/tcp` and the Unraid template has it as an optional advanced port.
- **Log patterns in the Console.** Switch between **Logs** and **Patterns** in the Console toolbar to group matching logs into templates (replacing variable numbers, addresses, URLs, paths, UUIDs and tokens with `<*>`, and a bracketed name, quoted JSON value or file path with spaces in it, such as a media title, with `<**>`, so titles of any length share one pattern; an unquoted title between the same words, such as a movie in Radarr's "Report for ... sent to" lines, also becomes `<**>` once a second title of another length arrives, and an HTTP access line keeps its status code, so `404` and `500` responses get patterns of their own), with counts, share of traffic, first and last seen times and a 24-bucket activity sparkline. The search bar works on patterns too (words and phrases match the template text, `app:` and `host:` the app and host, with `NOT` and `OR`). Click any pattern to filter the Console to its logs, with the volume chart showing that pattern's own counts (a download of the whole search is off while it is on, and a saved view does not keep it), or click **Drop rule** to open the drop-rule dialog with that pattern as the rule's **Log Pattern** (the regular expression that matches its lines is behind **View regex**, and **Edit expression** turns it into an ordinary regular expression rule), with the pattern's own count for the last 24 hours beside the check of stored logs. Counts go by 15-minute blocks, and by whole hours for logs over 2 days old. The Drop Rules list shows such a rule by its pattern, with a **LOG PATTERN** badge. Patterns are mined per app in the background (up to 500 seen in the last 7 days per app, backfilling the last 7 days on upgrade) and cover logs stored in daily files (logs received before 1.4.0 are left out until converted).
- **New pattern alert rules.** A new rule type, **New Pattern (First Seen on Any Host)**, fires when a new log pattern appears from the hosts and apps you choose, with a log at the severity you choose or worse (Error by default). A pattern is new for 24 hours after LogShed first sees it on any host; patterns found while LogShed first reads stored logs, and those of a newly added app during its first day, are not new. Several new patterns at once give one alert listing them all; cooldown, maintenance windows and History-only targets work as for other rules, and AI enrichment reads the patterns rather than log lines. See [Alert Rules](docs/RULES_GUIDE.md). The `/api/v1/system/metrics` response has `new_error_patterns`: how many new patterns have an error or worse, with the newest ten.
- **Severity rules** ([GitHub issue 7](https://github.com/logshed/logshed/issues/7)). Some senders mark routine lines as errors or alerts: an OpenWrt router's plugin messages, apcupsd's `Self Test completed: Battery OK`. Under **Operations > Severity Rules**, a rule names the hosts, apps, text and optionally the severity sent, and the severity to store them with. Rules run before drop rules and alert rules, so those see the new severity; Console rows mark rewritten badges with a small corner triangle (in the Patterns view, when a rule changed any of a pattern's logs at the severity shown) (can be turned off under **Settings > Application > Appearance**), and the log drawer still shows what the line was sent as. See [Severity Rules](docs/RULES_GUIDE.md#severity-rules).
- **One host alias for several addresses** ([GitHub issue 5](https://github.com/logshed/logshed/issues/5)). A dual-stack host that sends syslog from an IPv4 and an IPv6 address now has one alias: **Settings > Sources > Add Host Alias** takes a list of addresses (**Add Address** for another), and the list shows each host once with each address's last-seen time. Adding an alias with a name a host already has adds the addresses to it. Aliases that shared a name before are joined into one host on upgrade. Configuration export still writes one entry per address, so files move between versions.
- **The web interface and HTTP ingest over IPv6.** LogShed's web port (`PORT`, 8080) now listens on every IPv6 address of the container as well as every IPv4 address, so an IPv6-only client can open the web interface, use the API and MCP, and send to `POST /api/v1/ingest`. IPv4 clients keep their plain address for the login limit and for ingest. A container without IPv6 listens on IPv4 only, as before.
- **An alert preset for LogShed's own failures.** **LogShed's Own Failures** (category System) alerts when a scheduled backup fails, received logs were lost, a syslog server failed to start, or old logs stopped being removed. It watches only LogShed's own lines and sends at most one alert an hour.
- **LogShed writes a line to its own log when it loses logs.** Once a minute, when logs were dropped because LogShed could not keep up (a full queue, or a full UDP receive buffer in the kernel) or were refused by the database, it writes `LogShed lost <n> logs in the last <m> minutes` (host `logshed`, app `ingest`), after waiting for room so the line itself is kept.
- **Open a log from its Surrounding Context.** Clicking a line in the log drawer's Surrounding Context opens that log in the drawer (its message can still be selected and copied). For a log the Console has not loaded, Newer and Older step through its context lines.
- **Ingestion health panel.** Click or tap the navbar's rate for a panel with the rate, queue, lost logs and event loop lag, and what an amber dot means, on phones too. It replaces the rate's tooltip of figures.
- **Storage insights.** Storage has a new **Insights** tab: the last 24 hours' top sources (moved from the Overview), then charts over every stored day: logs per day by severity (click a day to open it in the Console), disk use per day file, the top five hosts and apps over time (with Filter in Console and Create Drop Rule; Other's Filter in Console shows every other host or app, with a **Not:** chip in the Console that names the five left out; logs stored without an app name are listed as **(no app name)**, a name every app filter, the API and MCP accept), busy hours of the week, errors and warnings per host per day, and what each drop rule dropped per day (counted from 2.0.0 on). Each chart's figures can be shown as a table. The retention slider now estimates the disk the chosen retention needs at the last 7 days' rate, and warns when the disk would fill first.
- **A light theme.** **Settings > Application > Appearance** offers Dark (the default), Light or Follow the device, which switches with your system's light or dark setting. Each browser keeps its own choice, and its other open tabs follow a new one; the database upgrade page shows it too. The card also holds the severity-rewrite marker setting that was on the Console card.
- **See the logs a targeted delete would remove.** On Storage > Log Deletion, **Preview logs** beside the matching count lists the newest 50 matching logs (time, severity, host and app, message), with **Load more** for the next 50. Closing it keeps your criteria and the typed confirmation.
- **Max TCP Connections per IP in Settings > Advanced.** The limit on concurrent syslog TCP connections from one sender address (default 20) can now be set in **Syslog TCP Connection Limits** beside the total limit, and applies to new connections at once, as well as with `SYSLOG_MAX_TCP_CONNECTIONS_PER_IP`. It travels in configuration exports.

### Removed
- **The legacy MCP SSE transport.** `GET /api/v1/mcp/sse` (without `mcp-session-id`) and `POST /api/v1/mcp/messages` now answer `410 Gone`, naming `/api/v1/mcp`. See Upgrade Notes.

### Changed
- **Primary Docker follows `DOCKER_HOST`, `ENABLE_DOCKER` and `DOCKER_EXCLUDE_CONTAINERS`.** Settings > Sources shows Primary Docker's URL, switch and excluded containers with each variable's value, disabled, under a **Locked by** badge, and `DOCKER_HOST=none` shows it turned off and locked. `GET /api/docker/hosts` names the locked fields in the host's `env_overrides`; a `PUT` that would change one gets `409 Conflict`, and a configuration import still saves them with a note. `DOCKER_SOURCE_ALIAS` and `DOCKER_ADDITIONAL_HOSTS` still only fill in new installs and hosts. Other Docker hosts are not affected.
- **One rule for settings in both the web UI and Compose: the environment wins and locks the field.** Every setting that both Settings and an environment variable can set now follows the same order (a valid variable, else the saved value, else the default), and the web UI shows each field a variable sets with its value, disabled, under a **Locked by** badge naming the variable. This covers the internal log level, Advanced settings, MCP, retention and the backup before upgrades on the Storage page, the network and reverse proxy settings, and single sign-on, where the variables used to fill empty fields only, the client secret shows only "Set by OIDC_CLIENT_SECRET", and both switches lock whether the variable is `true` or `false`. A variable with a value LogShed cannot use (an unknown yes/no word or log level, a number out of range) is logged at startup and ignored; text values such as `APP_URL` are used as given. `GET /api/settings` names the locked settings in one `env_overrides` map (setting to variable), replacing `retention_overridden`, `backup_before_migration_overridden` and the single sign-on `env` and `*_overridden` fields. A request to `POST /api/settings` that would change a locked setting gets `409 Conflict`; a configuration import still saves such settings and says which ones the environment overrides. `COOKIE_SECURE=false` now also turns off the setting saved in Settings > Security.
- **Three variables lose their `LOGSHED_` prefix, to match the rest.** `INTERNAL_LOG_LEVEL`, `AI_TIMEOUT` and `ENABLE_MCP` are the documented names now. The old `LOGSHED_` names still work, and a **Locked by** badge names whichever one you set.
- **Consistent UI icons across navigation, cards and dialogs.** The Operations tab now uses the same `Activity` icon across the desktop navbar, phone bottom dock and page heading; Maintenance uses `Wrench` across its tab, On-Demand card and history entries; Storage > Insights Top Apps uses `Box` (matching Console and Log Deletion, leaving `Layers` for Patterns); error banners consistently use `AlertCircle`, edit actions `Edit2`, success notices `CheckCircle2`, AI Alert history badges `Sparkles`, rule/connection tests `Play`, loading spinners `RefreshCw`, and testing a notification target shows a spinner instead of spinning the send icon. The LogShed logo uses the same accent as the section icons.
- **Clicking the LogShed logo resets the Console.** Clicking the LogShed logo while already on the Console clears active filters, switches from Patterns back to Logs, clears selected rows, resumes auto-scroll if paused and resets the URL to `/` (showing a **Reset Console** tooltip on Console and **Go to Console** on other tabs).
- **Tidy links in alert push notifications.** Alert, quiet-source, recovery and new-pattern notifications now append `[View in LogShed](...)` (matching the Daily Digest) pointing to `/operations/history?id=<id>` instead of a raw `**Link:** https://...` URL, rendering cleanly as a clickable link on Pushover, Discord, ntfy, Gotify and plain-text targets alike.
- **Compact rule card headers with an overflow menu.** Alert Rules, Drop Rules and Severity Rules now share one responsive card header with a **New Rule** button and a **More actions** (`...`) menu for **Export all rules**, **Import rules (JSON)** and **Reset all counters** (which stays visible with a live summary or disabled at 0). On phones (below 768 px), the header stays on one row and moves **Browse Presets** and **Refresh counts** into the menu; on tablets and desktops, the total counter pill and a quiet refresh icon sit beside the title, and **Presets** stays one click beside the menu.
- **Consistent Settings cards across every tab.** AI Provider, Daily Digest, MCP and the other Settings cards now share one flat layout with no inner inset boxes or header dividers: each feature card puts its enable checkbox first in the card body and hides its configuration fields while turned off.
- **Console View is now Console** in the top navigation bar, matching the phone bar.
- **Daily Digest and Scheduled Backups use time pickers.** Both schedule time fields now open the browser's time picker instead of taking plain `HH:MM` text, and the Daily Digest card labels its last timestamp **Last sent:** so manual sends and scheduled runs share one clear label.
- **The search help opens when you point at it.** With a mouse, resting on the `?` in the Console's search box shows the search syntax, and you can move into it to read it; it closes when you move away, and a click keeps it open. On a phone, tap `?` as before; from the keyboard, Tab to it and press Enter or Space.
- **Each Settings card has its own Save and Discard** at its foot, in place of the floating Save Changes bar. They show only while that card has unsaved edits, with the result beside them, and Save sends only that card's fields, so an edit on another card stays unsaved until you save it there. Leaving Settings or switching between its sub-tabs with unsaved edits asks first, and its Save saves every card with edits. Storage's Log Retention Policy card works the same way, with a Discard that puts the slider back, and leaving Storage with the slider moved now asks first too. The question names the cards with unsaved edits, for example "Settings: Application (AI Provider, Version Updates)".
- **Cleaner messages from more containers.** LogShed reads the log formats of Home Assistant, Jellyfin and other Serilog apps, Immich (NestJS), Spring Boot apps such as UniFi, Vaultwarden and MariaDB, as it already did for Bazarr, PostgreSQL and nginx: the app's own timestamp, level word and process or thread ids leave the stored message, logger and component names such as `[homeassistant.components.mqtt]` stay, and the level sets the severity (Serilog's `[WRN]` and `[ERR]` and MariaDB's `[Note]` were read as info before). The same applies to container lines that arrive by syslog. The Console shows older logs the same way. See Upgrade Notes.
- **Console rows show a JSON log's message.** A log line that is a JSON object (Caddy, Traefik, Authelia, Grafana) shows its `msg` or `message` field in the Console list; the drawer still shows the whole object.
- **Logs from before 1.4.0 are converted into the daily log files, or deleted, as you choose** at the first start (see Upgrade Notes). The conversion shows its progress, keeps each log's ID, and if it stops (a restart or a full disk), **Keep them** carries on from where it got to; it never carries on by itself. Once converted, these logs are searched and shown like every other log, and the filters and features that covered only logs received since 1.4.0 cover them too.
- **Compact phone Console toolbar.** On phones, the search row holds the **Logs / Patterns** toggle beside the search box (with no separate Search button, since filters apply live and the phone keyboard submits), auto-scroll is a compact Pause/Play icon button, and Screen Buffer count, Download logs and Clear screen buffer live in an overflow (`...`) menu beside the chart button.
- **The Console chart says Matching logs when a time period narrows it.** A quick range, a From and To, or a zoom into a bar now changes the caption from Logs to Matching logs, as a search or a filter does.
- **Connected bottom navigation on phones, sticky section tabs on tablets, and active sub-tab headings.** On phones (below 768 px), the sections of Operations, Storage and Settings sit in a text-only shelf directly above the bottom navigation bar, wrapped with the active top-level tab inside one continuous sky-tinted outline (Console keeps a single-row bar in the same style), freeing the top of the page. From 768 px wide, where the main navigation moves to the top bar, the sections switch to a wrapping row of pills with counts that stays at the top while you scroll on screens at least 500 px tall. Page headings now follow the active sub-tab: a breadcrumb (`Operations / Alert Rules`, `Operations / Maintenance`, `Storage / Insights`, `Settings / Security`) below 1280 px, and a plain-text sub-tab heading above the content cards beside the left rail from 1280 px.
- **Settings, Storage and Operations list their sections down the left on wide screens.** From 1280 px wide the page title and the sections move into a flat left-hand list that stays in place while you scroll, keeping their counts, and the content starts at the top of the page beside it, as wide as before.
- **Rules & History is now Operations**, as the page title, in the desktop navbar and in the phone bottom dock: the page holds alert, drop and severity rules alongside maintenance windows and incident history. Its canonical paths move to `/operations/...`, while `/rules/...` links remain permanent aliases.
- **Apprise 2.4**, with more notification services, among them CUPS (`cups://`), CallMeBot, VK, WAHA, Vikunja and WirePusher.
- **One Create Rule from Log button in the log drawer.** It replaces Create Drop Rule and Create Alert Rule with a menu of Drop Rule, Alert Rule and Severity Rule. A severity rule starts from the line's host, app and message, matching only lines sent with its severity. For a line a severity rule already changed, the option reads Modify Severity Rule and opens that rule.
- **The daily digest says what changed.** It lists sources past their quiet window, error patterns first seen that day, alerts fired and maintenance windows run. When nothing needs a look, it is one line that counts the sources that logged and compares with the day before, "28 sources logged (5 fewer than the day before), no new error patterns.", and lists below the link the sources that stopped logging since the day before and those that started. Each list shows three rows and how many more, and the link to LogShed comes right after the summary line, so a service that cuts long messages (Pushover) still delivers it. The top error hosts and busiest services are gone; a last line gives the day's total logs, errors or worse and storage change ("Last 24h: 5,000 logs, 12 errors or worse, storage +1.2 MB."). The link is labelled "Link to LogShed (Last 24h, Error+)", the filters it opens the Console with. See [Daily Digest](docs/RULES_GUIDE.md#daily-digest).

### Fixed
- **The daily digest's storage change is right again.** Since 1.4.0 it compared logs.db alone with snapshots that include the per-day log files, so every digest reported the change as about minus the whole log store (such as "storage -21.7 GB"); it now counts the day files too.
- **A very large `MAX_RETENTION_DAYS` no longer breaks ingest and cleanup.** A value such as `1000000` made every `POST /api/v1/ingest` and every daily cleanup fail. Retention, the AI timeout and the syslog TCP inactivity timeout now have upper limits: 36,500 days, 3,600 seconds and 86,400 seconds. A larger number in a variable, a saved setting or an imported file counts as the limit (a variable also gets a warning at start-up, an import a note), and Settings refuses one when you type it. An infinite timeout, and a log level number other than 10, 20, 30, 40 or 50, are ignored with a warning.
- **Keep Editing stays on the sub-tab you were on.** Answering Keep Editing to the unsaved changes question on a Settings or Storage sub-tab, such as Settings > Sources, changed the address to the page's first sub-tab and added a Back step; the address now stays as it was.
- **Targeted Log Deletion always asks you to type DELETE for a large delete.** For a quarter of a second after you changed the criteria, or longer if an earlier count answered late, Delete still showed the count of the criteria before: narrowing to 40 logs and then picking a 30-day range let one click delete the whole range without the typed confirmation meant for 500 logs or more. Delete now waits for the count of the criteria you see.
- **Targeted Log Deletion waits for a time before counting a Custom Range.** Picking Custom Range with no other filter showed the error "Deletion request must specify at least one filter criterion" before you could enter a time; the count now waits for a From or To time, or another filter.
- **A drop-down settles as soon as you pick with the mouse.** After a pick, its button kept a bright blue border until you clicked somewhere else; it now shows the dimmer border of an active filter (or none) at once. Tabbing to a drop-down still shows the focus border.
- **A sub-tab opens at the top of its page.** Switching between the sub-tabs of Settings, Operations or Storage, or going Back or Forward to one, used to keep the scroll position of the tab before, so after scrolling down Insights, Overview opened at Database Backups.
- **Lists in the daily digest and AI answers nest and align cleanly.** Indented sub-lists stay nested under their parent step or bullet instead of splitting out flush with the outer marker, top-level bullet lists indent 12 px under headings and paragraphs, and each bullet or number sits beside its item's first line without extra vertical gaps.
- **Keyboard access to AI answers' code blocks.** A code block in an AI answer that scrolls sideways can be reached with Tab and scrolled with the arrow keys; the maintenance banner is now inside a page landmark for screen readers.
- **Filter and picker drop-downs sort names alphabetically regardless of case.** Host, app and notification target pickers now sort mixed-case names (such as `adguard`, `HomeAssistant`, `Plex`) in case-insensitive alphabetical order instead of placing all uppercase names before all lowercase ones.
- **Console severity badges and filter drop-down labels align cleanly.** Severity badge text (including `NOTICE`) now sits evenly aligned both horizontally and vertically, and Console filter drop-down labels share a baseline with their selected values.
- **A Docker host you enable moves from Reconnecting to Connected (or Error) on its own.** Settings > Sources loaded the host list straight after the change, before LogShed had connected, and the badge stayed at Reconnecting until the page was reloaded. While a host is reconnecting, the list now loads again every few seconds, for up to a minute.
- **Deleting every log no longer fails when two old days have not been sealed yet.** The delete removed one old day and then stopped with an error, because removing a day closed the connection to the next. It now removes today's and yesterday's logs first and the old days after.
- **Retrying a per-host or per-app alert's AI analysis reads the logs that fired it.** A retry of a firing from logs with no host (or no app) used to read every host's (or app's) matching logs, and one from a host renamed since found none. Firings recorded before 2.0.0 are retried as before.
- **A failed update check says why.** The log line now names the step (token or tag list request) and the error type, such as `ConnectError`, where a connection error with no message used to leave it with no reason at all.
- **The Alert Rules tab badge names its rule type.** Its tooltip reads "3 of 5 alert rules active", as the Drop Rules and Severity Rules tabs name theirs.
- **The Console's log volume chart appears with the logs.** Its first count waited the 300 ms meant for typing in the search, so the chart showed up a moment after the list; only later filter changes wait now.
- **The AI analysis dialog's buttons stay put when you switch to the full prompt.** The longer prompt made the dialog scroll, and its scroll bar narrowed the card enough to move the prompt view buttons to a new row. Every dialog now keeps room for its scroll bar, and the AI analysis dialog opens near the top of the window and grows downwards, so a longer prompt or answer no longer moves it.
- **Alert presets can be installed as History only before you add a notification target.** The Presets dialog shows its Target Channel picker with no target too, offering All Enabled Channels and None (History only). Before, such a preset was installed for All Enabled Channels and began notifying as soon as a target was added.
- **The log drawer's Surrounding Context marks the open log with a left bar only.** Its row also had a bright line along the bottom, and its text sat 2 pixels to the right of the rows around it.
- **The AI dialog says why a thinking model is silent.** Gemini models write nothing while they think, which can take up to a minute when the provider is busy, and then the whole answer in a few seconds, so an analysis seemed stuck and then appeared all at once. When a model has sent nothing for 5 seconds, the analysis and follow-up dialogs now say "Waiting for <model>: thinking models can take a minute before they write".
- **An IPv4 address written as `::ffff:10.0.0.5` is read as `10.0.0.5`.** A host alias saved in that form never matched, since IPv4 senders arrive with their plain address; it is now saved as the plain address. An `X-Forwarded-For` address in that form is read the same way, so HTTP ingest records the plain address and a proxy hop in that form matches `TRUSTED_PROXIES`.
- **An IPv6 syslog sender's multiline entries no longer take lines from another sender.** A continuation line (such as a traceback's next line) from `2001:db8::1` could join an open entry from `2001:db8::1:5`, or any address that starts with the same groups; it now joins only an entry from its own address.

### Security
- **A blank `LOGSHED_SECRET_KEY` no longer becomes a master key anyone can work out.** Set to spaces only, it counted as set and was read as an empty passphrase, so the key protecting session cookies and stored secrets could be derived by anyone. Blank now counts as unset and the key file in `/data` is used, as when the variable is missing.
- **A planted log line can no longer make an AI answer carry your logs away through a link.** The prompt tells the model that log text is untrusted data, and LogShed checks each AI answer, follow-up replies included, before it is saved, shown or sent: a link that is not in the logs or your instructions is shown as plain text with its dots bracketed, and images are removed. Alert notifications with an AI answer turn link previews off on Discord and Telegram.
- **Stored secrets and session cookies use AES-256-GCM** in place of Fernet (AES-128-CBC with HMAC-SHA256), so everything LogShed encrypts itself now uses 256-bit keys, the current advice against future quantum computers. The upgrade re-encrypts the stored AI keys, notification URLs and Docker client keys; a value it cannot read is left as it is and named in a warning, never dropped. See Upgrade Notes.
- **Docker hosts warn about certificate keys that may be forgeable.** After the December 2026 NSA advisory, a Docker host whose CA or client certificate has a P-256, Ed25519 or RSA key under 3072 bits shows a "Weak key" badge in Settings > Sources, and Test Connection lists why. LogShed still connects; the configuration docs show how to reissue the certificates with P-384 or RSA-3072 keys, and how to set up the reverse proxy's certificate and key exchange.
- **An opt-in `TLS_HYBRID_ONLY` setting refuses classical key exchange.** With it on, every TLS connection LogShed makes or accepts uses the hybrid post-quantum X25519MLKEM768 or fails, instead of quietly falling back to X25519 when the other end lacks it. A refused connection's error names the setting. It stops the update check (`ghcr.io` does not offer the hybrid) and older Docker daemons; see the configuration docs before turning it on.
- **One crafted log line can no longer stall LogShed.** A logfmt line (`msg=...`) ending in a long run of spaces took time growing with the square of its length to read: about two minutes for one 64 KiB syslog packet, with ingest, the web UI and the API stalled meanwhile. In the Console, a stored logfmt line whose `msg` value held a long run of spaces could freeze the browser tab. Both now read at once.
- **Log text in alert notifications can no longer carry a hidden link.** A received line such as `[Reset](https://evil.example/login)`, or a fake "View in LogShed" link, was a clickable link in Pushover, Discord, ntfy, Gotify and email. Log lines, patterns, host, app and source names in alerts (titles too) and the daily digest are now shown as written; Slack and plain-text services show a backslash before `[`, `]`, `<` and `\`.
- **One IPv6 sender can no longer take every syslog TCP connection.** The addresses of one IPv6 /64 network, which a single host can rotate through, now share at most half of Max Concurrent TCP Connections (125 of the default 250), on top of the per-address limit, so one /64 leaves room for other senders.

## [1.5.1] - 2026-12-10

### Fixed

- **Logfmt lines keep their details.** A line such as `time=... level=error msg="[resolver] failed to query external DNS server" dns-server="udp:192.168.0.1:53" error="... i/o timeout"`, as Docker's daemon sends over syslog, showed only its `msg` text in the Console, so the error and the server it was about could only be seen in the raw line. The Console now shows the `msg` text first, then the line's other fields as written, leaving out only the time and level, which have their own columns. Container logs in this format, and logfmt lines sent over syslog without a syslog header, are now stored the same way, so searching for a field's value (such as `i/o timeout`) finds them. Drop rules and regex alert rules match on this message too, so on these lines they now also see the fields: a pattern such as `healthcheck` can now match a field like `path=/healthcheck`. A `msg` holding escaped quotes is no longer cut off at the first one, and a new drop rule started from one of these lines begins with text the rule can match. Logs already stored keep the message they were given. ([#8](https://github.com/logshed/logshed/issues/8))

## [1.5.0] - 2026-12-09

### Upgrade Notes

Read these before updating from 1.4.x. The first start backs up your settings, rules and history without the stored logs (`logshed-backup-upgrade-1.4-to-1.5.0-settings-<time>.tar.gz` in `/data/backups/`) and upgrades the database. See "Going back to an older version" in [Configuration](docs/CONFIGURATION.md).

- **AI fallback models and the thinking level are gone.** Each analysis, alert diagnosis and follow-up uses the one model chosen for its provider, with no second try on another model if it fails. The upgrade deletes saved fallback models and the thinking level, and a configuration file from 1.4 still imports without them. Every provider keeps its key and chosen model. `LOGSHED_AI_THINKING_LEVEL` and `LOGSHED_AI_THINKING_BUDGET` are ignored, with a warning at start-up: remove them. Also gone: the Claude refusal fallback, and the temperature of 0.2 sent to models that are not reasoning models (OpenAI-compatible and local servers now use their own default).
- **Notifications no longer follow redirects.** A target whose server redirects (for example from `http://` to `https://`) now fails, and its test says delivery was rejected. Point the URL at the final address, or add `redirect=yes` to it to follow redirects again; LogShed does not check where they lead.
- **Outbound addresses are checked when saved, not at each connection** (see Security). Notification targets are also checked before each send. `DOCKER_HOST` and `DOCKER_ADDITIONAL_HOSTS` are no longer checked, as they come from the container's own settings, and the start-up log lines about an HTTP proxy and Apprise's lookup pool are gone.
- **Maintenance windows no longer drop error logs.** Sessions and schedules set to `drop_errors` become `silence_alerts`: alerts stay silenced, and error logs are stored as usual. The API (`POST /api/v1/maintenance/enable`) and MCP (`enable_maintenance`) still accept `log_handling: "drop_errors"` and apply it as `silence_alerts`, so scripts and older Home Assistant integration versions keep working. Use drop rules to discard noisy logs.
- **The Purge Now and Compact Database buttons are gone from the Storage page**, with the web UI's `POST /api/system/vacuum`. Retention deletes expired days every night, lowering retention still offers **Save and Delete Now**, and day files and `logs.db` compact themselves (see Changed). `POST /api/v1/system/prune` and `POST /api/v1/system/vacuum` remain for scripts and the Home Assistant integration.
- **Regular expressions are no longer refused for complexity when a rule is saved.** The 1,000-character limit, syntax check, 50 ms per-match timeout (`USER_REGEX_TIMEOUT_MS`), automatic disable after 20 timeouts in 5 minutes and the preview time cap still bound slow patterns.
- **The legacy MCP SSE transport is deprecated and will be removed in 2.0.0.** `/api/v1/mcp/sse` and `/api/v1/mcp/messages` keep working, with a one-time warning in the server log. Point MCP clients at Streamable HTTP, `/api/v1/mcp` (`mcp-proxy --transport=streamablehttp` for Claude Desktop); Settings > API & MCP Access and `docs/MCP_GUIDE.md` show how.
- **`/redoc` opens Swagger UI.** ReDoc is gone: `/redoc` redirects to `/docs`, which documents the same API and can send requests. Update any bookmark.
- **The local Docker host's switch, alias and excluded containers are no longer in `/api/settings`.** They are kept with the host, like every other Docker host's (Settings > Sources, `PUT /api/docker/hosts/1`): `GET /api/settings` no longer returns `enable_docker`, `docker_source_alias` and `docker_exclude_containers`, and `POST /api/settings` ignores them. `DOCKER_SOURCE_ALIAS` and `DOCKER_EXCLUDE_CONTAINERS` are read only when LogShed creates its database, as before.
- **A quiet-source alert rule cannot go back to LogShed 1.4.** A configuration file with one imports into 1.4.x with that rule refused, but 1.4.x's **Import** of an alert rule file turns it into a threshold rule that alerts on every log from its hosts (every log, when it names none): export alert rules for 1.4.x without quiet-source rules.

### Added
- **Alerts when a source goes quiet.** A new alert rule type, **Quiet Source**, tells you when a host alias, Docker host, address or app has sent no logs for a window you choose (5 minutes to 7 days): a router whose forwarding broke, a NAS that is down. Sources going quiet together share one notification, an optional second notice says when logs arrive again, and both are recorded in History. Sources get a full window after LogShed starts or maintenance ends, sources already quiet when you create the rule are watched from their next log, and nothing counts as quiet while LogShed itself cannot see logs arrive. The preset **A source has sent nothing for 30 minutes** watches every source, and **List sources** shows what a rule watches. `GET /api/v1/system/metrics` and MCP `get_system_metrics` report `quiet_sources`. See `docs/RULES_GUIDE.md`, Quiet Sources.
- **Per-host and per-app alert thresholds.** Threshold rules have a **Count matches** setting (**Together**, **Per host**, **Per app**, or **Per host and app**): each host or app then has its own window and cooldown (cooldowns survive a restart), and the notification and History name which one fired. When more than 10 fire at once, the first 10 notify and the rest are recorded in History only.
- **Alert rules that only record to History.** **Target Channel** ends with **None (History only)**: firings are recorded in History, with their AI analysis if the rule has it, and nothing is sent. The API takes it as `notify: false`; existing rules and older files keep notifying.
- **Syslog over IPv6.** The listener takes UDP and TCP over IPv6 as well as IPv4, on the same port (GitHub issue #5); IPv4 senders keep their plain address. The container's network needs IPv6 (for example Unraid's `br0` with IPv6, or Compose's `enable_ipv6: true`); without it LogShed logs one warning and listens on IPv4 only. Saved host aliases are rewritten to the form IPv6 senders arrive in, so `2001:DB8:0::1` matches `2001:db8::1`.
- **Scheduled database backups.** Storage > Database Backups can make a backup daily or weekly at a time you choose and keep the last 1 to 30. They hold settings, rules and history, and the stored logs only if you tick **Include stored logs in scheduled backups**. The card shows the last run and any failure; a failed run waits for the next scheduled time.
- **Retry failed AI analyses from History.** A failed AI alert shows a red dot on its **AI Alert** badge and a **Retry analysis** button, which can use another provider or model without changing Settings. It rebuilds the matching logs from storage, and says how many it found if retention removed some.
- **Search says when it reads a query as plain words.** When a query such as `NOT error` or one with an unbalanced quote cannot be read as search syntax, the Console shows "Searched as plain words: ..." under the search box, and the API and MCP give the reason in `query_fallback_reason`.
- **Keyboard on the Console.** A **Skip to log list** link comes first, `/` focuses the search box, and the search help lists the shortcuts.
- **A Home Assistant (sensors only) token preset** (`system:read`) in Settings > API & MCP Access, beside the full **Home Assistant** preset.
- **15 and 30 minute presets** for on-demand maintenance.

### Changed
- **LogShed's own tooltips, and less text on every page.** Tooltips match the rest of LogShed, appear at once on hover or Tab, and close with Esc; on a phone a tap opens them on things that are not buttons. How a card or setting works has moved behind a **?** beside its title (point at it, tap it or press Enter on it), and subtitles, notes and empty-page messages are shorter.
- **History is the last tab in Rules & History**, after Alert Rules, Drop Rules and Maintenance, which write to it. The URLs are unchanged.
- **The AI analysis appears as the model writes it.** The Summary, Root Cause Analysis and Actionable Remediation cards fill in as the text arrives, as follow-up replies already did. An answer without those three headings now says why it is shown as one block, and the help of AI System Instructions says which headings make the cards.
- **One model field per AI provider.** Settings > Application has one model per provider, typed or chosen after **Look Up Models**, which no longer shows OpenRouter prices or context sizes. OpenAI-style requests (Google Gemini, OpenAI, OpenRouter and OpenAI-compatible servers) ask for a low reasoning effort, so models that think at length by default stay quick; Claude runs at its defaults.
- **Deleting some of a day's logs gives the disk space back.** Once deletes have left at least a quarter of a day file empty, LogShed compacts it in the background, checking free space first. `logs.db` compacts once by itself when the logs from before 1.4.0 are all gone.
- **The Console loads faster**: the volume chart, log drawer and download dialog load when first opened, nearly halving the JavaScript the page starts with.
- **Seconds in the Console's custom From and To**, so a click on a short volume chart bar shows its exact times.
- **The alert rule form warns when no notification target exists**, with a link to Settings > Notifications.
- **A notification to several targets goes to all of them at once**, so a slow one no longer delays the others.
- **Apprise 2.3**, with more notification services, among them WhatsApp through AWS End User Messaging, Azure Communication Services email (`acs://`) and Instagram direct messages.

### Fixed
- **The Console on phones**: Quick Filters keep their room when a filter is set (the count and Reset move to a row of their own, with a pill per filter that removes it), messages break at spaces so addresses stay whole, and the "New: Log volume chart" notice no longer covers the first log.
- **The Console's live logs match what a reload shows.** A search for an address no longer shows live logs from a host found by its name, and a query read as plain words (`NOT error`, `error OR` while typing) needs every word, as search does.
- **Missed logs no longer show twice** after going back to the Console with the browser's Back button.
- **Docker container logs drop their own leading timestamp and Python logger header** (taking the severity from its level word) when stored, keeping the full line in Raw Container Output. Create Alert Rule and Create Drop Rule start from the whole stored message, so rules match what is stored.
- **Form dialogs ask before throwing away what you typed**: maintenance schedules, host aliases, Docker hosts, notification targets and API tokens, as the rule dialogs already did.
- **Enter ticks the only match in host and app pickers**, such as `filterl` for `filterlog`, instead of doing nothing or adding the typed text.
- **Settings stay in force when the database is briefly unreadable.** LogShed used the environment and defaults for 10 seconds, so trusted proxies, secure cookies, MCP and Docker options could switch off silently. It now keeps the last settings it read and logs a warning.
- **The local Docker host's alias shows when it last logged** in Settings > Sources, instead of never.
- **Nostr notification targets can be saved.** Their secret key was looked up as a host name (and echoed in the error).
- **Console details**: the column headings line up with the checkbox, the search box's `?` and `X` fill its height, and a volume chart bar no longer gets a white box on hover.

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

[2.0.0]: https://github.com/logshed/logshed/compare/v1.5.0...HEAD
[1.5.1]: https://github.com/logshed/logshed/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/logshed/logshed/compare/v1.4.1...v1.5.0
[1.4.1]: https://github.com/logshed/logshed/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/logshed/logshed/compare/v1.3.1...v1.4.0
[1.3.1]: https://github.com/logshed/logshed/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/logshed/logshed/compare/v1.2.1...v1.3.0
[1.2.1]: https://github.com/logshed/logshed/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/logshed/logshed/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/logshed/logshed/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/logshed/logshed/releases/tag/v1.0.0


