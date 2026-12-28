# Maintenance windows

A maintenance window holds back alerts while you work on a machine, so a planned reboot does not fill your phone with notifications. Logs are still stored and shown as usual.

## Start one now

1. Go to **Operations > Maintenance**.
2. To cover one machine or app only, choose a **Host**, an **App** or both. Leave both empty to hold back every alert.
3. Select a duration (15 or 30 minutes, or 1, 4, 8 or 24 hours), or pick a **Specific End Time** and select **Set Window**.

The window ends by itself. In the list of active sessions, **Stop Session** ends one window early and **+1h** extends it. **Clear All** ends all of them, including windows started by scripts, Home Assistant or an AI assistant. To end a scheduled window that is running, edit or delete its schedule.

## Repeat it on a schedule

Under **Scheduled Maintenance Windows**, select **Add Schedule** and choose daily, weekly or monthly, a start time and a duration of up to 1440 minutes (24 hours). The start time uses the server's time zone, from the container's `TZ` variable. This suits nightly backups and regular update times.

## Start one from a script

Backup scripts, Home Assistant and other tools can start and end the same windows. The Maintenance tab has ready-made commands under **External Automation (API cURL Snippets)**, which call `POST /api/v1/maintenance/enable`. An AI assistant can do it [over MCP](../mcp/setup.md). Each needs an [API token](../API_SCOPES.md) with `maintenance:write`.

Older scripts that send `log_handling: "drop_errors"` still work, but no logs are dropped: it now does the same as `silence_alerts`.

## What is held back

| Window | What happens |
|---|---|
| **No host or app** | No alert notification is sent, during the window or afterwards. Alerts that fire are still recorded in **Operations > History**, so look there when you finish. |
| **With a host, an app or both** | Logs from that target count towards no alert rule, so they cause no notification and no entry in History. Alerts about everything else are sent as usual. |

The host can be its name in the Console, its IP address or a pattern such as `nas*` or `192.168.1.*`. The app can be a pattern too. If you choose both, a log must match both. If a rule watches several hosts, it still fires on logs from the hosts outside the window.

[Quiet source rules](quiet-and-rate-rules.md) do not report a source that a window covers. When the window ends, the source gets one full waiting time before it is reported. So if a machine does not come back, you hear about it later than usual.

If windows overlap, one without a host or app holds back every alert for as long as it runs. The [daily digest](daily-digest.md) is still sent during maintenance.

To get rid of noisy logs permanently, use a [drop rule](drop-rules.md) instead.
