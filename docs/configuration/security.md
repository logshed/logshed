# Security and sign-in settings

The variables for encryption, cookies, reverse proxies, outgoing connections and single sign-on. If LogShed runs [behind a reverse proxy](reverse-proxy.md), set `TRUSTED_PROXIES`. Most other installs can leave everything here at its default.

## Security

`TRUSTED_PROXIES`, `TRUST_DOCKER_PROXIES` and `COOKIE_SECURE` are also in **Settings > Security > Network & Reverse Proxy**. `ALLOW_PRIVATE_NOTIFICATION_TARGETS` is **Allow Local / LAN Webhook Targets** in **Settings > Advanced**.

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `LOGSHED_SECRET_KEY` | *(auto-generated)* | Docker Compose only | Master key that protects session cookies and the secrets stored in the database. Unset or blank, LogShed generates one in `/data/.secret_key`. Changing it later makes the stored secrets unreadable. See [Setting your own secret key](#setting-your-own-secret-key). | 1.0.0 |
| `COOKIE_SECURE` | *(empty)* | Web interface or Compose | Whether browsers may send the session cookie over HTTPS only (its `Secure` flag). `true`: always, so signing in at a plain `http://` address stops working. `false`: never, except after a single sign-on with an `https` App URL. Empty: the **Force Secure Session Cookies** switch decides. See [Session cookies](reverse-proxy.md#session-cookies). | 1.1.0 |
| `TRUSTED_PROXIES` | *(empty)* | Web interface or Compose | Comma-separated IP addresses of your reverse proxies, for example `172.18.0.5`, or ranges (CIDR blocks such as `172.18.0.0/24`). LogShed believes the `X-Forwarded-For` and `X-Forwarded-Proto` headers only from these. See [Behind a reverse proxy](reverse-proxy.md). | 1.1.0 |
| `TRUST_DOCKER_PROXIES` | `false` | Web interface or Compose | `true` trusts every address in `172.16.0.0/12`, a range Docker uses for its networks, as a proxy. Not used while `TRUSTED_PROXIES` is set. Use `TRUSTED_PROXIES` instead if you can: with this on, some visitors can fake their address and avoid the login limit (those who arrive through Docker's own port forwarding or hairpin NAT). LogShed logs a warning at startup while it is in effect. | 1.1.0 |
| `TLS_HYBRID_ONLY` | `false` | Docker Compose only | Advanced. `true` makes every TLS connection LogShed makes or accepts use hybrid post-quantum key exchange (X25519MLKEM768, which needs TLS 1.3), or fail. Read [Hybrid-only key exchange](#hybrid-only-key-exchange) first: several things stop working. | 2.0.0 |
| `ALLOW_PRIVATE_NOTIFICATION_TARGETS` | `true` | Web interface or Compose | `false` stops notifications and webhooks from going to private (LAN) addresses, including names that resolve to them. See [Where notifications may go](#where-notifications-may-go). | 1.1.0 |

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

LogShed checks the address when you save or test a notification target, and again before each send. It does not follow HTTP redirects unless the target's URL adds `redirect=yes`.

If `HTTP_PROXY`, `HTTPS_PROXY` or `ALL_PROXY` is set (in any letter case), notifications go through that proxy. The proxy itself may be on a loopback or private address.

## Behind a reverse proxy

Set `TRUSTED_PROXIES` to your proxy's address, or LogShed takes every visitor for the proxy. [Behind a reverse proxy](reverse-proxy.md) says how to find the address and check it. List only the proxy itself, not a network range or a Docker gateway, or visitors may be able to fake their address. It also covers session cookies, a Console that keeps reconnecting, an iPhone that hangs, and TLS keys for the proxy.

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

## Single sign-on (OIDC)

Sign in through an identity provider such as Authelia, Authentik, Pocket ID or Keycloak, as well as or instead of the admin password. [Set up single sign-on](../single-sign-on/setup.md) has the steps, and explains how to avoid locking yourself out.

Everything except `OIDC_CA_CERT_FILE` is also in **Settings > Security > Single Sign-On (OIDC)**. A variable that is set wins and locks its field there. SSO also needs LogShed's own address: `APP_URL`, under [Core Settings](core.md#core-settings).

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `OIDC_ISSUER_URL` | *(empty)* | Web interface or Compose | The provider's issuer URL, where `/.well-known/openid-configuration` is found. A missing or extra trailing slash is fine. | 2.0.0 |
| `OIDC_CLIENT_ID` | *(empty)* | Web interface or Compose | The client ID registered at the provider. | 2.0.0 |
| `OIDC_CLIENT_SECRET` | *(empty)* | Web interface or Compose | The client secret (stored encrypted when saved in the web interface). Leave it out for a public client, which signs in with PKCE alone. Set `OIDC_ISSUER_URL` with it: otherwise the secret goes to whichever issuer is saved in the web interface. | 2.0.0 |
| `OIDC_SCOPES` | `openid profile email` | Web interface or Compose | Scopes to request, separated by spaces or commas. Your value replaces the whole list, so to add groups write `openid profile email groups`. `openid` is always added; `profile` and `email` supply the name for the sign-in log. | 2.0.0 |
| `OIDC_PROVIDER_NAME` | `Single Sign-On` | Web interface or Compose | The name on the login page's **Sign in with ...** button. | 2.0.0 |
| `OIDC_ALLOWED_GROUPS` | *(empty)* | Web interface or Compose | Comma-separated groups allowed to sign in. Empty allows every user the provider signs in. | 2.0.0 |
| `OIDC_GROUPS_CLAIM` | `groups` | Web interface or Compose | The claim that lists the user's groups, used only when `OIDC_ALLOWED_GROUPS` is set. Read from the ID token, else from UserInfo. A dotted path such as `realm_access.roles` reads a nested claim. | 2.0.0 |
| `OIDC_DISABLE_PASSWORD_LOGIN` | `false` | Web interface or Compose | `true` removes the password form and refuses password sign-in while SSO is set up completely, even when the provider is down. It applies at once, so test SSO first. `false` brings the form back after a restart. See [Turning off the password form](../single-sign-on/setup.md#turning-off-the-password-form). | 2.0.0 |
| `OIDC_AUTO_REDIRECT` | `false` | Web interface or Compose | `true` sends a signed-out visitor straight to the provider. Open `/?local=1` to see the login page anyway. | 2.0.0 |
| `OIDC_CA_CERT_FILE` | *(empty)* | Docker Compose only | A PEM file, mounted into the container, with your own CA's certificate. It is trusted for calls to the identity provider only, in addition to the public CAs. See [A custom certificate authority](../single-sign-on/providers.md#a-custom-certificate-authority). | 2.0.0 |
