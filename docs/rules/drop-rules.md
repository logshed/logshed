# Drop rules

Drop rules discard noisy logs before they are stored.

## Purpose & Architecture

In any homelab environment, certain daemons and containers produce overwhelming chatter: routine cron triggers every minute, periodic container health check pings every 10 seconds, or web crawler vulnerability scans hitting 404s.

Ingestion Drop Rules evaluate incoming syslog and container logs **in memory** before SQLite database persistence and FTS5 full-text indexing:
- **Zero Disk Write Overhead**: Dropped logs never hit disk, saving SSD write cycles and keeping SQLite database files lean.
- **Index Protection**: Prevents full-text search indexes from bloating with repetitive noise.
- **Accurate Live Counters**: LogShed maintains in-memory drop counters for each active rule, flushing aggregate counts periodically to SQLite so you can see exactly how many log lines each rule has filtered. See [Resetting Counters](alert-rules.md#resetting-counters) to start a count again.

## Drop Rule Fields & Filtering

When creating or editing a drop rule, you configure:

| Field | Description | Purpose |
|---|---|---|
| **Rule Name** | Friendly identifier for the rule | Appears in the Drop Rules table and statistics cards |
| **Hosts or IPs** | Filter by originating hosts or IPs | Pick hosts from the list or type patterns with wildcards (for example, `192.168.1.*` or `router-*`). A log matches when any one of them matches its alias or IP. Optional if App or Message is set |
| **Apps or Containers** | Filter by application or container names | Pick apps from the list or type patterns with wildcards (for example, `CRON`, `systemd*`, or `traefik`). A log matches when any one of them matches. Optional if Host or Message is set |
| **Message Pattern** | Keyword substring or regular expression | Matches log payload. Can be a case-insensitive substring or regex. Enter `*` to match all messages |
| **Regex Toggle** | Regular expression parsing toggle | Enables safe regex evaluation when checked (with a 50 ms limit per match; a rule that times out 20 times in 5 minutes is disabled automatically, see [Match Pattern](alert-rules.md#match-pattern-and-match-as-a-regular-expression) for alert rules), or fast case-insensitive substring matching when unchecked. With the toggle on, write `\\` for a literal backslash |
| **Severity Range** | Drop only logs at this level or less severe | Preserves critical entries while discarding routine chatter (detailed below) |

When a rule has both hosts and apps, a log must match one of the hosts and one of the apps. One rule for `cron, sshd, systemd-logind` replaces three rules with the same message pattern. The rule stores each list as one comma-separated field (`cron, sshd, systemd-logind`, up to 255 characters), which is also how it appears in exports and in the API. Leave a list empty to match every host or app.

LogShed 1.3.0 and earlier read such a list as one name, so after going back to 1.3.0 a rule with several hosts or apps matches nothing until you edit it.

## Renaming a Host

When you rename a syslog host alias or a Docker host alias under Settings > Sources, LogShed updates what names the host by its old alias, so it keeps matching the host's new logs. Deleting a syslog host alias works the same way, with the host's IP address as the new name, because its logs show the IP again:
- drop rules, severity rules and alert rules that list the old alias exactly (any letter case) among their hosts; only that entry changes,
- running maintenance windows and maintenance schedules aimed at the host,
- saved views that filter on the host.

Some things are not changed:
- **Wildcard patterns** such as `nas*`: check that they still fit the new name.
- **A name another host still uses:** while another syslog host or Docker host has the old alias, the rules and views keep it, because it still matches that host.
- **A host's first alias:** until a host has an alias, its logs carry the host name it sends (or its IP), and a rule written against that name stops matching once you give the host an alias. Write such rules with the host's IP address, which an alias does not change, or edit them after adding the alias. A rule that names the IP keeps matching after you add an alias, and the drop rule dialog shows the link: in the host list each alias shows its IP, and an IP that has an alias shows that alias, with a note under the field.

Links and bookmarks with the old name in them are not changed.

## Severity Range Handling

The **Severity Range** allows conditional filtering based on standard syslog severity levels (0 = Emergency to 7 = Debug).

LogShed drops matching logs only if their severity is the selected level or less severe (a higher number is less severe). The dropdown shows each level as, for example, `Info (6) and less severe`, and `Debug (7) only` for debug logs alone:
- If Severity Range is set to `Info (6) and less severe`, LogShed will drop logs matching the criteria if they are `6 - Info` or `7 - Debug`.
- If an application generates an unexpected `3 - Error` or `4 - Warning` matching the same pattern, LogShed **preserves** the log and writes it to SQLite, ensuring critical failures are never missed.
- If Severity Range is left unset, all logs matching the pattern are dropped regardless of severity.

## 1-Click Creation & Testing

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

## Practical Drop Rule Examples

### Example 1: Docker Container Healthcheck Noise
- **Rule Name**: `Docker Healthcheck Noise`
- **App Pattern**: `*` (or leave empty)
- **Message Pattern**: `healthcheck|health_status`
- **Regex**: Enabled
- **Severity Range**: None
- **Use Case**: Eliminates repetitive internal healthcheck pings from containers like Pi-hole, Vaultwarden, or custom web services that pollute logs every few seconds.

### Example 2: Routine CRON Chatter
- **Rule Name**: `Routine CRON Noise`
- **App Pattern**: `CRON`
- **Message Pattern**: `CMD|RELOAD|STARTUP`
- **Regex**: Enabled
- **Severity Range**: `Info (6) and less severe`
- **Use Case**: Silences routine minute-by-minute cron job execution records while preserving any cron error outputs (`3 - Error`).

### Example 3: Systemd User Session Chatter
- **Rule Name**: `Systemd Session Chatter`
- **App Pattern**: `systemd*`
- **Message Pattern**: `pam_unix(systemd-user:session): session opened|session closed`
- **Regex**: Enabled
- **Severity Range**: None
- **Use Case**: Strips out Linux PAM session open and close messages triggered by monitoring scripts and automated background jobs.

### Example 4: Web Crawler 404 Probes
- **Rule Name**: `Web Crawler 404 Probes`
- **App Pattern**: `nginx` (or `traefik`, `caddy`)
- **Message Pattern**: `"(GET|POST) /(wp-admin|\.env|xmlrpc\.php|phpmyadmin).* 404`
- **Regex**: Enabled
- **Severity Range**: None
- **Use Case**: Prevents public-facing reverse proxy search indexes from being inundated by automated bot vulnerability scans.

## Preset Bundles & Sharing

- **JSON Export & Import**: Export all configured drop rules as a clean, human-readable JSON bundle. Import rules across multiple LogShed instances with automatic conflict resolution and deduplication.
