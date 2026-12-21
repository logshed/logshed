# MCP client configuration

Depending on where your AI assistant runs relative to your LogShed server, choose one of the three setup options below.

LogShed serves MCP over two transports:

- **Streamable HTTP** at `/api/v1/mcp` (also `/mcp`): the standard transport for network MCP clients. The API token is checked on every request. An open event stream (`GET` with `mcp-session-id`) is closed when its token is revoked or loses `logs:read`.
- **Legacy SSE was removed in LogShed 2.0.0.** A client set up for it (`GET /api/v1/mcp/sse` without `mcp-session-id`, then `POST /api/v1/mcp/messages`) now gets `410 Gone` naming `/api/v1/mcp`, and LogShed logs one warning: point the client at `/api/v1/mcp` with a Streamable HTTP transport. A client that already speaks Streamable HTTP at `/api/v1/mcp/sse` keeps working there.
- A request body over 1 MiB gets `413` on every HTTP transport; MCP messages are a few KB.
- **stdio** (`python -m app.cli mcp`, see [Claude Desktop (Same-Machine Docker)](#claude-desktop-same-machine-docker)): runs inside the container and needs no token.

Network clients must send the token in the `Authorization: Bearer <token>` header (a raw token as the whole `Authorization` value also works). Tokens in the URL query string (`?token=`) are refused, because URLs are written to reverse proxy access logs, which LogShed may then ingest. If your MCP client cannot send custom headers and can only be given a URL, set the environment variable `MCP_ALLOW_QUERY_TOKEN=true` to accept `?token=` on the MCP routes. It is off by default, and LogShed logs a warning whenever a token arrives in the URL.

## Claude Desktop (Remote Server / Proxmox / NAS)

Use this method when Claude Desktop runs on your laptop or workstation and LogShed runs remotely on a server (such as Proxmox VE, unRAID, TrueNAS, or a separate Docker host).

Because Claude Desktop communicates strictly through local command-line processes, it uses the Python [`mcp-proxy`](https://github.com/sparfenyuk/mcp-proxy) on your workstation to bridge local standard I/O to LogShed's remote Streamable HTTP endpoint. `mcp-proxy` reads the token from its `API_ACCESS_TOKEN` environment variable and sends it as an `Authorization: Bearer` header:

1. Install `mcp-proxy` from PyPI on your workstation with [`uv`](https://docs.astral.sh/uv/) (or `pipx install mcp-proxy`):
   ```bash
   uv tool install mcp-proxy
   ```
   Do not use `npm install -g mcp-proxy`: the npm package with that name is a different tool that serves a local stdio server over HTTP and cannot connect to LogShed. If Claude Desktop reports that `mcp-proxy` cannot be found, set `"command"` below to the full path printed by `which mcp-proxy` (`where mcp-proxy` on Windows).
2. Open Claude Desktop settings:
   - macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
   - Windows: `%APPDATA%\Claude\claude_desktop_config.json`
   - Linux: `~/.config/Claude/claude_desktop_config.json`
3. Add the following entry to `mcpServers`:
   ```json
   {
     "mcpServers": {
       "logshed": {
         "command": "mcp-proxy",
         "args": [
           "--transport=streamablehttp",
           "http://<YOUR_LOGSHED_IP_OR_HOST>:8080/api/v1/mcp"
         ],
         "env": {
           "API_ACCESS_TOKEN": "ls_live_YOUR_ACTUAL_TOKEN_HERE"
         }
       }
     }
   }
   ```
4. Restart Claude Desktop. You will see the LogShed hammer/tool icon appear in the chat composer.

---

## Cursor / Windsurf / Antigravity (Remote Streamable HTTP)

Use this method for modern AI coding editors with native network MCP support (such as Cursor, Windsurf, or Google Antigravity). These clients connect directly over Streamable HTTP at `/api/v1/mcp` (also served at `/mcp`) without intermediary proxy tools.

1. Open your project or global MCP configuration:
   - In Cursor: Go to **Cursor Settings > Features > MCP**, or edit `.cursor/mcp.json`.
   - In Windsurf: Go to **Settings > Model Context Protocol** (Windsurf accepts either `"url"` or `"serverUrl"`).
   - In Antigravity CLI: Add to your active MCP configuration file.
2. Add the following configuration:
   ```json
   {
     "mcpServers": {
       "logshed": {
         "url": "http://<YOUR_LOGSHED_IP_OR_HOST>:8080/api/v1/mcp",
         "headers": {
           "Authorization": "Bearer ls_live_YOUR_ACTUAL_TOKEN_HERE"
         }
       }
     }
   }
   ```
3. Save and refresh the server list.

---

## Claude Desktop (Same-Machine Docker)

Use this method when Claude Desktop runs on the exact same physical workstation as your LogShed Docker container. In this setup, Claude Desktop can attach directly to the container process using standard input/output without network proxies:

1. Edit your `claude_desktop_config.json`:
   ```json
   {
     "mcpServers": {
       "logshed": {
         "command": "docker",
         "args": [
           "exec",
           "-i",
           "logshed",
           "python",
           "-m",
           "app.cli",
           "mcp"
         ]
       }
     }
   }
   ```
   Replace `logshed` in `args` with your container's name if it differs (the Unraid template names it `LogShed`).
2. Restart Claude Desktop.

The stdio server reads the same database as the web process (`DB_PATH`, or `logs.db` in `DATA_DIR`). To point it at another database file, add `"--db-path", "/path/to/logs.db"` after `"mcp"` in `args`. The **Model Context Protocol** switch must be on in that database's settings.

The stdio server runs as a separate process inside the container, with full access (it needs no token, because only someone who can run `docker exec` can start it). Two limits follow from that:

- **Live counters:** the ingestion queue depth, ingest rate and dropped-log counters live in the memory of the web process, so `get_system_metrics` returns them (and `udp_receive_errors`, the loop lag figures and `syslog_tls`) as `null` and sets `live_counters_available` to `false`. Figures read from the database (error counts, storage, alert state, maintenance status and the newest backup) are reported as usual. The sources' last-seen times are the ones the web process saves once a minute, so they can be up to a minute old.
- **Maintenance timing:** `enable_maintenance` and `disable_maintenance` write to the database at once, but the web process picks up the change on its next maintenance sweep, within 30 seconds. Both tools add a `note` saying so.
