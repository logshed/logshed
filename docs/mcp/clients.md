# MCP client configuration

How to connect Claude Desktop, Cursor, Windsurf, Antigravity and other assistants to LogShed. First [turn on MCP and create a token](setup.md#connect-an-assistant).

| Your assistant | Use |
|---|---|
| Claude Desktop, with LogShed on another machine (a NAS, Proxmox, Unraid) | [Claude Desktop with a remote LogShed](#claude-desktop-with-a-remote-logshed) |
| Cursor, Windsurf, Antigravity or another client that connects by URL | [Cursor, Windsurf and Antigravity](#cursor-windsurf-and-antigravity) |
| Claude Desktop, with the LogShed container on the same machine | [Claude Desktop (same-machine Docker)](#claude-desktop-same-machine-docker) |

In the examples, replace `<YOUR_LOGSHED_IP_OR_HOST>` with LogShed's address and `ls_live_YOUR_ACTUAL_TOKEN_HERE` with your token. If the file already has an `mcpServers` section, add only the `logshed` entry to it.

## Claude Desktop with a remote LogShed

Claude Desktop starts MCP servers as programs on your own computer. A small program called [`mcp-proxy`](https://github.com/sparfenyuk/mcp-proxy) passes its requests on to LogShed.

1. Install `mcp-proxy` on the computer that runs Claude Desktop, with [`uv`](https://docs.astral.sh/uv/) (or `pipx install mcp-proxy`):
   ```bash
   uv tool install mcp-proxy
   ```
   Do not use `npm install -g mcp-proxy`. The npm package with that name is a different tool and cannot connect to LogShed.
2. Open Claude Desktop's configuration file, or create it if it does not exist:
   - macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
   - Windows: `%APPDATA%\Claude\claude_desktop_config.json`
   - Linux: `~/.config/Claude/claude_desktop_config.json`
3. Add LogShed to `mcpServers`:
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
4. Restart Claude Desktop. LogShed's tools appear in the chat box.

If Claude Desktop says it cannot find `mcp-proxy`, set `"command"` to its full path. `which mcp-proxy` prints it (`where mcp-proxy` on Windows).

## Cursor, Windsurf and Antigravity

These connect to LogShed directly.

1. Open the MCP configuration:
   - In Cursor: Go to **Cursor Settings > Features > MCP**, or edit `.cursor/mcp.json`.
   - In Windsurf: Go to **Settings > Model Context Protocol** (Windsurf accepts either `"url"` or `"serverUrl"`).
   - In Antigravity (app, IDE or CLI): Edit `~/.gemini/config/mcp_config.json`.
2. Add LogShed:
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

For any other client, choose **Streamable HTTP** as the transport, use the same URL, and send the header `Authorization: Bearer <token>`.

## Claude Desktop (same-machine Docker)

If Claude Desktop and the LogShed container run on the same computer, Claude can start LogShed's MCP server inside the container. You do not need a token or `mcp-proxy`, but MCP must still be turned on in LogShed.

1. Add this to `claude_desktop_config.json` (see the paths above):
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

This connection has full access, including maintenance windows, because no token limits it. It also differs in two ways:

- Live figures, such as the current log rate and queue length, are missing (`null`). Error counts, storage, alerts and backups work as usual. The times when sources last sent a log can be up to a minute old.
- Starting or ending a maintenance window takes up to 30 seconds to apply.

The server uses the container's own database. To use another file, add `"--db-path", "/path/to/logs.db"` after `"mcp"` in `args`. MCP must be turned on in that database's settings too.

## Clients that cannot send headers

LogShed refuses a token in the URL (`?token=...`), because reverse proxies write URLs to their access logs, where others may read the token. If your client can only be given a URL, set `MCP_ALLOW_QUERY_TOKEN=true` on the LogShed container and add `?token=<token>` to the URL. Give that client its own token with as few scopes as possible. LogShed logs a warning when a token arrives this way.

## Setups from before 2.0.0

LogShed 2.0.0 removed the old SSE transport. A client that still uses it gets `410 Gone`, and LogShed logs a warning. Change its URL from `/api/v1/mcp/sse` to `/api/v1/mcp` and its transport to Streamable HTTP. For `mcp-proxy`, use the arguments [shown above](#claude-desktop-with-a-remote-logshed). A client that already uses Streamable HTTP at `/api/v1/mcp/sse` keeps working.
