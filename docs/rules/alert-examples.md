# Alert rule examples

Alert rules for common home lab problems, ready to copy. In **Operations > Alert Rules**, select **New Rule** and fill in the values below. Leave everything else as it is, except the **Notification Target**, which you choose.

> [!TIP]
> All four patterns are regular expressions: tick **Match as a regular expression** under the pattern, or the rule will not match. Then select **Check last 24h** to try the rule on your own logs. If nothing matches, check in the Console which app name your logs carry.

**AI Root-Cause Incident Enrichment** is optional in all of them and needs an AI provider. [Rule presets](presets.md) has more rules that install in one step.

## Repeated failed SSH logins

Tells you when someone is guessing SSH passwords. The rule counts log lines, and one failed login can write two or three.

- **Rule Type**: `Threshold (Sliding Window)`
- **Threshold Count**: `5`
- **Window Duration**: `60` seconds
- **App Filter**: `sshd*` (type it in; newer OpenSSH versions log as `sshd-session` or `sshd-auth`)
- **Match Pattern**: `Failed password|authentication failure`
- **Cooldown**: `300` seconds

## Web server errors (HTTP 500 to 509)

Tells you when a service behind nginx or Traefik starts failing. It reads access logs in the common log format. Traefik writes access logs only if you turn them on, and its JSON format does not match.

- **Rule Type**: `Threshold (Sliding Window)`
- **Threshold Count**: `10`
- **Window Duration**: `30` seconds
- **App Filter**: `nginx`, `traefik`
- **Match Pattern**: `HTTP/[0-9.]+" 50[0-9]`
- **Cooldown**: `180` seconds

For Caddy's JSON access logs, use the app `caddy` and the pattern `"status": ?50[0-9]`.

## Kernel panic, out of memory or hardware fault

Tells you at once when the kernel reports a crash, kills a program because memory ran out, or finds a hardware error.

- **Rule Type**: `Pattern (Immediate Match)`
- **Severity Filter**: `Any Severity`
- **Match Pattern**: `Kernel panic|Out of memory|Hardware Error|machine check`
- **Cooldown**: `60` seconds

## Someone switches to root with sudo

Tells you when a user runs `su` through sudo, or tries sudo without permission.

- **Rule Type**: `Pattern (Immediate Match)`
- **App Filter**: `sudo`
- **Match Pattern**: `COMMAND=(/usr)?/bin/su( |$)|NOT in sudoers`
- **Cooldown**: `30` seconds
