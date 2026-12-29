# Daily digest

The daily digest is one message a day that sums up the last 24 hours: which sources went quiet, which errors are new, which alerts fired and how many logs came in. It does not use AI. It is off until you turn it on.

## Turn it on

1. Go to **Settings > Application > Daily Digest** and tick **Enable 24-hour daily digest rollup**.
2. Choose a **Notification Target**, or keep **All Enabled Targets**.
3. Set the **Schedule Time** (default `09:00`). It uses the server's time zone, from the container's `TZ` variable, not your browser's.
4. Save the card.

The first digest arrives the next time the clock reaches that time, so saving never sends one straight away. To see one now, select **Send Digest Now**. This works even while the schedule is off, but it replaces the scheduled digest for the rest of that day.

If LogShed is stopped at the scheduled time, it sends the digest when it starts again that same day.

Every digest is also kept under **Operations > History**. If you have no active notification target, that is the only place it appears.

## What is in it

A section appears only when it has something to show. Each lists up to 3 entries and then says how many more there are, because some notification services cut off long messages.

| Section | What it lists |
|---|---|
| **Quiet sources** | Sources that have been silent longer than your [quiet source rule](quiet-and-rate-rules.md) allows, with the time of their last log. |
| **New error patterns** | Kinds of error (severity Error or worse) seen for the first time in the last 24 hours. To see them all, open **Console > Patterns** and sort by **Newest first**. |
| **Alerts fired** | How often each alert rule fired, most frequent first. |
| **Maintenance windows** | [Maintenance windows](maintenance-windows.md) that ran, with their times. |

The last line gives the totals, for example `Last 24h: 5,000 logs, 12 errors or worse, storage +1.2 MB.`

To get a link in the notification that opens the Console on the last day's errors, set **Public Instance URL** under **Settings > Application**. When there are new error patterns, a second link opens **Patterns** with the newest first.

### On the lock screen

A phone shows only the first lines of a notification until you open it, so the digest starts with what needs a look and names the first few:

```text
4 new error patterns: sshd, plex, nginx and 1 more
3 alerts fired: Disk failing (2), UPS on battery
85 errors or worse in 12,400 logs
```

How many lines fit depends on the phone. The names of sources, apps and alert rules can be read on a locked phone. To prevent that, hide notification previews in the phone's settings. Under **Operations > History**, the digest starts with one line of counts instead.

## When nothing is wrong

If no source is quiet, no error is new and no alert fired, the digest starts with one line instead, such as `28 sources logged, no new error patterns.` In the notification, a line with the errors and logs follows it. Any maintenance windows are still listed.

Once LogShed has more than 48 hours of logs, it also compares the sources with the day before. If that changed, the digest lists what **Stopped logging** and **Started logging**, and the first line may read `28 sources logged (5 fewer than the day before), no new error patterns.`

If no logs arrived at all, it says `No logs received in the last 24 hours.` Check that your devices can still reach LogShed.

> [!TIP]
> A calm digest does not prove that every device is still sending logs. On days with alerts or new errors, the list of sources that stopped is left out. For devices you care about, add a [quiet source rule](quiet-and-rate-rules.md).
