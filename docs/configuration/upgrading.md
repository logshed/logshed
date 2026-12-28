# Upgrading and going back

Most upgrades need nothing from you: get the new image and start the container, as described in [Updating](../install.md#updating). If your image tag is a version number, change it to the new version first. This page covers what to do first if you might want to go back, and what to do when an upgrade stops, asks about old logs, or has to be undone.

## Before you upgrade

**Note the version you run now**, for example `v1.5.3`. It is under **About LogShed** in **Settings > Application**. You need it if you want to go back: the image tag `latest`, which the [install page](../install.md) uses, does not say which version you had.

LogShed backs up the database before an upgrade that changes it. When you upgrade from 1.3.x or later, **that backup holds your settings, rules and history, but no logs**. If you go back with it, you lose the logs.

To be able to go back with your logs, do one of these before you upgrade:

- On 1.4.0 or later, select **Create backup now** on the **Storage** page. This backup includes the logs.
- On any version, stop the container and [copy the whole `/data` folder](backups.md#backing-up-data). Always do this on versions before 1.4.0, or if you turned backups before upgrades off.

During the upgrade the web interface shows the progress, and LogShed receives no logs. Do not restart the container until it has finished.

**After an upgrade to 2.0.0**, a drop rule may no longer match new logs if it was made from a log pattern, or if its text looks for a time or level at the start of a line. LogShed marks only the first kind. See [rules that no longer match](../rules/drop-rules.md#after-upgrading-to-200-rules-that-no-longer-match).

<a id="recovery-mode"></a>

## If an upgrade stops (recovery mode)

If the backup or a step of the upgrade fails, LogShed stops in recovery mode. It receives no logs until you act, and restarting the container does not help: it comes back to the same screen. The step that failed has been rolled back, so the database is not left half changed.

You get one notification on every enabled notification target. Open the web interface and sign in. The screen shows the error, the free disk space and how much a backup needs, and a download link for the backup if one was made. Then choose one of these:

- **Retry the upgrade**, after you fixed the cause. Most often that is too little disk space. If the backup is already made and the database has not changed, it is used again.
- **Upgrade without a backup**, if the disk has no room for one. Copy `/data` to another disk first: without that copy you cannot go back.
- **Go back to the version you ran before.** What to do depends on what the screen says about your database:
  - **Your database is unchanged:** [set the image tag to the older version](#set-the-image-tag-to-the-older-version) and start the container. That is all.
  - **Your database now matches** a newer version: some steps finished, so the old version cannot run on it. [Restore the backup](backups.md#restoring-a-backup) made before the upgrade, then start the old version.

If a newer release fixes the problem, [update](../install.md#updating) to that release. If your image tag is a version number, change it first. LogShed tries the upgrade again by itself.

For monitoring: in recovery mode `/api/health` answers `200` with `"status": "migration_failed"`, and other API requests get `503`. During an upgrade the status is `"upgrading"`.

## Logs from before 1.4.0

LogShed 1.4.0 changed how logs are stored, and left the older ones where they were. LogShed 2.0.0 can no longer read them there. If you still have any when you upgrade to 2.0.0, it stops, sends a notification to every enabled notification target, and asks what to do with them. **It receives no logs until you choose.**

You have such logs only if you are updating from 1.3.x or older now, or did so more recently than your retention (14 days unless you changed it).

> [!WARNING]
> The backup made before an upgrade from 1.3.x or later does not hold these logs. If you want a copy, stop the container and [copy `/data`](backups.md#backing-up-data) before you choose.

Open the web interface, sign in and choose:

- **Keep them** (recommended) copies them into the daily log files, then starts LogShed. The old ones are removed only once every log has been copied.
- **Delete them** removes them for good, after you confirm, then starts LogShed. It needs only a little free space, so it also works on a nearly full disk.

The screen shows how much free space each choice needs. If there is too little, its button is disabled: free some space, then select **Check again**.

What to expect with **Keep them**:

- It needs about as much free disk space as the old logs take up.
- Do not restart the container while it runs. If it stops anyway (a restart, a crash, a full disk), no logs are lost. The screen comes back and shows how far it got: select **Keep them** again to carry on from there. It does not carry on by itself.
- Each log keeps its time, host, app, severity and message. Logs that came in through the HTTP ingest API are shown as syslog afterwards, because the old format did not mark them.

Afterwards LogShed shrinks `logs.db`. If that fails, it starts anyway, logs a warning and tries again at its next start. You can also reclaim the space with `POST /api/v1/system/vacuum`, using an API token that has the `system:write` scope.

For monitoring: while LogShed waits for your choice, `/api/health` answers `200` with `"status": "legacy_logs"`, and other API requests get `503`.

## Going back to an older version

If the upgrade did not change the database, as with most patch releases (1.3.0 to 1.3.1, for example), [set the image tag to the older version](#set-the-image-tag-to-the-older-version) and start the container.

If it did, changing the tag is not enough. This is the case between 1.2.x, 1.3.x, 1.4.x, 1.5.x and 2.0.0. **Never start 1.3.0 or older on an upgraded database:** those versions do not check, and can damage it. From 1.3.1 on, the older version refuses to start, and `docker logs` shows an error like this:

```
The database at /data/logs.db was upgraded by a newer version of LogShed (schema 4); this version understands schema 3 at most. LogShed will not start, ...
```

The container may restart in a loop and repeat the error. Your data is safe: LogShed changes nothing in the database while it does this. Choose one way out:

1. **Start the newer version again.** Set the image tag back to it. All your data is still there.
2. **Restore a backup made before the upgrade.** Follow [Restoring a backup](backups.md#restoring-a-backup): run the restore with the **newer** image, then start the older version.
   - The automatic backup (`logshed-backup-upgrade-...`) brings back settings, rules and history. If its name contains `-settings-`, it brings back **no logs**.
   - A backup you made with **Create backup now** before the upgrade brings back the logs too.
3. **Restore your own copy of `/data`** made before the upgrade. Follow [Restoring a copy of `/data`](backups.md#restoring-a-copy-of-data).

With 2 and 3, settings changed and logs received after the backup or copy was made are lost to the older version. Keep `.secret_key` with the database: without it, the stored passwords and keys cannot be read.

### Set the image tag to the older version

If the upgrade changed the database, restore a backup or your copy of `/data` **before** you start the older version, as described above.

In your Compose file or Unraid template, put the version you ran before in place of `latest` or the newer version, for example `ghcr.io/logshed/logshed:1.5.3`. Leave out the `v` that **About LogShed** shows. Then recreate the container: `docker compose up -d`, or **Apply** on Unraid. While the tag is a version number, LogShed stays on that version: put `latest` back when you want updates again.

If you did not note the version, look at the file names in `/data/backups/`:

- **The automatic backup** shows the release line. `upgrade-1.5-to-2.0.0` means you ran a 1.5 release: the tag `1.5` gives you the newest of them. Use only a file whose name has the version you are leaving after `-to-`. Any other is from an earlier upgrade, and points to a version that is too old.
- **A manual or scheduled backup** shows the exact version you ran when it was made, such as `manual-1.5.3`. Use the newest one from before the upgrade.

There is no automatic backup if the upgrade did not change the database, if you turned backups before upgrades off, or if you chose **Upgrade without a backup**. LogShed also deletes automatic and manual backups after 30 days.
