# Quiet source and rate spike rules

Two kinds of [alert rule](alert-rules.md) watch how many logs arrive instead of what they say. A **Quiet Source** rule tells you when a host or app stops sending logs. A **Rate Spike** rule tells you when logs suddenly pour in, and which app or host is behind it.

## Quiet sources

Use this to notice a NAS that is down, a Docker host that lost its connection, or a router that stopped forwarding its logs after a firmware update.

The quickest way is the preset **A source has sent nothing for 30 minutes**, which watches every host alias and Docker host. To make your own:

1. In **Operations > Alert Rules**, select **New Rule** and choose **Quiet Source (No Logs for a While)**.
2. Set **No Logs For (minutes)**: 5 minutes to 7 days, and 30 minutes to start with.
3. Choose **Hosts** and **Apps**, or leave both empty to watch every host alias and enabled Docker host.
4. Select **List sources** to see what the rule would watch and when each source last sent a log.
5. Leave **Tell me when logs arrive again** ticked if you want a second message when the source is back.
6. Select **Create Rule**.

### Choosing the window

Routers, firewalls and Docker hosts log all the time, so 15 or 30 minutes suits them. A device that logs a few times a day needs a window longer than its longest normal gap, or you will get alerts when nothing is wrong. Make separate rules for the two kinds.

### What it watches

- **Hosts and Apps both empty:** every host alias and enabled Docker host in **Settings > Sources**. A device without an alias is not watched, so give it one or enter its address.
- **Hosts:** pick a host alias or a Docker host, by name or address. Wildcards work. For a device without an alias, enter its full IP address. **Do not pick a name marked "self-reported"**: it watches nothing. Give the device an alias and pick that, or enter its IP address. **List sources** shows what the rule really watches, so such a name is missing there. An alias's TLS certificate name works too.
- **Apps:** exact names, without `*` or `?`. With hosts, each app is watched on each host. Without hosts, an app counts as quiet when no host sends its logs. An app is watched from its first log after you save the rule.

### When it alerts

LogShed checks about every 30 seconds. Logs that a drop rule discards still count as a sign of life. You get one alert each time a source goes quiet, not a repeat every window. Sources that go quiet at the same time share one message, so a network outage does not flood your phone.

In these cases LogShed waits before it alerts:

- **Already quiet when you save the rule:** the source is watched from its next log, so a device you retired long ago does not alert. **List sources** marks it "already quiet".
- **After you save, edit or switch on the rule, rename an alias it names, or restart LogShed:** each source gets one full window first. An alert sent before a restart is not sent again.
- **During a maintenance window that covers the source:** it is not reported, and gets one full window afterwards.
- **While LogShed itself could not receive or store logs,** or after the server's clock jumped: each source gets one full window afterwards, so they do not all alert because of a problem in LogShed.

To test a rule, stop a source that is sending logs and wait for the whole window.

If a source comes back during a maintenance window without a target, that is recorded in History but not sent.

## Rate spikes

Use this to catch a container stuck in an error loop, or a device flooding the network with logs, before it fills your disk.

The preset **Log Storm & Rate Spike Detection** fires at 100 logs per second over 30 seconds, with a 15-minute cooldown. If your normal traffic is higher or much lower, edit the rate after you install it.

To make your own, choose **Rate Spike (Logs / Second)** as the rule type and set:

- **Rate Threshold (logs / second)**: the average rate that counts as a spike, 1 to 100000.
- **Measurement Window (seconds)**: the time the average is taken over, up to 86400 (one day). A longer window ignores short bursts.

The rule fires as soon as the window holds the rate times its length: 100 logs per second over 30 seconds means 3,000 logs. A very large burst can reach that before the 30 seconds are over. Without filters, the rule counts all logs together. Add a host or app filter to watch one source. If the rate stays high, the rule fires again after the **Cooldown**.

### Finding the cause

The notification names the busiest host and app with their share of the logs, for example `unbound (1820/2000, 91%)`, then the measured rate, the message that repeats most and a sample log.

If the logs are noise you never need, stop them at the source or add a [drop rule](drop-rules.md).
