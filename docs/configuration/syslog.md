# Syslog and ingest settings

The variables for receiving logs over syslog and HTTP, and the time limit for rule patterns. The defaults suit most home labs. To connect a device, start with [Syslog over UDP or TCP](../guides/syslog.md).

## Syslog listener

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `SYSLOG_PORT` | `1514` | Docker Compose only | Port inside the container for syslog over UDP and TCP, `1` to `65535`, over IPv4 and IPv6. | 1.0.0 |
| `SYSLOG_MAX_TCP_CONNECTIONS` | `250` | Web interface or Compose | Most TCP connections open at the same time. | 1.1.0 |
| `SYSLOG_MAX_TCP_CONNECTIONS_PER_IP` | `20` | Web interface or Compose | Most TCP connections open from one address, so one host cannot use them all. | 1.3.0 |
| `SYSLOG_TCP_INACTIVITY_TIMEOUT` | `0.0` | Web interface or Compose | Closes a TCP connection that has sent nothing for this many seconds, up to `86400`. `0` never closes it. | 1.1.0 |
| `SYSLOG_UDP_RECEIVE_BUFFER_BYTES` | `8388608` (8 MiB) | Docker Compose only | Buffer LogShed asks the system for, to hold bursts of UDP messages. `0` keeps the system's own size; the largest value is `2147483647`. | 1.3.0 |

The settings marked **Web interface or Compose** are in **Settings > Advanced**. A change there applies at once.

**If a sender's TCP connections are refused**, LogShed logs a warning that says which limit was reached. For `per-IP`, raise `SYSLOG_MAX_TCP_CONNECTIONS_PER_IP`. For the total or `per-/64`, raise `SYSLOG_MAX_TCP_CONNECTIONS`: all IPv6 addresses in the same /64 network (usually one home network) share half of it (125 by default).

**If LogShed warns at start that the UDP receive buffer is smaller than requested**, the Docker host limits it, and UDP messages can be lost in a burst. Raise `net.core.rmem_max` on the host, not in the Compose file: Docker refuses it there. The commands are in [UDP or TCP Syslog](../guides/syslog.md#udp-or-tcp-syslog). To keep the small buffer and silence the warning, set `SYSLOG_UDP_RECEIVE_BUFFER_BYTES` to the size the warning gives.

### Syslog over TLS

TLS encrypts logs on their way to LogShed, for senders on a VPS, a remote site or a network you do not trust. It runs beside plain syslog and shares its TCP connection limits. For certificates, sender examples and problems, see [Syslog over TLS](../guides/syslog-tls.md).

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `SYSLOG_TLS_CERT_FILE` | *(empty)* | Docker Compose only | Certificate file (PEM), followed by any intermediate certificates. TLS starts only when this and `SYSLOG_TLS_KEY_FILE` are both set. | 2.0.0 |
| `SYSLOG_TLS_KEY_FILE` | *(empty)* | Docker Compose only | Private key file for that certificate (PEM, without a password). | 2.0.0 |
| `SYSLOG_TLS_PORT` | `6514` | Docker Compose only | Port inside the container for syslog over TLS, `1` to `65535`. | 2.0.0 |
| `SYSLOG_TLS_CLIENT_CA_FILE` | *(empty)* | Docker Compose only | CA certificates (PEM) for checking senders. When set, only senders with a certificate from one of these CAs can connect. When empty, anyone who can reach the port can send. | 2.0.0 |

All of these files must be readable by `PUID`. If any of them cannot be loaded, LogShed logs an error, leaves TLS off, carries on with plain syslog and tries again every 30 seconds. A renewed certificate is picked up within 5 minutes, without a restart.

## HTTP ingest and rule patterns

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `INGEST_MAX_BODY_BYTES` | `5242880` (5 MiB) | Docker Compose only | Largest request `POST /api/v1/ingest` accepts, in bytes. Larger ones get `413`. The other limits are in [HTTP ingest API](../guides/http-ingest.md#limits). | 1.3.0 |
| `USER_REGEX_TIMEOUT_MS` | `50` | Docker Compose only | Milliseconds one match of a rule's regular expression may take. A slower match counts as no match, and a rule that keeps timing out is switched off. See [Alert rules](../rules/alert-rules.md#match-pattern-and-match-as-a-regular-expression). | 1.3.0 |

If a variable on this page that is **Docker Compose only** has a number LogShed cannot use, the default applies.
