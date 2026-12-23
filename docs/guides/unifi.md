# UniFi Network

Send access point, switch and gateway logs to LogShed from a UniFi Dream Machine, Dream Router, Cloud Gateway or self-hosted UniFi Network Application.

## What you need

- Admin access to the UniFi Network application.
- LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

## Set up UniFi

1. In the UniFi Network application, go to **Settings > Control Plane > Integrations**. Some versions have the same option under **Settings > CyberSecure > Traffic Logging**, and older ones under **Settings > System > Remote Logging**.
2. For **Activity Logging (Syslog)**, select **SIEM Server**.
3. Choose the categories to send.
4. Fill in the connection:
   - **Server Address**: LogShed's IP address.
   - **Port**: `1514` (or `514` if you mapped it).
5. Select **Apply Changes**.

UniFi's names for these settings change between versions. UniFi sends many of these logs in a format called CEF: LogShed stores them as they are, with the app name `CEF`.

## Check that logs arrive

Open the **Console** in LogShed. Lines from your UniFi devices appear as they are sent. They are listed under the name the device reports, or its IP address if it reports none. To choose the name yourself, select **Add Host Alias** in **Settings > Sources**.

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).

If the logs are too noisy, choose fewer categories in UniFi, or discard the lines you do not want with [drop rules](../rules/drop-rules.md).
