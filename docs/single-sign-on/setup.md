# Set up single sign-on

LogShed can sign you in through your identity provider instead of its own password. It works with Authelia, Authentik, Pocket ID, Keycloak, VoidAuth, Kanidm and any other OpenID Connect (OIDC) provider, from LogShed 2.0.0.

LogShed has one admin and no per-user roles. Everyone the provider lets in gets full admin access, so if other people have accounts at your provider, use **Allowed Groups** or a restriction at the provider to choose who gets in.

## Before you start

1. **Tell LogShed its own address.** Set `APP_URL`, or **Settings > Application > Public Instance URL**, to the address you open LogShed at, for example `https://logshed.example.com`. SSO stays off without it. It cannot have a path: `https://home.example.com/logshed` does not work.

   `APP_URL` wins over the saved setting. If you once saved a LAN address there (for alert links, say), change it when you move LogShed behind a reverse proxy, or the sign-in uses the old address.
2. **Use HTTPS** in front of LogShed when the provider is reached over the Internet or your browser is on another network. Plain `http://` works on a LAN.
3. **Behind a reverse proxy**, set `TRUSTED_PROXIES` to the proxy's address, such as `172.18.0.5` (see [Behind a reverse proxy](../configuration/security.md#behind-a-reverse-proxy)). Without it, LogShed sees every visitor as the proxy. They then share one single sign-on limit (20 starts and 20 returns from the provider a minute). Also, the session cookie from a password sign-in is not limited to HTTPS, unless you set `COOKIE_SECURE=true` or turn on **Force Secure Session Cookies**. With either, signing in at a plain `http://` address stops working.

## Register LogShed at your provider

Your provider's screens use these words:

- **Client** (or application): the entry for LogShed at the provider. It has a client ID, and usually a client secret, which works like a password.
- **Redirect URI** (or callback URL): the LogShed address the provider sends you back to.
- **Issuer URL**: the address where LogShed finds the provider's settings. For some providers it includes a path.
- **Scopes** and **claims**: what LogShed asks for, and what the provider answers, such as your groups.

Create an OpenID Connect client at the provider with this redirect URI, exactly:

```
{APP_URL}/api/auth/oidc/callback
```

For example `https://logshed.example.com/api/auth/oidc/callback`. The **Single Sign-On (OIDC)** card in **Settings > Security** shows yours, with a copy button.

If the provider asks, choose the authorization code flow (grant type `authorization_code`, response type `code`) with PKCE (`S256`). LogShed sends the client secret as `client_secret_basic`, or as `client_secret_post` if the provider supports only that. A public client without a secret works too.

[Single sign-on providers](providers.md) has examples for Authelia, Authentik, Pocket ID and Keycloak.

## Set it up in the web interface

1. Open **Settings > Security** and find the **Single Sign-On (OIDC)** card.
2. Tick **Enable Single Sign-On**.
3. Fill in **Issuer URL** and **Client ID**, and **Client Secret** unless it is a public client. **Provider Name** is the name on the sign-in button.
4. To let in only some users, fill in **Allowed Groups**, separated by commas. For Authelia and Pocket ID, also set **Scopes** to `openid profile email groups`. If your provider sends groups under another name, set **Groups Claim**.
5. Click **Test**. It checks that LogShed can reach the provider and read its signing keys. It cannot check the client ID or secret, because it does not sign in.
6. Click **Save**. The change applies at once, without a restart.
7. Open LogShed in a private window and click **Sign in with ...**. This is the real test, so keep your current session open until it works.

The status block at the top of the card says whether SSO is on, and if not, why.

Unticking **Enable Single Sign-On** keeps your settings, hides the provider button and turns password sign-in back on, even when **Disable password sign-in** is ticked.

A field with a **Locked by** badge is set by a variable on the container, which wins. Change it there and restart. The client secret is never shown: leave the mask to keep the saved one, or empty the field to remove it.

Changing **Issuer URL** clears the saved client secret, so that the old provider's secret is never sent to a new address. Enter the new provider's secret with it. An imported configuration file that changes the issuer does the same.

With variables, LogShed cannot do this for you:

- Set `OIDC_ISSUER_URL` together with `OIDC_CLIENT_SECRET`. Otherwise the secret goes to whichever issuer is saved.
- If you change provider by adding, changing or removing `OIDC_ISSUER_URL`, replace the saved secret too.

## Set it up in Docker Compose

Variables work instead of the card, or mixed with it. This example is for Authelia:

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
      - OIDC_ALLOWED_GROUPS=admins   # only this group gets in; leave out to allow everyone
```

Put `LOGSHED_OIDC_SECRET=...` in a `.env` file beside the Compose file, or write the secret here.

SSO turns on by itself once the issuer, client ID and `APP_URL` are set. The exception is if **Enable Single Sign-On** was saved as off in the card: no variable sets that switch, so turn it on there. [Single Sign-On (OIDC)](../configuration/security.md#single-sign-on-oidc) lists every variable.

On Unraid, add each variable to the container with **Add another Path, Port, Variable, Label or Device > Variable**.

If your provider's certificate comes from your own CA, you also need `OIDC_CA_CERT_FILE`: see [A custom certificate authority](providers.md#a-custom-certificate-authority).

## Signing in and out

- **Signing in** starts the same 7-day session as the password does. If you open LogShed at another address, such as its LAN IP, the button takes you to the App URL first.
- **Signing out** ends LogShed's sessions in every browser. It does not sign you out of the provider, so the next **Sign in with ...** may go straight through without a prompt.
- **Removing someone's access at the provider** blocks new sign-ins at once, but a LogShed session they already have lasts up to 7 days. To end it now, sign out of LogShed yourself, which ends every session.
- **Turning SSO on, or password sign-in off,** does not end sessions that are already running. Sign out once to end them.

## Turning off the password form

Do this only after an SSO sign-in has worked. While password sign-in is off, LogShed refuses the password even when the provider is down, so an outage at the provider keeps you out until you follow [Getting back in](#getting-back-in).

There are two ways, and they protect you differently:

- **Disable password sign-in in the card** waits until someone has signed in through the provider with the settings as saved. Until then the status block says **Pending** and the password still works. If you change the issuer, client ID, client secret, scopes, allowed groups, groups claim or Public Instance URL, the password works again until a sign-in succeeds with the new settings.
- **`OIDC_DISABLE_PASSWORD_LOGIN=true` on the container** applies at once, without that check. A mistyped issuer host, client ID or secret then locks you out until you change the variable.

Set to `true` or `false`, the variable wins over the card. Either way, if the settings are incomplete (no issuer, client ID or App URL, or an issuer that is not a URL), SSO stays off and the password keeps working.

### Skipping the login page

**Auto-redirect to provider**, or `OIDC_AUTO_REDIRECT=true`, sends signed-out visitors straight to the provider. Open `/?local=1` to see the login page anyway. It also stays on the login page after an error from the provider, after you sign out in that tab, and when it already redirected less than a minute ago, so it cannot loop.

## Getting back in

If the provider is down or its settings are wrong, and the password form is gone:

1. Set `OIDC_DISABLE_PASSWORD_LOGIN=false` on the container. This wins over the switch in the card. If you will sign in at a plain `http://` address, for example because your reverse proxy is down too, also set `COOKIE_SECURE=false`. Without it, the browser drops the session if you force secure cookies.
2. Recreate the container so it reads the variable: `docker compose up -d`, or **Apply** on Unraid.
3. Open LogShed with `/?local=1` at the end of its address, for example `https://logshed.example.com/?local=1`, and sign in with the admin password. Without it, auto-redirect may send you to the provider again.
4. Fix the provider settings and check that an SSO sign-in works. Then remove `OIDC_DISABLE_PASSWORD_LOGIN`, or set it back to `true`. If you set `COOKIE_SECURE=false`, put it back as it was, or remove it if it was not there before.

If you have forgotten the admin password, set a new one, with your container's name in place of `logshed`:

```bash
docker exec -it logshed python -m app.cli reset-admin
```

This changes the password and ends every session, but does not bring the password form back: you still need the steps above.

## Keep the admin password

Keep the password you set at first run somewhere safe, even if you never sign in with it. These still ask for it, whatever the SSO settings say:

- [Recovery mode](../configuration/upgrading.md#if-an-upgrade-stops-recovery-mode) and the [logs from before 1.4.0](../configuration/upgrading.md#logs-from-before-140) screen.
- [Exporting the configuration](../configuration/moving-servers.md) with its secrets. An export carries the card's settings too. If it turns password sign-in off, that waits for an SSO sign-in on the new server.
