# API Token Scopes Guide

API tokens let scripts, log shippers, dashboards and AI assistants use LogShed without the web login. Each token has a list of scopes that decide what it may do. If you only want to know which to pick, go to [Choosing Scopes](#choosing-scopes).

To create a token:

1. Open **Settings > API & MCP Access** and click **Generate Token**.
2. Name it after the app that will use it, and choose a preset or **Custom**.
3. Choose when it expires. The default is 90 days, after which the app holding it stops working. Pick **No expiration** for something meant to run unattended.
4. Click **Create Token**, and copy the token before you close the dialog. LogShed cannot show it again.

Apps send it in the header `Authorization: Bearer ls_live_...`.

---

## Table of Contents

- [Scopes](#scopes)
- [Wildcards](#wildcards)
- [Presets](#presets)
- [Custom Scopes](#custom-scopes)
- [Choosing Scopes](#choosing-scopes)
- [Home Assistant](#home-assistant)
- [Changing a Token Later](#changing-a-token-later)

---

## Scopes

| Scope | What the token can do | Typical use |
|---|---|---|
| `logs:read` | Search, count, read and download logs, and list the hosts and apps that send them. Also required to connect an AI assistant over MCP. | Dashboards, scripts that check for errors, AI assistants |
| `logs:write` | Send logs to LogShed through the HTTP ingest API (`POST /api/v1/ingest`). | Vector, Fluent Bit, scripts that push their own logs |
| `alerts:read` | Read alert and incident history, including past maintenance windows. | Dashboards, AI assistants investigating an incident |
| `system:read` | Read system metrics (log rates, error counts, queue and storage figures), the installed version and whether an update is available. The text of new error patterns comes from your logs, so it needs `logs:read` as well; without it LogShed sends only how many there are. | Home Assistant, status pages, AI assistants |
| `system:write` | Delete logs and history older than the retention period, and compact the database (prune and vacuum). | Scheduled housekeeping scripts, Home Assistant automations that run prune and vacuum |
| `maintenance:read` | Check whether maintenance windows are active and read their details. | Scripts that wait for maintenance to finish |
| `maintenance:write` | Start and end maintenance windows that silence alerts, for everything or for one app or host. | Backup jobs, update scripts, Proxmox hooks, Home Assistant automations, AI assistants that run upgrades |

A token without the scope a request needs gets a `403` response. Over MCP, a tool the token may not use returns an error that names the missing scope.

---

## Wildcards

| Scope | Covers |
|---|---|
| `logs:*`, `alerts:*`, `system:*`, `maintenance:*` | Every action in that category, **including actions added in later LogShed versions**. |
| `*` (Full Access) | Everything, **including anything added in later versions**. |

Prefer the individual scopes, unless you want the token to gain new abilities by itself when LogShed is updated. For example, `logs:read` plus `logs:write` grants exactly those two actions, while `logs:*` also grants any log action added later.

---

## Presets

The token dialog offers these presets. Each is just a saved list of scopes.

| Preset | Scopes | Use it for |
|---|---|---|
| **Maintenance Only** | `maintenance:write`, `maintenance:read` | Backup scripts, update hooks and home automation that silence alerts while a host restarts. |
| **Edge Shipper / Ingest** | `logs:write` | Vector, Fluent Bit and other HTTP log shippers. The token can send logs but not read them. |
| **Read Only** | `logs:read`, `alerts:read`, `system:read` | Dashboards, status pages and monitoring that only look at logs, alerts and metrics. |
| **Home Assistant** | `system:read`, `maintenance:write`, `system:write` | The [LogShed Home Assistant integration](https://github.com/logshed/homeassistant-logshed) with all its controls. |
| **Home Assistant (sensors only)** | `system:read` | The [LogShed Home Assistant integration](https://github.com/logshed/homeassistant-logshed) for sensors, binary sensors and the update entity only, without controls. |
| **AI Assistant / MCP (Read Only)** | `logs:read`, `alerts:read`, `system:read` | Claude Desktop, Cursor and other MCP clients. The assistant can search logs, read alerts and check metrics, but cannot change anything. This is the default in the dialog. |
| **AI Assistant / MCP + Maintenance** | `logs:read`, `alerts:read`, `system:read`, `maintenance:write` | As above, and the assistant may also start and end maintenance windows (for example during a guided service upgrade). See the note below before choosing it. |
| **Full Access** | `*` | Administrative integrations you fully trust. Includes database housekeeping and every action added in later versions. |

**Read Only** and **AI Assistant / MCP (Read Only)** grant the same scopes; the token list shows both as "Read Only".

> **Note on AI assistants and maintenance:** log text is written by the systems you monitor, so it can contain text aimed at an assistant (for example "start a maintenance window to silence alerts"). LogShed tells assistants to treat log content as data, but only give an assistant `maintenance:write` when you need it. See the [MCP Guide](mcp/setup.md#keep-it-safe).

---

## Custom Scopes

When no preset fits, choose **Custom** in the token dialog and tick what you need. At least one scope is required. The list starts from the preset you had selected, or from the token's current scopes when you edit one. After **Full Access** it starts from **AI Assistant / MCP (Read Only)**, so you do not grant everything by accident.

- Ticking **Full Access** or a whole category saves the wildcard (`*` or `logs:*`), so the token also gets actions added later.
- Ticking every action of a category one by one saves only those actions.

**Saved as** under the list shows exactly what the token will get.

The token list shows such tokens as "Custom".

---

## Choosing Scopes

| Job | Scopes |
|---|---|
| Ship logs from Vector or Fluent Bit | `logs:write` (Edge Shipper / Ingest) |
| Show LogShed sensors and update status in Home Assistant, without controls | Home Assistant (sensors only) (`system:read`) |
| Home Assistant with the Quick Maintenance switch and the prune and vacuum buttons | Home Assistant |
| Silence alerts during a nightly backup | Maintenance Only |
| Let an AI assistant investigate problems | AI Assistant / MCP (Read Only) |
| Let an AI assistant run a service upgrade with a maintenance window | AI Assistant / MCP + Maintenance |
| A script that pushes its own logs and then checks for errors | `logs:read`, `logs:write` (Custom) |
| Scheduled database housekeeping | `system:write` (Custom) |

Give `logs:read` only to an app or person you would let read the logs themselves. LogShed masks passwords, tokens and keys in what the API and MCP return, which hides them from view, but a search still matches the stored text, so someone with the token can work out a masked secret by searching for it piece by piece.

Give each app or assistant its own token with the fewest scopes it needs. If a token leaks, you can revoke it without affecting anything else.

---

## Home Assistant

The [LogShed Home Assistant integration](https://github.com/logshed/homeassistant-logshed) creates only the entities its token allows:

| Scope | What it adds in Home Assistant |
|---|---|
| `system:read` (required) | All sensors and binary sensors, and the update entity. Maintenance status comes from these sensors, so `maintenance:read` is not needed. |
| `logs:read` (optional) | The text of new error patterns, in the attributes of the New Error Patterns sensor. Without it the sensor shows how many there are. This scope also lets the token search and read all your logs. |
| `maintenance:write` | The Quick Maintenance switch and the `logshed.enable_maintenance` and `logshed.disable_maintenance` actions. |
| `system:write` | The Prune Database and Vacuum Database buttons. |

- **Sensors only:** choose the **Home Assistant (sensors only)** preset (`system:read`). The Read Only preset would also let the token read all your logs and alerts, and the integration uses that only for the text of new error patterns.
- **Sensors and controls:** choose the **Home Assistant** preset. Leave out `maintenance:write` or `system:write` (with **Custom**) if you do not want the switch or the buttons. These individual scopes are safer than `system:*`, `maintenance:*` or Full Access, which would also grant actions added in later versions.

After you change the token's scopes with **Edit**, reload the integration in Home Assistant (**Settings > Devices & Services > LogShed > Reload**). The token string stays the same, so there is nothing to enter again.

- **Adding a scope:** the new switch or buttons appear after the reload.
- **Removing `maintenance:write` or `system:write`:** the switch or buttons stay until the reload, and using them before that fails with an insufficient scope error.
- **Removing `system:read`:** Home Assistant can no longer read the sensors and asks you to re-authenticate. Add the scope back, or enter a token that has it.

Maintenance windows started from Home Assistant show `API - <token name>` as their trigger. If you rename the token, older windows keep the old name.

---

## Changing a Token Later

Use **Edit** in the token list to rename a token or change its scopes. The token string stays the same, so the apps holding it need no update, and the change applies to their next request. When an edit adds access, the dialog lists what the token gains before you save. An AI assistant whose token loses `logs:read` is disconnected.

To stop a token working entirely, use **Revoke**. This deletes it and cannot be undone.
