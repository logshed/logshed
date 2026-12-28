# Single sign-on providers

Register LogShed at your identity provider with one of these examples, then enter the issuer, client ID and secret as [Set up single sign-on](setup.md) describes. Replace `https://logshed.example.com` with your own LogShed address.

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

To make the client secret, run `authelia crypto hash generate pbkdf2 --variant sha512 --random`. It prints two lines:

- **Random Password** is the secret. Enter it in LogShed.
- **Digest** goes in Authelia's configuration, as `client_secret`.

The issuer is Authelia's address, such as `https://auth.example.com`.

If you use **Allowed Groups** (`OIDC_ALLOWED_GROUPS`), set **Scopes** (`OIDC_SCOPES`) to `openid profile email groups`.

For a public client, set `public: true` and `token_endpoint_auth_method: 'none'`, leave out `client_secret`, and leave **Client Secret** (`OIDC_CLIENT_SECRET`) empty.

## Authentik

1. Create an **OAuth2/OpenID Provider**: client type **Confidential**, redirect URI `https://logshed.example.com/api/auth/oidc/callback`, strict.
2. Create an **Application** that uses it.

The issuer is `https://authentik.example.com/application/o/<application slug>/`.

**Allowed Groups** (`OIDC_ALLOWED_GROUPS`) needs no extra scope: Authentik's default `profile` scope puts the user's groups in the `groups` claim.

## Pocket ID

Add an **OIDC Client** with callback URL `https://logshed.example.com/api/auth/oidc/callback`. The issuer is Pocket ID's address, such as `https://id.example.com`. If you make it a **Public Client**, there is no secret: leave **Client Secret** (`OIDC_CLIENT_SECRET`) empty.

If you use **Allowed Groups** (`OIDC_ALLOWED_GROUPS`), set **Scopes** (`OIDC_SCOPES`) to `openid profile email groups`. Use the group's **Name**, not its **Friendly Name**. Pocket ID fills in the Name from the friendly name and may change it: the friendly name `logshed-admins` became the Name `logshed_admins`.

## Keycloak

In your realm, create a client: **OpenID Connect**, **Client authentication** on, **Standard flow** on, valid redirect URI `https://logshed.example.com/api/auth/oidc/callback`. Copy its secret from **Credentials**. The issuer is `https://keycloak.example.com/realms/<realm>`.

To limit who can sign in, use either realm roles or groups:

- **A realm role:** set **Groups Claim** (`OIDC_GROUPS_CLAIM`) to `realm_access.roles` and put the role in **Allowed Groups** (`OIDC_ALLOWED_GROUPS`). By default Keycloak puts realm roles only in the access token, which LogShed does not read. Turn on **Add to ID token** (or **Add to userinfo**) for the **realm roles** mapper (**Client scopes > roles > Mappers**).
- **A group:** add a **Group Membership** mapper with the claim name `groups` and **Add to ID token** on. Turn **Full group path** off, otherwise the claim holds `/admins` rather than `admins`.

## A custom certificate authority

LogShed checks the provider's TLS certificate. If it comes from your own CA (step-ca, Caddy's internal CA, OPNsense), mount the CA's certificate into the container and set `OIDC_CA_CERT_FILE` to its path there, for example `OIDC_CA_CERT_FILE=/certs/homelab-ca.pem`. LogShed trusts it for calls to the provider, beside the public CAs. If the file is missing, SSO stays off and the log says why.

> [!WARNING]
> Do not use `SSL_CERT_FILE` for this. It replaces the public CAs for every connection LogShed makes, so AI providers, notification services and the update check would fail unless the file also holds the public CAs.

## Which addresses LogShed connects to

LogShed contacts the provider itself, from inside the container. Addresses on your LAN, in a Docker network and on the same machine are fine. Link-local (`169.254.0.0/16`, `fe80::/10`) and cloud metadata addresses are refused, and a redirect from the provider to another site is not followed.

With an `https` issuer, every endpoint in the provider's discovery document must be `https` too. An `http` one usually means the proxy in front of the provider does not pass on `X-Forwarded-Proto`. LogShed refuses it rather than send the client secret in clear text.

With [`TLS_HYBRID_ONLY`](../configuration/security.md#hybrid-only-key-exchange) on, the provider (or the proxy in front of it) must offer X25519MLKEM768, or sign-in fails with a message naming the setting.
