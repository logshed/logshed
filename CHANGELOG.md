# Changelog

All notable changes to LogShed will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.0] - Unreleased

### Upgrade Notes

Read these before updating from 1.5.x. If you skip versions, read the notes of each one after yours too: [1.4.0](docs/changelog/1.4.md#upgrade-notes) and 1.5.0, below. The first start backs up your settings, rules and history without the stored logs (`logshed-backup-upgrade-1.5-to-2.0.0-settings-<time>.tar.gz` in `/data/backups/`) and upgrades the database. To be able to go back with your logs, make your own copy first: see [Upgrading and going back](docs/configuration/upgrading.md).

- **Coming from 1.3.0 or older? Do not go back by changing the image tag.** The old version starts on the upgraded database, shows no logs, stores none and can damage it. [Go back with a backup](docs/configuration/upgrading.md#going-back-to-an-older-version) instead.
- **Environment variables now win over settings saved in the web interface.** In 1.5.x the saved value won. Now a variable that is set wins, and the web interface shows that field locked, with a **Locked by** badge naming the variable. At the first start LogShed logs a warning for each variable that overrides a different saved value. To manage a setting in the web interface, remove its variable: the saved value was kept and applies again. `MAX_RETENTION_DAYS` already won in 1.5.x, which also saved its value over the one you chose on the Storage page. If you remove it, set the retention there again (at most 30 days).
- **`DOCKER_HOST`, `ENABLE_DOCKER` and `DOCKER_EXCLUDE_CONTAINERS` now win over Primary Docker's settings** in the same way. In 1.5.x they were read only when the database was created, apart from `ENABLE_DOCKER=false`. `ENABLE_DOCKER=true` therefore turns on a Primary Docker you switched off in Settings > Sources. The example Compose files no longer set `DOCKER_HOST`, since the Docker socket is the default: remove it from yours to change the URL in the web interface.
- **Unraid: clear Internal Log Level to choose it in Settings.** The old template filled `LOGSHED_INTERNAL_LOG_LEVEL` with `WARNING`, which now locks that setting. Unraid adds the renamed `INTERNAL_LOG_LEVEL` beside it, so the container's Edit page shows two **Internal Log Level** fields. Remove the old one and leave the new one empty, or move your value to the new one to keep the level fixed.
- **A blank `LOGSHED_SECRET_KEY` is now ignored.** If yours is set to spaces only, LogShed now uses the key file in `/data` and can no longer read the secrets stored under the blank key. Set a real key or remove the variable, then enter your AI keys, notification URLs, single sign-on client secret and Docker host client keys again.
- **Logs from before 1.4.0 must be kept or deleted.** You have such logs only if you are updating from 1.3.x or older now, or did so more recently than your retention (14 days unless you changed it). If the database still holds any, LogShed stops after the upgrade, sends one notification and **receives no logs until you choose** on its screen. Keeping them (recommended) needs free disk space, and the screen says how much. The upgrade backup does not hold these logs: for a copy, stop the container and copy `/data` before you choose. See [Logs from before 1.4.0](docs/configuration/upgrading.md#logs-from-before-140).
- **The API and MCP refuse a filter they do not know.** `GET /api/v1/logs?app=nginx` used to return every log, because the name is `app_name`. The log and alert history endpoints now answer `422`, and MCP tools an error, with the names they accept. Check your scripts for misspelled or extra parameters. Sending logs is not affected.
- **The legacy MCP SSE transport is gone** (deprecated in 1.5.0). A client that still uses it gets `410 Gone`: point it at Streamable HTTP, `/api/v1/mcp` (`mcp-proxy --transport=streamablehttp` for Claude Desktop). Clients already on Streamable HTTP are not affected, even at the old `/api/v1/mcp/sse` address.
- **Everyone signs in again once,** because session cookies have a new format. API tokens, MCP clients and the Home Assistant integration are not affected, and stored keys and notification URLs keep working.
- **Patterns are mined from the last 7 days after the update.** The new Patterns view groups the stored logs in the background, using at most about half of one CPU core: a second or two for a home lab, and longer for tens of millions of logs. New logs come first. The same happens after restoring a backup without logs.
- **A reverse proxy may now reach LogShed over IPv6.** This matters only on a Docker network with IPv6 turned on (not Docker's default). If `TRUSTED_PROXIES` lists only IPv4 addresses, or you use `TRUST_DOCKER_PROXIES`, LogShed may then see every visitor as the proxy: they share one sign-in limit, and session cookies lose the `Secure` flag. Add the proxy's IPv6 address or network, for example `TRUSTED_PROXIES=172.18.0.5,fd00:5e7:1::5`.
- **Check drop rules that match a timestamp or level word at the start of a line.** When a container line or syslog message starts with its own timestamp, LogShed now stores it without the timestamp, the level word and the process or thread ids: `2026-12-03 11:13:48 WARNING (MainThread) [homeassistant.core] Error: y` becomes `[homeassistant.core] Error: y`. A drop rule whose text looks for `ERROR`, `[warn]` or a date there stops matching new lines: use the rule's severity setting instead. One made from a pattern of older logs says so on the Drop Rules tab, with a button that updates it; one you wrote yourself does not. Alert rules also read the raw line, so they still match, except a regular expression for a syslog message that begins with `^`. The level word now sets the severity, so this line is a warning, where it was an error before. Stored logs do not change, and the raw line keeps the whole text.
- **Reinstall three presets if you use them.** SSH Brute-Force Detection, Docker Healthcheck Noise and DNS Query Chatter have better filters, but installed rules do not change by themselves. Delete the rule and install the preset again. The Presets dialog marks old ones **Older version or edited copy installed**.
- **`curl` is no longer in the image.** If your Compose file has a `healthcheck:` that calls `curl`, remove it to use the image's own, or the container is marked unhealthy. Scripts that run `curl` inside the container must run it from the host.

### Added
- **Log patterns in the Console.** Switch from **Logs** to **Patterns** to see similar lines grouped into one template, with counts, share of traffic, first and last seen times and a small activity chart. Click a pattern to see its logs, or **Drop rule** to stop storing them. Up to 500 patterns per app are kept from the last 7 days.
- **Alerts for new patterns.** The rule type **New Pattern (First Seen on Any Host)** fires when a kind of message appears that LogShed has not seen before, at the severity you choose or worse. Several at once give one alert. `GET /api/v1/system/metrics` reports them as `new_error_patterns`. See [New Pattern rules](docs/rules/alert-rules.md#new-pattern-rules).
- **Single sign-on with OpenID Connect** ([issue 9](https://github.com/logshed/logshed/issues/9)). Sign in through Authelia, Authentik, Pocket ID, Keycloak or another provider, set up in **Settings > Security > Single Sign-On** or with `OIDC_*` variables. You can limit it to certain groups, hide the password form or skip the login page. The admin password stays as the way back in. See [Set up single sign-on](docs/single-sign-on/setup.md).
- **Syslog over TLS** on port 6514, for senders on a VPS, a remote site or a network you do not trust. Set `SYSLOG_TLS_CERT_FILE` and `SYSLOG_TLS_KEY_FILE`; renewed certificates are picked up without a restart. With `SYSLOG_TLS_CLIENT_CA_FILE`, senders must present a client certificate and are named by it, so a device on a changing address keeps its name. Without it, anyone who can reach the port can send. See [Syslog over TLS](docs/guides/syslog-tls.md).
- **Severity rules** ([issue 7](https://github.com/logshed/logshed/issues/7)), for senders that mark routine lines as errors. A rule in **Operations > Severity Rules** changes the severity before drop rules and alert rules run. The Console marks changed logs, and the log drawer shows the severity that was sent. See [Severity rules](docs/rules/severity-rules.md).
- **One host alias for several addresses** ([issue 5](https://github.com/logshed/logshed/issues/5)), so a host that sends from an IPv4 and an IPv6 address is one host. Aliases that already share a name are joined during the upgrade; if their notes differ, only the newest is kept.
- **The web interface, API, MCP and HTTP ingest over IPv6.** The web port listens on IPv6 as well as IPv4 when the container has IPv6.
- **A light theme.** **Settings > Application > Appearance** offers Dark (the default), Light or Follow the device, for each browser.
- **Storage insights.** A new tab on the Storage page charts logs and disk use per day, the busiest hosts, apps and hours, errors per host, and what each drop rule dropped. The retention slider now estimates the disk space it needs, and warns when the disk would fill first.
- **LogShed tells you when it loses logs or something of its own fails.** It writes a line to its own log when logs were lost, and the new alert preset **LogShed's Own Failures** covers that, failed backups, a syslog listener that did not start and old logs that are no longer removed.
- **An ingestion health panel.** Click the rate in the navigation bar for the rate, queue, lost logs and what an amber dot means, on phones too.
- **Preview logs before a targeted delete.** Storage > Log Deletion can list the logs that would be removed.
- **Open a log from another log's Surrounding Context** by clicking its line.
- **A warning when `/data` is on a network share or a FUSE file system,** such as an Unraid user share under `/mnt/user`, where SQLite can corrupt its database.
- **The syslog TCP connection limit per sender is in Settings > Advanced** (default 20).
- **LogShed is also on Docker Hub,** as `logshed/logshed`, with the same images and tags. `ghcr.io/logshed/logshed` stays the recommended address.

### Removed
- **The legacy MCP SSE transport.** See Upgrade Notes.

### Changed
- **The API and MCP refuse a filter they do not know,** instead of answering as if it was not there. A mistyped `session_id` in the MCP tool `disable_maintenance` used to end every maintenance window. See Upgrade Notes.
- **LogShed is now distributed under the GNU AGPL-3.0 instead of the MIT License.** Nothing changes if you run LogShed, at home or at work, and it stays free and open source. Anyone who gives LogShed to others, changed or not, or lets them use a changed version over a network, must offer them the source code under the same terms. Versions 1.x and the 2.0.0 betas up to beta.2 stay available under the MIT License.
- **Rules & History is now Operations,** and lists its rule tabs in the order the rules run: Severity, Drop, Alert. Old `/rules/...` links still work.
- **New navigation.** On wide screens, Settings, Storage and Operations list their sections down the left. On phones, the sections sit just above the bottom bar, and the Console's search row and toolbar are more compact. Public Instance URL is now in Settings > Application, and the reverse proxy settings and admin password are in Settings > Security.
- **Each Settings card has its own Save and Discard,** in place of one bar for the whole page. Leaving with unsaved edits asks first and names the cards.
- **One rule for settings that a variable can also set:** a valid variable, then the saved value, then the default (see Upgrade Notes). A value LogShed cannot use is ignored with a warning. For scripts: `GET /api/settings` names the locked settings in `env_overrides`, which replaces the earlier `*_overridden` fields, and changing a locked setting answers `409 Conflict`. `COOKIE_SECURE=false` now also turns off the setting saved in the web interface.
- **Three variables lose their `LOGSHED_` prefix:** `INTERNAL_LOG_LEVEL`, `AI_TIMEOUT` and `ENABLE_MCP`. The old names still work.
- **The daily digest says what changed:** sources that went quiet, new error patterns, alerts and maintenance windows, or one line when nothing needs a look. The notification's first lines name them, so a phone's lock screen shows what happened. The lists of top error hosts and busiest services are gone. See [Daily digest](docs/rules/daily-digest.md).
- **Cleaner messages from more containers.** LogShed now reads the log formats of Home Assistant, Jellyfin and other Serilog apps, Immich, Spring Boot apps such as UniFi, Vaultwarden and MariaDB, and takes the severity from their level word (see Upgrade Notes). A log that is a JSON object shows its `msg` or `message` in the Console list.
- **One Create Rule from Log button in the log drawer,** with a menu for a drop, alert or severity rule.
- **Alert notifications end with a short "View in LogShed" link** in place of a long address.
- **Rule lists have one header:** export, import and resetting the counters are in its `...` menu.
- **One word for where notifications go:** target. **Target Channel** is now **Notification Target**, and **All Enabled Channels** is **All Enabled Targets**. The API keeps its names.
- **Smaller interface changes.** Clicking the logo on the Console clears its filters, the search help opens when you point at it, schedules use the browser's time picker, the volume chart says **Matching logs** when a time period narrows it, the Docker host dialog warns about an address without mTLS, and icons and Settings cards look the same everywhere.
- **Apprise 2.4,** with more notification services, among them CUPS, CallMeBot, VK, WAHA, Vikunja and WirePusher.
- **Shorter documentation pages,** one per topic, also on a searchable website: [docs.logshed.dev](https://docs.logshed.dev). LogShed's help links open it, and the old addresses still lead to the new pages.

### Fixed

**Lost logs**
- **Short-lived, crashing and very busy containers are logged in full.** LogShed missed the first and last lines of containers that ended quickly, dropped lines when a container wrote to stdout and stderr at once or the clock was set back, and lost lines when containers wrote faster than it could store them. Very long lines no longer have Docker's timestamps inside them or lose their end.
- **Syslog over TCP stores messages that do not end with a newline,** such as everything Python's `SysLogHandler` sends. Messages also wait for room when the queue is full for a moment, instead of being dropped.
- **Logs are no longer lost when a day's log file cannot be opened at first,** most likely just after midnight UTC (since 1.4.0).
- **HTTP ingest accepts messages with unusual line-break characters.** One U+2028, U+2029 or U+0085 made it refuse a whole batch.
- **Logs from Fluent Bit keep their text and time.** HTTP ingest did not read its `log` and `date` fields and stored blank logs. An entry with no text field is now stored as JSON.
- **The Console shows the logs it missed** while its tab was hidden or LogShed restarted, without a reload.

**Deletes and retention**
- **A failed settings read no longer deletes logs you meant to keep.** If the saved retention could not be read, the daily cleanup used 14 days. It now deletes nothing and tries again.
- **A targeted delete removes only what you confirmed.** It no longer takes matching logs that arrive while it runs, and Delete waits for the count of the criteria on screen, so a large delete always asks you to type DELETE.
- **`POST /api/logs/delete` refuses fields it does not know** with `422`. It used to ignore a misspelled filter and delete more than asked.
- **Deleting every log no longer stops part way** with an error.
- **A very large `MAX_RETENTION_DAYS` no longer breaks ingest and cleanup.** Retention is limited to 36,500 days, and two timeouts have limits too.

**Alerts, presets and AI**
- **Two drop presets no longer discard logs you need, and SSH Brute-Force Detection covers OpenSSH 9.8 and later.** Docker Healthcheck Noise also dropped failed checks, and DNS Query Chatter dropped lines of other apps. See Upgrade Notes.
- **Alert presets can be installed as History only before you add a notification target.**
- **ntfy topics, Slack and other services can be added as notification targets.** LogShed took the topic or token in `ntfy://my-topic` or `slack://...` for a server name and refused it.
- **An alert rule made from an error no longer fires on routine lines.** It starts with the log's severity when that is a warning or worse, and the form says when a rule would match everything from that host and app.
- **AI analysis of an alert sends at most 100,000 characters of logs,** so it costs less and no longer fails for its size. A retry for a per-host or per-app alert reads the right logs, and the dialog says when a thinking model is still working.
- **The daily digest's storage change is right again** (since 1.4.0).

**Settings, hosts and the rest**
- **LogShed uses much less memory** after searches and under a steady flow of logs. It could grow to several hundred MB and stay there (since 1.4.0).
- **Importing a configuration file keeps items that share a name.** One of two rules, targets or schedules with the same name was overwritten and lost.
- **`reset-admin` changes the password of the database LogShed uses,** also with `DATA_DIR` or `DB_PATH` set.
- **A faulty custom preset file no longer stops Operations from loading.** It is skipped with a warning that names it.
- **Host names and addresses:** an address written as `::ffff:10.0.0.5` is read as `10.0.0.5`, renaming a host includes the logs arriving at that moment, and multiline logs from two similar IPv6 addresses are no longer mixed.
- **A Docker host you enable shows Connected or Error on its own,** without a reload.
- **Connecting an MCP client no longer fills the container's log** with repeated lines and Docker requests.
- **Leaving Settings with unsaved edits opens the page you asked for.** From API & MCP Access or Advanced, Back or a link to another page ended at Settings > Application.
- **Many smaller display, keyboard and wording fixes,** among them long text in confirmation dialogs, scroll positions, name sorting in filters, nested lists in AI answers, and update checks that did not say why they failed.

### Security
- **A deleted log's words are gone from the files too.** They stayed in that day's search index, so a password that leaked into a log could still be found by reading the raw file. LogShed now removes them in the background right after the delete. Earlier backups, alert history and AI summaries keep their copies ([what a delete does not reach](docs/configuration/data-folder.md#deleting-a-log-that-holds-a-secret)).
- **The Docker image no longer contains `curl`, `gosu`, `pip` or Perl.** `curl` and its libraries brought in nearly half of the vulnerabilities that scanners reported for the image, including 8 of the 10 rated Critical, and `gosu` was built with an old Go version. Perl, which LogShed never used, had the last two rated Critical. Every image is now scanned before it is published, and a Critical or High vulnerability that has a fix stops the release.
- **You can check that an image was built from the public source.** From 2.0.0, GitHub signs a statement for every release image that names the commit it was built from. See [how to verify a release](SECURITY.md#verify-a-release).
- **A blank `LOGSHED_SECRET_KEY` no longer becomes a master key anyone can work out.** Set to spaces only, it was read as an empty passphrase. It now counts as not set (see Upgrade Notes).
- **A planted log line can no longer make an AI answer carry your logs away through a link.** In AI answers, a link that is not in the logs or your instructions is shown as plain text, and images are removed. Alerts with an AI answer turn off link previews on Discord and Telegram.
- **A secret cut in half is no longer shown.** Shortened text in Log Storm alerts, alert history and AI errors could show most of a password or token that sat across the cut. The word at the cut is now left out, also for alerts already in history.
- **Stored secrets and session cookies use AES-256-GCM** in place of Fernet (AES-128). The upgrade re-encrypts stored secrets. One it cannot read is left as it is and named in a warning.
- **Docker hosts warn about certificate keys that may be forgeable.** After the December 2026 NSA advisory, a P-256 or Ed25519 key, or an RSA key under 2048 bits, shows a **Weak key** badge in Settings > Sources. LogShed still connects. See [how to replace the certificates](docs/configuration/docker.md#the-weak-key-badge).
- **An optional `TLS_HYBRID_ONLY` setting refuses classical key exchange,** so every TLS connection uses the hybrid post-quantum X25519MLKEM768 or fails. It stops the update check and older Docker daemons: read [what it affects](docs/configuration/security.md#hybrid-only-key-exchange) first.
- **One crafted log line can no longer stall LogShed.** A 64 KB line of spaces or unfinished terminal codes could stop ingest, the web interface and the API for up to two minutes, or freeze the browser tab that showed it.
- **Log text in alert notifications can no longer carry a hidden link.** A received line such as `[Reset](https://evil.example/login)` was a clickable link in Pushover, Discord, ntfy, Gotify and email. Text from logs is now shown as written.
- **The sign-in limit sees the right visitor address behind HAProxy,** which adds an `X-Forwarded-For` header of its own. LogShed now reads all of them, in order.
- **One IPv6 sender can no longer take every syslog TCP connection.** The addresses of one /64 network share at most half of the total limit (125 of the default 250).

## [1.5.3] - 2026-12-26

Security fixes for the syslog listener and the web server. Update soon, above all if devices or people you do not trust can reach LogShed on your network.

### Security

- **Syslog keeps working after malformed data.** Bad data on one TCP syslog connection now closes that connection only; before, it could stop syslog collection until a restart.
- **Syslog host and app names are cut to 255 characters**, as names sent over HTTP already are, so very long names no longer use up memory and disk space. The raw line keeps the full name.
- **Requests have a size limit.** The web server refuses a request over 1 MiB with `413` instead of reading it into memory. Importing a configuration file, alert rules or drop rules takes up to 10 MiB, and the limits for log ingest (`INGEST_MAX_BODY_BYTES`, 5 MiB by default) and MCP (1 MiB) do not change.

## [1.5.2] - 2026-12-22

### Fixed

- **Delete Selected deletes only the logs it counts.** Ticked logs that had since left the Console's list, such as after it reloaded, were not in the number shown but were deleted too.
- **Download Logs never saves other logs in place of the ticked ones.** If every ticked row left the Console's list while the dialog was open, **Download** saved up to 100,000 of the newest stored logs instead. It is now turned off, and the dialog says why.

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

Now in [docs/changelog/1.4.md](docs/changelog/1.4.md).

## [1.4.0] - 2026-11-30

Now in [docs/changelog/1.4.md](docs/changelog/1.4.md).

## [1.3.1] - 2026-11-12

Now in [docs/changelog/1.3.md](docs/changelog/1.3.md).

## [1.3.0] - 2026-11-09

Now in [docs/changelog/1.3.md](docs/changelog/1.3.md).

## [1.2.1] - 2026-10-08

Now in [docs/changelog/1.2.md](docs/changelog/1.2.md).

## [1.2.0] - 2026-10-07

Now in [docs/changelog/1.2.md](docs/changelog/1.2.md).

## [1.1.0] - 2026-09-16

Now in [docs/changelog/1.1.md](docs/changelog/1.1.md).

## [1.0.0] - 2026-09-08

Now in [docs/changelog/1.0.md](docs/changelog/1.0.md).

[2.0.0]: https://github.com/logshed/logshed/compare/v1.5.0...HEAD
[1.5.3]: https://github.com/logshed/logshed/compare/v1.5.2...v1.5.3
[1.5.2]: https://github.com/logshed/logshed/compare/v1.5.1...v1.5.2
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


