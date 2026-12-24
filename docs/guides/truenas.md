# TrueNAS

Send a TrueNAS system's logs to LogShed: system messages, logins, the services it runs and, if you want them, audit logs.

## What you need

- An administrator account on TrueNAS.
- LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

## Set up TrueNAS

These are the steps for TrueNAS 25.10 and later.

1. Go to **System > Advanced Settings** and select **Configure** on the **Syslog** widget.
2. Leave **Syslog Level** at **Info**. TrueNAS sends logs of this level and above.
3. Select **Add Syslog Server** and fill in the connection:
   - **Host**: LogShed's IP address and port together, such as `192.168.1.20:1514`. Without a port, TrueNAS uses 514.
   - **Transport**: **TCP**. [UDP or TCP](syslog.md#udp-or-tcp-syslog) explains the difference.
4. To send the audit logs too, check **Include Audit Logs**.
5. Select **Save**.

In TrueNAS 25.04, enter the address and port in **Syslog Server** and choose **TCP** in **Syslog Transport**.

## Check that logs arrive

Run `logger "Hello from TrueNAS"` in **System > Shell**, then open the **Console** in LogShed. The message and later logs appear there. They are listed under the name the device reports, or its IP address if it reports none. To choose the name yourself, select **Add Host Alias** in **Settings > Sources**.

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).

## Audit logs

Audit logs have an app name that starts with `TNAUDIT_`, such as `TNAUDIT_SMB` for file shares. A busy share can write a lot of them. To keep only some, use [drop rules](../rules/drop-rules.md).

## Logs from TrueNAS apps

TrueNAS does not send the logs of its apps over syslog. Apps are Docker containers, so LogShed reads their logs from Docker instead: see [Docker containers](docker.md).

## Send over TLS

TrueNAS can also send [syslog over TLS](syslog-tls.md): choose **TLS** in **Transport** and use port `6514`. TrueNAS checks LogShed's certificate against the certificate authorities it already trusts, so a certificate from a public one, such as [Let's Encrypt](syslog-tls.md#lets-encrypt-certbot), is the simplest choice. **TLS Certificate** is the certificate TrueNAS shows to LogShed, which matters only if you [limit who can send](syslog-tls.md#who-can-send).
