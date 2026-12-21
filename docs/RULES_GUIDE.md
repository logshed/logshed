# LogShed Rules Guide

This guide explains how to configure real-time alert rules and ingestion drop rules in LogShed, details evaluation logic across rule types, and provides practical examples for common homelab monitoring scenarios.

---

## Table of Contents

- [Alert Rules](#alert-rules)
  - [Overview](#overview)
  - [Rule Types](#rule-types)
  - [Form Fields & Configuration](#form-fields--configuration)
  - [Rate Spike & Culprit Analysis](#rate-spike--culprit-analysis)
  - [Quiet Sources](#quiet-sources)
  - [Practical Alert Rule Examples](#practical-alert-rule-examples)
  - [Testing Alert Rules](#testing-alert-rules)
  - [Resetting Counters](#resetting-counters)
  - [Creating an Alert Rule from a Log](#creating-an-alert-rule-from-a-log)
  - [Inspecting an Incident in the Console](#inspecting-an-incident-in-the-console)
- [Ingestion Drop Rules](#drop-rules)
  - [Purpose & Architecture](#purpose--architecture)
  - [Drop Rule Fields & Filtering](#drop-rule-fields--filtering)
  - [Renaming a Host](#renaming-a-host)
  - [Severity Range Handling](#severity-range-handling)
  - [1-Click Creation & Testing](#1-click-creation--testing)
  - [Practical Drop Rule Examples](#practical-drop-rule-examples)
  - [Built-in Presets](#built-in-presets)
  - [Preset Bundles & Sharing](#preset-bundles--sharing)
- [Severity Rules](#severity-rules)
- [Maintenance Windows](#maintenance-windows)
- [Daily Digest](#daily-digest)

---

<a id="alert-rules"></a>
## Alert Rules

### Overview

The LogShed Alert Engine evaluates incoming syslog and container log batches in memory as logs arrive. When log events match your rule criteria and cross configured thresholds, LogShed records an incident in the audit history and dispatches notifications via your configured notification targets (such as Pushover, Discord, Gotify, Telegram, Ntfy, or custom webhooks).

### Rule Types

LogShed provides four rule types. The first three watch the logs that arrive; the fourth, Quiet Source, watches for logs that stop arriving:

- **Threshold (Sliding Window)**:
  - Tracks matching events within a rolling time window (for example, at least 5 events within 60 seconds).
  - Designed for burst detection, repeated failures, denial of service attempts, and rate anomalies.
  - Keeps an in-memory chronological sliding window for evaluation.
  - Displays linked **Threshold Count**, **Window Duration**, and **Count matches** options directly below the Rule Type selector.
  - **Count matches** defaults to **Together (all matching logs)**, or can count separately **Per host**, **Per app**, or **Per host and app**. When grouped, each host or app gets its own sliding window and cooldown (capped at 256 active buckets and 200,000 counted matches per rule, evicting the least-recently-seen bucket when full, so with a very high threshold on many hosts a host that has been quiet a while starts counting again; the cooldowns are kept across restarts, like a rule's own; when more than 10 hosts or apps reach the threshold in the same moment, for example as they come back after a power cut, the first 10 notify and the rest are recorded in History only, without AI, and LogShed logs a warning), notifications name the host/app that fired, and Incident History records it so **Inspect in Console** filters to that source even without AI enrichment.

- **Pattern (Immediate Match)**:
  - Triggers immediately upon a single occurrence of a matching log line (threshold of 1).
  - Designed for high-severity, critical alarms where even a single event demands immediate attention (for example, kernel panics, system halts, or unexpected root logins).

- **Rate Spike (Velocity Detection)**:
  - Detects sudden surges in log velocity measured in logs per second over rolling time windows.
  - Designed for runaway debug loops, broken network equipment packet flooding, and unexpected log storms across your infrastructure.
  - Calculates moving log velocity over the configured window duration without waiting for full window expiration.
  - Fires when the window holds threshold times window duration matching logs (for example, 100 logs/second over 300 seconds fires at 30,000 logs). The matches are counted rather than kept, so every threshold and window the form allows works and memory use does not grow with them.
  - Automatically activates in-memory top-culprit analysis during storm events.

- **Quiet Source (No Logs for a While)**:
  - Fires when a host or app has sent no logs for the window you set (5 minutes to 7 days), for example a router whose syslog forwarding broke after a firmware update, a NAS that is down, or a Docker host that lost its connection.
  - Checked about every 30 seconds, not per log, so it costs nothing as logs arrive. It has no pattern, severity, count, cooldown or AI analysis. See [Quiet Sources](#quiet-sources).

- **New Pattern (First Seen on Any Host)**:
  - Fires when the background pattern miner finds a log pattern LogShed has never seen before, on any host, from the hosts and apps you choose, with a log at the severity or worse (**Error** unless you choose another). One alert lists every new pattern found at once, with its app, hosts and worst severity; Incident History keeps the whole list.
  - Patterns found while LogShed first reads its stored logs (after an upgrade or a restore), and those of a newly added host's or container's app during its first day, do not count. A pattern already known from one host does not fire again when another host logs it.
  - It has no text pattern or count; the cooldown and maintenance windows apply as for other rules (a pattern whose every host is under a targeted maintenance window counts for no rule). With AI enrichment, the patterns (template and one sample line each, redacted) are sent instead of log lines.

### Form Fields & Configuration

When creating or editing an alert rule, you configure the following fields:

#### 1. Rule Name
A clear, descriptive name identifying the alert (for example, `SSH Auth Failure Spike` or `Kernel Panic Detected`). This name appears in notification titles and incident logs.

#### 2. Rule Type
Select between `Threshold (Sliding Window)`, `Pattern (Immediate Match)`, `Rate Spike (Velocity Detection)`, `Quiet Source (No Logs for a While)` or `New Pattern (First Seen on Any Host)`.

#### 3. Target Channel
Select a specific notification target or choose **All Enabled Channels** to broadcast alerts across all active webhooks and endpoints configured in Settings. Choose **None (History only)** for a rule you want on record but not on your phone: each firing is recorded in Incident History as usual (with its AI analysis when the rule has AI enrichment on), but no notification is sent. The rules list shows such a rule's target as **History only**, and the Presets dialog offers the same choice, also before you add a notification target (a preset installed for All Enabled Channels then starts notifying once you add one). For a Quiet Source rule, the recovery checkbox then reads **Also record when logs arrive again**.

#### 4. Host Filter (Optional)
A multi-select dropdown listing the hosts in your logs, as the Console's host list does.
- Pick one or more hosts, or type a name, an IP address or a wildcard pattern such as `192.168.1.*` or `nas*`. Any one of them must match.
- A host matches by its name as the Console shows it (its alias, a Docker host's name, or the name a device sent) or by its IP address, the same way drop rules and maintenance targets match hosts.
- A name that a device reported for itself (shown with a question mark in the Console, and marked "self-reported" in this list) can be sent by any device until you make it that address's alias. The dialog says so under the field. To be sure a rule watches one device, use its IP address, or click **Make it the alias** in the log drawer first.
- If left empty, logs from every host are evaluated.

#### 5. App Filter (Optional)
A multi-select dropdown listing known applications and daemons discovered across your ingested logs.
- You can select one or more specific apps (for example, `sshd`, `nginx`, `docker`).
- You can also enter custom expressions or wildcards if needed.
- If left empty, all ingested logs from any application or service are evaluated.

With both a host filter and an app filter, a log must match both.

#### 6. Severity Filter (Optional)
Restricts rule evaluation to logs at the chosen syslog severity level or more severe (syslog levels 0 to 7, where a lower number is more severe). The dropdown shows each level as, for example, `Warning (4) and more severe`, with `Emergency (0) only` and `Debug (7): every level` at the ends:
- `0 - Emergency`: System unusable
- `1 - Alert`: Action must be taken immediately
- `2 - Critical`: Critical conditions
- `3 - Error`: Error conditions
- `4 - Warning`: Warning conditions
- `5 - Notice`: Normal but significant condition
- `6 - Info`: Informational messages
- `7 - Debug`: Debug-level messages

Choosing `Error (3) and more severe` matches Emergency (0), Alert (1), Critical (2), and Error (3). If left empty, all severity levels are permitted.

#### 7. Match Pattern and "Match as a regular expression"
Text matched against the log message and the raw line, ignoring letter case. The checkbox under the field says how it is read:
- **Plain text** (the checkbox off, the start for a new rule): the text is found anywhere in the message, and every character means itself. `failed password`, `C:\Temp` and `disk (sda)` match exactly those characters.
- **Regular expression** (the checkbox on): `Failed (password|publickey) for .* from (?P<ip>\d+\.\d+\.\d+\.\d+)`. When plain text looks like a regular expression (it has one of `* + ? [ ] ( ) { } ^ $ |`, or a code such as `\d` or `\b`), the dialog offers **Match as a regular expression** under the field.
- Leave the pattern empty or enter `*` to match all log entries satisfying the host, app and severity filters, either way. Saving such a rule asks first (**Drop every log that matches?**, naming the hosts, apps and severity), because it discards everything from them; editing a rule that already had no pattern does not ask again.

**Regular expressions:**
- Backslash codes work as in any regular expression: `\bKilled` matches "Killed" at the start of a word, `error \d+` matches "error " followed by digits, and `foo\.bar` matches a literal dot.
- **To match a literal backslash, write `\\`** (for example `C:\\Temp` to match `C:\Temp`), or match the text as plain text. A single backslash starts an escape code, so `C:\temp` means "C:", a tab and "emp".
- A regular expression is checked for length (at most 1,000 characters) and valid syntax when you save or import the rule: `C:\Temp` as a regular expression is refused because `\T` is not a valid escape. Plain text is never run as a regular expression, so it is not checked.
- Slow patterns are not refused at save time; instead, each match is stopped at the time limit below and a rule that keeps timing out is disabled automatically.

**Rules made before 1.4.0** keep matching as they did: the upgrade sets the checkbox on for each pattern LogShed read as a regular expression (one with any of `* + ? [ ] ( ) { } ^ $ | \`), and off for the rest, including a stored `C:\Temp` that was matched as plain text because it is not a valid regular expression. Rule files exported from 1.3.x, and API requests that leave `is_regex` out, are read the same way.

**Time limit and automatic disabling:** each match attempt is stopped after 50 ms (`USER_REGEX_TIMEOUT_MS`) and counts as no match, with a warning in the LogShed log that names the rule. A rule whose pattern times out 20 times within 5 minutes is **disabled automatically**: it is saved as disabled (it shows as off in the rules list), and LogShed logs an error naming the rule and the reason. Simplify the pattern (for example, anchor it or replace `.*` with a narrower class), then switch the rule on again. This applies to alert rules and to drop rules alike.

#### 8. Threshold Count & Window Duration (seconds)
*Appears when Rule Type is set to Threshold or Rate Spike.*
- **Threshold Count**: Minimum number of matching events (for Threshold rules) or target logs per second (for Rate Spike rules).
- **Window Duration**: Duration in seconds for the sliding time window (for example, `30` or `60` seconds).

#### 9. Cooldown Flap Dampening (seconds)
Defines how long LogShed must suppress duplicate notifications after an alert fires.
- Prevents alert fatigue and notification flood during ongoing incidents.
- For example, a cooldown of `300` seconds ensures you receive one notification immediately when the incident begins, without receiving hundreds of repeat messages while the issue continues.

#### 10. AI Root-Cause Incident Enrichment
When enabled, LogShed automatically masks sensitive data (passwords, tokens, API keys, IPs) from triggering logs and requests root-cause diagnosis from your configured Large Language Model (Gemini, OpenAI, or local Ollama).
- Appends diagnosis summary and root cause insights to the incident record.
- Each log line sent to the model gives its time in UTC and in the server's time zone (`TZ`), so the diagnosis can name both.
- The model gets the AI System Instructions saved in **Settings**, as Analyze with AI does.
- In notification messages, a concise summary is included along with a link to review the full remediation steps in the LogShed UI.
- If the AI provider times out, is overloaded or declines the request, the alert is still sent, and its notification and Incident History say why it has no AI diagnosis. Failed AI alert entries are marked with a red dot beside the **AI Alert** badge in the History list and include a **Retry analysis** button (when AI is enabled in Settings), plus an expandable **Model & Provider Settings** selector so you can retry with a different provider or model without changing global Settings. Retrying rebuilds the rule's matching logs from storage around the trigger time, applies best-effort secret redaction, and replaces the failure details in place.

<a id="quiet-sources"></a>
### Quiet Sources

A Quiet Source rule tells you when a source stops sending logs, which no other rule can: while a device is silent, nothing arrives to match. The preset **A source has sent nothing for 30 minutes** watches every source with one click.

#### What it watches
- **No hosts and no apps:** every host alias (one source per alias name, whichever of its addresses or client certificate names sent last) and every enabled Docker host, as **Settings > Sources** lists them.
- **Hosts:** the aliases and Docker hosts they match, by name, address or an alias's certificate name (wildcards allowed), and any address written out in full that no alias has.
- **Apps:** exact names only (no `*` or `?`). With hosts, each app on each host is a source of its own; without hosts, the app from any host.
- **List sources** in the form shows the sources the rule would watch and when each last sent a log.

When each source last sent a log is what **Settings > Sources** shows. LogShed keeps a last-seen time per app only for apps an enabled Quiet Source rule names, so an app is watched from its first log after the rule is saved.

#### When it fires
- A source counts as quiet once it has sent nothing for the whole window. All sources that go quiet in the same check share one notification and one Incident History entry, so a network outage sends one message, not one per device.
- It fires once per quiet spell, not again until the source has sent logs. With **Tell me when logs arrive again** ticked (the default), a second notice says when its logs arrive again, at most once per quiet spell. Quiet notices count as alert firings; recovery notices do not.
- **Sources already quiet when you save the rule** (longer than its window, such as a device retired long ago) are not alerted: they are watched from their next log. **List sources** marks them "already quiet".
- **After LogShed starts** (a restart or an upgrade), each source gets one full window before it counts as quiet, however long ago its last log was. A notice sent before the restart is not sent again, and its recovery notice still follows.
- **Editing, disabling or enabling a rule** starts it afresh, as when it was saved. Renaming an alias does too, for a rule that names the alias; for a rule without hosts, the renamed source starts afresh under its new name, as does a Docker host whose address or alias you change.
- **When LogShed itself cannot see logs arrive** (storing logs is paused, failing or stuck, the log queue is more than half full, LogShed is starting or in recovery mode, LogShed itself stalled, or the server's clock jumps), no source counts as quiet, and each source gets one more full window afterwards. Your sources do not all alert at once because LogShed was busy.
- **Maintenance windows:** while one covers a source (a window without a target covers every source), it is not reported quiet. When the window ends, the source gets one more full window before it counts as quiet. A recovery notice during a window without a target is recorded in Incident History but not sent, as for other alerts.

#### Choosing the window
Chatty sources (routers, firewalls, Docker hosts) suit a short window such as 15 or 30 minutes. A device that logs only a few times a day needs a window longer than its quietest normal gap, or it will alert on ordinary quiet.

### Rate Spike & Culprit Analysis

When a rate spike or log storm occurs, diagnosing which container, virtual machine, or script went wild can be tedious. LogShed solves this with zero disk I/O overhead using in-memory culprit frequency analysis.

#### How It Works
- While counting a rate rule's matches, the alert engine keeps frequency counters for their apps, hosts and message starts, plus the newest 50 matches. A storm of any size uses the same small amount of memory.
- When the rule fires, it calculates:
  - **Top Service / Container**: Identifies the primary offending service and its percentage share of total burst volume (for example, `unbound (1820/2000, 91%)`).
  - **Top Originating Host**: Pinpoints the host IP or alias producing the surge.
  - **Repeated Message Signature**: Isolates the most frequent repeating message pattern causing the storm.
- The figures cover every match in the window. Each span of a sixtieth of the window counts at most 100 different apps, hosts and message starts (further ones in that span are left out of the figures, but not out of the rate), and they may include matches from up to a sixtieth of a window before it. The notification sample is the newest match of the top service, and AI enrichment reads the newest 50 matches.
- This attribution is immediately embedded into the alert notification payload sent to your mobile phone or chat channel, giving you immediate clarity on which container or daemon to check without having to query the database.

#### Canary Preset Example: Log Storm Detection
LogShed includes a built-in canary alert preset based on `alert_log_storm.json`:
- **Preset Identifier**: `log_storm_detection`
- **Rule Type**: `Rate Spike (Velocity Detection)`
- **Threshold**: `100` logs/second
- **Window Duration**: `30` seconds
- **Cooldown**: `900` seconds (15 minutes)
- **AI Enrichment**: Enabled
- **Action**: Fires when overall incoming log volume crosses 100 logs/second over a 30-second window, reporting culprit services, volume percentages, and recommended diagnostic steps.

---

### Practical Alert Rule Examples

#### Example 1: SSH Brute Force Infiltration Spike
- **Rule Type**: `Threshold (Sliding Window)`
- **Threshold Count**: `5`
- **Window Duration**: `60` seconds
- **App Filter**: `sshd`
- **Match Pattern**: `Failed password|authentication failure`
- **Cooldown**: `300` seconds
- **AI Enrichment**: Enabled
- **Use Case**: Detects credential stuffing or brute force SSH password attacks from external IP addresses.

#### Example 2: Web Server 5xx Outage Burst
- **Rule Type**: `Threshold (Sliding Window)`
- **Threshold Count**: `10`
- **Window Duration**: `30` seconds
- **App Filter**: `nginx`, `caddy`, `traefik`
- **Match Pattern**: `HTTP/[12]\.[01]" 50[0-9]`
- **Cooldown**: `180` seconds
- **AI Enrichment**: Enabled
- **Use Case**: Alerts when backend microservices or database connections begin failing and serving 500-series server errors to clients.

#### Example 3: Kernel Panic or Hardware Failure
- **Rule Type**: `Pattern (Immediate Match)`
- **Severity Filter**: `Critical (2) and more severe`
- **Match Pattern**: `Kernel panic|Out of memory|Hardware Error|machine check`
- **Cooldown**: `60` seconds
- **AI Enrichment**: Enabled
- **Use Case**: Instantly notifies systems administrators of operating system kernel crashes, hardware faults, or out-of-memory kernel kills.

#### Example 4: Sudo Elevation Alarm
- **Rule Type**: `Pattern (Immediate Match)`
- **App Filter**: `sudo`
- **Match Pattern**: `COMMAND=/bin/su|NOT in sudoers`
- **Cooldown**: `30` seconds
- **AI Enrichment**: Disabled
- **Use Case**: Security audit alarm for unexpected root escalation attempts or sudo use that was not approved.

---

### Testing Alert Rules

Use the **Test Rule** button on any configured rule to open the dry-run tester. Enter sample log messages to verify that your regular expression or substring matches as expected and confirm that offending IP addresses are parsed correctly before activating rules in production.

To see how often a rule would have matched real logs, click **Check last 24h** in the rule dialog while you write it. LogShed runs the rule's own matching (its filters and pattern, exactly as a saved rule matches) over the logs stored in the last 24 hours, newest first, and shows how many matched with the newest five. It counts single logs: a threshold rule fires only when enough of them fall inside its window, and cooldowns and maintenance windows are not applied, so the rule alerts less often than the count suggests. On a busy server the check stops after 200,000 logs or 5 seconds and says how far back it reached. One check runs at a time.

### Resetting Counters

Each alert rule counts how often it fired ("Fired 3x" in the list), and each drop rule how many logs it dropped. To start a count again:

- **One rule:** open it with Edit and click **Reset counter to 0**. The editor stays open, and the count shows 0 at once.
- **Every rule:** open the **More actions** (`...`) menu at the top of the Alert Rules, Drop Rules or Severity Rules tab and choose **Reset all counters**. A dialog says how many rules and what total it clears before anything changes.

A reset sets only the count to 0: an alert rule keeps its "Last triggered" time and its incidents in Alert History, and the next firing (or dropped log) counts from 1. Changing a drop rule's host, app, pattern or severity also resets its counter, since the old count no longer describes it.

### Creating an Alert Rule from a Log

In the Console, click a log entry to open the Log Detail drawer, then click **Create Rule from Log** and choose **Alert Rule**. A new rule dialog opens on top of the drawer, starting with:
- the name `Alert on <app>` (or `Alert on <host>` for a log with no app), the log's host in the Host Filter (its name as the Console shows it, or its IP address when it has none), and the log's app in the App Filter (when LogShed has seen that app before);
- an empty Severity Filter and Match Pattern;
- a **From log** box under the Match Pattern field with the whole stored log message (a copy: editing it changes nothing). Select the part you want to match and click **Use selection as pattern**: it becomes the Match Pattern, as written for plain text, or escaped (so every character means itself) when **Match as a regular expression** is ticked. Ticking or unticking the box afterwards rewrites the pattern to match the same text, until you edit it. Colour codes are stripped from the box, so select text that has none inside it.

Remove the host from the Host Filter to watch the app on every host. Saving or closing the dialog takes you back to the same log in the drawer; the new rule is listed in **Operations > Alert Rules**.

### Inspecting an Incident in the Console

In **Operations > History**, open an alert raised by a rule and click **Inspect in Console** (or **View in Console** next to the triggering log snippet). The Console opens on the alert's host, from 1 minute before the alert (or the rule's window, when that is longer and the rule still exists) to 1 minute after it, scrolled to the log that triggered the alert, which is highlighted in amber. Alerts recorded before LogShed kept that log open the same range without a highlight. You can widen the range with the time pickers. **Same app only** also filters to the alert's app. Daily Digest and On-Demand Analysis items have no Console link.

---

<a id="drop-rules"></a>
## Ingestion Drop Rules

### Purpose & Architecture

In any homelab environment, certain daemons and containers produce overwhelming chatter: routine cron triggers every minute, periodic container health check pings every 10 seconds, or web crawler vulnerability scans hitting 404s.

Ingestion Drop Rules evaluate incoming syslog and container logs **in memory** before SQLite database persistence and FTS5 full-text indexing:
- **Zero Disk Write Overhead**: Dropped logs never hit disk, saving SSD write cycles and keeping SQLite database files lean.
- **Index Protection**: Prevents full-text search indexes from bloating with repetitive noise.
- **Accurate Live Counters**: LogShed maintains in-memory drop counters for each active rule, flushing aggregate counts periodically to SQLite so you can see exactly how many log lines each rule has filtered. See [Resetting Counters](#resetting-counters) to start a count again.

### Drop Rule Fields & Filtering

When creating or editing a drop rule, you configure:

| Field | Description | Purpose |
|---|---|---|
| **Rule Name** | Friendly identifier for the rule | Appears in the Drop Rules table and statistics cards |
| **Hosts or IPs** | Filter by originating hosts or IPs | Pick hosts from the list or type patterns with wildcards (for example, `192.168.1.*` or `router-*`). A log matches when any one of them matches its alias or IP. Optional if App or Message is set |
| **Apps or Containers** | Filter by application or container names | Pick apps from the list or type patterns with wildcards (for example, `CRON`, `systemd*`, or `traefik`). A log matches when any one of them matches. Optional if Host or Message is set |
| **Message Pattern** | Keyword substring or regular expression | Matches log payload. Can be a case-insensitive substring or regex. Enter `*` to match all messages |
| **Regex Toggle** | Regular expression parsing toggle | Enables safe regex evaluation when checked (with a 50 ms limit per match; a rule that times out 20 times in 5 minutes is disabled automatically, see the alert rule notes above), or fast case-insensitive substring matching when unchecked. With the toggle on, write `\\` for a literal backslash |
| **Severity Range** | Drop only logs at this level or less severe | Preserves critical entries while discarding routine chatter (detailed below) |

When a rule has both hosts and apps, a log must match one of the hosts and one of the apps. One rule for `cron, sshd, systemd-logind` replaces three rules with the same message pattern. The rule stores each list as one comma-separated field (`cron, sshd, systemd-logind`, up to 255 characters), which is also how it appears in exports and in the API. Leave a list empty to match every host or app.

LogShed 1.3.0 and earlier read such a list as one name, so after going back to 1.3.0 a rule with several hosts or apps matches nothing until you edit it.

### Renaming a Host

When you rename a syslog host alias or a Docker host alias under Settings > Sources, LogShed updates what names the host by its old alias, so it keeps matching the host's new logs. Deleting a syslog host alias works the same way, with the host's IP address as the new name, because its logs show the IP again:
- drop rules, severity rules and alert rules that list the old alias exactly (any letter case) among their hosts; only that entry changes,
- running maintenance windows and maintenance schedules aimed at the host,
- saved views that filter on the host.

Some things are not changed:
- **Wildcard patterns** such as `nas*`: check that they still fit the new name.
- **A name another host still uses:** while another syslog host or Docker host has the old alias, the rules and views keep it, because it still matches that host.
- **A host's first alias:** until a host has an alias, its logs carry the host name it sends (or its IP), and a rule written against that name stops matching once you give the host an alias. Write such rules with the host's IP address, which an alias does not change, or edit them after adding the alias. A rule that names the IP keeps matching after you add an alias, and the drop rule dialog shows the link: in the host list each alias shows its IP, and an IP that has an alias shows that alias, with a note under the field.

Links and bookmarks with the old name in them are not changed.

### Severity Range Handling

The **Severity Range** allows conditional filtering based on standard syslog severity levels (0 = Emergency to 7 = Debug).

LogShed drops matching logs only if their severity is the selected level or less severe (a higher number is less severe). The dropdown shows each level as, for example, `Info (6) and less severe`, and `Debug (7) only` for debug logs alone:
- If Severity Range is set to `Info (6) and less severe`, LogShed will drop logs matching the criteria if they are `6 - Info` or `7 - Debug`.
- If an application generates an unexpected `3 - Error` or `4 - Warning` matching the same pattern, LogShed **preserves** the log and writes it to SQLite, ensuring critical failures are never missed.
- If Severity Range is left unset, all logs matching the pattern are dropped regardless of severity.

### 1-Click Creation & Testing

LogShed makes rule creation effortless:

1. **1-Click Creation from Log Detail**:
   - While browsing the live stream or search results, click any log entry to open the Log Detail modal.
   - Click **Create Rule from Log** in the action bar and choose **Drop Rule**.
   - LogShed fills in a rule name, the host (its alias, or the IP when the host has no alias), the app name and the log message as the Console row shows it, without a leading level or time; the tester's **Sample Log Message** gets the whole stored line. Shorten the message to the part that repeats: while the pattern is still the filled-in line, a tip suggests removing the numbers, times or IDs that change between lines. Or select that part in the tester's **Sample Log Message** box and click **Use selection as pattern**. A drop rule's plain text reads `*` and `?` as wildcards, so a selection holding either is put in as an escaped regular expression (the Regular Expression box is ticked), and it matches only that text.

2. **From a log pattern**:
   - In the Console, switch to **Patterns** and click **Drop rule** on a pattern. The dialog shows the pattern itself as the rule's **Log Pattern**, such as `Downloading Poster for <*> [<**>] <*>`: each `<*>` matches one word that changes (a number, an address, an ID), and `<**>` matches several words (a title in brackets, a quoted JSON value, a file path with spaces in it, or a title that differs between lines with the same words around it). The rule drops lines with that shape from start to end, and nothing longer (for a very long line, whose pattern keeps only its first 80 words, the rule matches lines that start that way).
   - The rule is stored as the regular expression made from the pattern; **View regex** shows it. **Edit expression** shows it in the Message Pattern box to change it: saving a changed expression (or one made with **Use selection as pattern**) turns the rule into an ordinary regular expression or text rule, and **Revert to log pattern** before saving puts the pattern back.
   - In the Drop Rules list such a rule shows its pattern with a **LOG PATTERN** badge; point at the pattern to read it in full. The regular expression is under **View regex** in the rule's dialog.

3. **Dry-Run Test Simulation**:
   - Inside the drop rule creation modal, use the integrated test simulator before saving.
   - Enter a sample log message, test against candidate app names or severities, and receive instant feedback confirming whether the entry would be dropped or kept.
   - Click **Check last 24h** to see how many logs stored in the last 24 hours the rule would have dropped, with the newest five (on a busy server, the newest 200,000 logs or what 5 seconds allow). Only stored logs can be counted: logs that a drop rule already discarded are not, so after you save a rule its own matches no longer appear.

### Practical Drop Rule Examples

#### Example 1: Docker Container Healthcheck Noise
- **Rule Name**: `Docker Healthcheck Noise`
- **App Pattern**: `*` (or leave empty)
- **Message Pattern**: `healthcheck|health_status`
- **Regex**: Enabled
- **Severity Range**: None
- **Use Case**: Eliminates repetitive internal healthcheck pings from containers like Pi-hole, Vaultwarden, or custom web services that pollute logs every few seconds.

#### Example 2: Routine CRON Chatter
- **Rule Name**: `Routine CRON Noise`
- **App Pattern**: `CRON`
- **Message Pattern**: `CMD|RELOAD|STARTUP`
- **Regex**: Enabled
- **Severity Range**: `Info (6) and less severe`
- **Use Case**: Silences routine minute-by-minute cron job execution records while preserving any cron error outputs (`3 - Error`).

#### Example 3: Systemd User Session Chatter
- **Rule Name**: `Systemd Session Chatter`
- **App Pattern**: `systemd*`
- **Message Pattern**: `pam_unix(systemd-user:session): session opened|session closed`
- **Regex**: Enabled
- **Severity Range**: None
- **Use Case**: Strips out Linux PAM session open and close messages triggered by monitoring scripts and automated background jobs.

#### Example 4: Web Crawler 404 Probes
- **Rule Name**: `Web Crawler 404 Probes`
- **App Pattern**: `nginx` (or `traefik`, `caddy`)
- **Message Pattern**: `"(GET|POST) /(wp-admin|\.env|xmlrpc\.php|phpmyadmin).* 404`
- **Regex**: Enabled
- **Severity Range**: None
- **Use Case**: Prevents public-facing reverse proxy search indexes from being inundated by automated bot vulnerability scans.

### Built-in Presets

**Presets** on the Alert Rules and Drop Rules tabs (or **Browse Presets** inside the **More actions** menu on phones) opens a library of ready-made rules. Choose a category to show only its presets, then **Install Rule** to add one as a normal rule that you can edit, test or delete. Installing a preset again adds a second copy. Each preset is tested against sample lines in its tools' own formats, and a drop preset with a severity range never drops a warning or an error.

Most presets match on the message, not the app name, because app and container names differ between installs. Check a preset with **Test rule** on your own logs before you rely on it.

#### Alert presets

| Preset | Category | What it catches | What to adjust |
|---|---|---|---|
| **Certificate Renewal Failures** (`cert_renewal_failure`) | Security | Catches failed certificate renewals from certbot, acme.sh, Traefik and Caddy. These tools retry for days before a certificate expires, so it alerts at most every 6 hours. | None usually. |
| **Fail2ban Ban Wave** (`fail2ban_bans`) | Security | Alerts when fail2ban bans 5 or more addresses within 10 minutes, in any jail. Bans restored after a fail2ban restart are not counted. Lower the threshold to 1 to hear about every ban. | Set the threshold to 1 for every ban, or raise it on a busy host. |
| **Web Proxy 401/403 Auth Flood** (`proxy_auth_flood`) | Security | Detects high-volume bursts of 401 Unauthorized and 403 Forbidden responses from proxies. | Raise the threshold if a login page sees many failed logins. |
| **SSH Brute-Force Detection** (`ssh_bruteforce`) | Security | Detects repeated failed SSH authentication attempts from offending IP addresses. | Raise the threshold on a host exposed to the internet. |
| **Sudo Privilege Escalation** (`sudo_escalation`) | Security | Detects execution of commands run with elevated root privileges via sudo. | Set an app filter or a longer cooldown if scripts run sudo often. |
| **Disk Health Warning (SMART)** (`disk_smart_failure`) | Storage and disks | Catches smartd reports of a failing disk: a failed health self-check, a failed attribute, pending or offline uncorrectable sectors, a change in the reallocated or pending sector attributes, and new self-test or ATA errors. Needs smartd running on the host. Disks behind some RAID controllers report nothing to smartd. | Pending sectors repeat at every smartd check, so the cooldown is 6 hours. |
| **Filesystem and Disk I/O Errors** (`filesystem_errors`) | Storage and disks | Catches kernel errors from EXT4, XFS and Btrfs and block layer I/O errors (Buffer I/O error, I/O error on a sector). A failing disk logs many of these at once, so it alerts at most every 30 minutes. | None usually. |
| **Software RAID Degraded (mdadm)** (`mdadm_degraded`) | Storage and disks | Catches mdadm monitor events for a degraded array, a failed member or spare and a vanished device, and the kernel's disk failure notice for md arrays. Needs mdadm --monitor (enabled by most distributions). | None usually. |
| **ZFS Pool Errors** (`zfs_pool_errors`) | Storage and disks | Catches ZFS event daemon (zed) lines for checksum, I/O and data errors and for a device going DEGRADED, FAULTED, REMOVED or UNAVAIL. Needs zed with its syslog script (the default). Repeated errors on one pool alert once an hour. | None usually; a scrub that finds errors alerts too. |
| **Backup Failures** (`backup_failure`) | Backups | Catches failed Proxmox VE backups (vzdump, including jobs to Proxmox Backup Server), borg runs that end with an error (only with --show-rc), and common restic failures (wrong password, repository not found or locked). Tools that do not write to syslog or Docker logs, such as Duplicati, are not covered. | Add your backup tool's own failure text to the pattern. |
| **UPS On Battery or Low Battery** (`ups_power`) | Power | Catches apcupsd and NUT (upsmon) notices for a power failure, running on battery, a low or exhausted battery, a battery that needs replacing and lost communication with the UPS. Power coming back is not matched. | Lengthen the cooldown if the power flickers often. |
| **Gateway Down or Packet Loss** (`wan_gateway_alarm`) | Network | Catches dpinger gateway alarms on OPNsense and pfSense (high latency or packet loss) and gateways dropped from a gateway group. A gateway coming back is not matched. | Raise dpinger's alarm thresholds on the firewall if a busy link alarms often. |
| **Proxmox Cluster Trouble** (`proxmox_cluster`) | VMs and containers | Catches corosync link loss, a node losing quorum, a lost cluster member and HA fencing in a Proxmox VE cluster. A single-node install never logs these. | None usually. |
| **Critical or Worse** (`critical_severity`) | System | Alerts on any log at Critical (2), Alert (1) or Emergency (0) severity, from any app. Some apps log routine messages as critical: add a drop rule for those, or raise the bar to Alert (1). | Raise the severity to Alert (1), or drop the apps that log routine lines as critical. |
| **Hardware Errors (MCE, ECC, PCIe)** (`hardware_errors`) | System | Catches machine check exceptions, corrected and uncorrected ECC memory errors (EDAC) and uncorrected PCIe errors (AER). Corrected PCIe errors are not matched. | None usually. |
| **Log Storm & Rate Spike Detection** (`log_storm_detection`) | System | Alerts when incoming log volume exceeds 100 logs/second over 30s and identifies culprit services. | Raise the rate on a busy install. |
| **LogShed's Own Failures** (`logshed_failures`) | System | Catches LogShed's own lines that mean a missed backup or lost logs: a failed scheduled backup, received logs lost because LogShed could not keep up or store them (`LogShed lost <n> logs in the last <m> minutes`, written once a minute while it happens), a syslog server that failed to start (the TLS listener too), old logs no longer being removed, and a [syslog TLS certificate](SENDING_LOGS.md#certificate-expiry-and-the-health-panel) that expires within 14 days (once a day), has expired or whose renewal could not be loaded. Watches lines from 127.0.0.1, where LogShed's own lines come from, and needs **Settings > Internal Log Severity Threshold** at Warning (the default), Info or Debug. Alerts at most once an hour. Failed notification sends are left out: a send that fails cannot report itself. | None usually. |
| **Kernel Out-Of-Memory (OOM) Kill** (`oom_killer`) | System | Detects Linux kernel out-of-memory killer invocations and terminated container tasks. | None usually. |
| **Program Crashes (Segfaults)** (`segfault`) | System | Catches kernel reports of a program crashing with a segmentation fault or general protection fault. A crash loop alerts at most every 30 minutes. | Add an app filter to watch only some programs. |
| **Systemd Unit Failed** (`systemd_unit_failed`) | System | Catches systemd units (services, mounts, timers, sockets) entering the failed state. Containers without systemd never log this. | None usually. |
| **CPU or Disk Overheating** (`temperature_warning`) | System | Catches the kernel's CPU throttling notices and smartd disk temperature limits (smartd needs a limit set with -W). Alerts at most once an hour. | None usually. |

#### Drop presets

| Preset | Category | What it catches | What to adjust |
|---|---|---|---|
| **SMART Attribute Changes** (`smartd_attribute_chatter`) | Storage and disks | Drops smartd notices of routine SMART attributes changing: temperature, read and seek error rates, ECC recovered, spin-up time, hours, load cycles and wear. Changes to every other attribute, including reallocated, pending and uncorrectable sectors, are kept. | None usually. |
| **DNS Query Chatter** (`dns_query_chatter`) | Network | Drops the per-query lines of dnsmasq and Pi-hole (query, forwarded, reply, cached). Blocked queries (gravity blocked) and warnings are kept. | None usually. |
| **Firewall Pass Entries** (`firewall_pass`) | Network | Drops OPNsense and pfSense firewall log (filterlog) lines for passed traffic. Blocked and rejected traffic is kept. | None usually. |
| **Health and Metrics Endpoint Requests** (`health_endpoint_access`) | Network | Drops successful (2xx) GET and HEAD requests to /health, /healthz, /healthcheck, /ping, /metrics, /ready, /readyz and /livez in nginx, Apache, Traefik (common log format) and Caddy (JSON) access logs. Failing health checks are kept. | Add your own health paths to the pattern. |
| **Docker Healthcheck Noise** (`docker_healthcheck`) | VMs and containers | Filters repetitive container health checks and status probe messages. | None usually. |
| **Proxmox Worker and Status Chatter** (`proxmox_status_chatter`) | VMs and containers | Drops Proxmox VE daemon worker restarts (worker started, finished, starting workers) and pvestatd's status update time notices. A status update time line means a status cycle took over 5 seconds, often slow storage: leave this preset off while you look into that. | Leave it off while you look into slow storage. |
| **Routine CRON Noise** (`cron_noise`) | System | Filters routine CRON execution and service reload notices. | None usually. |
| **Rsyslog MARK Lines** (`rsyslog_mark`) | System | Drops the -- MARK -- lines that rsyslog and syslogd write at a fixed interval to show they are alive. | None usually. |
| **Systemd Session Chatter** (`systemd_session`) | System | Filters routine systemd PAM user session opened and closed logs. | None usually. |
| **Systemd Timer and Slice Chatter** (`systemd_timer_chatter`) | System | Drops systemd's routine lines for user slices and sessions being created and removed, timer jobs finishing, units stopping cleanly (Deactivated successfully) and CPU time used. Failures and units starting are kept. | None usually. |
| **Radarr and Sonarr Refresh Chatter** (`arr_chatter`) | Apps | Drops the routine library refresh lines of Radarr, Sonarr, Lidarr and Readarr: updating info, scanning disk, and finding no existing metadata, subtitle or extra files. Matched on the message, so it works whatever the containers are called. | None usually. |
| **Home Assistant Custom Integration Warnings** (`ha_custom_integration`) | Apps | Drops the warning Home Assistant logs at every start for each custom integration (for example those installed with HACS): "We found a custom integration ... which has not been tested by Home Assistant". | None usually. |

#### Your own presets

JSON files in `/data/presets/alerts/` and `/data/presets/drops/` appear in the same libraries, marked **Custom**. A file with the `id` of a built-in preset replaces it. Give a file a `category` to list it under one of the categories above, or a new one; without it, the preset is listed under **Other**. An alert preset may set `filter_host` (host names or addresses, separated by commas, `*` allowed) to watch only those hosts, as **LogShed's Own Failures** does with `127.0.0.1`.

### Preset Bundles & Sharing

- **JSON Export & Import**: Export all configured drop rules as a clean, human-readable JSON bundle. Import rules across multiple LogShed instances with automatic conflict resolution and deduplication.

<a id="severity-rules"></a>
## Severity Rules

Some senders mark lines with a severity their text does not mean: an OpenWrt router sends many routine messages as errors (`<27>... collectd[10565]: plugin_load: plugin "rrdtool" successfully loaded.` arrives as Error), apcupsd sends `UPS Self Test completed: Battery OK` as Alert, and Supervisor writes `[CRIT]` before a warning about its own settings. A severity rule stores such lines with the severity they mean, so they stop raising alerts and showing red in the Console.

Severity rules are under **Operations > Severity Rules**.

| Field | Description |
|---|---|
| **Rule Name** | Optional. Left empty, the name is the apps (or hosts) and the new severity, for example `apcupsd as Info`. |
| **Hosts or IPs**, **Apps or Containers** | As for drop rules: lists of names or patterns with `*` and `?`; a line matches when any host and any app match. |
| **Message Pattern** | Optional text the message must contain (case-insensitive), with `*` and `?` as wildcards, or a regular expression with the regex box ticked (same time limit and automatic disabling as drop rules). Empty matches every line from the hosts and apps. |
| **Only When Sent As** | Optional. Match only lines that arrive with this severity, for example Error (3) for the router above, so a real Critical from the same app is left alone. |
| **Store As** | The severity a matching line is stored with. |

A rule must name at least a host, an app, a message pattern or a sent severity, and Only When Sent As cannot equal Store As.

**From a log.** In the Console, click a log entry, then **Create Rule from Log** and **Severity Rule**. The dialog starts with the log's host and app, its message (as for a drop rule) and Only When Sent As set to the severity the line arrived with; choose the severity to store it as. When a severity rule already changed that line, the option reads **Modify Severity Rule** and opens that rule instead.

**How they run.** Severity rules run on every received line (syslog, Docker, the HTTP ingest API and LogShed's own lines) before the drop rules. The first enabled rule in the list that matches decides; drag rules, or use their arrows, to change the order. The new severity is what everything after them sees: drop rules' severity range, alert rules, the Console, the live stream, search and the daily digest. A line that is really an alert, such as `UPS battery failed` from apcupsd, is not changed by a rule for `Self Test completed`.

**Sent as.** In the Console list, a row whose severity was rewritten shows a small corner marker on its severity badge (hovering it names the original severity; you can hide these markers under **Settings > Application > Appearance**). The log drawer always shows `Sent as Alert (1)` beside the severity badge when a rule changed a line's severity. LogShed reads this from the stored raw line (the syslog priority, or the level word in a container line), so it is shown for syslog and Docker lines, while an enabled rule still matches the line as sent and gives it its stored severity. Lines from the HTTP ingest API, LogShed's own lines and lines merged from several (a traceback) do not show it.

**What does not change.** A rule changes lines that arrive after it is saved; logs already stored keep their severity, and deleting or editing a rule does not change them back. Each rule counts the lines it changed (reset with **Reset all counters** in the **More actions** menu, as for drop rules). **Check last 24h** counts stored logs the rule would have matched, compared with the severity they were stored with.

Severity rules are exported and imported like drop rules (**Export all rules** and **Import rules (JSON)** in the **More actions** menu, and one rule at a time), and are part of the configuration file under **Settings > Advanced > Configuration Export & Import**.

<a id="maintenance-windows"></a>
## Maintenance Windows

**Operations > Maintenance** holds back alerts while you work on a machine: start a window on demand (for 1, 4, 8 or 24 hours, or until a time you choose) or on a daily, weekly or monthly schedule. Home Assistant, the REST API (`POST /api/v1/maintenance/enable`) and MCP start the same windows.

Each window can optionally target a **Host**, an **App**, or both:
- **No target**: every alert notification is held back while the window runs (alerts are still recorded in History).
- **Targeted (host, app or both)**: only the target is covered. Its logs are stored and shown as usual, but count towards no alert rule, and every other alert is sent. A rule that watches several hosts then fires only on what the other hosts send.

The host matches a log's name as the Console shows it or its IP address, and the host and app can be patterns such as `nas*` or `192.168.1.*`. With both, a log must match both. Logs are always stored during maintenance windows; use drop rules to discard recurring noisy logs permanently. API and MCP callers that still pass `log_handling: "drop_errors"` keep working and are applied as `silence_alerts`.

While any window without a target runs, every notification is held back, whatever other windows run beside it. Schedules saved before LogShed 1.4.0 have no mode or target, so they silence every alert notification as they did. A session started with a target before the upgrade, and still running after it, covers only its target from then on.

<a id="daily-digest"></a>
## Daily Digest

LogShed can send a daily 24-hour roll-up of what changed across your logs, without calling an AI model. Configure it under **Settings > Application > Daily Digest** (below **Notification Targets**). Every digest is also recorded under **Operations > History**.

**What the digest includes.** Each section appears only when it has entries, with its total count in the heading and up to 3 rows listed (followed by `and N more`) so notification services with short message limits (such as Pushover's 1,024-character cap) do not cut off the summary or link:

- **Quiet sources**: sources currently past their quiet-source alert window, with each source's last log time (or `no logs seen yet`).
- **New error patterns**: log patterns with an Error or worse log first seen in the last 24 hours, listing the 3 newest with their app, worst severity and redacted template (cut to 60 characters at a word break; extra patterns add `(Console > Patterns, New)`, where you can sort **Console > Patterns** by **Newest first**).
- **Alerts fired**: alert rule firings in the last 24 hours grouped by rule name (most frequent first), leaving out quiet-source recovery records, daily digests, on-demand AI analyses and maintenance records.
- **Maintenance windows**: windows that ran during the last 24 hours, with their scope (if targeted) and start and end times (or `still running`).
- **Console link**: in push notifications (when **Public Instance URL** is set under **Settings > Application**), `Link to LogShed (Last 24h, Error+)` sits right after the opening one-line summary so truncation never drops it. Clicking it opens the Console filtered to the last 24 hours and Error or worse. Digest rows in **History** omit this link.
- **24-hour totals**: a closing line gives the total logs received, the count of errors or worse (severity 3 or lower) and the change in storage (the database and its day files) over the last 24 hours (for example, `Last 24h: 5,000 logs, 12 errors or worse, storage +1.2 MB.`).

**All-clear days and source changes.** When there are no quiet sources, no new error patterns and no alerts fired (and at least one log arrived), one summary line replaces those three sections: `N sources logged, no new error patterns.` (counting each host and Docker app that logged in the last 24 hours). Any maintenance windows that ran still appear below it. If no logs arrived at all, the summary reads `No logs received in the last 24 hours.`.

On an all-clear day, LogShed can also compare reporting sources against the previous 24-hour window, adding the count difference to the summary line (for example, `28 sources logged (5 fewer than the day before), no new error patterns.`) and listing **Stopped logging since the day before** and **Started logging since the day before** below the Console link (each capped at 3 names, then `and N more`). These day-before comparisons appear only when all three conditions hold:

1. **It is an all-clear day**: no quiet sources, no new error patterns and no alerts fired. When something needs attention, those sections and your quiet-source rules take priority, so the started and stopped lists are left out.
2. **The set of reporting sources changed**: compared with the previous 24-hour window, at least one source stopped logging or a new source started. If the exact same sources logged both days, only the source count is shown (`N sources logged, no new error patterns.`). If the total count stays the same because some sources stopped while the same number started, the summary line omits the count difference while the **Stopped logging** and **Started logging** lists still appear.
3. **At least 48 hours of stored logs**: LogShed holds at least one log older than the start of the previous 24-hour window (48 hours ago), and at least one source logged in that earlier 24-hour window. During a new install's first two days, the earlier 24-hour window is incomplete, so no day-before difference or started/stopped lists are shown and only the source count appears.

An all-clear count does not guarantee every expected host reported: a host without a quiet-source alert rule simply drops out of the count (and appears under **Stopped logging since the day before** once 48 hours of logs are stored).

**Scheduling and delivery.** Turn on **Enable 24-hour daily digest rollup**, choose a **Target Channel** (or **All Enabled Channels**) and pick a **Schedule Time** (default `09:00`), then save the card.

- **Server time zone**: the schedule and all timestamps in the digest use the container's `TZ` setting, not the browser's time zone.
- **Next occurrence on save**: enabling the digest or changing its schedule time waits for the next occurrence of that time (tomorrow if today's time has already passed), so saving the card never sends a digest straight away.
- **Missed digests**: if LogShed was stopped when the scheduled time passed, the missed digest is sent once LogShed starts again that same day.
- **Send Digest Now**: generates and sends a digest immediately (even while the schedule is off) and updates **Last sent**. Because **Last sent** records today's date, a manual send skips the scheduled digest for the rest of that day.
- **History-only mode**: when no notification target is active, digests are still generated on schedule (or with **Send Digest Now**) and kept under **Operations > History**.
