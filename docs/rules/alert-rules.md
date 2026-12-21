# Alert rules

## Overview

The LogShed Alert Engine evaluates incoming syslog and container log batches in memory as logs arrive. When log events match your rule criteria and cross configured thresholds, LogShed records an incident in the audit history and dispatches notifications via your configured notification targets (such as Pushover, Discord, Gotify, Telegram, Ntfy, or custom webhooks).

## Rule Types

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
  - Checked about every 30 seconds, not per log, so it costs nothing as logs arrive. It has no pattern, severity, count, cooldown or AI analysis. See [Quiet Sources](quiet-and-rate-rules.md#quiet-sources).

- **New Pattern (First Seen on Any Host)**:
  - Fires when the background pattern miner finds a log pattern LogShed has never seen before, on any host, from the hosts and apps you choose, with a log at the severity or worse (**Error** unless you choose another). One alert lists every new pattern found at once, with its app, hosts and worst severity; Incident History keeps the whole list.
  - Patterns found while LogShed first reads its stored logs (after an upgrade or a restore), and those of a newly added host's or container's app during its first day, do not count. A pattern already known from one host does not fire again when another host logs it.
  - It has no text pattern or count; the cooldown and maintenance windows apply as for other rules (a pattern whose every host is under a targeted maintenance window counts for no rule). With AI enrichment, the patterns (template and one sample line each, redacted) are sent instead of log lines.

## Form Fields & Configuration

When creating or editing an alert rule, you configure the following fields:

### Rule Name
A clear, descriptive name identifying the alert (for example, `SSH Auth Failure Spike` or `Kernel Panic Detected`). This name appears in notification titles and incident logs.

### Rule Type
Select between `Threshold (Sliding Window)`, `Pattern (Immediate Match)`, `Rate Spike (Velocity Detection)`, `Quiet Source (No Logs for a While)` or `New Pattern (First Seen on Any Host)`.

### Target Channel
Select a specific notification target or choose **All Enabled Channels** to broadcast alerts across all active webhooks and endpoints configured in Settings. Choose **None (History only)** for a rule you want on record but not on your phone: each firing is recorded in Incident History as usual (with its AI analysis when the rule has AI enrichment on), but no notification is sent. The rules list shows such a rule's target as **History only**, and the Presets dialog offers the same choice, also before you add a notification target (a preset installed for All Enabled Channels then starts notifying once you add one). For a Quiet Source rule, the recovery checkbox then reads **Also record when logs arrive again**.

### Host Filter (Optional)
A multi-select dropdown listing the hosts in your logs, as the Console's host list does.
- Pick one or more hosts, or type a name, an IP address or a wildcard pattern such as `192.168.1.*` or `nas*`. Any one of them must match.
- A host matches by its name as the Console shows it (its alias, a Docker host's name, or the name a device sent) or by its IP address, the same way drop rules and maintenance targets match hosts.
- A name that a device reported for itself (shown with a question mark in the Console, and marked "self-reported" in this list) can be sent by any device until you make it that address's alias. The dialog says so under the field. To be sure a rule watches one device, use its IP address, or click **Make it the alias** in the log drawer first.
- If left empty, logs from every host are evaluated.

### App Filter (Optional)
A multi-select dropdown listing known applications and daemons discovered across your ingested logs.
- You can select one or more specific apps (for example, `sshd`, `nginx`, `docker`).
- You can also enter custom expressions or wildcards if needed.
- If left empty, all ingested logs from any application or service are evaluated.

With both a host filter and an app filter, a log must match both.

### Severity Filter (Optional)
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

### Match Pattern and "Match as a regular expression"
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

### Threshold Count & Window Duration (seconds)
*Appears when Rule Type is set to Threshold or Rate Spike.*
- **Threshold Count**: Minimum number of matching events (for Threshold rules) or target logs per second (for Rate Spike rules).
- **Window Duration**: Duration in seconds for the sliding time window (for example, `30` or `60` seconds).

### Cooldown Flap Dampening (seconds)
Defines how long LogShed must suppress duplicate notifications after an alert fires.
- Prevents alert fatigue and notification flood during ongoing incidents.
- For example, a cooldown of `300` seconds ensures you receive one notification immediately when the incident begins, without receiving hundreds of repeat messages while the issue continues.

### AI Root-Cause Incident Enrichment
When enabled, LogShed automatically masks sensitive data (passwords, tokens, API keys, IPs) from triggering logs and requests root-cause diagnosis from your configured Large Language Model (Gemini, OpenAI, or local Ollama).
- Appends diagnosis summary and root cause insights to the incident record.
- Each log line sent to the model gives its time in UTC and in the server's time zone (`TZ`), so the diagnosis can name both.
- The model gets the AI System Instructions saved in **Settings**, as Analyze with AI does.
- In notification messages, a concise summary is included along with a link to review the full remediation steps in the LogShed UI.
- If the AI provider times out, is overloaded or declines the request, the alert is still sent, and its notification and Incident History say why it has no AI diagnosis. Failed AI alert entries are marked with a red dot beside the **AI Alert** badge in the History list and include a **Retry analysis** button (when AI is enabled in Settings), plus an expandable **Model & Provider Settings** selector so you can retry with a different provider or model without changing global Settings. Retrying rebuilds the rule's matching logs from storage around the trigger time, applies best-effort secret redaction, and replaces the failure details in place.

## Testing Alert Rules

Use the **Test Rule** button on any configured rule to open the dry-run tester. Enter sample log messages to verify that your regular expression or substring matches as expected and confirm that offending IP addresses are parsed correctly before activating rules in production.

To see how often a rule would have matched real logs, click **Check last 24h** in the rule dialog while you write it. LogShed runs the rule's own matching (its filters and pattern, exactly as a saved rule matches) over the logs stored in the last 24 hours, newest first, and shows how many matched with the newest five. It counts single logs: a threshold rule fires only when enough of them fall inside its window, and cooldowns and maintenance windows are not applied, so the rule alerts less often than the count suggests. On a busy server the check stops after 200,000 logs or 5 seconds and says how far back it reached. One check runs at a time.

## Resetting Counters

Each alert rule counts how often it fired ("Fired 3x" in the list), and each drop rule how many logs it dropped. To start a count again:

- **One rule:** open it with Edit and click **Reset counter to 0**. The editor stays open, and the count shows 0 at once.
- **Every rule:** open the **More actions** (`...`) menu at the top of the Alert Rules, Drop Rules or Severity Rules tab and choose **Reset all counters**. A dialog says how many rules and what total it clears before anything changes.

A reset sets only the count to 0: an alert rule keeps its "Last triggered" time and its incidents in Alert History, and the next firing (or dropped log) counts from 1. Changing a drop rule's host, app, pattern or severity also resets its counter, since the old count no longer describes it.

## Creating an Alert Rule from a Log

In the Console, click a log entry to open the Log Detail drawer, then click **Create Rule from Log** and choose **Alert Rule**. A new rule dialog opens on top of the drawer, starting with:
- the name `Alert on <app>` (or `Alert on <host>` for a log with no app), the log's host in the Host Filter (its name as the Console shows it, or its IP address when it has none), and the log's app in the App Filter (when LogShed has seen that app before);
- an empty Severity Filter and Match Pattern;
- a **From log** box under the Match Pattern field with the whole stored log message (a copy: editing it changes nothing). Select the part you want to match and click **Use selection as pattern**: it becomes the Match Pattern, as written for plain text, or escaped (so every character means itself) when **Match as a regular expression** is ticked. Ticking or unticking the box afterwards rewrites the pattern to match the same text, until you edit it. Colour codes are stripped from the box, so select text that has none inside it.

Remove the host from the Host Filter to watch the app on every host. Saving or closing the dialog takes you back to the same log in the drawer; the new rule is listed in **Operations > Alert Rules**.

## Inspecting an Incident in the Console

In **Operations > History**, open an alert raised by a rule and click **Inspect in Console** (or **View in Console** next to the triggering log snippet). The Console opens on the alert's host, from 1 minute before the alert (or the rule's window, when that is longer and the rule still exists) to 1 minute after it, scrolled to the log that triggered the alert, which is highlighted in amber. Alerts recorded before LogShed kept that log open the same range without a highlight. You can widen the range with the time pickers. **Same app only** also filters to the alert's app. Daily Digest and On-Demand Analysis items have no Console link.
