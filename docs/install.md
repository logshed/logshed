# Install LogShed

LogShed runs as one Docker container and keeps everything in one folder. This page covers Docker Compose, `docker run` and Unraid, then the first sign-in, updating and a forgotten password.

## What you need

- **Docker Engine 24.0 or later**, on `linux/amd64` or `linux/arm64`.
- **A local disk for `/data`** (ext4, btrfs, zfs or an SSD cache pool).

> [!WARNING]
> Do not put `/data` on a network share (NFS, SMB) or an Unraid user share (`/mnt/user/`). The database can be corrupted there. See [The data folder](configuration/data-folder.md).

## Docker Compose

1. Save this as `docker-compose.yml` in a new folder. LogShed keeps its data beside it, in `./data`:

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

2. Set `TZ` to your time zone, and `PUID` and `PGID` to the user that should own the files in `./data`. They cannot be `0` (root).
3. Start the container from that folder:

   ```bash
   docker compose up -d
   ```

Then go to [First sign-in](#first-sign-in).

The Docker socket is there so that LogShed can read your containers' logs. Any program that can use the socket can control the host, and `:ro` does not prevent that. For more protection, use a [socket proxy](configuration/docker.md#use-a-socket-proxy).

For the other variables, see [Configuring LogShed](configuration/overview.md).

## Docker run

Change `/path/to/appdata` to a folder on a local disk, and `TZ`, `PUID` and `PGID` as above:

```bash
docker run -d \
  --name logshed \
  --restart unless-stopped \
  -p 8080:8080 \
  -p 1514:1514/udp \
  -p 1514:1514/tcp \
  -e PUID=1000 \
  -e PGID=1000 \
  -e TZ=UTC \
  -v /path/to/appdata:/data \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  ghcr.io/logshed/logshed:latest
```

## Unraid

LogShed is in Community Applications:

1. In the **Apps** tab, search for **LogShed** and select **Install**.
2. Keep **Application Data** (`/data`) on a pool path such as `/mnt/cache/appdata/logshed`, not `/mnt/user/`. If your pool is not called `cache`, change the path to match.
3. Leave **Docker Socket** mapped (read-only) to collect the logs of your Unraid containers, then select **Apply**.

To install without Community Applications, copy [`unraid-template.xml`](../unraid-template.xml) to `/boot/config/plugins/dockerMan/templates-user/my-LogShed.xml` on your Unraid flash drive. Then choose **LogShed** under **Docker > Add Container > Template**.

## First sign-in

1. Open `http://<YOUR_SERVER_IP>:8080` in your browser.
2. Choose an administrator password of 8 to 128 characters. There is no username. Do this straight away: until a password is set, anyone who can open this page can choose it.
3. Open the **Console**. The logs of your local containers appear as they are written.

If the page does not open, run `docker logs logshed` (on Unraid, `docker logs LogShed`). `LogShed refuses to start` means that `PUID` or `PGID` is `0`: set both to a user that is not root.

What to do next:

- Send logs from your router, NAS or other machines to `<YOUR_SERVER_IP>:1514`. See [Syslog over UDP or TCP](guides/syslog.md).
- Add other Docker hosts, and give your devices friendly names, in **Settings > Sources**.
- Set up a [notification target](rules/alert-rules.md#set-up-a-notification-target), then [alert rules](rules/alert-rules.md).

## Updating

Read the [upgrade notes](../CHANGELOG.md#upgrade-notes) first, and [Upgrading and going back](configuration/upgrading.md) if you might want to undo the update. If you skip versions, read the notes of each one after yours: [1.4.0](changelog/1.4.md#upgrade-notes), 1.5.0 and 2.0.0.

> [!WARNING]
> **Coming from 1.3.0 or older? Do not go back by changing the image tag.** The old version starts on the upgraded database, shows no logs, stores none and can damage it. [Go back with a backup](configuration/upgrading.md#going-back-to-an-older-version) instead.

With Docker Compose:

```bash
docker compose pull
docker compose up -d
```

On Unraid, select **Check for Updates** in the **Docker** tab, then **apply update** beside LogShed.

The tag `latest` follows every release. To stay on one release, use its version as the tag, for example `ghcr.io/logshed/logshed:1.5.3`. The same images are on Docker Hub as `logshed/logshed`. From 2.0.0, you can [check that an image was built from the public source](../SECURITY.md#verify-a-release).

## Forgotten password

Run this on the machine LogShed runs on, and enter a new password when it asks:

```bash
docker exec -it logshed python -m app.cli reset-admin
```

Use your container's name in place of `logshed`. The Unraid template names it `LogShed`.
