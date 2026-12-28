# OPNsense

Send your OPNsense firewall, login, DNS and DHCP logs to LogShed with OPNsense's own remote logging.

## What you need

- Admin access to the OPNsense web interface.
- LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

## Set up OPNsense

1. Go to **System > Settings > Logging**, open the **Remote** tab (**Targets** on older releases) and add a destination.
2. Fill it in:
   - **Enabled**: checked.
   - **Transport**: **TCP(4)**, or **UDP(4)** (the 4 means IPv4). [UDP or TCP](syslog.md#udp-or-tcp-syslog) explains the difference.
   - **Hostname**: LogShed's IP address.
   - **Port**: `1514` (or `514` if you mapped it).
3. Leave **Applications**, **Levels** and **Facilities** empty to send everything. If you choose facilities yourself, include `local0`: the firewall log uses it.
4. Select **Save**, then **Apply**.

To encrypt the logs on their way, see [OPNsense over TLS](syslog-tls.md#opnsense).

## Check that logs arrive

Open the **Console** in LogShed. Firewall log lines have the app name `filterlog`. They are listed under the name the device reports, or its IP address if it reports none. To choose the name yourself, select **Add Host Alias** in **Settings > Sources**.

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).
