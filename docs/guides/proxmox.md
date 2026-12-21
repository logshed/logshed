# Proxmox VE

Proxmox VE runs on Debian GNU/Linux and uses `rsyslog` for system event logging. You can forward host events, cluster events (`corosync`), web management logs (`pveproxy`), and virtual machine lifecycle actions to LogShed.

LogShed listens on port `1514` by default. To send to the standard syslog port `514`, map it first: see [Syslog over UDP or TCP](syslog.md).

## Configuration Steps

1. Log into your Proxmox VE host via SSH or the web console as `root`.
2. Create a dedicated rsyslog configuration file:
   ```bash
   nano /etc/rsyslog.d/logshed.conf
   ```
3. Add the forwarding directive depending on your preferred transport:

   **For UDP forwarding:**
   ```text
   *.* @<LOGSHED_IP>:1514
   ```

   **For TCP forwarding:**
   ```text
   *.* @@<LOGSHED_IP>:1514
   ```

   *(Replace `<LOGSHED_IP>` with the IP address of your LogShed instance, and adjust the port to `514` if host port mapping is in use).*

4. Restart the rsyslog daemon:
   ```bash
   systemctl restart rsyslog
   ```

## Useful Log Sources in Proxmox

Once connected, watch for the following key application tags in LogShed:
- `pve-manager`: VM and container creation, migration, and backup tasks.
- `pveproxy`: REST API access logs and web management authentication attempts.
- `pvedaemon`: Background cluster worker and task execution.
- `qemu-server` / `lxc`: Virtual machine and Linux container runtime messages.
- `corosync`: Multi-node cluster quorum and heartbeat state.
