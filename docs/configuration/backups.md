# Backups

How to back up LogShed's data, and how to restore it.

## Backing Up `/data`

LogShed creates its files with `umask 027`: the `PUID` user can read and write them, the `PGID` group can read them, and other users on the host cannot. `.secret_key` is readable only by the `PUID` user.

- Backup tools that run as root, such as Unraid's Appdata Backup plugin or a root `rsync` or cron job, are not affected.
- A backup tool that runs as another user can read the database if that user is in the `PGID` group, or if the tool runs as the `PUID` user. To include `.secret_key`, run it as `PUID` or as root.
- Copy every file in `/data`, not only `logs.db`: the logs are in the `logs-*-UTC.db` files beside it.
- Stop the container before copying, so the database files and their `-wal` files are copied in a consistent state.

## Database Backups

LogShed backs up the database by itself before an upgrade changes the database's structure, and you can make a backup at any time. Each backup is one file in `/data/backups/`:

- `logshed-backup-upgrade-1.3-to-1.4.0-settings-20261113T120000Z.tar.gz`: made before upgrading from LogShed 1.3.x to 1.4.0, at that time (UTC). `-settings` marks a backup made without the logs (below).
- `logshed-backup-manual-1.4.0-20261113T120000Z.tar.gz`: made by the `backup` command or **Create backup now**, by LogShed 1.4.0.
- `logshed-backup-scheduled-1.5.0-settings-20261203T030000Z.tar.gz`: made by the backup schedule (with `-settings` when stored logs are left out, which is the default).

A `-2` or `-3` at the end avoids a name already taken. An archive is a gzip-compressed tar that any archive tool opens (`tar -xzf <file>`). It holds `logs.db` (in a manual backup or a scheduled backup with stored logs included, after every day file of logs, `logs-YYYY-MM-DD-UTC.db`) and `manifest.json`, which records the LogShed version that made it, the time, and the database's structure version (schema), which the `restore` command checks. Manual and pre-upgrade backups are deleted 30 days after they were made, by the daily cleanup; scheduled backups are kept by count (**Keep last**, 1 to 30) instead of the 30-day timer. Files in the folder with other names are left alone.

**Before an upgrade.** When a new version starts on a database that needs an upgrade, it backs the database up first, then upgrades it. A large database takes a while: about 2 minutes for 20 GiB. Meanwhile the web interface shows a status page with the progress (also in the container log, `docker logs`, about every 10%), `/api/health` answers `200` with `"status": "upgrading"`, and no logs are received. Do not restart the container while it runs; if it is stopped part way, nothing is lost and the upgrade starts again at the next start. Upgrades that leave the stored logs as they are (the upgrade from 1.3.x to 1.4.0) back up everything except the logs, which takes a second or two: the archive is small, and a restore brings back the settings, rules and history, but no logs (they are still in the database, which the upgrade does not change). To upgrade without a backup, untick **Back up the database before upgrades** on the Storage page, or set `AUTO_BACKUP_ON_MIGRATION=false`.

**Free space.** A backup must leave at least 10% of the disk free (at least 2 GiB and at most 20 GiB), because `/data` often sits on a disk shared with other containers, whose databases fail when it fills. A backup before an upgrade needs about 30% of the database's size on top of that; a manual backup needs the database's size plus 30% while it runs, plus 30% of the day files' size and the size of the largest one (today's is copied first). When there is not enough room, LogShed does not upgrade and waits in [recovery mode](upgrading.md#recovery-mode), which shows how much space it needs and how much is free. A backup that was interrupted (the container stopped while it ran) leaves a `.tmp` file in `/data/backups/`, which is deleted after a day; the message names their size, and you can delete them when no backup is running. LogShed never deletes a backup to make room. Each backup keeps its space for 30 days: delete archives you no longer need from `/data/backups/`.

**From the web interface.** The **Database Backups** card on the Storage page lists the backups (newest first) with their kind ("Before upgrade from 1.3.x to 1.4.0", "Manual, LogShed 1.4.0" or "Scheduled, LogShed 1.5.0", and "Settings only, no logs" for a backup made without the logs), size, time and the days left before they are deleted (or "kept by schedule" for scheduled backups), each with **Download** and **Delete**. **Create backup now** makes a backup as the command below does, while logging carries on, and shows its progress; it needs the database's size plus 30% free while it runs, and refuses with the figures when the disk has less. **Scheduled backups** (off by default) runs daily or weekly at a local server time (`TZ`), keeping the last 1 to 30 scheduled archives without touching manual or pre-upgrade backups. By default each scheduled backup copies settings, rules and history without stored logs (small and fast); tick **Include stored logs in scheduled backups** to include every day file as well (uses more disk space and SSD writes on large log stores, and still checks the free-space floor). Backups do not run at the same time as a cleanup, a compaction or another backup (a scheduled one then waits until they finish). A scheduled backup that fails (for example for lack of free space) shows the reason on the card and is not retried: the next one runs at the next scheduled time. Backups are not available through the `/api/v1` API or MCP: a download is the whole database, so it needs the web sign-in.

**Manual backup.** Run this while LogShed runs:

```
docker exec <container> python -m app.cli backup
```

It copies the database and every day file from consistent snapshots while logging carries on, then compresses them and prints the archive's path, size and when it will be deleted. It is safe to run during a cleanup or a compaction, which only costs disk space. If there is not enough free space it stops and says so: stop the container and copy `/data` instead (see [Backing Up `/data`](#backing-up-data)). Run as root by `docker exec`, it hands the folder and the archive to the owner of `logs.db`, so LogShed can still manage them.

**Restoring a backup.** Stop the container, then run the `restore` command in a new container on the same `/data`, with the same `PUID` and `PGID`, and the image of the version you want to run afterwards:

```
docker stop logshed
docker run --rm --volumes-from logshed -e PUID=99 -e PGID=100 ghcr.io/logshed/logshed:1.4.0 python -m app.cli restore logshed-backup-upgrade-1.3-to-1.4.0-settings-20261113T120000Z.tar.gz
docker start logshed
```

Give it the archive's name in `/data/backups/`, or a path inside the container. It refuses, and changes nothing, while LogShed is running on that folder, when the archive is not a LogShed backup or is damaged, when it was made by a newer LogShed than the image can run (restore with that version's image instead), or when the disk has no room for the database. Otherwise it extracts the database beside the current one, checks it (`integrity_check`, which reads all of it), then moves the current `logs.db` and every day file in `/data` into a folder `before-restore-<time>` and puts the backup's files in their place, so `/data` then holds exactly what the backup holds (day files newer than the backup would reuse log IDs). Nothing is deleted: once LogShed runs as you expect, delete that folder to free its space. A restore also removes `/data/.migration_failed`, so the next start runs any pending upgrade again, and signs out every browser (otherwise a sign-out made after the backup would be undone). If a restore is stopped part way, the current files are untouched; copies it left (`.restore-<time>...tmp` in `/data`) are deleted by the next restore, or you can delete it yourself. An archive from an older version is upgraded (and backed up first) when the newer version starts; to run it as it is, start the version it came from (for `upgrade-1.3-to-1.4.0`, the 1.3.x image; `restore` names it). A backup made without the logs (the one made before the 1.4.0 upgrade) brings back the settings, rules and history, and no logs; the day files it does not hold go into the folder with the old database.

**What an archive holds.** Every stored log line, including anything in them that LogShed never redacts (redaction applies only to what is sent to an AI provider), and every setting and rule. Treat an archive like the database itself. The encryption key (`.secret_key`) is never in an archive: a backup restored into the same `/data` uses the key already there. To move to a new host, copy `.secret_key` yourself.

**Appdata backup tools** such as Unraid's Appdata Backup plugin copy `/data/backups/` too, which can double the size of that backup for a month. Exclude the `backups` folder in the tool if you do not need it twice.

**Going back to 1.3.x** leaves the folder as it is: 1.3.x does not delete old backups, so delete them by hand.
