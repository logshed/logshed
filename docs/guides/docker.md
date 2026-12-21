# Docker containers

LogShed includes a built-in Docker tailing engine (`DockerTailer`) that connects directly to the Docker Engine API.

## How It Works

- LogShed communicates with the Docker Engine through the local Unix socket (`/var/run/docker.sock`) or a remote Docker socket proxy specified by `DOCKER_HOST`.
- **Zero Configuration Required**: Individual containers do not require agents, logging drivers, or special configuration. Any container writing to standard output (`stdout`) or standard error (`stderr`) is automatically discovered and streamed.

## How Container Logs Are Tagged

LogShed automatically structures container log records as follows:
- **Application (`app_name`)**: The first of these that is set: the `logshed.alias` or `logshed.name` container label, the Compose service name (`com.docker.compose.service`), the Swarm service name (`com.docker.swarm.service.name`), the container name (without the leading slash), or the first 12 characters of the container ID.
- **Source (`source` / `source_alias`)**: The Docker host's alias in Settings > Sources becomes the log source. The local host's starts as `DOCKER_SOURCE_ALIAS` on a new install (default `docker`).
- **Severity**: Output written to `stderr` is assigned severity level `3 - Error` or `4 - Warning`, while output to `stdout` is assigned severity level `6 - Info`.

## Excluding Containers

If you run high-volume containers whose logs you do not want in LogShed, list them (container names or IDs, comma-separated) in the Docker host's **Excluded containers** in **Settings > Sources**. For the local host, the `DOCKER_EXCLUDE_CONTAINERS` environment variable wins over that list while it is set, and the field shows it locked.
