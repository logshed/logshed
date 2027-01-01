# Docker log collection settings

LogShed collects the logs of the containers on the machine it runs on, through the Docker socket you mount into it. Use these settings to leave containers out, use a socket proxy, or add other Docker hosts. For how container logs are named, see [Docker containers](../guides/docker.md).

You can change most of this in **Settings > Sources**, where the local Docker host is called **Primary Docker**. The first four variables below affect only that host. Other hosts have their own settings there.

## The local Docker host

> [!WARNING]
> Any program that can use the Docker socket can control the host. For more protection, use a [socket proxy](#use-a-socket-proxy). If your socket belongs to the `root` group, LogShed has to join that group to read it and logs a warning at start: a proxy avoids that too.

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `DOCKER_HOST` | `unix:///var/run/docker.sock` | Web interface or Compose | The Docker socket (`unix:///path/to/socket`) or socket proxy (`tcp://host:port`). `none`, `off` or `disabled` turns collection from the local host off. | 1.0.0 |
| `ENABLE_DOCKER` | `true` | Web interface or Compose | Turns collection from the local host on or off. It cannot turn it on while `DOCKER_HOST` is `none`. | 1.1.0 |
| `DOCKER_EXCLUDE_CONTAINERS` | *(empty)* | Web interface or Compose | Comma-separated names or IDs of containers to leave out. | 1.1.0 |
| `DOCKER_SOURCE_ALIAS` | `docker` | Web interface or Compose | Source name for the local host's logs. Read only on a new install; after that, change it in **Settings > Sources**, which also updates your rules and saved views. | 1.1.0 |

On a new install, the values of these variables are also saved as Primary Docker's settings. If you installed with `DOCKER_HOST=none` or `ENABLE_DOCKER=false` and remove the variable later, collection stays off until you change the host in **Settings > Sources**.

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

Then run `docker compose up -d`. In **Settings > Sources**, **Primary Docker** should say **Connected**.

Do not publish the proxy's port 2375: anyone who can reach it can read your containers' logs, settings and files. If LogShed runs on another machine, see [Other Docker hosts](#other-docker-hosts).

## Other Docker hosts

LogShed can also collect from Docker on other machines. Prepare each machine first, then add it to LogShed.

> [!WARNING]
> Never open the Docker daemon's own port 2375 to your network. It has no password, and anyone who can reach it controls that machine.

### Prepare the other machine

Choose one of these:

- **TLS (recommended).** The connection is encrypted, and only a client with a certificate you made can connect. Follow [TLS to a Docker host](#tls-to-a-docker-host). LogShed's key file gives full control of that machine, so keep it private.
- **A socket proxy behind a firewall.** LogShed can then only read, but the connection has no password and no encryption. The firewall is its only protection, so use this only on a network you trust, and only if that machine has a firewall that is switched on and blocks incoming connections by default.

To set up the socket proxy:

1. On the other machine, let only LogShed reach port 2375. With `ufw`, for example:

   ```bash
   sudo ufw allow from <LOGSHED_IP> to any port 2375 proto tcp
   ```

   `<LOGSHED_IP>` is the address of the machine LogShed runs on, or the container's own address if it has one on your network. `sudo ufw status verbose` should show `Status: active` and `deny (incoming)`. If it says `inactive`, first allow SSH (`sudo ufw allow ssh`) and everything else you use on that machine, and only then run `sudo ufw enable`. Otherwise you can lock yourself out.
2. Start the `dockerproxy` service from [Use a socket proxy](#use-a-socket-proxy) there, with the line `network_mode: host` added. Do not use `ports:` instead: Docker lets published ports past firewalls such as `ufw`, so everyone on your network could connect.
3. From a computer that is **not** the LogShed machine, run this with the other machine's address:

   ```bash
   curl -m 5 http://192.168.1.50:2375/version
   ```

   It must fail. If it prints version details, the firewall is not protecting the port: stop the proxy until it does. In Windows PowerShell, write `curl.exe` in place of `curl`.
4. Add the host as described below. In **Settings > Sources** it should say **Connected**. If it does not, the proxy may not be running, and the test in step 3 proved nothing: fix the connection, then repeat step 3.

### Add the host

Add hosts with **Add Docker Host** in **Settings > Sources**, or list them in a variable:

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `DOCKER_ADDITIONAL_HOSTS` | *(empty)* | Docker Compose only | Docker hosts to add at start-up, as a JSON list. | 1.3.0 |
| `DOCKER_ALLOWED_SOCKETS` | *(empty)* | Docker Compose only | Comma-separated extra socket paths you may enter for a Docker host, for example `/run/podman/podman.sock`. Mount the socket into the container too, and make sure `PUID` or `PGID` can read and write it. | 1.3.0 |

An example of `DOCKER_ADDITIONAL_HOSTS`, for a machine with a socket proxy:

```json
[{"name": "remote-node", "url": "tcp://192.168.1.50:2375", "source_alias": "remote-docker"}]
```

Each host needs a `name` and a `url`; one without them is skipped with a warning in the log. LogShed adds a host only if none with that name exists, so your later changes in the web interface are kept. That also means a host you delete there comes back at the next start while it is still in the variable.

**If saving a host fails:**

- `Unix socket path must end in docker.sock...`: add the path to `DOCKER_ALLOWED_SOCKETS` and recreate the container.
- `Docker URL points to a link-local or cloud metadata address...`: use the host's normal LAN address.
- `A CA certificate is required...`: TLS to another machine needs the CA certificate that signed the Docker host's certificate.

## TLS to a Docker host

These steps are for a Linux machine where systemd starts Docker, such as Debian or Ubuntu. On another system, set the options in step 3 as [Docker's guide](https://docs.docker.com/engine/security/protect-access/#use-tls-https-to-protect-the-docker-daemon-socket) describes; the other steps are the same.

1. **Make the certificates.** Run this in a new folder on a Linux computer (or in WSL on Windows). Replace `docker.lan` and `192.168.1.50` with the Docker host's name and address:

   ```sh
   openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:P-384 -nodes -days 1825 \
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

   Keep the folder: you need it to renew the certificates. Keep `ca-key.pem` and `client-key.pem` private, because whoever has one of them can control the Docker host.

2. **Copy `ca.pem`, `server-cert.pem` and `server-key.pem` to the Docker host.** There, in the folder you copied them to, run:

   ```bash
   sudo mkdir -p /etc/docker/tls
   sudo install -m 0600 ca.pem server-cert.pem server-key.pem /etc/docker/tls/
   ```

3. **Turn on TLS in Docker.** Print the line that starts Docker on that machine:

   ```bash
   systemctl cat docker | grep '^ExecStart='
   ```

   Run `sudo systemctl edit docker`, and add the three lines below between the two comments at the top. The empty `ExecStart=` is needed. The last line is the one you just printed (the last one, if there were several), with everything from `-H tcp://` added at its end:

   ```ini
   [Service]
   ExecStart=
   ExecStart=/usr/bin/dockerd -H fd:// --containerd=/run/containerd/containerd.sock -H tcp://0.0.0.0:2376 --tlsverify --tlscacert=/etc/docker/tls/ca.pem --tlscert=/etc/docker/tls/server-cert.pem --tlskey=/etc/docker/tls/server-key.pem
   ```

   Never leave out `--tlsverify`: it is what makes Docker refuse everyone without a certificate from you. Then restart Docker. This usually stops the containers on that machine, and only those with a restart policy start again by themselves:

   ```bash
   sudo systemctl restart docker
   ```

   If Docker does not start, `journalctl -u docker` shows why. To undo the change, delete the lines you added from `/etc/systemd/system/docker.service.d/override.conf`, then run `sudo systemctl daemon-reload`, `sudo systemctl reset-failed docker` and `sudo systemctl restart docker`.

   If the machine has a firewall, let LogShed's address reach port 2376.

4. **Check that Docker refuses strangers.** On the machine LogShed runs on, run this with the Docker host's address:

   ```bash
   curl -k -m 5 https://192.168.1.50:2376/version
   ```

   It must end in an error about a certificate, such as `alert certificate required`. If it prints version details, `--tlsverify` is missing: undo the change until you have fixed it. If the connection times out or is refused, the test proves nothing: check the firewall and that Docker is running, then try again.

5. **Add the host in LogShed.** In **Settings > Sources**, select **Add Docker Host** and enter the address with port 2376, such as `tcp://192.168.1.50:2376`. Tick **Use Mutual TLS (mTLS)** and paste in the contents of `ca.pem`, `client-cert.pem` and `client-key.pem`. The host should then say **Connected**.

**Verify TLS host name** is on by default, so the certificate must list the name or IP address in the URL. If you connect by IP address and the certificate does not list it, make the certificate again or turn the option off for that host.

**The Docker host's and LogShed's certificates last 825 days**, and LogShed does not warn you before they expire. To renew them, run the two `openssl x509` commands of step 1 again in the same folder. Replace `/etc/docker/tls/server-cert.pem` on the Docker host and restart Docker, which stops containers as in step 3. Then edit the host in LogShed and paste in the new `client-cert.pem`.

**The CA lasts five years.** Before then, run all of step 1 again in a new folder, and replace the files on the Docker host and in LogShed.

### The "Weak key" badge

A host shows **Weak key** when its CA or client certificate uses a P-256 or Ed25519 key, or an RSA key under 2048 bits. After an NSA advisory in December 2026, P-256 and Ed25519 keys may be forgeable, and RSA keys that short are no longer safe. LogShed still connects, but P-384 or RSA-3072 keys are safer. To replace them, make new certificates with the steps above: the commands use P-384.

For RSA, use `-newkey rsa:3072` in place of `-newkey ec -pkeyopt ec_paramgen_curve:P-384`. Keep the `keyUsage` part of the first command: LogShed refuses a CA certificate without it.

P-384 and RSA-3072 are good for some years, not for ever: [NIST's schedule](https://csrc.nist.gov/projects/crypto-transitions/timelines) advises against them after 2028 and no longer allows them after 2032, when post-quantum keys should have replaced them. P-256 and Ed25519 are already advised against, and no longer allowed after 2027. These dates are rules for the US government and a guide for everyone else.

## Timing

You should not need to change these. All are in seconds, and apply to every Docker host.

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `DOCKER_SOCKET_POLL_INTERVAL` | `5.0` | Docker Compose only | How often LogShed looks for the Docker socket when it is missing at start-up. | 1.1.0 |
| `DOCKER_SOCKET_POLL_MAX` | `60.0` | Docker Compose only | How long it keeps looking. After that it stops trying, although **Settings > Sources** still shows **Reconnecting**. Once the socket is there, restart LogShed, or edit the host and save it. | 1.1.0 |
| `DOCKER_HEARTBEAT_INTERVAL` | `30.0` | Docker Compose only | How often LogShed checks that a Docker connection still works. `0` turns the check off. | 1.1.0 |
| `DOCKER_DISCOVERY_INTERVAL` | `60.0` | Docker Compose only | How often LogShed checks for containers that have gone and stops following them. New containers are picked up as they start, not by this check. `0` turns it off. | 1.2.0 |
| `DOCKER_READ_TIMEOUT` | *(empty)* | Docker Compose only | Leave this empty, which means no limit. A number makes LogShed drop and reopen any Docker connection that has been silent for that long, including the one that reports new containers. `0` does not mean "no limit": it stops collection from working. | 1.1.0 |
