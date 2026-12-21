# Syslog over UDP or TCP

How LogShed receives syslog, which port to use, and what the health figures in the navbar mean.

> [!IMPORTANT]
> **Default Ports & Port Mapping:**
> LogShed listens on UDP port `1514` and TCP port `1514` by default, over IPv4 and IPv6.
>
> **IPv6 senders** need IPv6 on the container's network: for example Unraid's `br0` with IPv6 turned on, or a Docker Compose network with `enable_ipv6: true`. On a network without IPv6, Docker's proxy (`docker-proxy`, on by default) forwards IPv6 senders that reach a published port over IPv4, so LogShed sees them all as the network's gateway address (such as `172.17.0.1`) and one alias cannot tell them apart; with the proxy turned off they do not arrive at all. A container with no IPv6 at all logs one warning at start and listens on IPv4 only. A link-local sender (an `fe80::` address) arrives with its interface, such as `fe80::1%eth0`: give its alias the address in that form.
>
> Many appliances and network devices forward to the standard syslog port `514` by default. If your forwarders cannot specify a custom destination port, map host port `514` to container port `1514` in your `docker-compose.yml` or `docker run` command:
>
> ```yaml
> ports:
>   - "514:1514/udp"
>   - "514:1514/tcp"
> ```
>
> Both listening ports can also be modified directly using the `SYSLOG_PORT` environment variable. See [Syslog Listener](../configuration/syslog.md#syslog-listener) for full details.

## UDP or TCP Syslog

Most devices let you choose UDP or TCP when you add LogShed as a syslog target. The choice matters when a lot of logs arrive at once.

- **UDP can lose messages in bursts.** UDP has no delivery guarantee. If a burst arrives faster than LogShed reads it, the kernel discards the datagrams that do not fit in the socket receive buffer. The sender is not told, and LogShed never sees those messages, so they are not part of the **Lost** figure. LogShed counts them separately and shows **UDP lost: N** in the navbar (only when above 0). The same count is `udp_receive_errors` in `GET /api/health` and `GET /api/v1/system/metrics`.
- **TCP does not lose messages this way.** TCP resends data and slows the sender down instead of discarding it, so nothing is lost in the kernel buffer. LogShed also slows TCP senders down while its own queues are full, for up to 2 seconds at a time when storage falls behind, instead of discarding their messages. Only a longer stall (such as a large delete) loses TCP messages, and those count in **Lost**. A TCP sender that keeps sending faster than LogShed can store is held back for as long as it does, so give such a sender a queue of its own (rsyslog and syslog-ng have one) rather than letting it block the program that writes the logs. Use TCP for sources that must not lose lines (firewalls, authentication logs), when the device supports it. Persistent TCP connections count against `SYSLOG_MAX_TCP_CONNECTIONS` (250) and `SYSLOG_MAX_TCP_CONNECTIONS_PER_IP` (20), and the IPv6 addresses of one /64 network share at most half of the first (125).
- **Raise the UDP buffer for busy UDP sources.** LogShed asks for an 8 MiB receive buffer by default (`SYSLOG_UDP_RECEIVE_BUFFER_BYTES`), but the kernel caps the request at `net.core.rmem_max`, which is only 212992 bytes on many Linux hosts. The startup log reports the size LogShed actually got and logs a warning with the fix when it is smaller than requested. On the Docker host, run:

  ```bash
  sudo sysctl -w net.core.rmem_max=8388608                           # takes effect at once
  echo "net.core.rmem_max=8388608" | sudo tee -a /etc/sysctl.conf    # keeps it after a reboot
  ```

  Then restart the LogShed container. Do not try to set this with a `sysctls:` entry in `docker-compose.yml`: Docker refuses `net.core.rmem_max` there because it is a host-wide setting. If you cannot change the host, set `SYSLOG_UDP_RECEIVE_BUFFER_BYTES` to the size the startup log reports to silence the warning (the buffer then stays small).
- **Watch the processing load.** When LogShed gets close to the most it can handle, UDP messages start to be lost before anything else goes wrong. The navbar shows how close it is: see [Reading the Navbar Health Figures](#reading-the-navbar-health-figures).
- **What "UDP lost" counts.** It is the kernel's receive-buffer error counter for UDP, over IPv4 and IPv6 together, since the syslog listener started. The counter belongs to the network namespace: in a normal container it counts only LogShed's own sockets, but with `network_mode: host` it counts every UDP socket on the host, including ones that have nothing to do with syslog. It is blank (and the navbar hides it) when LogShed cannot read it, for example on a host that is not Linux.

## Reading the Navbar Health Figures

The figures next to the LogShed logo show how LogShed is keeping up with the logs it receives. Rest the mouse on a figure to see what it means, or click or tap the rate for the **Ingestion health** panel, which lists every figure below (on a phone too, where the navbar shows only the rate and any losses). They refresh every 10 seconds while the tab is open.

| Figure | What it means | What is normal |
|---|---|---|
| **Rate** | Logs received per second, averaged over the last 5 seconds. | Whatever your senders produce. A sudden jump usually means a device is in trouble or has become noisy. |
| **Queue** | Logs received but not yet stored. The queue holds up to 10,000. | Close to 0. It may climb briefly in a burst and then drain. |
| **Lost** (only when above 0) | Logs LogShed had to turn away because the queue was full, since it last started. Logs removed by drop rules are not counted here. | Not shown. |
| **UDP lost** (only when above 0) | Syslog UDP messages the operating system threw away before LogShed could read them, since it last started. They are not part of Lost. See [UDP or TCP Syslog](#udp-or-tcp-syslog). | Not shown. |
| **Amber dot** | LogShed is near its processing limit, the health check failed, or syslog over TLS needs attention (its certificate is near its expiry or has expired, its listener is off, or a renewal could not be loaded: see [Certificate expiry and the health panel](syslog-tls.md#certificate-expiry-and-the-health-panel)). Rest the mouse on it for the reason. | Not shown. |

### Event loop lag (in the Ingestion health panel)

LogShed does nearly all its work in one place, called the event loop: reading syslog, applying drop and alert rules, streaming to open Console tabs and answering the web interface. The loop works through one small job at a time. When there is more to do than it can keep up with, every job waits a little longer for its turn.

To measure this, LogShed asks to be woken every 100 ms and records how late each wake-up actually is. That delay is the **loop lag**. The Ingestion health panel (click the rate) shows three figures for the last 60 seconds:

- **now:** the lag of the latest wake-up.
- **95th percentile:** 95 out of 100 wake-ups were at least this punctual. This is the figure to watch: it shows how LogShed is coping in general and ignores rare spikes.
- **max:** the single worst wake-up. A spike of a few hundred milliseconds is normal during a large search, a delete or the nightly prune.

A healthy LogShed shows a 95th percentile of a few milliseconds. While the lag is high, LogShed reads its syslog sockets late, and UDP messages that arrive in the meantime can overflow the receive buffer and show up as **UDP lost**.

### When the amber dot turns on

The amber dot appears when one of these has held for 30 seconds (three health checks in a row):

- the 95th percentile loop lag is 50 ms or more, or
- the queue holds at least 5,000 logs (half full), or the Lost count keeps growing.

Its tooltip says which. The dot clears at the first check where neither holds. If it stays on:

- send fewer logs: drop noisy sources at the sender, or with [drop rules](../rules/drop-rules.md) in LogShed;
- simplify or remove regex alert and drop rules;
- move busy senders to TCP, which slows them down instead of losing messages.

While the dot is on because of the event loop, the Console shows "LogShed is busy: live updates may arrive late." above the log rows. When a flood is more than a browser tab can keep up with, LogShed skips live rows for that tab rather than slowing everything else down, and the Console says how many it skipped. Every log is still stored: search to see them.

The same figures are in `GET /api/health` and `GET /api/v1/system/metrics`: `ingest_rate`, `queue_depth`, `dropped_logs` (Lost), `udp_receive_errors` (UDP lost), and `loop_lag_ms`, `loop_lag_p95_ms` and `loop_lag_max_ms`.
