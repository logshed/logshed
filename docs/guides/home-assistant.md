# Home Assistant

Home Assistant does not send its logs to a syslog server by itself. How to add that depends on how you run it:

| How you run Home Assistant | What to use | What LogShed receives |
|---|---|---|
| Home Assistant OS | [The Syslog app](#home-assistant-os-the-syslog-app) | Home Assistant, the Supervisor, every app and the system itself, each under its own app name |
| A Docker container you manage | [Docker collection](docker.md) | Everything the container logs |
| Any other way, or if you cannot use the first two | [The Remote Logger integration](#other-installs-the-remote-logger-integration) | Warnings and errors from Home Assistant and its integrations only |

Use only one of them, or the same warnings and errors arrive twice.

This page is about sending logs to LogShed. To show LogShed's own figures and controls in Home Assistant, use the separate [LogShed integration](https://github.com/logshed/homeassistant-logshed).

## Home Assistant OS: the Syslog app

On Home Assistant OS, everything you can choose under **Settings > System > Logs** is kept in one system journal. The [Syslog app](https://github.com/mib1185/ha-addon-syslog) reads that journal and sends each new line to LogShed. It is a community app, not made by Home Assistant or LogShed.

You need LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

1. In Home Assistant, go to **Settings > Apps > Install app**. Open the three-dot menu, select **Repositories** and add:
   ```text
   https://github.com/mib1185/ha-addon-syslog
   ```
2. Find **Syslog** in the list and select **Install**.
3. Open its **Configuration** tab, fill in these options and save them. Put LogShed's IP address in place of `<LOGSHED_IP>` (and port `514` if you mapped it).
   ```yaml
   syslog_host: <LOGSHED_IP>
   syslog_port: 1514
   syslog_protocol: tcp
   syslog_ssl: false
   syslog_ssl_verify: true
   syslog_format: rfc5424
   ```
   `tcp` avoids [losing logs in a burst](syslog.md#udp-or-tcp-syslog), and `rfc5424` sends the exact time with its time zone.
4. On the **Info** tab, turn on **Start on boot** and **Watchdog**, then select **Start**.

If you used Remote Logger before, remove it under **Settings > Devices & Services** once logs arrive.

### Which app names to look for

| App name in LogShed | What it logs |
|---|---|
| `homeassistant` | Home Assistant and all its integrations, including those from the Marketplace or HACS |
| `hassio_supervisor` | The Supervisor: updates, backups, and starting and stopping apps |
| `app_core_mariadb`, `app_core_mosquitto` | Official apps: `app_core_` and the app's short name |
| `app_<id>_zigbee2mqtt` | Apps from other repositories, where `<id>` stands for the repository |
| `kernel`, `systemd`, `NetworkManager` | Home Assistant OS itself |

On older versions of the Supervisor, the names start with `addon_` instead of `app_`. If you write a rule for one app, a pattern such as `*zigbee2mqtt` fits both.

Integrations run inside Home Assistant, so they do not get app names of their own. Most messages name the integration, such as `[custom_components.hacs]`, so you can search for it or use it in a rule.

### Severities

The Syslog app sends every line from an app as Info. LogShed raises the severity when it finds a level it knows in the text, such as `[ERROR]`. If an app's errors still show as Info, add a [severity rule](../rules/severity-rules.md).

## Other installs: the Remote Logger integration

Remote Logger runs inside Home Assistant, so it cannot send logs from apps, the Supervisor or the system.

You need:

- Access to Home Assistant's `configuration.yaml`.
- The Home Assistant [Marketplace](https://www.home-assistant.io/integrations/marketplace/), or HACS on releases before 2026.11.
- LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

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

Open the **Console** in LogShed. With the Syslog app, new lines should appear soon after it starts. With Remote Logger, the next warning or error in **Settings > System > Logs** in Home Assistant should appear there too.

Logs are listed under the name the device reports, or its IP address if it reports none. To choose the name yourself, [add a host alias](host-aliases.md).

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).

## Common problems

- **The Syslog app runs, but nothing arrives.** Check the app's own **Log** tab for errors, then the IP address and port in its configuration.
- **Logs are missing from a time when LogShed was down.** The Syslog app does not send lines again that LogShed missed. They are still in Home Assistant under **Settings > System > Logs**.
- **Zigbee2MQTT fills LogShed with `MQTT publish` lines.** It logs one each time a device reports a value. To log only its warnings and errors about MQTT, add this to Zigbee2MQTT's `configuration.yaml` and restart it:
  ```yaml
  advanced:
    log_namespaced_levels:
      z2m:mqtt: warning
  ```
  If the file already has an `advanced:` section, add the other two lines to that section.
- **There are too many other routine lines.** Add a [drop rule](../rules/drop-rules.md) for the app name or message you do not need.
- **Nothing arrives from Remote Logger, but the connection settings are right.** Check that `fire_event: true` is in `configuration.yaml` and that you restarted Home Assistant after adding it.
- **LogShed fills with sensor updates.** Turn **Home Assistant state changes** off in the Remote Logger options.
