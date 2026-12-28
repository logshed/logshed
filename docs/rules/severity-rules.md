# Severity rules

Some devices send harmless messages as errors. An OpenWrt router can report `plugin "rrdtool" successfully loaded` as an Error, and apcupsd sends `UPS Self Test completed: Battery OK` as an Alert. A severity rule stores such lines with the severity they should have had, so they stop setting off alerts and showing red in the Console. The logs are kept. To discard them instead, use a [drop rule](drop-rules.md).

## Create a rule from a log

1. In the Console, select the log entry, then **Create Rule from Log** and **Severity Rule**. The host, app, message and original severity are filled in.
2. Shorten the **Message Pattern** to the part that repeats, such as `Self Test completed`.
3. Choose the right severity under **Store As**.
4. Select **Check last 24h** to see which stored logs the rule matches. It compares **Only When Sent As** with the severity those logs were stored with, so a line that another severity rule already changed is compared by its new severity.
5. Select **Create Rule**.

If a severity rule already changed that line, the menu shows **Modify Severity Rule** and opens the existing rule. To start from an empty form, go to **Operations > Severity Rules** and select **New Rule**.

A rule changes only lines that arrive after you save it. Logs already stored keep their severity, and editing or deleting the rule later does not change them back.

## Rule fields

| Field | What it does |
|---|---|
| **Rule Name** | Optional. If you leave it empty, LogShed makes one, such as `apcupsd as Info`. |
| **Hosts or IPs**, **Apps or Containers** | Match only these hosts and apps. They work as in [drop rules](drop-rules.md#rule-fields), including patterns with `*` and `?`. |
| **Message Pattern** | Optional. Text the message must contain, in any letter case, with `*` and `?` as wildcards. Tick the box below it to use a regular expression. |
| **Only When Sent As** | Optional. Match only lines that arrive with this severity. Set it to Error for the router above, and a real Critical from the same app is left alone. |
| **Store As** | The severity to store the line with. |

Fill in at least a host, an app, a message pattern or **Only When Sent As**. Keep the message pattern specific: a rule for all of apcupsd would also hide `UPS battery failed`, while a rule for `Self Test completed` leaves it alone.

## Several rules for the same line

The first enabled rule in the list that matches is used, and the rest are skipped. Drag the rules, or use their arrows, to change the order.

Severity rules run before drop rules and alert rules, so both see the new severity. So do the Console, search and the daily digest.

## See the original severity

A small corner mark on the severity badge in the Console shows that a rule changed it. Hover over the mark to see the original. You can hide the marks with **Mark logs whose severity was rewritten by a rule** under **Settings > Application > Appearance**.

When you open the log, its details show the original too, for example `Sent as Alert (1)`. For stored logs this works for syslog and Docker lines while the rule is still enabled. It is not shown for stored logs that came through the HTTP ingest API, LogShed's own logs, or several lines joined into one, such as a traceback.

## Counters, export and import

Each rule counts the lines it changed. The **More actions** (`...`) menu has **Reset all counters**, **Export all rules** and **Import rules (JSON)**, and you can export a single rule from the list. Severity rules are also part of the file under **Settings > Advanced > Configuration Export & Import**.
