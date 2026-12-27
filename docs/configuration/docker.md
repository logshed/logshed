# Docker log tailing settings

LogShed collects the logs of the containers on the machine it runs on, through the Docker socket you mount into it. Use these settings to leave containers out, use a socket proxy, or add other Docker hosts. For how container logs are named, see [Docker containers](../guides/docker.md).

You can change most of this in **Settings > Sources**, where the local Docker host is called **Primary Docker**. The first four variables below affect only that host. Other hosts have their own settings there.

## The local Docker host

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `DOCKER_HOST` | `unix:///var/run/docker.sock` | Web UI or Compose | The Docker socket (`unix:///path/to/socket`) or socket proxy (`tcp://host:port`). `none`, `off` or `disabled` turns collection from the local host off. | 1.0.0 |
| `ENABLE_DOCKER` | `true` | Web UI or Compose | Turns collection from the local host on or off. It cannot turn it on while `DOCKER_HOST` is `none`. | 1.1.0 |
| `DOCKER_EXCLUDE_CONTAINERS` | *(empty)* | Web UI or Compose | Comma-separated names or IDs of containers to leave out. | 1.1.0 |
| `DOCKER_SOURCE_ALIAS` | `docker` | Web UI or Compose | Source name for the local host's logs. Read only on a new install; after that, change it in **Settings > Sources**, which also updates your rules and saved views. | 1.1.0 |

On a new install, the values of these variables are also saved as Primary Docker's settings. If you installed with `DOCKER_HOST=none` or `ENABLE_DOCKER=false` and remove the variable later, collection stays off until you change the host in **Settings > Sources**.

> [!WARNING]
> Any program that can use the Docker socket can control the host. For more protection, use a [socket proxy](#use-a-socket-proxy). If your socket belongs to the `root` group, LogShed has to join that group to read it and logs a warning at start: a proxy avoids that too.

### Use a socket proxy

A socket proxy lets LogShed read container logs and refuses requests that change anything. Add it to your `docker-compose.yml`, and remove the `docker.sock` line from LogShed's own `volumes`:

```yaml
services:
  dockerproxy:
    image: tecnativa/docker-socket-proxy
    container_name: dockerproxy
    restart: unless-stopped
    environment:
      - CONTAINERS=1
      - LOG_LEVEL=warning   # otherwise it logs every request LogShed makes, and LogShed collects those lines
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro

  logshed:
    # Your existing settings, and:
    environment:
      - DOCKER_HOST=tcp://dockerproxy:2375
```

Do not publish the proxy's port 2375: anyone who can reach it can read your containers' logs, settings and files.

## Other Docker hosts

Add them with **Add Docker Host** in **Settings > Sources**, or list them in a variable:

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `DOCKER_ADDITIONAL_HOSTS` | *(empty)* | Docker Compose only | Docker hosts to add at start-up, as a JSON list. | 1.3.0 |
| `DOCKER_ALLOWED_SOCKETS` | *(empty)* | Docker Compose only | Comma-separated extra socket paths you may enter for a Docker host, for example `/run/podman/podman.sock`. Mount the socket into the container too, and make sure `PUID` or `PGID` can read and write it. | 1.3.0 |

An example of `DOCKER_ADDITIONAL_HOSTS`:

```json
[{"name": "remote-node", "url": "tcp://192.168.1.50:2375", "source_alias": "remote-docker"}]
```

Each host needs a `name` and a `url`; one without them is skipped with a warning in the log. LogShed adds a host only if none with that name exists, so your later changes in the web UI are kept. That also means a host you delete there comes back at the next start while it is still in the variable.

**If saving a host fails:**

- `Unix socket path must end in docker.sock...`: add the path to `DOCKER_ALLOWED_SOCKETS` and recreate the container.
- `Docker URL points to a link-local or cloud metadata address...`: use the host's normal LAN address.
- `A CA certificate is required...`: TLS to another machine needs the CA certificate that signed the Docker host's certificate.

## TLS to a Docker host

Edit the host in **Settings > Sources**, tick **Use Mutual TLS (mTLS)** and paste in the certificates. **Verify TLS host name** is on by default, so the certificate must list the name or IP address in the URL. If you connect by IP address and the certificate does not list it, reissue the certificate or turn the option off for that host.

### The "Weak key" badge

A host shows **Weak key** when its CA or client certificate uses a P-256 or Ed25519 key, or an RSA key under 3072 bits. After an NSA advisory in December 2026, such keys may be forgeable. LogShed still connects, but P-384 or RSA-3072 keys are safer.

To make new certificates with P-384 keys, replace `docker.lan` and `192.168.1.50` with your host's name and address:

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

For RSA, use `-newkey rsa:3072` in place of `-newkey ec -pkeyopt ec_paramgen_curve:P-384`. Keep the `keyUsage` part of the first command: LogShed refuses a CA certificate without it.

- The Docker host needs `ca.pem`, `server-cert.pem` and `server-key.pem` (`--tlsverify --tlscacert --tlscert --tlskey`).
- LogShed needs `ca.pem`, `client-cert.pem` and `client-key.pem`.

## Timing

You should not need to change these. All are in seconds, and apply to every Docker host.

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `DOCKER_SOCKET_POLL_INTERVAL` | `5.0` | Docker Compose only | How often LogShed looks for the Docker socket when it is missing at start-up. | 1.1.0 |
| `DOCKER_SOCKET_POLL_MAX` | `60.0` | Docker Compose only | How long it keeps looking. After that it stops trying, although **Settings > Sources** still shows **Reconnecting**. Once the socket is there, restart LogShed, or edit the host and save it. | 1.1.0 |
| `DOCKER_HEARTBEAT_INTERVAL` | `30.0` | Docker Compose only | How often LogShed checks that a Docker connection still works. `0` turns the check off. | 1.1.0 |
| `DOCKER_DISCOVERY_INTERVAL` | `60.0` | Docker Compose only | How often LogShed checks for containers that have gone and stops following them. New containers are picked up as they start, not by this check. `0` turns it off. | 1.2.0 |
| `DOCKER_READ_TIMEOUT` | *(empty)* | Docker Compose only | Leave this empty, which means no limit. A number makes LogShed drop and reopen any Docker connection that has been silent for that long, including the one that reports new containers. `0` does not mean "no limit": it stops collection from working. | 1.1.0 |
