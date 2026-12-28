# Proxmox VE

Send a Proxmox VE host's logs to LogShed with `rsyslog`: system messages, VM and container tasks, web interface logins and cluster events. In a cluster, repeat this on every node.

## What you need

- A root shell on the Proxmox host, over SSH or from the web interface.
- `rsyslog` on the host. If `systemctl status rsyslog` says the unit could not be found, install it with `apt install rsyslog`.
- LogShed's IP address and syslog port. The port is `1514` unless you [mapped port 514](syslog.md#use-port-514).

## Set up Proxmox

1. Create a configuration file:
   ```bash
   nano /etc/rsyslog.d/logshed.conf
   ```
2. Add **one** of these lines, with LogShed's IP address in place of `<LOGSHED_IP>` (and port `514` if you mapped it). [UDP or TCP](syslog.md#udp-or-tcp-syslog) explains the difference.

   **For UDP forwarding:**
   ```text
   *.* @<LOGSHED_IP>:1514
   ```

   **For TCP forwarding:**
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
   systemctl restart rsyslog
   ```

## Check that logs arrive

Run `logger "Hello from Proxmox"` on the host, then open the **Console** in LogShed. The message and later logs appear there. They are listed under the name the device reports, or its IP address if it reports none. To choose the name yourself, select **Add Host Alias** in **Settings > Sources**.

If nothing shows up, see [No logs arrive](syslog.md#no-logs-arrive).

## Which app names to look for

| App name in LogShed | What it logs |
|---|---|
| `pvedaemon` | Tasks started from the web interface, such as creating, migrating or backing up a VM, and failed logins (`authentication failure`) |
| `pvescheduler` | Scheduled backups and other scheduled jobs |
| `pveproxy` | The web interface's own service |
| `corosync` | Cluster quorum and links between nodes |
