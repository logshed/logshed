# The data folder

LogShed keeps everything it stores in `/data`: settings, rules, history, logs and backups. This page says what each file is, which ones you can delete, and which disk to put the folder on.

> [!WARNING]
> Keep `/data` on a local disk (ext4, btrfs, zfs or an SSD cache pool). On a network share (NFS, SMB) or an Unraid user share (`/mnt/user/`), the database can be corrupted. On Unraid, use a pool path such as `/mnt/cache/appdata/logshed`.

LogShed checks this at each start and every 24 hours, and logs a warning in `docker logs` if the folder is on a network share or a FUSE file system (an Unraid user share shows as `fuse.shfs`). Unraid exclusive shares are fine and give no warning.

## What is in it

| Path | What it is |
|---|---|
| `/data/logs.db` | The main database: settings, rules, history and the list of log files. After an upgrade from 1.3.x it can also hold [logs from before 1.4.0](upgrading.md#logs-from-before-140). |
| `/data/logs-YYYY-MM-DD-UTC.db` | The logs received on that day (UTC), one file per day. Deleted whole when the day is past your retention setting. |
| `/data/*.db-wal`, `/data/*.db-shm` | Working files of the databases above. They can hold data not yet in the main file: never delete them, and copy them with it. |
| `/data/.secret_key` | The key that decrypts stored passwords and API keys. **Back it up, and keep it private** (see [below](#the-encryption-key)). |
| `/data/backups/` | [Database backups](backups.md#database-backups), one `.tar.gz` file each. |
| `/data/presets/alerts/` | Your own and community alert rule presets (JSON). |
| `/data/presets/drops/` | Your own and community drop rule presets (JSON). |
| `/data/before-restore-<time>/` | The database and logs that a [restore](backups.md#restoring-a-backup) replaced. Delete it once you are sure you do not need them. |
| `/data/logs-YYYY-MM-DD-UTC.db.unlisted-<time>` | A daily file that LogShed found but has no record of, for example one copied in by hand or left after restoring an older database. LogShed never reads it. Move or delete it. |
| `/data/.tmp/` | Temporary files. The folder looks empty even while they take up space. |
| `/data/.logshed.lock` | Stops a restore from running while LogShed is running. Safe to delete while LogShed is stopped. |
| `/data/.migration_failed` | An upgrade stopped, and LogShed is in [recovery mode](upgrading.md#if-an-upgrade-stops-recovery-mode). Follow the steps there rather than deleting it. |
| `/data/.legacy_logs_convert` | How far the conversion of [logs from before 1.4.0](upgrading.md#logs-from-before-140) got, and whether `logs.db` still has to be compacted afterwards. Removed when both are done. |

If you set `DATA_DIR` or `DB_PATH`, the backups, daily files and temporary files are beside the database, wherever that is.

## The encryption key

LogShed creates `/data/.secret_key` at the first start. Anyone who has a copy of the whole `/data` folder also has this key, and can read the passwords stored in it. To keep the two apart, set `LOGSHED_SECRET_KEY` instead (see [Security](security.md#security)) and store its value somewhere else. On an existing install, do not make a new key: a different one makes the stored passwords and keys unreadable. Follow the [steps there](security.md#setting-your-own-secret-key). They use the contents of `.secret_key` as the value, and delete the file last.

The file can be a symbolic link to a mounted secret. If LogShed cannot read the file, or the link leads nowhere or to an empty file, it does not start, and the error in `docker logs` names the file. Fix the file or its permissions. Do not delete it then, unless you accept entering every stored password and key again. An empty key file that is not a link is replaced with a new key, so check the size of a copy before you use it.

## Getting disk space back

When a day passes your retention setting, its file is deleted and the space is free at once. To free space sooner, lower the retention or delete logs on the **Storage** page.

Deleting every log of a day before yesterday removes that day's file too. If you delete only some logs of a day, the file may not shrink straight away. LogShed shrinks files from past days by itself once at least 25% of the file is empty, right after the delete or at the nightly cleanup. Otherwise the space is freed when the file expires.

To shrink `logs.db` itself, call `POST /api/v1/system/vacuum` with an API token that has the `system:write` scope. Shrinking a file temporarily needs free space of about **twice the size of the data in it**. LogShed checks this first. If there is too little room, the API call is refused with the figures, and automatic shrinking is skipped with a warning in the log.

## Deleting a log that holds a secret

If a password or token ends up in a log, delete the log on the **Storage** page or in the Console. Usually within a minute or two its text is gone from the files in `/data` too, not only from searches. If a backup or the nightly cleanup is running, this happens once it has finished; if a long search is still reading the file, at the nightly cleanup at the latest.

The delete does not reach copies made before its text was gone:

- backups in `/data/backups/`, or anywhere else you copied them: delete those made since the log arrived
- alert history, which keeps a sample of the logs that fired an alert, and AI summaries: delete those entries under **Operations > History**
- notifications already sent, and snapshots of the disk

Change the password or token as well: a delete cannot undo that someone may have read it.

## Saving disk space with Btrfs or ZFS compression

Btrfs and ZFS can compress LogShed's files on the fly. In tests with real homelab logs, zstd stored a daily log file at about a fifth of its size, and `lz4` at about a quarter. It costs some CPU time on each write; its effect on LogShed's speed has not been measured.

- **Unraid:** look for **Compression** in the settings of the Btrfs or ZFS pool that holds your appdata. On Btrfs, a share set to **Enable Copy-on-write: No** is never compressed.
- **TrueNAS and other ZFS hosts:** run `zfs set compression=zstd <pool>/<dataset>` for the dataset that holds `/data`. `zfs get compressratio <pool>/<dataset>` shows what it saves.
- **Plain Btrfs:** mount with `compress=zstd` (or `compress-force=zstd`). `compsize /path/to/data` shows what it saves.

Only newly written data is compressed. Each day's logs go to a new file, so all of them are compressed once your retention period has passed.

The database sizes LogShed shows are the sizes before compression. The disk's free and used space include the saving.

## Why the container seems to use a lot of memory

`docker stats` and the Unraid Docker page count cached files as the container's memory. After a search over many days or a large delete, they can show several GiB while LogShed itself uses a few hundred MiB. This is normal: the system frees the cache as soon as something else needs the memory.

To see the real figure, run:

```
docker exec <container> grep -E '^(anon|file) ' /sys/fs/cgroup/memory.stat
```

`anon` is LogShed's own memory and `file` is the cache, both in bytes. `anon` rises over the first searches and then levels off, because LogShed keeps the daily log files open between searches. It is higher with more CPU cores and more days of logs.
