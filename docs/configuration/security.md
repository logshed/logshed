# Security and sign-in settings

The variables for encryption, cookies, reverse proxies, outgoing connections and single sign-on. If LogShed runs behind a reverse proxy, set `TRUSTED_PROXIES`. Most other installs can leave everything here at its default.

## Security

`TRUSTED_PROXIES`, `TRUST_DOCKER_PROXIES` and `COOKIE_SECURE` are also in **Settings > Security > Network & Reverse Proxy**. `ALLOW_PRIVATE_NOTIFICATION_TARGETS` is **Allow Local / LAN Webhook Targets** in **Settings > Advanced**.

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `LOGSHED_SECRET_KEY` | *(auto-generated)* | Docker Compose only | Master key that protects session cookies and the secrets stored in the database. Unset or blank, LogShed generates one in `/data/.secret_key`. Changing it later makes the stored secrets unreadable. See [Setting your own secret key](#setting-your-own-secret-key). | 1.0.0 |
| `COOKIE_SECURE` | *(empty)* | Web UI or Compose | Whether browsers may send the session cookie over HTTPS only (its `Secure` flag). `true`: always, so signing in at a plain `http://` address stops working. `false`: never, except after a single sign-on with an `https` App URL. Empty: the **Force Secure Session Cookies** switch decides. See [Behind a reverse proxy](#behind-a-reverse-proxy). | 1.1.0 |
| `TRUSTED_PROXIES` | *(empty)* | Web UI or Compose | Comma-separated IP addresses of your reverse proxies, for example `172.18.0.5`, or ranges (CIDR blocks such as `172.18.0.0/24`). LogShed believes the `X-Forwarded-For` and `X-Forwarded-Proto` headers only from these. See [Behind a reverse proxy](#behind-a-reverse-proxy). | 1.1.0 |
| `TRUST_DOCKER_PROXIES` | `false` | Web UI or Compose | `true` trusts every address in `172.16.0.0/12`, a range Docker uses for its networks, as a proxy. Not used while `TRUSTED_PROXIES` is set. Use `TRUSTED_PROXIES` instead if you can: with this on, some visitors can fake their address and avoid the login limit (those who arrive through Docker's own port forwarding or hairpin NAT). LogShed logs a warning at startup while it is in effect. | 1.1.0 |
| `TLS_HYBRID_ONLY` | `false` | Docker Compose only | Advanced. `true` makes every TLS connection LogShed makes or accepts use hybrid post-quantum key exchange (X25519MLKEM768, which needs TLS 1.3), or fail. Read [Hybrid-only key exchange](#hybrid-only-key-exchange) first: several things stop working. | 2.0.0 |
| `ALLOW_PRIVATE_NOTIFICATION_TARGETS` | `true` | Web UI or Compose | `false` stops notifications and webhooks from going to private (LAN) addresses, including names that resolve to them. See [Where notifications may go](#where-notifications-may-go). | 1.1.0 |

### Setting your own secret key

Most people can keep the generated key. Set `LOGSHED_SECRET_KEY` when you want the key kept out of `/data` and its backups. Do it before you enter any API keys or notification URLs: LogShed cannot read secrets that were saved under another key. Keep a copy of the key somewhere safe: a restored backup needs it.

On an existing install:

1. Use the contents of `/data/.secret_key` as the value, so that nothing is lost.
2. Restart LogShed with the variable set, and check that a stored secret still works, for example by sending a test notification.
3. Delete `/data/.secret_key`. LogShed no longer reads it, but while it is there, a copy of `/data` still includes the key. Copies you made earlier include it too.

This makes a key in the right format:

```bash
python3 -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

A passphrase works too, but make it long. LogShed puts it through a deliberately slow step at startup, which takes about half a second and 128 MiB of memory.

### Login limit

Each client address gets 5 failed password attempts a minute, and at most 2 attempts at the same time. IPv6 clients share one limit per /64. Over the limit, LogShed answers `429` with a `Retry-After` header, so wait a minute and try again. A successful login clears the count.

Behind a reverse proxy that is not in `TRUSTED_PROXIES`, every visitor counts as the same address.

### Where notifications may go

Webhooks and notifications may go to LAN addresses by default. Set `ALLOW_PRIVATE_NOTIFICATION_TARGETS=false` to allow only public ones. Loopback (`localhost`), link-local and cloud metadata addresses are refused either way.

LogShed checks the address when you save or test a channel, and again before each send. It does not follow HTTP redirects unless the channel's URL adds `redirect=yes`.

If `HTTP_PROXY`, `HTTPS_PROXY` or `ALL_PROXY` is set (in any letter case), notifications go through that proxy. The proxy itself may be on a loopback or private address.

## Behind a reverse proxy

A reverse proxy passes requests on, so LogShed sees the proxy's address instead of the visitor's. The proxy reports the visitor's address in a header called `X-Forwarded-For`, and whether they used HTTPS in `X-Forwarded-Proto`. Anyone can send these headers, so LogShed believes them only from the addresses you list.

Set `TRUSTED_PROXIES` to the address your proxy connects from, usually its container IP:

```yaml
- TRUSTED_PROXIES=172.18.0.5
```

To find the address, run this with your proxy container's name:

```bash
docker inspect -f '{{range $name, $net := .NetworkSettings.Networks}}{{$name}} {{$net.IPAddress}}{{"\n"}}{{end}}' <PROXY_CONTAINER>
```

It prints each Docker network the proxy is in, with its address there. Use the address on the network it shares with LogShed. If the proxy runs on another machine, use that machine's address instead. Docker can give the container another address when it is recreated. To prevent that, give the network a `subnet` and the proxy a fixed `ipv4_address` in the Compose file.

To check the setting, [send a test log](../guides/http-ingest.md#send-your-first-log) from another computer. In the command, put your proxy's address, such as `https://logshed.example.com`, in place of `http://<LOGSHED_IP>:8080`, and leave out `source_alias`. In the **Console**, the log's source should be that computer's address, or the name you gave it. If it is the proxy's address instead, put that address in `TRUSTED_PROXIES`.

If it is an address ending in `.1` that belongs to neither, it is probably a Docker network's gateway. **Do not list a gateway:** other visitors can arrive from it too, and could then fake their address. Put the proxy and LogShed on the same Docker network, and let the proxy connect to LogShed by its container name.

With the proxy in `TRUSTED_PROXIES`, LogShed sees each visitor's own address, which the login limit uses. That address is also the default source address of logs sent to the HTTP ingest API.

**Session cookies.** With the `Secure` flag, browsers send the session cookie over HTTPS only. While `COOKIE_SECURE` is empty, the **Force Secure Session Cookies** switch decides:

- **Off** (the default): the cookie gets the flag when LogShed knows that the sign-in came over HTTPS. Behind a proxy in `TRUSTED_PROXIES`, it knows this from the header `X-Forwarded-Proto: https`. After a single sign-on, an `https` App URL is enough.
- **On:** the cookie always gets the flag.

Some setups need more:

- **The proxy does not send `X-Forwarded-Proto`:** set `COOKIE_SECURE=true`, or turn on **Force Secure Session Cookies**. Browsers then keep the session only over HTTPS, so signing in at a plain `http://` address stops working.
- **Your Docker network has IPv6:** since 2.0.0 the web port listens on IPv6 too, so the proxy may connect over it. List both addresses, for example `TRUSTED_PROXIES=172.18.0.5,fd00:5e7:1::5`.
- **The proxy shares LogShed's network:** a sidecar in the same network, or a proxy or tunnel on the host with `network_mode: host`, connects from loopback (`127.0.0.1` or `::1`, the machine's address for itself). Loopback is trusted only when you list it: `TRUSTED_PROXIES=127.0.0.1,::1`.

> [!WARNING]
> List loopback only if that proxy adds the client's address to `X-Forwarded-For` (as nginx's `$proxy_add_x_forwarded_for` does) or replaces the header. If it passes the client's own header on unchanged, anyone can send a different address with each attempt and get past the login limit.

> [!WARNING]
> List only the proxies themselves, not a range that your visitors' own addresses are in. LogShed skips every trusted address when it looks for the visitor's, so a visitor inside the range can send a made-up one and get past the login limit. **Trust Docker Bridge Networks** (`TRUST_DOCKER_PROXIES`) covers all of `172.16.0.0/12`: do not use it if your network is in that range.

### If the Console keeps reconnecting

If the Console reloads its list about every 40 seconds, the proxy is holding back the live stream. Turn off buffering and compression for `text/event-stream` responses. LogShed already sends `X-Accel-Buffering: no`, which tells nginx not to buffer them.

The proxy does not need to compress LogShed's web files: they are sent compressed already. API responses are not.

### If an iPhone hangs after being locked

If reloading LogShed on an iPhone hangs for up to a minute after the phone was locked, turn off HTTP/3 (QUIC) for LogShed's host in the proxy. iOS drops the HTTP/3 connection when the phone locks, and the browser keeps trying it after unlock. HTTP/2 reconnects at once.

Also have the host send `Alt-Svc: clear`, or phones that were offered HTTP/3 keep using it until the proxy's offer expires (a day on NPMplus). In NPMplus, add this to the host's Advanced tab:

```nginx
add_header Alt-Svc 'clear' always;
```

Some proxies, NPMplus among them, still answer HTTP/3 on port 443 for every host while any one host has it on.

### TLS keys for the reverse proxy

This is optional hardening. Your proxy's certificate and key exchange are what protect the web login. After the December 2026 NSA advisory, prefer an RSA-3072 or P-384 certificate to P-256 (the default in Caddy and certbot), and offer hybrid key exchange:

- **Caddy:** `tls { key_type p384 }` in the site block (or `rsa4096`). Caddy built with Go 1.24 or later offers X25519MLKEM768 by default.
- **nginx:** `certbot --key-type ecdsa --elliptic-curve secp384r1` (or `--key-type rsa --rsa-key-size 3072`), and `ssl_ecdh_curve X25519MLKEM768:X25519;` with OpenSSL 3.5 or later (`X25519MLKEM768` alone refuses browsers without it).
- **Traefik:** `keyType: EC384` (or `RSA4096`) under the ACME resolver, and `curvePreferences: [X25519MLKEM768, X25519]` in the TLS options (Traefik 3.4 or later, built with Go 1.24).

## Hybrid-only key exchange

LogShed already prefers hybrid post-quantum key exchange, but falls back to classical key exchange, without telling you, when the other end lacks it. `TLS_HYBRID_ONLY=true` removes the fallback: a connection uses the hybrid or fails. This covers Docker hosts, AI providers, notification services, the update check, your identity provider and the syslog TLS listener.

What stops working while it is on:

- **The update check:** `ghcr.io` does not offer the hybrid (checked December 2026), so LogShed cannot see new versions.
- **Older Docker daemons:** Docker built with Go before 1.24 has no hybrid key exchange.
- **Some proxies:** an `HTTPS_PROXY` that terminates TLS, or anything that inspects it on the way, must offer the hybrid too.
- **Some syslog senders over TLS:** each sender needs OpenSSL 3.5 or later, or GnuTLS 3.8.9 or later. LogShed logs the address of each sender it refuses.
- **Single sign-on, if your provider lacks it:** the provider, or the proxy in front of it, must offer the hybrid. Password sign-in is not affected. If you have turned it off, turn password sign-in back on before you set `TLS_HYBRID_ONLY`, and leave it on until an SSO sign-in has worked, or you can lock yourself out.
- **Self-hosted AI and notification services over HTTPS:** Ollama, Gotify or a webhook must offer it too. Anthropic, OpenAI, Gemini, OpenRouter, Pushover, Discord, Telegram, ntfy.sh and Slack accepted it in December 2026.

Error messages for refused connections name the setting. It needs the image's own entrypoint: with a custom `entrypoint` in Compose it has no effect, and LogShed logs an error at startup. A custom `command` is fine.

## Single Sign-On (OIDC)

Sign in through an identity provider such as Authelia, Authentik, Pocket ID or Keycloak, as well as or instead of the admin password. [Set up single sign-on](../single-sign-on/setup.md) has the steps, and explains how to avoid locking yourself out.

Everything except `OIDC_CA_CERT_FILE` is also in **Settings > Security > Single Sign-On (OIDC)**. A variable that is set wins and locks its field there. SSO also needs LogShed's own address: `APP_URL`, under [Core Settings](core.md#core-settings).

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `OIDC_ISSUER_URL` | *(empty)* | Web UI or Compose | The provider's issuer URL, where `/.well-known/openid-configuration` is found. A missing or extra trailing slash is fine. | 2.0.0 |
| `OIDC_CLIENT_ID` | *(empty)* | Web UI or Compose | The client ID registered at the provider. | 2.0.0 |
| `OIDC_CLIENT_SECRET` | *(empty)* | Web UI or Compose | The client secret (stored encrypted when saved in the web interface). Leave it out for a public client, which signs in with PKCE alone. Set `OIDC_ISSUER_URL` with it: otherwise the secret goes to whichever issuer is saved in the web interface. | 2.0.0 |
| `OIDC_SCOPES` | `openid profile email` | Web UI or Compose | Scopes to request, separated by spaces or commas. Your value replaces the whole list, so to add groups write `openid profile email groups`. `openid` is always added; `profile` and `email` supply the name for the sign-in log. | 2.0.0 |
| `OIDC_PROVIDER_NAME` | `Single Sign-On` | Web UI or Compose | The name on the login page's **Sign in with ...** button. | 2.0.0 |
| `OIDC_ALLOWED_GROUPS` | *(empty)* | Web UI or Compose | Comma-separated groups allowed to sign in. Empty allows every user the provider signs in. | 2.0.0 |
| `OIDC_GROUPS_CLAIM` | `groups` | Web UI or Compose | The claim that lists the user's groups, used only when `OIDC_ALLOWED_GROUPS` is set. Read from the ID token, else from UserInfo. A dotted path such as `realm_access.roles` reads a nested claim. | 2.0.0 |
| `OIDC_DISABLE_PASSWORD_LOGIN` | `false` | Web UI or Compose | `true` removes the password form and refuses password sign-in while SSO is set up completely, even when the provider is down. It applies at once, so test SSO first. `false` brings the form back after a restart. See [Turning off the password form](../single-sign-on/setup.md#turning-off-the-password-form). | 2.0.0 |
| `OIDC_AUTO_REDIRECT` | `false` | Web UI or Compose | `true` sends a signed-out visitor straight to the provider. Open `/?local=1` to see the login page anyway. | 2.0.0 |
| `OIDC_CA_CERT_FILE` | *(empty)* | Docker Compose only | A PEM file, mounted into the container, with your own CA's certificate. It is trusted for calls to the identity provider only, in addition to the public CAs. See [A custom certificate authority](../single-sign-on/providers.md#a-custom-certificate-authority). | 2.0.0 |
