# LogShed Configuration Reference

Every setting LogShed has, in container environment variables and in the web interface, and what it keeps in `/data`.

- [Configuring LogShed](configuration/overview.md)
- [Retention, time zone and other basic settings](configuration/core.md)
- [Syslog and ingest settings](configuration/syslog.md)
- [Docker log collection settings](configuration/docker.md)
- [AI provider settings](configuration/ai.md)
- [Security and sign-in settings](configuration/security.md)
- [Behind a reverse proxy](configuration/reverse-proxy.md)
- [The data folder](configuration/data-folder.md)
- [Backups](configuration/backups.md)
- [Upgrading and going back](configuration/upgrading.md)
- [Moving to another server](configuration/moving-servers.md)

Older links to this file still work: each heading below says where its text is now.

## Where Should I Configure Settings?

Now in [Configuring LogShed](configuration/overview.md#variable-or-web-interface).

## The Three-Tier Configuration Hierarchy

Now in [Configuring LogShed](configuration/overview.md#which-value-wins).

## Example docker-compose.yml

Now in [Configuring LogShed](configuration/overview.md#example-docker-composeyml).

## Core Settings

Now in [Retention, time zone and other basic settings](configuration/core.md#core-settings).

## Syslog Listener

Now in [Syslog and ingest settings](configuration/syslog.md#syslog-listener).

## HTTP Ingest and Rule Patterns

Now in [Syslog and ingest settings](configuration/syslog.md#http-ingest-and-rule-patterns).

## Docker Log Tailing

Now in [Docker log collection settings](configuration/docker.md).

## Storage and Retention

Now in [Retention, time zone and other basic settings](configuration/core.md#storage-and-retention).

## AI Provider

Now in [AI provider settings](configuration/ai.md).

## Model Context Protocol (MCP)

Now in [Retention, time zone and other basic settings](configuration/core.md#model-context-protocol-mcp).

## Security

Now in [Security and sign-in settings](configuration/security.md#security).

### Hybrid-only key exchange

Now in [Security and sign-in settings](configuration/security.md#hybrid-only-key-exchange).

## Single Sign-On (OIDC)

Now in [Security and sign-in settings](configuration/security.md#single-sign-on-oidc).

## Advanced

Now in [Retention, time zone and other basic settings](configuration/core.md#advanced).

## Settings Configured Strictly in the Web UI

Now in [Configuring LogShed](configuration/overview.md#set-only-in-the-web-interface).

## Data Persistence Paths

Now in [The data folder](configuration/data-folder.md), [Backups](configuration/backups.md), [Upgrading and going back](configuration/upgrading.md), [Moving to another server](configuration/moving-servers.md).

### Backing Up `/data`

Now in [Backups](configuration/backups.md#backing-up-data).

### Recovery mode

Now in [Upgrading and going back](configuration/upgrading.md#if-an-upgrade-stops-recovery-mode).

### Logs from before 1.4.0

Now in [Upgrading and going back](configuration/upgrading.md#logs-from-before-140).

### Going back to an older version

Now in [Upgrading and going back](configuration/upgrading.md#going-back-to-an-older-version).

### Moving the Configuration to Another Server

Now in [Moving to another server](configuration/moving-servers.md).
