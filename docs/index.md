# Getting started

LogShed collects syslog (the way most routers, NAS boxes and servers send logs) and Docker logs from every host in your lab in one container, with a live console, full-text search and alerts.

1. [Install LogShed](install.md) with Docker Compose, `docker run` or Unraid's Apps tab.
2. Point your devices at it. Most send [syslog](guides/syslog.md), and containers on the same machine [show up by themselves](guides/docker.md).
3. Set up [alert rules](rules/alert-rules.md) for the problems you want to hear about.

To look around first, open the [live demo](https://demo.logshed.dev). It runs in your browser with made-up data.

## Send logs from

[OPNsense](guides/opnsense.md), [pfSense](guides/pfsense.md), [UniFi](guides/unifi.md), [Proxmox VE](guides/proxmox.md), [Synology DSM](guides/synology.md), [TrueNAS](guides/truenas.md), [Unraid](guides/unraid.md), [Home Assistant](guides/home-assistant.md), [Linux](guides/linux.md), [Docker](guides/docker.md) or [your own scripts](guides/http-ingest.md).

## Common tasks

- [Search your logs](search.md)
- [Give your devices names](guides/host-aliases.md)
- [Discard noisy logs](rules/drop-rules.md)
- [Hold back alerts while you work on a machine](rules/maintenance-windows.md)
- [Get a daily summary](rules/daily-digest.md)
- [Change how long logs are kept](configuration/core.md#storage-and-retention)
- [Back up LogShed](configuration/backups.md)
- [Use LogShed from the keyboard](accessibility.md)
- [Upgrade, or go back to an older version](configuration/upgrading.md)
- [Run LogShed behind a reverse proxy](configuration/reverse-proxy.md)
- [Sign in through Authelia, Authentik or another provider](single-sign-on/setup.md)
- [Add an AI provider, so that LogShed can explain logs and alerts](configuration/ai.md)
- [Let an AI assistant such as Claude Desktop search your logs](mcp/setup.md)

## When something is wrong

- [No logs arrive](guides/syslog.md#no-logs-arrive)
- [The dot in the navbar is amber](guides/syslog.md#when-the-amber-dot-turns-on), or [logs are being lost](guides/syslog.md#reading-the-navbar-health-figures)
- [You forgot the password](install.md#forgotten-password)
- [Single sign-on does not work](single-sign-on/troubleshooting.md)
- [A log holds a password or another secret](configuration/data-folder.md#deleting-a-log-that-holds-a-secret)
- [The container seems to use a lot of memory](configuration/data-folder.md#why-the-container-seems-to-use-a-lot-of-memory)

## Help

Ask in [Discussions](https://github.com/logshed/logshed/discussions), or report a bug in [Issues](https://github.com/logshed/logshed/issues). What changed in each version is in the [changelog](../CHANGELOG.md).
