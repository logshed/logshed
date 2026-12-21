# Severity rules

Some senders mark lines with a severity their text does not mean: an OpenWrt router sends many routine messages as errors (`<27>... collectd[10565]: plugin_load: plugin "rrdtool" successfully loaded.` arrives as Error), apcupsd sends `UPS Self Test completed: Battery OK` as Alert, and Supervisor writes `[CRIT]` before a warning about its own settings. A severity rule stores such lines with the severity they mean, so they stop raising alerts and showing red in the Console.

Severity rules are under **Operations > Severity Rules**.

| Field | Description |
|---|---|
| **Rule Name** | Optional. Left empty, the name is the apps (or hosts) and the new severity, for example `apcupsd as Info`. |
| **Hosts or IPs**, **Apps or Containers** | As for drop rules: lists of names or patterns with `*` and `?`; a line matches when any host and any app match. |
| **Message Pattern** | Optional text the message must contain (case-insensitive), with `*` and `?` as wildcards, or a regular expression with the regex box ticked (same time limit and automatic disabling as drop rules). Empty matches every line from the hosts and apps. |
| **Only When Sent As** | Optional. Match only lines that arrive with this severity, for example Error (3) for the router above, so a real Critical from the same app is left alone. |
| **Store As** | The severity a matching line is stored with. |

A rule must name at least a host, an app, a message pattern or a sent severity, and Only When Sent As cannot equal Store As.

**From a log.** In the Console, click a log entry, then **Create Rule from Log** and **Severity Rule**. The dialog starts with the log's host and app, its message (as for a drop rule) and Only When Sent As set to the severity the line arrived with; choose the severity to store it as. When a severity rule already changed that line, the option reads **Modify Severity Rule** and opens that rule instead.

**How they run.** Severity rules run on every received line (syslog, Docker, the HTTP ingest API and LogShed's own lines) before the drop rules. The first enabled rule in the list that matches decides; drag rules, or use their arrows, to change the order. The new severity is what everything after them sees: drop rules' severity range, alert rules, the Console, the live stream, search and the daily digest. A line that is really an alert, such as `UPS battery failed` from apcupsd, is not changed by a rule for `Self Test completed`.

**Sent as.** In the Console list, a row whose severity was rewritten shows a small corner marker on its severity badge (hovering it names the original severity; you can hide these markers under **Settings > Application > Appearance**). The log drawer always shows `Sent as Alert (1)` beside the severity badge when a rule changed a line's severity. LogShed reads this from the stored raw line (the syslog priority, or the level word in a container line), so it is shown for syslog and Docker lines, while an enabled rule still matches the line as sent and gives it its stored severity. Lines from the HTTP ingest API, LogShed's own lines and lines merged from several (a traceback) do not show it.

**What does not change.** A rule changes lines that arrive after it is saved; logs already stored keep their severity, and deleting or editing a rule does not change them back. Each rule counts the lines it changed (reset with **Reset all counters** in the **More actions** menu, as for drop rules). **Check last 24h** counts stored logs the rule would have matched, compared with the severity they were stored with.

Severity rules are exported and imported like drop rules (**Export all rules** and **Import rules (JSON)** in the **More actions** menu, and one rule at a time), and are part of the configuration file under **Settings > Advanced > Configuration Export & Import**.
