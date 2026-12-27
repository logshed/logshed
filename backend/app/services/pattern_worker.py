"""
Background worker that mines log patterns from day files into logs.db.

Runs after ingest (like FTSIndexWorker), never on the ingest hot path. Reads
unmined rows from day files in chunks via log_store, clusters them per app with
DrainMiner, and writes templates, (pattern, day file, 15-minute slot, host, severity)
buckets and per-host first-seen rows into logs.db.
"""

import asyncio
import contextlib
import datetime
import json
import logging
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Awaitable, Callable, Collection, Iterator, Optional, Union

from app.core.migrations import get_connection
from app.core.pattern_miner import (
    DEFAULT_CAP_PER_APP,
    DEFAULT_DEPTH,
    DEFAULT_SIMILARITY,
    DrainMiner,
    MAX_SAMPLE_CHARS,
)
from app.core.day_files import join_raw
from app.services import log_store

logger = logging.getLogger(__name__)

DEFAULT_BACKFILL_DAYS = 7

_active_pattern_worker: Optional["PatternWorker"] = None
# Serializes mining commits with prune/clear/relabel operations so stale pattern_ids cannot race FK deletes
_pattern_write_lock = threading.Lock()


# Counted up after each commit that creates, widens or deletes patterns, so the matchers built from
# stored templates (pattern_membership) know to rebuild
_pattern_generation = 0
_generation_lock = threading.Lock()


def pattern_generation() -> int:
    """The current pattern generation (see _pattern_generation)."""
    return _pattern_generation


def _bump_pattern_generation() -> None:
    global _pattern_generation
    with _generation_lock:
        _pattern_generation += 1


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


SLOT_SECONDS = 900
SLOTS_PER_HOUR = 4
_SLOT_US = SLOT_SECONDS * 1_000_000
# Days whose file is at least this many days old have their 15-minute slots folded into hours
HOURLY_AFTER_DAYS = 2
BASELINE_KEY = "baseline_complete_at"
# Set while days reset by remine_days are not mined again yet: their patterns have no buckets for
# a while, and the prune must not take them for patterns whose logs are gone
REMINE_KEY = "remine_pending"
# Most rows the prune deletes in one transaction when it forgets hosts
FORGET_BATCH = 5000

# How long after a try to empty the WAL of logs.db, while a reader holds it, the worker tries again
WAL_RETRY_SECONDS = 1.0
# The days (JSON list) remine_days has still to reset: kept in the database, so the worker finishes
# them when LogShed stopped, or a write failed, part way
RESET_DAYS_KEY = "remine_reset_days"
# The days (JSON list) a delete is taking logs from (noting_changed_days). One that no running delete
# holds was left by a stop part way: the worker mines it again
CHANGING_DAYS_KEY = "changing_days"
# How many running deletes hold each of those days (guarded by _pattern_write_lock)
_changing_days: Counter[str] = Counter()
# Those of them a delete failed on, so another delete that ends well does not clear their note (same guard)
_unfinished_days: set[str] = set()


def day_number(day: str) -> int:
    """Days since 1970-01-01 of a day file's day (YYYY-MM-DD)."""
    return datetime.date.fromisoformat(day).toordinal() - _EPOCH_ORDINAL


_EPOCH_ORDINAL = datetime.date(1970, 1, 1).toordinal()


def slot_of(ts_us: int) -> int:
    """The 15-minute slot (quarter-hours since 1970, UTC) of a time in microseconds."""
    return ts_us // _SLOT_US


def hour_slot(slot: int) -> int:
    """The first 15-minute slot of the hour that slot is in."""
    return slot - slot % SLOTS_PER_HOUR


@contextlib.contextmanager
def _write_step(conn: sqlite3.Connection) -> Iterator[None]:
    """One short transaction on logs.db, committed at the end or rolled back as a whole."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _rest_after(started: float) -> None:
    """Rest as long as the step begun at started (monotonic) took, so other writers get logs.db in between."""
    time.sleep(max(0.01, time.monotonic() - started))


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _iso_seconds(ts_iso: str) -> float:
    try:
        return datetime.datetime.fromisoformat(ts_iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def hydrate_miner(conn: sqlite3.Connection, miner: DrainMiner) -> None:
    """Populate a DrainMiner from the persisted log_patterns table."""
    miner.clear()
    if not _has_pattern_tables(conn):
        return
    rows = conn.execute(
        "SELECT id, app_name, template, is_overflow, last_seen FROM log_patterns ORDER BY id ASC"
    ).fetchall()
    for pid, app_name, template, is_overflow, last_seen in rows:
        miner.load_existing(
            int(pid), str(app_name or ""), str(template or ""), bool(is_overflow), _iso_seconds(str(last_seen or ""))
        )


def _min_backfill_day(backfill_days: int) -> str:
    today = datetime.datetime.now(datetime.timezone.utc).date()
    return (today - datetime.timedelta(days=max(0, backfill_days))).isoformat()


def _source_ids(conn: sqlite3.Connection, keys: set[tuple[str, str]]) -> dict[tuple[str, str], int]:
    """The pattern_sources id of each (host name, address), made where missing."""
    conn.executemany("INSERT OR IGNORE INTO pattern_sources (name, source_ip) VALUES (?, ?)", list(keys))
    ids: dict[tuple[str, str], int] = {}
    for name, ip in keys:
        row = conn.execute("SELECT id FROM pattern_sources WHERE name = ? AND source_ip = ?", (name, ip)).fetchone()
        ids[(name, ip)] = int(row[0])
    return ids


def baseline_complete_at(conn: sqlite3.Connection) -> Optional[str]:
    """
    When the miner last caught up with every day in its backfill window (UTC ISO), or None while it
    has not since the patterns were last cleared or restored. Patterns and host rows created
    before it are the baseline, not new.
    """
    if not _has_pattern_tables(conn):
        return None
    row = conn.execute("SELECT value FROM pattern_miner_info WHERE key = ?", (BASELINE_KEY,)).fetchone()
    return str(row[0]) if row else None


def _note_baseline(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO pattern_miner_info (key, value) VALUES (?, ?)", (BASELINE_KEY, _utc_now_iso())
    )
    conn.commit()


def mine_pending_chunk(
    conn: sqlite3.Connection,
    miner: DrainMiner,
    batch_size: int = 2000,
    backfill_days: int = DEFAULT_BACKFILL_DAYS,
    created_ids: Optional[list[int]] = None,
    on_dropped: Optional[Callable[[], None]] = None,
) -> int:
    """
    Mine up to ``batch_size`` unmined rows: from the newest day file first, so live logs are never
    held back, then from the oldest ones within the backfill window (or older, when their patterns
    are being mined again: they have a pattern_miner_state row). Returns the number of rows mined.
    Fewer than batch_size means it caught up, which also notes the baseline and ends a re-mine:
    under steady ingest no call would ever find nothing to mine.
    created_ids: the ids of the patterns the chunk made are added to it once the chunk is committed.
    on_dropped: called after patterns whose every log was deleted went, to empty the WAL of logs.db
    (by default it is tried once here).
    """
    if not _has_pattern_tables(conn):
        return 0

    state = {
        str(r[0]): (int(r[1]), bool(r[2]))
        for r in conn.execute("SELECT day, last_mined_id, hourly FROM pattern_miner_state").fetchall()
    }
    days = log_store.minable_days(conn, _min_backfill_day(backfill_days), state.keys())
    days = days[-1:] + days[:-1]

    mined = 0
    for day in days:
        after_id, hourly = state.get(day, (0, False))
        rows = log_store.read_unmined_batch(conn, day, after_id, batch_size - mined)
        if not rows:
            continue

        if conn.in_transaction:
            conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            now_iso = _utc_now_iso()
            day_num = day_number(day)
            source_ids = _source_ids(conn, {(r[3], r[4]) for r in rows})
            # The badge marker of severity-rule rewrites (rewritten_mask): only rows of a host and
            # app an enabled rule names are parsed again
            from app.services.severity_rules import get_severity_filter, rewritten_from

            severity_filter = get_severity_filter()
            # pattern_id -> [template_or_None, first_seen, last_seen, min_sev, delta_count, sample]
            pat_updates: dict[int, list] = {}
            # (pattern_id, slot, source_id, severity) -> delta_count
            bucket_deltas: dict[tuple[int, int, int, int], int] = {}
            # (pattern_id, slot, source_id, severity) -> bits of the severities rewritten from
            bucket_masks: dict[tuple[int, int, int, int], int] = {}
            # (pattern_id, source_id) -> first_seen
            host_first: dict[tuple[int, int], str] = {}
            max_id = after_id
            templates_changed = False
            made: list[int] = []

            for row_id, ts_us, ts_iso, host, ip, app, sev, msg, raw, raw_kind, kind in rows:
                if row_id > max_id:
                    max_id = row_id
                sample = msg[:MAX_SAMPLE_CHARS]

                def _allocate(a_name: str, tpl: str, is_over: bool) -> int:
                    cur = conn.execute(
                        """
                        INSERT INTO log_patterns
                            (app_name, template, sample_message, is_overflow, first_seen, last_seen,
                             min_severity, total_count, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                        """,
                        (a_name, tpl, sample, 1 if is_over else 0, ts_iso, ts_iso, sev, now_iso),
                    )
                    # The app's first pattern starts its warm-up (pattern_novelty); kept through
                    # prunes, so an app that comes back is not warmed up again
                    conn.execute(
                        "INSERT OR IGNORE INTO pattern_apps (app_name, first_created_at) VALUES (?, ?)",
                        (a_name, now_iso),
                    )
                    made.append(int(cur.lastrowid))
                    return int(cur.lastrowid)

                node, created, tpl_changed = miner.match_or_create(
                    app, msg, allocate_id=_allocate, seen_s=ts_us / 1_000_000
                )
                templates_changed = templates_changed or created or tpl_changed
                pid = node.pattern_id

                upd = pat_updates.get(pid)
                if upd is None:
                    pat_updates[pid] = [node.template if tpl_changed else None, ts_iso, ts_iso, sev, 1, sample]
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

                sid = source_ids[(host, ip)]
                slot = slot_of(ts_us)
                if hourly:
                    slot = hour_slot(slot)
                bkey = (pid, slot, sid, sev)
                bucket_deltas[bkey] = bucket_deltas.get(bkey, 0) + 1
                sent = rewritten_from(
                    severity_filter, host or None, ip or None, app or None, msg,
                    lambda m=msg, r=raw, k=raw_kind: join_raw(m, r, k), kind, sev,
                )
                if sent is not None and 0 <= sent <= 7:
                    bucket_masks[bkey] = bucket_masks.get(bkey, 0) | (1 << sent)
                hkey = (pid, sid)
                if hkey not in host_first or ts_iso < host_first[hkey]:
                    host_first[hkey] = ts_iso

            conn.executemany(
                """
                UPDATE log_patterns
                SET template = COALESCE(?, template),
                    first_seen = CASE WHEN ? < first_seen THEN ? ELSE first_seen END,
                    last_seen = CASE WHEN ? > last_seen THEN ? ELSE last_seen END,
                    min_severity = MIN(min_severity, ?),
                    total_count = total_count + ?,
                    -- Empty once its log was deleted (forgetting_samples): this log takes its place
                    sample_message = CASE WHEN sample_message = '' THEN ? ELSE sample_message END
                WHERE id = ?
                """,
                [(tpl, fs, fs, ls, ls, ms, cnt, smp, pid) for pid, (tpl, fs, ls, ms, cnt, smp) in pat_updates.items()],
            )
            conn.executemany(
                """
                INSERT INTO log_pattern_buckets (pattern_id, day, slot, source_id, severity, count, rewritten_mask)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(pattern_id, day, slot, source_id, severity)
                DO UPDATE SET count = count + excluded.count, rewritten_mask = rewritten_mask | excluded.rewritten_mask
                """,
                [
                    (pid, day_num, slot, sid, sev, cnt, bucket_masks.get((pid, slot, sid, sev), 0))
                    for (pid, slot, sid, sev), cnt in bucket_deltas.items()
                ],
            )
            conn.executemany(
                """
                INSERT INTO log_pattern_sources (pattern_id, source_id, first_seen, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(pattern_id, source_id)
                DO UPDATE SET first_seen = MIN(first_seen, excluded.first_seen)
                """,
                [(pid, sid, fs, now_iso) for (pid, sid), fs in host_first.items()],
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
            if templates_changed:
                _bump_pattern_generation()
            if created_ids is not None:
                created_ids.extend(made)
            mined += len(rows)
            if mined >= batch_size:
                return mined
        except BaseException:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
    if days_to_reset(conn):
        # Not caught up: these days are mined again once they are reset
        return mined
    if baseline_complete_at(conn) is None:
        _note_baseline(conn)
    if _remine_pending(conn):
        # A pattern whose every log was deleted goes now: its template can hold words of the last one
        with _write_step(conn):
            conn.execute("DELETE FROM pattern_miner_info WHERE key = ?", (REMINE_KEY,))
            dropped = _drop_unused_patterns(conn)
        if dropped:
            hydrate_miner(conn, miner)
            _bump_pattern_generation()
            if on_dropped is not None:
                on_dropped()
            else:
                log_store.empty_main_wal(conn, tries=1)
    return mined


def _drop_unused_patterns(conn: sqlite3.Connection) -> int:
    """Delete the patterns with no bucket left (inside the caller's transaction); returns how many."""
    return conn.execute(
        "DELETE FROM log_patterns WHERE NOT EXISTS"
        " (SELECT 1 FROM log_pattern_buckets b WHERE b.pattern_id = log_patterns.id)"
    ).rowcount


@contextlib.contextmanager
def forgetting_samples(conn: sqlite3.Connection, messages: Collection[str]) -> Iterator[None]:
    """
    Around the delete of logs whose messages start with these texts (their first MAX_SAMPLE_CHARS,
    as SQLite's substr gives them): first clear the sample of every pattern that shows one, so
    logs.db keeps no deleted message. The next log mined into the pattern becomes its sample.

    The lock the worker holds for a whole chunk is kept until the logs are deleted, so a chunk
    cannot store one of them as a sample in between; the samples are cleared first, so a stop in
    between loses a sample rather than keeping a deleted message.
    """
    if not _has_pattern_tables(conn):
        yield
        return
    with _pattern_write_lock:
        held = [
            (r[0],)
            for r in conn.execute(
                "SELECT id, substr(sample_message, 1, ?) FROM log_patterns WHERE sample_message != ''", (MAX_SAMPLE_CHARS,)
            )
            if r[1] in messages
        ]
        if held:
            with _write_step(conn):
                conn.executemany("UPDATE log_patterns SET sample_message = '' WHERE id = ?", held)
        yield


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
        _take_up_changed_days(conn)
        while _reset_next_day(conn):
            pass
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


# No index serves log_pattern_buckets by day alone, so a statement filtered on the day reads the whole
# table. Its primary key starts (pattern_id, day): the statements on one day look the day up under
# each pattern instead.


def _forget_day(conn: sqlite3.Connection, day: str) -> None:
    """Delete the buckets and miner state of this day file (inside the caller's transaction)."""
    _delete_day_buckets(conn, day_number(day))
    conn.execute("DELETE FROM pattern_miner_state WHERE day = ?", (day,))


def _delete_day_buckets(conn: sqlite3.Connection, day_num: int, and_where: str = "") -> None:
    conn.execute(
        f"DELETE FROM log_pattern_buckets WHERE pattern_id IN (SELECT id FROM log_patterns) AND day = ?{and_where}",
        (day_num,),
    )


def prune_patterns(conn: sqlite3.Connection, expired_days: Collection[str], kept_days: Collection[str]) -> None:
    """
    After the prune: delete the buckets and miner state of the expired day files (and of any day
    whose file is gone), fold the 15-minute slots of days at least HOURLY_AFTER_DAYS old into
    hours, and drop patterns with no bucket left and hosts with no log left in any (not while days
    are being mined again: theirs come back). kept_days are the day files still stored.

    Each day is a transaction of its own, with a rest after it, so other writers to logs.db are not
    held up; the next prune does the days a stop left.
    """
    if not _has_pattern_tables(conn):
        return
    kept = set(kept_days)
    state = {str(r[0]): bool(r[1]) for r in conn.execute("SELECT day, hourly FROM pattern_miner_state")}
    gone = set(expired_days) | {d for d in state if d not in kept}
    today = datetime.datetime.now(datetime.timezone.utc).date()
    fold_before = (today - datetime.timedelta(days=HOURLY_AFTER_DAYS)).isoformat()
    to_fold = [d for d, hourly in state.items() if not hourly and d <= fold_before and d not in gone]
    steps = [(_forget_day, d) for d in sorted(gone)] + [(_fold_day_to_hours, d) for d in sorted(to_fold)]
    for step, day in steps:
        with _pattern_write_lock:
            started = time.monotonic()
            with _write_step(conn):
                step(conn, day)
        _rest_after(started)
    with _pattern_write_lock:
        with _write_step(conn):
            if not _remine_pending(conn):
                _drop_unused_patterns(conn)
        reset_active_miner()
        _bump_pattern_generation()
    _forget_unused_sources(conn)


def _remine_pending(conn: sqlite3.Connection) -> bool:
    """Whether days are being mined again, so patterns and hosts may have no bucket for a while."""
    return conn.execute("SELECT 1 FROM pattern_miner_info WHERE key = ?", (REMINE_KEY,)).fetchone() is not None


def _forget_unused_sources(conn: sqlite3.Connection) -> None:
    """
    Take each host off the patterns that hold no log of it any more, then delete the hosts left
    with no pattern. Anyone who can send syslog can make up host names, so a name must not outlast
    its logs, also where a real host keeps the pattern itself alive.

    One pattern at a time and at most FORGET_BATCH rows per transaction, with a rest after each.
    A host seen again meanwhile keeps its row: mining writes its bucket and its row together,
    under the lock each step takes. Stops when days are to be mined again; the next prune goes on.
    """
    last_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM pattern_sources").fetchone()[0]
    counted: set[int] = set()

    def forget(find: Callable[[], list[tuple[int, ...]]], delete_sql: str) -> bool:
        while True:
            with _pattern_write_lock:
                if _remine_pending(conn):
                    return False
                started = time.monotonic()
                unused = find()[:FORGET_BATCH]
                if unused:
                    with _write_step(conn):
                        conn.executemany(delete_sql, unused)
            if not unused:
                return True
            _rest_after(started)

    def hosts_without_logs(pattern_id: int) -> list[tuple[int, ...]]:
        with_logs = {
            r[0] for r in conn.execute("SELECT DISTINCT source_id FROM log_pattern_buckets WHERE pattern_id = ?", (pattern_id,))
        }
        counted.update(with_logs)
        rows = conn.execute("SELECT source_id FROM log_pattern_sources WHERE pattern_id = ?", (pattern_id,))
        return [(pattern_id, r[0]) for r in rows if r[0] not in with_logs]

    def hosts_without_patterns() -> list[tuple[int, ...]]:
        rows = conn.execute(
            "SELECT id FROM pattern_sources WHERE id <= ? AND id NOT IN (SELECT source_id FROM log_pattern_sources)", (last_id,)
        )
        return [(r[0],) for r in rows if r[0] not in counted]

    for (pattern_id,) in conn.execute("SELECT id FROM log_patterns").fetchall():
        if not forget(
            lambda p=pattern_id: hosts_without_logs(p),
            "DELETE FROM log_pattern_sources WHERE pattern_id = ? AND source_id = ?",
        ):
            return
    forget(hosts_without_patterns, "DELETE FROM pattern_sources WHERE id = ?")


def _fold_day_to_hours(conn: sqlite3.Connection, day: str) -> None:
    """Add a day's 15-minute buckets into the first slot of their hour, and mark the day hourly."""
    day_num = day_number(day)
    # ((slot % 4) + 4) % 4: SQLite's % keeps the sign, and a clock before 1970 gives negative slots
    # SQLite has no bitwise OR aggregate: the rewrite bits are ORed one by one (MAX of each bit)
    mask_or = " | ".join(f"MAX(rewritten_mask & {1 << bit})" for bit in range(8))
    conn.execute(
        f"""
        INSERT INTO log_pattern_buckets (pattern_id, day, slot, source_id, severity, count, rewritten_mask)
        SELECT pattern_id, day, slot - ((slot % 4) + 4) % 4, source_id, severity, SUM(count), {mask_or}
        FROM log_patterns p CROSS JOIN log_pattern_buckets b ON b.pattern_id = p.id
        WHERE day = ? AND ((slot % 4) + 4) % 4 != 0
        GROUP BY pattern_id, slot - ((slot % 4) + 4) % 4, source_id, severity
        ON CONFLICT(pattern_id, day, slot, source_id, severity)
        DO UPDATE SET count = count + excluded.count, rewritten_mask = rewritten_mask | excluded.rewritten_mask
        """,
        (day_num,),
    )
    _delete_day_buckets(conn, day_num, " AND ((slot % 4) + 4) % 4 != 0")
    conn.execute("UPDATE pattern_miner_state SET hourly = 1 WHERE day = ?", (day,))


def clear_all_patterns(conn: sqlite3.Connection) -> None:
    """
    Clear all mined patterns, buckets, host rows, miner state, the baseline and the apps' warm-up
    starts (after delete_everything).
    """
    if not _has_pattern_tables(conn):
        return
    with _pattern_write_lock:
        try:
            conn.execute("DELETE FROM log_pattern_buckets")
            conn.execute("DELETE FROM log_pattern_sources")
            conn.execute("DELETE FROM log_patterns")
            conn.execute("DELETE FROM pattern_sources")
            conn.execute("DELETE FROM pattern_miner_state")
            conn.execute("DELETE FROM pattern_miner_info")
            conn.execute("DELETE FROM pattern_apps")
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        reset_active_miner()
        _bump_pattern_generation()


def _merge_sources(conn: sqlite3.Connection, old_ids: list[int], new_name: str) -> None:
    """
    Move each old source's per-pattern first-seen rows to the source of new_name with the same
    address (earliest times kept), so a renamed host does not read as a new one.
    """
    for old_id in old_ids:
        row = conn.execute("SELECT name, source_ip FROM pattern_sources WHERE id = ?", (old_id,)).fetchone()
        if row is None or row[0] == new_name:
            continue
        new_id = _source_ids(conn, {(new_name, str(row[1]))})[(new_name, str(row[1]))]
        conn.execute(
            """
            INSERT INTO log_pattern_sources (pattern_id, source_id, first_seen, created_at)
            SELECT pattern_id, ?, first_seen, created_at FROM log_pattern_sources WHERE source_id = ?
            ON CONFLICT(pattern_id, source_id) DO UPDATE SET
                first_seen = MIN(first_seen, excluded.first_seen),
                created_at = MIN(created_at, excluded.created_at)
            """,
            (new_id, old_id),
        )
        conn.execute("DELETE FROM log_pattern_sources WHERE source_id = ?", (old_id,))


def _load_days(conn: sqlite3.Connection, key: str) -> list[str]:
    row = conn.execute("SELECT value FROM pattern_miner_info WHERE key = ?", (key,)).fetchone()
    return sorted(json.loads(row[0])) if row else []


def _save_days(conn: sqlite3.Connection, key: str, days: Collection[str]) -> None:
    if days:
        conn.execute(
            "INSERT OR REPLACE INTO pattern_miner_info (key, value) VALUES (?, ?)", (key, json.dumps(sorted(days)))
        )
    else:
        conn.execute("DELETE FROM pattern_miner_info WHERE key = ?", (key,))


def days_to_reset(conn: sqlite3.Connection) -> list[str]:
    """The days remine_days has still to reset, oldest first."""
    return _load_days(conn, RESET_DAYS_KEY)


def _add_days_to_reset(conn: sqlite3.Connection, days: Collection[str]) -> None:
    """Have these mined days reset and mined again (inside the caller's transaction)."""
    conn.execute("INSERT OR REPLACE INTO pattern_miner_info (key, value) VALUES (?, ?)", (REMINE_KEY, _utc_now_iso()))
    _save_days(conn, RESET_DAYS_KEY, {*days, *days_to_reset(conn)})


@contextlib.contextmanager
def noting_changed_days(conn: sqlite3.Connection) -> Iterator[Callable[[str], None]]:
    """
    Around a delete and its remine_days: gives a function to call with a day before its first log
    goes. The day is stored, so when LogShed is killed before remine_days the worker still mines it
    again after the restart, instead of counting the deleted logs until the day expires. Not put
    among the days to reset at once: the worker would mine it again in the middle of the delete.
    """
    noted: list[str] = []

    def note(day: str) -> None:
        if day in noted or not _has_pattern_tables(conn):
            return
        with _pattern_write_lock:
            # A day an earlier delete left: this one may find nothing to delete in it, and then clears the note
            _take_up_changed_days(conn)
            with _write_step(conn):
                _save_days(conn, CHANGING_DAYS_KEY, {day, *_load_days(conn, CHANGING_DAYS_KEY)})
            _changing_days[day] += 1
            noted.append(day)

    done = False
    try:
        yield note
        done = True
    finally:
        if noted:
            with _pattern_write_lock:
                _changing_days.subtract(noted)
                # After a failure the days stay noted, for the worker
                if not done:
                    _unfinished_days.update(noted)
                finished = {d for d in noted if _changing_days[d] <= 0} - _unfinished_days
                if finished:
                    try:
                        with _write_step(conn):
                            _save_days(conn, CHANGING_DAYS_KEY, set(_load_days(conn, CHANGING_DAYS_KEY)) - finished)
                    except sqlite3.OperationalError as exc:
                        logger.warning(f"The pattern worker counts the days of a finished delete once more: {exc}")


def _take_up_changed_days(conn: sqlite3.Connection) -> None:
    """Have the days a delete noted and did not finish mined again (noting_changed_days)."""
    if not _has_pattern_tables(conn):
        return
    noted = set(_load_days(conn, CHANGING_DAYS_KEY))
    left = {d for d in noted if _changing_days[d] <= 0}
    if not left:
        return
    with _write_step(conn):
        mined = left & {str(r[0]) for r in conn.execute("SELECT day FROM pattern_miner_state")}
        if mined:
            _add_days_to_reset(conn, mined)
        _save_days(conn, CHANGING_DAYS_KEY, noted - left)
    _unfinished_days.difference_update(left)


def _reset_next_day(conn: sqlite3.Connection) -> bool:
    """
    Take the counts of the newest day remine_days has still to reset off the patterns, delete its
    buckets and have it mined from the start, in one transaction. Returns whether more days are
    left. Beside a running worker the caller holds _pattern_write_lock.
    """
    if not _has_pattern_tables(conn) or not days_to_reset(conn):
        return False
    with _write_step(conn):
        *left, day = days_to_reset(conn)
        day_num = day_number(day)
        conn.execute(
            """
            UPDATE log_patterns SET total_count = MAX(0, total_count - gone.n)
            FROM (
                SELECT b.pattern_id, SUM(b.count) AS n
                FROM log_patterns p CROSS JOIN log_pattern_buckets b ON b.pattern_id = p.id
                WHERE b.day = ? GROUP BY b.pattern_id
            ) AS gone
            WHERE gone.pattern_id = log_patterns.id
            """,
            (day_num,),
        )
        _delete_day_buckets(conn, day_num)
        conn.execute("UPDATE pattern_miner_state SET last_mined_id = 0 WHERE day = ?", (day,))
        _save_days(conn, RESET_DAYS_KEY, left)
    return bool(left)


def remine_days(
    conn: sqlite3.Connection,
    days: Collection[str],
    *,
    renamed_host: Optional[tuple[Optional[Collection[str]], str, str]] = None,
    kept_names: Collection[str] = (),
    mined_past_id: Optional[int] = None,
    warm_up_app: Optional[str] = None,
) -> None:
    """
    Stored logs of these day files changed (a delete, a host or Docker app rename): take their
    counts off the patterns, delete their buckets and mine them again from the start. Only days
    already mined (with a pattern_miner_state row) need it; with mined_past_id, only those mined
    past that id (rows written below it would otherwise never be mined).

    renamed_host (old names or None, address, new name): first move the per-host first-seen rows of
    the old names (or, with None, of every other name the address had, except kept_names: hosts
    named by a client certificate behind the address, whose logs kept their name) to the new name.
    warm_up_app: an app whose warm-up starts again now (a Docker app rename makes its patterns
    again under the new name: none of them is news), so its patterns are not new for a day while
    every other app's novelty and the baseline stay.

    Run after the change has committed: every step takes the lock the worker holds for a whole
    chunk, so a chunk read before the change cannot write its buckets after its day's reset.

    The first step notes the days to reset, and each day is then reset in a transaction of its own
    with a rest after it, so other writers to logs.db are not held up. After a stop, or when
    logs.db stays locked (the caller still finishes its own work), the worker resets the days left.
    """
    if not _has_pattern_tables(conn):
        return
    with _pattern_write_lock, _write_step(conn):
        state = {str(r[0]): int(r[1]) for r in conn.execute("SELECT day, last_mined_id FROM pattern_miner_state")}
        redo = {
            d for d in days
            if d in state and (mined_past_id is None or state[d] > mined_past_id)
        }
        if redo:
            _add_days_to_reset(conn, redo)
        if renamed_host is not None:
            old_names, address, new_name = renamed_host
            if old_names is not None:
                old_ids = [
                    int(r[0])
                    for name in old_names
                    for r in conn.execute(
                        # Docker rows (address "") are told apart from other hosts of the same name
                        "SELECT id FROM pattern_sources WHERE name = ? AND (? != '' OR source_ip = '')",
                        (name, address),
                    )
                ]
            else:
                kept = sorted(set(kept_names) - {new_name})
                old_ids = [
                    int(r[0]) for r in conn.execute(
                        "SELECT id FROM pattern_sources WHERE source_ip = ? AND name != ?"
                        f" AND name NOT IN ({','.join('?' * len(kept))})",
                        (address, new_name, *kept),
                    )
                ]
            _merge_sources(conn, old_ids, new_name)
        if warm_up_app is not None and redo:
            conn.execute(
                "INSERT INTO pattern_apps (app_name, first_created_at) VALUES (?, ?)"
                " ON CONFLICT(app_name) DO UPDATE SET first_created_at = excluded.first_created_at",
                (warm_up_app, _utc_now_iso()),
            )
    if not redo:
        return
    more = True
    while more:
        with _pattern_write_lock:
            started = time.monotonic()
            try:
                more = _reset_next_day(conn)
            except sqlite3.OperationalError as exc:
                logger.warning(f"Pattern counts are not reset yet, the pattern worker carries on: {exc}")
                break
        if more:
            _rest_after(started)
    notify_pattern_worker()


INGEST_WAIT_STEP_SECONDS = 0.05
INGEST_WAIT_MAX_SECONDS = 2.0


def _ingest_queue_size() -> int:
    from app.core.pipeline import get_queue

    return get_queue().qsize()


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
        ingest_waiting: Optional[Callable[[], int]] = None,
        on_new_patterns: Optional[Callable[[list[int]], Awaitable[None]]] = None,
    ):
        self._db_path = Path(db_path)
        # Given the ids of the new patterns (pattern_novelty) each pass made: the new-pattern alert rules
        self._on_new_patterns = on_new_patterns
        self._new_pattern_ids: list[int] = []
        # How many received logs wait to be stored: a backlog chunk waits while there are any
        self._ingest_waiting = ingest_waiting or _ingest_queue_size
        self._batch_size = batch_size
        self._poll_interval = poll_interval
        self._backfill_days = backfill_days
        self._miner = DrainMiner(similarity=similarity, depth=depth, cap_per_app=cap_per_app)
        self._hydrated = False
        self._resets_left = False
        # Dropped patterns' text is still in the WAL of logs.db, and when emptying it was last tried
        self._wal_to_empty = False
        self._wal_tried_at = 0.0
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
        """
        Pause background mining, wait for any in-flight pass, and close the persistent connection.
        Cancelled while it waits, it resumes again, so the caller (which pauses before its try)
        does not leave mining paused until restart.
        """
        self._pause_count += 1
        self._paused = True
        self._resume_event.clear()
        try:
            async with self._mine_lock:
                self.close()
        except BaseException:
            self.resume_mining()
            raise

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

    def _note_dropped(self) -> None:
        self._wal_to_empty = True
        self._wal_tried_at = 0.0

    def _empty_wal_after_drop(self) -> None:
        """
        Try once to empty the WAL of logs.db after patterns were dropped; while a reader holds it, a
        later pass tries again, at most every WAL_RETRY_SECONDS since each try holds up writers.
        """
        if self._wal_to_empty and time.monotonic() - self._wal_tried_at >= WAL_RETRY_SECONDS:
            self._wal_to_empty = not log_store.empty_main_wal(self._get_connection(), tries=1)
            self._wal_tried_at = time.monotonic()

    def _mine_once_sync(self) -> int:
        mined = self._mine_chunk_sync()
        self._empty_wal_after_drop()
        return mined

    def _mine_chunk_sync(self) -> int:
        with _pattern_write_lock:
            conn = self._get_connection()
            _take_up_changed_days(conn)
            # A day a rename or delete listed: one still running resets them too, and what it left
            # when LogShed stopped or logs.db stayed locked is finished here
            self._resets_left = _reset_next_day(conn)
            if not self._hydrated:
                hydrate_miner(conn, self._miner)
                self._hydrated = True
            created: list[int] = []
            try:
                mined = mine_pending_chunk(
                    conn,
                    self._miner,
                    batch_size=self._batch_size,
                    backfill_days=self._backfill_days,
                    created_ids=created,
                    on_dropped=self._note_dropped,
                )
            except Exception:
                # Discard potentially uncommitted in-memory nodes so next pass re-hydrates cleanly
                self._hydrated = False
                raise
            if created and self._on_new_patterns is not None:
                from app.services.pattern_novelty import new_pattern_ids

                try:
                    self._new_pattern_ids.extend(sorted(new_pattern_ids(conn, created)))
                except sqlite3.Error as exc:
                    logger.warning(f"Could not tell which mined patterns are new: {exc}")
            return mined

    async def _hand_over_new_patterns(self) -> None:
        """Give the new patterns of the last pass to on_new_patterns (a failure there is logged)."""
        if not self._new_pattern_ids or self._on_new_patterns is None:
            return
        ids, self._new_pattern_ids = self._new_pattern_ids, []
        try:
            await self._on_new_patterns(ids)
        except Exception as exc:
            logger.warning(f"New-pattern alert rules failed: {exc}")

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
                    started = time.monotonic()
                    mined = await self._mine_pass()
                    await self._hand_over_new_patterns()
                    if mined >= self._batch_size or self._resets_left:
                        # A backlog (the backfill, or days mined again): rest as long as the chunk
                        # took, so mining holds the GIL about half the time and API answers and
                        # ingest keep their pace
                        await asyncio.sleep(max(0.01, time.monotonic() - started))
                        await self._wait_for_ingest()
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

    async def _wait_for_ingest(self) -> None:
        """
        Between backlog chunks, wait while received logs are waiting to be stored, so the backfill
        does not slow ingest down. Up to INGEST_WAIT_MAX_SECONDS: under steady ingest the queue is
        seldom empty, and the backlog must still move.
        """
        waited = 0.0
        while waited < INGEST_WAIT_MAX_SECONDS and not self._stop_event.is_set() and self._ingest_waiting() > 0:
            await asyncio.sleep(INGEST_WAIT_STEP_SECONDS)
            waited += INGEST_WAIT_STEP_SECONDS

    async def stop(self) -> None:
        self._stop_event.set()
        self._resume_event.set()
        self._wake_event.set()
        async with self._mine_lock:
            self.close()
