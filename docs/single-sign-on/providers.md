# Single sign-on providers

Only the Authelia example was tried end to end before release. The others follow each provider's documentation: if one differs from your version, the provider's own guide wins.

## Authelia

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

## Authentik

Create an **OAuth2/OpenID Provider** (client type **Confidential**, redirect URI `https://logshed.example.com/api/auth/oidc/callback`, strict) and an **Application** using it. The issuer is `https://authentik.example.com/application/o/<application slug>/`. Authentik's default `profile` scope puts the user's groups in the `groups` claim.

## Pocket ID

Add an **OIDC Client** with callback URL `https://logshed.example.com/api/auth/oidc/callback`. Pocket ID can make it a **Public Client**: LogShed then signs in with PKCE and no secret (leave `OIDC_CLIENT_SECRET` empty). The issuer is Pocket ID's address, such as `https://id.example.com`. For `OIDC_ALLOWED_GROUPS`, set `OIDC_SCOPES` (or **Scopes**) to `openid profile email groups`, and use the group's **Name**, not its **Friendly Name**: Pocket ID fills the Name in from the friendly name and may change it (a friendly name `logshed-admins` became the Name `logshed_admins`).

## Keycloak

In your realm, create a client (**OpenID Connect**, **Client authentication** on, **Standard flow** on, valid redirect URI `https://logshed.example.com/api/auth/oidc/callback`) and copy its secret from **Credentials**. The issuer is `https://keycloak.example.com/realms/<realm>`. To allow a realm role, set `OIDC_GROUPS_CLAIM=realm_access.roles`; Keycloak puts realm roles in the access token by default, so turn on **Add to ID token** (or **Add to userinfo**) for the **realm roles** mapper (**Client scopes > roles > Mappers**). Or add a **Group Membership** mapper with the claim name `groups`, **Full group path** off (otherwise the claim holds `/admins` rather than `admins`) and **Add to ID token** on, and use groups instead.

## A custom certificate authority

LogShed checks the provider's TLS certificate. For a provider whose certificate comes from your own CA (step-ca, Caddy's internal CA, OPNsense), mount the CA's certificate into the container and set `OIDC_CA_CERT_FILE` to it, for example `OIDC_CA_CERT_FILE=/certs/homelab-ca.pem`. LogShed trusts it for the calls to the provider, beside the public CAs. If the file is missing, OIDC stays off and the log says why.

Do not use `SSL_CERT_FILE` for this: it replaces the public CAs for every connection LogShed makes, so AI providers, notification services and the update check would fail unless the file also holds the public CAs.

With an `https` issuer, every endpoint in the provider's discovery document must be `https` too. An `http` one usually means the proxy in front of the provider does not pass on `X-Forwarded-Proto`; LogShed refuses it rather than send the client secret in clear text.

## Which addresses LogShed connects to

LogShed fetches the provider's discovery document, keys, token and UserInfo endpoints itself. Addresses on your LAN, in a Docker network and on the same machine are fine; cloud metadata and link-local addresses (`169.254.0.0/16`, `fe80::/10`) are refused, as for AI providers. A redirect from the provider to another site is not followed.

With [`TLS_HYBRID_ONLY`](../configuration/security.md#hybrid-only-key-exchange) on, the provider (or the proxy in front of it) must offer X25519MLKEM768, or sign-in fails with a message naming the setting.
