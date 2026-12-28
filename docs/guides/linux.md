# Linux with rsyslog or syslog-ng

Send a Linux server's logs to LogShed with its syslog service. Many distributions use `rsyslog` and some use `syslog-ng`. Newer ones, such as Debian 12 and later, may have neither, so you install `rsyslog` first.

## What you need

- A shell on the server with `sudo`.
- `rsyslog` or `syslog-ng` running on it. `systemctl status rsyslog` or `systemctl status syslog-ng` tells you which. If you have neither, install `rsyslog` with your package manager.
- LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

In the examples below, replace `<LOGSHED_IP>` with LogShed's IP address, and `1514` with `514` if you mapped it. Use either the UDP or the TCP version, not both: [UDP or TCP](syslog.md#udp-or-tcp-syslog) explains the difference. To encrypt the logs on their way, use the examples in [Syslog over TLS](syslog-tls.md#rsyslog-82108-or-later) instead.

## Generic Linux with rsyslog

1. Create a configuration file:
   ```bash
   sudo nano /etc/rsyslog.d/10-logshed.conf
   ```
2. Add one forwarding rule.

   **For UDP forwarding (single `@`):**
   ```text
   *.* @<LOGSHED_IP>:1514
   ```

   **For TCP forwarding (double `@@`):**
   ```text
   *.* @@<LOGSHED_IP>:1514
   ```

   **On a busy server**, use this in place of the TCP line. If LogShed hangs or the network stalls, the short line can hold up rsyslog, and with it the server's own log files. This version keeps up to 10,000 logs waiting for LogShed, in memory only, so a restart can lose them. If there are more, LogShed misses some, but the server's own logs carry on:
   ```text
   *.* action(type="omfwd" target="<LOGSHED_IP>" port="1514" protocol="tcp"
              queue.type="LinkedList" queue.size="10000"
              queue.timeoutEnqueue="0" action.resumeRetryCount="-1")
   ```
3. Restart rsyslog:
   ```bash
   sudo systemctl restart rsyslog
   ```

## Generic Linux with syslog-ng

1. Create a configuration file:
   ```bash
   sudo nano /etc/syslog-ng/conf.d/logshed.conf
   ```
2. Add a destination and a log block. `s_src` must be the name of the source in your main `syslog-ng.conf`. It is `s_src` on Debian and Ubuntu and `s_sys` on Fedora.

   **For UDP forwarding:**
   ```text
   destination d_logshed {
       udp("<LOGSHED_IP>" port(1514));
   };

   log {
       source(s_src);
       destination(d_logshed);
   };
   ```

   **For TCP forwarding:**
   ```text
   destination d_logshed {
       tcp("<LOGSHED_IP>" port(1514));
   };

   log {
       source(s_src);
       destination(d_logshed);
   };
   ```
3. Restart syslog-ng:
   ```bash
   sudo systemctl restart syslog-ng
   ```

## Check that logs arrive

Run `logger "Hello from this server"` on the server, then open the **Console** in LogShed. The message and later logs appear there. They are listed under the name the device reports, or its IP address if it reports none. To choose the name yourself, select **Add Host Alias** in **Settings > Sources**.

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).
