"""
The log store: every read and write of stored logs goes through these functions, so the rest of
the app never runs SQL against the ``logs`` table or its full-text index.

Each function takes a connection to the main database (``logs.db``) and works on the calling
thread; callers run it through ``run_db_query``, ``run_search_query`` or ``asyncio.to_thread``
as before. Functions that return rows need a connection with ``sqlite3.Row`` rows (as
``run_db_query`` gives). Rows come back as mappings with the stored column names (``id``, ``timestamp``,
``received_at``, ``source_ip``, ``source_alias``, ``app_name``, ``facility``, ``severity``,
``message`` and, when asked for, ``raw``), with times as UTC ISO strings.

Helpers the store builds on: ``log_query`` turns a ``LogFilter`` into SQL and runs full-text
searches newest first, and ``fts_indexer`` keeps the full-text index up to date.
"""

import bisect
import collections
import contextlib
import dataclasses
import datetime
import functools
import ipaddress
import logging
import math
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Collection, Iterator, Optional, Sequence

from app.core import day_files
from app.core.day_files import LEGACY_DAY, RAW_SQL, day_start_us, iso_sql, iso_to_us, us_to_iso
from app.core.utils import (
    DOCKER_ALIASES_SQL,
    FORMER_DOCKER_ALIASES_KEY,
    format_severity_label,
    load_former_docker_aliases,
    load_taken_host_names,
)
from app.services import day_store
from app.services.log_query import (
    NO_APP_NAME,
    LogFilter,
    build_day_where,
    day_docker_sql,
    docker_aliases,
    execute_with_fts_fallback,
    expand_sources,
    notify_fts_worker,
    run_newest_first,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

# Counted up before and after every change to stored logs (deletes, prunes, relabels), so the
# volume chart's remembered counts (_HISTOGRAM_CACHE) are never reused across a change
_change_generation = 0
_generation_lock = threading.Lock()


def _bump_generation() -> None:
    global _change_generation
    with _generation_lock:
        _change_generation += 1


def _changes_logs(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Marks a function that changes stored logs: remembered chart counts from before it are not reused."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        _bump_generation()
        try:
            return fn(*args, **kwargs)
        finally:
            _bump_generation()

    return wrapper


def _writes_day_files(conn: sqlite3.Connection) -> bool:
    """True from schema 4 on: new logs go to day files. Older schemas (in tests) have only the logs table."""
    return day_store.has_catalogue(conn)


def insert_rows(conn: sqlite3.Connection, entries: list[dict]) -> None:
    """
    Store entries (dicts with the row fields) and set each entry's "id". The rows go to the day
    file of their received_at day (UTC), each file's rows committed together; entries that
    already have an id (stored by an earlier attempt) are skipped, so a batch can be retried
    after a failure part way.
    """
    day_store.write_rows(conn, entries)
    day_store.note_reported_hosts(conn, entries)


def insert_rows_one_by_one(
    conn: sqlite3.Connection, entries: list[dict], repair: Callable[[dict], None]
) -> tuple[list[dict], list[tuple[dict, Exception]]]:
    """
    Store entries one at a time, so one bad row does not stop the rest: a row that fails with
    UnicodeEncodeError is repaired (repair changes the entry in place) and tried once more, and a
    row that still fails is skipped. A busy or locked database (OperationalError) is raised; the
    files committed before it keep their rows and ids, so a retry with insert_rows stores each
    row once. Returns the stored entries and the skipped entries with their errors.
    """
    stored, skipped = day_store.write_rows_one_by_one(conn, entries, repair)
    day_store.note_reported_hosts(conn, stored)
    return stored, skipped


@_changes_logs
def relabel_host(
    conn: sqlite3.Connection,
    source_ip: str,
    target_alias: str,
    *,
    only_alias: Optional[str] = None,
    docker_rows: Optional[bool] = None,
    skip_names: Sequence[str] = (),
    batch_size: int = 1000,
) -> int:
    """
    Set the host name of stored logs from source_ip to target_alias, newest first (day files from
    the newest), in batches of batch_size committed separately. With
    only_alias, only rows named only_alias change; otherwise every row not already named
    target_alias. Returns the number of rows changed.

    docker_rows True changes only Docker rows and False only the others, told apart by source kind.
    Rows named one of skip_names are left as they are.
    """
    total = 0
    if only_alias is not None:
        day_sql, day_params = "source_ip = ? AND host_id = (SELECT id FROM hosts WHERE name = ?)", (source_ip, only_alias)
    elif docker_rows is not None:
        day_sql, day_params = "source_ip = ? AND host_id IS NOT (SELECT id FROM hosts WHERE name = ?)", (source_ip, target_alias)
    else:
        day_sql = "source_ip = ? AND host_id NOT IN (SELECT id FROM hosts WHERE name = ?)"
        day_params = (source_ip, target_alias)
    if docker_rows is not None:
        names = docker_aliases(conn)
        docker_sql = day_docker_sql(",".join("?" * len(names)))
        day_sql = f"{day_sql} AND {'' if docker_rows else 'NOT '}{docker_sql}"
        day_params = (*day_params, *names)
    if skip_names:
        day_sql = f"{day_sql} AND host_id NOT IN (SELECT id FROM hosts WHERE name IN ({','.join('?' * len(skip_names))}))"
        day_params = (*day_params, *skip_names)
    changed_days: list[str] = []
    # The local Docker host's rows keep no address in the patterns' host rows, so its old names are
    # read from the rows about to change, for their first-seen rows to follow the rename
    docker_old_names: Optional[set[str]] = set() if source_ip == "docker" and only_alias is None else None
    try:
        for day, day_conn in day_store.open_day_connections(conn):
            if docker_old_names is not None:
                docker_old_names.update(day_store.host_names_where(day_conn, day_sql, day_params))
            # The figures are rewritten even when a batch fails part way (refresh_figures skips a file not sealed)
            try:
                changed = day_store.set_names(day_conn, "host_id", day_sql, day_params, target_alias, batch_size, _pause)
            finally:
                day_store.refresh_figures(conn, day)
            total += changed
            if changed:
                changed_days.append(day)
    finally:
        if docker_old_names is not None:
            renamed_host = (sorted(docker_old_names), "", target_alias)
        else:
            renamed_host = (None if only_alias is None else [only_alias], source_ip, target_alias)
        _remine(conn, changed_days, renamed_host=renamed_host, kept_names=skip_names)
    return total


def _remine(conn: sqlite3.Connection, days: list[str], **kwargs: Any) -> None:
    """The stored logs of these days changed: their patterns are counted again (pattern_worker.remine_days)."""
    if not days:
        return
    from app.services.pattern_worker import remine_days

    remine_days(conn, days, **kwargs)


# ---------------------------------------------------------------------------
# Host names that syslog senders reported
# ---------------------------------------------------------------------------
#
# A day-file row from an address with no alias keeps the HOSTNAME its sender reported
# (reported_host_id), and shows it (host_id = reported_host_id) unless a configured host uses the
# name. These keep stored rows in step when aliases and Docker hosts change. Legacy rows have
# no reported name and are left as they are.

def _host_ids_named(day_conn: sqlite3.Connection, name: str) -> list[int]:
    """
    The ids of a day file's host names equal to name, letter case ignored as Python folds it
    (as the collector does; SQLite's lower() folds only ASCII letters).
    """
    folded = name.lower()
    return [r[0] for r in day_conn.execute("SELECT id, name FROM hosts") if r[1].lower() == folded]


@_changes_logs
def hide_reported_hosts(conn: sqlite3.Connection, source_ip: str, batch_size: int = 1000) -> int:
    """
    An address got a configured alias: the names it reported are kept, hidden (the hosts id
    negated, day_files.REPORTED_HIDDEN_KEY), so deleting the alias can show them again. Its rows
    are named by the alias already (relabel_host). Returns the number of rows changed.
    """
    if not _writes_day_files(conn):
        return 0
    day_store.forget_reported_hosts(conn, "source_ip = ?", (source_ip,))
    total = 0
    for day, day_conn in day_store.open_day_connections(conn):
        total += day_store.update_in_batches(
            day_conn, "reported_host_id = -reported_host_id", "source_ip = ? AND reported_host_id > 0",
            (source_ip,), batch_size, _pause, reindex=False,
        )
    return total


@_changes_logs
def show_reported_hosts(
    conn: sqlite3.Connection, source_ip: str, batch_size: int = 1000, *, skip_names: Sequence[str] = ()
) -> int:
    """
    An address's alias was deleted (its rows are named by the address again, relabel_host): the
    names it reported are no longer hidden, and each row whose reported name no configured host
    uses is shown by it again, as new logs from the address are. Returns the rows renamed.
    Rows named one of skip_names (hosts named by a client certificate, which relabel_host left
    named) keep their name and their reported name hidden.
    """
    if not _writes_day_files(conn):
        return 0
    skip_sql = (
        f" AND host_id NOT IN (SELECT id FROM hosts WHERE name IN ({','.join('?' * len(skip_names))}))"
        if skip_names else ""
    )
    taken = load_taken_host_names(conn)
    total = 0
    shown: set[str] = set()
    changed_days: list[str] = []
    for day, day_conn in day_store.open_day_connections(conn):
        hidden = [
            (r[0], r[1]) for r in day_conn.execute(
                "SELECT hosts.id, hosts.name FROM hosts WHERE -hosts.id IN"
                f" (SELECT DISTINCT reported_host_id FROM logs WHERE source_ip = ? AND reported_host_id < 0{skip_sql})",
                (source_ip, *skip_names),
            )
        ]
        if not hidden:
            continue
        day_store.update_in_batches(
            day_conn, "reported_host_id = -reported_host_id", f"source_ip = ? AND reported_host_id < 0{skip_sql}",
            (source_ip, *skip_names), batch_size, _pause, reindex=False,
        )
        free = [(host_id, name) for host_id, name in hidden if name.lower() not in taken and not _is_address(name)]
        if not free:
            continue
        where = (
            f"source_ip = ? AND reported_host_id IN ({','.join('?' * len(free))}) AND host_id IS NOT reported_host_id"
            f"{skip_sql}"
        )
        try:
            changed = day_store.update_in_batches(
                day_conn, "host_id = reported_host_id", where, (source_ip, *(i for i, _n in free), *skip_names),
                batch_size, _pause, reindex=True,
            )
        except BaseException:
            day_store.refresh_figures(conn, day)
            _remine(conn, [*changed_days, day])
            raise
        if changed:
            day_store.refresh_figures(conn, day)
            shown.update(name for _i, name in free)
            changed_days.append(day)
        total += changed
    day_store.remember_reported_hosts(conn, [(name, source_ip) for name in sorted(shown)])
    _remine(conn, changed_days)
    return total


def _is_address(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


@_changes_logs
def withdraw_reported_name(
    conn: sqlite3.Connection, name: str, keep_ip: Optional[str] = None, batch_size: int = 1000
) -> int:
    """
    A configured host now uses name (letter case ignored): rows that show it as the name their
    sender reported (from any address but keep_ip) are shown under their address instead.
    Returns the number of rows changed.
    """
    total = 0
    changed_days: list[str] = []
    try:
        for day, day_conn in day_store.open_day_connections(conn):
            ids = _host_ids_named(day_conn, name)
            if not ids:
                continue
            where = f"host_id IN ({','.join('?' * len(ids))}) AND reported_host_id = host_id AND source_ip IS NOT ?"
            addresses = [r[0] for r in day_conn.execute(f"SELECT DISTINCT source_ip FROM logs WHERE {where}", (*ids, keep_ip))]
            try:
                for address in addresses:
                    total += day_store.set_names(
                        day_conn, "host_id", f"{where} AND source_ip = ?", (*ids, keep_ip, address), address, batch_size, _pause
                    )
            finally:
                if addresses:
                    day_store.refresh_figures(conn, day)
                    changed_days.append(day)
    finally:
        _remine(conn, changed_days)
    return total


@_changes_logs
def restore_reported_name(conn: sqlite3.Connection, name: str, batch_size: int = 1000) -> int:
    """
    No configured host uses name any more: rows whose sender reported it, shown under their
    address because the name was taken, show it again. Returns the number of rows changed.
    """
    total = 0
    changed_days: list[str] = []
    for day, day_conn in day_store.open_day_connections(conn):
        ids = _host_ids_named(day_conn, name)
        if not ids:
            continue
        where = (
            f"reported_host_id IN ({','.join('?' * len(ids))}) AND host_id IS NOT reported_host_id"
            " AND host_id = (SELECT id FROM hosts WHERE hosts.name = logs.source_ip)"
        )
        try:
            changed = day_store.update_in_batches(
                day_conn, "host_id = reported_host_id", where, tuple(ids), batch_size, _pause, reindex=True
            )
        except BaseException:
            # Some batches may have committed: the day's figures follow them
            day_store.refresh_figures(conn, day)
            _remine(conn, [*changed_days, day])
            raise
        if changed:
            day_store.refresh_figures(conn, day)
            changed_days.append(day)
        total += changed
    _remine(conn, changed_days)
    return total


def _pause() -> None:
    """A moment between relabel batches, so ingest and readers get the files in between."""
    time.sleep(0.005)


@_changes_logs
def relabel_docker_app(
    conn: sqlite3.Connection,
    raw_name: str,
    target_name: str,
    source_ip: str = "docker",
    source_alias: Optional[str] = None,
    batch_size: int = 1000,
) -> None:
    """
    Rename a Docker app (container) from raw_name to target_name on stored logs from source_ip,
    in batches committed separately. With source_alias, only that Docker host's rows change;
    otherwise every Docker row (by source kind), so syslog rows from a shared address keep theirs.
    """
    names = docker_aliases(conn)
    docker_sql = day_docker_sql(",".join("?" * len(names)))
    if source_alias:
        hosts_sql = f"host_id = (SELECT id FROM hosts WHERE name = ?) AND {docker_sql}"
        host_params: tuple = (source_alias, *names)
    else:
        hosts_sql, host_params = docker_sql, tuple(names)
    day_sql = f"source_ip = ? AND app_id = (SELECT id FROM apps WHERE name = ?) AND {hosts_sql}"
    changed_days: list[str] = []
    try:
        for day, day_conn in day_store.open_day_connections(conn):
            try:
                if day_store.set_names(
                    day_conn, "app_id", day_sql, (source_ip, raw_name, *host_params), target_name, batch_size, _pause
                ):
                    changed_days.append(day)
            finally:
                day_store.refresh_figures(conn, day)
    finally:
        # The re-mine makes the app's patterns again under target_name: a fresh warm-up, not news
        _remine(conn, changed_days, warm_up_app=target_name)


# ---------------------------------------------------------------------------
# Deleting
# ---------------------------------------------------------------------------

@_changes_logs
def delete(
    conn: sqlite3.Connection,
    log_filter: LogFilter,
    batch_size: int,
    between_batches: Callable[[], None],
) -> int:
    """
    Delete the logs log_filter selects (it must not be empty) of those stored when the delete
    starts, committing each batch and calling between_batches after each one, so a waiting ingest
    write can go first. Matching logs stored meanwhile are kept: nobody confirmed those. Logs
    named by id are deleted only when they also match the filter's other criteria: the same
    logs count_matching counts. Returns how many went.
    """
    return _delete_in_parts(conn, _parts_for(conn, log_filter), log_filter, batch_size, between_batches)


def _delete_in_parts(
    conn: sqlite3.Connection,
    found: list[day_store.Part],
    log_filter: LogFilter,
    batch_size: int,
    between_batches: Callable[[], None],
) -> int:
    """delete() over several parts (or a day file), each part in its own batches."""
    by_ids = bool(log_filter.log_ids) and log_filter == LogFilter(log_ids=log_filter.log_ids)
    from app.services.pattern_worker import forgetting_samples, noting_changed_days

    query = _PartQuery.prepare(conn, log_filter)
    # From the files: a stop between storing late logs in a sealed file and opening it again leaves the
    # file list's highest id too low
    last_ids = {} if by_ids else {p.day: p.conn.execute("SELECT MAX(id) FROM logs").fetchone()[0] for p in found}
    deleted = 0
    changed_days: list[str] = []
    with noting_changed_days(conn) as note_day:
        try:
            for part in found:

                def around(messages: Collection[str], day: str = part.day) -> contextlib.AbstractContextManager:
                    note_day(day)
                    return forgetting_samples(conn, messages)

                # A sealed file's figures are rewritten even when the delete stops part way, and also when
                # the file was sealed after this delete began (refresh_figures checks its state itself)
                before = deleted
                failed = True
                try:
                    if by_ids:
                        ids = [i for i in log_filter.log_ids if part.min_id <= i <= part.max_id]  # type: ignore[operator]
                        deleted += day_store.delete_ids(part.conn, ids, between_batches, around_batch=around)
                    else:
                        where_sql, params = query.where(part)
                        # Ids only go up, so logs stored since the delete started are above last_id. The +
                        # keeps SQLite from walking the whole id range instead of the index the filter uses.
                        where_sql += " AND +logs.id <= :last_id"
                        params["last_id"] = last_ids[part.day]
                        deleted += execute_with_fts_fallback(
                            lambda p, c=part.conn, w=where_sql, a=around: day_store.delete_rows(
                                c, w, p, batch_size, between_batches, a
                            ),
                            params,
                            log_filter.query,
                            empty=0,
                        )
                    failed = False
                finally:
                    day_store.refresh_figures(conn, part.day)
                    # A delete that failed part way may have committed some batches
                    if failed or deleted != before:
                        changed_days.append(part.day)
        finally:
            _remine(conn, sorted(set(changed_days)))
    _delete_emptied_files(conn, [part.day for part in found])
    return deleted


def remove_deleted_text(conn: sqlite3.Connection, between_steps: Callable[[], None]) -> list[str]:
    """
    Remove what deleted logs left in the day files, open ones too: their words in the full-text
    index (day_store.merge_deleted_words) and their text in the WAL. Run after a delete (in the
    background) and by the nightly prune, both under the shared operation lock; a file with
    nothing deleted is not rewritten. Returns the days whose index was merged. A failure is only
    logged: the file still shows that it needs the merge, so the next run does it.
    """
    if not _writes_day_files(conn):
        return []

    def rest() -> None:
        between_steps()
        _pause()

    merged: list[str] = []
    db_path = day_store.main_path(conn)
    for day, day_conn in day_store.open_day_connections(conn):
        try:
            if day_store.merge_deleted_words(day_conn, rest):
                merged.append(day)
            if not day_store.empty_wal(day_conn, day_files.day_path(db_path, day)):
                logger.warning(
                    "The WAL of the day file of %s could not be emptied, as a search still reads it: text of "
                    "deleted logs may stay in it until the nightly prune.", day,
                )
        except (OSError, sqlite3.Error) as e:
            logger.warning("Could not remove the text of deleted logs from the day file of %s yet: %s", day, e)
    # logs.db held the deleted messages that were a pattern's sample
    empty_main_wal(conn)
    return merged


def empty_main_wal(conn: sqlite3.Connection, tries: Optional[int] = None) -> bool:
    """Empty the WAL of logs.db (day_store.empty_wal), as far as its readers allow; never raises a database error."""
    db_path = day_store.main_path(conn)
    try:
        return db_path is not None and day_store.empty_wal(conn, db_path, tries)
    except (OSError, sqlite3.Error) as e:
        logger.warning("Could not empty the WAL of logs.db: %s", e)
        return False


def compact_sparse_sealed_files(conn: sqlite3.Connection) -> list[str]:
    """
    Compact, one at a time, each sealed day file before yesterday (UTC) whose deletes have left at
    least day_store.SEALED_VACUUM_FREE_RATIO of its pages free; return the days compacted. Run
    after a delete (in the background) and by the nightly prune, both under the shared operation
    lock. Today's and yesterday's files are left: a batch still waiting in the ingest queue may be
    written to them, and VACUUM holds the file's write lock. A failure is only logged: the logs
    are already deleted and the file still goes when it expires.
    """
    if not _writes_day_files(conn):
        return []
    yesterday = (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)).isoformat()
    days = [
        row[0]
        for row in conn.execute(
            "SELECT day FROM log_files WHERE state = 'sealed' AND day < ? ORDER BY day", (yesterday,)
        ).fetchall()
    ]
    compacted: list[str] = []
    for day in days:
        try:
            if day_store.compact_if_sparse(conn, day):
                compacted.append(day)
        except (OSError, sqlite3.Error) as e:
            logger.warning("Could not compact the sealed day file of %s: %s", day, e)
    return compacted


def _delete_emptied_files(conn: sqlite3.Connection, days: list[str]) -> None:
    """
    Delete the files of these days that a delete left with no logs, as the prune would when they
    expire: an empty file keeps its size on disk and its row on the Storage page until then. Only
    days before yesterday (UTC), as in delete_everything: today's and yesterday's may still receive
    a batch waiting in the ingest queue. After the loop over the parts, because delete_file closes
    this thread's day-file connections. A failure is only logged: the logs are already deleted.
    """
    yesterday = (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)).isoformat()
    states = dict(day_store.catalogue_days(conn))
    for day in days:
        state = states.get(day)
        if day < yesterday and state in ("open", "sealed") and day_store.stored_count(conn, day, state) == 0:
            try:
                day_store.delete_file(conn, day)
            except (OSError, sqlite3.Error) as e:
                # The logs are already gone; the empty file goes when it expires (or at start-up, if marked deleting)
                logger.warning("Could not delete the emptied day file of %s: %s", day, e)
            else:
                logger.info("Deleted the day file of %s: a delete left it with no logs", day)


@_changes_logs
def delete_everything(conn: sqlite3.Connection, batch_size: int, between_batches: Callable[[], None]) -> int:
    """
    Delete every log stored when the delete starts; return how many went.

    Day files of days before yesterday (UTC) are deleted whole. Today's and yesterday's may still
    receive a batch that was waiting in the ingest queue, so their rows stored when the delete
    starts are deleted row by row. The patterns go first too, so a delete that stops part way leaves
    no deleted message as a sample: they are mined again from the logs that are left.
    """
    from app.services.pattern_worker import clear_all_patterns

    clear_all_patterns(conn)
    deleted = 0
    if _writes_day_files(conn):
        yesterday = (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)).isoformat()
        old_days = []
        for part in day_store.parts(conn):
            if part.day < yesterday:
                # Counted now: deleting a file drops every open connection, the other parts' too
                deleted += part.conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0]
                old_days.append(part.day)
            else:
                try:
                    deleted += day_store.delete_rows(
                        part.conn, "WHERE logs.id <= :last", {"last": part.max_id}, batch_size, between_batches
                    )
                finally:
                    day_store.refresh_figures(conn, part.day)
        for day in old_days:
            day_store.delete_file(conn, day)
    clear_all_patterns(conn)
    return deleted


def _expired_days(conn: sqlite3.Connection, cutoff_iso: str) -> list[tuple[str, int]]:
    """(day, rows) of the day files whose whole UTC day is older than the cutoff, oldest first."""
    cutoff_us = iso_to_us(cutoff_iso)
    expired = []
    # From the catalogue, not parts(): a file with no rows left expires too
    for day, state in day_store.catalogue_days(conn):
        if day == LEGACY_DAY or day_start_us(day) + _DAY_US > cutoff_us:
            continue
        expired.append((day, day_store.stored_count(conn, day, state)))
    return sorted(expired)


_DAY_US = 86_400_000_000


def count_prunable(conn: sqlite3.Connection, cutoff_iso: str) -> int:
    """
    How many logs prune(cutoff_iso) would delete now: those of the day files whose whole day is
    older than the cutoff.
    """
    return sum(rows for _day, rows in _expired_days(conn, cutoff_iso)) if _writes_day_files(conn) else 0


@_changes_logs
def prune(
    conn: sqlite3.Connection,
    cutoff_iso: str,
    between_batches: Callable[[], None],
    batch_size: int = 5000,
) -> int:
    """
    Delete the logs older than cutoff_iso (UTC ISO): every day file whose whole UTC day is older
    than the cutoff, at once, so a log is kept up to a day longer than the cutoff asks and its
    space comes back at once, calling between_batches after each file. Returns how many went.
    """
    total = 0
    expired: list[str] = []
    if _writes_day_files(conn):
        for day, rows in _expired_days(conn, cutoff_iso):
            day_store.delete_file(conn, day)
            expired.append(day)
            total += rows
            between_batches()
        # A reported host name not seen since the cutoff has no stored log left to name
        day_store.forget_reported_hosts(conn, "last_seen_us < ?", (iso_to_us(cutoff_iso),))
    from app.services.pattern_worker import prune_patterns

    # Buckets go with the day files they were mined from, so a day's counts last as long as its logs
    kept = [day for day, _state in day_store.catalogue_days(conn)] if _writes_day_files(conn) else []
    prune_patterns(conn, expired, kept)
    return total


def minable_days(conn: sqlite3.Connection, min_day: str, also: Collection[str] = ()) -> list[str]:
    """Day strings (oldest first) of open or sealed day files on or after min_day, or in also."""
    return day_store.minable_days(conn, min_day, also)


def read_unmined_batch(
    conn: sqlite3.Connection,
    day: str,
    after_id: int,
    limit: int,
) -> list[tuple[int, int, str, str, str, str, int, str, Optional[str], int, str]]:
    """Read up to ``limit`` rows from one day file with ``id > after_id`` for pattern mining (day_store.read_unmined_batch)."""
    return day_store.read_unmined_batch(conn, day, after_id, limit)


@_changes_logs
def drop_empty_legacy(conn: sqlite3.Connection) -> bool:
    """
    Once retention (or a delete) has emptied the legacy logs table, drop it with its full-text
    index, triggers and indexer state, and remove its catalogue entry. Returns True when it
    dropped them. Only from schema 4, where new logs go to day files. The space comes back, and
    the old text goes, with a VACUUM of logs.db, which the caller must run.
    """
    return _drop_legacy(conn, only_if_empty=True)


@_changes_logs
def drop_legacy(conn: sqlite3.Connection) -> bool:
    """drop_empty_legacy with the rows still in it: the legacy logs were converted or are deleted."""
    return _drop_legacy(conn, only_if_empty=False)


def _drop_legacy(conn: sqlite3.Connection, only_if_empty: bool) -> bool:
    if not _writes_day_files(conn) or not day_store.has_legacy_table(conn):
        return False
    former = load_former_docker_aliases(conn)
    if conn.in_transaction:
        conn.commit()
    # Overwriting the dropped pages would write the whole table to the WAL first, which a nearly full
    # disk has no room for. The caller's VACUUM leaves those pages out of the file instead.
    secure_delete = conn.execute("PRAGMA secure_delete").fetchone()[0]
    conn.execute("PRAGMA secure_delete = OFF")
    try:
        dropped = _drop_legacy_tables(conn, only_if_empty)
    finally:
        conn.execute(f"PRAGMA secure_delete = {int(secure_delete)}")
    if not dropped:
        return False
    # Those names are free now, unless a configured host uses one: rows that reported them show them
    taken = load_taken_host_names(conn)
    for name in former:
        if name.lower() not in taken:
            restore_reported_name(conn, name)
    return True


def _drop_legacy_tables(conn: sqlite3.Connection, only_if_empty: bool) -> bool:
    """The drop itself, in one transaction. False when only_if_empty and the table holds logs."""
    from app.services.system_settings import delete_settings

    conn.execute("BEGIN IMMEDIATE")
    try:
        if only_if_empty and conn.execute("SELECT EXISTS(SELECT 1 FROM logs)").fetchone()[0]:
            conn.execute("ROLLBACK")
            return False
        # Dropping the table drops its triggers; logs_fts drops its own shadow tables
        conn.execute("DROP TABLE IF EXISTS logs_fts")
        conn.execute("DROP TABLE logs")
        conn.execute("DROP TABLE IF EXISTS fts_index_state")
        conn.execute("DELETE FROM log_files WHERE day = ?", (LEGACY_DAY,))
        # Only the legacy rows, which have no source kind, needed the former Docker aliases
        delete_settings(conn, [FORMER_DOCKER_ALIASES_KEY])
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return True


# ---------------------------------------------------------------------------
# The legacy logs at 2.0.0: kept (copied into day files) or deleted
# ---------------------------------------------------------------------------


@dataclass
class LegacySummary:
    count: int
    max_id: int
    # The logs' own times, UTC ISO (None when unreadable)
    oldest: Optional[str]
    newest: Optional[str]


def legacy_is_empty(conn: sqlite3.Connection) -> bool:
    """Whether the legacy table, which must exist, holds no logs."""
    return not conn.execute("SELECT EXISTS(SELECT 1 FROM logs)").fetchone()[0]


def legacy_summary(conn: sqlite3.Connection) -> Optional[LegacySummary]:
    """How many logs the legacy table holds, their highest id and time range; None when it is gone."""
    if not day_store.has_legacy_table(conn):
        return None
    count = conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0]
    top = conn.execute("SELECT MAX(id) FROM logs").fetchone()[0]
    oldest = conn.execute("SELECT MIN(timestamp) FROM logs").fetchone()[0]
    newest = conn.execute("SELECT MAX(timestamp) FROM logs").fetchone()[0]
    return LegacySummary(count, top or 0, _utc_iso_or_none(oldest), _utc_iso_or_none(newest))


def _utc_iso_or_none(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        return us_to_iso(iso_to_us(str(value)))
    except (ValueError, OverflowError):
        return None


@_changes_logs
def convert_legacy_chunk(conn: sqlite3.Connection, after_id: int, limit: int) -> tuple[int, int]:
    """
    Copy up to limit legacy rows with ids above after_id, lowest first, into the day files of
    the day each was received, keeping their ids (day_store.write_with_ids). Returns (rows read,
    highest id read); (0, after_id) when none are left. The legacy table is left as it is: it
    goes in one drop when every row is copied.

    A legacy row has no source kind: a row from a Docker host's alias (or a former one) is
    Docker output, one from 127.0.0.1 named "logshed" (as 1.3.x stored its own lines) is
    LogShed's own, and every other one is shown as syslog (logs sent through the HTTP ingest API
    included, which the table did not mark, and syslog sent to 127.0.0.1 under host networking).
    """
    rows = conn.execute(
        f"""
        SELECT id, timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw,
               source_alias IN ({DOCKER_ALIASES_SQL}) OR lower(source_ip) = 'docker'
        FROM logs WHERE id > ? ORDER BY id LIMIT ?
        """,
        (after_id, limit),
    ).fetchall()
    if not rows:
        return 0, after_id
    entries = []
    for r in rows:
        if r[10]:
            kind = day_files.KIND_DOCKER
        elif r[3] == "127.0.0.1" and str(r[4] or "").lower() == "logshed":
            kind = day_files.KIND_INTERNAL
        else:
            kind = day_files.KIND_SYSLOG
        entries.append({
            "id": r[0],
            "timestamp": _stored_iso(r[1]),
            "received_at": _stored_iso(r[2]),
            "source_ip": r[3],
            "source_alias": r[4],
            "app_name": r[5],
            "facility": r[6],
            "severity": r[7],
            "message": r[8],
            "raw": r[9],
            "source_kind": kind,
        })
    days = day_store.write_with_ids(conn, entries)
    # Legacy ids are below those of rows stored since the upgrade: a day already mined past them
    # (the upgrade day) is mined again, or these rows would never be
    _remine(conn, days, mined_past_id=rows[0][0])
    return len(rows), rows[-1][0]


def _stored_iso(value: Any) -> Any:
    """A legacy time as day_store.stored_values reads it: UTC ISO with its offset, or as stored when unreadable."""
    try:
        return us_to_iso(iso_to_us(str(value)))
    except (ValueError, OverflowError, TypeError):
        return value


@_changes_logs
def delete_converted_legacy(conn: sqlite3.Connection, top_id: int, between_batches: Callable[[], None]) -> int:
    """
    Delete from the day files the copies of legacy rows (ids up to top_id) that a stopped
    conversion left there, when the legacy logs are deleted after all. A file that holds nothing
    else goes whole, before any row is deleted: that needs no room on a full disk, and makes some.
    A sealed file's figures are written again. Returns how many went.
    """
    db_path = day_store.main_path(conn)
    if db_path is None:
        return 0
    # Every day file, not only those whose catalogue min_id is low enough: a crash between a
    # copy's commit and the catalogue update leaves that figure out of date
    days = [p.day for p in day_store.parts(conn)]
    deleted = 0
    for day, rows in _copy_only_days(conn, db_path, top_id):
        day_store.delete_file(conn, day)
        days.remove(day)
        deleted += rows
    for day in days:
        # Opened for each day: deleting a file closes every day file connection
        day_conn = day_store.connection(day_files.day_path(db_path, day))
        if day_conn is None:
            continue
        if not day_conn.execute("SELECT EXISTS(SELECT 1 FROM logs WHERE id <= ?)", (top_id,)).fetchone()[0]:
            continue
        deleted += day_store.delete_rows(day_conn, "WHERE logs.id <= :top", {"top": top_id}, 5000, between_batches)
        day_store.refresh_figures(conn, day)
    return deleted


def _copy_only_days(conn: sqlite3.Connection, db_path: Path, top_id: int) -> list[tuple[str, int]]:
    """The days whose file holds copies of legacy rows (ids up to top_id) and no other log, with how many."""
    found = []
    for p in day_store.parts(conn):
        day_conn = day_store.connection(day_files.day_path(db_path, p.day))
        if day_conn is None:
            continue
        highest = day_conn.execute("SELECT MAX(id) FROM logs").fetchone()[0]
        if highest is not None and highest <= top_id:
            found.append((p.day, day_conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0]))
    return found


def legacy_copy_file_bytes(conn: sqlite3.Connection, top_id: int) -> int:
    """Bytes of the day files that hold only copies of legacy rows, which delete_converted_legacy gives back first."""
    db_path = day_store.main_path(conn)
    if db_path is None:
        return 0
    return sum(day_files.day_path(db_path, day).stat().st_size for day, _rows in _copy_only_days(conn, db_path, top_id))


def legacy_copies_on_disk(conn: sqlite3.Connection, top_id: int) -> int:
    """
    How many legacy rows (ids up to top_id) the day files hold, after writing each file's WAL into
    the file itself (day files run synchronous=NORMAL, so a commit reaches the disk only at a
    checkpoint). The conversion checks this before it drops the legacy table.
    """
    db_path = day_store.main_path(conn)
    if db_path is None:
        return 0
    held = 0
    for p in day_store.parts(conn):
        day_conn = day_store.connection(day_files.day_path(db_path, p.day))
        if day_conn is None:
            continue
        n = day_conn.execute("SELECT COUNT(*) FROM logs WHERE id <= ?", (top_id,)).fetchone()[0]
        if n:
            if day_conn.in_transaction:
                day_conn.commit()
            day_conn.execute("PRAGMA wal_checkpoint(FULL)")
            held += n
    return held


# ---------------------------------------------------------------------------
# Where logs are
# ---------------------------------------------------------------------------
#
# Logs live in parts (day_store.Part): one file per UTC day. A read that needs one part runs
# there; one that needs several runs in each, newest first, and merges the results.


def _bound_us(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    try:
        return iso_to_us(value)
    except (ValueError, OverflowError):
        return None


def _parts_for(conn: sqlite3.Connection, log_filter: LogFilter) -> list[day_store.Part]:
    """The parts that can hold logs log_filter selects (by time range and ids), newest first."""
    from_us, to_us = _bound_us(log_filter.from_ts), _bound_us(log_filter.to_ts)
    found = [p for p in day_store.parts(conn) if p.overlaps(from_us, to_us)]
    if log_filter.log_ids:
        found = [p for p in found if p.holds_any(log_filter.log_ids)]
    return found


def _row_us(row: Any) -> float:
    """A row's own time in microseconds, for merging parts (an unreadable time sorts oldest)."""
    try:
        return iso_to_us(str(row["timestamp"]))
    except (ValueError, OverflowError):
        return float("-inf")


def _newest_first(rows: list) -> list:
    return sorted(rows, key=lambda r: (_row_us(r), r["id"]), reverse=True)


def _oldest_first(rows: list) -> list:
    return sorted(rows, key=lambda r: (_row_us(r), r["id"]))


@dataclass(frozen=True)
class _PartQuery:
    """A filter ready to run in any part: its sources expanded once, and the Docker host names."""

    log_filter: LogFilter
    docker_names: list[str]

    @classmethod
    def prepare(cls, conn: sqlite3.Connection, log_filter: LogFilter) -> "_PartQuery":
        return cls(
            expand_sources(conn, log_filter),
            docker_aliases(conn) if log_filter.sources or log_filter.exclude_sources else [],
        )

    def where(self, part: day_store.Part) -> tuple[str, dict[str, Any]]:
        return build_day_where(self.log_filter, self.docker_names)


# ---------------------------------------------------------------------------
# Searching and reading
# ---------------------------------------------------------------------------


def search(
    conn: sqlite3.Connection,
    log_filter: LogFilter,
    *,
    fetch: int,
    count_limit: int,
    offset: int = 0,
    before: Optional[tuple[str, int]] = None,
    include_raw: bool = True,
    on_fts_fallback: Optional[Callable[[str], None]] = None,
) -> tuple[int, list]:
    """
    One page of the logs log_filter selects, newest first (timestamp, then id), and their count
    capped at count_limit: (count, rows). fetch is how many rows to return at most, from offset;
    before, a (timestamp, id) position, keeps only rows older than it (keyset paging). The count
    ignores offset and before. Full-text terms are matched in the newest rows first
    (run_newest_first); the result is the same as a search over every row.

    Across parts, each part's newest offset + fetch rows are merged, newest part first; a part
    whose newest log is older than the last row needed is only counted, and once the count is
    reached too, the parts after it are not opened.
    """
    found = _parts_for(conn, log_filter)
    if not found:
        if log_filter.query:
            notify_fts_worker()
        return 0, []
    query = _PartQuery.prepare(conn, log_filter)
    if len(found) == 1:
        part = found[0]
        return _search_part(
            part.conn, *query.where(part), log_filter, fetch, count_limit, offset, before, include_raw, on_fts_fallback
        )

    needed = offset + fetch
    total = 0
    rows: list = []
    for part in found:
        cap = max(count_limit - total, 0)
        rows_complete = len(rows) >= needed and _row_us(rows[needed - 1]) > part.newest_ts
        if rows_complete and cap == 0:
            break
        part_total, part_rows = _search_part(
            part.conn, *query.where(part), log_filter,
            0 if rows_complete else needed, cap, 0, before, include_raw, on_fts_fallback,
        )
        total += part_total
        rows = _newest_first(rows + part_rows)[:needed]
    return min(total, count_limit), rows[offset:]


def walk_newest(conn: sqlite3.Connection, log_filter: LogFilter, page_size: int) -> Iterator[list]:
    """
    The logs log_filter selects, newest first (timestamp, then id), in pages of at most page_size
    rows (with raw), read one page at a time as the caller asks for the next. The walk ends after
    the oldest row, or when the caller stops asking.
    """
    before: Optional[tuple[str, int]] = None
    while True:
        _, rows = search(conn, log_filter, fetch=page_size, count_limit=0, before=before)
        if not rows:
            return
        yield rows
        if len(rows) < page_size:
            return
        before = (str(rows[-1]["timestamp"]), rows[-1]["id"])


def _search_part(
    table_conn: sqlite3.Connection,
    where_sql: str,
    params: dict[str, Any],
    log_filter: LogFilter,
    fetch: int,
    count_limit: int,
    offset: int,
    before: Optional[tuple[str, int]],
    include_raw: bool,
    on_fts_fallback: Optional[Callable[[str], None]] = None,
) -> tuple[int, list]:
    """search() in one part. With fetch 0, only the count."""
    count_sql = f"SELECT COUNT(*) FROM (SELECT 1 FROM logs {where_sql} LIMIT :count_limit)"
    cursor = table_conn.cursor()
    if fetch == 0:
        def _count_only(run_params: dict[str, Any]) -> tuple[int, list]:
            cursor.execute(count_sql, {**run_params, "count_limit": count_limit})
            return cursor.fetchone()[0], []

        return execute_with_fts_fallback(_count_only, params, log_filter.query, empty=(0, []), on_fallback=on_fts_fallback)

    page_where = where_sql
    page_params: dict[str, Any] = {"count_limit": count_limit, "fetch_limit": fetch, "offset": offset}
    if before is not None:
        keyset_sql = (
            "(logs.ts < :before_ts OR (logs.ts = :before_ts AND logs.id < :before_id))"
        )
        page_where = f"{where_sql} AND {keyset_sql}" if where_sql else f"WHERE {keyset_sql}"
        page_params["before_ts"] = iso_to_us(before[0])
        page_params["before_id"] = before[1]

    # The page's ids first, then its columns: the names and ISO times are built for the page
    # only, not for every row the sort reads
    select_sql = f"""
        SELECT {day_store.columns(include_raw)}
        FROM (
            SELECT logs.id, logs.ts FROM logs
            {page_where}
            ORDER BY logs.ts DESC, logs.id DESC
            LIMIT :fetch_limit OFFSET :offset
        ) AS page
        JOIN logs ON logs.id = page.id
        ORDER BY page.ts DESC, page.id DESC
    """

    def _run(run_params: dict[str, Any]) -> tuple[int, list]:
        cursor.execute(count_sql, {**run_params, **page_params})
        run_total = cursor.fetchone()[0]
        cursor.execute(select_sql, {**run_params, **page_params})
        return run_total, cursor.fetchall()

    def _oldest_needed(result: tuple[int, list]) -> Optional[str]:
        run_total, run_rows = result
        if run_total >= count_limit and len(run_rows) >= fetch:
            return run_rows[-1]["timestamp"]
        # Too few matches: still complete when the window covers the whole time range
        return log_filter.from_ts

    # A part searched only for rows (its count cap already reached elsewhere) sizes its windows by rows
    if count_limit:
        matches, needed = (lambda r: r[0]), count_limit
    else:
        matches, needed = (lambda r: len(r[1])), fetch
    return execute_with_fts_fallback(
        lambda p: run_newest_first(table_conn, p, _run, _oldest_needed, matches, needed),
        params,
        log_filter.query,
        empty=(0, []),
        on_fallback=on_fts_fallback,
    )


def count(
    conn: sqlite3.Connection,
    log_filter: LogFilter,
    group_by: Optional[str] = None,
    group_limit: int = 25,
    *,
    on_fts_fallback: Optional[Callable[[str], None]] = None,
) -> tuple[int, Optional[str], dict[str, int], bool]:
    """
    How many logs log_filter selects: (total, grouped_by, breakdown, truncated). group_by is
    "severity" (or "level"), "app" (or "app_name"), "source" (or "source_alias", "host") or None.
    Severity groups are labelled by name, in severity order; app and source groups are the
    group_limit largest, and truncated says whether more exist.
    """
    valid_group = (group_by or "").lower().strip()
    if valid_group in ("severity", "level"):
        label: Optional[str] = "severity"
    elif valid_group in ("app", "app_name"):
        label = "app"
    elif valid_group in ("source", "source_alias", "host"):
        label = "source"
    else:
        label = None

    found = _parts_for(conn, log_filter)
    if not found:
        return 0, label, {}, False
    query = _PartQuery.prepare(conn, log_filter)
    if label is None:
        total = 0
        for part in found:
            groups = _catalogue_groups(conn, part, log_filter, None)
            total += (groups if groups is not None else _part_groups(part, query, None, on_fts_fallback)).get(None, 0)
        return total, None, {}, False

    merged: dict[Any, int] = {}
    for part in found:
        groups = _catalogue_groups(conn, part, log_filter, label)
        for key, cnt in (groups if groups is not None else _part_groups(part, query, label, on_fts_fallback)).items():
            merged[key] = merged.get(key, 0) + cnt
    total = sum(merged.values())
    if label == "app" and "" in merged:
        # Under the name the app filters read for logs without one
        merged[NO_APP_NAME] = merged.get(NO_APP_NAME, 0) + merged.pop("")
    if label == "severity":
        return total, label, {format_severity_label(sev): merged[sev] for sev in sorted(merged)}, False
    ordered = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))
    return total, label, dict(ordered[:group_limit]), len(ordered) > group_limit


def _catalogue_groups(
    conn: sqlite3.Connection, part: day_store.Part, log_filter: LogFilter, label: Optional[str]
) -> Optional[dict[Any, int]]:
    """
    _part_groups() of a sealed day file from the catalogue's counts, without opening the file,
    when the filter takes the whole file (no criterion but a time range that covers it). None
    when the file must be read: another criterion, a range that cuts it, or hosts by address
    (a row without a host name is grouped by its address, which the counts do not keep).
    """
    if not part.sealed or part.row_count is None:
        return None
    if (
        log_filter.query or log_filter.sources or log_filter.apps or log_filter.log_ids
        or log_filter.severities or log_filter.severity_max is not None
        or log_filter.exclude_sources or log_filter.exclude_apps
    ):
        return None
    from_us, to_us = _bound_us(log_filter.from_ts), _bound_us(log_filter.to_ts)
    if (log_filter.from_ts and (from_us is None or part.min_ts is None or from_us > part.min_ts)) or (
        log_filter.to_ts and (to_us is None or part.max_ts is None or to_us < part.max_ts)
    ):
        return None
    if label is None:
        return {None: part.row_count}
    column = {"severity": "severity", "app": "app", "source": "host"}[label]
    rows = conn.execute(
        f"SELECT {column}, SUM(count) FROM log_file_counts WHERE day = ? GROUP BY {column}", (part.day,)
    ).fetchall()
    if label == "source" and any(r[0] == "" for r in rows):
        return None
    return {r[0]: r[1] for r in rows}


def _part_groups(
    part: day_store.Part,
    query: _PartQuery,
    label: Optional[str],
    on_fts_fallback: Optional[Callable[[str], None]] = None,
) -> dict[Any, int]:
    """Every group's count in one part: by severity number, app name or host (None: the total, under None)."""
    where_sql, params = query.where(part)
    cursor = part.conn.cursor()
    if label is None:
        sql = f"SELECT NULL, COUNT(*) FROM logs {where_sql}"
    elif label == "severity":
        sql = f"SELECT logs.severity, COUNT(*) FROM logs {where_sql} GROUP BY logs.severity"
    elif label == "app":
        sql = (
            "SELECT (SELECT name FROM apps WHERE apps.id = g.app_id), g.cnt FROM "
            f"(SELECT logs.app_id AS app_id, COUNT(*) AS cnt FROM logs {where_sql} GROUP BY logs.app_id) AS g"
        )
    else:
        sql = (
            "SELECT COALESCE(NULLIF((SELECT name FROM hosts WHERE hosts.id = g.host_id), ''), NULLIF(g.source_ip, ''), 'unknown'), g.cnt FROM "
            f"(SELECT logs.host_id AS host_id, logs.source_ip AS source_ip, COUNT(*) AS cnt FROM logs {where_sql} "
            "GROUP BY logs.host_id, logs.source_ip) AS g"
        )

    def _run(run_params: dict[str, Any]) -> dict[Any, int]:
        groups: dict[Any, int] = {}
        for key, cnt in cursor.execute(sql, run_params).fetchall():
            groups[key] = groups.get(key, 0) + cnt
        return groups

    return execute_with_fts_fallback(_run, params, query.log_filter.query, empty={}, on_fallback=on_fts_fallback)


def count_matching(conn: sqlite3.Connection, log_filter: LogFilter) -> int:
    """How many logs log_filter selects."""
    return count(conn, log_filter)[0]


def stored_time_span(conn: sqlite3.Connection) -> tuple[Optional[int], Optional[int]]:
    """
    The oldest and newest stored log's own time (UTC microseconds); None when nothing is stored.
    From the catalogue, except for a day file whose figures are not written yet (the open day
    between storage snapshots), read from its time index.
    """
    oldest: Optional[int] = None
    newest: Optional[int] = None
    for part in day_store.parts(conn):
        low, high = part.min_ts, part.max_ts
        if low is None or high is None:
            low, high = part.conn.execute("SELECT MIN(ts), MAX(ts) FROM logs").fetchone()
        if low is None or high is None:
            continue
        oldest = low if oldest is None else min(oldest, low)
        newest = high if newest is None else max(newest, high)
    return oldest, newest


def histogram(conn: sqlite3.Connection, log_filter: LogFilter, edges: list[int]) -> list[dict[int, int]]:
    """
    How many logs log_filter selects in each bucket [edges[i], edges[i + 1]) (UTC epoch seconds,
    increasing), by severity number: one {severity: count} per bucket, by each log's own time.
    The filter's own time bounds still apply. A sealed day file's whole hours are summed from the
    catalogue when the filter has no search words or ids, every edge is on a UTC hour, and the
    catalogue's host names select what the host filter does in that file (_catalogue_hosts_exact);
    the rest is grouped in the files on (time, severity), which idx_logs_time_sev covers.
    """
    buckets: list[dict[int, int]] = [{} for _ in range(max(len(edges) - 1, 0))]
    if not buckets:
        return buckets
    # Every edge is a multiple of the step, so rows grouped by step never straddle an edge
    step = math.gcd(*edges)
    first, last = edges[0], edges[-1]

    def add(start_s: int, severity: int, cnt: int) -> None:
        if first <= start_s < last:
            group = buckets[bisect.bisect_right(edges, start_s) - 1]
            group[severity] = group.get(severity, 0) + cnt

    bounded = dataclasses.replace(
        log_filter,
        from_ts=_later_iso(log_filter.from_ts, first),
        to_ts=_earlier_iso(log_filter.to_ts, last),
    )
    found = _parts_for(conn, bounded)
    if not found:
        return buckets
    query = _PartQuery.prepare(conn, bounded)
    use_catalogue = step % 3600 == 0 and not (bounded.query or bounded.log_ids)
    generation = _change_generation
    for part in found:
        key = _histogram_cache_key(conn, part, query, edges, generation)
        if key is not None:
            with _histogram_cache_lock:
                remembered = _HISTOGRAM_CACHE.get(key)
                if remembered is not None:
                    _HISTOGRAM_CACHE.move_to_end(key)
            if remembered is not None:
                for start_s, severity, cnt in remembered:
                    add(start_s, severity, cnt)
                continue
        counted: list[tuple[int, int, int]] = []

        def add_part(start_s: int, severity: int, cnt: int) -> None:
            counted.append((start_s, severity, cnt))
            add(start_s, severity, cnt)

        if (
            use_catalogue and part.sealed
            and _catalogue_hosts_exact(conn, part, query.log_filter.sources)
            and _catalogue_hosts_exact(conn, part, query.log_filter.exclude_sources)
        ):
            _histogram_from_catalogue(conn, part, query, add_part)
        elif bounded.query:
            _histogram_part(part, query, step, add_part)
        else:
            _histogram_by_bar(part, query, edges, add_part)
        if key is not None:
            with _histogram_cache_lock:
                _HISTOGRAM_CACHE[key] = counted
                while len(_HISTOGRAM_CACHE) > HISTOGRAM_CACHE_SIZE:
                    _HISTOGRAM_CACHE.popitem(last=False)
    return buckets


# Counts of parts that do not change between refreshes (sealed day files), per filter and
# buckets. The chart refreshes every 10 to 60 s while the Console follows new logs, and without
# this it recounted every past day each time.
HISTOGRAM_CACHE_SIZE = 512
_HISTOGRAM_CACHE: "collections.OrderedDict[tuple, list[tuple[int, int, int]]]" = collections.OrderedDict()
_histogram_cache_lock = threading.Lock()


def _histogram_cache_key(
    conn: sqlite3.Connection, part: day_store.Part, query: _PartQuery, edges: list[int], generation: int
) -> Optional[tuple]:
    """
    The key a part's counts are remembered under, or None when they cannot be: a part still being
    written. The filter's time bounds are left out when the part lies wholly inside
    them, so a moving range ("Last 7d") still finds the days it keeps.
    """
    if not part.sealed:
        return None
    if part.min_ts is None or part.max_ts is None:
        return None
    log_filter = query.log_filter
    from_us = iso_to_us(log_filter.from_ts) if log_filter.from_ts else None
    to_us = iso_to_us(log_filter.to_ts) if log_filter.to_ts else None
    within = dataclasses.replace(
        log_filter,
        from_ts=log_filter.from_ts if from_us is not None and from_us > part.min_ts else None,
        to_ts=log_filter.to_ts if to_us is not None and to_us < part.max_ts else None,
    )
    return (
        generation, part.day, part.row_count, part.min_id, part.max_id,
        repr(within), tuple(query.docker_names), tuple(edges),
    )


def forget_histogram_counts() -> None:
    """Drop every remembered chart count (tests)."""
    with _histogram_cache_lock:
        _HISTOGRAM_CACHE.clear()


def _later_iso(bound: Optional[str], floor_s: int) -> str:
    """The later of a stored ISO time bound (None: no bound) and floor_s, as a stored ISO time."""
    floor_iso = us_to_iso(floor_s * 1_000_000)
    if bound is None:
        return floor_iso
    return bound if iso_to_us(bound) > floor_s * 1_000_000 else floor_iso


def _earlier_iso(bound: Optional[str], ceiling_s: int) -> str:
    """The earlier of a stored ISO time bound (None: no bound) and ceiling_s, as a stored ISO time."""
    ceiling_iso = us_to_iso(ceiling_s * 1_000_000)
    if bound is None:
        return ceiling_iso
    return bound if iso_to_us(bound) < ceiling_s * 1_000_000 else ceiling_iso


def _histogram_by_bar(
    part: day_store.Part, query: _PartQuery, edges: list[int], add: Callable[[int, int, int], None]
) -> None:
    """
    histogram() for one part without search words: one count per bucket, each a range of the time
    index summed by severity. About twice as fast as grouping by time step (which sorts every row,
    and can spill the sort to disk on a busy day) on an open day file: 56 against 125 ms for
    257,500 rows. With search words the full-text match would run once per bucket, so
    _histogram_part groups instead.
    """
    log_filter = query.log_filter
    from_us = iso_to_us(log_filter.from_ts) if log_filter.from_ts else None
    to_us = iso_to_us(log_filter.to_ts) if log_filter.to_ts else None
    sums = ", ".join(f"SUM(logs.severity = {severity})" for severity in range(8))
    cursor = part.conn.cursor()
    for start_s, end_s in zip(edges, edges[1:]):
        # The bucket [start, end) as inclusive microsecond bounds, inside the filter's own bounds
        start_us = start_s * 1_000_000 if from_us is None else max(start_s * 1_000_000, from_us)
        end_us = end_s * 1_000_000 - 1 if to_us is None else min(end_s * 1_000_000 - 1, to_us)
        if end_us < start_us or not part.overlaps(start_us, end_us):
            continue
        bar = dataclasses.replace(log_filter, from_ts=us_to_iso(start_us), to_ts=us_to_iso(end_us))
        where_sql, params = _PartQuery(bar, query.docker_names).where(part)
        row = cursor.execute(f"SELECT {sums} FROM logs {where_sql}", params).fetchone()
        for severity, cnt in enumerate(row):
            if cnt:
                add(start_s, severity, cnt)


def _histogram_part(
    part: day_store.Part, query: _PartQuery, step: int, add: Callable[[int, int, int], None]
) -> None:
    """histogram() for one part, grouped in its file by time step and severity."""
    where_sql, params = query.where(part)
    run_step = step * 1_000_000
    sql = f"SELECT logs.ts / :hist_step AS slot, logs.severity, COUNT(*) FROM logs {where_sql} GROUP BY slot, logs.severity"
    cursor = part.conn.cursor()

    def _run(run_params: dict[str, Any]) -> None:
        for slot, severity, cnt in cursor.execute(sql, {**run_params, "hist_step": run_step}).fetchall():
            if slot is not None:
                add(slot * step, severity, cnt)

    execute_with_fts_fallback(_run, params, query.log_filter.query, empty=None)


def _catalogue_hosts_exact(conn: sqlite3.Connection, part: day_store.Part, sources: tuple[str, ...]) -> bool:
    """
    True when the catalogue's host names select what an expanded host filter selects in a sealed
    file. The filter takes a row by its host name, or by its address unless it is a Docker row;
    the catalogue keeps only the name. So the file's stored sources (every distinct address, host
    and kind, when the list is complete) must show that each row from an address in the filter
    also has a host name in it. Docker rows are not set apart here, which only sends a file to be
    read when it need not be.
    """
    if not sources:
        return True
    rows = conn.execute(
        "SELECT source_ip, host FROM log_file_sources WHERE day = ? LIMIT ?",
        (part.day, day_store.SOURCES_STORED_LIMIT),
    ).fetchall()
    if len(rows) >= day_store.SOURCES_STORED_LIMIT or (not rows and part.row_count):
        return False
    wanted = set(sources)
    return all(host in wanted for ip, host in rows if ip in wanted)


def _histogram_from_catalogue(
    conn: sqlite3.Connection,
    part: day_store.Part,
    query: _PartQuery,
    add: Callable[[int, int, int], None],
) -> None:
    """
    histogram() for a sealed day file: its whole hours inside the filter's range from the
    catalogue, and the part hours at either end of the range from the file.
    """
    log_filter = query.log_filter
    from_us = iso_to_us(log_filter.from_ts) if log_filter.from_ts else 0
    to_us = iso_to_us(log_filter.to_ts) if log_filter.to_ts else 0
    # The filter's bounds are inclusive; the whole hours are those that start at or after the
    # start and end at or before the end
    whole_from = -(-from_us // 3_600_000_000) * 3600
    whole_to = (to_us // 3_600_000_000) * 3600
    criteria, values = "", []
    if log_filter.severity_max is not None:
        criteria += " AND severity <= ?"
        values.append(log_filter.severity_max)
    if log_filter.severities:
        criteria += f" AND severity IN ({', '.join('?' * len(log_filter.severities))})"
        values.extend(log_filter.severities)
    for column, names in (("host", log_filter.sources), ("app", log_filter.apps)):
        if names:
            criteria += f" AND {column} IN ({', '.join('?' * len(names))})"
            values.extend(names)
    for column, names in (("host", log_filter.exclude_sources), ("app", log_filter.exclude_apps)):
        if names:
            # A count without a host or app name is not one of the excluded
            criteria += f" AND ({column} IS NULL OR {column} NOT IN ({', '.join('?' * len(names))}))"
            values.extend(names)
    if whole_to > whole_from:
        rows = conn.execute(
            "SELECT hour, severity, SUM(count) FROM log_file_counts WHERE day = ? AND hour >= ? AND hour < ?"
            f"{criteria} GROUP BY hour, severity",
            (part.day, whole_from, whole_to, *values),
        ).fetchall()
        for hour, severity, cnt in rows:
            add(hour, severity, cnt)
    else:
        whole_from = whole_to = None  # type: ignore[assignment]

    # The rest of the range: before the first whole hour and after the last (or all of it)
    pieces = (
        [(from_us, whole_from * 1_000_000 - 1), (whole_to * 1_000_000, to_us)]
        if whole_from is not None
        else [(from_us, to_us)]
    )
    for start_us, end_us in pieces:
        if end_us < start_us or not part.overlaps(start_us, end_us):
            continue
        piece = dataclasses.replace(
            log_filter, from_ts=us_to_iso(start_us), to_ts=us_to_iso(end_us)
        )
        _histogram_part(part, _PartQuery(piece, query.docker_names), 3600, add)


def get_many(conn: sqlite3.Connection, log_ids: list[int]) -> list:
    """The logs with these ids that exist, oldest first, without received_at and facility."""
    if not log_ids:
        return []
    ids = tuple(log_ids)
    found = [p for p in day_store.parts(conn) if p.holds_any(ids)]
    rows: list = []
    for part in found:
        part_ids = [i for i in ids if part.min_id <= i <= part.max_id]  # type: ignore[operator]
        placeholders = ",".join("?" * len(part_ids))
        sql = (
            f"SELECT logs.id, {iso_sql('logs.ts')} AS timestamp, logs.source_ip, "
            "(SELECT name FROM hosts WHERE hosts.id = logs.host_id) AS source_alias, "
            "(SELECT name FROM apps WHERE apps.id = logs.app_id) AS app_name, "
            f"logs.severity, logs.message, {RAW_SQL} AS raw "
            f"FROM logs WHERE id IN ({placeholders}) ORDER BY ts ASC, id ASC"
        )
        rows.extend(part.conn.execute(sql, part_ids).fetchall())
    return rows if len(found) <= 1 else _oldest_first(rows)


def context(
    conn: sqlite3.Connection,
    log_id: int,
    before: int,
    after: int,
    same_app: bool = False,
    include_raw: bool = True,
) -> Optional[tuple[Any, list[Any], list[Any]]]:
    """
    The rows around one log, from the same host and, with same_app, the
    same app: (target, up to before earlier rows, up to after later rows), each list in time
    order. None when the log does not exist. The rows may come from other parts than the
    target's (the day before or after midnight UTC).
    """
    found = day_store.parts(conn)
    target = None
    for part in found:
        if part.holds_any((log_id,)):
            target = _context_target(part, log_id, include_raw)
            if target is not None:
                break
    if target is None:
        return None
    t_us = _row_us(target)
    before_parts = [p for p in found if p.min_ts is None or p.min_ts <= t_us]
    before_rows: list = []
    for part in before_parts:
        if len(before_rows) >= before and _row_us(before_rows[before - 1]) > part.newest_ts:
            break
        before_rows = _newest_first(before_rows + _context_rows(part, target, before, same_app, include_raw, older=True))[:before]
    after_parts = sorted(
        (p for p in found if p.max_ts is None or p.max_ts >= t_us),
        key=lambda p: (float("-inf") if p.min_ts is None else p.min_ts, p.min_id or 0),
    )
    after_rows: list = []
    for part in after_parts:
        if len(after_rows) >= after and part.min_ts is not None and _row_us(after_rows[after - 1]) < part.min_ts:
            break
        after_rows = _oldest_first(after_rows + _context_rows(part, target, after, same_app, include_raw, older=False))[:after]
    return target, _oldest_first(before_rows), after_rows


def _context_target(part: day_store.Part, log_id: int, include_raw: bool) -> Any:
    return part.conn.execute(f"SELECT {day_store.columns(include_raw)} FROM logs WHERE id = ?", (log_id,)).fetchone()


def _context_rows(part: day_store.Part, target: Any, limit: int, same_app: bool, include_raw: bool, older: bool) -> list:
    """Up to limit rows of target's host (and app) in one part, just older or just newer than target."""
    if limit <= 0:
        return []
    t_time, t_id = target["timestamp"], target["id"]
    direction, order = ("<", "DESC") if older else (">", "ASC")
    alias, source_ip = target["source_alias"], target["source_ip"]
    if alias is None:
        return []
    if alias == "":
        source_clause, source_params = "logs.host_id = (SELECT id FROM hosts WHERE name = '') AND logs.source_ip = ? ", (source_ip,)
    else:
        source_clause, source_params = "logs.host_id = (SELECT id FROM hosts WHERE name = ?) ", (alias,)
    if not same_app:
        app_clause, app_params = "", ()
    elif target["app_name"] is None:
        return []
    else:
        app_clause, app_params = "AND logs.app_id = (SELECT id FROM apps WHERE name = ?) ", (target["app_name"],)
    t_us = iso_to_us(t_time)
    return part.conn.execute(
        f"""
        SELECT {day_store.columns(include_raw)} FROM logs
        WHERE {source_clause}{app_clause}AND (logs.ts {direction} ? OR (logs.ts = ? AND logs.id {direction} ?))
        ORDER BY logs.ts {order}, logs.id {order}
        LIMIT ?
        """,
        (*source_params, *app_params, t_us, t_us, t_id, limit),
    ).fetchall()


# ---------------------------------------------------------------------------
# Hosts and apps seen (the facets)
# ---------------------------------------------------------------------------


@dataclass
class SeenNames:
    """
    The host and app names stored logs carry, each list at most scan_limit long (a longer list
    means more exist) and each pair list at most pair_limit long.
    """

    # (source_alias, a source_ip of that alias) for every non-empty alias
    aliases: list[tuple[str, str]]
    # source_ip of logs with no alias
    bare_ips: list[str]
    apps: list[str]
    # (source_alias, app_name, source_ip) for every non-empty alias and app pair
    alias_apps: list[tuple[str, str, str]]
    # (app_name, source_ip) of logs with no alias; empty when bare_ips is
    bare_ip_apps: list[tuple[str, str]]
    # The source kinds of each host name's rows in day files (day_files.KIND_*, 0 unknown); a name
    # only legacy rows carried is not listed, and is classed by name
    host_kinds: dict[str, frozenset[int]] = field(default_factory=dict)


def seen_names(conn: sqlite3.Connection, scan_limit: int, pair_limit: int) -> SeenNames:
    """
    The distinct host names, addresses and apps of every stored log, read with loose index
    skip-scans (one B-tree seek per distinct value), so a name with a single log is listed and
    the cost does not grow with the number of logs; a sealed day file's come from the sources its
    seal listed in logs.db. Across parts, the lists are merged and capped again.
    """
    found = day_store.parts(conn)
    if not found:
        return SeenNames([], [], [], [], [])
    results: list[SeenNames] = []
    # Per day file: each host's first (app, address) pair, when its index walk saw every triple
    walked: list[Optional[dict[str, tuple[str, str]]]] = []
    for part in found:
        # A sealed file's sources are listed in logs.db, so it is not opened (31 files took 0.15 s
        # warm and 3.8 s cold at 50M rows, growing with the days kept); today's file is walked
        stored = _sealed_seen(conn, part, scan_limit, pair_limit) if part.sealed else None
        seen, first_pair = stored if stored is not None else _day_seen(part.conn, scan_limit, pair_limit)
        results.append(seen)
        walked.append(first_pair)
    if len(results) == 1:
        return results[0]
    # Each host name is listed with the address of its first (app, address) pair, as one table gives
    first: dict[str, tuple[str, str]] = {}
    for part, seen, first_pair in zip(found, results, walked):
        names = [a for a, _ip in seen.aliases]
        pairs = {a: first_pair[a] for a in names if a in first_pair} if first_pair is not None else _alias_first_addresses(part, names)
        for alias, pair in pairs.items():
            if alias not in first or pair < first[alias]:
                first[alias] = pair
    aliases = {alias: ip for alias, (_app, ip) in first.items()}
    alias_apps: dict[tuple[str, str], str] = {}
    for seen in results:
        for alias, app, ip in seen.alias_apps:
            alias_apps[(alias, app)] = min(alias_apps.get((alias, app), ip), ip)
    bare_ips = sorted({ip for seen in results for ip in seen.bare_ips})[:scan_limit]
    host_kinds: dict[str, set[int]] = {}
    for seen in results:
        for host, kinds in seen.host_kinds.items():
            host_kinds.setdefault(host, set()).update(kinds)
    return SeenNames(
        host_kinds={host: frozenset(kinds) for host, kinds in host_kinds.items()},
        aliases=sorted(aliases.items(), key=lambda kv: (kv[0].casefold(), kv[0]))[:scan_limit],
        bare_ips=bare_ips,
        apps=sorted({app for seen in results for app in seen.apps}, key=lambda s: (s.casefold(), s))[:scan_limit],
        alias_apps=[
            (a, app, ip)
            for (a, app), ip in sorted(alias_apps.items(), key=lambda kv: (kv[0][0].casefold(), kv[0][0], kv[0][1].casefold(), kv[0][1]))
        ][:pair_limit],
        bare_ip_apps=sorted(
            {pair for seen in results for pair in seen.bare_ip_apps},
            key=lambda p: (p[0].casefold(), p[0], p[1]),
        )[:pair_limit] if bare_ips else [],
    )


def _alias_first_addresses(part: day_store.Part, aliases: list[str]) -> dict[str, tuple[str, str]]:
    """For each host name in one part, the (app, address) pair that sorts first: its address is the one listed."""
    found: dict[str, tuple[str, str]] = {}
    for alias in aliases:
        for app, ip in part.conn.execute(
            "SELECT (SELECT name FROM apps WHERE apps.id = logs.app_id), source_ip FROM logs "
            "WHERE host_id = (SELECT id FROM hosts WHERE name = ?) GROUP BY app_id, source_ip",
            (alias,),
        ).fetchall():
            if alias not in found or (app, ip) < found[alias]:
                found[alias] = (app, ip)
    return found


def _day_seen_names(day_conn: sqlite3.Connection, scan_limit: int, pair_limit: int) -> SeenNames:
    """seen_names() of one day file: one seek per distinct (address, app, host) in idx_logs_ip_app_host."""
    return _day_seen(day_conn, scan_limit, pair_limit)[0]


def _day_seen(
    day_conn: sqlite3.Connection, scan_limit: int, pair_limit: int
) -> tuple[SeenNames, Optional[dict[str, tuple[str, str]]]]:
    """_day_seen_names(), with each host's first (app, address) pair when the walk saw every triple (else None)."""
    walk_limit = _walk_limit(scan_limit, pair_limit)
    triples = day_store.distinct_sources(day_conn, walk_limit)
    return _seen_from_triples(triples, scan_limit, pair_limit, complete=len(triples) < walk_limit)


def _walk_limit(scan_limit: int, pair_limit: int) -> int:
    return 2 * pair_limit + 2 * scan_limit


def _sealed_seen(
    conn: sqlite3.Connection, part: day_store.Part, scan_limit: int, pair_limit: int
) -> Optional[tuple[SeenNames, Optional[dict[str, tuple[str, str]]]]]:
    """
    _day_seen() of a sealed file from the sources the seal stored in logs.db, without opening the
    file; None when that list cannot stand in for the walk: it reaches the walk's limit (which
    triples a capped walk keeps follows the file's index order), or it is missing (a file sealed
    before the list existed).
    """
    walk_limit = _walk_limit(scan_limit, pair_limit)
    triples = conn.execute(
        "SELECT source_ip, app, host, source_kind FROM log_file_sources WHERE day = ? LIMIT ?", (part.day, walk_limit)
    ).fetchall()
    if len(triples) >= walk_limit or (not triples and part.row_count):
        return None
    return _seen_from_triples(triples, scan_limit, pair_limit, complete=True)


def _seen_from_triples(
    triples: list, scan_limit: int, pair_limit: int, complete: bool
) -> tuple[SeenNames, Optional[dict[str, tuple[str, str]]]]:
    """SeenNames from a day file's (address, app, host) triples; the first pairs only when complete."""
    bare_ips: set[str] = set()
    apps: set[str] = set()
    alias_apps: dict[tuple[str, str], str] = {}
    bare_ip_apps: set[tuple[str, str]] = set()
    first_pair: dict[str, tuple[str, str]] = {}
    host_kinds: dict[str, set[int]] = {}
    for ip, app, host, kind in triples:
        if host:
            host_kinds.setdefault(host, set()).add(kind)
        if app:
            apps.add(app)
        if host:
            if host not in first_pair or (app, ip) < first_pair[host]:
                first_pair[host] = (app, ip)
            if app:
                alias_apps[(host, app)] = min(alias_apps.get((host, app), ip), ip)
        elif ip:
            bare_ips.add(ip)
            if app:
                bare_ip_apps.add((app, ip))
    seen = SeenNames(
        # Each host name with the address of its first (app, address) pair
        aliases=sorted(
            ((host, pair[1]) for host, pair in first_pair.items()),
            key=lambda kv: (kv[0].casefold(), kv[0]),
        )[:scan_limit],
        bare_ips=sorted(bare_ips)[:scan_limit],
        apps=sorted(apps, key=lambda s: (s.casefold(), s))[:scan_limit],
        alias_apps=[
            (a, app, ip)
            for (a, app), ip in sorted(alias_apps.items(), key=lambda kv: (kv[0][0].casefold(), kv[0][0], kv[0][1].casefold(), kv[0][1]))
        ][:pair_limit],
        bare_ip_apps=sorted(bare_ip_apps, key=lambda p: (p[0].casefold(), p[0], p[1]))[:pair_limit] if bare_ips else [],
        host_kinds={host: frozenset(kinds) for host, kinds in host_kinds.items()},
    )
    return seen, (first_pair if complete else None)


# ---------------------------------------------------------------------------
# Figures for the dashboard, the digest and the Storage page
# ---------------------------------------------------------------------------


@dataclass
class StoredFile:
    """One day file, for the Storage page."""

    day: str  # 'YYYY-MM-DD' (UTC)
    file_name: str
    state: str  # 'open' or 'sealed'
    row_count: Optional[int]
    size_bytes: Optional[int]
    max_ts: Optional[str]  # the newest log's own time (ISO, UTC)


def files(conn: sqlite3.Connection) -> list[StoredFile]:
    """
    Every day file in the catalogue (newest day first) with its logs and size. The open files' figures are brought up to date first when logs.db can
    be written (not during a Compact, which holds it: the figures of the last refresh are used).
    """
    if not _writes_day_files(conn):
        return []
    try:
        day_store.refresh_open_figures(conn)
    except sqlite3.OperationalError:
        pass
    found = []
    db_path = day_store.main_path(conn)
    for day, file_name, state, row_count in conn.execute(
        "SELECT day, file_name, state, row_count FROM log_files "
        "WHERE day != ? AND state IN ('open', 'sealed') ORDER BY day DESC",
        (LEGACY_DAY,),
    ).fetchall():
        # Sizes from the disk, so they are right even when the refresh above could not run
        size = day_store.file_bytes(db_path.parent / file_name) if db_path is not None else 0
        found.append(StoredFile(day, file_name, state, row_count, size, None))
    return found


def max_id(conn: sqlite3.Connection) -> int:
    """The highest log id stored (0 when there are none)."""
    return max((p.max_id or 0 for p in day_store.parts(conn)), default=0)


def count_rows(conn: sqlite3.Connection, after_id: Optional[int] = None) -> int:
    """How many logs are stored, or only those with an id above after_id."""
    total = 0
    for part in day_store.parts(conn):
        if after_id is None and part.row_count is not None:
            total += part.row_count
        elif after_id is None:
            total += part.conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0]
        elif part.max_id is not None and part.max_id > after_id:
            total += part.conn.execute("SELECT COUNT(*) FROM logs WHERE id > ?", (after_id,)).fetchone()[0]
    return total


@dataclass
class ErrorFigures:
    """Error counts of the last 24 hours (severity_counts: the row of per-severity counts) and the top offenders."""

    severity_counts: Any
    top_apps: list
    top_hosts: list


_ERROR_COUNT_COLUMNS = (
    "count_24h", "count_1h", "count_emergency", "count_alert", "count_critical", "count_error", "count_warning",
)


def error_figures(conn: sqlite3.Connection, since_1h: str, since_24h: str) -> ErrorFigures:
    """
    Error counts since since_24h and since_1h (UTC, stored layout) and the five apps and hosts
    with most errors (severity 3 or lower) since since_24h.
    """
    since_24h_us = _bound_us(since_24h)
    found = [p for p in day_store.parts(conn) if p.overlaps(since_24h_us, None)]
    counts = dict.fromkeys(_ERROR_COUNT_COLUMNS, 0)
    apps: dict[str, int] = {}
    hosts: dict[str, int] = {}
    for part in found:
        row = part.conn.execute(_ERROR_COUNTS_SQL, (iso_to_us(since_1h), since_24h_us)).fetchone()
        app_rows = part.conn.execute(
            "SELECT (SELECT name FROM apps WHERE apps.id = g.app_id), g.cnt FROM "
            "(SELECT app_id, COUNT(*) AS cnt FROM logs WHERE severity <= 3 AND ts >= ? GROUP BY +app_id) AS g",
            (since_24h_us,),
        ).fetchall()
        host_rows = part.conn.execute(_DAY_ERROR_HOSTS_SQL, (since_24h_us,)).fetchall()
        for name, value in zip(_ERROR_COUNT_COLUMNS, row):
            counts[name] += value or 0
        for name, cnt in app_rows:
            if name:
                apps[name] = apps.get(name, 0) + cnt
        for name, cnt in host_rows:
            hosts[name] = hosts.get(name, 0) + cnt
    top_apps = [{"app_name": n, "cnt": c} for n, c in sorted(apps.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    top_hosts = [{"host_val": n, "cnt": c} for n, c in sorted(hosts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    return ErrorFigures(counts, top_apps, top_hosts)


# A day file's errors per host since a time. Grouped by +host_id (as the apps by +app_id): grouped
# by the bare column, the planner skip-scanned the host index and read every row of the range
# for its severity (0.7 s on a 1.7M-row day), where the time index holds the severity
_DAY_ERROR_HOSTS_SQL = (
    "SELECT COALESCE(NULLIF((SELECT name FROM hosts WHERE hosts.id = g.host_id), ''), g.source_ip), g.cnt FROM "
    "(SELECT host_id, source_ip, COUNT(*) AS cnt FROM logs WHERE severity <= 3 AND ts >= ? "
    "GROUP BY +host_id, source_ip) AS g"
)


# A day file's errors per host, address and app since a time, for the digest; +host_id for the
# same reason (a whole-index scan, 19 times slower on a 300k-row day)
# Each host (with its address) and app that logged since a time, for the digest's count of sources
_DAY_DIGEST_SOURCES_SQL = """
    SELECT (SELECT name FROM hosts WHERE hosts.id = g.host_id), g.source_ip, (SELECT name FROM apps WHERE apps.id = g.app_id)
    FROM (SELECT host_id, source_ip, app_id FROM logs WHERE ts >= ? AND ts < ? GROUP BY +host_id, source_ip, app_id) AS g
"""
# The end of a window that has none: later than any stored time
_NO_END_US = 2**63 - 1


# The error totals and per-severity counts (warning included) share one pass over the
# 24-hour range of idx_logs_time_sev, so use conditional aggregation
_ERROR_COUNTS_SQL = """
    SELECT COALESCE(SUM(CASE WHEN severity <= 3 THEN 1 ELSE 0 END), 0) AS count_24h,
           COALESCE(SUM(CASE WHEN severity <= 3 AND ts >= ? THEN 1 ELSE 0 END), 0) AS count_1h,
           COALESCE(SUM(CASE WHEN severity = 0 THEN 1 ELSE 0 END), 0) AS count_emergency,
           COALESCE(SUM(CASE WHEN severity = 1 THEN 1 ELSE 0 END), 0) AS count_alert,
           COALESCE(SUM(CASE WHEN severity = 2 THEN 1 ELSE 0 END), 0) AS count_critical,
           COALESCE(SUM(CASE WHEN severity = 3 THEN 1 ELSE 0 END), 0) AS count_error,
           COALESCE(SUM(CASE WHEN severity = 4 THEN 1 ELSE 0 END), 0) AS count_warning
    FROM logs
    WHERE severity <= 4 AND ts >= ?
"""


@dataclass
class DigestFigures:
    """The daily digest's log figures for its window."""

    total_logs: int
    total_errors: int
    # Hosts, and Docker apps (one host, "docker", holds every container), that logged in the window,
    # as digest_sources gives them
    source_names: dict[str, str]

    @property
    def sources(self) -> int:
        return len(self.source_names)


def holds_logs_before(conn: sqlite3.Connection, iso: str) -> bool:
    """Whether any stored log is older than iso (from the day files' time ranges)."""
    bound = _bound_us(iso)
    return bound is not None and any(p.min_ts is not None and p.min_ts < bound for p in day_store.parts(conn))


def digest_sources(conn: sqlite3.Connection, since_iso: str, until_iso: Optional[str]) -> dict[str, str]:
    """
    The sources that logged from since_iso up to (not including) until_iso, or with no end when
    until_iso is None: hosts, and Docker apps (one host, "docker", holds every container), keyed by
    kind and lower-case name (so a name in another case is the same source), each with one of its
    names as stored (the newest day file's).
    """
    since_us = _bound_us(since_iso)
    until_us = _bound_us(until_iso)
    sources: dict[str, str] = {}
    for part in day_store.parts(conn):
        if not part.overlaps(since_us, until_us):
            continue
        for alias, ip, app in part.conn.execute(_DAY_DIGEST_SOURCES_SQL, (since_us, _NO_END_US if until_us is None else until_us)).fetchall():
            docker = (ip or "").lower() == "docker" or (alias or "").lower() == "docker"
            name = (app or NO_APP_NAME) if docker else (alias or ip or "unknown")
            sources.setdefault(f"app:{(app or '').lower()}" if docker else f"host:{(alias or ip or '').lower()}", name)
    return sources


def digest_figures(conn: sqlite3.Connection, since_iso: str) -> DigestFigures:
    """Logs, errors (severity 3 or lower) and sources (hosts, or Docker apps) since since_iso."""
    since_us = _bound_us(since_iso)
    found = [p for p in day_store.parts(conn) if p.overlaps(since_us, None)]
    total_logs = total_errors = 0
    for part in found:
        total_logs += part.conn.execute("SELECT COUNT(*) FROM logs WHERE ts >= ?", (since_us,)).fetchone()[0]
        total_errors += part.conn.execute("SELECT COUNT(*) FROM logs WHERE severity <= 3 AND ts >= ?", (since_us,)).fetchone()[0]
    return DigestFigures(total_logs, total_errors, digest_sources(conn, since_iso, None))


@dataclass(frozen=True)
class SourceCounts:
    """Logs per host and per app since a time, every one of them (the caller takes the top)."""

    total: int
    hosts: dict[str, int]
    apps: dict[str, int]


def source_counts(conn: sqlite3.Connection, since_us: int) -> SourceCounts:
    """
    Logs per host and per app whose own time is since_us or later, for the Storage page's top
    sources. A sealed day file is read from the catalogue's hourly counts (since_us is meant to
    be the start of an hour; the hour holding it is counted whole), an open one is counted with
    its host and app indexes.
    """
    hosts: dict[str, int] = {}
    apps: dict[str, int] = {}

    def add(into: dict[str, int], rows) -> None:
        # A log without an app name under the name the app filters read for it (hosts without a
        # name are counted by address before they get here)
        missing = NO_APP_NAME if into is apps else "unknown"
        for name, cnt in rows:
            key = name or missing
            into[key] = into.get(key, 0) + cnt

    for part in day_store.parts(conn):
        if not part.overlaps(since_us, None):
            continue
        if part.sealed:
            hour_from = since_us // 1_000_000 - (since_us // 1_000_000) % 3600
            host_rows = conn.execute(
                "SELECT host, SUM(count) FROM log_file_counts WHERE day = ? AND hour >= ? GROUP BY host",
                (part.day, hour_from),
            ).fetchall()
            add(apps, conn.execute(
                "SELECT app, SUM(count) FROM log_file_counts WHERE day = ? AND hour >= ? GROUP BY app",
                (part.day, hour_from),
            ).fetchall())
            if any(name == "" for name, _ in host_rows):
                # The counts keep no address: read those rows from the file
                host_rows = [r for r in host_rows if r[0] != ""] + _unnamed_host_rows(part, hour_from * 1_000_000)
            add(hosts, host_rows)
            continue
        # An open file: each GROUP BY reads one index (host or app, then time) and no table row
        host_rows = part.conn.execute(
            "SELECT (SELECT name FROM hosts WHERE hosts.id = g.host_id), g.cnt FROM "
            "(SELECT host_id, COUNT(*) AS cnt FROM logs WHERE ts >= ? GROUP BY host_id) AS g",
            (since_us,),
        ).fetchall()
        if any(name == "" for name, _ in host_rows):
            host_rows = [r for r in host_rows if r[0] != ""] + _unnamed_host_rows(part, since_us)
        add(hosts, host_rows)
        add(apps, part.conn.execute(
            "SELECT (SELECT name FROM apps WHERE apps.id = g.app_id), g.cnt FROM "
            "(SELECT app_id, COUNT(*) AS cnt FROM logs WHERE ts >= ? GROUP BY app_id) AS g",
            (since_us,),
        ).fetchall())
    return SourceCounts(sum(hosts.values()), hosts, apps)


def _unnamed_host_rows(part: day_store.Part, since_us: int) -> list[tuple[str, int]]:
    """A day file's logs with no host name, counted by address (as the Console names them)."""
    return part.conn.execute(
        "SELECT source_ip, COUNT(*) FROM logs WHERE host_id IN (SELECT id FROM hosts WHERE name = '') "
        "AND ts >= ? GROUP BY source_ip",
        (since_us,),
    ).fetchall()


# (hour start in UTC seconds, host name or, for a log with none, its address, app, severity, count)
HourlyCount = tuple[int, str, str, int, int]


@dataclass(frozen=True)
class CountedDay:
    """A day file as the Storage insights read it; `stamp` changes whenever its counts can have."""

    day: str
    sealed: bool
    stamp: tuple


def counted_days(conn: sqlite3.Connection) -> list[CountedDay]:
    """Every day file holding logs, oldest first."""
    if not _writes_day_files(conn):
        return []
    with _generation_lock:
        generation = _change_generation
    return [
        CountedDay(day, state == "sealed", (state, sealed_at, generation))
        for day, state, sealed_at in conn.execute(
            "SELECT day, state, sealed_at FROM log_files WHERE day != ? AND state IN ('open', 'sealed') ORDER BY day",
            (LEGACY_DAY,),
        ).fetchall()
    ]


def hourly_counts(conn: sqlite3.Connection, day: CountedDay) -> list[HourlyCount]:
    """
    A day file's logs counted by hour (of their own time), host, app and severity: a sealed file's
    from the catalogue, an open file's from the file itself. Logs with no host name are counted by
    address, read from the file, as the Console names them.
    """
    db_path = day_store.main_path(conn)
    if db_path is None:
        return []
    path = day_files.day_path(db_path, day.day)
    if day.sealed:
        rows = conn.execute(
            "SELECT hour, host, app, severity, count FROM log_file_counts WHERE day = ?", (day.day,)
        ).fetchall()
    else:
        day_conn = day_store.connection(path)
        rows = [] if day_conn is None else [(*key, cnt) for key, cnt in day_store.hourly_counts(day_conn).items()]
    if not any(row[1] == "" for row in rows):
        return rows
    day_conn = day_store.connection(path)
    if day_conn is None:
        return [r for r in rows if r[1] != ""]
    return [r for r in rows if r[1] != ""] + day_store.unnamed_host_hourly_counts(day_conn)
