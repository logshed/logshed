# LogShed Configuration Reference

This guide explains how to configure LogShed, detailing the difference between container environment variables (in `docker-compose.yml`) and runtime settings managed through the web interface.

---

## Where Should I Configure Settings?

Configuration is divided into three distinct groups:

| Configuration Group | Where to Configure | Examples | Persisted In |
|---|---|---|---|
| **1. Container Bootstrap** | `docker-compose.yml` only | `PORT`, `SYSLOG_PORT`, `DATA_DIR`, `PUID`, `PGID`, `TZ` | Container environment |
| **2. Settings in Both** | Web UI (**Settings > Application**, **Security**, **Advanced**, **API & MCP Access**, **Storage**) OR `docker-compose.yml` (a variable wins and locks the field) | `AI_TIMEOUT`, `TRUSTED_PROXIES`, `APP_URL`, `SYSLOG_MAX_TCP_CONNECTIONS`, `OIDC_ISSUER_URL`, `MAX_RETENTION_DAYS` | Container environment when set, else SQLite database (UI) |
| **3. Secrets, Rules & Integrations** | Web UI only | AI API Keys, Notification Targets, Alert Rules, Ingestion Drop Rules, Host Aliases | SQLite database (encrypted at rest) |

---

## The Three-Tier Configuration Hierarchy

A setting that both the web UI and an environment variable can set (every variable marked **Web UI or Compose** below) takes its value from the first of these that has one:

1. **Environment Variable (Tier 1)**: A valid value in your `docker-compose.yml` (or Unraid template) always wins. The web UI shows it, with a **Locked by** badge naming the variable, and the field cannot be edited there. A direct `POST /api/settings` that would change it gets `409 Conflict`. A list (`TRUSTED_PROXIES`, `DOCKER_EXCLUDE_CONTAINERS`) sent with the same entries in another order, spacing or letter case counts as unchanged.
2. **Web UI (Tier 2)**: Otherwise the value saved in the web dashboard applies, at once and without a restart. A value saved there stays in the database while a variable overrides it, and applies again once you remove the variable and restart the container.
3. **Built-in Default (Tier 3)**: If neither sets a value, LogShed uses its built-in default.

At start-up LogShed logs a warning for each variable that overrides a different value saved in the web UI (without printing secrets), for each variable whose value it cannot use (naming the variable that sets the field instead, if one does), and for an old name (such as `LOGSHED_AI_TIMEOUT`) set to a different value than its new name, which wins. A variable with an unusable value (an unknown yes/no word or log level, a number below the range Settings allows) is ignored and does not lock the field. A number above the range counts as the largest value allowed and locks the field, with a warning. Text values (`APP_URL`, `TRUSTED_PROXIES` and the `OIDC_` names) are used as given, so check them: a mistyped one still locks the field.

**Yes/no values.** Every on/off variable below accepts `true`, `1`, `yes`, `on` or `enabled` for on and `false`, `0`, `no`, `off` or `disabled` for off, in any letter case. Any other value is ignored, so the next tier (or the default) applies.

> [!TIP]
> **Can all UI settings be set in Docker Compose?**
> **No.** Sensitive credentials (such as your Google Gemini or OpenAI API keys and Apprise notification webhook URLs) are intentionally excluded from environment variables. This prevents API tokens and secrets from leaking into `docker inspect`, container process tables, or shared compose files. Enter these once in the web UI where they are encrypted at rest with AES-256-GCM.

---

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

---

## Table of Contents

- [Core Settings](#core-settings)
- [Syslog Listener](#syslog-listener)
- [HTTP Ingest and Rule Patterns](#http-ingest-and-rule-patterns)
- [Docker Log Tailing](#docker-log-tailing)
- [Storage and Retention](#storage-and-retention)
- [AI Provider](#ai-provider)
- [Model Context Protocol (MCP)](#model-context-protocol-mcp)
- [Security](#security)
- [Single Sign-On (OIDC)](#single-sign-on-oidc)
- [Advanced](#advanced)
- [Settings Configured Strictly in the Web UI](#settings-configured-strictly-in-the-web-ui)
- [Data Persistence Paths](#data-persistence-paths)

---

## Core Settings

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `PORT` | `8080` | Docker Compose only | HTTP listening port for the web dashboard, REST API, MCP and HTTP ingest, on every IPv4 and IPv6 address of the container (IPv4 only when the container has no IPv6). | 1.0.0 |
| `DATA_DIR` | `/data` | Docker Compose only | Path to persistent storage directory for the SQLite database, encryption key, and custom rule presets. | 1.0.0 |
| `PUID` | `1000` | Docker Compose only | User ID used for internal execution after privilege dropping via `gosu`. Use a non-root user: `0` (also `00` and so on) makes LogShed refuse to start, with an error that names the variable. The files in `/data` are handed to this user on start. New database files are created with `umask 027`, so they are not world-readable on the host bind mount. | 1.0.0 |
| `PGID` | `1000` | Docker Compose only | Group ID used for internal execution after privilege dropping via `gosu`. Use a non-root group: `0` makes LogShed refuse to start, like `PUID=0`. | 1.0.0 |
| `TZ` | `UTC` | Docker Compose only | Container timezone identifier (for example, `UTC`, `America/New_York`, `Europe/London`). | 1.0.0 |
| `APP_URL` | *(empty)* | Web UI or Compose | Public base URL of the LogShed instance (for example, `https://logs.example.com`), configured in **Settings > Application > Public Instance URL** or via `APP_URL`. Used for Single Sign-On redirect URIs, alert notification links and MCP URLs. Must be a root `http://` or `https://` URL with no sub-path. | 1.1.0 |
| `INTERNAL_LOG_LEVEL` | `WARNING` | Web UI or Compose | Log level for LogShed internal diagnostic logging (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`, or `DISABLED`; the numbers `10` to `50` of the standard levels also work). Logs from alerting, notifications and AI analysis are stored but never evaluated by alert rules, so a rule cannot trigger itself. Called `LOGSHED_INTERNAL_LOG_LEVEL` before 2.0.0; that name still works. | 1.1.0 |

**What `docker logs` shows, and what is stored.** LogShed prints its own messages at `INFO` and above (database migrations, listeners and workers starting and stopping, warnings and errors) to the container's console, beside uvicorn's lines. Each line has the time in the server's time zone (`TZ`), the level and the part of LogShed that wrote it, for example `2026-11-09 15:04:05 INFO     app.core.migrations: Migrating from 2 to 3`. `INTERNAL_LOG_LEVEL` does not change what is printed: it sets which of these messages are also stored as logs (host `logshed`). The Docker collector never reads LogShed's own container (one named `logshed`, `log-shed` or `log_shed` in any letter case, or whose ID matches the container's host name, which Docker sets by default), so console lines are not stored a second time.

---

## Syslog Listener

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `SYSLOG_PORT` | `1514` | Docker Compose only | Port for both UDP and TCP syslog ingestion, on every IPv4 and IPv6 address of the container (valid range 1 to 65535). | 1.0.0 |
| `SYSLOG_TLS_CERT_FILE` | *(empty)* | Docker Compose only | Certificate file (PEM, with any intermediate certificates after it) for syslog over TLS (RFC 5425). The TLS listener starts only when this and `SYSLOG_TLS_KEY_FILE` are both set. The file must be readable by `PUID`. LogShed checks it every 5 minutes and uses a renewed certificate for new connections without a restart. | 2.0.0 |
| `SYSLOG_TLS_KEY_FILE` | *(empty)* | Docker Compose only | Private key file (PEM, not encrypted) for `SYSLOG_TLS_CERT_FILE`. | 2.0.0 |
| `SYSLOG_TLS_PORT` | `6514` | Docker Compose only | TCP port of the syslog TLS listener, on every IPv4 and IPv6 address of the container. Values outside 1 to 65535 fall back to `6514`. | 2.0.0 |
| `SYSLOG_TLS_CLIENT_CA_FILE` | *(empty)* | Docker Compose only | CA certificates (PEM) that sign the senders' client certificates. When set, a sender must present a certificate from one of these CAs or its connection is refused. When empty, anyone who can reach the TLS port can send, as on the plain port. | 2.0.0 |
| `SYSLOG_MAX_TCP_CONNECTIONS` | `250` | Web UI or Compose | Maximum number of concurrent Syslog TCP client connections. | 1.1.0 |
| `SYSLOG_MAX_TCP_CONNECTIONS_PER_IP` | `20` | Web UI or Compose | Maximum number of concurrent Syslog TCP connections from one source IP, so a single host cannot use every slot. The IPv6 addresses of one /64 network also share at most half of `SYSLOG_MAX_TCP_CONNECTIONS` (125 by default), since a host can rotate addresses within its /64. Extra connections are refused with a warning. In **Settings > Advanced > Syslog TCP Connection Limits** (applies at once to new connections) or Compose. | 1.3.0 |
| `SYSLOG_TCP_INACTIVITY_TIMEOUT` | `0.0` | Web UI or Compose | Inactivity timeout in seconds for Syslog TCP connections, `0` to `86400` (a larger value counts as `86400`) (`0.0` disables timeout, keeping persistent streams connected). | 1.1.0 |
| `SYSLOG_UDP_RECEIVE_BUFFER_BYTES` | `8388608` (8 MiB) | Docker Compose only | Receive buffer size requested for the UDP syslog socket, in bytes. `0` keeps the operating system default. The kernel caps the request at `net.core.rmem_max`; the startup log reports the size actually granted and logs a warning when it is smaller than requested. A value that is not a whole number from `0` to `2147483647` falls back to the default with a warning. Not shown in the web interface. | 1.3.0 |

**UDP can lose messages in bursts; TCP does not lose them in the kernel.** UDP syslog has no delivery guarantee. When a burst arrives faster than LogShed reads it, the kernel discards the datagrams that do not fit in the socket receive buffer, and neither the sender nor LogShed's own queue ever sees them. LogShed reports those as **UDP lost** in the navbar and as `udp_receive_errors` in `GET /api/health` and `GET /api/v1/system/metrics` (see [Sending Logs](SENDING_LOGS.md#udp-or-tcp-syslog)). TCP syslog does not lose messages this way, because TCP resends and slows the sender down instead of discarding. (If LogShed's own in-memory queue ever fills, new logs are dropped and counted in **Lost**; TCP syslog senders are first slowed down for up to 2 seconds.) Prefer TCP for sources that must not lose lines, and raise the buffer on the host for busy UDP sources:

```bash
sudo sysctl -w net.core.rmem_max=8388608                           # takes effect at once
echo "net.core.rmem_max=8388608" | sudo tee -a /etc/sysctl.conf    # keeps it after a reboot
```

Set this on the Docker host, not in the Compose file: Docker refuses `net.core.rmem_max` under `sysctls:` because it is not a per-container setting. On a default Linux host (`rmem_max` of 212992) LogShed logs a warning at every start that names the size it got; either raise `rmem_max` as above or set `SYSLOG_UDP_RECEIVE_BUFFER_BYTES` to that size to silence it.

**Syslog over TLS** encrypts logs on their way to LogShed, for senders on a VPS, a remote site or an untrusted VLAN. It accepts TLS 1.2 and 1.3 (1.3 only with [`TLS_HYBRID_ONLY`](#hybrid-only-key-exchange)), octet-counted and newline framing, and shares the TCP connection limits above with the plain port; a sender's TLS handshake has 10 seconds once its connection is accepted. A missing or unreadable certificate or key is logged as an error and leaves plain syslog running without TLS; LogShed tries again every 30 seconds and starts the listener once the files load. Set-up, certificates and sender examples: [Sending Logs](SENDING_LOGS.md#syslog-over-tls).

---

## HTTP Ingest and Rule Patterns

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `INGEST_MAX_BODY_BYTES` | `5242880` (5 MiB) | Docker Compose only | Largest request body accepted by `POST /api/v1/ingest`, in bytes. Larger bodies are refused with `413`. A request may also hold at most 10,000 entries (`413`), `message` and `raw` are cut to 64 KB each, and `source_ip`, `source_alias` and `app_name` to 255 characters. Invalid or non-positive values fall back to the default. See [Sending Logs](SENDING_LOGS.md#http-ingest-api) for the full list of limits. | 1.3.0 |
| `USER_REGEX_TIMEOUT_MS` | `50` | Docker Compose only | Time limit in milliseconds for one match of a user-written alert or drop rule regular expression. A pattern that runs longer counts as no match and logs a warning naming the rule, so one bad pattern cannot freeze ingestion. A rule whose pattern times out 20 times within 5 minutes is switched off automatically (see the [Rules Guide](RULES_GUIDE.md)). Invalid or non-positive values fall back to `50`. | 1.3.0 |

---

## Docker Log Tailing

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `DOCKER_HOST` | `unix:///var/run/docker.sock` | Web UI or Compose | Docker daemon endpoint of the local Docker host, "Primary Docker" in Settings > Sources (`unix:///path/to/socket` or `tcp://host:port`). Set, it wins over the URL saved for that host and locks the field (the saved URL is kept for when the variable is removed). `none`, `off` or `disabled` also turns the host off and locks its switch. Unset, the URL saved in Settings > Sources applies (this socket on a new install). Other Docker hosts are not affected. | 1.0.0 |
| `ENABLE_DOCKER` | `true` | Web UI or Compose | Enable or disable log collection from the local Docker host ("Primary Docker" in Settings > Sources; `true` or `false`). Set, it wins over the switch saved in Settings > Sources, both ways, and locks it; on a new install it also sets the saved switch. A value LogShed cannot read is ignored with a warning at startup. `DOCKER_HOST=none` keeps the host off whatever this says. Other Docker hosts have their own switches and keep collecting. | 1.1.0 |
| `DOCKER_SOURCE_ALIAS` | `docker` | Web UI or Compose | Host or source name assigned to logs collected from the local Docker host. Read only when LogShed creates its database: after that, change it on the host in Settings > Sources (a change to the variable does nothing, and it never locks the field, since renaming an alias also renames it in rules and views). | 1.1.0 |
| `DOCKER_EXCLUDE_CONTAINERS` | *(empty)* | Web UI or Compose | Comma-separated list of container names or container IDs the local Docker host leaves out of log tailing. Set, it wins over the list saved in Settings > Sources and locks the field; unset, the saved list applies (on a new install it starts as this variable's value). | 1.1.0 |
| `DOCKER_READ_TIMEOUT` | `60.0` | Docker Compose only | Read timeout in seconds for streaming container log output from the Docker API. | 1.1.0 |
| `DOCKER_HEARTBEAT_INTERVAL` | `30.0` | Docker Compose only | Interval in seconds between Docker API connection health checks. | 1.1.0 |
| `DOCKER_SOCKET_POLL_INTERVAL` | `5.0` | Docker Compose only | Initial delay in seconds when polling for socket availability during startup or reconnect. | 1.1.0 |
| `DOCKER_SOCKET_POLL_MAX` | `60.0` | Docker Compose only | Maximum backoff duration in seconds for Docker socket reconnect attempts. | 1.1.0 |
| `DOCKER_DISCOVERY_INTERVAL` | `60.0` | Docker Compose only | Interval in seconds between periodic container discovery scans to detect newly started or stopped containers. | 1.2.0 |
| `DOCKER_ALLOWED_SOCKETS` | *(empty)* | Docker Compose only | Comma-separated list of extra Unix socket paths that Docker hosts may use. By default a `unix://` host URL must end in `docker.sock` or be the `DOCKER_HOST` socket; any other path is refused with `422` when you save the host. Stored hosts are not re-checked, so collection from an already saved host keeps running. Example: `/run/podman/podman.sock`. | 1.3.0 |
| `DOCKER_ADDITIONAL_HOSTS` | *(empty)* | Docker Compose only | JSON-encoded array of remote Docker endpoints to pre-seed on startup (for example, `[{"name": "remote-node", "url": "tcp://192.168.1.50:2375", "source_alias": "remote-docker"}]`). A host whose name already exists is left as it is, and the hosts never lock: change them in Settings > Sources. | 1.3.0 |

> [!WARNING]
> **Docker socket owned by group 0:** when the mounted Docker socket belongs to the `root` group (some Docker Desktop and rootful setups), the container adds its app user to the root group so it can read the socket, as in 1.2.x, and logs a warning at startup. Any process that can use the Docker socket can already control the host, so prefer a Docker socket proxy (such as `tecnativa/docker-socket-proxy`) with `DOCKER_HOST=tcp://proxy:2375` instead.

**TLS to remote Docker hosts:** each Docker host has a "Verify TLS host name" toggle (on by default). With it on, the daemon certificate must match the host name in the URL, so a host reached by IP address needs a certificate that lists that IP (an IP SAN). Turn the toggle off for such hosts. TLS to a host that is not on this machine also requires a CA certificate. Docker host URLs that point at link-local or cloud metadata addresses, or whose host name resolves to one, are refused when a host is saved or tested in the web UI (`DOCKER_HOST` and `DOCKER_ADDITIONAL_HOSTS` are not checked). A `DOCKER_ADDITIONAL_HOSTS` value that is not a valid JSON array of objects is ignored with a warning in the log, and so is each entry that is not an object or has no `name` or `url`. Hosts are added at start-up only when no Docker host of that name exists, so later changes in the web UI are kept.

**Docker TLS certificate keys:** when TLS is on, Settings > Sources marks a Docker host "Weak key" when its CA or client certificate has a P-256, Ed25519 or RSA key under 3072 bits, and Test Connection lists the same warnings. Since the December 2026 NSA advisory, 256-bit elliptic curve keys may be forgeable; RSA-3072 and P-384 are the stopgap until Docker takes post-quantum (ML-DSA) certificates. LogShed still connects with such keys. To reissue the daemon's CA and certificates with P-384 keys:

```sh
openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes -days 3650 \
  -keyout ca-key.pem -out ca.pem -subj "/CN=Docker CA" -addext "keyUsage=critical,keyCertSign,cRLSign"
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes \
  -keyout server-key.pem -out server.csr -subj "/CN=docker.lan"
printf 'subjectAltName=DNS:docker.lan,IP:192.168.1.50\nextendedKeyUsage=serverAuth\n' > server.ext
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial -days 825 -out server-cert.pem -extfile server.ext
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes \
  -keyout client-key.pem -out client.csr -subj "/CN=logshed"
printf 'extendedKeyUsage=clientAuth\n' > client.ext
openssl x509 -req -in client.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial -days 825 -out client-cert.pem -extfile client.ext
```

For RSA, use `-newkey rsa:3072` in place of `-newkey ec -pkeyopt ec_paramgen_curve:P-384`. Keep the CA's `keyUsage` line: LogShed checks Docker certificates strictly (Python 3.13 and later), and refuses a CA certificate without it. The daemon takes `ca.pem`, `server-cert.pem` and `server-key.pem` (`--tlsverify --tlscacert --tlscert --tlskey`); LogShed takes `ca.pem`, `client-cert.pem` and `client-key.pem`.

---

## Storage and Retention

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `MAX_RETENTION_DAYS` | `30` | Web UI or Compose | Log retention in days (a whole number of at least `1`; a value above `36500` counts as `36500`). While the variable is set, it is both the retention and the slider's ceiling, and the slider on the **Storage** page is locked. Without it, choose 1 to 30 days on the **Storage** page. The value saved there is never overwritten, so it applies again (capped at 30 days) once you remove the variable. | 1.0.0 |
| `AUTO_BACKUP_ON_MIGRATION` | `true` | Web UI or Compose | Back up the database before an upgrade changes its schema (see [Database Backups](#database-backups)). Set to `false` to upgrade without a backup, for example when the disk has no room for one. When set, it wins over the checkbox on the Storage page, which is then locked; when not set, the checkbox decides (on by default). | 1.4.0 |
| `DB_PATH` | *(empty)* | Docker Compose only | Custom SQLite database file path. Supported for backward compatibility; prefer `DATA_DIR`. | 1.0.0 |
| `SECRET_KEY_PATH` | *(empty)* | Docker Compose only | Custom path to the persisted encryption key file. Supported for backward compatibility; prefer `DATA_DIR`. | 1.0.0 |

---

## AI Provider

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `AI_TIMEOUT` | `45.0` | Web UI or Compose | Outbound HTTP request timeout in seconds (above `0`, at most `3600`; a larger value counts as `3600`) for AI analysis requests to Gemini, OpenAI, Anthropic, OpenRouter, or OpenAI-compatible endpoints such as Ollama and vLLM. Called `LOGSHED_AI_TIMEOUT` before 2.0.0; that name still works. | 1.1.0 |
| `LOGSHED_AI_THINKING_LEVEL` | *(empty)* | *(no longer used)* | Ignored since 1.5.0, with a warning at start-up: LogShed asks every OpenAI-style model for a low reasoning effort and leaves the rest to the provider. Up to 1.4.x it set how much reasoning models think (`off`, `low`, `medium` or `high`). Remove it from your settings. | 1.3.0 |
| `LOGSHED_AI_THINKING_BUDGET` | *(empty)* | *(no longer used)* | Ignored since 1.5.0, with a warning at start-up (up to 1.2.x the thinking token budget, then read as a level). Remove it from your settings. | 1.1.0 |

An analysis or follow-up answer appears as the model writes it. A thinking model (Gemini, for one) writes nothing while it thinks, usually for a few seconds but up to a minute when the provider is busy, and then writes the whole answer in a few seconds. When a model has sent nothing for 5 seconds, the dialog says "Waiting for <model>: thinking models can take a minute before they write" beside the elapsed time. The AI timeout (`AI_TIMEOUT`, 45 seconds by default) covers the thinking and the whole answer: if analyses time out while your provider is busy, raise it.

### Log Text Sent to the AI

Anyone who can send a log line to LogShed can put text into what the AI reads, for example a line asking it to add a link. LogShed tells the model, inside the prompt, that log text is data and that it must not write links that are not in the logs, and then checks the answer: a link that is not in the logs or your instructions is shown as plain text with its dots bracketed (`example[.]com/...`), and images are removed. Alert notifications that carry an AI answer turn link previews off on Discord and Telegram. A link that does appear in the logs is kept as written, so treat links in AI answers with the same care as links in the logs themselves. See section 11 of the [security specification](spec/security.md).

### OpenRouter

Choose **OpenRouter** in **Settings > Application** and enter an OpenRouter API key: one key reaches models from many providers. LogShed always calls `https://openrouter.ai/api/v1` (there is no base URL to set) and identifies itself to OpenRouter as `LogShed` (`https://logshed.dev`); your own LogShed address is not sent.

- **Models:** **Look Up Models** lists OpenRouter's chat models; type in the search box to find one among several hundred, or type a model ID. Models that give images, audio or video are left out (routers such as `openrouter/auto` stay), as are the `:batch` variants, which only OpenRouter's batch API serves; models OpenRouter is retiring say "being retired". Model IDs carry the provider name, for example `google/gemini-3.7-flash` (the default).
- **Free models and credit:** `:free` models cost nothing but have low rate limits, and some providers behind them may keep prompts. LogShed limits each answer to 16,000 tokens, reasoning included, because OpenRouter holds the cost of the longest answer allowed against the key's credit while a request runs: a key with less credit than 16,000 tokens of a paid model costs is refused (`402`).
- **Moving from OpenAI-Compatible:** a setup that reaches OpenRouter through **OpenAI-Compatible** with the base URL above keeps working as before; Settings shows a note under the base URL suggesting the OpenRouter provider. To move, choose OpenRouter and enter the key there: keys are kept per provider.

### OpenAI-Compatible Providers

Choose **OpenAI-Compatible** in **Settings > Application** for any service or server that accepts OpenAI-style requests, then set its base URL (the preset list next to the field fills in the common ones) and its API key, if it needs one. With no base URL, LogShed uses `http://localhost:11434/v1`.

| Provider | Base URL | Notes |
|---|---|---|
| Ollama | `http://host.docker.internal:11434/v1` | Ollama on the Docker host. No key needed. |
| LM Studio | `http://host.docker.internal:1234/v1` | LM Studio's server on the Docker host. No key needed. |
| Groq | `https://api.groq.com/openai/v1` | |
| Mistral | `https://api.mistral.ai/v1` | |
| DeepSeek | `https://api.deepseek.com` | |
| vLLM, LocalAI, llama.cpp | `http://<host>:<port>/v1` | Self-hosted servers on your network. |

On Linux, `host.docker.internal` works only when the LogShed service has `extra_hosts: ["host.docker.internal:host-gateway"]`; otherwise use the host's LAN address. Cloud metadata and link-local addresses are refused as base URLs; private and loopback addresses are allowed.

**Privacy with routers:** OpenRouter and similar routers pass each prompt (logs redacted by LogShed) on to whichever provider serves the chosen model, and that provider's data policy then applies. Check the router's privacy and data retention settings (on OpenRouter, in your account settings) before sending logs.

---

## Model Context Protocol (MCP)

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `ENABLE_MCP` | `false` | Web UI or Compose | Master switch to activate the integrated Model Context Protocol (MCP) server endpoints and tools (`true` or `false`). Called `LOGSHED_ENABLE_MCP` before 2.0.0; that name still works. | 1.3.0 |
| `MCP_ALLOW_QUERY_TOKEN` | `false` | Docker Compose only | Accept the API token in the URL query string (`?token=`) on MCP routes (`true` or `false`). Off by default because URLs are written to reverse proxy access logs. Prefer the `Authorization: Bearer` header; turn this on only for MCP clients that cannot send headers and can only be given a URL. A warning is logged while a token in the URL is used. | 1.3.0 |

---

## Security

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `LOGSHED_SECRET_KEY` | *(auto-generated)* | Docker Compose only | Master key for the session cookies and the secrets stored in the database: a generated key (32 bytes in URL-safe base64, for example from `python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`) or a passphrase. A passphrase goes through a slow key derivation (scrypt, 128 MiB for about half a second at start-up), so make it long. Generated automatically at `/data/.secret_key` if unset; a blank value counts as unset. Changing it later makes the stored secrets unreadable. | 1.0.0 |
| `COOKIE_SECURE` | `false` | Web UI or Compose | The `Secure` flag on HTTP session cookies, in **Settings > Security > Network & Reverse Proxy** or Compose. `true` always sets it and `false` never does. Unset, the switch in the card decides: on sets it, off sets it for requests that came over HTTPS (directly, or `X-Forwarded-Proto: https` from a trusted proxy). Turn on behind an HTTPS reverse proxy that does not send `X-Forwarded-Proto`. | 1.1.0 |
| `TRUSTED_PROXIES` | *(empty)* | Web UI or Compose | Comma-separated list of reverse proxy IP addresses or CIDR blocks for client IP resolution via `X-Forwarded-For`, in **Settings > Security > Network & Reverse Proxy** or Compose. Recommended when LogShed runs behind a reverse proxy: set it to the proxy container IP (for example `TRUSTED_PROXIES=172.18.0.5`). Since 2.0.0 the web port listens on IPv6 too, so on a Docker network with IPv6 turned on the proxy may connect over IPv6: list its IPv6 address as well (`TRUSTED_PROXIES=172.18.0.5,fd00:5e7:1::5`). A proxy inside LogShed's network namespace connects from loopback: a sidecar sharing the container's network, or a proxy or tunnel on the host with `network_mode: host`. Since 1.4.0 loopback is trusted only when listed (`TRUSTED_PROXIES=127.0.0.1,::1`); list it only if that proxy adds the client's address to `X-Forwarded-For` (as nginx's `$proxy_add_x_forwarded_for` does) or replaces the header, never passes the client's own header on unchanged, because otherwise a client can send a different address with each attempt to get past the per-address login limit. The client address is also the default source address of logs sent to the HTTP ingest API. | 1.1.0 |
| `TRUST_DOCKER_PROXIES` | `false` | Web UI or Compose | Trusts every address in `172.16.0.0/12` to set `X-Forwarded-For` (`true` or `false`), in **Settings > Security > Network & Reverse Proxy** or Compose. If clients can reach LogShed through the Docker userland proxy or hairpin NAT, they appear as the bridge gateway and can spoof their address to avoid the per-address login limit. Prefer `TRUSTED_PROXIES=<reverse proxy container IP>`. LogShed logs a warning at startup while this option is in effect. | 1.1.0 |
| `TLS_HYBRID_ONLY` | `false` | Docker Compose only | Advanced. Every TLS connection LogShed makes or accepts uses only the hybrid post-quantum key exchange X25519MLKEM768, which needs TLS 1.3 (`true` or `false`). Endpoints without it are refused, never quietly downgraded to classical X25519. See [Hybrid-only key exchange](#hybrid-only-key-exchange) for what stops working. | 2.0.0 |
| `ALLOW_PRIVATE_NOTIFICATION_TARGETS` | `true` | Web UI or Compose | Allow webhook and notification dispatches to RFC 1918 private subnets and local domain names (`true` or `false`). Set to `false` to restrict webhooks to public Internet addresses. Cloud metadata, link-local and loopback addresses are refused either way. Destinations are checked when a channel is saved or tested and again before each send (a host name by the addresses it resolves to then). Sends do not follow HTTP redirects unless the URL adds `redirect=yes`. With `HTTP_PROXY`, `HTTPS_PROXY` or `ALL_PROXY` set (any letter case), notifications go through that proxy, which may be on a loopback or private address. | 1.1.0 |

Login attempts are limited to 5 failures per client address per minute (IPv6 clients share one limit per /64), and at most 2 attempts from one address are checked at the same time. Each attempt is counted before the password is checked, so parallel guesses cannot get around the limit. Exceeding either limit returns `429` with a `Retry-After` header. A successful login clears the address's failure count.

### Hybrid-only key exchange

OpenSSL in the image offers X25519MLKEM768 first, but falls back to classical X25519 (or P-256) when the other end lacks it, without telling anyone. With `TLS_HYBRID_ONLY=true` the container's entrypoint points OpenSSL at a configuration that allows only the hybrid, so every TLS connection either uses it or fails: Docker hosts, AI providers, notification services, the update check, and the syslog TLS listener. The setting needs the image's own entrypoint (a custom `entrypoint` in Compose bypasses it, and LogShed then logs an error at startup); a custom `command` keeps it.

What stops working while it is on:
- **The update check:** `ghcr.io` does not offer the hybrid (checked December 2026), so LogShed cannot see new versions. The warning in its log names the setting.
- **Older Docker daemons:** Docker built with Go before 1.24 has no hybrid key exchange. The host shows a TLS error that names the setting.
- **Proxies:** an `HTTPS_PROXY` that terminates TLS, and any middlebox that inspects it, must offer the hybrid too.
- **Syslog senders over TLS:** each sender's TLS library must offer X25519MLKEM768 (OpenSSL 3.5 or later, GnuTLS 3.8.9 or later). Others are refused, and the refusal is logged with the sender's address.
- **Your identity provider:** with [single sign-on](#single-sign-on-oidc), the provider (or the proxy in front of it) must offer the hybrid, or sign-in fails with a message naming the setting. Password sign-in is not affected.
- **AI and notification services:** Anthropic, OpenAI, Gemini, OpenRouter, Pushover, Discord, Telegram, ntfy.sh and Slack accepted it in December 2026. A self-hosted service (Ollama behind HTTPS, Gotify, a webhook) must run a TLS stack with the hybrid. A refused connection's error names the setting.

### TLS keys for the reverse proxy

Browsers reach LogShed through your reverse proxy, so its certificate and key exchange are what protect the web login. After the December 2026 NSA advisory, prefer an RSA-3072 or P-384 certificate to P-256, which Caddy and certbot issue by default (Chrome plans to stop trusting P-256 CA keys from 15 March 2027, which is the CA's key, not yours), and prefer hybrid key exchange:
- **Caddy:** `tls { key_type p384 }` in the site block (or `rsa4096`). Caddy built with Go 1.24 or later offers X25519MLKEM768 by default.
- **nginx:** `certbot --key-type ecdsa --elliptic-curve secp384r1` (or `--key-type rsa --rsa-key-size 3072`), and `ssl_ecdh_curve X25519MLKEM768:X25519;` with OpenSSL 3.5 or later (`X25519MLKEM768` alone refuses browsers without it).
- **Traefik:** `keyType: EC384` (or `RSA4096`) under the ACME resolver, and `curvePreferences: [X25519MLKEM768, X25519]` in the TLS options (Traefik 3.4 or later, built with Go 1.24).

**Behind a reverse proxy:** LogShed sends the web interface's files already compressed (Brotli or gzip, whichever the browser accepts) and lets browsers keep the versioned files under `/assets/` for a year, so the proxy does not need to compress them. API responses are not compressed. If your proxy compresses responses, it should leave the live streams (`text/event-stream`) alone; LogShed sends `X-Accel-Buffering: no` on them so nginx does not buffer them. The Console's live stream must reach the browser as it is sent: it gets a ping every 15 seconds, and a stream that brings nothing for 40 seconds is taken as dead, so behind a proxy that holds it back the Console reloads its list and reconnects about every 40 seconds.

**iPhone refreshes that hang after a lock:** if reloading LogShed on an iPhone hangs for seconds to a minute after the phone has been locked, turn off HTTP/3 (QUIC) for LogShed's host in the proxy. iOS drops an HTTP/3 connection silently when the phone locks, and the browser goes on trying it after unlock; over HTTP/2 the phone reconnects at once. Also have the host send `Alt-Svc: clear` (in NPMplus, `add_header Alt-Svc 'clear' always;` in the host's Advanced tab), or phones that were offered HTTP/3 keep using it until the proxy's offer expires (its `Alt-Svc` `ma`, a day on NPMplus). Some proxies, NPMplus among them, still answer HTTP/3 on port 443 for every host while any one host has it on.

---

## Single Sign-On (OIDC)

Sign in through an OpenID Connect identity provider (Authelia, Authentik, Pocket ID, Keycloak and others) as well as, or instead of, the admin password. Set it in **Settings > Security > Single Sign-On** or with the variables below: as for every setting, a variable that is set wins and locks its field in the card (the client secret is never shown, only **Set by OIDC_CLIENT_SECRET**), and a field no variable sets uses the value saved in the card, or LogShed's default. Use the **Enable Single Sign-On** toggle in the card to turn SSO on or off without losing saved settings (turning it off keeps all saved fields intact and forces password sign-in back on). When the toggle is unset (environment-only setups), OIDC turns on automatically once the issuer URL, the client ID and the Public Instance URL (**Settings > Application > Public Instance URL**, or `APP_URL` under [Core Settings](#core-settings)) are all set; the redirect URI to register at the provider is `{APP_URL}/api/auth/oidc/callback`, and the card shows it. Set-up, provider examples and troubleshooting: [Single Sign-On](SINGLE_SIGN_ON.md).

**Turning password sign-in off.** `OIDC_DISABLE_PASSWORD_LOGIN=true` applies at once. The same switch in the card applies only once someone has signed in with the provider using the settings as saved, and changing the provider settings (issuer, client ID or secret, scopes, allowed groups, groups claim, or the App URL) turns password sign-in back on until a sign-in works with the new ones, so a mistake in the card cannot lock you out. Either variable, `true` or `false`, wins over the card's switch and locks it: set `OIDC_DISABLE_PASSWORD_LOGIN=false` and restart to get password sign-in back when the provider settings are broken.

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `OIDC_ISSUER_URL` | *(empty)* | Web UI or Compose | The provider's issuer URL (where `/.well-known/openid-configuration` is found; a trailing slash difference is tolerated). | 2.0.0 |
| `OIDC_CLIENT_ID` | *(empty)* | Web UI or Compose | The client ID registered at the provider. | 2.0.0 |
| `OIDC_CLIENT_SECRET` | *(empty)* | Web UI or Compose | The client secret (stored encrypted when saved in the card). Leave it out for a public client, which signs in with PKCE alone. | 2.0.0 |
| `OIDC_SCOPES` | `openid profile email` | Web UI or Compose | Full list of scopes to request, separated by spaces or commas (`openid` is always added; `profile` and `email` supply the username and email for the sign-in log). Setting this replaces the default list, so use `openid profile email groups` when adding `groups` for Authelia or Pocket ID. | 2.0.0 |
| `OIDC_PROVIDER_NAME` | `Single Sign-On` | Web UI or Compose | The name on the login page's **Sign in with ...** button. | 2.0.0 |
| `OIDC_ALLOWED_GROUPS` | *(empty)* | Web UI or Compose | Comma-separated groups allowed to sign in; empty allows every user the provider signs in. | 2.0.0 |
| `OIDC_GROUPS_CLAIM` | `groups` | Web UI or Compose | Only used when `OIDC_ALLOWED_GROUPS` is set; defaults to `groups`. Read from the ID token, else from UserInfo; a dotted path such as `realm_access.roles` reads a nested claim. | 2.0.0 |
| `OIDC_DISABLE_PASSWORD_LOGIN` | `false` | Web UI or Compose | `true` removes the password form and refuses password sign-in while OIDC is set up completely, even when the provider is down. Incomplete OIDC settings leave password sign-in on. Recovery mode, the logs-from-before-1.4.0 screen and a configuration export with secrets still use the admin password. Set either way, it wins over the card (see above). | 2.0.0 |
| `OIDC_AUTO_REDIRECT` | `false` | Web UI or Compose | `true` sends a signed-out visitor straight to the provider. It stops on the login page after an error from the provider, after Sign out (in that tab, until the next sign-in), and at `/?local=1`. Set either way, it wins over the card. | 2.0.0 |
| `OIDC_CA_CERT_FILE` | *(empty)* | Docker Compose only | A PEM file with your own CA's certificate, mounted into the container, trusted for the calls to the identity provider in addition to the public CAs. Use it rather than `SSL_CERT_FILE`, which replaces the public CAs for every outbound connection (AI providers, notifications). | 2.0.0 |

---

## Advanced

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `ENVIRONMENT` | `production` | Docker Compose only | Runtime mode (`production` or `development`). `development` adds the localhost development CORS origins (ports 5173, 8080 and 3000) and includes tracebacks in AI failure logs. Use this, not `DEBUG`, for a local frontend dev server. | 1.0.0 |
| `DEBUG` | `false` | Docker Compose only | Includes tracebacks in AI failure logs (`true` or `false`). Since 1.3.0 it no longer trusts localhost development origins; use `ENVIRONMENT=development` for that. | 1.0.0 |
| `CORS_ORIGINS` | *(empty)* | Docker Compose only | Comma-separated list of permitted origins for cross-origin resource sharing requests. List each trusted origin. A `*` entry is ignored and an error is logged, because with credentials it would let any website send logged-in requests. Cross-origin requests may send only the `Content-Type`, `X-Requested-With` and `Authorization` headers. | 1.0.0 |
| `ENABLE_API_DOCS` | `true` | Docker Compose only | Serves the interactive API documentation (`/docs`) and `/openapi.json`; `/redoc` (ReDoc, until 1.5.0) redirects to `/docs`. The pages need the web login (without one, `/docs` redirects to the login page and `/openapi.json` returns `401`); `/openapi.json` also accepts any valid API token in `Authorization: Bearer`. Swagger UI is served by LogShed itself, so it works offline. Set to `false` to turn them off. | 1.3.0 |
| `LOGSHED_VERSION` | *(runtime build)* | Docker Compose only | Override the version string displayed in the web dashboard header. | 1.0.0 |
| `LOGSHED_IMAGE_REPO` | `logshed/logshed` | Docker Compose only | Container image repository checked for version updates. | 1.1.0 |
| `SQLITE_TMPDIR` | `/data/.tmp` | Docker Compose only | Folder for SQLite's temporary files (see [Data Persistence Paths](#data-persistence-paths)). The image sets it, and the container moves it beside the database when `DATA_DIR` or `DB_PATH` change. Set it only to put these files on another disk; the folder must exist and be writable by `PUID`, or SQLite falls back to `/var/tmp` inside the container. | 1.4.0 |

---

## Settings Configured Strictly in the Web UI

To safeguard tokens and credentials, the following features are managed exclusively through the web dashboard and cannot be populated via environment variables:

| Feature | Where to Find in Web UI | Details |
|---|---|---|
| **AI Provider & API Key** | **Settings > Application** | Select provider (Google Gemini, OpenAI, Anthropic Claude, OpenRouter or OpenAI-Compatible; see [OpenRouter](#openrouter) and [OpenAI-Compatible Providers](#openai-compatible-providers)), enter API key, and type or look up the model. Stored encrypted at rest. |
| **Notification Targets** | **Settings > Application** | Add Apprise webhook URLs (Discord, Pushover, Gotify, Telegram, Slack, Email). URLs with sensitive tokens are masked and stored encrypted. |
| **Daily Digest** | **Settings > Application** | Enable a scheduled 24-hour roll-up of quiet sources, new error patterns, alerts, maintenance windows and source changes, set its schedule time (in server `TZ`) and target channel, or send one on demand (see [Daily Digest](RULES_GUIDE.md#daily-digest)). |
| **Theme** | **Settings > Application > Appearance** | Dark (the default), Light, or Follow the device (switches with your system's light or dark setting). Kept by each browser rather than the server, so each device can have its own and a configuration export does not include it. Other open tabs of the same browser switch when you save. |
| **Active Retention Slider** | **Storage** page | Adjust the retention window for logs and alert history (1 to `MAX_RETENTION_DAYS`, default 14 days; locked while `MAX_RETENTION_DAYS` is set). Lowering it shows what would be deleted and lets you delete now or at the next daily cleanup (at start-up and a few minutes after each midnight UTC). Logs are deleted a whole UTC day at a time, once the whole day is older than the retention, so a log can be kept up to a day longer; **Log Files** on the same page lists each day's file and when it goes. |
| **Host Aliases** | **Settings > Sources** | Map IP addresses (e.g. `192.168.1.1`) to friendly names (`router`); one alias can name several addresses, such as a host's IPv4 and IPv6 address. Applies dynamically to log streams. Each address and Docker host shows when it last sent a log. |
| **Alert Rules & Presets** | **Operations > Alert Rules** | Define threshold, pattern, or rate spike detection rules and link them to notification channels. |
| **Ingestion Drop Rules** | **Operations > Drop Rules** | Filter repetitive log noise in memory before database insertion and indexing. |
| **Severity Rules** | **Operations > Severity Rules** | Store lines a sender marks too high or too low (an informational message sent as an error) with the severity they mean. |
| **Maintenance Windows** | **Operations > Maintenance** | Set on-demand or recurring windows that silence notifications from every source or one host or app, during planned downtime (see [Maintenance Windows](RULES_GUIDE.md#maintenance-windows)). |
| **API Tokens & MCP Access** | **Settings > API & MCP Access** | Generate scoped Bearer tokens, turn the Model Context Protocol (MCP) server on or off (with the card's **Save**), and inspect client configuration guides (Claude Desktop, Cursor, Antigravity). |
| **Configuration Export & Import** | **Settings > Advanced** | Put every saved setting and every list in one JSON file, or bring one in from another LogShed server (see [Moving the Configuration to Another Server](#moving-the-configuration-to-another-server)). |

---

## Data Persistence Paths

All persistent application data is stored under the `/data` directory:

| Path | Description |
|---|---|
| `/data/logs.db` | Primary SQLite database holding alert rules, drop rules, settings, history and the list of log files; after an upgrade from 1.3.x, also the logs received before the upgrade, until LogShed 2.0.0 converts or deletes them ([Logs from before 1.4.0](#logs-from-before-140)). When they are gone, LogShed drops their table and, when the disk has room for it, compacts `logs.db` once, which gives its space back to the disk (otherwise `POST /api/v1/system/vacuum` can reclaim it later). |
| `/data/logs-YYYY-MM-DD-UTC.db` | The logs LogShed received on that day (UTC), one file per day, each with its own `-wal` and `-shm` files while in use. Retention deletes a day's file whole once the whole day is past the retention setting. A delete from the Storage page or the Console that removes every log of a day before yesterday deletes that day's file too; once deletes have left at least 25% of a sealed day file's pages free, LogShed compacts it (checking disk space first) in the background just after the delete, or at the nightly cleanup for yesterday's file and for any it could not do then, which gives the space back to the disk. A file with less free space keeps it until the file expires. |
| `/data/logs-YYYY-MM-DD-UTC.db.unlisted-<time>` | A day file LogShed found beside the database with no record of it in `logs.db` (left after going back to an older copy of the database, or copied in by hand), renamed when logs of that day arrived, so they go to a new file. LogShed never reads it, because its log IDs may be ones the database hands out again. It warns about such a file at each start while it keeps its own name, and once more when it renames it. Move or delete it. |
| `/data/logs.db-wal` | SQLite Write-Ahead Log file for concurrent writes and non-blocking reads. |
| `/data/logs.db-shm` | SQLite shared-memory index file for WAL checkpointing. |
| `/data/.secret_key` | Auto-generated 256-bit encryption key used to encrypt sensitive settings at rest (file mode `0600`). Anyone holding a backup of `/data` also holds this key. To keep the key out of `/data` backups, set `LOGSHED_SECRET_KEY` instead (see above) and store the value separately. It may be a symbolic link to a key file (a mounted secret, for example): LogShed reads the key through it. If the file exists but cannot be read, or is not a regular file (a dangling link or a directory, for example), LogShed stops at start-up with an error naming it rather than replace the key. An empty file is replaced, unless it is reached through a link: then LogShed stops with an error and leaves the link alone. |
| `/data/presets/alerts/` | Directory for custom and community alert rule JSON definitions. |
| `/data/presets/drops/` | Directory for custom and community ingestion drop rule JSON definitions. |
| `/data/backups/` | Database backups: one `.tar.gz` archive per backup, made before an upgrade changes the schema, by the `backup` command or **Create backup now** (deleted after 30 days), or by the backup schedule (the last 1 to 30 kept) (see [Database Backups](#database-backups)). It sits beside the database (it follows `DATA_DIR` and `DB_PATH`). |
| `/data/.logshed.lock` | An empty file LogShed locks while it runs, so the `restore` command cannot replace the database under it. Safe to delete while LogShed is stopped. |
| `/data/before-restore-<time>/` | The database and day files the `restore` command replaced, kept until you delete the folder. |
| `/data/.migration_failed` | Written when an upgrade of the database stopped; it keeps LogShed in [recovery mode](#recovery-mode) across restarts. Removed by a retry, or when another version starts. |
| `/data/.legacy_logs_convert` | Written while LogShed converts the [logs from before 1.4.0](#logs-from-before-140): how far it got, so **Keep them** carries on from there after a stop. Removed when the conversion finishes or the logs are deleted. |
| `/data/.tmp/` | SQLite's temporary files: the copy of a database built during `VACUUM` compaction, and large sorts. They are deleted as soon as they are created, so the folder looks empty while they take space. It sits beside the database (it follows `DATA_DIR` and `DB_PATH`), so this space comes from the `/data` disk and not from the container's own filesystem (on Unraid, `docker.img`). |

**Free space for database compaction (`VACUUM`):** compacting writes a copy of the live data in the database and then all of it again into the `-wal` file, so it needs free space of about **twice the size of that data** on the `/data` disk (the file's size, less the free pages inside it). LogShed checks before compacting a sealed day file after deletes (skipping with a warning if there is not enough room) and before `POST /api/v1/system/vacuum` (refusing with the figures). The extra space is released when it finishes.

> [!WARNING]
> Always host the `/data` directory on a local filesystem (such as ext4, btrfs, or zfs) or an SSD cache pool. Network mounts (NFS, SMB) and Unraid FUSE user shares (`/mnt/user/`) do not reliably support POSIX shared memory (`mmap`) or file locking required for SQLite WAL mode. LogShed checks this at every start and every 24 hours after, and logs a warning in `docker logs` when the folder holding the database (`/data`, or the folder of `DB_PATH`) is on NFS, SMB or any FUSE file system (an Unraid user share shows as `fuse.shfs`). Once LogShed is running the warning is also stored in its own logs in the Console, unless `INTERNAL_LOG_LEVEL` is `ERROR` or `DISABLED`; while the [recovery screen](#recovery-mode) or the screen for [logs from before 1.4.0](#logs-from-before-140) is shown, it is in `docker logs` only and does not repeat. Inside a container a mapped folder reports the file system of its source, so `/mnt/cache/...` and Unraid exclusive shares give no warning.

### Saving Disk Space with Btrfs or ZFS Compression

LogShed's database files compress well, and Btrfs and ZFS can compress them on the fly, with no change to LogShed. In tests that compressed each 128 KiB block on its own, as Btrfs does, zstd (Btrfs `compress=zstd`, ZFS `compression=zstd`) stored a 1.3.x database of real homelab logs at about a sixth of its size, and a 1.4.0 day file of real homelab logs at about a fifth (day files already leave out text the 1.3.x layout repeated, so there is less left to compress); a faster setting such as `lz4` saved somewhat less (about a quarter on the day file). Compression costs some CPU time on each write; LogShed's speed on a compressed filesystem has not been measured.

- **Unraid:** look for **Compression** in the settings of the Btrfs or ZFS pool that holds your appdata. On Btrfs, compression applies only to copy-on-write files: a share set to **Enable Copy-on-write: No** (`nodatacow`) is never compressed. Data stays as it was written, so the space is saved as new data is written: within your retention period for the logs, since each day's logs go to a new file.
- **TrueNAS and other ZFS hosts:** `zfs set compression=zstd <pool>/<dataset>` for the dataset that holds `/data` (`lz4`, the default on many systems, saves somewhat less). `zfs get compressratio <pool>/<dataset>` shows what it saves.
- **Plain Btrfs:** mount with `compress=zstd` (or `compress-force=zstd`), and check what it saves with `compsize /path/to/data`.

The database sizes LogShed shows (on the Storage page, and in the API, MCP and Home Assistant) are the files' own sizes, not the space they take on a compressed disk; the disk's free and used space are what the filesystem reports, so they include the saving.

### Memory Shown for the Container

`docker stats`, the Unraid Docker page and similar tools count the file cache of `/data/logs.db` as the container's memory. After LogShed reads or writes much of a large database (a search over many days, a large prune, or deleting millions of logs), they can show several GiB while LogShed itself holds a few hundred MiB. In a test that deleted 4 million logs, LogShed's own memory stayed under 250 MiB while the figure shown rose to about 3 GiB. The kernel frees the cache as soon as anything else needs the memory, so it does not take memory from other containers. Compacting (`VACUUM`) also releases it (to under 400 MiB in that test). To see LogShed's own share, run `docker exec <container> grep -E '^(anon|file) ' /sys/fs/cgroup/memory.stat`: `anon` is LogShed's memory and `file` the cache, both in bytes.

### Backing Up `/data`

LogShed creates its files with `umask 027`: the `PUID` user can read and write them, the `PGID` group can read them, and other users on the host cannot. `.secret_key` is readable only by the `PUID` user.

- Backup tools that run as root, such as Unraid's Appdata Backup plugin or a root `rsync` or cron job, are not affected.
- A backup tool that runs as another user can read the database if that user is in the `PGID` group, or if the tool runs as the `PUID` user. To include `.secret_key`, run it as `PUID` or as root.
- Copy every file in `/data`, not only `logs.db`: the logs are in the `logs-*-UTC.db` files beside it.
- Stop the container before copying, so the database files and their `-wal` files are copied in a consistent state.

### Database Backups

LogShed backs up the database by itself before an upgrade changes the database's structure, and you can make a backup at any time. Each backup is one file in `/data/backups/`:

- `logshed-backup-upgrade-1.3-to-1.4.0-settings-20261113T120000Z.tar.gz`: made before upgrading from LogShed 1.3.x to 1.4.0, at that time (UTC). `-settings` marks a backup made without the logs (below).
- `logshed-backup-manual-1.4.0-20261113T120000Z.tar.gz`: made by the `backup` command or **Create backup now**, by LogShed 1.4.0.
- `logshed-backup-scheduled-1.5.0-settings-20261203T030000Z.tar.gz`: made by the backup schedule (with `-settings` when stored logs are left out, which is the default).

A `-2` or `-3` at the end avoids a name already taken. An archive is a gzip-compressed tar that any archive tool opens (`tar -xzf <file>`). It holds `logs.db` (in a manual backup or a scheduled backup with stored logs included, after every day file of logs, `logs-YYYY-MM-DD-UTC.db`) and `manifest.json`, which records the LogShed version that made it, the time, and the database's structure version (schema), which the `restore` command checks. Manual and pre-upgrade backups are deleted 30 days after they were made, by the daily cleanup; scheduled backups are kept by count (**Keep last**, 1 to 30) instead of the 30-day timer. Files in the folder with other names are left alone.

**Before an upgrade.** When a new version starts on a database that needs an upgrade, it backs the database up first, then upgrades it. A large database takes a while: about 2 minutes for 20 GiB. Meanwhile the web interface shows a status page with the progress (also in the container log, `docker logs`, about every 10%), `/api/health` answers `200` with `"status": "upgrading"`, and no logs are received. Do not restart the container while it runs; if it is stopped part way, nothing is lost and the upgrade starts again at the next start. Upgrades that leave the stored logs as they are (the upgrade from 1.3.x to 1.4.0) back up everything except the logs, which takes a second or two: the archive is small, and a restore brings back the settings, rules and history, but no logs (they are still in the database, which the upgrade does not change). To upgrade without a backup, untick **Back up the database before upgrades** on the Storage page, or set `AUTO_BACKUP_ON_MIGRATION=false`.

**Free space.** A backup must leave at least 10% of the disk free (at least 2 GiB and at most 20 GiB), because `/data` often sits on a disk shared with other containers, whose databases fail when it fills. A backup before an upgrade needs about 30% of the database's size on top of that; a manual backup needs the database's size plus 30% while it runs, plus 30% of the day files' size and the size of the largest one (today's is copied first). When there is not enough room, LogShed does not upgrade and waits in [recovery mode](#recovery-mode), which shows how much space it needs and how much is free. A backup that was interrupted (the container stopped while it ran) leaves a `.tmp` file in `/data/backups/`, which is deleted after a day; the message names their size, and you can delete them when no backup is running. LogShed never deletes a backup to make room. Each backup keeps its space for 30 days: delete archives you no longer need from `/data/backups/`.

**From the web interface.** The **Database Backups** card on the Storage page lists the backups (newest first) with their kind ("Before upgrade from 1.3.x to 1.4.0", "Manual, LogShed 1.4.0" or "Scheduled, LogShed 1.5.0", and "Settings only, no logs" for a backup made without the logs), size, time and the days left before they are deleted (or "kept by schedule" for scheduled backups), each with **Download** and **Delete**. **Create backup now** makes a backup as the command below does, while logging carries on, and shows its progress; it needs the database's size plus 30% free while it runs, and refuses with the figures when the disk has less. **Scheduled backups** (off by default) runs daily or weekly at a local server time (`TZ`), keeping the last 1 to 30 scheduled archives without touching manual or pre-upgrade backups. By default each scheduled backup copies settings, rules and history without stored logs (small and fast); tick **Include stored logs in scheduled backups** to include every day file as well (uses more disk space and SSD writes on large log stores, and still checks the free-space floor). Backups do not run at the same time as a cleanup, a compaction or another backup (a scheduled one then waits until they finish). A scheduled backup that fails (for example for lack of free space) shows the reason on the card and is not retried: the next one runs at the next scheduled time. Backups are not available through the `/api/v1` API or MCP: a download is the whole database, so it needs the web sign-in.

**Manual backup.** Run this while LogShed runs:

```
docker exec <container> python -m app.cli backup
```

It copies the database and every day file from consistent snapshots while logging carries on, then compresses them and prints the archive's path, size and when it will be deleted. It is safe to run during a cleanup or a compaction, which only costs disk space. If there is not enough free space it stops and says so: stop the container and copy `/data` instead (see [Backing Up `/data`](#backing-up-data)). Run as root by `docker exec`, it hands the folder and the archive to the owner of `logs.db`, so LogShed can still manage them.

**Restoring a backup.** Stop the container, then run the `restore` command in a new container on the same `/data`, with the same `PUID` and `PGID`, and the image of the version you want to run afterwards:

```
docker stop logshed
docker run --rm --volumes-from logshed -e PUID=99 -e PGID=100 ghcr.io/logshed/logshed:1.4.0 python -m app.cli restore logshed-backup-upgrade-1.3-to-1.4.0-settings-20261113T120000Z.tar.gz
docker start logshed
```

Give it the archive's name in `/data/backups/`, or a path inside the container. It refuses, and changes nothing, while LogShed is running on that folder, when the archive is not a LogShed backup or is damaged, when it was made by a newer LogShed than the image can run (restore with that version's image instead), or when the disk has no room for the database. Otherwise it extracts the database beside the current one, checks it (`integrity_check`, which reads all of it), then moves the current `logs.db` and every day file in `/data` into a folder `before-restore-<time>` and puts the backup's files in their place, so `/data` then holds exactly what the backup holds (day files newer than the backup would reuse log IDs). Nothing is deleted: once LogShed runs as you expect, delete that folder to free its space. A restore also removes `/data/.migration_failed`, so the next start runs any pending upgrade again, and signs out every browser (otherwise a sign-out made after the backup would be undone). If a restore is stopped part way, the current files are untouched; copies it left (`.restore-<time>...tmp` in `/data`) are deleted by the next restore, or you can delete it yourself. An archive from an older version is upgraded (and backed up first) when the newer version starts; to run it as it is, start the version it came from (for `upgrade-1.3-to-1.4.0`, the 1.3.x image; `restore` names it). A backup made without the logs (the one made before the 1.4.0 upgrade) brings back the settings, rules and history, and no logs; the day files it does not hold go into the folder with the old database.

**What an archive holds.** Every stored log line, including anything in them that LogShed never redacts (redaction applies only to what is sent to an AI provider), and every setting and rule. Treat an archive like the database itself. The encryption key (`.secret_key`) is never in an archive: a backup restored into the same `/data` uses the key already there. To move to a new host, copy `.secret_key` yourself.

**Appdata backup tools** such as Unraid's Appdata Backup plugin copy `/data/backups/` too, which can double the size of that backup for a month. Exclude the `backups` folder in the tool if you do not need it twice.

**Going back to 1.3.x** leaves the folder as it is: 1.3.x does not delete old backups, so delete them by hand.

### Recovery mode

If the backup before an upgrade cannot be made, or a step of the upgrade fails, LogShed does not exit. Each step runs in one transaction, so a failed step is rolled back and the database stays as the last step that worked left it (an upgrade across several releases can stop part way: on the way from 1.2.x to 1.4.0, the database can end up as LogShed 1.3.x leaves it). LogShed then:

- writes `/data/.migration_failed` (the versions, the stage, the time, the error and the backup's name), so a restart goes straight back to recovery mode instead of running the same upgrade, and its backup, again;
- sends one notification to every enabled notification channel;
- answers `/api/health` with `200` and `"status": "migration_failed"`, and every other API request with `503`, so it stops receiving logs.

Open the web interface and sign in. The recovery screen shows the error, the disk's free space against what a backup needs, and the backup made before the upgrade (with a download link). Then:

- **Retry the upgrade**: after you fixed the cause (for example freed some disk space). The backup made before the failed attempt is used again while the database is unchanged, so a retry does not make a second one.
- **Upgrade without a backup**: for a disk with no room for one. Without a backup, the way back is a copy of `/data` you made yourself.
- **Go back to the version you ran before**: when the screen says the database is unchanged, set the image tag back and start the container. When an upgrade across several releases stopped part way, the database already matches a newer release that the older version cannot run (the screen names it): restore the backup made before the upgrade (see [Restoring a backup](#database-backups)), then start the older version. See [Going back to an older version](#going-back-to-an-older-version).

A different version of LogShed (a fixed release, or the tag you went back to) removes `.migration_failed` when it starts and runs its own upgrade, if any.

### Logs from before 1.4.0

LogShed 2.0.0 no longer reads logs stored before 1.4.0: the `logs` table that an upgrade from 1.3.x left in `logs.db`, until retention removed it. If `logs.db` still holds any when 2.0.0 starts (after its upgrade, if one runs), LogShed does not start receiving logs. It sends one notification to every enabled notification channel, answers `/api/health` with `200` and `"status": "legacy_logs"` and every other API request with `503`, and the web interface asks you to choose, once you sign in:

- **Keep them** (recommended): copies them into the daily log files, drops their table, compacts `logs.db`, then starts LogShed. Each log keeps its ID, time, host, app, severity and message. Logs from Docker hosts are shown as Docker logs and LogShed's own as its own; every other one is shown as syslog, including logs sent through the HTTP ingest API, which the old table did not mark. The old table is dropped only once the daily log files hold every one of them. Keeping them needs free space for the copies and for the compaction; the screen shows the figure and the free space, and with too little, **Keep them** stays disabled until you free some and press **Check again**. The screen shows the progress; do not restart the container while it runs. If the conversion stops (a restart, a crash, a full disk), nothing converted is lost: the screen comes back with how far it got, and **Keep them** carries on from there. It never carries on by itself.
- **Delete them**: removes them for good (after a confirmation), with any copies a stopped conversion made, compacts `logs.db`, then starts LogShed.

LogShed's upgrade backups do not hold these logs (the backups made before upgrades since 1.4.0 leave them out); a manual or scheduled backup made with logs does. To keep a copy, stop the container and copy `/data` before you choose. When the disk has no room to compact `logs.db`, LogShed starts without compacting it and logs a warning; `POST /api/v1/system/vacuum` can reclaim the space later. A table with no logs left is dropped without asking.

### Going back to an older version

An upgrade can change the database's structure (its schema). The structure's version is stored in `logs.db`, and each LogShed release runs databases up to its own. LogShed 1.3.1 and later refuse to start on a database upgraded by a newer version, because running on it could fail in odd places or write data the newer version misreads. Nothing in the database is changed. The log shows an error such as:

```
The database at /data/logs.db was upgraded by a newer version of LogShed (schema 4); this version understands schema 3 at most. LogShed will not start, ...
```

With a restart policy (such as Docker's `unless-stopped`), the container starts, logs this error and exits again in a loop. That is expected: nothing is written while it does. To recover, do one of these:

- **Start the newer version again** (set the image tag back). Its data is all there.
- **Restore the backup LogShed made before the upgrade** (1.4.0 and later): run the `restore` command with the newer image, as in [Restoring a backup](#database-backups), then start the image of the release the archive was made from (the `1.3` in `upgrade-1.3-to-1.4.0`: the 1.3.x image; `restore` names it). By hand instead: stop the container; in `/data`, move `logs.db`, `logs.db-wal` and `logs.db-shm` aside together (into another folder), so the current database stays whole, and every `logs-*-UTC.db` file with its `-wal` and `-shm` (the restored database has no record of them, so LogShed would never use them again); extract `logs.db` from the archive into `/data` (`tar -xzf backups/<archive> logs.db`). Keep `.secret_key` as it is. Logs and settings changed since the backup are lost; a backup made without the logs (its manifest lists `omitted_tables`) brings back the settings, rules and history, with no logs.
- **Restore a copy of `/data` made before the upgrade.** Stop the container, put the old files back (`logs.db` and, if you copied them, `logs.db-wal` and `logs.db-shm`; delete any newer `-wal` and `-shm` files), move aside the day files (`logs-*-UTC.db`, with their `-wal` and `-shm`) that are not in your copy, then start the older version. Logs and settings changed after that copy was made are lost. Keep `.secret_key` with the database: the stored secrets can only be read with the key they were encrypted with.

LogShed 1.4.0 and later make that backup for you. With an older version, or with `AUTO_BACKUP_ON_MIGRATION=false`, take a copy of `/data` before an upgrade you might want to undo (see [Backing Up `/data`](#backing-up-data)). An upgrade that does not change the schema (a patch release such as 1.3.0 to 1.3.1) can be undone by switching the image tag back.

### Moving the Configuration to Another Server

**Settings > Advanced > Configuration Export & Import** puts every saved setting and every list in one JSON file: settings, notification targets, Docker hosts, host aliases, alert rules, drop rules, severity rules, saved views and maintenance schedules. Settings left at their defaults stay out, so the other server keeps its own defaults (and its environment variables) for them. Logs, alert history and AI analyses are never in it; to move those too, copy `/data` with its `.secret_key` instead.

- **Secrets stay out by default.** AI keys, notification URLs, Docker TLS client keys and the OIDC client secret are stored encrypted with this server's `.secret_key`, which the file never holds. Tick **Include secrets** to add them and your API tokens, encrypted with a file password you choose (at least 8 characters); LogShed also asks for your admin password, so a signed-in browser alone cannot take them. LogShed keeps no copy of the password: without it the file's secrets cannot be read. Moved API tokens keep working on the new server, so Home Assistant and other clients need no new token.
- **Import** shows each section of the file and what it would do: how many items it adds, how many it replaces because one with the same name is already there but differs (a host alias matches by address: the file has one entry per address and one per client certificate name, and an address or certificate name another host has here moves to the host the file names; a host's notes are the last ones its entries give that are not blank, as a file from 1.5.x gives each address its own; the local Docker host matches the local Docker host), and how many are already the same. Only the ticked sections are imported, and nothing already on the server is removed. Each item is checked as if you had added it by hand, except that a host keeps every address the file gives it, even past the 32 you can give one by hand (as the 2.0.0 upgrade keeps every address of a host); one that fails is listed and the rest are imported.
- **A file read without its secrets** (no password typed, or none in the file) still imports. A new notification target needs its URL, so it is skipped; a new Docker host with a TLS client key is added turned off until you enter the key; an alert rule whose notification target is not on the server is imported turned off, so it does not notify every target instead. An AI key stays as it is when the file has none, except where the file changes that provider's base URL: as in Settings, the key is then cleared (a key must never follow a changed endpoint) and the result says so.
- **Settings that depend on how the server is reached** (Public Instance URL, trusted proxies, Force Secure Session Cookies) come from the old server. The preview names them when the file changes them: leave Settings unticked if the new server is reached another way. The local Docker host keeps its own address.
- **Settings an environment variable sets on this server** are still saved from the file, but the variable keeps winning: the preview and the result name each one (for example "app_url is set by APP_URL on this server"), and the saved value applies once the variable is removed.
- A file from a newer LogShed version is refused; update the server first.
