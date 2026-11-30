"""
AutoDisableQueue: storing the automatic disable of alert and drop rules whose pattern keeps
timing out. When a rule trips is RuleTimeoutTracker's job (test_regex_validator.py); each rule
engine's own tests check that a timing-out rule disables itself through this queue.
"""

import logging
import sqlite3
from contextlib import closing, contextmanager
from types import SimpleNamespace

import pytest

from app.services.rule_auto_disable import AUTO_DISABLE_MAX_ATTEMPTS, AutoDisableQueue

log = logging.getLogger("test.rule_auto_disable")


@pytest.fixture
def db():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE alert_rules (id INTEGER PRIMARY KEY, is_enabled INTEGER)")
        conn.executemany("INSERT INTO alert_rules VALUES (?, 1)", [(1,), (2,), (3,)])
        conn.commit()
        yield conn


def _connect(conn, fail: list[int] | None = None):
    """A connect() for store(); fail[0] says how many more writes fail as a locked database would."""
    @contextmanager
    def connect():
        if fail and fail[0] > 0:
            fail[0] -= 1
            raise sqlite3.OperationalError("database is locked")
        yield conn
    return connect


def _enabled(conn) -> dict[int, int]:
    return dict(conn.execute("SELECT id, is_enabled FROM alert_rules").fetchall())


def _queue() -> AutoDisableQueue:
    return AutoDisableQueue("alert_rules", "alert rule", log, "with the next batch")


def test_only_rule_tables_are_accepted():
    with pytest.raises(ValueError):
        AutoDisableQueue("users", "user", log, "later")


def test_a_queued_rule_stays_out_of_a_reload_until_its_write_lands(db):
    queue = _queue()
    rules = [SimpleNamespace(id=1), SimpleNamespace(id=2)]
    queue.add(2)
    queue.add(2)
    assert queue.queued() == [2] and queue.pending() == {2}
    # A rules edit reloads the cache while the database still says enabled
    assert [r.id for r in queue.without_pending(rules)] == [1]

    assert queue.store(_connect(db)) is True
    assert _enabled(db) == {1: 1, 2: 0, 3: 1}
    assert queue.queued() == [] and queue.pending() == set()
    assert queue.without_pending(rules) == rules
    assert queue.store(_connect(db)) is False  # nothing left to write


def test_a_failed_write_is_queued_again_and_the_rule_stays_off(db, caplog):
    caplog.set_level(logging.WARNING, logger=log.name)
    queue = _queue()
    queue.add(3)
    fail = [1]
    assert queue.store(_connect(db, fail)) is False
    assert _enabled(db)[3] == 1
    assert queue.queued() == [3] and queue.pending() == {3}
    warning = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warning) == 1
    assert "alert rule 3 (attempt 1 of" in warning[0].getMessage()
    assert "retrying with the next batch" in warning[0].getMessage()

    assert queue.store(_connect(db, fail)) is True
    assert _enabled(db)[3] == 0
    assert queue.pending() == set()


def test_the_write_gives_up_after_the_attempt_limit(db, caplog):
    caplog.set_level(logging.WARNING, logger=log.name)
    queue = _queue()
    queue.add(1)
    fail = [1000]
    for _ in range(AUTO_DISABLE_MAX_ATTEMPTS + 2):
        queue.store(_connect(db, fail))
    assert fail[0] == 1000 - AUTO_DISABLE_MAX_ATTEMPTS
    assert queue.queued() == []
    # Still off in memory until LogShed restarts
    assert queue.pending() == {1}
    gave_up = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(gave_up) == 1
    assert "stays off until LogShed restarts" in gave_up[0].getMessage()
    assert _enabled(db)[1] == 1
