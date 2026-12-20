# Single Sign-On (OpenID Connect)

LogShed can sign you in through your identity provider (Authelia, Authentik, Pocket ID, Keycloak, VoidAuth, Kanidm or any other OpenID Connect provider), so its access is granted, revoked and protected with MFA or passkeys in one place (2.0.0 and later). Set it in **Settings > Security > Single Sign-On**, or with environment variables.

LogShed stays a single-admin app: anyone the provider signs in (and who is in one of `OIDC_ALLOWED_GROUPS`, when set) gets the admin session. There are no per-user roles.

- [Before you start](#before-you-start)
- [Settings > Security](#settings--security)
- [Variables](#variables)
- [Provider examples](#provider-examples)
- [Signing in and out](#signing-in-and-out)
- [Turning off the password form](#turning-off-the-password-form)
- [The admin password is still the way back in](#the-admin-password-is-still-the-way-back-in)
- [Troubleshooting](#troubleshooting)

## Before you start

1. **LogShed needs to know its own address.** Set `APP_URL` (or **Settings > Application > Public Instance URL**) to the address you open LogShed at, for example `https://logshed.example.com`. Without it OIDC stays off, and the log says why. It must be a root address (a domain, subdomain or `host:port`), not a sub-path such as `https://home.example.com/logshed`: LogShed cannot be served under one.

   `APP_URL` in Docker Compose wins over **Settings > Application > Public Instance URL**, which then shows it locked. Without the variable, the saved value applies: if you once saved a LAN address there (for alert links, say), change it when you move LogShed behind a reverse proxy, or the sign-in uses the old address.
2. **Register LogShed at the provider** as an OpenID Connect client with this redirect URI, exactly:

   ```
   {APP_URL}/api/auth/oidc/callback
   ```

   For example `https://logshed.example.com/api/auth/oidc/callback`. LogShed uses the authorization code flow with PKCE (`S256`), so allow `authorization_code`, response type `code`, and PKCE if the provider asks.
3. **Use HTTPS** in front of LogShed (a reverse proxy) when the provider is reached over the Internet or your browser is on another network. Plain `http://` works on a LAN.
4. **Behind a reverse proxy** (Nginx Proxy Manager, Traefik, Caddy, a Cloudflare Tunnel), set [`TRUSTED_PROXIES`](CONFIGURATION.md#security) (or **Settings > Security > Network & Reverse Proxy**) to the proxy's address, such as `TRUSTED_PROXIES=172.18.0.5`. LogShed then reads the visitor's address and `https` from the proxy's `X-Forwarded-For` and `X-Forwarded-Proto` headers. Without it, LogShed sees every visitor as the proxy: session cookies lack the `Secure` flag, and the limit of 20 sign-in requests a minute is shared by everyone. `COOKIE_SECURE=true` (or **Force Secure Session Cookies** in **Settings > Security > Network & Reverse Proxy**) fixes the cookies alone. LogShed warns at startup when the Public Instance URL is `https` and neither is set.

**Open LogShed at the App URL.** The sign-in keeps a short-lived cookie at the address you start from, and the provider sends you back to the App URL. If you start at another address (its LAN IP, or `http://` when the App URL is `https://`), LogShed first sends you to the App URL and starts the sign-in there. A proxy that drops a custom port from the `Host` header (Nginx Proxy Manager's default `$host`, with LogShed at `https://logshed.example.com:8443`) costs one extra redirect per sign-in, unless the proxy is in `TRUSTED_PROXIES` and sends `X-Forwarded-Host` with the port.

## Settings > Security

The **Single Sign-On** card holds the same settings as the variables below, and shows the redirect URI to register (with a copy button) and a status block for Single Sign-On, Password Sign-In and Auto-Redirect. Changes apply at once, without a restart.

- **Enable Single Sign-On** turns OIDC sign-in on or off without losing your saved settings. Turning it off keeps all saved provider fields intact, hides the provider button on the login page, and forces password sign-in back on (even when **Disable password sign-in** is checked). Re-enabling SSO with unchanged provider settings keeps the verified state.
- **Test** fetches the provider's discovery document and signing keys with the values in the card, saved or not, through the same address and certificate checks as a sign-in, and still works while Single Sign-On is toggled off. It does not sign in, so it cannot check the client ID or secret: use **Sign in with** in a private window for that.
- **A variable that is set wins over the card** and locks its field, which shows the variable's value and a **Locked by** badge. A value saved in the card stays underneath and applies again once you remove the variable and restart. A field no variable sets uses the value saved in the card, or LogShed's default (shown as placeholder text) when it is empty.
- **The client secret** is stored encrypted and shown masked. Leave the mask to keep it; empty the field to remove it. While `OIDC_CLIENT_SECRET` is set, the field is locked and shows only **Set by OIDC_CLIENT_SECRET**: the variable's secret is never shown.
- **Disable password sign-in** in the card waits for proof that the settings work: password sign-in stays on until someone signs in with the provider using the settings as saved, and goes back on whenever you change the issuer, client ID or secret, scopes, allowed groups, groups claim or Public Instance URL, until a sign-in works with the new ones. The card's status block says which state it is in.
- **The two switches follow the same rule.** `OIDC_DISABLE_PASSWORD_LOGIN` and `OIDC_AUTO_REDIRECT`, set to `true` or `false`, win over the card, which shows the switch locked. `OIDC_DISABLE_PASSWORD_LOGIN=true` applies at once; only the card's own switch waits for a sign-in that works.
- A [configuration export](CONFIGURATION.md#moving-the-configuration-to-another-server) carries the card's settings, and the client secret when you export with secrets. A password switch imported this way waits for a sign-in on the new server.
- `OIDC_CA_CERT_FILE` has no field: the certificate is a file in the container.

## Variables

| Variable | Default | Description |
|---|---|---|
| `OIDC_ISSUER_URL` | *(empty)* | The provider's issuer, where `/.well-known/openid-configuration` is found. A trailing slash difference is tolerated (Authentik's issuers end in one). |
| `OIDC_CLIENT_ID` | *(empty)* | The client ID from the provider. With `OIDC_ISSUER_URL` and an App URL, this turns OIDC on. |
| `OIDC_CLIENT_SECRET` | *(empty)* | The client secret. Leave it out for a public client: LogShed then signs in with PKCE alone. With a secret, LogShed sends it by HTTP Basic (`client_secret_basic`) unless the provider supports only `client_secret_post`. |
| `OIDC_SCOPES` | `openid profile email` | Full list of scopes to ask for, separated by spaces or commas. `openid` is required by OIDC and always added; `profile` and `email` supply the username and email for LogShed's sign-in log. Setting `OIDC_SCOPES` or **Scopes** replaces the default list, so use `openid profile email groups` when adding `groups` for `OIDC_ALLOWED_GROUPS` (Authelia, Pocket ID). |
| `OIDC_PROVIDER_NAME` | `Single Sign-On` | The provider's name on the login button: **Sign in with Authelia**. |
| `OIDC_ALLOWED_GROUPS` | *(empty)* | Comma-separated groups allowed to sign in. Empty allows every user the provider signs in. A restriction set at the provider instead (such as Pocket ID's allowed user groups) refuses on the provider's own page: see [Troubleshooting](#troubleshooting). |
| `OIDC_GROUPS_CLAIM` | `groups` | Only used when **Allowed Groups** (`OIDC_ALLOWED_GROUPS`) is set. Leaving it blank uses `groups` (which works out of the box for Pocket ID, Authelia and Authentik). Read from the ID token first and from the provider's UserInfo endpoint when the ID token lacks it. A dotted path reads a nested claim, such as Keycloak's `realm_access.roles`. |
| `OIDC_DISABLE_PASSWORD_LOGIN` | `false` | `true` removes the password form from the login page and refuses password sign-in, while OIDC is set up completely. Set either way, it wins over the card's switch. See [Turning off the password form](#turning-off-the-password-form). |
| `OIDC_AUTO_REDIRECT` | `false` | `true` sends a signed-out visitor straight to the provider instead of showing the login page. Open `/?local=1` to see the login page anyway. Set either way, it wins over the card's switch. |
| `OIDC_CA_CERT_FILE` | *(empty)* | Your own CA's certificate (PEM), for a provider whose certificate it signed. See [A custom certificate authority](#a-custom-certificate-authority). |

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

## Provider examples

Only the Authelia example was tried end to end before release. The others follow each provider's documentation: if one differs from your version, the provider's own guide wins.

### Authelia

In Authelia's configuration (4.38 or later):

```yaml
identity_providers:
  oidc:
    clients:
      - client_id: 'logshed'
        client_name: 'LogShed'
        client_secret: '$pbkdf2-sha512$310000$...'  # the digest of the secret LogShed gets
        public: false
        authorization_policy: 'two_factor'
        require_pkce: true
        pkce_challenge_method: 'S256'
        redirect_uris:
          - 'https://logshed.example.com/api/auth/oidc/callback'
        scopes: ['openid', 'profile', 'email', 'groups']
        response_types: ['code']
        grant_types: ['authorization_code']
        token_endpoint_auth_method: 'client_secret_basic'
```

Make the digest with `authelia crypto hash generate pbkdf2 --variant sha512` and give LogShed the plain secret. Set `OIDC_SCOPES` (or **Scopes**) to `openid profile email groups` when you use `OIDC_ALLOWED_GROUPS`: Authelia returns groups from its UserInfo endpoint, which LogShed reads when the ID token has none. For a public client, set `public: true` and `token_endpoint_auth_method: 'none'`, leave out `client_secret`, and leave `OIDC_CLIENT_SECRET` empty.

### Authentik

Create an **OAuth2/OpenID Provider** (client type **Confidential**, redirect URI `https://logshed.example.com/api/auth/oidc/callback`, strict) and an **Application** using it. The issuer is `https://authentik.example.com/application/o/<application slug>/`. Authentik's default `profile` scope puts the user's groups in the `groups` claim.

### Pocket ID

Add an **OIDC Client** with callback URL `https://logshed.example.com/api/auth/oidc/callback`. Pocket ID can make it a **Public Client**: LogShed then signs in with PKCE and no secret (leave `OIDC_CLIENT_SECRET` empty). The issuer is Pocket ID's address, such as `https://id.example.com`. For `OIDC_ALLOWED_GROUPS`, set `OIDC_SCOPES` (or **Scopes**) to `openid profile email groups`, and use the group's **Name**, not its **Friendly Name**: Pocket ID fills the Name in from the friendly name and may change it (a friendly name `logshed-admins` became the Name `logshed_admins`).

### Keycloak

In your realm, create a client (**OpenID Connect**, **Client authentication** on, **Standard flow** on, valid redirect URI `https://logshed.example.com/api/auth/oidc/callback`) and copy its secret from **Credentials**. The issuer is `https://keycloak.example.com/realms/<realm>`. To allow a realm role, set `OIDC_GROUPS_CLAIM=realm_access.roles`; Keycloak puts realm roles in the access token by default, so turn on **Add to ID token** (or **Add to userinfo**) for the **realm roles** mapper (**Client scopes > roles > Mappers**). Or add a **Group Membership** mapper with the claim name `groups`, **Full group path** off (otherwise the claim holds `/admins` rather than `admins`) and **Add to ID token** on, and use groups instead.

### A custom certificate authority

LogShed checks the provider's TLS certificate. For a provider whose certificate comes from your own CA (step-ca, Caddy's internal CA, OPNsense), mount the CA's certificate into the container and set `OIDC_CA_CERT_FILE` to it, for example `OIDC_CA_CERT_FILE=/certs/homelab-ca.pem`. LogShed trusts it for the calls to the provider, beside the public CAs. If the file is missing, OIDC stays off and the log says why.

Do not use `SSL_CERT_FILE` for this: it replaces the public CAs for every connection LogShed makes, so AI providers, notification services and the update check would fail unless the file also holds the public CAs.

With an `https` issuer, every endpoint in the provider's discovery document must be `https` too. An `http` one usually means the proxy in front of the provider does not pass on `X-Forwarded-Proto`; LogShed refuses it rather than send the client secret in clear text.

### Which addresses LogShed connects to

LogShed fetches the provider's discovery document, keys, token and UserInfo endpoints itself. Addresses on your LAN, in a Docker network and on the same machine are fine; cloud metadata and link-local addresses (`169.254.0.0/16`, `fe80::/10`) are refused, as for AI providers. A redirect from the provider to another site is not followed.

With [`TLS_HYBRID_ONLY`](CONFIGURATION.md#hybrid-only-key-exchange) on, the provider (or the proxy in front of it) must offer X25519MLKEM768, or sign-in fails with a message naming the setting.

## Signing in and out

- **Sign in:** the login page shows **Sign in with <provider name>** above the password form. After the provider signs you in, LogShed starts the same 7-day session as a password sign-in, and writes `OIDC sign-in: <username> (sub <id>)` to its log.
- **Sign out** ends LogShed's sessions in every browser, as it always has. It does not sign you out of the provider, so the next **Sign in with** may go straight through without a prompt.
- **Revoking access at the provider** blocks new sign-ins at once, but a LogShed session already running lasts until its 7 days end or someone signs out of LogShed. To end every session at once, sign out of LogShed or run `reset-admin` ([Recovery mode](CONFIGURATION.md#recovery-mode)).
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

## Troubleshooting

The login page shows a short message, and LogShed's log has the details (filter the Console by LogShed's own app, or `docker logs logshed`).

| Message | What to check |
|---|---|
| The sign-in took too long, or was started in another tab or at another address | Sign in within 10 minutes of clicking the button, in one tab. Behind a reverse proxy, make sure `APP_URL` is the address in your browser. |
| LogShed could not reach the identity provider | Can the container resolve and reach `OIDC_ISSUER_URL`? Your browser reaching it is not enough: see *The provider works in the browser but not from LogShed* below. A certificate error needs `OIDC_CA_CERT_FILE` (above). |
| The identity provider's settings could not be used | The discovery document's `issuer` must match `OIDC_ISSUER_URL` (apart from a trailing slash), and its endpoints must be `http` or `https` URLs that are not link-local (`https` when the issuer is). |
| The identity provider's sign-in could not be verified | Check that the container's clock is right, that `OIDC_CLIENT_ID` matches the client, and that the provider signs ID tokens with RS256, PS256, ES256, EdDSA or a stronger variant (HS256 and unsigned tokens are refused). |
| The identity provider did not say which groups you are in | Add `groups` to `OIDC_SCOPES`, or set `OIDC_GROUPS_CLAIM` to the claim your provider uses. |
| Your account is not in a group allowed to use LogShed | Add the user to one of `OIDC_ALLOWED_GROUPS` at the provider. The log names the user and lists both the allowed groups and the groups the provider sent: they must match exactly (Pocket ID sends a group's **Name**, not its **Friendly Name**; Keycloak sends `/admins` unless **Full group path** is off). |
| Too many sign-in attempts from this address | More than 20 sign-in requests in a minute from one address; wait a minute. Behind a reverse proxy not listed in `TRUSTED_PROXIES`, every visitor counts as the proxy's address. |
| No **Sign in with** button | The log line `OIDC login is off: ...` at startup says what is missing; `OIDC login is on: ...` confirms the settings were read. |

**The provider refuses on its own page, and LogShed's log has nothing.** A restriction at the provider, such as Pocket ID's allowed user groups on the client, refuses before the user comes back to LogShed, so LogShed shows no message and logs nothing. `OIDC_ALLOWED_GROUPS` refuses on LogShed's login page and logs the groups the provider sent. Either works, and both together are fine.

**The sign-in goes to an old address.** Check `APP_URL` in Docker Compose (it wins over **Settings > Application > Public Instance URL**), or the value saved there when the variable is not set. The startup line `OIDC login is on: ...` shows the redirect URI in use.

**The provider works in the browser but not from LogShed.** LogShed calls `OIDC_ISSUER_URL` itself, from inside the container. If that name resolves to your public IP and your router does not loop traffic back in (no hairpin NAT), the call fails although your browser gets through. Point the name at the reverse proxy inside your network instead: a split-DNS entry on your local DNS server, `extra_hosts: ["auth.example.com:192.168.1.10"]` in LogShed's Compose service, or a network alias for the proxy on a Docker network the two share. Keep `OIDC_ISSUER_URL` the provider's public address: it must match the issuer the provider names.
