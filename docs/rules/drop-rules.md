# Drop rules

A drop rule throws away logs you never want to see, such as a cron job that reports every minute or a health check that runs every 10 seconds. Matching logs are discarded as they arrive, so they take no disk space and do not clutter the Console.

> [!WARNING]
> **Dropped logs are gone for good.** They are not stored, not shown in the Console and not counted by alert rules, and there is no way to get them back. Keep each rule narrow, and test it before you save it. Logs that were already stored when you add a rule stay where they are.

If you want to keep the logs and only stop their alerts, use a [severity rule](severity-rules.md) for lines sent with the wrong severity, or a [maintenance window](maintenance-windows.md) while you work on a machine.

## Drop a log you see in the Console

1. Click the log entry, then **Create Rule from Log** and **Drop Rule**. LogShed fills in a name, the host, the app and the message.
2. Shorten the **Message Pattern** to the part that repeats. A pattern that still holds a time, a number or an ID matches only that one line. You can also select the repeating part in the **Sample Log Message** box and click **Use selection as pattern**.
3. Under **Severity Range**, choose `Info (6) and less severe` unless you also want to lose warnings and errors that match.
4. Click **Dry-Run Test** to check that the sample line matches. Then change the sample to a line you want to keep, and check that it does not. Set **Sample Severity** too: while it is `Unspecified`, the test ignores the severity range.
5. Click **Check last 24h** to see how many stored logs the rule would have dropped, with the newest five. Look for anything you would miss.
6. Click **Create Rule**.

To start from an empty form, go to **Operations > Drop Rules** and click **New Rule**. For common noise, click **Presets** there: the [rule presets](presets.md#drop-presets) cover cron, systemd, health checks, DNS queries, firewall traffic and more. A preset starts dropping logs as soon as you install it, so read what it drops first. A few drop matching logs at every severity.

**Check last 24h** can only count stored logs, so once a rule is saved, the logs it drops no longer appear there. On a busy server it checks the newest 200,000 logs, or as many as it can in 5 seconds.

## Drop a whole log pattern

The Console's **Patterns** view groups lines that differ only in their numbers, names or IDs. Click **Drop rule** on a pattern to drop every line with that shape. LogShed fills in the app too. Set a **Severity Range** here as well.

In the pattern, `<*>` stands for one value that changes and `<**>` for several words, for example `Downloading Poster for <*> [<**>] <*>`. The rule matches the whole line, not a part of it. For a very long line, the pattern covers the first 80 words and the rule matches lines that start that way.

**View regex** shows the regular expression behind the pattern, and **Edit expression** lets you change it. Saving a changed expression turns the rule into an ordinary one. Until you save, **Revert to log pattern** puts the pattern back. In the rules list, these rules have a **LOG PATTERN** badge.

Back in the **Patterns** view, the pattern has a **Drop enabled** badge (**Drop disabled** if you turn the rule off). Its button now reads **Edit rule** and opens that rule.

- The badge also shows when the rule covers only some hosts or severities, so other logs with that pattern may still be stored. Click **Edit rule** to widen it.
- Only rules made from the pattern show there. A rule you wrote yourself, installed from a preset, or whose expression you changed does not.
- If LogShed later widens the pattern to cover more lines, the older rule no longer shows on it.

## Rule fields

| Field | What it does |
|---|---|
| **Rule Name** | The name shown in the rules list. |
| **Hosts or IPs** | Drop only logs from these hosts. Pick from the list, or type a name, an IP address or a pattern such as `192.168.1.*` or `router-*`. |
| **Apps or Containers** | Drop only logs from these apps. Pick from the list, or type a name or a pattern such as `systemd*`. |
| **Message Pattern** | Text to find anywhere in the message, in any letter case. `*` stands for any text and `?` for one character. |
| **Interpret message pattern as Regular Expression** | Reads the Message Pattern as a regular expression instead. |
| **Severity Range** | Drop only logs at this level or less severe. |

You need to fill in at least one of hosts, apps, message pattern or severity range. A log must match every field you fill in. Within the host or app list, any one entry is enough, so one rule for `cron, sshd, systemd-logind` replaces three. Each list can hold up to 255 characters.

If you leave the message pattern empty or enter `*`, the rule drops **every** log that matches the other fields. LogShed asks you to confirm before it saves a rule like that.

In a regular expression, write `\\` for a literal backslash. A rule whose expression is too slow is switched off automatically, and its logs are stored again: see [match patterns](alert-rules.md#match-pattern-and-match-as-a-regular-expression).

### Keep errors with a severity range

Severity runs from 0 (Emergency) to 7 (Debug), so a higher number is less severe. With `Info (6) and less severe`, a rule drops matching Info and Debug logs. A matching Notice, Warning or Error is still stored. With no range set, the rule drops matching logs of every severity, errors included.

The range looks at the severity LogShed gives the log. Some apps report failures as Info, so do not rely on the range alone: keep the message pattern specific too. If a [severity rule](severity-rules.md) changes a log's severity, the drop rule sees the new one.

## Examples

Each example is one rule. Tick **Interpret message pattern as Regular Expression** for all of them, and leave out the fields that are not mentioned. Test them on your own logs first, because log formats differ.

### Successful health checks in web server logs

- **Message Pattern**: `"(GET|HEAD) /(health|healthz|healthcheck|ping) HTTP/[0-9.]+" 2\d\d\b`
- **Severity Range**: `Info (6) and less severe`

Drops requests that were answered with a 2xx status, in the usual nginx, Apache and Traefik access log format. A failed check, such as one answered with 503, is kept. The **Health and Metrics Endpoint Requests** preset does the same for more paths, and for Caddy.

Avoid a pattern as broad as `healthcheck`, which would also drop `healthcheck failed`. The **Docker Healthcheck Noise** preset drops only lines that report success.

### Routine cron jobs

- **Apps or Containers**: `CRON` (add `CROND` for Fedora, Rocky Linux and similar systems)
- **Message Pattern**: `^\(\S+\) (CMD|RELOAD|STARTUP) \(`
- **Severity Range**: `Info (6) and less severe`

Drops the line cron writes each time it starts a job, such as `(root) CMD (run-parts /etc/cron.hourly)`, and its reload and startup lines. Other lines from cron, such as `(CRON) error (grandchild failed with exit status 1)`, are kept.

### Systemd user sessions

- **Message Pattern**: `pam_unix\(systemd-user:session\): session (opened|closed)`
- **Severity Range**: `Info (6) and less severe`

Drops the pair of lines written when a systemd user session starts and ends. SSH logins use a different name (`sshd:session`) and are kept.

### Bots looking for WordPress and phpMyAdmin

- **Apps or Containers**: `nginx` (or the name of your web server or proxy)
- **Message Pattern**: `"(GET|POST) /(wp-admin|\.env|xmlrpc\.php|phpmyadmin)[^"]*" 404\b`
- **Severity Range**: `Info (6) and less severe`

Drops probes that got a 404. A probe that found something (status 200) is kept, and that is the one you want to know about. The pattern needs the usual nginx, Apache or Traefik access log format, and does not match JSON logs.

> [!TIP]
> When you write your own regular expression, put brackets around alternatives. `session opened|closed` means "`session opened`, or `closed` anywhere", so it drops far more than `session (opened|closed)`.

## See what a rule has dropped

The rules list shows how many logs each rule has dropped. To start a count again, see [resetting counters](alert-rules.md#resetting-counters). To stop dropping, switch the rule off or delete it: new logs are stored again, but the ones it dropped do not come back.

If a device seems to have gone silent, check whether a drop rule covers it. Dropped logs still count as a sign of life for quiet source alerts, so those alerts will not tell you.

## Renaming a host

When you rename a syslog host alias or a Docker host alias under **Settings > Sources**, LogShed updates everything that names the host by its old alias:

- drop rules, severity rules and alert rules
- running maintenance windows and maintenance schedules
- saved views

If you delete a syslog host alias, the same places are changed to the host's IP address.

LogShed does not change these, so check them yourself:

- **Patterns** such as `nas*`: make sure they still fit the new name.
- **A name that another host still uses:** rules and views keep it, because it still matches that host.
- **The first alias you give a host:** before that, its logs carry the name it sends, or its IP address. A rule written for the name it sends stops matching once the host has an alias. Use the IP address in the rule, which keeps matching, or edit the rule after you add the alias.
- **Links and bookmarks** that contain the old name.

## Copy rules to another server

In the **More actions** (`...`) menu on the Drop Rules tab, choose **Export all rules** to save your rules as a JSON file, and **Import rules (JSON)** to load one. See [export and import rules](presets.md#export-and-import-rules).

## After upgrading to 2.0.0: rules that no longer match

Since 2.0.0, a line that starts with its own time and level is stored without them. Logs stored before the upgrade keep the old text, so the **Patterns** view can show the same line twice: `[info] [Jobs]: Starting <*>` for old logs and `[Jobs]: Starting <*>` for new ones. A rule made from the old pattern never matches.

- **In the Patterns view**, **Drop rule** on the old pattern starts from the newer one, and the dialog says why. If the newer pattern already has a rule, the old one shows that rule's badge and **Edit rule**.
- **On the Drop Rules tab**, a rule made from the old pattern says **No longer matches new logs**. **Update rule** opens it with the newer pattern filled in and everything else as it was. Nothing changes until you save. If another rule already drops everything this one would, the button is **Delete** instead.

The newer pattern no longer holds the level, so it matches these lines at every level, errors too. Set a **Severity Range** if you want to drop only the less severe ones. The dialog also says when the newer pattern covers lines the old one did not.

LogShed shows this once new logs have arrived in the newer form. It cannot check rules you wrote yourself, or alert rules. If a drop rule of your own looks for a time or a level such as `[warn]` at the start of a line, take that part out of the **Message Pattern** and set a **Severity Range** instead.
