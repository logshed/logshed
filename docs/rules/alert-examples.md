# Alert rule examples

Alert rules for common homelab problems, ready to copy.

## Example 1: SSH Brute Force Infiltration Spike
- **Rule Type**: `Threshold (Sliding Window)`
- **Threshold Count**: `5`
- **Window Duration**: `60` seconds
- **App Filter**: `sshd`
- **Match Pattern**: `Failed password|authentication failure`
- **Cooldown**: `300` seconds
- **AI Enrichment**: Enabled
- **Use Case**: Detects credential stuffing or brute force SSH password attacks from external IP addresses.

## Example 2: Web Server 5xx Outage Burst
- **Rule Type**: `Threshold (Sliding Window)`
- **Threshold Count**: `10`
- **Window Duration**: `30` seconds
- **App Filter**: `nginx`, `caddy`, `traefik`
- **Match Pattern**: `HTTP/[12]\.[01]" 50[0-9]`
- **Cooldown**: `180` seconds
- **AI Enrichment**: Enabled
- **Use Case**: Alerts when backend microservices or database connections begin failing and serving 500-series server errors to clients.

## Example 3: Kernel Panic or Hardware Failure
- **Rule Type**: `Pattern (Immediate Match)`
- **Severity Filter**: `Critical (2) and more severe`
- **Match Pattern**: `Kernel panic|Out of memory|Hardware Error|machine check`
- **Cooldown**: `60` seconds
- **AI Enrichment**: Enabled
- **Use Case**: Instantly notifies systems administrators of operating system kernel crashes, hardware faults, or out-of-memory kernel kills.

## Example 4: Sudo Elevation Alarm
- **Rule Type**: `Pattern (Immediate Match)`
- **App Filter**: `sudo`
- **Match Pattern**: `COMMAND=/bin/su|NOT in sudoers`
- **Cooldown**: `30` seconds
- **AI Enrichment**: Disabled
- **Use Case**: Security audit alarm for unexpected root escalation attempts or sudo use that was not approved.
