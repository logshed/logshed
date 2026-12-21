# Syslog and ingest settings

The environment variables for the syslog listener, HTTP ingest and rule patterns.

## Syslog Listener

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `SYSLOG_PORT` | `1514` | Docker Compose only | Port for both UDP and TCP syslog ingestion, on every IPv4 and IPv6 address of the container (valid range 1 to 65535). | 1.0.0 |
| `SYSLOG_TLS_CERT_FILE` | *(empty)* | Docker Compose only | Certificate file (PEM, with any intermediate certificates after it) for syslog over TLS (RFC 5425). The TLS listener starts only when this and `SYSLOG_TLS_KEY_FILE` are both set. The file must be readable by `PUID`. LogShed checks it every 5 minutes and uses a renewed certificate for new connections without a restart. | 2.0.0 |
| `SYSLOG_TLS_KEY_FILE` | *(empty)* | Docker Compose only | Private key file (PEM, not encrypted) for `SYSLOG_TLS_CERT_FILE`. | 2.0.0 |
| `SYSLOG_TLS_PORT` | `6514` | Docker Compose only | TCP port of the syslog TLS listener, on every IPv4 and IPv6 address of the container. Values outside 1 to 65535 fall back to `6514`. | 2.0.0 |
| `SYSLOG_TLS_CLIENT_CA_FILE` | *(empty)* | Docker Compose only | CA certificates (PEM) that sign the senders' client certificates. When set, a sender must present a certificate from one of these CAs or its connection is refused. When empty, anyone who can reach the TLS port can send, as on the plain port. | 2.0.0 |
| `SYSLOG_MAX_TCP_CONNECTIONS` | `250` | Web UI or Compose | Maximum number of concurrent Syslog TCP client connections. | 1.1.0 |
| `SYSLOG_MAX_TCP_CONNECTIONS_PER_IP` | `20` | Web UI or Compose | Maximum number of concurrent Syslog TCP connections from one source IP, so a single host cannot use every slot. The IPv6 addresses of one /64 network also share at most half of `SYSLOG_MAX_TCP_CONNECTIONS` (125 by default), since a host can rotate addresses within its /64. Extra connections are refused with a warning. In **Settings > Advanced > Syslog TCP Connection Limits** (applies at once to new connections) or Compose. | 1.3.0 |
| `SYSLOG_TCP_INACTIVITY_TIMEOUT` | `0.0` | Web UI or Compose | Inactivity timeout in seconds for Syslog TCP connections, `0` to `86400` (a larger value counts as `86400`) (`0.0` disables timeout, keeping persistent streams connected). | 1.1.0 |
| `SYSLOG_UDP_RECEIVE_BUFFER_BYTES` | `8388608` (8 MiB) | Docker Compose only | Receive buffer size requested for the UDP syslog socket, in bytes. `0` keeps the operating system default. The kernel caps the request at `net.core.rmem_max`; the startup log reports the size actually granted and logs a warning when it is smaller than requested. A value that is not a whole number from `0` to `2147483647` falls back to the default with a warning. Not shown in the web interface. | 1.3.0 |

**UDP can lose messages in bursts; TCP does not lose them in the kernel.** UDP syslog has no delivery guarantee. When a burst arrives faster than LogShed reads it, the kernel discards the datagrams that do not fit in the socket receive buffer, and neither the sender nor LogShed's own queue ever sees them. LogShed reports those as **UDP lost** in the navbar and as `udp_receive_errors` in `GET /api/health` and `GET /api/v1/system/metrics` (see [Sending Logs](../guides/syslog.md#udp-or-tcp-syslog)). TCP syslog does not lose messages this way, because TCP resends and slows the sender down instead of discarding. (If LogShed's own in-memory queue ever fills, new logs are dropped and counted in **Lost**; TCP syslog senders are first slowed down for up to 2 seconds.) Prefer TCP for sources that must not lose lines, and raise the buffer on the host for busy UDP sources:

```bash
sudo sysctl -w net.core.rmem_max=8388608                           # takes effect at once
echo "net.core.rmem_max=8388608" | sudo tee -a /etc/sysctl.conf    # keeps it after a reboot
```

Set this on the Docker host, not in the Compose file: Docker refuses `net.core.rmem_max` under `sysctls:` because it is not a per-container setting. On a default Linux host (`rmem_max` of 212992) LogShed logs a warning at every start that names the size it got; either raise `rmem_max` as above or set `SYSLOG_UDP_RECEIVE_BUFFER_BYTES` to that size to silence it.

**Syslog over TLS** encrypts logs on their way to LogShed, for senders on a VPS, a remote site or an untrusted VLAN. It accepts TLS 1.2 and 1.3 (1.3 only with [`TLS_HYBRID_ONLY`](security.md#hybrid-only-key-exchange)), octet-counted and newline framing, and shares the TCP connection limits above with the plain port; a sender's TLS handshake has 10 seconds once its connection is accepted. A missing or unreadable certificate or key is logged as an error and leaves plain syslog running without TLS; LogShed tries again every 30 seconds and starts the listener once the files load. Set-up, certificates and sender examples: [Sending Logs](../guides/syslog-tls.md).

## HTTP Ingest and Rule Patterns

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `INGEST_MAX_BODY_BYTES` | `5242880` (5 MiB) | Docker Compose only | Largest request body accepted by `POST /api/v1/ingest`, in bytes. Larger bodies are refused with `413`. A request may also hold at most 10,000 entries (`413`), `message` and `raw` are cut to 64 KB each, and `source_ip`, `source_alias` and `app_name` to 255 characters. Invalid or non-positive values fall back to the default. See [Sending Logs](../guides/http-ingest.md) for the full list of limits. | 1.3.0 |
| `USER_REGEX_TIMEOUT_MS` | `50` | Docker Compose only | Time limit in milliseconds for one match of a user-written alert or drop rule regular expression. A pattern that runs longer counts as no match and logs a warning naming the rule, so one bad pattern cannot freeze ingestion. A rule whose pattern times out 20 times within 5 minutes is switched off automatically (see the [Rules Guide](../rules/alert-rules.md#match-pattern-and-match-as-a-regular-expression)). Invalid or non-positive values fall back to `50`. | 1.3.0 |
