"""
Background worker that mines log patterns from day files into logs.db.

Runs after ingest (like FTSIndexWorker), never on the ingest hot path. Reads
unmined rows from day files in chunks via log_store, clusters them per app with
DrainMiner, and writes templates plus hourly (pattern, hour, host, severity)
buckets into logs.db.
"""

import asyncio
import datetime
import logging
import sqlite3
import threading
from pathlib import Path
from typing import Optional, Union

from app.core.migrations import get_connection
from app.core.pattern_miner import (
    DEFAULT_CAP_PER_APP,
    DEFAULT_DEPTH,
    DEFAULT_SIMILARITY,
    DrainMiner,
    MAX_SAMPLE_CHARS,
)
from app.services import log_store

logger = logging.getLogger(__name__)

DEFAULT_BACKFILL_DAYS = 7

_active_pattern_worker: Optional["PatternWorker"] = None
# Serializes mining commits with prune/clear/relabel operations so stale pattern_ids cannot race FK deletes
_pattern_write_lock = threading.Lock()


def get_pattern_worker() -> Optional["PatternWorker"]:
    """Returns the currently active PatternWorker instance, if registered."""
    return _active_pattern_worker


def set_pattern_worker(worker: Optional["PatternWorker"]) -> None:
    """Sets the active PatternWorker instance."""
    global _active_pattern_worker
    _active_pattern_worker = worker


def notify_pattern_worker() -> None:
    """Wake the active PatternWorker when new logs are committed."""
    worker = _active_pattern_worker
    if worker is None:
        return
    try:
        worker.notify_new_logs()
    except Exception as exc:
        logger.debug(f"Pattern worker wake-up failed: {exc}")


def reset_active_miner() -> None:
    """Tell the active PatternWorker to reload its in-memory tree on its next pass."""
    worker = _active_pattern_worker
    if worker is not None:
        worker.mark_dirty()


def _has_pattern_tables(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'log_patterns'"
    ).fetchone()
    return row is not None


def hour_bucket(ts_iso: str) -> str:
    """Truncate a UTC ISO timestamp to its UTC hour bucket (YYYY-MM-DDTHH:00:00Z)."""
    if len(ts_iso) >= 13 and ts_iso[10] in ("T", " "):
        return f"{ts_iso[:10]}T{ts_iso[11:13]}:00:00Z"
    return ts_iso


def hydrate_miner(conn: sqlite3.Connection, miner: DrainMiner) -> None:
    """Populate a DrainMiner from the persisted log_patterns table."""
    miner.clear()
    if not _has_pattern_tables(conn):
        return
    rows = conn.execute(
        "SELECT id, app_name, template, is_overflow FROM log_patterns ORDER BY id ASC"
    ).fetchall()
    for pid, app_name, template, is_overflow in rows:
        miner.load_existing(int(pid), str(app_name or ""), str(template or ""), bool(is_overflow))


def _min_backfill_day(backfill_days: int) -> str:
    today = datetime.datetime.now(datetime.timezone.utc).date()
    return (today - datetime.timedelta(days=max(0, backfill_days))).isoformat()


def mine_pending_chunk(
    conn: sqlite3.Connection,
    miner: DrainMiner,
    batch_size: int = 2000,
    backfill_days: int = DEFAULT_BACKFILL_DAYS,
) -> int:
    """
    Mine up to ``batch_size`` unmined rows from the oldest day file within the backfill window.
    Returns the number of rows mined (0 when caught up).
    """
    if not _has_pattern_tables(conn):
        return 0

    min_day = _min_backfill_day(backfill_days)
    days = log_store.minable_days(conn, min_day)
    if not days:
        return 0

    state = {
        str(r[0]): int(r[1])
        for r in conn.execute("SELECT day, last_mined_id FROM pattern_miner_state").fetchall()
    }

    for day in days:
        after_id = state.get(day, 0)
        rows = log_store.read_unmined_batch(conn, day, after_id, batch_size)
        if not rows:
            continue

        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            # pattern_id -> [template_or_None, first_seen, last_seen, min_sev, delta_count]
            pat_updates: dict[int, list] = {}
            # (pattern_id, hour_utc, source_alias, severity) -> delta_count
            bucket_deltas: dict[tuple[int, str, str, int], int] = {}
            max_id = after_id

            for row_id, ts_iso, host, app, sev, msg in rows:
                if row_id > max_id:
                    max_id = row_id
                sample = msg[:MAX_SAMPLE_CHARS]

                def _allocate(a_name: str, tpl: str, is_over: bool) -> int:
                    cur = conn.execute(
                        """
                        INSERT INTO log_patterns
                            (app_name, template, sample_message, is_overflow, first_seen, last_seen, min_severity, total_count)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                        """,
                        (a_name, tpl, sample, 1 if is_over else 0, ts_iso, ts_iso, sev),
                    )
                    return int(cur.lastrowid)

                node, created, tpl_changed = miner.match_or_create(app, msg, allocate_id=_allocate)
                pid = node.pattern_id

                upd = pat_updates.get(pid)
                if upd is None:
                    pat_updates[pid] = [
                        node.template if tpl_changed else None,
                        ts_iso,
                        ts_iso,
                        sev,
                        1,
                    ]
                else:
                    if tpl_changed:
                        upd[0] = node.template
                    if ts_iso < upd[1]:
                        upd[1] = ts_iso
                    if ts_iso > upd[2]:
                        upd[2] = ts_iso
                    if sev < upd[3]:
                        upd[3] = sev
                    upd[4] += 1

                bkey = (pid, hour_bucket(ts_iso), host, sev)
                bucket_deltas[bkey] = bucket_deltas.get(bkey, 0) + 1

            conn.executemany(
                """
                UPDATE log_patterns
                SET template = COALESCE(?, template),
                    first_seen = CASE WHEN ? < first_seen THEN ? ELSE first_seen END,
                    last_seen = CASE WHEN ? > last_seen THEN ? ELSE last_seen END,
                    min_severity = MIN(min_severity, ?),
                    total_count = total_count + ?
                WHERE id = ?
                """,
                [
                    (tpl, fs, fs, ls, ls, ms, cnt, pid)
                    for pid, (tpl, fs, ls, ms, cnt) in pat_updates.items()
                ],
            )
            conn.executemany(
                """
                INSERT INTO log_pattern_buckets (pattern_id, hour_utc, source_alias, severity, count)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(pattern_id, hour_utc, source_alias, severity)
                DO UPDATE SET count = count + excluded.count
                """,
                [
                    (pid, hr, host, sev, cnt)
                    for (pid, hr, host, sev), cnt in bucket_deltas.items()
                ],
            )
            conn.execute(
                """
                INSERT INTO pattern_miner_state (day, last_mined_id)
                VALUES (?, ?)
                ON CONFLICT(day) DO UPDATE SET last_mined_id = excluded.last_mined_id
                """,
                (day, max_id),
            )
            conn.execute("COMMIT")
            return len(rows)
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
    return 0


def mine_pending_logs(
    db_path: Union[str, Path],
    batch_size: int = 5000,
    backfill_days: int = DEFAULT_BACKFILL_DAYS,
) -> int:
    """
    Synchronously mine all pending logs within the backfill window.
    Useful for tests and maintenance.
    """
    conn = get_connection(db_path)
    try:
        miner = DrainMiner()
        hydrate_miner(conn, miner)
        total = 0
        while True:
            mined = mine_pending_chunk(conn, miner, batch_size=batch_size, backfill_days=backfill_days)
            total += mined
            if mined == 0:
                break
        return total
    finally:
        conn.close()


def prune_patterns(conn: sqlite3.Connection, cutoff_iso: str) -> None:
    """Remove pattern buckets and miner state older than cutoff_iso, and drop orphaned patterns."""
    if not _has_pattern_tables(conn):
        return
    cutoff_hour = hour_bucket(cutoff_iso)
    cutoff_day = cutoff_iso[:10]
    with _pattern_write_lock:
        try:
            conn.execute("DELETE FROM log_pattern_buckets WHERE hour_utc < ?", (cutoff_hour,))
            conn.execute("DELETE FROM pattern_miner_state WHERE day < ?", (cutoff_day,))
            conn.execute(
                """
                DELETE FROM log_patterns
                WHERE id NOT IN (SELECT DISTINCT pattern_id FROM log_pattern_buckets)
                """
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        reset_active_miner()


def clear_all_patterns(conn: sqlite3.Connection) -> None:
    """Clear all mined patterns, buckets, and miner state (after delete_everything)."""
    if not _has_pattern_tables(conn):
        return
    with _pattern_write_lock:
        try:
            conn.execute("DELETE FROM log_pattern_buckets")
            conn.execute("DELETE FROM log_patterns")
            conn.execute("DELETE FROM pattern_miner_state")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        reset_active_miner()


def relabel_pattern_host_in_tx(conn: sqlite3.Connection, old_alias: str, new_alias: str) -> None:
    """Merge pattern bucket counts from old_alias into new_alias inside the caller's transaction."""
    if not old_alias or not new_alias or old_alias == new_alias or not _has_pattern_tables(conn):
        return
    conn.execute(
        """
        INSERT INTO log_pattern_buckets (pattern_id, hour_utc, source_alias, severity, count)
        SELECT pattern_id, hour_utc, ?, severity, count
        FROM log_pattern_buckets
        WHERE source_alias = ?
        ON CONFLICT(pattern_id, hour_utc, source_alias, severity)
        DO UPDATE SET count = count + excluded.count
        """,
        (new_alias, old_alias),
    )
    conn.execute("DELETE FROM log_pattern_buckets WHERE source_alias = ?", (old_alias,))


def relabel_pattern_host(conn: sqlite3.Connection, old_alias: str, new_alias: str) -> None:
    """Merge pattern bucket counts from old_alias into new_alias after a host rename."""
    if not old_alias or not new_alias or old_alias == new_alias or not _has_pattern_tables(conn):
        return
    with _pattern_write_lock:
        try:
            relabel_pattern_host_in_tx(conn, old_alias, new_alias)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


class PatternWorker:
    """
    Supervised background worker that mines unmined day-file rows into log_patterns
    and log_pattern_buckets. Woken by QueueConsumer on batch commit, with a polling fallback.
    """

    def __init__(
        self,
        db_path: Union[str, Path],
        batch_size: int = 2000,
        poll_interval: float = 1.0,
        backfill_days: int = DEFAULT_BACKFILL_DAYS,
        similarity: float = DEFAULT_SIMILARITY,
        depth: int = DEFAULT_DEPTH,
        cap_per_app: int = DEFAULT_CAP_PER_APP,
    ):
        self._db_path = Path(db_path)
        self._batch_size = batch_size
        self._poll_interval = poll_interval
        self._backfill_days = backfill_days
        self._miner = DrainMiner(similarity=similarity, depth=depth, cap_per_app=cap_per_app)
        self._hydrated = False
        self._running = False
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._paused = False
        self._pause_count = 0
        self._resume_event = asyncio.Event()
        self._resume_event.set()
        self._mine_lock = asyncio.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._conn: Optional[sqlite3.Connection] = None
        self._conn_lock = threading.Lock()
        set_pattern_worker(self)

    async def pause_mining(self) -> None:
        """Pause background mining, wait for any in-flight pass, and close the persistent connection."""
        self._pause_count += 1
        self._paused = True
        self._resume_event.clear()
        async with self._mine_lock:
            self.close()

    def resume_mining(self) -> None:
        """Resume background mining after a matching pause_mining() call."""
        if self._pause_count > 0:
            self._pause_count -= 1
        if self._pause_count == 0:
            self._paused = False
            self._resume_event.set()
            self.notify_new_logs()

    def _get_connection(self) -> sqlite3.Connection:
        with self._conn_lock:
            if self._conn is None:
                self._conn = get_connection(self._db_path)
            return self._conn

    def close(self) -> None:
        with self._conn_lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    def mark_dirty(self) -> None:
        """Force re-hydration of the in-memory Drain tree before the next mining pass."""
        self._hydrated = False

    def notify_new_logs(self) -> None:
        """Thread-safe signal that new logs were committed."""
        if self._loop and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self._wake_event.set)
            except RuntimeError:
                pass
        else:
            self._wake_event.set()

    def _mine_once_sync(self) -> int:
        with _pattern_write_lock:
            conn = self._get_connection()
            if not self._hydrated:
                hydrate_miner(conn, self._miner)
                self._hydrated = True
            try:
                return mine_pending_chunk(
                    conn,
                    self._miner,
                    batch_size=self._batch_size,
                    backfill_days=self._backfill_days,
                )
            except Exception:
                # Discard potentially uncommitted in-memory nodes so next pass re-hydrates cleanly
                self._hydrated = False
                raise

    async def _mine_pass(self) -> int:
        async with self._mine_lock:
            if self._paused or self._stop_event.is_set():
                return 0
            task = asyncio.create_task(asyncio.to_thread(self._mine_once_sync))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # Let the in-flight worker thread finish before releasing _mine_lock or closing _conn
                try:
                    await task
                except Exception:
                    pass
                raise

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._running = True
        logger.info("PatternWorker started")
        try:
            while not self._stop_event.is_set():
                if self._paused:
                    await self._resume_event.wait()
                    continue
                try:
                    mined = await self._mine_pass()
                    if mined >= self._batch_size:
                        await asyncio.sleep(0.01)
                        continue
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(f"PatternWorker pass failed: {exc}")

                self._wake_event.clear()
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=self._poll_interval)
                except asyncio.TimeoutError:
                    pass
        finally:
            self._running = False
            async with self._mine_lock:
                self.close()
            if get_pattern_worker() is self:
                set_pattern_worker(None)
            logger.info("PatternWorker stopped")

    async def stop(self) -> None:
        self._stop_event.set()
        self._resume_event.set()
        self._wake_event.set()
        async with self._mine_lock:
            self.close()
