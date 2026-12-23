# pfSense

Send your pfSense firewall, login, DHCP and DNS logs to LogShed with pfSense's own remote logging.

## What you need

- Admin access to the pfSense web interface.
- LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

## Set up pfSense

1. Go to **Status > System Logs > Settings** and scroll down to **Remote Logging Options**.
2. Check **Enable Remote Logging**.
3. In **Remote log servers**, enter LogShed's address and port together: `<LOGSHED_IP>:1514` (or `<LOGSHED_IP>:514` if you mapped it).
4. Under **Remote Syslog Contents**, check what to send:
   - **System Events**: kernel and system services
   - **Firewall Events**: filter rules and the state table
   - **DHCP Events**: leases granted and renewed
   - **DNS Events**: DNS resolver (Unbound)
   - **General Authentication Events**: SSH and web interface logins
5. Select **Save**.

pfSense sends the older BSD syslog format (RFC 3164). LogShed reads it as it is. pfSense can send over UDP only.

## Check that logs arrive

Open the **Console** in LogShed. Firewall log lines have the app name `filterlog`. They are listed under the name the device reports, or its IP address if it reports none. To choose the name yourself, select **Add Host Alias** in **Settings > Sources**.

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).
