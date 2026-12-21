# Daily digest

LogShed can send a daily 24-hour roll-up of what changed across your logs, without calling an AI model. Configure it under **Settings > Application > Daily Digest** (below **Notification Targets**). Every digest is also recorded under **Operations > History**.

**What the digest includes.** Each section appears only when it has entries, with its total count in the heading and up to 3 rows listed (followed by `and N more`) so notification services with short message limits (such as Pushover's 1,024-character cap) do not cut off the summary or link:

- **Quiet sources**: sources currently past their quiet-source alert window, with each source's last log time (or `no logs seen yet`).
- **New error patterns**: log patterns with an Error or worse log first seen in the last 24 hours, listing the 3 newest with their app, worst severity and redacted template (cut to 60 characters at a word break; extra patterns add `(Console > Patterns, New)`, where you can sort **Console > Patterns** by **Newest first**).
- **Alerts fired**: alert rule firings in the last 24 hours grouped by rule name (most frequent first), leaving out quiet-source recovery records, daily digests, on-demand AI analyses and maintenance records.
- **Maintenance windows**: windows that ran during the last 24 hours, with their scope (if targeted) and start and end times (or `still running`).
- **Console link**: in push notifications (when **Public Instance URL** is set under **Settings > Application**), `Link to LogShed (Last 24h, Error+)` sits right after the opening one-line summary so truncation never drops it. Clicking it opens the Console filtered to the last 24 hours and Error or worse. Digest rows in **History** omit this link.
- **24-hour totals**: a closing line gives the total logs received, the count of errors or worse (severity 3 or lower) and the change in storage (the database and its day files) over the last 24 hours (for example, `Last 24h: 5,000 logs, 12 errors or worse, storage +1.2 MB.`).

**All-clear days and source changes.** When there are no quiet sources, no new error patterns and no alerts fired (and at least one log arrived), one summary line replaces those three sections: `N sources logged, no new error patterns.` (counting each host and Docker app that logged in the last 24 hours). Any maintenance windows that ran still appear below it. If no logs arrived at all, the summary reads `No logs received in the last 24 hours.`.

On an all-clear day, LogShed can also compare reporting sources against the previous 24-hour window, adding the count difference to the summary line (for example, `28 sources logged (5 fewer than the day before), no new error patterns.`) and listing **Stopped logging since the day before** and **Started logging since the day before** below the Console link (each capped at 3 names, then `and N more`). These day-before comparisons appear only when all three conditions hold:

1. **It is an all-clear day**: no quiet sources, no new error patterns and no alerts fired. When something needs attention, those sections and your quiet-source rules take priority, so the started and stopped lists are left out.
2. **The set of reporting sources changed**: compared with the previous 24-hour window, at least one source stopped logging or a new source started. If the exact same sources logged both days, only the source count is shown (`N sources logged, no new error patterns.`). If the total count stays the same because some sources stopped while the same number started, the summary line omits the count difference while the **Stopped logging** and **Started logging** lists still appear.
3. **At least 48 hours of stored logs**: LogShed holds at least one log older than the start of the previous 24-hour window (48 hours ago), and at least one source logged in that earlier 24-hour window. During a new install's first two days, the earlier 24-hour window is incomplete, so no day-before difference or started/stopped lists are shown and only the source count appears.

An all-clear count does not guarantee every expected host reported: a host without a quiet-source alert rule simply drops out of the count (and appears under **Stopped logging since the day before** once 48 hours of logs are stored).

**Scheduling and delivery.** Turn on **Enable 24-hour daily digest rollup**, choose a **Target Channel** (or **All Enabled Channels**) and pick a **Schedule Time** (default `09:00`), then save the card.

- **Server time zone**: the schedule and all timestamps in the digest use the container's `TZ` setting, not the browser's time zone.
- **Next occurrence on save**: enabling the digest or changing its schedule time waits for the next occurrence of that time (tomorrow if today's time has already passed), so saving the card never sends a digest straight away.
- **Missed digests**: if LogShed was stopped when the scheduled time passed, the missed digest is sent once LogShed starts again that same day.
- **Send Digest Now**: generates and sends a digest immediately (even while the schedule is off) and updates **Last sent**. Because **Last sent** records today's date, a manual send skips the scheduled digest for the rest of that day.
- **History-only mode**: when no notification target is active, digests are still generated on schedule (or with **Send Digest Now**) and kept under **Operations > History**.
