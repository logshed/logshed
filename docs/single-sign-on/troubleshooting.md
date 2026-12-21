# Single sign-on troubleshooting

The login page shows a short message, and LogShed's log has the details (filter the Console by LogShed's own app, or `docker logs logshed`).

| Message | What to check |
|---|---|
| The sign-in took too long, or was started in another tab or at another address | Sign in within 10 minutes of clicking the button, in one tab. Behind a reverse proxy, make sure `APP_URL` is the address in your browser. |
| LogShed could not reach the identity provider | Can the container resolve and reach `OIDC_ISSUER_URL`? Your browser reaching it is not enough: see *The provider works in the browser but not from LogShed* below. A certificate error needs `OIDC_CA_CERT_FILE` (see [A custom certificate authority](providers.md#a-custom-certificate-authority)). |
| The identity provider's settings could not be used | The discovery document's `issuer` must match `OIDC_ISSUER_URL` (apart from a trailing slash), and its endpoints must be `http` or `https` URLs that are not link-local (`https` when the issuer is). |
| The identity provider's sign-in could not be verified | Check that the container's clock is right, that `OIDC_CLIENT_ID` matches the client, and that the provider signs ID tokens with RS256, PS256, ES256, EdDSA or a stronger variant (HS256 and unsigned tokens are refused). |
| The identity provider did not say which groups you are in | Add `groups` to `OIDC_SCOPES`, or set `OIDC_GROUPS_CLAIM` to the claim your provider uses. |
| Your account is not in a group allowed to use LogShed | Add the user to one of `OIDC_ALLOWED_GROUPS` at the provider. The log names the user and lists both the allowed groups and the groups the provider sent: they must match exactly (Pocket ID sends a group's **Name**, not its **Friendly Name**; Keycloak sends `/admins` unless **Full group path** is off). |
| Too many sign-in attempts from this address | More than 20 sign-in requests in a minute from one address; wait a minute. Behind a reverse proxy not listed in `TRUSTED_PROXIES`, every visitor counts as the proxy's address. |
| No **Sign in with** button | The log line `OIDC login is off: ...` at startup says what is missing; `OIDC login is on: ...` confirms the settings were read. |

**The provider refuses on its own page, and LogShed's log has nothing.** A restriction at the provider, such as Pocket ID's allowed user groups on the client, refuses before the user comes back to LogShed, so LogShed shows no message and logs nothing. `OIDC_ALLOWED_GROUPS` refuses on LogShed's login page and logs the groups the provider sent. Either works, and both together are fine.

**The sign-in goes to an old address.** Check `APP_URL` in Docker Compose (it wins over **Settings > Application > Public Instance URL**), or the value saved there when the variable is not set. The startup line `OIDC login is on: ...` shows the redirect URI in use.

**The provider works in the browser but not from LogShed.** LogShed calls `OIDC_ISSUER_URL` itself, from inside the container. If that name resolves to your public IP and your router does not loop traffic back in (no hairpin NAT), the call fails although your browser gets through. Point the name at the reverse proxy inside your network instead: a split-DNS entry on your local DNS server, `extra_hosts: ["auth.example.com:192.168.1.10"]` in LogShed's Compose service, or a network alias for the proxy on a Docker network the two share. Keep `OIDC_ISSUER_URL` the provider's public address: it must match the issuer the provider names.
