# Maintenance windows

**Operations > Maintenance** holds back alerts while you work on a machine: start a window on demand (for 1, 4, 8 or 24 hours, or until a time you choose) or on a daily, weekly or monthly schedule. Home Assistant, the REST API (`POST /api/v1/maintenance/enable`) and MCP start the same windows.

Each window can optionally target a **Host**, an **App**, or both:
- **No target**: every alert notification is held back while the window runs (alerts are still recorded in History).
- **Targeted (host, app or both)**: only the target is covered. Its logs are stored and shown as usual, but count towards no alert rule, and every other alert is sent. A rule that watches several hosts then fires only on what the other hosts send.

The host matches a log's name as the Console shows it or its IP address, and the host and app can be patterns such as `nas*` or `192.168.1.*`. With both, a log must match both. Logs are always stored during maintenance windows; use drop rules to discard recurring noisy logs permanently. API and MCP callers that still pass `log_handling: "drop_errors"` keep working and are applied as `silence_alerts`.

While any window without a target runs, every notification is held back, whatever other windows run beside it. Schedules saved before LogShed 1.4.0 have no mode or target, so they silence every alert notification as they did. A session started with a target before the upgrade, and still running after it, covers only its target from then on.
