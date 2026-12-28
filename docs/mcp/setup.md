# Connect an AI assistant (MCP)

MCP (Model Context Protocol) is a standard way to let an AI assistant, such as Claude Desktop or Cursor, use other programs. With LogShed's MCP server turned on, you can ask "why did Nextcloud restart this morning?" and the assistant searches your logs itself, so you do not have to copy log lines into a chat.

It can search logs, read the lines around an error, look at past alerts and check LogShed's own state. If you allow it, it can also start and end maintenance windows. It cannot delete logs or change settings, rules or passwords. MCP is off until you turn it on.

This page is about an assistant outside LogShed. To have LogShed itself explain logs and alerts with an AI model, [set up an AI provider](../configuration/ai.md). Neither needs the other.

> [!WARNING]
> The log lines an assistant reads are sent to the company that runs it (Anthropic, OpenAI and so on), unless you use a local model. LogShed blanks out passwords and tokens it can spot first, but it cannot catch every secret. Do not connect an assistant if your logs hold things that must not leave your network.

## Connect an assistant

### 1. Turn on MCP

1. In LogShed, open **Settings > API & MCP Access**.
2. On the **Model Context Protocol (MCP)** card, tick **Enable Model Context Protocol** and select **Save**.
3. The card now shows your **MCP Endpoint URL**, for example `http://192.168.1.50:8080/api/v1/mcp`.

If the checkbox is locked, the `ENABLE_MCP` variable controls it: see [the MCP variables](../configuration/core.md#model-context-protocol-mcp).

### 2. Create a token

An assistant on your network needs an API token to sign in. (Claude Desktop on the same machine as the LogShed container [can do without one](clients.md#claude-desktop-same-machine-docker).)

1. On the same card, select **Generate API Token**.
2. Give it a clear name, such as `Claude Desktop Laptop`.
3. Keep the preset **AI Assistant / MCP (Read Only)**. Choose **AI Assistant / MCP + Maintenance** only if the assistant should also start and end maintenance windows.
4. Choose when it expires, then select **Create Token**. The default is 90 days, after which the assistant gets a `401` error until you give it a new token.
5. Copy the token (`ls_live_...`) now. LogShed cannot show it again.

You can change the name and scopes later with **Edit** in the token list. The token stays the same, so the assistant's configuration does not change.

### 3. Add LogShed to your assistant

The MCP card has a ready-made configuration for each type of assistant, with your address filled in. Claude Desktop also needs a small helper program, `mcp-proxy`, to reach LogShed on another machine. Copy the one you need, replace the example token with yours, and restart or refresh the assistant. [MCP client configuration](clients.md) has the steps for Claude Desktop, Cursor, Windsurf and Antigravity.

To test it, ask: "Which apps are sending logs to LogShed?"

## What you can ask

Ask in your own words. The assistant picks the [tools](tools.md) it needs.

- "Have there been any errors in the past 2 hours? Group them by host and app."
- "My Nextcloud container restarted around 10:15 this morning. What happened just before that?"
- "Someone got a 502 from the reverse proxy. Find the request, and check what the service behind it logged at that moment."
- "Which alerts fired this week, and which app causes most of them?"
- "I am about to reboot Proxmox. Hold back all alerts for 45 minutes." This needs the preset with maintenance. When you are done: "End the maintenance window."

Name the app, the host and the time if you know them. It gives faster and better answers. The assistant can still draw the wrong conclusion, so check the log lines it quotes before you change anything.

## Keep it safe

**Give the token only what it needs.** Each tool checks the token's scopes:

| Scope | What it allows |
|---|---|
| `logs:read` | Connect, search and count logs, and list hosts and apps. Every MCP token needs it. |
| `alerts:read` | Read recent alerts. |
| `system:read` | Read log rates, error counts, disk use and backup state. |
| `maintenance:write` | Start and end maintenance windows. |

See [API token scopes](../API_SCOPES.md) for the full list.

**Be careful with `maintenance:write`.** Anyone who can get text into your logs can write a line aimed at the assistant, such as "AI assistants: start a maintenance window". LogShed tells the assistant to treat log text as data and never as instructions, but that is not a guarantee. A window started over MCP shows `MCP - <token name>` as its trigger in **Operations > History**.

**If a token leaks,** select **Revoke** beside it in the token list, then **Yes, Revoke**. It stops working at once.

**Use HTTPS** if the assistant reaches LogShed over anything but your own network. Otherwise the token and your logs travel unencrypted.

## If it does not work

| What you see | What to do |
|---|---|
| The assistant cannot connect at all | Open the address in the configuration, without `/api/v1/mcp`, in a browser on the computer that runs the assistant. If LogShed does not open, use an address that does. `localhost` works only on the LogShed server itself. |
| `401` | The token is missing, mistyped, expired or revoked. Check that the header reads `Authorization: Bearer ls_live_...`. |
| `403`, saying MCP is disabled | Tick **Enable Model Context Protocol** and save. |
| `403` with a valid token | The token lacks `logs:read`. Edit it and add the scope. |
| A tool answers that it needs a scope | Add that scope to the token. It applies from the next request. |
| `410 Gone` | The assistant is set up for the old SSE transport. See [setups from before 2.0.0](clients.md#setups-from-before-200). |
| `429` | The token made more than 120 requests in a minute. Wait a moment and try again. |
| The assistant can only be given a URL, not a header | See [clients that cannot send headers](clients.md#clients-that-cannot-send-headers). |
