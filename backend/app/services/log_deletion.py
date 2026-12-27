"""
Log deletion service for LogShed.

Provides targeted deletion of single log lines, multiple log lines,
application logs, host logs, and logs bounded by time ranges and criteria.
Coordinates with FTS5 index synchronization, iterative batch execution,
and storage metrics updates.
"""

import asyncio
import contextlib
import logging
import sqlite3
from pathlib import Path
from typing import Any, Optional, Union

from app.core.migrations import get_connection
from app.core.pipeline import wait_for_ingest_write
from app.models import LogDeleteRequest, LogEntry
from app.services import log_store
from app.services.log_query import LogFilter, row_to_log_entry
from app.services.operation_guard import OperationInProgressError, start_exclusive
from app.services.storage_metrics import note_logs_deleted

logger = logging.getLogger(__name__)


def deletion_log_filter(criteria: LogDeleteRequest) -> LogFilter:
    """The LogFilter of a delete request. Raises InvalidTimeBound for an unreadable from or to."""
    return LogFilter.parse(
        query=criteria.query,
        sources=criteria.sources,
        apps=criteria.apps,
        severity_max=criteria.severity_max,
        severities=criteria.severities,
        from_=criteria.from_,
        to=criteria.to,
        log_ids=criteria.log_ids,
    )


def checked_deletion_filter(criteria: LogDeleteRequest) -> LogFilter:
    """
    The LogFilter of a delete request, guarding against an unconstrained full-table wipe unless
    delete_all is explicitly True.

    Raises:
        InvalidTimeBound: an unreadable from or to (a ValueError).
        ValueError: if no criteria are provided and delete_all is False.
    """
    log_filter = deletion_log_filter(criteria)
    if log_filter.is_empty and not criteria.delete_all:
        raise ValueError("Deletion request must specify at least one filter criterion or set delete_all=True.")
    return log_filter


def count_matching_logs(db_path: Union[str, Path], criteria: LogDeleteRequest) -> int:
    """
    Count the number of logs matching the deletion criteria without modifying the database.
    Used for UI preview counters and safety confirmation dialogs.
    """
    log_filter = checked_deletion_filter(criteria)
    conn = get_connection(db_path)
    try:
        return log_store.count_matching(conn, log_filter)
    finally:
        conn.close()


def matching_logs_page(
    conn: sqlite3.Connection,
    criteria: LogDeleteRequest,
    limit: int,
    before: Optional[tuple[str, int]] = None,
) -> tuple[list[LogEntry], Optional[tuple[str, int]]]:
    """
    Up to limit of the logs a delete request matches, newest first, older than before (a
    (timestamp, id) position) when given, for the Log Deletion card's preview. The rows come from
    the same filter the count and the delete use. Returns the logs and where the next page starts
    (None when there are no more). Raises as checked_deletion_filter does.
    """
    log_filter = checked_deletion_filter(criteria)
    # One row more than shown tells whether there is a next page, without counting
    _count, rows = log_store.search(conn, log_filter, fetch=limit + 1, count_limit=0, before=before, include_raw=False)
    entries = [row_to_log_entry(row, include_raw=False) for row in rows[:limit]]
    next_before = (entries[-1].timestamp, entries[-1].id) if len(rows) > limit else None
    return entries, next_before


async def count_matching_logs_async(db_path: Union[str, Path], criteria: LogDeleteRequest) -> int:
    """Async wrapper executing count_matching_logs on a worker thread."""
    return await asyncio.to_thread(count_matching_logs, db_path, criteria)


def _deletes_everything(criteria: LogDeleteRequest) -> bool:
    """True when the request deletes all logs (delete_all with no filter). Reads no database."""
    if not criteria.delete_all:
        return False
    try:
        return deletion_log_filter(criteria).is_empty
    except ValueError:
        return False


def execute_delete_logs(
    db_path: Union[str, Path],
    criteria: LogDeleteRequest,
    batch_size: int = 5000,
    index_pending: bool = True,
) -> dict[str, Any]:
    """
    Execute deletion of matching logs in iterative chunks to avoid write-lock starvation.
    A filtered delete first drains pending FTS indexing, since a search-term delete matches only
    indexed rows.
    """
    db_path_obj = Path(db_path)

    total_deleted = 0
    log_filter = checked_deletion_filter(criteria)
    conn = get_connection(db_path_obj)
    try:
        cursor = conn.cursor()

        # Pre-drain unindexed logs so a search-term delete sees every matching row
        if index_pending and not log_filter.is_empty:
            from app.services.fts_indexer import index_pending_logs
            try:
                index_pending_logs(db_path_obj)
            except Exception as e:
                logger.warning(f"Failed to index pending logs prior to deletion: {e}")

        note_logs_deleted()
        try:
            if log_filter.is_empty:
                total_deleted = log_store.delete_everything(conn, batch_size, wait_for_ingest_write)
            else:
                total_deleted = log_store.delete(conn, log_filter, batch_size, wait_for_ingest_write)
        finally:
            note_logs_deleted()

        # Passive WAL checkpoint to commit changes
        try:
            cursor.execute("PRAGMA wal_checkpoint(PASSIVE);")
        except sqlite3.Error as e:
            logger.debug(f"WAL passive checkpoint notice after deletion: {e}")
    finally:
        conn.close()

    # Refresh storage metrics
    try:
        from app.services.storage_metrics import record_metrics
        record_metrics(db_path_obj)
    except Exception as e:
        logger.warning(f"Failed to record storage metrics after log deletion: {e}")

    logger.info(f"Log deletion completed: deleted {total_deleted} logs.")
    return {
        "status": "ok",
        "deleted_count": total_deleted,
        "message": f"Successfully deleted {total_deleted} log record{'s' if total_deleted != 1 else ''}.",
    }


async def execute_delete_logs_async(
    db_path: Union[str, Path],
    criteria: LogDeleteRequest,
    batch_size: int = 5000,
    index_pending: bool = True,
) -> dict[str, Any]:
    """
    Async wrapper executing execute_delete_logs on a worker thread. Deleting everything pauses
    the FTS indexer meanwhile, which would otherwise index the old rows about to be deleted.
    """
    from app.services.fts_indexer import get_fts_worker
    from app.services.pattern_worker import get_pattern_worker

    deletes_all = _deletes_everything(criteria)
    fts_worker = get_fts_worker() if deletes_all else None
    pattern_worker = get_pattern_worker() if deletes_all else None
    if fts_worker is not None:
        await fts_worker.pause_indexing()
    if pattern_worker is not None:
        await pattern_worker.pause_mining()
    try:
        result = await asyncio.to_thread(
            execute_delete_logs,
            db_path,
            criteria,
            batch_size=batch_size,
            index_pending=index_pending,
        )
    except (OSError, sqlite3.Error):
        # The batches deleted before the failure need the clean-up all the same
        start_day_file_cleaning(db_path)
        raise
    finally:
        if pattern_worker is not None:
            pattern_worker.resume_mining()
        if fts_worker is not None:
            fts_worker.resume_indexing()
    if result["deleted_count"] > 0:
        start_day_file_cleaning(db_path)
    return result


def clean_day_files(db_path: Union[str, Path]) -> list[str]:
    """
    After a delete: remove the deleted logs' text from the day files (log_store.remove_deleted_text),
    then compact the sealed ones it left sparse (log_store.compact_sparse_sealed_files). Returns the
    days changed.
    """
    db_path_obj = Path(db_path)
    conn = get_connection(db_path_obj)
    try:
        changed = set(log_store.remove_deleted_text(conn, wait_for_ingest_write))
        changed.update(log_store.compact_sparse_sealed_files(conn))
    finally:
        conn.close()
    if changed:
        try:
            from app.services.storage_metrics import record_metrics
            record_metrics(db_path_obj)
        except Exception as e:
            logger.warning(f"Failed to record storage metrics after cleaning day files: {e}")
    return sorted(changed)


# How often a clean-up waiting for another operation tries again
CLEAN_RETRY_SECONDS = 2.0
# The clean-up waiting for another operation to finish, if any
_waiting_clean: Optional["asyncio.Task[list[str]]"] = None


def _start_clean(db_path: Union[str, Path]) -> "asyncio.Future[list[str]]":
    return start_exclusive("clean-day-files", lambda: asyncio.to_thread(clean_day_files, db_path))


async def _clean_when_free(db_path: Union[str, Path]) -> list[str]:
    global _waiting_clean
    try:
        while True:
            await asyncio.sleep(CLEAN_RETRY_SECONDS)
            with contextlib.suppress(OperationInProgressError):
                running = _start_clean(db_path)
                break
    finally:
        # Before the work: a delete that arrives while it runs needs a clean-up of its own
        _waiting_clean = None
    return await running


def start_day_file_cleaning(db_path: Union[str, Path]) -> "asyncio.Future[list[str]]":
    """
    After a delete, clean the day files (clean_day_files) in the background, under the shared
    operation lock, so the delete's request does not wait for it and no prune, compaction or
    backup runs meanwhile. When one already runs (or the clean-up of an earlier delete, which may
    be past this delete's files), it starts once that has finished; one waiting clean-up serves
    every delete before it.
    """
    global _waiting_clean
    try:
        return _start_clean(db_path)
    except OperationInProgressError:
        if _waiting_clean is None or _waiting_clean.done():
            _waiting_clean = asyncio.ensure_future(_clean_when_free(db_path))
            _waiting_clean.add_done_callback(lambda t: t.cancelled() or t.exception())
        return _waiting_clean
