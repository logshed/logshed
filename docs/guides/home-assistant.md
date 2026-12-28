# Home Assistant

Home Assistant does not send its logs to a syslog server by itself. The **Remote Logger** integration adds that, so warnings and errors from Home Assistant and its integrations reach LogShed.

This page is about sending logs to LogShed. To show LogShed's own figures and controls in Home Assistant, use the separate [LogShed integration](https://github.com/logshed/homeassistant-logshed).

## What you need

- Access to Home Assistant's `configuration.yaml`.
- The Home Assistant [Marketplace](https://www.home-assistant.io/integrations/marketplace/), or HACS on releases before 2026.11.
- LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

## Set up Home Assistant

1. Add this to `configuration.yaml`. Without it, Home Assistant does not pass its log entries to integrations.
   ```yaml
   system_log:
     fire_event: true
   ```
2. Go to **Settings > Marketplace**, search for **Remote Logger** (by Rhizomatics) and select **Install**. On releases before 2026.11, open **HACS** in the sidebar instead and select **Download**.
3. Restart Home Assistant under **Settings > System > Restart**. This loads both the integration and the change to `configuration.yaml`.
4. Go to **Settings > Devices & Services > Add Integration**, select **Remote Logger**, and choose **Syslog** as the output type.
5. Fill in the connection, then select **Submit**:
   - **Syslog server host**: LogShed's IP address.
   - **Syslog server port**: `1514` (or `514` if you mapped it).
   - **Transport protocol**: **TCP**. [UDP or TCP](syslog.md#udp-or-tcp-syslog) explains the difference.
   - **Syslog facility**: `local0` (the default) or `daemon`.
   - **Batch max size**: `1`, so each entry is sent at once. Otherwise a single warning can wait up to two minutes.
6. Choose what to send, then select **Submit**:
   - **Use System Log events in place of Python root logger**: **ON**. This sends the warnings and errors you see in **Settings > System > Logs**, including those from custom integrations.
   - **Home Assistant lifecycle events**: optional. Sends start and stop events.
   - **Home Assistant core change events**: **OFF**.
   - **Home Assistant core activity**: **OFF**.
   - Both **Home Assistant state changes** options: **OFF**. Otherwise every sensor update is sent as a log.

## Check that logs arrive

Open the **Console** in LogShed. The next warning or error in **Settings > System > Logs** in Home Assistant should appear there too, under the name the device reports, or its IP address if it reports none. To choose the name yourself, select **Add Host Alias** in **Settings > Sources**.

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).

## Common problems

- **Nothing arrives, but the connection settings are right.** Check that `fire_event: true` is in `configuration.yaml` and that you restarted Home Assistant after adding it.
- **LogShed fills with sensor updates.** Turn **Home Assistant state changes** off in the Remote Logger options.
