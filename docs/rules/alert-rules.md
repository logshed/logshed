# Alert rules

An alert rule watches your logs and tells you when something needs attention: failed logins, a dying disk, a router that has gone silent. When a rule fires, LogShed records it in **Operations > History** and sends a notification to the targets you set up in **Settings > Application**, such as Discord, Pushover, Gotify, Telegram or ntfy. If you set the **Public Instance URL** there, the notification has a link to the alert.

You may not need to write one: [Rule presets](presets.md) covers the usual problems, and [Alert rule examples](alert-examples.md) has rules to copy.

## Choose a rule type

| You want to know when... | Rule Type | Example |
|---|---|---|
| a certain log line appears, even once | **Pattern (Immediate Match)** | A kernel panic |
| the same kind of line repeats in a short time | **Threshold (Sliding Window)** | 5 failed logins within 60 seconds |
| logs arrive much faster than usual | **Rate Spike (Logs / Second)** | 100 logs per second for 30 seconds |
| a host or app stops sending logs | **Quiet Source (No Logs for a While)** | No logs from the NAS for 30 minutes |
| a kind of message LogShed has never seen appears | **New Pattern (First Seen on Any Host)** | A new error after an update |

If you are not sure, start with **Pattern** for something that should never happen, and **Threshold** for something that is only a problem when it repeats. Rate Spike and Quiet Source are explained in [Quiet source and rate spike rules](quiet-and-rate-rules.md), and New Pattern [below](#new-pattern-rules).

## Set up a notification target

A target is where LogShed sends its messages. Some screens call it a channel. You need one before a rule can notify you.

1. Open **Settings > Application** and select **New Target**.
2. Enter a **Target Name** and the **Notification URL** for your service:

   | Service | Notification URL |
   |---|---|
   | Discord | the webhook link as Discord gives it: `https://discord.com/api/webhooks/...` |
   | ntfy.sh | `ntfy://my-topic` |
   | Your own ntfy | `ntfy://192.168.1.20:8090/my-topic` |
   | Gotify | `gotify://192.168.1.20:8070/APP_TOKEN` |
   | Telegram | `tgram://BOT_TOKEN/CHAT_ID` |
   | Email (Gmail) | `mailtos://me:APP_PASSWORD@gmail.com` |
   | A plain webhook | `json://192.168.1.20:5000/hook`, or `jsons://` for HTTPS |

   For ntfy and Gotify over HTTPS, write `ntfys://` and `gotifys://`. [Apprise](https://appriseit.com/services/) lists the addresses of all the other services.
3. Select **Send Test Notification**, and check that the message arrives.
4. Select **Create Target**.

## Create a rule

1. Open **Operations > Alert Rules** and select **New Rule**.
2. Enter a **Rule Name**. It appears in the notification title.
3. Choose the **Rule Type** and fill in the settings that appear under it.
4. Choose a **Target Channel**: one notification target, **All Enabled Channels**, or **None (History only)**.
5. Narrow the rule down with the host, app and severity filters and a **Match Pattern**. A log must pass every one you fill in.
6. Select **Check last 24h** to see what the rule would have matched, and adjust it.
7. Select **Create Rule**.

### Start from a log

If you have already seen the line you want to be told about:

1. Select the line in the Console, then **Create Rule from Log > Alert Rule**. The new rule starts with that log's host, its app if LogShed knows it, and its severity if it is a warning or worse.
2. In the **From log** box, select the part of the message that identifies the problem, then select **Use selection as pattern**. Leave out parts that change each time, such as times and process IDs.
3. Remove the host from **Host Filter** if you want to watch every host.
4. Choose the rule type and target, then select **Create Rule**. You return to the same log.

## Test a rule

**Check last 24h**, in the rule dialog, runs the filters and pattern over the logs stored in the last 24 hours. It shows how many matched and the newest five. It counts single logs and ignores the threshold, cooldown and maintenance windows, so a rule usually fires less often than the number suggests. On a busy server the check stops after 200,000 logs or 5 seconds and says how far back it got.

**Test Rule**, the play button beside a saved rule, checks a message you paste in. Set the sample host, app and severity too if the rule filters on them. It also shows the IP address LogShed found in the message, if there is one. It sends no notification.

Quiet Source and New Pattern rules have neither test, because they do not match single logs. A Quiet Source rule has **List sources** instead.

## Rule settings

### Target Channel

**All Enabled Channels** sends to every enabled notification target. **None (History only)** records each firing in History, with its AI diagnosis if that is on, but sends nothing. Use it to try out a rule before letting it reach your phone.

### Host Filter and App Filter

Pick names from the lists, or type your own. `*` and `?` work as wildcards: `nas*`, `192.168.1.*`. If you pick several hosts, any one of them may match, and the same goes for apps. With both filters set, a log must match a host and an app. Empty means every host or every app.

A host matches by the name the Console shows or by its IP address. A name marked "self-reported" was sent by the device itself, so another device could send it too. To be sure a rule watches one device, use its IP address, or open one of its logs and select **Make it the alias** first.

The host list may hold up to 255 characters and the app list 100. If a list gets too long, use a wildcard.

If you rename a host later, LogShed updates most rules for you: see [Renaming a host](../guides/host-aliases.md#renaming-a-host).

### Severity Filter

Each choice includes everything more severe: `Error (3) and more severe` matches Error, Critical, Alert and Emergency. **Any Severity** matches all logs. Programs do not always use the level you expect, so check a real line in the Console first.

| Level | Name | Meaning |
|---|---|---|
| 0 | Emergency | System unusable |
| 1 | Alert | Needs action at once |
| 2 | Critical | Critical condition |
| 3 | Error | Something failed |
| 4 | Warning | May become a problem |
| 5 | Notice | Normal but worth noting |
| 6 | Info | Routine information |
| 7 | Debug | Detail for troubleshooting |

### Match Pattern and "Match as a regular expression"

The pattern is searched for anywhere in the log message and the original line, ignoring letter case. Leave it empty, or enter `*`, to match every log that passes the filters. It can be up to 1,000 characters.

**Match as a regular expression** is off for a new rule. The pattern is then plain text, and every character means itself: `failed password`, `disk (sda)` and `C:\Temp` match exactly that text. This differs from [drop rules](drop-rules.md#rule-fields) and [severity rules](severity-rules.md#rule-fields), where `*` and `?` in the message pattern are wildcards. Here they are not, except that a `*` alone matches every log.

Tick it to match variations with one pattern:

- `Failed password|authentication failure` matches either text.
- `error \d+` matches "error " followed by digits.
- `\bKilled` matches "Killed" at the start of a word.
- `foo\.bar` matches "foo.bar" with a real dot.
- `C:\\Temp` matches `C:\Temp`. To match a backslash, write it twice.

LogShed checks a regular expression when you save it and refuses one that is not valid.

**If a rule with a regular expression switched itself off**, its pattern was too slow. LogShed stops each match after 50 ms and counts it as no match. After 20 such timeouts within 5 minutes it disables the rule and logs an error that names it. Simplify the pattern, for example by replacing `.*` with something narrower, then switch the rule on again. This applies to drop rules too. The time limit is [`USER_REGEX_TIMEOUT_MS`](../configuration/syslog.md).

### Threshold Count, Window Duration and Count matches

These appear for a Threshold rule. It fires when at least **Threshold Count** logs (1 to 10000) match within **Window Duration** seconds (up to 86400, one day).

**Count matches** decides what is counted together. **Together (all matching logs)** adds up every match. **Per host**, **Per app** and **Per host and app** count each one separately, with its own cooldown, and the notification names the one that fired. Choose **Per host** if five failures spread over five machines should not raise an alert.

If more than 10 hosts or apps reach the threshold at the same moment, for example after a power cut, the first 10 notify you. The rest are recorded in History only, without an AI diagnosis. A rule counts up to 256 hosts or apps at a time.

### Cooldown Flap Dampening

How many seconds the rule stays silent after it fires: 5 to 86400, and 300 (5 minutes) for a new rule. Matches during the cooldown send nothing and are not recorded in History as new alerts. Raise it if one problem sends you too many messages.

### AI Root-Cause Incident Enrichment

When this is on, LogShed sends the logs behind an alert to your [AI provider](../configuration/ai.md) and adds its diagnosis to History, with a short version in the notification. Passwords, tokens and API keys are masked first on a best-effort basis. Host names, IP addresses and user names are not masked, so unless your model runs on your own network, leave this off for logs that must stay private.

If the AI call fails, the alert is still sent and says why it has no diagnosis. In History, a red dot marks the entry. While AI is switched on in Settings, you can open it and select **Retry analysis**, with another provider or model if you like. A diagnosis is advice: check any command it suggests before you run it.

## New Pattern rules

LogShed groups log lines that differ only in details such as numbers and addresses into patterns. A New Pattern rule fires when a pattern appears for the first time. All of these must be true:

- LogShed has not seen the pattern on any host before.
- It comes from the hosts and apps you choose.
- When LogShed first finds it, at least one of its logs is at the **Severity Filter** level or worse (`Error (3) and more severe` unless you change it). A worse log later does not fire the rule.

One alert lists all the new patterns found together.

These do not count as new:

- patterns found while LogShed first reads its stored logs, after an upgrade or a restore;
- patterns from a newly added app during its first day;
- a pattern already known from another host.

The rule has no text pattern or count. Patterns that first appear during its cooldown are not reported later, so keep the cooldown short. With AI enrichment on, the patterns and one masked sample line for each are sent instead of the logs.

## Look into an alert

In **Operations > History**, open the alert and select **Inspect in Console**. The Console shows that host's logs from at least 1 minute before the alert (or the rule's whole window, if longer) to 1 minute after it, with the log that triggered it highlighted. **Same app only** narrows it to the alert's app.

## If a rule does not fire

- Select **Check last 24h**. If nothing matches, remove filters one at a time to find the one that is wrong. The app or severity is often not what you expected.
- If **Check last 24h** finds the log but the rule stays silent, check the clock on the device that sent it. A log whose own time is more than a minute old when it arrives does not fire a Pattern rule, and one older than the window does not count for a Threshold or Rate Spike rule.
- Check that the rule is switched on and not in its cooldown. The list shows when it was last triggered.
- If History has the alert but you got no notification, check the rule's target and that the target is enabled. A [maintenance window](maintenance-windows.md) without a target also holds back every notification.
- Logs from the target of a maintenance window count towards no rule while it runs.
- [Drop rules](drop-rules.md) and [severity rules](severity-rules.md) run first, so a dropped log never reaches an alert rule, and a changed severity is the one the rule sees.
- LogShed's own logs about alerts, notifications and AI analysis never trigger a rule, so that a rule cannot set itself off.

## Resetting counters

The rules list shows how often each alert rule fired ("Fired 3x") and how many logs each drop rule dropped.

- **One rule:** open it with **Edit rule** and select **Reset counter to 0**.
- **Every rule:** open **More actions** (`...`) at the top of the Alert Rules, Drop Rules or Severity Rules tab and choose **Reset all counters**.

Only the count is cleared. An alert rule keeps its "Last triggered" time and its alerts in History. Changing what a drop rule matches (its host, app, pattern or severity) also resets its count.

## Upgrading from before 1.4.0

Your rules keep matching as they did. LogShed ticks the box for each pattern it used to read as a regular expression, and does the same for rule files exported from 1.3.x.
