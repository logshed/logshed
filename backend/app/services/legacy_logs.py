"""
The logs kept from before 1.4.0 (the legacy logs table in logs.db) at the upgrade to 2.0.0, which
no longer reads them where they are: the admin keeps them (copied into the day files, ids kept)
or deletes them, on the screen LogShed stops at (core/lifecycle.py, LEGACY_LOGS). Either way the
table goes, and logs.db is compacted.

A conversion records how far it got in a progress file beside the database
(``.legacy_logs_convert``) after each committed chunk. A stopped conversion (a restart, a crash,
a full disk) never carries on by itself: the screen comes back, and Keep them carries on from
there. Rows copied before the stop are skipped by id, so a chunk copied twice is stored once.
"""

import json
import logging
import os
import shutil
import sqlite3
import threading
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Union

from app.core.migrations import get_connection
from app.services import day_store, log_store

logger = logging.getLogger(__name__)

PROGRESS_NAME = ".legacy_logs_convert"
CHUNK_ROWS = 5000
# Left free beyond the estimate, as compaction asks (retention.check_vacuum_headroom)
SAFE_MARGIN_BYTES = 100 * 1024 * 1024

STAGE_CHOOSE = "choose"
STAGE_CONVERTING = "converting"
STAGE_DELETING = "deleting"
STAGE_SHRINKING = "shrinking"

# progress(stage, done, total)
Progress = Callable[[str, int, int], None]


class LegacyStopped(Exception):
    """The conversion stopped at a shutdown request, after its last committed chunk."""


@dataclass
class LegacyFigures:
    """What the screen shows: the logs, how far an earlier conversion got, and the space figures."""
    count: int
    oldest: Optional[str]
    newest: Optional[str]
    # Rows a stopped conversion copied already (0 when none ran)
    converted: int
    # Bytes Keep them needs free (the copies not made yet, and the compaction after), and Delete them
    keep_needed_bytes: int
    delete_needed_bytes: int
    free_bytes: int


def progress_path(db_path: Union[str, Path]) -> Path:
    return Path(db_path).parent / PROGRESS_NAME


def read_progress(db_path: Union[str, Path]) -> dict[str, Any]:
    """The progress file ({"last_id", "done", "total"}), or {} when there is none or it cannot be read."""
    try:
        data = json.loads(progress_path(db_path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.warning(f"Could not read how far the conversion of logs from before 1.4.0 got ({e}); it starts again.")
        return {}
    return data if isinstance(data, dict) else {}


def _write_progress(db_path: Union[str, Path], progress: dict[str, Any]) -> None:
    path = progress_path(db_path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(progress), encoding="utf-8")
    os.replace(tmp, path)


def _matching_progress(db_path: Union[str, Path], summary: log_store.LegacySummary) -> dict[str, Any]:
    """The progress file when it belongs to this table ({} for one left beside a table restored from a backup)."""
    state = read_progress(db_path)
    if int(state.get("total") or 0) != summary.count or int(state.get("top_id") or 0) != summary.max_id:
        return {}
    return state


def clear_progress(db_path: Union[str, Path]) -> None:
    try:
        progress_path(db_path).unlink()
    except FileNotFoundError:
        pass


def pending(db_path: Union[str, Path]) -> bool:
    """
    True when logs.db still holds legacy logs, so LogShed stops at the screen. An empty legacy
    table is dropped here (and logs.db compacted), and a progress file left by a finished run goes.
    """
    with closing(get_connection(db_path)) as conn:
        if not day_store.has_catalogue(conn) or not day_store.has_legacy_table(conn):
            clear_progress(db_path)
            return False
        if log_store.drop_empty_legacy(conn):
            logger.info("The table of logs from before 1.4.0 was empty, so it is dropped.")
            _shrink(conn, db_path)
            clear_progress(db_path)
            return False
    return True


def figures(db_path: Union[str, Path]) -> Optional[LegacyFigures]:
    """The screen's figures, or None when there are no legacy logs (any more)."""
    from app.core import backup as db_backup
    from app.services.retention import get_db_live_bytes

    db_path = Path(db_path)
    with closing(get_connection(db_path)) as conn:
        summary = log_store.legacy_summary(conn)
    if summary is None or summary.count == 0:
        return None
    converted = min(int(_matching_progress(db_path, summary).get("done") or 0), summary.count)
    live = get_db_live_bytes(db_path)
    rest = db_backup._size_without_logs(db_path, db_backup.LOG_TABLES)
    legacy_bytes = max(live - rest, 0)
    # Compaction copies what stays in logs.db to a temporary file, then writes it again in the WAL
    shrink = 2 * rest + SAFE_MARGIN_BYTES
    copies_left = legacy_bytes * (summary.count - converted) // summary.count
    return LegacyFigures(
        count=summary.count,
        oldest=summary.oldest,
        newest=summary.newest,
        converted=converted,
        keep_needed_bytes=copies_left + shrink,
        delete_needed_bytes=shrink,
        free_bytes=shutil.disk_usage(db_path.parent).free,
    )


def convert(
    db_path: Union[str, Path], progress: Progress, cancel: threading.Event, chunk_rows: Optional[int] = None
) -> None:
    """
    Keep them: copy every legacy row into the day files a chunk at a time, carrying on from the
    progress file, then drop the legacy table, compact logs.db and seal the finished days.
    Raises LegacyStopped when cancel is set between chunks.
    """
    db_path = Path(db_path)
    with closing(get_connection(db_path)) as conn:
        summary = log_store.legacy_summary(conn)
        if summary is None:
            clear_progress(db_path)
            return
        state = _matching_progress(db_path, summary)
        last_id = int(state.get("last_id") or 0)
        done = int(state.get("done") or 0)
        total = summary.count
        if done:
            logger.info(f"Carrying on with the conversion of logs from before 1.4.0 at {done:,} of {total:,}.")
        else:
            logger.info(f"Converting {total:,} logs from before 1.4.0 into the daily log files.")
        progress(STAGE_CONVERTING, done, total)
        for attempt in (1, 2):
            while True:
                if cancel.is_set():
                    raise LegacyStopped()
                read, last_id = log_store.convert_legacy_chunk(conn, last_id, chunk_rows or CHUNK_ROWS)
                if not read:
                    break
                done = min(done + read, total)
                _write_progress(db_path, {"last_id": last_id, "done": done, "total": total, "top_id": summary.max_id})
                progress(STAGE_CONVERTING, done, total)
            # The progress file only says where to start: the table goes only once the day files,
            # written to disk, hold every row (a progress file ahead of them, after a power loss or
            # beside a restored table, would otherwise drop rows that were never copied)
            held = log_store.legacy_copies_on_disk(conn, summary.max_id)
            if held >= total:
                break
            if attempt == 2:
                raise RuntimeError(f"Only {held:,} of {total:,} logs from before 1.4.0 reached the daily log files")
            logger.warning(
                f"The daily log files hold {held:,} of {total:,} logs from before 1.4.0; copying them all again."
            )
            clear_progress(db_path)
            last_id, done = 0, 0
            progress(STAGE_CONVERTING, done, total)
        progress(STAGE_SHRINKING, 0, 0)
        log_store.drop_legacy(conn)
        clear_progress(db_path)
        _after_drop(conn, db_path)
        try:
            sealed = day_store.seal_finished_days(conn)
        except Exception as e:
            sealed = []
            logger.warning(f"The converted days are sealed later, not now ({e}).")
        logger.info(
            f"Converted {total:,} logs from before 1.4.0 into the daily log files ({len(sealed)} days sealed), "
            "and dropped their old table."
        )


def delete(db_path: Union[str, Path], progress: Progress) -> None:
    """Delete them: drop the legacy table, with any copies a stopped conversion made, and compact logs.db."""
    db_path = Path(db_path)
    with closing(get_connection(db_path)) as conn:
        summary = log_store.legacy_summary(conn)
        if summary is None:
            clear_progress(db_path)
            return
        progress(STAGE_DELETING, 0, 0)
        # First, so a Delete stopped part way never leaves a progress file that tells Keep them to
        # skip rows whose copies are already gone
        clear_progress(db_path)
        # A stopped conversion may have copied rows (even before its first progress write)
        copies = log_store.delete_converted_legacy(conn, summary.max_id, lambda: None)
        if copies:
            logger.info(f"Deleted the {copies:,} copies of them a stopped conversion had made.")
        log_store.drop_legacy(conn)
        progress(STAGE_SHRINKING, 0, 0)
        _after_drop(conn, db_path)
        logger.warning(f"Deleted {summary.count:,} logs from before 1.4.0, as chosen on the start-up screen.")


def _after_drop(conn: sqlite3.Connection, db_path: Path) -> None:
    """Compact logs.db once the legacy table is gone. A failure only warns: the choice is done, so LogShed starts."""
    try:
        _shrink(conn, db_path)
    except Exception as e:
        logger.warning(f"logs.db is not compacted after dropping the logs from before 1.4.0 ({e}); the space is reused.")


def _shrink(conn: sqlite3.Connection, db_path: Path) -> None:
    """Compact logs.db once the legacy table is gone; with too little room it is left for later (the space is reused)."""
    from app.services.retention import InsufficientDiskSpaceError, check_vacuum_headroom

    try:
        check_vacuum_headroom(db_path)
    except InsufficientDiskSpaceError as e:
        logger.warning(f"logs.db is not compacted after dropping the logs from before 1.4.0: {e}")
        return
    except OSError:
        pass
    if conn.in_transaction:
        conn.commit()
    conn.execute("VACUUM")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
