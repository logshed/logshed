# Upgrading and going back

What to do when an upgrade stops, asks about old logs, or has to be undone.

## Recovery mode

If the backup before an upgrade cannot be made, or a step of the upgrade fails, LogShed does not exit. Each step runs in one transaction, so a failed step is rolled back and the database stays as the last step that worked left it (an upgrade across several releases can stop part way: on the way from 1.2.x to 1.4.0, the database can end up as LogShed 1.3.x leaves it). LogShed then:

- writes `/data/.migration_failed` (the versions, the stage, the time, the error and the backup's name), so a restart goes straight back to recovery mode instead of running the same upgrade, and its backup, again;
- sends one notification to every enabled notification channel;
- answers `/api/health` with `200` and `"status": "migration_failed"`, and every other API request with `503`, so it stops receiving logs.

Open the web interface and sign in. The recovery screen shows the error, the disk's free space against what a backup needs, and the backup made before the upgrade (with a download link). Then:

- **Retry the upgrade**: after you fixed the cause (for example freed some disk space). The backup made before the failed attempt is used again while the database is unchanged, so a retry does not make a second one.
- **Upgrade without a backup**: for a disk with no room for one. Without a backup, the way back is a copy of `/data` you made yourself.
- **Go back to the version you ran before**: when the screen says the database is unchanged, set the image tag back and start the container. When an upgrade across several releases stopped part way, the database already matches a newer release that the older version cannot run (the screen names it): restore the backup made before the upgrade (see [Restoring a backup](backups.md#database-backups)), then start the older version. See [Going back to an older version](#going-back-to-an-older-version).

A different version of LogShed (a fixed release, or the tag you went back to) removes `.migration_failed` when it starts and runs its own upgrade, if any.

## Logs from before 1.4.0

LogShed 2.0.0 no longer reads logs stored before 1.4.0: the `logs` table that an upgrade from 1.3.x left in `logs.db`, until retention removed it. If `logs.db` still holds any when 2.0.0 starts (after its upgrade, if one runs), LogShed does not start receiving logs. It sends one notification to every enabled notification channel, answers `/api/health` with `200` and `"status": "legacy_logs"` and every other API request with `503`, and the web interface asks you to choose, once you sign in:

- **Keep them** (recommended): copies them into the daily log files, drops their table, compacts `logs.db`, then starts LogShed. Each log keeps its ID, time, host, app, severity and message. Logs from Docker hosts are shown as Docker logs and LogShed's own as its own; every other one is shown as syslog, including logs sent through the HTTP ingest API, which the old table did not mark. The old table is dropped only once the daily log files hold every one of them. Keeping them needs free space for the copies and for the compaction; the screen shows the figure and the free space, and with too little, **Keep them** stays disabled until you free some and press **Check again**. The screen shows the progress; do not restart the container while it runs. If the conversion stops (a restart, a crash, a full disk), nothing converted is lost: the screen comes back with how far it got, and **Keep them** carries on from there. It never carries on by itself.
- **Delete them**: removes them for good (after a confirmation), with any copies a stopped conversion made, compacts `logs.db`, then starts LogShed.

LogShed's upgrade backups do not hold these logs (the backups made before upgrades since 1.4.0 leave them out); a manual or scheduled backup made with logs does. To keep a copy, stop the container and copy `/data` before you choose. When the disk has no room to compact `logs.db`, LogShed starts without compacting it and logs a warning; `POST /api/v1/system/vacuum` can reclaim the space later. A table with no logs left is dropped without asking.

## Going back to an older version

An upgrade can change the database's structure (its schema). The structure's version is stored in `logs.db`, and each LogShed release runs databases up to its own. LogShed 1.3.1 and later refuse to start on a database upgraded by a newer version, because running on it could fail in odd places or write data the newer version misreads. Nothing in the database is changed. The log shows an error such as:

```
The database at /data/logs.db was upgraded by a newer version of LogShed (schema 4); this version understands schema 3 at most. LogShed will not start, ...
```

With a restart policy (such as Docker's `unless-stopped`), the container starts, logs this error and exits again in a loop. That is expected: nothing is written while it does. To recover, do one of these:

- **Start the newer version again** (set the image tag back). Its data is all there.
- **Restore the backup LogShed made before the upgrade** (1.4.0 and later): run the `restore` command with the newer image, as in [Restoring a backup](backups.md#database-backups), then start the image of the release the archive was made from (the `1.3` in `upgrade-1.3-to-1.4.0`: the 1.3.x image; `restore` names it). By hand instead: stop the container; in `/data`, move `logs.db`, `logs.db-wal` and `logs.db-shm` aside together (into another folder), so the current database stays whole, and every `logs-*-UTC.db` file with its `-wal` and `-shm` (the restored database has no record of them, so LogShed would never use them again); extract `logs.db` from the archive into `/data` (`tar -xzf backups/<archive> logs.db`). Keep `.secret_key` as it is. Logs and settings changed since the backup are lost; a backup made without the logs (its manifest lists `omitted_tables`) brings back the settings, rules and history, with no logs.
- **Restore a copy of `/data` made before the upgrade.** Stop the container, put the old files back (`logs.db` and, if you copied them, `logs.db-wal` and `logs.db-shm`; delete any newer `-wal` and `-shm` files), move aside the day files (`logs-*-UTC.db`, with their `-wal` and `-shm`) that are not in your copy, then start the older version. Logs and settings changed after that copy was made are lost. Keep `.secret_key` with the database: the stored secrets can only be read with the key they were encrypted with.

LogShed 1.4.0 and later make that backup for you. With an older version, or with `AUTO_BACKUP_ON_MIGRATION=false`, take a copy of `/data` before an upgrade you might want to undo (see [Backing Up `/data`](backups.md#backing-up-data)). An upgrade that does not change the schema (a patch release such as 1.3.0 to 1.3.1) can be undone by switching the image tag back.
