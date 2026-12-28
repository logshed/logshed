# Configuring LogShed

You can run LogShed with only a few variables in `docker-compose.yml` and do the rest in the web interface. This page helps you decide which of the two to use for a setting, and explains why a field may be locked.

## Variable or web interface?

| What you want to set | Where |
|---|---|
| Ports, the data folder, user and group IDs, time zone | `docker-compose.yml` only |
| AI providers and keys, notification targets, rules, host aliases | Web interface only ([list below](#set-only-in-the-web-interface)) |
| Most other settings, such as retention, the public URL, trusted proxies, the AI timeout and single sign-on | Either. Use the web interface unless you want the value kept in your Compose file. |

Every variable is listed on one of these pages, with its default. The **Where to Configure** column says **Docker Compose only** or **Web interface or Compose**.

- [Retention, time zone and other basic settings](core.md)
- [Syslog and ingest settings](syslog.md)
- [Docker log collection settings](docker.md)
- [AI provider settings](ai.md)
- [Security and sign-in settings](security.md)

To run LogShed behind nginx, Caddy, Traefik or another proxy, see [Behind a reverse proxy](reverse-proxy.md).

Changes in the web interface apply as soon as you save them, without a restart. A changed variable applies when the container is recreated, for example with `docker compose up -d`.

## Which value wins

When a setting can come from either place, LogShed uses the first of these that has a value:

1. The environment variable. The web interface then shows its value with a **Locked by** badge naming the variable, and you cannot edit the field.
2. The value saved in the web interface.
3. LogShed's default.

**To unlock a field**, remove the variable from your Compose file or Unraid template and recreate the container. The value you last saved in the web interface was kept, and applies again. Before you remove `MAX_RETENTION_DAYS`, read [what that deletes](core.md#storage-and-retention).

`DOCKER_SOURCE_ALIAS` is the one exception: it only sets the starting value on a new install, and never locks the field.

### Yes/no values

On/off variables accept `true`, `1`, `yes`, `on` or `enabled`, and `false`, `0`, `no`, `off` or `disabled`, in any letter case.

### When a variable seems to have no effect

Look in the container's log just after it starts. For settings that can come from either place, LogShed warns about:

- **A value it cannot use**, such as a misspelled yes/no word or a number that is too low. The variable is ignored and does not lock the field.
- **A number above the limit**. The largest allowed value is used, and the field is locked.
- **A variable that replaces a different value saved in the web interface.**
- **An old and a new name set to different values**, such as `LOGSHED_AI_TIMEOUT` and `AI_TIMEOUT`. The new name wins.

Text values such as `APP_URL`, `TRUSTED_PROXIES` and most `OIDC_` variables are not checked. A mistyped one is used as it is and still locks the field.

## Set only in the web interface

AI keys and notification URLs have no variable on purpose: anyone who can run `docker inspect` or read a shared Compose file would see them. LogShed encrypts them in its database instead.

| Feature | Where in the web interface | More |
|---|---|---|
| AI provider, key and model | **Settings > Application** | [AI provider settings](ai.md) |
| Notification targets (Discord, Pushover, Gotify, Telegram, Slack, email and other Apprise URLs) | **Settings > Application** | [Set up a notification target](../rules/alert-rules.md#set-up-a-notification-target) |
| Daily digest | **Settings > Application** | [Daily digest](../rules/daily-digest.md) |
| Theme: dark, light or the same as your device | **Settings > Application > Appearance** | Each browser keeps its own |
| Host aliases: a friendly name for one or more IP addresses | **Settings > Sources** | [Name your devices](../guides/host-aliases.md) |
| Alert rules and presets | **Operations > Alert Rules** | [Alert rules](../rules/alert-rules.md) |
| Drop rules, to discard noise before it is stored | **Operations > Drop Rules** | [Drop rules](../rules/drop-rules.md) |
| Severity rules, to correct logs marked too high or too low | **Operations > Severity Rules** | [Severity rules](../rules/severity-rules.md) |
| Maintenance windows, to silence alerts during planned work | **Operations > Maintenance** | [Maintenance windows](../rules/maintenance-windows.md) |
| API tokens | **Settings > API & MCP Access** | [API token scopes](../API_SCOPES.md) |
| Update check: asks GitHub's registry (`ghcr.io`) for new releases | **Settings > Application > Version Updates** | Untick **Check for new versions** to turn it off |
| Configuration export and import | **Settings > Advanced** | [Moving to another server](moving-servers.md) |

## Example docker-compose.yml

```yaml
services:
  logshed:
    image: ghcr.io/logshed/logshed:latest
    container_name: logshed
    restart: unless-stopped
    ports:
      - "8080:8080"        # Web interface and REST API
      - "1514:1514/udp"    # Syslog over UDP (or 514:1514/udp)
      - "1514:1514/tcp"    # Syslog over TCP (or 514:1514/tcp)
    environment:
      # The user that should own ./data: run "id" to see your numbers
      - PUID=1000
      - PGID=1000
      # Set TZ to your own time zone (for example Europe/London or America/New_York).
      # LogShed uses it for syslog timestamps that carry no zone, maintenance schedules, the daily digest and the local times in AI prompts.
      - TZ=UTC
      # The Docker socket or socket proxy (this socket is the default). Set, it locks
      # Primary Docker's URL in Settings > Sources.
      # - DOCKER_HOST=unix:///var/run/docker.sock

      # --- Optional: also configurable in the web interface. A variable set here wins and locks
      # the field there, so leave these commented out to manage them in the web interface ---
      # - APP_URL=https://logs.example.com
      # - INTERNAL_LOG_LEVEL=WARNING
      # - AI_TIMEOUT=45.0
      # - TRUSTED_PROXIES=172.18.0.5   # your reverse proxy container IP (preferred over TRUST_DOCKER_PROXIES)
      # - TRUST_DOCKER_PROXIES=false
    volumes:
      - ./data:/data
      - /var/run/docker.sock:/var/run/docker.sock:ro
```
