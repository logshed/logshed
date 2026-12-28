# Single sign-on troubleshooting

The login page shows a short message. LogShed's log has the details: run `docker logs logshed`, with your container's name.

If you are locked out, see [Getting back in](setup.md#getting-back-in).

## Messages on the login page

| Message | What to check |
|---|---|
| The sign-in took too long, or was started in another tab or at another address | Sign in within 10 minutes of selecting the button, in one tab. Behind a reverse proxy, make sure `APP_URL` is the address in your browser. |
| LogShed could not reach the identity provider | The container itself must resolve and reach `OIDC_ISSUER_URL`: see [The provider works in the browser but not from LogShed](#the-provider-works-in-the-browser-but-not-from-logshed). A certificate error in the log means you need [`OIDC_CA_CERT_FILE`](providers.md#a-custom-certificate-authority). If the message names `TLS_HYBRID_ONLY`, see [Hybrid-only key exchange](../configuration/security.md#hybrid-only-key-exchange). |
| The identity provider did not sign you in | The provider sent you back with an error. LogShed's log has its reason. |
| The identity provider sent an answer LogShed could not use | If it appears as soon as you select the button, `OIDC_ISSUER_URL` is probably wrong, for example a mistyped realm or application slug. If it appears after you signed in at the provider, it is often a wrong client secret or client type. The log shows what the provider answered. |
| The identity provider's settings could not be used | The `issuer` in the provider's discovery document must match `OIDC_ISSUER_URL` (apart from a trailing slash). With an `https` issuer, its endpoints must be `https` too: see [The provider's addresses](providers.md#which-addresses-logshed-connects-to). The log says which check failed. If it says the client secret cannot be decrypted, enter the secret again. |
| The identity provider's sign-in could not be verified | Check that the container's clock is right, that `OIDC_CLIENT_ID` matches the client, and that the provider signs ID tokens with RS256, PS256, ES256, EdDSA or a stronger variant. HS256 and unsigned tokens are refused. |
| The identity provider did not say which groups you are in | Add `groups` to `OIDC_SCOPES`, or set `OIDC_GROUPS_CLAIM` to the claim your provider uses. |
| Your account is not in a group allowed to use LogShed | Add the user to one of `OIDC_ALLOWED_GROUPS` at the provider. The names must match exactly, and the log lists both the allowed groups and the ones the provider sent. Pocket ID sends a group's **Name**, not its **Friendly Name**; Keycloak sends `/admins` unless **Full group path** is off. |
| Too many sign-in attempts from this address | More than 20 sign-ins started, or 20 returns from the provider, in a minute from one address. Wait a minute. Behind a reverse proxy not listed in `TRUSTED_PROXIES`, every visitor counts as the proxy's address. |

An error from the provider, and a sign-in that took too long or started elsewhere, are logged at most once a minute, with a count of those left out. Wait a minute between tries when you read the log for one of these.

## There is no "Sign in with" button

Look in `docker logs` for `OIDC login is off: ...`, which says what is missing. `OIDC login is on: ...` at startup confirms that the settings were read. If neither line is there, **Enable Single Sign-On** is off in **Settings > Security**, or neither the issuer nor the client ID is set.

The button is also missing in recovery mode, which takes only the admin password.

## The provider refuses on its own page, and LogShed's log has nothing

If the provider complains about the client or the redirect URI, compare `OIDC_CLIENT_ID` and the redirect URI registered there with the one on the **Single Sign-On (OIDC)** card. The redirect URI must match exactly, including `https` and any port.

A restriction at the provider, such as Pocket ID's allowed user groups on the client, stops the user before they come back to LogShed. Change it at the provider. `OIDC_ALLOWED_GROUPS` works differently: it refuses on LogShed's login page and logs the groups the provider sent. You can use either, or both.

## The sign-in goes to an old address

Check `APP_URL` in Docker Compose. If it is not set, check **Settings > Application > Public Instance URL**. The startup line `OIDC login is on: ...` in `docker logs` shows the redirect URI in use.

## The provider works in the browser but not from LogShed

LogShed calls `OIDC_ISSUER_URL` itself, from inside the container. If that name resolves to your public IP and your router does not loop traffic back in (no hairpin NAT), the call fails although your browser gets through.

Point the name at the reverse proxy inside your network instead, in one of these ways:

- a split-DNS entry on your local DNS server
- `extra_hosts: ["auth.example.com:192.168.1.10"]` in LogShed's Compose service
- a network alias for the proxy, on a Docker network the two share

Keep `OIDC_ISSUER_URL` as the provider's public address: it must match the issuer the provider names.
