# Linux with rsyslog or syslog-ng

Forward a Linux server's logs with the syslog daemon it already runs.

LogShed listens on port `1514` by default. To send to the standard syslog port `514`, map it first: see [Syslog over UDP or TCP](syslog.md).

## Generic Linux with rsyslog

Most Linux distributions (Debian, Ubuntu, Fedora, AlmaLinux, Rocky Linux) come pre-installed with `rsyslog`.

### Configuration Steps

1. Create a configuration file in `/etc/rsyslog.d/`:
   ```bash
   sudo nano /etc/rsyslog.d/10-logshed.conf
   ```

2. Add a forwarding rule:

   **For UDP forwarding (single `@`):**
   ```text
   *.* @<LOGSHED_IP>:514
   ```

   **For TCP forwarding (double `@@`):**
   ```text
   *.* @@<LOGSHED_IP>:514
   ```

   *(Replace `<LOGSHED_IP>` with your LogShed host IP, and replace `514` with `1514` if using the direct container port).*

3. Restart the rsyslog service:
   ```bash
   sudo systemctl restart rsyslog
   ```

## Generic Linux with syslog-ng

If your distribution uses `syslog-ng` instead of `rsyslog`, configure a destination block and link it to your primary system log source.

### Configuration Steps

1. Create a configuration drop-in file:
   ```bash
   sudo nano /etc/syslog-ng/conf.d/logshed.conf
   ```

2. Add the destination and log blocks:

   **For UDP forwarding:**
   ```text
   destination d_logshed {
       udp("<LOGSHED_IP>" port(514));
   };

   log {
       source(s_src);
       destination(d_logshed);
   };
   ```

   **For TCP forwarding:**
   ```text
   destination d_logshed {
       tcp("<LOGSHED_IP>" port(514));
   };

   log {
       source(s_src);
       destination(d_logshed);
   };
   ```

3. Restart the syslog-ng service:
   ```bash
   sudo systemctl restart syslog-ng
   ```
