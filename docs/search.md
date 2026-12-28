# Search your logs

The **Console** shows new logs as they arrive, and searches the ones LogShed has stored. This page covers the search box, the filters, saved views, the **Patterns** view and downloading logs.

## Use the search box

Type in the search box at the top of the Console. The list changes as you type, and new logs that match are added to it.

| Type | To find |
|---|---|
| `disk time` | Logs with both words. Each matches the start of a word, so `time` finds `timeout`. |
| `io*` | Words that start with `io`. Without `*`, a word of one or two letters matches only that word. |
| `"exact phrase"` | The words in this order. |
| `error OR timeout` | Either word. |
| `auth NOT cron` | The first word without the second. `NOT` needs a word before it. |
| `(error OR timeout) app:sshd` | Either word, from `sshd`. |
| `app:nginx` | An app or container name. |
| `host:pve-node2` | A host name ([host alias](guides/host-aliases.md)). `source:` does the same. |
| `msg:"disk full"` | Message text only. |

The `?` in the search box shows the same list. A few more rules:

- **Capitals and accents do not matter:** `cafe` finds `Café`.
- **A word is found by its start, not its middle:** `cron` finds `crontab`, but not `acronym`.
- **Words without a prefix** are looked for in the message, the app name and the host name.
- **Addresses:** the search box finds an address in the text of a message. To see the logs a device sent from an address, use the **Host / IP** filter.
- **`OR` and `NOT` together:** use brackets to show what belongs together, as in `(error OR warning) token`. Both also work in small letters. To search for the word itself, put it in quotes: `"not"`.
- **A search LogShed cannot read as written**, such as one with an unclosed quote, is done with its plain words instead. The Console then says "Searched as plain words" and why.
- **Apostrophes:** type a space instead. `can't connect` does not find a log with those words, but `can t connect` does.

If a search stops because it takes too long, choose a shorter time range or make the search more specific.

## Filter by host, app, severity or time

The filters are under the search box. On a phone, select the filter icon there. They work together with the search text: a log must match all of them.

| Filter | What it shows |
|---|---|
| **Host / IP** | Logs from the hosts you pick, by name or address. Pick several to see logs from any of them. |
| **App / Container** | Logs from the apps you pick. |
| **Severity** | The severity you choose and everything more severe. |
| **Time** | A recent period such as **Last 1h**, or **Today**. **Custom...** lets you set **From** and **To**. |

The time filter uses the server's time zone, set with [`TZ`](configuration/core.md#core-settings).

**Quick Filters** are buttons for the hosts and apps with the most logs in the list. Select one to add it to the filters, and again to remove it. **Reset** clears the search text and all filters.

The address in your browser contains the search and the filters, so you can bookmark it.

## Save a search as a view

1. Set the search text and the filters.
2. Select **Views**, then **Save View**. On a phone, open the filters and select **Save Current**.
3. Enter a name. Tick **Pin view for quick access** to show the view as a button beside the quick filters.
4. Select **Save View**.

To use a view, select it under **Views**. A view with a period such as **Last 1h** always shows the last hour, not the hour in which you saved it.

## See which messages repeat

Select **Patterns** beside the search box or the filters. LogShed groups lines that differ only in details such as numbers, names and addresses, and shows one row for each group, with how often it occurred. `<*>` stands for a word that changes, and `<**>` for several.

- **To find what fills your logs,** sort by **Most frequent**. **Drop rule** on a pattern [stops LogShed storing those lines](rules/drop-rules.md#drop-a-whole-log-pattern).
- **To find new problems,** sort by **Newest first**, and set **Severity** to **Error (3) and more severe**.
- **To see the logs in a pattern,** select it. Your browser's Back button returns to the patterns.

The filters work here too. The search works a little differently:

- It looks at the pattern's text, so it cannot find a number or address that the pattern shows as `<*>`.
- It also finds a word in the middle of another: `cron` finds `acronym`.
- It ignores brackets, and accents matter.
- It looks for a host name only after `host:`.

Counts go by blocks of 15 minutes, or by whole hours for logs more than 2 days old, so a short period can count a few logs too many.

## Download logs

1. Search for the logs you want. To download only some of them, tick their boxes in the list (not on a phone).
2. Select the download icon above the list, or **Download** in the bar that appears when you tick logs. On a phone, open the `...` menu above the list and select **Download logs**.
3. Choose a **Format**: CSV for a spreadsheet, or NDJSON (one JSON object per line) for a script.
4. If you will share the file, tick **Mask secrets**. LogShed then replaces the passwords, tokens and keys it finds in each message with `[REDACTED]`. It cannot find every secret, so look through the file first.
5. Select **Download**.

A file holds at most the newest 100,000 logs of the search, and its times are in UTC. To get older ones, set **To** before the oldest log in the file and download again. **To** uses the server's time zone, so convert the time in the file first.

While you look at the logs of one pattern, you can download only the logs you tick.

To download logs from a script, use the [REST API](spec/api/endpoints-v1.md#download-logs).
