# Set up single sign-on

LogShed can sign you in through your identity provider (Authelia, Authentik, Pocket ID, Keycloak, VoidAuth, Kanidm or any other OpenID Connect provider), so its access is granted, revoked and protected with MFA or passkeys in one place (2.0.0 and later). Set it in **Settings > Security > Single Sign-On**, or with environment variables.

LogShed stays a single-admin app: anyone the provider signs in (and who is in one of `OIDC_ALLOWED_GROUPS`, when set) gets the admin session. There are no per-user roles.

## Before you start

1. **LogShed needs to know its own address.** Set `APP_URL` (or **Settings > Application > Public Instance URL**) to the address you open LogShed at, for example `https://logshed.example.com`. Without it OIDC stays off, and the log says why. It must be a root address (a domain, subdomain or `host:port`), not a sub-path such as `https://home.example.com/logshed`: LogShed cannot be served under one.

   `APP_URL` in Docker Compose wins over **Settings > Application > Public Instance URL**, which then shows it locked. Without the variable, the saved value applies: if you once saved a LAN address there (for alert links, say), change it when you move LogShed behind a reverse proxy, or the sign-in uses the old address.
2. **Register LogShed at the provider** as an OpenID Connect client with this redirect URI, exactly:

   ```
   {APP_URL}/api/auth/oidc/callback
   ```

   For example `https://logshed.example.com/api/auth/oidc/callback`. LogShed uses the authorization code flow with PKCE (`S256`), so allow `authorization_code`, response type `code`, and PKCE if the provider asks.
3. **Use HTTPS** in front of LogShed (a reverse proxy) when the provider is reached over the Internet or your browser is on another network. Plain `http://` works on a LAN.
4. **Behind a reverse proxy** (Nginx Proxy Manager, Traefik, Caddy, a Cloudflare Tunnel), set [`TRUSTED_PROXIES`](../configuration/security.md#security) (or **Settings > Security > Network & Reverse Proxy**) to the proxy's address, such as `TRUSTED_PROXIES=172.18.0.5`. LogShed then reads the visitor's address and `https` from the proxy's `X-Forwarded-For` and `X-Forwarded-Proto` headers. Without it, LogShed sees every visitor as the proxy: session cookies lack the `Secure` flag, and the limit of 20 sign-in requests a minute is shared by everyone. `COOKIE_SECURE=true` (or **Force Secure Session Cookies** in **Settings > Security > Network & Reverse Proxy**) fixes the cookies alone. LogShed warns at startup when the Public Instance URL is `https` and neither is set.

**Open LogShed at the App URL.** The sign-in keeps a short-lived cookie at the address you start from, and the provider sends you back to the App URL. If you start at another address (its LAN IP, or `http://` when the App URL is `https://`), LogShed first sends you to the App URL and starts the sign-in there. A proxy that drops a custom port from the `Host` header (Nginx Proxy Manager's default `$host`, with LogShed at `https://logshed.example.com:8443`) costs one extra redirect per sign-in, unless the proxy is in `TRUSTED_PROXIES` and sends `X-Forwarded-Host` with the port.

## Settings > Security

The **Single Sign-On** card holds the same settings as the variables below, and shows the redirect URI to register (with a copy button) and a status block for Single Sign-On, Password Sign-In and Auto-Redirect. Changes apply at once, without a restart.

- **Enable Single Sign-On** turns OIDC sign-in on or off without losing your saved settings. Turning it off keeps all saved provider fields intact, hides the provider button on the login page, and forces password sign-in back on (even when **Disable password sign-in** is checked). Re-enabling SSO with unchanged provider settings keeps the verified state.
- **Test** fetches the provider's discovery document and signing keys with the values in the card, saved or not, through the same address and certificate checks as a sign-in, and still works while Single Sign-On is toggled off. It does not sign in, so it cannot check the client ID or secret: use **Sign in with** in a private window for that.
- **A variable that is set wins over the card** and locks its field, which shows the variable's value and a **Locked by** badge. A value saved in the card stays underneath and applies again once you remove the variable and restart. A field no variable sets uses the value saved in the card, or LogShed's default (shown as placeholder text) when it is empty.
- **The client secret** is stored encrypted and shown masked. Leave the mask to keep it; empty the field to remove it. While `OIDC_CLIENT_SECRET` is set, the field is locked and shows only **Set by OIDC_CLIENT_SECRET**: the variable's secret is never shown.
- **Disable password sign-in** in the card waits for proof that the settings work: password sign-in stays on until someone signs in with the provider using the settings as saved, and goes back on whenever you change the issuer, client ID or secret, scopes, allowed groups, groups claim or Public Instance URL, until a sign-in works with the new ones. The card's status block says which state it is in.
- **The two switches follow the same rule.** `OIDC_DISABLE_PASSWORD_LOGIN` and `OIDC_AUTO_REDIRECT`, set to `true` or `false`, win over the card, which shows the switch locked. `OIDC_DISABLE_PASSWORD_LOGIN=true` applies at once; only the card's own switch waits for a sign-in that works.
- A [configuration export](../configuration/moving-servers.md) carries the card's settings, and the client secret when you export with secrets. A password switch imported this way waits for a sign-in on the new server.
- `OIDC_CA_CERT_FILE` has no field: the certificate is a file in the container.

## Variables

| Variable | Default | Description |
|---|---|---|
| `OIDC_ISSUER_URL` | *(empty)* | The provider's issuer, where `/.well-known/openid-configuration` is found. A trailing slash difference is tolerated (Authentik's issuers end in one). |
| `OIDC_CLIENT_ID` | *(empty)* | The client ID from the provider. With `OIDC_ISSUER_URL` and an App URL, this turns OIDC on. |
| `OIDC_CLIENT_SECRET` | *(empty)* | The client secret. Leave it out for a public client: LogShed then signs in with PKCE alone. With a secret, LogShed sends it by HTTP Basic (`client_secret_basic`) unless the provider supports only `client_secret_post`. |
| `OIDC_SCOPES` | `openid profile email` | Full list of scopes to ask for, separated by spaces or commas. `openid` is required by OIDC and always added; `profile` and `email` supply the username and email for LogShed's sign-in log. Setting `OIDC_SCOPES` or **Scopes** replaces the default list, so use `openid profile email groups` when adding `groups` for `OIDC_ALLOWED_GROUPS` (Authelia, Pocket ID). |
| `OIDC_PROVIDER_NAME` | `Single Sign-On` | The provider's name on the login button: **Sign in with Authelia**. |
| `OIDC_ALLOWED_GROUPS` | *(empty)* | Comma-separated groups allowed to sign in. Empty allows every user the provider signs in. A restriction set at the provider instead (such as Pocket ID's allowed user groups) refuses on the provider's own page: see [Troubleshooting](troubleshooting.md). |
| `OIDC_GROUPS_CLAIM` | `groups` | Only used when **Allowed Groups** (`OIDC_ALLOWED_GROUPS`) is set. Leaving it blank uses `groups` (which works out of the box for Pocket ID, Authelia and Authentik). Read from the ID token first and from the provider's UserInfo endpoint when the ID token lacks it. A dotted path reads a nested claim, such as Keycloak's `realm_access.roles`. |
| `OIDC_DISABLE_PASSWORD_LOGIN` | `false` | `true` removes the password form from the login page and refuses password sign-in, while OIDC is set up completely. Set either way, it wins over the card's switch. See [Turning off the password form](#turning-off-the-password-form). |
| `OIDC_AUTO_REDIRECT` | `false` | `true` sends a signed-out visitor straight to the provider instead of showing the login page. Open `/?local=1` to see the login page anyway. Set either way, it wins over the card's switch. |
| `OIDC_CA_CERT_FILE` | *(empty)* | Your own CA's certificate (PEM), for a provider whose certificate it signed. See [A custom certificate authority](providers.md#a-custom-certificate-authority). |

A Docker Compose example (Authelia):

```yaml
services:
  logshed:
    environment:
      - APP_URL=https://logshed.example.com
      - TRUSTED_PROXIES=172.18.0.5   # your reverse proxy's address
      - OIDC_ISSUER_URL=https://auth.example.com
      - OIDC_CLIENT_ID=logshed
      - OIDC_CLIENT_SECRET=${LOGSHED_OIDC_SECRET}
      - OIDC_SCOPES=openid profile email groups
      - OIDC_PROVIDER_NAME=Authelia
      - OIDC_ALLOWED_GROUPS=admins
```

On Unraid, add each variable to the container with **Add another Path, Port, Variable, Label or Device > Variable**.

## Signing in and out

- **Sign in:** the login page shows **Sign in with \<provider name>** above the password form. After the provider signs you in, LogShed starts the same 7-day session as a password sign-in, and writes `OIDC sign-in: <username> (sub <id>)` to its log.
- **Sign out** ends LogShed's sessions in every browser, as it always has. It does not sign you out of the provider, so the next **Sign in with** may go straight through without a prompt.
- **Revoking access at the provider** blocks new sign-ins at once, but a LogShed session already running lasts until its 7 days end or someone signs out of LogShed. To end every session at once, sign out of LogShed or run `reset-admin` ([Recovery mode](../configuration/upgrading.md#recovery-mode)).
- **Turning on OIDC or turning off password sign-in** does not end sessions already running, password ones included. Sign out of LogShed once to end them in every browser.

## Turning off the password form

With password sign-in turned off and OIDC set up completely, the login page shows only the provider's button, and LogShed refuses password sign-in (`403`), also while the provider is down: an outage never opens the password form.

If the OIDC settings are incomplete (no issuer, no client ID, no App URL, an issuer that is not a URL), OIDC stays off and **password sign-in stays on**. LogShed logs why OIDC is off. With `OIDC_DISABLE_PASSWORD_LOGIN=true`, a setting that is complete but wrong (a mistyped issuer host, client ID or secret) does lock password sign-in out until you change the variable, so try **Sign in with** with the password form still on before you set it. The card's switch cannot do this: it waits for a sign-in that works (see [Settings > Security](#settings--security)).

`OIDC_AUTO_REDIRECT=true` goes one step further: opening LogShed while signed out goes straight to the provider. It stops on the login page when the provider sends back an error (so it cannot loop), after you sign out (in that browser tab, until you sign in again), and when you open `/?local=1`. It also redirects at most once a minute, so a sign-in that comes back without a session (a browser refusing LogShed's cookie) shows the login page instead of looping.

## The admin password is still the way back in

Keep the admin password set at first run somewhere safe: these still use it, whatever the OIDC settings say:

- **Recovery mode** and the **logs from before 1.4.0** screen sign in with the admin password only.
- **Exporting the configuration with its secrets** asks for the admin password.
- **`reset-admin`** sets a new admin password from the container's shell.
- To get back in when the provider is broken, set `OIDC_DISABLE_PASSWORD_LOGIN=false` on the container and restart it: this wins over the switch in **Settings > Security**. Without that switch, removing a `true` from the container is enough.
