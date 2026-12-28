"""
The file system under the database folder. SQLite in WAL mode needs file locking and shared
memory that network shares and FUSE file systems (an Unraid user share under /mnt/user among
them) do not reliably provide, so a database there can be corrupted. LogShed logs a warning at
each start when the folder is on one, and again every 24 hours while it runs (so the line does
not scroll out of view on an instance that runs for weeks); anything it cannot read gives no warning and no error.

Inside a container a bind mount reports its source's type: `fuse.shfs` for an Unraid user share,
`btrfs`, `xfs` or `zfs` for a cache pool or an exclusive share.
"""

import asyncio
import logging
import re
from pathlib import Path

logger = logging.getLogger(__name__)

MOUNTINFO = Path("/proc/self/mountinfo")
NETWORK_TYPES = frozenset({"nfs", "nfs4", "cifs", "smb3", "smbfs"})

# mountinfo writes space, tab, newline and backslash in paths as three octal digits (\040)
_OCTAL_ESCAPE = re.compile(r"\\([0-7]{3})")


def _unescape(field: str) -> str:
    return _OCTAL_ESCAPE.sub(lambda m: chr(int(m.group(1), 8)), field)


def parse_mountinfo(text: str) -> list[tuple[str, str]]:
    """
    (mount point, file system type) for each line of /proc/self/mountinfo, in its order. The
    mount point is the fifth field; the type is the field after the ` - ` that ends the optional
    fields. Raises ValueError on a line without them.
    """
    mounts = []
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split(" ")
        try:
            separator = fields.index("-", 6)
            mounts.append((_unescape(fields[4]), fields[separator + 1]))
        except (ValueError, IndexError):
            raise ValueError(f"unreadable mountinfo line: {line!r}") from None
    return mounts


def filesystem_type(path: str, mounts: list[tuple[str, str]]) -> str | None:
    """
    The type of the mount holding `path` (absolute, resolved): the longest mount point that is
    `path` or one of its parents. Of mounts on the same point the last listed is the one on top.
    """
    best_point, best_type = None, None
    for point, fstype in mounts:
        if path == point or path.startswith(point.rstrip("/") + "/"):
            if best_point is None or len(point) >= len(best_point):
                best_point, best_type = point, fstype
    return best_type


def warning_for(folder: Path, fstype: str | None) -> str | None:
    """The start-up warning for a data folder on `fstype`, or None when the type is safe."""
    if not fstype:
        return None
    advice = (
        "SQLite can corrupt its database on network and FUSE file systems: "
        f"keep {folder} on a local disk. See https://docs.logshed.dev/configuration/data-folder"
    )
    if fstype in NETWORK_TYPES:
        return f"The data folder {folder} is on a network share ({fstype}). {advice}"
    if fstype == "fuse.shfs":
        return (
            f"The data folder {folder} is on a fuse.shfs file system (an Unraid user share under /mnt/user). "
            "SQLite can corrupt its database on network and FUSE file systems: "
            f"map {folder} to /mnt/cache/appdata/logshed or another local disk. See https://docs.logshed.dev/configuration/data-folder"
        )
    if fstype in ("fuse", "fuseblk") or fstype.startswith("fuse."):
        return f"The data folder {folder} is on a {fstype} file system. {advice}"
    return None


def check_data_folder(folder: Path, mountinfo: Path | None = None) -> str | None:
    """
    Log a warning when `folder` is on a network share or a FUSE file system, and return it.
    Blocking (reads a file): call it in a thread from async code.
    """
    try:
        text = (mountinfo or MOUNTINFO).read_text(encoding="utf-8", errors="surrogateescape")
        fstype = filesystem_type(str(folder.resolve()), parse_mountinfo(text))
    except Exception as e:
        # Not Linux, or a mountinfo this code does not understand: say nothing to the user
        logger.debug(f"Could not tell which file system holds {folder}: {e}")
        return None
    message = warning_for(folder, fstype)
    if message:
        logger.warning(message)
    return message


class DataFolderReminder:
    """Repeats the check every INTERVAL seconds while LogShed runs (the start-up check comes first)."""

    INTERVAL = 24 * 60 * 60.0

    def __init__(self, folder: Path):
        self.folder = folder

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.INTERVAL)
            await asyncio.to_thread(check_data_folder, self.folder)
