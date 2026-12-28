# Docker containers

LogShed reads your containers' logs straight from Docker. You do not need an agent, a logging driver or any change to the containers: whatever a container writes to standard output or standard error shows up in LogShed, and new containers are picked up on their own.

## What you need

LogShed needs access to Docker on the host, in one of two ways:

- **The Docker socket**, mounted read-only. The Compose file, `docker run` command and Unraid template in the [install guide](../install.md) already do this:
  ```yaml
  volumes:
    - /var/run/docker.sock:/var/run/docker.sock:ro
  ```
- **A Docker socket proxy**, for more protection. Any program that can use the socket can control the host, even when it is mounted read-only. A proxy lets LogShed read logs and refuses requests that change anything. See [Use a socket proxy](../configuration/docker.md#use-a-socket-proxy).

To collect from other machines too, [prepare each one first](../configuration/docker.md#other-docker-hosts), then select **Add Docker Host** in **Settings > Sources**.

## Check that logs arrive

Open the **Console** in LogShed: container logs appear as they are written. If they do not, look at the host's status in **Settings > Sources**. It should say **Connected** with the number of containers being read. If it says **Error**, rest the mouse on it to see why, and select **Test** to try the connection again.

LogShed leaves out its own container's logs, and those of any container named `logshed`. See [LogShed's own messages](../configuration/core.md#logsheds-own-messages).

## How container logs are named

- **Source** is the Docker host's alias. The local host starts as `docker`. Change it on the host in **Settings > Sources**. See [Name your devices](host-aliases.md#docker-hosts).
- **App** is the Compose service name if there is one, then the Swarm service name, then the container name. To choose the name yourself, add the label `logshed.alias` to the container:
  ```yaml
  labels:
    - logshed.alias=my-app
  ```
- **Severity** is read from the text of the line, such as `level=error` or `[WARN]`. A line that does not say is stored as Info, also when it was written to standard error.

## Leave containers out

To stop collecting a noisy container:

1. In **Settings > Sources**, edit the Docker host.
2. Add the container's name or ID to **Excluded Containers**. Separate several with commas.
3. Save.

If the field for the local host is locked, the `DOCKER_EXCLUDE_CONTAINERS` variable is set, and it wins over the list. Change the variable instead, or remove it.

To keep a container's logs but discard some lines, use [drop rules](../rules/drop-rules.md).
