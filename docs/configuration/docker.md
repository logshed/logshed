# Docker log tailing settings

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `DOCKER_HOST` | `unix:///var/run/docker.sock` | Web UI or Compose | Docker daemon endpoint of the local Docker host, "Primary Docker" in Settings > Sources (`unix:///path/to/socket` or `tcp://host:port`). Set, it wins over the URL saved for that host and locks the field (the saved URL is kept for when the variable is removed). `none`, `off` or `disabled` also turns the host off and locks its switch. Unset, the URL saved in Settings > Sources applies (this socket on a new install). Other Docker hosts are not affected. | 1.0.0 |
| `ENABLE_DOCKER` | `true` | Web UI or Compose | Enable or disable log collection from the local Docker host ("Primary Docker" in Settings > Sources; `true` or `false`). Set, it wins over the switch saved in Settings > Sources, both ways, and locks it; on a new install it also sets the saved switch. A value LogShed cannot read is ignored with a warning at startup. `DOCKER_HOST=none` keeps the host off whatever this says. Other Docker hosts have their own switches and keep collecting. | 1.1.0 |
| `DOCKER_SOURCE_ALIAS` | `docker` | Web UI or Compose | Host or source name assigned to logs collected from the local Docker host. Read only when LogShed creates its database: after that, change it on the host in Settings > Sources (a change to the variable does nothing, and it never locks the field, since renaming an alias also renames it in rules and views). | 1.1.0 |
| `DOCKER_EXCLUDE_CONTAINERS` | *(empty)* | Web UI or Compose | Comma-separated list of container names or container IDs the local Docker host leaves out of log tailing. Set, it wins over the list saved in Settings > Sources and locks the field; unset, the saved list applies (on a new install it starts as this variable's value). | 1.1.0 |
| `DOCKER_READ_TIMEOUT` | `60.0` | Docker Compose only | Read timeout in seconds for streaming container log output from the Docker API. | 1.1.0 |
| `DOCKER_HEARTBEAT_INTERVAL` | `30.0` | Docker Compose only | Interval in seconds between Docker API connection health checks. | 1.1.0 |
| `DOCKER_SOCKET_POLL_INTERVAL` | `5.0` | Docker Compose only | Initial delay in seconds when polling for socket availability during startup or reconnect. | 1.1.0 |
| `DOCKER_SOCKET_POLL_MAX` | `60.0` | Docker Compose only | Maximum backoff duration in seconds for Docker socket reconnect attempts. | 1.1.0 |
| `DOCKER_DISCOVERY_INTERVAL` | `60.0` | Docker Compose only | Interval in seconds between periodic container discovery scans to detect newly started or stopped containers. | 1.2.0 |
| `DOCKER_ALLOWED_SOCKETS` | *(empty)* | Docker Compose only | Comma-separated list of extra Unix socket paths that Docker hosts may use. By default a `unix://` host URL must end in `docker.sock` or be the `DOCKER_HOST` socket; any other path is refused with `422` when you save the host. Stored hosts are not re-checked, so collection from an already saved host keeps running. Example: `/run/podman/podman.sock`. | 1.3.0 |
| `DOCKER_ADDITIONAL_HOSTS` | *(empty)* | Docker Compose only | JSON-encoded array of remote Docker endpoints to pre-seed on startup (for example, `[{"name": "remote-node", "url": "tcp://192.168.1.50:2375", "source_alias": "remote-docker"}]`). A host whose name already exists is left as it is, and the hosts never lock: change them in Settings > Sources. | 1.3.0 |

> [!WARNING]
> **Docker socket owned by group 0:** when the mounted Docker socket belongs to the `root` group (some Docker Desktop and rootful setups), the container adds its app user to the root group so it can read the socket, as in 1.2.x, and logs a warning at startup. Any process that can use the Docker socket can already control the host, so prefer a Docker socket proxy (such as `tecnativa/docker-socket-proxy`) with `DOCKER_HOST=tcp://proxy:2375` instead.

**TLS to remote Docker hosts:** each Docker host has a "Verify TLS host name" toggle (on by default). With it on, the daemon certificate must match the host name in the URL, so a host reached by IP address needs a certificate that lists that IP (an IP SAN). Turn the toggle off for such hosts. TLS to a host that is not on this machine also requires a CA certificate. Docker host URLs that point at link-local or cloud metadata addresses, or whose host name resolves to one, are refused when a host is saved or tested in the web UI (`DOCKER_HOST` and `DOCKER_ADDITIONAL_HOSTS` are not checked). A `DOCKER_ADDITIONAL_HOSTS` value that is not a valid JSON array of objects is ignored with a warning in the log, and so is each entry that is not an object or has no `name` or `url`. Hosts are added at start-up only when no Docker host of that name exists, so later changes in the web UI are kept.

**Docker TLS certificate keys:** when TLS is on, Settings > Sources marks a Docker host "Weak key" when its CA or client certificate has a P-256, Ed25519 or RSA key under 3072 bits, and Test Connection lists the same warnings. Since the December 2026 NSA advisory, 256-bit elliptic curve keys may be forgeable; RSA-3072 and P-384 are the stopgap until Docker takes post-quantum (ML-DSA) certificates. LogShed still connects with such keys. To reissue the daemon's CA and certificates with P-384 keys:

```sh
openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes -days 3650 \
  -keyout ca-key.pem -out ca.pem -subj "/CN=Docker CA" -addext "keyUsage=critical,keyCertSign,cRLSign"
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes \
  -keyout server-key.pem -out server.csr -subj "/CN=docker.lan"
printf 'subjectAltName=DNS:docker.lan,IP:192.168.1.50\nextendedKeyUsage=serverAuth\n' > server.ext
openssl x509 -req -in server.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial -days 825 -out server-cert.pem -extfile server.ext
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes \
  -keyout client-key.pem -out client.csr -subj "/CN=logshed"
printf 'extendedKeyUsage=clientAuth\n' > client.ext
openssl x509 -req -in client.csr -CA ca.pem -CAkey ca-key.pem -CAcreateserial -days 825 -out client-cert.pem -extfile client.ext
```

For RSA, use `-newkey rsa:3072` in place of `-newkey ec -pkeyopt ec_paramgen_curve:P-384`. Keep the CA's `keyUsage` line: LogShed checks Docker certificates strictly (Python 3.13 and later), and refuses a CA certificate without it. The daemon takes `ca.pem`, `server-cert.pem` and `server-key.pem` (`--tlsverify --tlscacert --tlscert --tlskey`); LogShed takes `ca.pem`, `client-cert.pem` and `client-key.pem`.
