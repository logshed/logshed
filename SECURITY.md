# Security policy

## Supported versions

Security fixes are applied to the latest stable minor release series.

| Version | Supported |
| :--- | :--- |
| 2.0.x | Yes |
| < 2.0.0 | No (please upgrade to 2.0.0+) |

## Reporting a vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

Instead, please report them privately using [GitHub Private Vulnerability Reporting](https://github.com/logshed/logshed/security/advisories/new) on the **Security** tab of this repository.

When submitting a report, please include:
- The version of LogShed affected.
- A clear description of the vulnerability and its potential impact.
- Step-by-step instructions or a minimal proof-of-concept to reproduce the issue.

We will acknowledge receipt of your report within 7 days and work with you to validate and remediate the issue before public disclosure.

## Verify a release

GitHub builds every release image from the public source. From version 2.0.0, it also signs a statement that names the commit the image was built from. To check it, install the [GitHub CLI](https://cli.github.com/) 2.68 or later (the one in Debian 13's own packages is too old), sign in with `gh auth login`, and run this with the version you want to check in both places:

```bash
gh attestation verify oci://ghcr.io/logshed/logshed:2.0.0 \
  --repo logshed/logshed \
  --signer-workflow logshed/logshed/.github/workflows/build-publish.yml \
  --source-ref refs/tags/v2.0.0
```

It ends with an error if the image was not built by LogShed's release workflow from that version's tag. For Docker Hub, use `oci://docker.io/logshed/logshed:2.0.0`: both registries serve the same image.

A tag can be moved to another image, but a digest always means the same one. To run exactly the image you checked, use the digest from its [release notes](https://github.com/logshed/logshed/releases) in place of the tag: `ghcr.io/logshed/logshed@sha256:...`. To see the digest of an image you have already pulled, use the tag you pulled, such as `latest`:

```bash
docker image inspect --format '{{index .RepoDigests 0}}' ghcr.io/logshed/logshed:latest
```

This proves where the image came from. It does not prove that the code has no faults, and building the same commit yourself gives a slightly different image, because each build installs the newest Debian fixes.

## Security model

LogShed is built for home networks and personal servers with one administrator. It trusts that administrator and the machine it runs on. It does not trust the logs it receives, because anyone who can reach a log source can write to them.

### What LogShed does

- **Sign-in:** the web interface needs the administrator password (stored as an Argon2id hash) or [single sign-on](docs/single-sign-on/setup.md). Failed passwords are limited for each address. Sessions last 7 days, and signing out or changing the password ends them in every browser.
- **API and AI assistants (MCP):** each client that connects over the network needs its own token, limited to the [scopes](docs/API_SCOPES.md) you choose. Only a hash of the token is stored, and you can revoke it at any time. An assistant that you start [inside the container](docs/mcp/clients.md) with `docker exec` needs no token and has full MCP access. MCP is off until you turn it on.
- **Stored secrets:** AI keys, notification URLs, Docker client keys and the single sign-on secret are encrypted with AES-256-GCM. LogShed's own backups never contain [the key](docs/configuration/data-folder.md#the-encryption-key).
- **Outgoing connections:** LogShed sends no telemetry. It connects to the AI providers, notification services, Docker hosts and identity provider you set up, and to `ghcr.io` to check for new versions, which you can turn off. Cloud metadata addresses entered in the web interface are refused.
- **AI:** off until you add a provider. Common passwords, tokens and keys are masked before logs are sent. The model has no tools, so it can only write text, and links it makes up are not clickable.
- **The container:** its start script runs as root to set file permissions, then LogShed itself runs as the user you set with `PUID` and `PGID`. It refuses to start if either is `0` (root).

### What it does not protect against

- **Fake or intercepted syslog.** Plain syslog has no sign-in and no encryption: anyone who can reach port `1514` can send logs under any name, and anyone on the path can read them. Syslog over TLS encrypts them, but checks the sender only if you [require client certificates](docs/guides/syslog-tls.md#who-can-send).
- **Direct exposure to the internet.** Reach the web interface (port `8080`) through a VPN such as Tailscale or WireGuard, or a [reverse proxy with HTTPS](docs/configuration/reverse-proxy.md). LogShed's web port does not use HTTPS itself. A web proxy does not protect syslog: keep port `1514` on your own network or a VPN.
- **A new install that others can reach.** The first person to open it chooses the administrator password, so do that straight after you start it.
- **Different levels of access.** There is one administrator account, with no other users or roles. Everyone who signs in can read every log and change the settings.
- **Someone who can read `/data`.** The logs themselves are not encrypted. The encryption key is in the same folder unless you [set your own and no key file is left there](docs/configuration/security.md#setting-your-own-secret-key), so a copy of the whole folder also gives access to the stored secrets.
- **Control of Docker through the socket.** Access to `/var/run/docker.sock`, even mounted with `:ro`, is equivalent to root on the host. If someone took over LogShed, they would have it too. For stricter isolation, use a socket proxy such as `tecnativa/docker-socket-proxy` with `CONTAINERS=1` and `POST=0` ([Docker settings](docs/configuration/docker.md)).
- **Every secret in your logs.** Masking recognizes common formats and can miss others. It does not hide host names, IP addresses or user names. The web interface shows logs unmasked, and a client whose token can read logs can work out a masked secret by searching for it piece by piece.
- **Logs written to mislead an AI.** LogShed marks log text as untrusted and checks the links in answers, but a planted line can still lead to a wrong answer. Read a suggested command before you run it, and be careful about giving an AI assistant a token that can [change things](docs/mcp/setup.md).

The details are in the technical reference: [sign-in](docs/spec/security/sign-in.md), [secrets and connections](docs/spec/security/secrets.md), [API tokens](docs/spec/security/api-tokens.md) and [web protections](docs/spec/security/web.md).
