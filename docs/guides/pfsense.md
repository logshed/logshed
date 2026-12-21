# pfSense

pfSense includes remote syslog capabilities to transmit packet filter activity, authentication attempts, and system events over RFC 3164 syslog.

LogShed listens on port `1514` by default. To send to the standard syslog port `514`, map it first: see [Syslog over UDP or TCP](syslog.md).

## Configuration Steps

1. In the pfSense web dashboard, navigate to:
   **Status > System Logs > Settings**
2. Scroll down to the **Remote Logging Options** section.
3. Check **Enable Remote Logging**.
4. Configure the destination:
   - **Remote log servers**: Enter the IP address and port of your LogShed server (for example, `<LOGSHED_IP>:514` or `<LOGSHED_IP>:1514`).
5. In the **Remote Syslog Contents** section, check the event categories you wish to forward:
   - **System Events** (Kernel, system service messages)
   - **Firewall Events** (Filter rules and state table messages)
   - **DHCP Service** (Lease grants, renewals)
   - **DNS Events** (Unbound / DNS resolver queries)
   - **Authentication Events** (SSH and web UI logins)
6. Click **Save**.

## Format Note

pfSense generates BSD-style (RFC 3164) log payloads. LogShed natively extracts the originating hostname, application name, and severity code from pfSense frames.
