# Configuring LogShed

This guide explains how to configure LogShed, detailing the difference between container environment variables (in `docker-compose.yml`) and runtime settings managed through the web interface.

## Where Should I Configure Settings?

Configuration is divided into three distinct groups:

| Configuration Group | Where to Configure | Examples | Persisted In |
|---|---|---|---|
| **1. Container Bootstrap** | `docker-compose.yml` only | `PORT`, `SYSLOG_PORT`, `DATA_DIR`, `PUID`, `PGID`, `TZ` | Container environment |
| **2. Settings in Both** | Web UI (**Settings > Application**, **Security**, **Advanced**, **API & MCP Access**, **Storage**) OR `docker-compose.yml` (a variable wins and locks the field) | `AI_TIMEOUT`, `TRUSTED_PROXIES`, `APP_URL`, `SYSLOG_MAX_TCP_CONNECTIONS`, `OIDC_ISSUER_URL`, `MAX_RETENTION_DAYS` | Container environment when set, else SQLite database (UI) |
| **3. Secrets, Rules & Integrations** | Web UI only | AI API Keys, Notification Targets, Alert Rules, Ingestion Drop Rules, Host Aliases | SQLite database (encrypted at rest) |

## The Three-Tier Configuration Hierarchy

A setting that both the web UI and an environment variable can set (every variable marked **Web UI or Compose** in these configuration pages) takes its value from the first of these that has one:

1. **Environment Variable (Tier 1)**: A valid value in your `docker-compose.yml` (or Unraid template) always wins. The web UI shows it, with a **Locked by** badge naming the variable, and the field cannot be edited there. A direct `POST /api/settings` that would change it gets `409 Conflict`. A list (`TRUSTED_PROXIES`, `DOCKER_EXCLUDE_CONTAINERS`) sent with the same entries in another order, spacing or letter case counts as unchanged.
2. **Web UI (Tier 2)**: Otherwise the value saved in the web dashboard applies, at once and without a restart. A value saved there stays in the database while a variable overrides it, and applies again once you remove the variable and restart the container.
3. **Built-in Default (Tier 3)**: If neither sets a value, LogShed uses its built-in default.

At start-up LogShed logs a warning for each variable that overrides a different value saved in the web UI (without printing secrets), for each variable whose value it cannot use (naming the variable that sets the field instead, if one does), and for an old name (such as `LOGSHED_AI_TIMEOUT`) set to a different value than its new name, which wins. A variable with an unusable value (an unknown yes/no word or log level, a number below the range Settings allows) is ignored and does not lock the field. A number above the range counts as the largest value allowed and locks the field, with a warning. Text values (`APP_URL`, `TRUSTED_PROXIES` and the `OIDC_` names) are used as given, so check them: a mistyped one still locks the field.

**Yes/no values.** Every on/off variable below accepts `true`, `1`, `yes`, `on` or `enabled` for on and `false`, `0`, `no`, `off` or `disabled` for off, in any letter case. Any other value is ignored, so the next tier (or the default) applies.

> [!TIP]
> **Can all UI settings be set in Docker Compose?**
> **No.** Sensitive credentials (such as your Google Gemini or OpenAI API keys and Apprise notification webhook URLs) are intentionally excluded from environment variables. This prevents API tokens and secrets from leaking into `docker inspect`, container process tables, or shared compose files. Enter these once in the web UI where they are encrypted at rest with AES-256-GCM.

## Example docker-compose.yml

Here is a typical `docker-compose.yml` showing the essential bootstrap variables and optional environment overrides:

```yaml
services:
  logshed:
    image: ghcr.io/logshed/logshed:latest
    container_name: logshed
    restart: unless-stopped
    ports:
      - "8080:8080"        # Web Dashboard and REST API
      - "1514:1514/udp"    # Syslog UDP Ingestion (or 514:1514/udp)
      - "1514:1514/tcp"    # Syslog TCP Ingestion (or 514:1514/tcp)
    environment:
      # --- Required Bootstrap Settings ---
      - PUID=1000
      - PGID=1000
      # Set TZ to your own time zone (for example Europe/London or America/New_York).
      # LogShed uses it for syslog timestamps that carry no zone, maintenance schedules, the daily digest and the local times in AI prompts.
      - TZ=UTC
      # The Docker socket or socket proxy (this socket is the default). Set, it locks
      # Primary Docker's URL in Settings > Sources.
      # - DOCKER_HOST=unix:///var/run/docker.sock

      # --- Optional: also configurable in the Web UI. A variable set here wins and locks
      # the field there, so leave these commented out to manage them in the Web UI ---
      # - APP_URL=https://logs.example.com
      # - INTERNAL_LOG_LEVEL=WARNING
      # - AI_TIMEOUT=45.0
      # - TRUSTED_PROXIES=172.18.0.5   # your reverse proxy container IP (preferred over TRUST_DOCKER_PROXIES)
      # - TRUST_DOCKER_PROXIES=false
    volumes:
      - ./data:/data
      - /var/run/docker.sock:/var/run/docker.sock:ro
```

## Settings Configured Strictly in the Web UI

To safeguard tokens and credentials, the following features are managed exclusively through the web dashboard and cannot be populated via environment variables:

| Feature | Where to Find in Web UI | Details |
|---|---|---|
| **AI Provider & API Key** | **Settings > Application** | Select provider (Google Gemini, OpenAI, Anthropic Claude, OpenRouter or OpenAI-Compatible; see [OpenRouter](ai.md#openrouter) and [OpenAI-Compatible Providers](ai.md#openai-compatible-providers)), enter API key, and type or look up the model. Stored encrypted at rest. |
| **Notification Targets** | **Settings > Application** | Add Apprise webhook URLs (Discord, Pushover, Gotify, Telegram, Slack, Email). URLs with sensitive tokens are masked and stored encrypted. |
| **Daily Digest** | **Settings > Application** | Enable a scheduled 24-hour roll-up of quiet sources, new error patterns, alerts, maintenance windows and source changes, set its schedule time (in server `TZ`) and target channel, or send one on demand (see [Daily Digest](../rules/daily-digest.md)). |
| **Theme** | **Settings > Application > Appearance** | Dark (the default), Light, or Follow the device (switches with your system's light or dark setting). Kept by each browser rather than the server, so each device can have its own and a configuration export does not include it. Other open tabs of the same browser switch when you save. |
| **Active Retention Slider** | **Storage** page | Adjust the retention window for logs and alert history (1 to `MAX_RETENTION_DAYS`, default 14 days; locked while `MAX_RETENTION_DAYS` is set). Lowering it shows what would be deleted and lets you delete now or at the next daily cleanup (at start-up and a few minutes after each midnight UTC). Logs are deleted a whole UTC day at a time, once the whole day is older than the retention, so a log can be kept up to a day longer; **Log Files** on the same page lists each day's file and when it goes. |
| **Host Aliases** | **Settings > Sources** | Map IP addresses (e.g. `192.168.1.1`) to friendly names (`router`); one alias can name several addresses, such as a host's IPv4 and IPv6 address. Applies dynamically to log streams. Each address and Docker host shows when it last sent a log. |
| **Alert Rules & Presets** | **Operations > Alert Rules** | Define threshold, pattern, or rate spike detection rules and link them to notification channels. |
| **Ingestion Drop Rules** | **Operations > Drop Rules** | Filter repetitive log noise in memory before database insertion and indexing. |
| **Severity Rules** | **Operations > Severity Rules** | Store lines a sender marks too high or too low (an informational message sent as an error) with the severity they mean. |
| **Maintenance Windows** | **Operations > Maintenance** | Set on-demand or recurring windows that silence notifications from every source or one host or app, during planned downtime (see [Maintenance Windows](../rules/maintenance-windows.md)). |
| **API Tokens & MCP Access** | **Settings > API & MCP Access** | Generate scoped Bearer tokens, turn the Model Context Protocol (MCP) server on or off (with the card's **Save**), and inspect client configuration guides (Claude Desktop, Cursor, Antigravity). |
| **Configuration Export & Import** | **Settings > Advanced** | Put every saved setting and every list in one JSON file, or bring one in from another LogShed server (see [Moving the Configuration to Another Server](moving-servers.md)). |
