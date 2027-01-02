# Syslog over UDP or TCP

Most network devices, NAS boxes and servers can send their logs to another machine with syslog. This page covers the port to use, choosing UDP or TCP, what to do when logs do not arrive, and what the health figures in LogShed's navbar mean.

## Point a device at LogShed

1. In the device's settings, look for "remote logging" or "syslog server". There are step-by-step pages for [OPNsense](opnsense.md), [pfSense](pfsense.md), [UniFi](unifi.md), [Proxmox VE](proxmox.md), [Synology](synology.md), [TrueNAS](truenas.md), [Unraid](unraid.md), [Home Assistant](home-assistant.md) and [Linux](linux.md).
2. Enter LogShed's IP address and port `1514`. LogShed listens there for both UDP and TCP. If the device can only send to port 514, see [Use port 514](#use-port-514).
3. Choose UDP or TCP. If you are not sure, [TCP is safer](#udp-or-tcp-syslog).
4. Open the **Console** in LogShed. New logs appear under the name the device reports, or its IP address if it reports none. To choose the name yourself, [add a host alias](host-aliases.md).

Plain syslog is not encrypted, and anything that can reach the port can send logs. For devices outside your own network, use [syslog over TLS](syslog-tls.md).

## Use port 514

Port 514 is the standard syslog port, and some devices cannot send to any other. Map it to LogShed's port `1514` in `docker-compose.yml`:

```yaml
ports:
  - "514:1514/udp"
  - "514:1514/tcp"
```

Then recreate the container with `docker compose up -d`. You can keep the `1514:1514` lines beside these, so both ports work. On Unraid, edit the container and set the host port of **Syslog Ingestion (UDP)** and **Syslog Ingestion (TCP)** to `514`. To change the port LogShed itself listens on, set [`SYSLOG_PORT`](../configuration/syslog.md#syslog-listener).

## No logs arrive

Send a test message from another Linux machine, with LogShed's address in place of `<LOGSHED_IP>`:

```bash
logger -n <LOGSHED_IP> -P 1514 "Hello from LogShed"
```

This tests UDP. Add `-T` to test TCP, and use `514` if you mapped it. If you have no other Linux machine, run it on the Docker host. That does not test the network between your devices and LogShed, and it does not work if LogShed has its own IP address on Unraid's `br0`: Unraid normally keeps the host from reaching such containers, until you [allow it](unraid.md#if-logshed-has-its-own-ip-address-on-this-server).

If it appears in the Console, LogShed is fine and the problem is in the device's settings. If it does not:

- Check that the container publishes the port for the protocol you use. UDP and TCP are separate lines in `docker-compose.yml`.
- Check that no firewall blocks the port, on the Docker host or between VLANs.
- Look at LogShed's log with `docker logs logshed` (on Unraid the container is named `LogShed`). A line containing `Failed to start Syslog` means it could not open the port.
- If the container does not start and Docker says the port is already in use, another syslog program on the host has it. Use another port on the left of the mapping, such as `1515:1514/udp`.

**The times are hours out.** Many devices send local time without saying which time zone it is. LogShed reads such times as its own time zone or as UTC, whichever is closer to now. Set `TZ` on the LogShed container to the time zone your devices use.

**The device sends over IPv6.** LogShed listens on IPv6 too, but its container needs a network with IPv6: for example Unraid's `br0` with IPv6 turned on, or a Compose network with `enable_ipv6: true`. Without it:

- Docker normally passes the logs on over IPv4, so all IPv6 senders appear under one address such as `172.17.0.1`.
- If Docker's `docker-proxy` is turned off, the logs do not arrive at all.

For a sender with a link-local address (one that starts with `fe80::`), add the network interface to the address in its host alias, for example `fe80::1%eth0`.

## UDP or TCP syslog

**Use TCP** when the device offers it, above all for logs you cannot afford to lose, such as firewall and login logs. When LogShed is busy it slows TCP senders down instead of losing their messages. Only a long stall, such as deleting a large number of logs, can lose some.

**UDP** works everywhere and is fine for quiet devices, but it can lose messages in a burst. Neither the device nor LogShed can get them back. The navbar shows how many were lost as **UDP lost**.

LogShed accepts up to 250 TCP connections, and 20 from one address. To change that, go to **Settings > Advanced**, or see [the syslog settings](../configuration/syslog.md#syslog-listener).

### Lose fewer UDP messages

LogShed asks Linux for an 8 MiB buffer to hold UDP messages during a burst, but many hosts allow only about 200 KB. LogShed then logs a warning at start that begins `Syslog UDP receive buffer is`. To allow the full size, run this on the Docker host:

```bash
sudo sysctl -w net.core.rmem_max=8388608                           # takes effect at once
echo "net.core.rmem_max=8388608" | sudo tee /etc/sysctl.d/99-logshed.conf    # keeps it after a reboot
```

On Unraid, add the first command, without `sudo`, to `/boot/config/go` instead.

Then restart the LogShed container. This is a setting of the host: Docker refuses it under `sysctls:` in `docker-compose.yml`.

If you cannot change the host, set `SYSLOG_UDP_RECEIVE_BUFFER_BYTES` to the size in the warning. That only silences the warning; the buffer stays small.

## Reading the navbar health figures

The figures next to the LogShed logo show whether LogShed is keeping up. Select the rate to open the **Ingestion health** panel with all of them. On a phone, the navbar itself shows only the rate and any losses.

| Figure | What it means | What is normal |
|---|---|---|
| **Rate** | Logs received per second. | Whatever your devices send. A sudden jump usually means a device is in trouble or has become noisy. |
| **Queue** | Logs received but not stored yet. | Close to 0. It may climb in a burst and then drain. |
| **Lost** | Logs LogShed could not take in because its queue was full (10,000 logs). | 0. The navbar shows it only when it is above 0. |
| **UDP lost** | UDP messages the operating system threw away before LogShed could read them. Not included in Lost. | 0. The navbar shows it only when it is above 0. |
| **Loop lag** (panel only) | How late LogShed gets to its work. Look at the 95th percentile. | A few milliseconds. A short spike in the max is normal during a large search or delete. |
| **Syslog TLS** (panel only) | The state of the [TLS listener and its certificate](syslog-tls.md#certificate-expiry-and-the-health-panel), if you set one up. | The port and expiry date. |

**Lost** and **UDP lost** count from the last time LogShed started. Logs discarded by your drop rules are not in either.

If **UDP lost** keeps growing, move the busiest devices to TCP and [raise the UDP buffer](#lose-fewer-udp-messages). With `network_mode: host`, the figure counts every UDP program on the host, so it may have nothing to do with LogShed.

### When the amber dot turns on

Rest the mouse on the dot to see the reason. It is one of these:

- **The health check failed**, or the browser cannot reach LogShed. Look at `docker logs logshed`.
- **LogShed is near its processing limit.** For 30 seconds, it has been getting to its work at least 50 ms late, its queue has been at least half full, or **Lost** has kept growing. **UDP lost** does not turn the dot on.
- **Syslog over TLS needs attention.** See [Certificate expiry and the health panel](syslog-tls.md#certificate-expiry-and-the-health-panel).

If LogShed stays near its limit:

- Send fewer logs. Turn off noisy sources on the device, or discard their lines with [drop rules](../rules/drop-rules.md).
- Simplify or remove alert and drop rules that use regular expressions.
- Move busy devices from UDP to TCP.

### When the Console says it skipped live updates

When logs arrive faster than a browser tab can show them, LogShed skips some of them in the live view, and the Console says how many. It may also say "LogShed is busy: live updates may arrive late." Skipped updates are still stored: search to see them.

The same figures are available to scripts and dashboards from `GET /api/v1/system/metrics`. See the [REST API specification](../spec/api.md).
