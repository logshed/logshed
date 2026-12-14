"""
Which mined patterns are new: shapes of log line LogShed had not seen on any host before.

A pattern is new while all of these hold:
- it was made after the miner's baseline (baseline_complete_at): patterns made while the miner
  catches up with stored logs, after an upgrade, a restore or a Docker app rename, are the baseline;
- it was made at least WARMUP_SECONDS after its app's first pattern (pattern_apps): a newly added
  host or container brings dozens of shapes at once, and none of them is news;
- its first log is less than NEW_FOR_SECONDS old: a pattern made while older days are mined again
  (after a delete or a host rename) has old logs and is not news either.

A pattern known on one host and first seen on another is not new: novelty is per pattern, not per
host. The overflow pattern of an app at its cap is never new.

Times are compared with SQLite's unixepoch(), since created_at is written as +00:00 and first_seen
as the log's Z time.
"""

import datetime
import sqlite3
from typing import Iterable, Optional

from app.services.pattern_worker import BASELINE_KEY

NEW_FOR_SECONDS = 24 * 3600
WARMUP_SECONDS = 24 * 3600
# Severity of an error pattern for the metrics and Home Assistant: error, critical, alert, emergency
ERROR_SEVERITY_MAX = 3


def _new_since_iso(now: Optional[datetime.datetime] = None) -> str:
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return (now - datetime.timedelta(seconds=NEW_FOR_SECONDS)).isoformat(timespec="seconds")


def new_pattern_clause(alias: str = "p", now: Optional[datetime.datetime] = None) -> tuple[str, list[object]]:
    """
    A WHERE clause (and its parameters) true for the new patterns of log_patterns under alias.
    With no baseline yet, nothing is new.
    """
    clause = (
        f"({alias}.is_overflow = 0"
        f" AND unixepoch({alias}.created_at) > (SELECT unixepoch(value) FROM pattern_miner_info WHERE key = ?)"
        f" AND unixepoch({alias}.created_at) >= (SELECT unixepoch(first_created_at) + ? FROM pattern_apps"
        f" WHERE pattern_apps.app_name = {alias}.app_name)"
        f" AND unixepoch({alias}.first_seen) >= unixepoch(?))"
    )
    return clause, [BASELINE_KEY, WARMUP_SECONDS, _new_since_iso(now)]


def new_pattern_ids(conn: sqlite3.Connection, ids: Iterable[int], now: Optional[datetime.datetime] = None) -> set[int]:
    """The ids among these patterns that are new."""
    wanted = sorted({int(i) for i in ids})
    if not wanted:
        return set()
    clause, params = new_pattern_clause("p", now)
    found: set[int] = set()
    # Chunked under SQLite's parameter limit
    for start in range(0, len(wanted), 500):
        chunk = wanted[start:start + 500]
        rows = conn.execute(
            f"SELECT p.id FROM log_patterns p WHERE p.id IN ({','.join('?' * len(chunk))}) AND {clause}",
            [*chunk, *params],
        ).fetchall()
        found.update(int(r[0]) for r in rows)
    return found


def new_error_patterns(
    conn: sqlite3.Connection, limit: int = 10, now: Optional[datetime.datetime] = None
) -> tuple[int, list[tuple[str, str, str, int]]]:
    """
    How many new patterns have an error or worse log (min_severity <= ERROR_SEVERITY_MAX), and the
    newest up to limit as (app, template, first_seen, min_severity). Templates are as stored: redact
    them before they leave LogShed.
    """
    clause, params = new_pattern_clause("p", now)
    where = f"p.min_severity <= ? AND {clause}"
    count = int(conn.execute(f"SELECT COUNT(*) FROM log_patterns p WHERE {where}", [ERROR_SEVERITY_MAX, *params]).fetchone()[0])
    rows = conn.execute(
        f"""
        SELECT p.app_name, p.template, p.first_seen, p.min_severity FROM log_patterns p
        WHERE {where} ORDER BY p.first_seen DESC, p.id DESC LIMIT ?
        """,
        [ERROR_SEVERITY_MAX, *params, limit],
    ).fetchall()
    return count, [(str(r[0] or ""), str(r[1] or ""), str(r[2] or ""), int(r[3])) for r in rows]
