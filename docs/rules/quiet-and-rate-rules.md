# Quiet source and rate spike rules

Rules that watch for a source that stops sending logs, or one that suddenly sends far more.

## Quiet Sources

A Quiet Source rule tells you when a source stops sending logs, which no other rule can: while a device is silent, nothing arrives to match. The preset **A source has sent nothing for 30 minutes** watches every source with one click.

### What it watches
- **No hosts and no apps:** every host alias (one source per alias name, whichever of its addresses or client certificate names sent last) and every enabled Docker host, as **Settings > Sources** lists them.
- **Hosts:** the aliases and Docker hosts they match, by name, address or an alias's certificate name (wildcards allowed), and any address written out in full that no alias has.
- **Apps:** exact names only (no `*` or `?`). With hosts, each app on each host is a source of its own; without hosts, the app from any host.
- **List sources** in the form shows the sources the rule would watch and when each last sent a log.

When each source last sent a log is what **Settings > Sources** shows. LogShed keeps a last-seen time per app only for apps an enabled Quiet Source rule names, so an app is watched from its first log after the rule is saved.

### When it fires
- A source counts as quiet once it has sent nothing for the whole window. All sources that go quiet in the same check share one notification and one Incident History entry, so a network outage sends one message, not one per device.
- It fires once per quiet spell, not again until the source has sent logs. With **Tell me when logs arrive again** ticked (the default), a second notice says when its logs arrive again, at most once per quiet spell. Quiet notices count as alert firings; recovery notices do not.
- **Sources already quiet when you save the rule** (longer than its window, such as a device retired long ago) are not alerted: they are watched from their next log. **List sources** marks them "already quiet".
- **After LogShed starts** (a restart or an upgrade), each source gets one full window before it counts as quiet, however long ago its last log was. A notice sent before the restart is not sent again, and its recovery notice still follows.
- **Editing, disabling or enabling a rule** starts it afresh, as when it was saved. Renaming an alias does too, for a rule that names the alias; for a rule without hosts, the renamed source starts afresh under its new name, as does a Docker host whose address or alias you change.
- **When LogShed itself cannot see logs arrive** (storing logs is paused, failing or stuck, the log queue is more than half full, LogShed is starting or in recovery mode, LogShed itself stalled, or the server's clock jumps), no source counts as quiet, and each source gets one more full window afterwards. Your sources do not all alert at once because LogShed was busy.
- **Maintenance windows:** while one covers a source (a window without a target covers every source), it is not reported quiet. When the window ends, the source gets one more full window before it counts as quiet. A recovery notice during a window without a target is recorded in Incident History but not sent, as for other alerts.

### Choosing the window
Chatty sources (routers, firewalls, Docker hosts) suit a short window such as 15 or 30 minutes. A device that logs only a few times a day needs a window longer than its quietest normal gap, or it will alert on ordinary quiet.

## Rate Spike & Culprit Analysis

When a rate spike or log storm occurs, diagnosing which container, virtual machine, or script went wild can be tedious. LogShed solves this with zero disk I/O overhead using in-memory culprit frequency analysis.

### How It Works
- While counting a rate rule's matches, the alert engine keeps frequency counters for their apps, hosts and message starts, plus the newest 50 matches. A storm of any size uses the same small amount of memory.
- When the rule fires, it calculates:
  - **Top Service / Container**: Identifies the primary offending service and its percentage share of total burst volume (for example, `unbound (1820/2000, 91%)`).
  - **Top Originating Host**: Pinpoints the host IP or alias producing the surge.
  - **Repeated Message Signature**: Isolates the most frequent repeating message pattern causing the storm.
- The figures cover every match in the window. Each span of a sixtieth of the window counts at most 100 different apps, hosts and message starts (further ones in that span are left out of the figures, but not out of the rate), and they may include matches from up to a sixtieth of a window before it. The notification sample is the newest match of the top service, and AI enrichment reads the newest 50 matches.
- This attribution is immediately embedded into the alert notification payload sent to your mobile phone or chat channel, giving you immediate clarity on which container or daemon to check without having to query the database.

### Canary Preset Example: Log Storm Detection
LogShed includes a built-in canary alert preset based on `alert_log_storm.json`:
- **Preset Identifier**: `log_storm_detection`
- **Rule Type**: `Rate Spike (Velocity Detection)`
- **Threshold**: `100` logs/second
- **Window Duration**: `30` seconds
- **Cooldown**: `900` seconds (15 minutes)
- **AI Enrichment**: Enabled
- **Action**: Fires when overall incoming log volume crosses 100 logs/second over a 30-second window, reporting culprit services, volume percentages, and recommended diagnostic steps.
