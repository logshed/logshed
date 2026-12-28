# Synology DSM

Send system events, connections and file transfer logs from a Synology NAS to LogShed with DSM's Log Center.

## What you need

- An administrator account on DSM.
- LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

## Set up DSM

1. In DSM, open **Package Center** and install **Log Center** if you do not have it. The Log Center built into DSM cannot send logs.
2. Open **Log Center** from the main menu and select **Log Sending**.
3. Check **Send logs to a syslog server**.
4. Fill in the connection:
   - **Server**: LogShed's IP address.
   - **Port**: `1514` (or `514` if you mapped it).
   - **Transfer protocol**: **TCP**. [UDP or TCP](syslog.md#udp-or-tcp-syslog) explains the difference.
   - **Log format**: **BSD (RFC 3164)** or **IETF (RFC 5424)**. LogShed reads both.
5. Under **Filter**, choose what to send: System, Connection, File Transfer.
6. Select **Apply**.

## Check that logs arrive

Select **Send test log** in Log Center, then open the **Console** in LogShed. The test message and later logs appear there. They are listed under the name the device reports, or its IP address if it reports none. To choose the name yourself, select **Add Host Alias** in **Settings > Sources**.

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).
