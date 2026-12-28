# Rule presets

Presets are ready-made alert and drop rules for common home lab problems and noise. Installing one adds a normal rule, which you can edit, test, switch off or delete.

## Install a preset

1. Open **Operations > Alert Rules** or **Operations > Drop Rules** and select **Presets**. On a phone, open **More actions** (`...`) and select **Browse Presets**.
2. Choose a category if you want a shorter list.
3. For an alert preset, choose the **Notification Target**. **None (History only)** records alerts without sending them.
4. Select **Install Rule**. The rule is active at once. **A drop preset starts discarding logs straight away, and you cannot get them back:** switch the new rule off, do step 5, then switch it on again. Installing it again adds a second copy. If the preset shows **Older version or edited copy installed**, you have a rule with its name that matches differently: to get the current version, install it again and delete the old rule.
5. Open the new rule with **Edit rule** and select **Check last 24h** to see what it matches in your own logs. Quiet Source presets have **List sources** instead.

Most presets look at the message, not the app name, because app and container names differ between installs.

Almost all alert presets have AI diagnosis switched on. If you have set up an [AI provider](../configuration/ai.md), it receives the matching log lines when the rule fires. Passwords and tokens are masked where LogShed finds them, but host names, IP addresses and user names are not. To keep the logs to yourself, edit the rule and untick **AI Root-Cause Incident Enrichment**. Without a provider, the alerts are sent as usual.

## Alert presets

| Preset | What it alerts on | Good to know |
|---|---|---|
| **Certificate Renewal Failures** (`cert_renewal_failure`) | Failed certificate renewals from certbot, acme.sh, Traefik and Caddy. | Alerts at most every 6 hours, because these tools retry for days before a certificate expires. |
| **Fail2ban Ban Wave** (`fail2ban_bans`) | 5 or more fail2ban bans within 10 minutes, in any jail. Bans restored after a restart do not count. | Set the threshold to 1 to hear about every ban. |
| **Web Proxy 401/403 Auth Flood** (`proxy_auth_flood`) | 20 or more 401 or 403 responses from a web proxy within a minute. | Raise the threshold if a login page sees many failed logins. |
| **SSH Brute-Force Detection** (`ssh_bruteforce`) | 5 log lines about failed SSH logins within a minute. One failed login can write two or three. | Raise the threshold on a host exposed to the internet. |
| **Sudo Privilege Escalation** (`sudo_escalation`) | Every command run through sudo, at most one alert a minute. | Add a host filter or a longer cooldown if scripts use sudo often. |
| **Disk Health Warning (SMART)** (`disk_smart_failure`) | smartd reports of a failing disk: failed health checks or attributes, pending or uncorrectable sectors, new self-test or ATA errors. | Needs smartd on the host. Disks behind some RAID controllers report nothing to it. Alerts at most every 6 hours. |
| **Filesystem and Disk I/O Errors** (`filesystem_errors`) | Kernel errors from EXT4, XFS and Btrfs, and disk read or write errors. | Alerts at most every 30 minutes, because a failing disk logs many at once. |
| **Software RAID Degraded (mdadm)** (`mdadm_degraded`) | A degraded array, a failed member or spare, or a missing device. | Needs `mdadm --monitor`, which most distributions enable. |
| **ZFS Pool Errors** (`zfs_pool_errors`) | Checksum, I/O and data errors, and a device that is DEGRADED, FAULTED, REMOVED or UNAVAIL. | Needs the ZFS event daemon (zed) with its syslog script, which is the default. A scrub that finds errors alerts too. |
| **Backup Failures** (`backup_failure`) | Failed Proxmox VE backups (including jobs to Proxmox Backup Server), borg runs that end with an error, and common restic failures. | borg needs `--show-rc`. Tools that do not write to syslog or Docker logs, such as Duplicati, are not covered. Add your own tool's failure text to the pattern. |
| **UPS On Battery or Low Battery** (`ups_power`) | apcupsd and NUT messages: power failure, on battery, low battery, battery needs replacing, or lost contact with the UPS. | Does not tell you when power returns. Use a longer cooldown if the power flickers often. |
| **Gateway Down or Packet Loss** (`wan_gateway_alarm`) | OPNsense and pfSense gateway alarms for high latency or packet loss, and gateways dropped from a group. | Does not tell you when the gateway returns. If a busy link alarms often, raise the thresholds on the firewall. |
| **Proxmox Cluster Trouble** (`proxmox_cluster`) | Lost corosync links, a node without quorum, a lost cluster member and HA fencing. | A single Proxmox node never logs these. |
| **A source has sent nothing for 30 minutes** (`quiet_source`) | A host alias or Docker host that stops sending logs, and again when it returns. | See [Quiet sources](quiet-and-rate-rules.md#quiet-sources) before you add devices that log rarely. |
| **Critical or Worse** (`critical_severity`) | Any log at Critical, Alert or Emergency severity. | Some apps log routine messages as critical. Drop those, or change the filter to `Alert (1) and more severe`. |
| **Hardware Errors (MCE, ECC, PCIe)** (`hardware_errors`) | CPU machine checks, ECC memory errors and uncorrected PCIe errors. | Corrected ECC errors alert too. Corrected PCIe errors do not. |
| **Log Storm & Rate Spike Detection** (`log_storm_detection`) | 100 logs per second or more over 30 seconds, from all sources together. | Raise the rate on a busy install. See [Rate spikes](quiet-and-rate-rules.md#rate-spikes). |
| **LogShed's Own Failures** (`logshed_failures`) | A missed backup, lost logs, or another problem inside LogShed. | See [below](#logsheds-own-failures). |
| **Kernel Out-Of-Memory (OOM) Kill** (`oom_killer`) | The Linux kernel killing a program because memory ran out, in a container too. | |
| **Program Crashes (Segfaults)** (`segfault`) | Kernel reports of a crashing program. | Alerts at most every 30 minutes. To watch one program, replace the pattern with its name and the error, such as `plex.*(segfault at\|general protection fault)`. |
| **Systemd Unit Failed** (`systemd_unit_failed`) | A systemd service, mount, timer or socket that failed. | Containers without systemd never log this. |
| **CPU or Disk Overheating** (`temperature_warning`) | CPU throttling because of heat, and disks over their temperature limit. | For disks, smartd needs a limit set with `-W`. Alerts at most once an hour. |

### LogShed's Own Failures

Install this one on every LogShed server. It alerts, at most once an hour, when:

- a scheduled backup failed;
- LogShed lost logs because it could not keep up or store them;
- a syslog server did not start, or the TLS one is still off 5 minutes after LogShed started;
- old logs are no longer being removed;
- a [syslog TLS certificate](../guides/syslog-tls.md#certificate-expiry-and-the-health-panel) is about to expire, has expired, or could not be loaded after renewal.

It needs **Settings > Application > Internal Log Severity Threshold** at Warning (the default), Info or Debug. It watches the address 127.0.0.1, where LogShed's own logs come from, so keep that in the host filter. It cannot tell you that sending notifications fails.

## Drop presets

> [!WARNING]
> Dropped logs are not stored, and you cannot get them back. Follow step 4 of [Install a preset](#install-a-preset) to check a preset before it drops more.

Most of these drop only Info and Debug lines, so warnings and errors are kept. The exceptions are marked in the last column.

| Preset | What it drops | Good to know |
|---|---|---|
| **SMART Attribute Changes** (`smartd_attribute_chatter`) | Routine smartd notices: temperature, read and seek error rates, spin-up time, hours, load cycles and wear. | Changes to other attributes are kept, including reallocated, pending and uncorrectable sectors. |
| **DNS Query Chatter** (`dns_query_chatter`) | The line dnsmasq and Pi-hole write for each query, forward, reply and cache hit. | Blocked queries and server failures (`SERVFAIL`) are kept. |
| **Firewall Pass Entries** (`firewall_pass`) | OPNsense and pfSense firewall lines for traffic that was let through. | Blocked and rejected traffic is kept. |
| **Health and Metrics Endpoint Requests** (`health_endpoint_access`) | Successful requests to `/health`, `/ping`, `/metrics` and similar paths in nginx, Apache, Traefik and Caddy access logs. | Failing checks are kept. Add your own health paths to the pattern. |
| **Docker Healthcheck Noise** (`docker_healthcheck`) | `healthcheck` and `health_status` messages that report success, and Docker's lines about starting a check. | Failed checks are kept, and so is anything that does not clearly say it went well. |
| **Proxmox Worker and Status Chatter** (`proxmox_status_chatter`) | Proxmox VE worker restarts and `status update time` notices. | A `status update time` line means a status check took over 5 seconds, often because of slow storage. Leave this off while you look into that. |
| **Routine CRON Noise** (`cron_noise`) | Lines from the app `CRON` for jobs that ran, and for reloads and startup. | Drops at every severity. |
| **Rsyslog MARK Lines** (`rsyslog_mark`) | The `-- MARK --` lines rsyslog and syslogd write to show they are alive. | |
| **Systemd Session Chatter** (`systemd_session`) | systemd user sessions being opened and closed. | Drops at every severity. |
| **Systemd Timer and Slice Chatter** (`systemd_timer_chatter`) | Routine systemd lines for sessions, finished timer jobs, units that stopped cleanly and CPU time used. | Failures and units starting are kept. |
| **Radarr and Sonarr Refresh Chatter** (`arr_chatter`) | Routine library refresh lines from Radarr, Sonarr, Lidarr and Readarr. | Works whatever your containers are called. |
| **Home Assistant Custom Integration Warnings** (`ha_custom_integration`) | The "We found a custom integration ... which has not been tested by Home Assistant" warning at every start. | Drops that one message at Warning severity and below. |

**If you installed SSH Brute-Force Detection, Docker Healthcheck Noise or DNS Query Chatter before 2.0.0**, delete the rule and install the preset again. The old SSH rule misses logins on OpenSSH 9.8 and later, and the old drop rules discard more than they should. Installed rules do not change when LogShed is updated. The Presets dialog marks them **Older version or edited copy installed**.

## Export and import rules

Use this to share rules, or to copy them to another LogShed server. To move everything at once, use [Configuration Export & Import](../configuration/moving-servers.md) instead.

- **Export every rule:** open **More actions** (`...`) on the Alert Rules, Drop Rules or Severity Rules tab and choose **Export all rules**. Each tab exports its own rules to a JSON file.
- **Export one rule:** select **Export rule** beside it.
- **Import:** open **More actions** on the same kind of tab, choose **Import rules (JSON)** and pick the file.

A file may hold up to 500 rules. An alert rule is skipped if you already have one with the same name, a drop rule if you have one with the same hosts, apps and pattern, and a severity rule if one has the same hosts, apps, pattern and sent severity. Alert rules do not carry their notification target: after an import they send to **All Enabled Targets**, unless they were set to History only. Edit them to choose another target.

## Your own presets

Put a JSON file in `/data/presets/alerts/` or `/data/presets/drops/` and it appears in the same list, marked **Custom**. For example, `/data/presets/alerts/my_backup.json`:

```json
{
  "id": "my_backup_failed",
  "name": "My backup failed",
  "category": "Backups",
  "description": "The nightly backup script reported an error.",
  "rule_type": "pattern",
  "match_pattern": "nightly backup failed",
  "is_regex": false,
  "threshold_count": 1,
  "window_seconds": 60,
  "cooldown_seconds": 3600,
  "ai_enrichment": false
}
```

- An alert preset needs `id`, `name` and `rule_type`. The other fields have defaults: a count of 1, a window of 60 seconds, a cooldown of 300 seconds and AI diagnosis on. A `silence` preset needs its own `window_seconds`, 300 or more. `rule_type` is `pattern`, `threshold`, `rate` (Rate Spike), `silence` (Quiet Source) or `new_pattern`.
- An alert preset can also set `filter_app`, `filter_host` (names or addresses separated by commas, `*` allowed) and `filter_severity` (0 to 7).
- A drop preset needs `id`, `name` and `message_pattern`. It can also set `description`, `app_pattern`, `source_pattern` (hosts), `is_regex` and `severity_threshold`. `severity_threshold` (0 to 7) drops only that level and less severe ones: use `6` to keep warnings and errors. Without it, every severity is dropped. Set `is_regex` to `true` if `message_pattern` is a regular expression.
- Without a `category`, the preset is listed under **Other**.
- A file with the `id` of a built-in preset (the names in brackets above) replaces it.

If a preset does not appear, look in the LogShed log: a file that is not valid JSON, lacks a field it needs, or has text where a number belongs is skipped with a warning that names it.
