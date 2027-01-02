<p align="center">
  <img src="assets/logshed-logo.png" alt="LogShed Logo" width="180">
</p>

<h1 align="center">LogShed</h1>

<p align="center">
  <strong>Self-hosted homelab logging in a single container. Collect Docker and syslog logs, search them, get alerts, and optionally ask AI to explain errors - without running a multi-service logging stack.</strong>
</p>

<p align="center">
  <a href="https://github.com/logshed/logshed"><img src="https://img.shields.io/badge/version-2.0.0--beta.2-blue?style=flat-square" alt="Version 2.0.0-beta.2"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL--3.0-blue.svg?style=flat-square" alt="GNU AGPL-3.0"></a>
  <a href="https://github.com/logshed/logshed/pkgs/container/logshed"><img src="https://img.shields.io/badge/container-ghcr.io-blue?logo=docker&logoColor=white&style=flat-square" alt="GHCR Container"></a>
  <a href="#system-requirements"><img src="https://img.shields.io/badge/arch-amd64%20%7C%20arm64-blueviolet?style=flat-square" alt="Multi-Arch Support"></a>
  <a href="#how-logshed-is-built"><img src="https://img.shields.io/badge/python-3.14-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.14"></a>
  <a href="#how-logshed-is-built"><img src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI"></a>
  <a href="#how-logshed-is-built"><img src="https://img.shields.io/badge/React-19-61DAFB?style=flat-square&logo=react&logoColor=black" alt="React 19"></a>
  <a href="#how-logshed-is-built"><img src="https://img.shields.io/badge/SQLite-WAL%20%2B%20FTS5-003B57?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite FTS5"></a>
</p>

<p align="center">
  <strong><a href="https://demo.logshed.dev">Live demo</a></strong> ·
  <strong><a href="https://logshed.dev">Website</a></strong> ·
  <strong><a href="https://github.com/logshed/homeassistant-logshed">Home Assistant integration</a></strong> ·
  <strong><a href="https://github.com/logshed/logshed/discussions">Discussions</a></strong>
</p>

<p align="center">
  <img src="assets/logshed-demo.gif" width="960" alt="The LogShed console streaming syslog and Docker logs from opnsense, truenas, pve-node1 and docker-vm, then a search for smartd sdc narrowing the logs and the log volume chart to one critical disk warning">
</p>

---

## Overview

Most logging stacks (Grafana Loki, Graylog, or ELK) are built for large production clusters. Running them means deploying and maintaining separate collectors, indexers, databases, and dashboards - a lot of overhead just to read logs from a router, a NAS, a couple of virtual machines, and your Docker containers.

LogShed gives you a central place for your homelab logs in a **single container** using about 325 MB of RAM. Start it with Docker Compose, set an admin password, and your local container logs start streaming right away. Point your router or NAS at port `1514` for syslog, and everything lands in one searchable web console backed by local SQLite storage.

> [!NOTE]
> LogShed is built for home networks and personal servers, not multi-tenant businesses or high-volume enterprise infrastructure.

## Quick start

You need Docker Engine 24.0 or later. Save this as `docker-compose.yml`:

```yaml
services:
  logshed:
    image: ghcr.io/logshed/logshed:latest
    container_name: logshed
    restart: unless-stopped
    ports:
      - "8080:8080"        # Web interface and REST API
      - "1514:1514/udp"    # Syslog over UDP
      - "1514:1514/tcp"    # Syslog over TCP
    environment:
      # The user that should own ./data: run "id" to see your numbers
      - PUID=1000
      - PGID=1000
      # Your time zone, for example Europe/London or America/New_York
      - TZ=UTC
    volumes:
      - ./data:/data
      - /var/run/docker.sock:/var/run/docker.sock:ro
```

1. Start it with `docker compose up -d`.
2. Open `http://<YOUR_SERVER_IP>:8080` and choose an administrator password. Your containers' logs are already arriving.
3. Point your router, NAS or other machines at `<YOUR_SERVER_IP>:1514` ([guides for each device](docs/SENDING_LOGS.md)).

**On Unraid**, search for **LogShed** in the **Apps** tab. The [install guide](docs/install.md) also covers `docker run`, updating and a forgotten password.

> [!IMPORTANT]
> **Updating?** Read the [upgrade notes](CHANGELOG.md#upgrade-notes) first. If your database still holds logs from before 1.4.0, LogShed 2.0.0 receives no logs until you [choose what happens to them](docs/configuration/upgrading.md#logs-from-before-140).

## Features

- **One place for your logs:** syslog over UDP, TCP or TLS, Docker containers on this and other machines, and an [HTTP API](docs/guides/http-ingest.md).
- **Live view and fast search:** filter by host, app, severity and time, and see the lines around any log.
- **Log patterns:** similar lines grouped together, so new and noisy messages stand out.
- **Alerts:** on errors, patterns, sudden spikes, new messages and sources that go quiet, sent to 100+ services through Apprise.
- **Less noise:** [drop rules](docs/rules/drop-rules.md) discard lines before they are stored, and [maintenance windows](docs/rules/maintenance-windows.md) silence alerts while you work.
- **A daily digest:** what changed since yesterday, in one message.
- **Works from the keyboard:** search, move through logs, and select and open them without a mouse. See [keyboard and accessibility](docs/accessibility.md).
- **Optional AI explanations:** from Gemini, OpenAI, Claude, OpenRouter or your own model. Off until you [add a provider](docs/configuration/ai.md). Common secrets are masked first.
- **Private, with predictable disk use:** no telemetry, and logs are kept for 14 days unless you change it.

## New in 2.0.0

- **Log patterns** in the Console, and an alert when a new one appears.
- **[Single sign-on](docs/single-sign-on/setup.md)** through Authelia, Authentik, Pocket ID, Keycloak or another OpenID Connect provider.
- **[Syslog over TLS](docs/guides/syslog-tls.md)**, for senders on a VPS, a remote site or a network you do not trust.
- **[Severity rules](docs/rules/severity-rules.md)** for senders that mark routine lines as errors, and a light theme.

The [changelog](CHANGELOG.md) has the full list.

## Screenshots

| Live Log Stream | Filtered Search |
| :---: | :---: |
| <a href="assets/logshed-logstream.png"><img src="assets/logshed-logstream.png" width="450" alt="Live console with the log volume chart over a week, and syslog and Docker logs from several hosts"/></a> | <a href="assets/logshed-filter.png"><img src="assets/logshed-filter.png" width="450" alt="Console filtered to one host, warnings and worse, last 24 hours"/></a> |
| *Syslog hosts and Docker containers from several machines in one real-time console, with a week of log volume above it* | *One host, warnings and worse, last 24 hours: disk, UPS and sync problems at a glance* |
| **AI Redaction Preview** | **AI Diagnosis with Follow-up** |
| <a href="assets/logshed-ai-redaction.png"><img src="assets/logshed-ai-redaction.png" width="450" alt="AI prompt preview with a password and a token shown as REDACTED"/></a> | <a href="assets/logshed-ai-analysis.png"><img src="assets/logshed-ai-analysis.png" width="450" alt="AI diagnosis with fix commands and a follow-up question"/></a> |
| *Check the exact prompt before it is sent: passwords and tokens already read `[REDACTED]`* | *Root cause and fix commands from the model you choose, then follow-up questions on the same logs* |

<details>
<summary><strong>More screenshots</strong></summary>

| Log Detail & Surrounding Context | Sources: Syslog and Docker Hosts |
| :---: | :---: |
| <a href="assets/logshed-log-detail.png"><img src="assets/logshed-log-detail.png" width="450" alt="Log detail drawer with a JSON log shown as a tree"/></a> | <a href="assets/logshed-sources.png"><img src="assets/logshed-sources.png" width="450" alt="Sources page with syslog host aliases and Docker hosts"/></a> |
| *JSON logs as a tree you can open and copy from, beside the fields and the raw log text* | *Friendly names and notes for syslog senders, plus Docker hosts over a socket proxy or mutual TLS* |
| **Alert Rules** | **Maintenance Windows** |
| <a href="assets/logshed-alert-rules.png"><img src="assets/logshed-alert-rules.png" width="450" alt="Alert rules list with threshold, pattern and rate rules"/></a> | <a href="assets/logshed-maintenance.png"><img src="assets/logshed-maintenance.png" width="450" alt="Two active maintenance sessions, one limited to a single host, and the recurring schedules"/></a> |
| *Threshold, pattern and rate rules with AI enrichment, firing counts and drag-and-drop ordering* | *Overlapping sessions from the web console, Home Assistant, the API or MCP, for every source or one host or app, plus recurring schedules* |
| **Home Assistant** | **Mobile Console** |
| <a href="assets/logshed-ha-dashboard.png"><img src="assets/logshed-ha-dashboard.png" height="467" alt="Home Assistant dashboard with LogShed sensors"/></a> | <a href="assets/logshed-mobile.png"><img src="assets/logshed-mobile.png" height="467" alt="Mobile console"/></a> |
| *Error counts, alert state and a maintenance switch with the [LogShed Home Assistant integration](https://github.com/logshed/homeassistant-logshed)* | *Touch-friendly console for checking on things from a phone* |
| **Storage & Retention** | **Drop Rules** |
| <a href="assets/logshed-storage.png"><img src="assets/logshed-storage.png" width="450" alt="Storage page with the busiest sources, the retention policy, and two database backups"/></a> | <a href="assets/logshed-drop-rules.png"><img src="assets/logshed-drop-rules.png" width="450" alt="Drop rules with the number of logs each one has dropped"/></a> |
| *The busiest sources, how long logs are kept, and database backups before upgrades, on demand or on a schedule* | *Drop noisy lines before they are stored, with a count for each rule* |

</details>

## Home Assistant

The [LogShed integration](https://github.com/logshed/homeassistant-logshed) adds sensors for errors, alerts and server health, and a maintenance switch, so that your backup and update automations can silence alerts. Install it from the Home Assistant Marketplace, or through HACS before Home Assistant 2026.11.

## Documentation

The guides are in [`docs/`](docs/index.md). These are good places to start:

- [Install and update](docs/install.md)
- [Send logs](docs/SENDING_LOGS.md) from OPNsense, pfSense, UniFi, Proxmox VE, Synology DSM, TrueNAS, Unraid, Home Assistant, Linux and Docker
- [Configuration](docs/configuration/overview.md)
- [Alert rules](docs/rules/alert-rules.md)
- [Connect an AI assistant](docs/mcp/setup.md) (MCP) and [API tokens](docs/API_SCOPES.md)
- [Technical reference](docs/SPEC.md)

## System requirements

- **Docker Engine** 24.0 or later, on `linux/amd64` or `linux/arm64`.
- **A local disk for `/data`** (ext4, btrfs, zfs or an SSD cache pool). On a network share (NFS, SMB) or an Unraid user share (`/mnt/user/`), the database can be corrupted.

## Performance

With one core (two threads) of an Intel Core i3-12100, LogShed 2.0.0 beta builds:

- received **10,000 logs per second** for 5 minutes with none lost
- searched **50 million logs** in about 30 to 40 ms

Disk use is about **52 MB per 100,000 logs**, and memory use about **325 MB**. See [all the figures and how they were measured](docs/performance.md).

## How LogShed is built

For transparency, LogShed has been created using AI coding assistants to write the code. I decide what LogShed does and how it is designed, and all merges and releases are carried out by me after I have personally tested and approved the work.

- **Tested:** thousands of automated backend and frontend tests cover the code. The [performance figures](docs/performance.md) come from load tests on my real hardware, including a 50-million-log database.
- **Reviewed:** larger changes also get a separate review by an AI agent that did not write them.
- **Used every day:** I run LogShed on my home Unraid server monitoring my own homelab.
- **Open to inspection:** the rules the assistants follow are in [AGENTS.md](AGENTS.md), and the security model and its limits are in [SECURITY.md](SECURITY.md).

It runs as a single process: Python, FastAPI and SQLite on the backend, React on the frontend. To work on it, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Support the project

LogShed is free and maintained in spare time. If it is useful to you, you can support it through [GitHub Sponsors](https://github.com/sponsors/BenHornerTech) or [Buy Me a Coffee](https://buymeacoffee.com/benhornertech). A star on GitHub also helps others find it.

## Licensing

From version 2.0.0, LogShed is distributed under the **GNU Affero General Public License v3.0** (AGPL-3.0). See [LICENSE](LICENSE) for the full text.

You can use, change and share LogShed freely, at home or at work. If you give LogShed to others, changed or not, or let them use a changed version over a network, you must offer them the source code under the same terms. Versions 1.x and the 2.0.0 betas up to beta.2 were published under the MIT License and stay available under it; its notice is kept in [NOTICE](NOTICE).
