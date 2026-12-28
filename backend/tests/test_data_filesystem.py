"""
The start-up warning for a database folder on a network share or a FUSE file system: reading
/proc/self/mountinfo, picking the mount that holds the folder, and the warning's text.
"""

import asyncio
import logging
from pathlib import Path

import pytest

from app.core import data_filesystem as dfs
from tests.wait_helpers import stays_true, wait_until

ROOT = "22 1 0:21 / / rw,relatime - overlay overlay rw,lowerdir=/var/lib/docker/l1,upperdir=/u,workdir=/w"
CACHE_BIND = "1234 22 0:45 /appdata/logshed /data rw,noatime master:1 - btrfs /dev/nvme0n1p1 rw,space_cache=v2,subvolid=5,subvol=/"
USER_SHARE = "1235 22 0:50 /appdata/logshed /data rw,nosuid,nodev,noatime - fuse.shfs shfs rw,user_id=0,group_id=0,allow_other"
NFS4 = "1236 22 0:60 / /data rw,relatime shared:2 master:3 - nfs4 nas:/export/logshed rw,vers=4.2,rsize=1048576"
CIFS = "1237 22 0:61 / /data rw,relatime - cifs //nas/logshed rw,vers=3.1.1,cache=strict"


def _mountinfo(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "mountinfo"
    path.write_text("\n".join(lines) + "\n")
    return path


class TestParse:
    def test_mount_point_and_type_with_and_without_optional_fields(self):
        assert dfs.parse_mountinfo("\n".join([ROOT, CACHE_BIND, USER_SHARE, NFS4, CIFS])) == [
            ("/", "overlay"),
            ("/data", "btrfs"),
            ("/data", "fuse.shfs"),
            ("/data", "nfs4"),
            ("/data", "cifs"),
        ]

    def test_an_escaped_space_in_a_mount_point(self):
        line = r"40 22 0:50 /my\040share /mnt/my\040share rw - fuse.shfs shfs rw"
        assert dfs.parse_mountinfo(line) == [("/mnt/my share", "fuse.shfs")]

    def test_a_line_without_the_separator_is_an_error(self):
        with pytest.raises(ValueError):
            dfs.parse_mountinfo("22 1 0:21 / / rw,relatime overlay overlay rw")


class TestWhichMount:
    MOUNTS = [("/", "overlay"), ("/data", "btrfs"), ("/data/db", "nfs4"), ("/mnt/my share", "fuse.shfs")]

    @pytest.mark.parametrize("path, expected", [
        ("/data", "btrfs"),
        ("/data/logs.db.d", "btrfs"),
        ("/data/db", "nfs4"),
        ("/data/db/day", "nfs4"),
        # A shared prefix that is not a parent folder does not count
        ("/database", "overlay"),
        ("/data/dbx", "btrfs"),
        ("/mnt/my share/logshed", "fuse.shfs"),
        ("/srv", "overlay"),
    ])
    def test_the_longest_parent_mount_point_wins(self, path, expected):
        assert dfs.filesystem_type(path, self.MOUNTS) == expected

    def test_of_two_mounts_on_one_point_the_later_one_is_on_top(self):
        assert dfs.filesystem_type("/data", [("/", "overlay"), ("/data", "fuse.shfs"), ("/data", "xfs")]) == "xfs"


class TestWarningText:
    def test_an_unraid_user_share(self):
        assert dfs.warning_for(Path("/data"), "fuse.shfs") == (
            "The data folder /data is on a fuse.shfs file system (an Unraid user share under /mnt/user). "
            "SQLite can corrupt its database on network and FUSE file systems: "
            "map /data to /mnt/cache/appdata/logshed or another local disk. See https://docs.logshed.dev/configuration/data-folder"
        )

    @pytest.mark.parametrize("fstype", ["nfs", "nfs4", "cifs", "smb3", "smbfs"])
    def test_a_network_share(self, fstype):
        message = dfs.warning_for(Path("/data"), fstype)
        assert message.startswith(f"The data folder /data is on a network share ({fstype}). ")
        assert "keep /data on a local disk" in message and "Unraid" not in message

    @pytest.mark.parametrize("fstype", ["fuse", "fuseblk", "fuse.sshfs", "fuse.mergerfs"])
    def test_another_fuse_file_system(self, fstype):
        message = dfs.warning_for(Path("/data"), fstype)
        assert message.startswith(f"The data folder /data is on a {fstype} file system. SQLite can corrupt")
        assert "Unraid" not in message

    @pytest.mark.parametrize("fstype", ["btrfs", "xfs", "zfs", "ext4", "overlay", "tmpfs", "fusectl", None])
    def test_local_file_systems_get_no_warning(self, fstype):
        assert dfs.warning_for(Path("/data"), fstype) is None


class TestCheck:
    def test_a_folder_on_a_user_share_logs_one_warning(self, tmp_path, caplog):
        folder = tmp_path / "data"
        folder.mkdir()
        info = _mountinfo(tmp_path, ROOT, f"1235 22 0:50 /appdata/logshed {folder} rw - fuse.shfs shfs rw")
        with caplog.at_level(logging.WARNING, logger="app.core.data_filesystem"):
            message = dfs.check_data_folder(folder, info)
        assert message is not None and "fuse.shfs" in message
        assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [message]

    def test_the_folder_is_resolved_through_a_symlink(self, tmp_path):
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "link"
        link.symlink_to(real)
        info = _mountinfo(tmp_path, ROOT, f"1236 22 0:60 / {real} rw - nfs4 nas:/x rw")
        message = dfs.check_data_folder(link, info)
        # Found through the real path, and named as configured
        assert message.startswith(f"The data folder {link} is on a network share (nfs4).")

    def test_a_cache_pool_logs_nothing(self, tmp_path, caplog):
        info = _mountinfo(tmp_path, ROOT, f"1234 22 0:45 /appdata/logshed {tmp_path} rw - btrfs /dev/nvme0n1p1 rw")
        with caplog.at_level(logging.DEBUG, logger="app.core.data_filesystem"):
            assert dfs.check_data_folder(tmp_path, info) is None
        assert caplog.records == []

    def test_no_mountinfo_logs_no_warning_or_error(self, tmp_path, caplog):
        with caplog.at_level(logging.DEBUG, logger="app.core.data_filesystem"):
            assert dfs.check_data_folder(tmp_path, tmp_path / "missing") is None
        assert all(r.levelno < logging.WARNING for r in caplog.records)

    def test_an_unreadable_mountinfo_logs_no_warning_or_error(self, tmp_path, caplog):
        info = _mountinfo(tmp_path, "not a mountinfo line", f"1 22 0:50 / {tmp_path} rw - fuse.shfs shfs rw")
        with caplog.at_level(logging.DEBUG, logger="app.core.data_filesystem"):
            assert dfs.check_data_folder(tmp_path, info) is None
        assert all(r.levelno < logging.WARNING for r in caplog.records)


class TestReminder:
    async def _run(self, monkeypatch, folder, info, check):
        monkeypatch.setattr(dfs, "MOUNTINFO", info)
        monkeypatch.setattr(dfs.DataFolderReminder, "INTERVAL", 0.01)
        task = asyncio.create_task(dfs.DataFolderReminder(folder).run())
        try:
            await check()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    async def test_the_warning_repeats_while_the_folder_is_on_a_user_share(self, tmp_path, monkeypatch, caplog):
        info = _mountinfo(tmp_path, ROOT, f"1235 22 0:50 / {tmp_path} rw - fuse.shfs shfs rw")

        def warnings():
            return [r for r in caplog.records if r.levelno == logging.WARNING and "fuse.shfs" in r.getMessage()]

        async def check():
            await wait_until(lambda: len(warnings()) >= 3)

        with caplog.at_level(logging.WARNING, logger="app.core.data_filesystem"):
            await self._run(monkeypatch, tmp_path, info, check)

    async def test_nothing_repeats_on_a_local_disk(self, tmp_path, monkeypatch, caplog):
        info = _mountinfo(tmp_path, ROOT, f"1234 22 0:45 / {tmp_path} rw - btrfs /dev/nvme0n1p1 rw")
        results = []
        real_check = dfs.check_data_folder

        def counting_check(folder, mountinfo=None):
            results.append(real_check(folder, mountinfo))
            return results[-1]

        monkeypatch.setattr(dfs, "check_data_folder", counting_check)

        async def check():
            # The check runs again and again, and finds nothing to say
            await wait_until(lambda: len(results) >= 3)
            assert results[:3] == [None, None, None]
            await stays_true(lambda: not [r for r in caplog.records if r.levelno >= logging.WARNING], 0.1)

        with caplog.at_level(logging.WARNING, logger="app.core.data_filesystem"):
            await self._run(monkeypatch, tmp_path, info, check)
