"""
Which logs belong to a mined pattern.

Logs keep no pattern id (the day files are not changed by mining), so membership is worked out
from the stored templates: each app gets a DrainMiner loaded with its patterns, and a line belongs
to the pattern the miner would put it in (pattern_miner.DrainMiner.best_match), or to the app's
overflow pattern when none is similar enough. Each line is tokenized once and compared only with
the templates of the leaves it routes to and the app's variable templates with the same first
routing keys, so the overflow pattern costs no more than any other,
and a line belongs to one pattern only, as it is counted.

Matchers are cached per app and rebuilt when the pattern worker has changed templates since
(pattern_worker.pattern_generation). The REST search rebuilds a stale matcher at once; the live
stream, whose filter runs in the broadcaster's thread, keeps the one it has while a fresh one is
built in the background.
"""

import logging
import sqlite3
import threading
from dataclasses import dataclass
from typing import Optional

from app.core.migrations import get_connection
from app.core.pattern_miner import DrainMiner, tokenize_message
from app.services.pattern_worker import pattern_generation

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AppMatcher:
    """An app's stored templates as a read-only DrainMiner, and the generation it was built at."""

    app_name: str
    generation: int
    miner: DrainMiner
    overflow_id: Optional[int]
    db_file: str

    def classify(self, message: str) -> Optional[int]:
        """The id of the pattern a line of this app belongs to (its overflow pattern's when none is similar)."""
        node = self.miner.best_match(self.app_name, tokenize_message(message))
        return node.pattern_id if node is not None else self.overflow_id


# By (database file, app name)
_cache: dict[tuple[str, str], AppMatcher] = {}
_cache_lock = threading.Lock()
_building: set[tuple[str, str]] = set()


def _db_file(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT file FROM pragma_database_list WHERE name = 'main'").fetchone()
    return str(row[0] or "") if row else ""


def _build(conn: sqlite3.Connection, app_name: str, db_file: str) -> AppMatcher:
    # The generation is read before the templates: a change committed in between leaves the
    # matcher marked stale, so it is built again
    generation = pattern_generation()
    miner = DrainMiner()
    overflow_id: Optional[int] = None
    rows = conn.execute(
        "SELECT id, template, is_overflow FROM log_patterns WHERE app_name = ? ORDER BY id ASC", (app_name,)
    ).fetchall()
    for pid, template, is_overflow in rows:
        if is_overflow:
            overflow_id = int(pid)
        else:
            miner.load_existing(int(pid), app_name, str(template or ""), False)
    matcher = AppMatcher(app_name, generation, miner, overflow_id, db_file)
    with _cache_lock:
        current = _cache.get((db_file, app_name))
        if current is None or current.generation <= generation:
            _cache[(db_file, app_name)] = matcher
    return matcher


def matcher_for(conn: sqlite3.Connection, app_name: str) -> AppMatcher:
    """The app's matcher, built again first when templates changed since."""
    db_file = _db_file(conn)
    with _cache_lock:
        cached = _cache.get((db_file, app_name))
    if cached is not None and cached.generation == pattern_generation():
        return cached
    return _build(conn, app_name, db_file)


def _refresh_in_background(db_file: str, app_name: str) -> None:
    key = (db_file, app_name)
    with _cache_lock:
        if key in _building:
            return
        _building.add(key)

    def run() -> None:
        try:
            conn = get_connection(db_file)
            try:
                _build(conn, app_name, db_file)
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("Could not rebuild the pattern matcher of %s: %s", app_name, exc)
        finally:
            with _cache_lock:
                _building.discard(key)

    threading.Thread(target=run, name="pattern-matcher", daemon=True).start()


def forget_matchers() -> None:
    """Drop every cached matcher (tests)."""
    with _cache_lock:
        _cache.clear()


@dataclass
class PatternMembership:
    """Tells whether a line belongs to one pattern."""

    pattern_id: int
    app_name: str
    is_overflow: bool
    template: str
    sample_message: str
    matcher: AppMatcher
    # True for the live stream: a stale matcher is replaced in the background, never waited for
    live: bool = False

    @classmethod
    def load(cls, conn: sqlite3.Connection, pattern_id: int, live: bool = False) -> Optional["PatternMembership"]:
        """The membership test of a stored pattern, or None when there is no such pattern."""
        row = conn.execute(
            "SELECT app_name, template, sample_message, is_overflow FROM log_patterns WHERE id = ?", (pattern_id,)
        ).fetchone()
        if not row:
            return None
        app_name = str(row[0] or "")
        return cls(
            pattern_id, app_name, bool(row[3]), str(row[1] or ""), str(row[2] or ""),
            matcher_for(conn, app_name), live,
        )

    def contains(self, app_name: str, message: str) -> bool:
        """True when a line of app_name belongs to this pattern."""
        if app_name != self.app_name:
            return False
        if self.live and self.matcher.generation != pattern_generation():
            with _cache_lock:
                fresher = _cache.get((self.matcher.db_file, self.app_name))
            if fresher is not None and fresher.generation > self.matcher.generation:
                self.matcher = fresher
            if self.matcher.generation != pattern_generation():
                _refresh_in_background(self.matcher.db_file, self.app_name)
        return self.matcher.classify(message) == self.pattern_id
