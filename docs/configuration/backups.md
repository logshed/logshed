# Backups

LogShed backs up its database by itself before an upgrade changes it. You can also make a backup at any time, run backups on a schedule, or copy the whole `/data` folder with your own backup tool.

If you are here because something went wrong, go to [Restoring a backup](#restoring-a-backup).

## Which backup holds what

| Backup | Settings, rules and history | Logs | `.secret_key` | Kept for |
|---|:---:|:---:|:---:|---|
| Before an upgrade (automatic) | Yes | **No**, when upgrading from 1.3.x or later | No | 30 days |
| **Create backup now**, or the `backup` command | Yes | Yes | No | 30 days |
| Scheduled | Yes | Only if you turn it on | No | The last 1 to 30 backups |
| Your own copy of `/data` | Yes | Yes | Yes | As long as you like |

`.secret_key` is the key that decrypts stored passwords and API keys. LogShed's own backups never contain it, so **keep a separate copy of `.secret_key`** (or of `LOGSHED_SECRET_KEY`, if you set that). If you lose the key, you have to enter those passwords and keys again.

LogShed's own backups are in `/data/backups/`, on the same disk as the database. Download one, or copy the folder elsewhere, to be safe if that disk fails.

> [!WARNING]
> A backup holds every setting and rule, and one with logs holds every log line exactly as it was received, including any passwords in it. Store it as carefully as the database itself.

## Backing up `/data`

1. Stop the container, so that the database files are copied in a consistent state.
2. Copy **every file** in `/data`, including the hidden `.secret_key`. The logs are not in `logs.db`: they are in the `logs-*-UTC.db` files beside it.
3. Start the container again.

A tool that runs as root can read everything, for example Unraid's Appdata Backup plugin, or `rsync` or cron as root. A tool that runs as another user needs to be the `PUID` user. Membership of the `PGID` group is enough for the database, but not for `.secret_key`.

These tools copy `/data/backups/` too, which can double the size of the copy. Exclude the `backups` folder if you do not need it twice.

## Database backups

### Make a backup now

On the **Storage** page, in the **Database Backups** card, select **Create backup now**. Or run this while LogShed is running:

```
docker exec <container> python -m app.cli backup
```

LogShed keeps receiving logs meanwhile. If a cleanup or another backup is running, the button gives an error: try again when that has finished. The backup holds the settings, rules, history and all logs.

**LogShed deletes this backup after 30 days.** To keep it longer, select **Download** beside it in the card, or copy it out of `/data/backups/`.

The card lists all backups, newest first, each with **Download** and **Delete**. Those without logs are marked **Settings only, no logs**.

### Back up on a schedule

1. In the same card, turn on **Scheduled backups** (off by default).
2. Choose **Daily** or **Weekly** (with a day), and a time in the server's time zone (`TZ`).
3. Set **Keep last** to the number of scheduled backups to keep, from 1 to 30. Older scheduled ones are deleted; your manual and pre-upgrade backups are not touched.
4. To include the logs, tick **Include stored logs in scheduled backups**. With many logs, each run then uses a lot of disk space and SSD writes.
5. Select **Save schedule**.

If a scheduled backup fails, the card shows why. It is not retried: the next one runs at the next scheduled time.

### Backups before an upgrade

When a new version needs to change the database, it makes a backup first. The web interface and `docker logs` show the progress, and no logs are received until the upgrade is done. **Do not restart the container meanwhile.** If it does stop part way, nothing is lost: the upgrade starts again at the next start.

Upgrades from 1.3.x or later leave the logs out of this backup, so it is small and takes seconds. An upgrade from an older version backs up everything, which takes about 2 minutes for 20 GiB.

To upgrade without a backup, untick **Back up the database before upgrades** in the card, or set `AUTO_BACKUP_ON_MIGRATION=false`. Without one, you need your own copy of `/data` to go back.

### Free space

Every backup must leave 10% of the disk free (at least 2 GiB, at most 20 GiB), so that it does not fill a disk other containers use. On top of that it needs:

- **With logs:** the size of `logs.db`, the size of the largest daily log file, and about 30% of the size of everything.
- **Without logs:** a little more than the settings and history take, usually not much.
- **Before an upgrade from 1.2.x or older:** about 30% of the database's size.

If there is not enough room:

- A backup you started, or a scheduled one, stops and says how much space it needs. You can stop the container and [copy `/data`](#backing-up-data) to another disk instead.
- An upgrade does not start, and LogShed waits in [recovery mode](upgrading.md#if-an-upgrade-stops-recovery-mode).

LogShed never deletes a backup early to make room. Delete those you no longer need in the card. An interrupted backup can leave a `.tmp` file in `/data/backups/`. It is deleted after a day, or you can delete it yourself when no backup is running.

### File names

The name says what made the backup: `upgrade-1.3-to-1.4.0`, `manual-1.4.0` or `scheduled-1.5.0`, then `settings` if the logs were left out, then the time in UTC. Each file is an ordinary `.tar.gz` archive.

LogShed 1.3.x does not delete old backups. If you go back to it, delete them by hand.

## Restoring a backup

Use this for any file from `/data/backups/`. To restore your own copy of the folder, see [Restoring a copy of `/data`](#restoring-a-copy-of-data).

> [!WARNING]
> A restore replaces everything, including the logs. Settings changed and logs received since the backup are not in it, and a backup marked **Settings only, no logs** brings back **no logs at all**. The files it replaces are moved aside, not deleted.

1. Stop LogShed, but do not remove the container (`docker compose down` removes it):

   ```
   docker stop logshed
   ```

2. Find the backup's name in `/data/backups/`. If you downloaded it, copy it back there and **keep your own copy too**: when LogShed starts, it deletes manual and pre-upgrade backups more than 30 days old from that folder.
3. Run the restore in a temporary container that uses the same `/data`:

   ```
   docker run --rm --volumes-from logshed \
     -e PUID=1000 -e PGID=1000 \
     ghcr.io/logshed/logshed:2.0.0 \
     python -m app.cli restore logshed-backup-upgrade-1.5-to-2.0.0-settings-20270113T120000Z.tar.gz
   ```

   Change these to match your setup:
   - `logshed`, after `--volumes-from`: your container's name (`LogShed` on Unraid, with capitals).
   - `PUID` and `PGID`: the values your container uses (`99` and `100` in the Unraid template). If you set `DATA_DIR` or `DB_PATH`, add them with `-e` too.
   - The image tag: the newest LogShed version you have run on this folder, **even if you want to go back to an older one**. LogShed 1.3.x has no `restore` command.
   - The backup's name.

4. Wait for `Restored ... into ...`. If it prints an error ending in `Nothing was changed.`, see [If the restore refuses](#if-the-restore-refuses).
5. Before you start LogShed:
   - **Old logs:** at its first start LogShed deletes logs and history older than the retention setting in the backup. To keep them, set `MAX_RETENTION_DAYS` to enough days in your Compose file or Unraid template now.
   - **The key:** leave `.secret_key` as it is. On a new server, replace it with your saved copy.
6. Start LogShed:
   - **To stay on the same version:** `docker start logshed`, or `docker compose up -d` (**Apply** on Unraid) if you changed a variable. If the backup is from an older version, LogShed upgrades it again, after backing it up.
   - **To go back to an older version:** do **not** start the old container, or it upgrades the database again. Change the image tag to the version the backup came from, then recreate the container (`docker compose up -d`, or **Apply** on Unraid). For `upgrade-1.5-to-2.0.0` that is a 1.5.x image. The restore prints which version to use.
7. Sign in again (a restore signs out every browser) and check that everything works. Then delete `/data/before-restore-<time>/`, which holds the database and logs that were replaced.

To undo the restore, stop LogShed and move the restored `logs.db` and `logs-*-UTC.db` files (with any `-wal` and `-shm`) out of `/data`. Move the old ones back from `before-restore-<time>`, and start the version you ran before the restore.

### If the restore refuses

The restore checks everything before it replaces anything, so after an error your current files are as they were.

| Reason | What to do |
|---|---|
| LogShed is running on that folder | Stop the container, then run the restore again. |
| The backup was made by a newer LogShed | Use that version's image in the command. |
| Not enough free space | Free some: the restored files need room beside the current ones. |
| The file is damaged, or is not a LogShed backup | Copy or download it again, or use another backup. |

If a restore is interrupted, run it again. It first deletes any `.restore-*.tmp` files the last one left in `/data`.

### Restoring by hand

If you cannot run the command, stop the container and do this as root in the `/data` folder on the host:

1. Move the current database and **all** daily log files into a new folder:

   ```
   mkdir replaced
   mv logs.db* replaced/
   mv logs-*-UTC.db* replaced/
   ```

   The last command gives an error if there are no daily files. That is fine.

   Do not leave old daily files behind: the restored database has no record of them, so LogShed would not use them.
2. Extract the backup with `tar -xzf backups/<archive>`, then delete `manifest.json` and, if there is one, `.migration_failed`.
3. Leave `.secret_key` as it is, and continue from step 5 above. Your replaced files are in `replaced`.

## Restoring a copy of `/data`

Everything that changed since you made the copy is lost, including logs.

1. Stop the container.
2. In `/data`, move `logs.db`, `logs.db-wal`, `logs.db-shm` and every `logs-*-UTC.db` file (with its `-wal` and `-shm`) into another folder. Do not mix old and new files.
3. Copy the same files back from your copy, those that exist in it, with its `.secret_key`. Stored passwords and keys can only be read with the key they were encrypted with.
4. Delete `/data/.migration_failed` if it exists.
5. Set the image tag to the version you ran when you made the copy, or a newer one, and start the container. A newer version upgrades the database. At its first start it deletes logs older than your retention setting: to keep them, set `MAX_RETENTION_DAYS` first.
6. When everything works, delete the files you moved aside.
