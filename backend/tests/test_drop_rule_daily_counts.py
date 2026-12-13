"""
Drop rule counts kept per UTC day (drop_rule_daily_counts), for the Storage insights chart of what
the drop rules saved: written at each count flush, removed with their rule and by the retention prune.
"""
import datetime
from pathlib import Path

import pytest

from app.core.migrations import (
    get_connection,
    migrate_v1,
    migrate_v2,
    migrate_v3,
    migrate_v4,
    migrate_v5,
    run_migrations,
)
from app.services.drop_filter import DropFilter
from app.services.retention import execute_prune
from tests.db_helpers import open_db


def _today() -> str:
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


def _days_ago(n: int) -> str:
    return (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=n)).isoformat()


def _add_rule(db_file: Path, message: str) -> int:
    with open_db(db_file) as conn:
        cur = conn.execute(
            "INSERT INTO drop_rules (message_pattern, is_regex, is_enabled, created_at) "
            "VALUES (?, 0, 1, datetime('now'))",
            (message,),
        )
        conn.commit()
        return cur.lastrowid


def _daily_rows(db_file: Path) -> list[tuple]:
    with open_db(db_file) as conn:
        return conn.execute("SELECT day, rule_id, count FROM drop_rule_daily_counts ORDER BY day, rule_id").fetchall()


@pytest.fixture
def db_file(tmp_path: Path) -> Path:
    path = tmp_path / "logs.db"
    run_migrations(path)
    return path


def test_a_flush_adds_its_counts_to_todays_row_for_each_rule(db_file: Path):
    first = _add_rule(db_file, "first")
    second = _add_rule(db_file, "second")
    flt = DropFilter(db_file)
    for _ in range(3):
        flt.should_drop("srv", "10.0.0.1", "app", "first line")
    flt.should_drop("srv", "10.0.0.1", "app", "second line")
    assert flt.flush_counts() == 4
    flt.should_drop("srv", "10.0.0.1", "app", "first again")
    assert flt.flush_counts() == 1

    assert _daily_rows(db_file) == [(_today(), first, 4), (_today(), second, 1)]


def test_a_flush_for_a_rule_deleted_since_the_drop_adds_no_row(db_file: Path):
    rule = _add_rule(db_file, "gone")
    flt = DropFilter(db_file)
    flt.should_drop("srv", "10.0.0.1", "app", "gone soon")
    with open_db(db_file) as conn:
        conn.execute("DELETE FROM drop_rules WHERE id = ?", (rule,))
        conn.commit()

    assert flt.flush_counts() == 1
    assert _daily_rows(db_file) == []


def test_deleting_a_rule_deletes_its_daily_rows(db_file: Path):
    kept = _add_rule(db_file, "kept")
    deleted = _add_rule(db_file, "deleted")
    with open_db(db_file) as conn:
        conn.executemany(
            "INSERT INTO drop_rule_daily_counts (day, rule_id, count) VALUES (?, ?, 5)",
            [(_days_ago(1), kept), (_days_ago(1), deleted), (_today(), deleted)],
        )
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM drop_rules WHERE id = ?", (deleted,))
        conn.commit()

    assert _daily_rows(db_file) == [(_days_ago(1), kept, 5)]


def test_the_retention_prune_removes_days_before_the_cutoff(db_file: Path):
    rule = _add_rule(db_file, "old")
    with open_db(db_file) as conn:
        conn.executemany(
            "INSERT INTO drop_rule_daily_counts (day, rule_id, count) VALUES (?, ?, 1)",
            [(_days_ago(10), rule), (_days_ago(8), rule), (_days_ago(6), rule), (_today(), rule)],
        )
        conn.commit()

    execute_prune(db_file, retention_days=7, index_pending=False)

    assert [r[0] for r in _daily_rows(db_file)] == [_days_ago(6), _today()]


def test_migration_v5_to_v6_creates_the_daily_table(tmp_path: Path):
    db_file = tmp_path / "upgrade.db"
    conn = get_connection(db_file)
    try:
        for fn, ver in [(migrate_v1, 1), (migrate_v2, 2), (migrate_v3, 3), (migrate_v4, 4), (migrate_v5, 5)]:
            with conn:
                fn(conn)
                conn.execute(f"PRAGMA user_version = {ver}")
        conn.execute(
            "INSERT INTO drop_rules (message_pattern, is_regex, is_enabled, dropped_count, created_at) "
            "VALUES ('kept', 0, 1, 7, datetime('now'))"
        )
        conn.commit()
    finally:
        conn.close()

    run_migrations.uncached(db_file)

    with open_db(db_file) as conn:
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'drop_rule_daily_counts'").fetchone()[0]
        assert "WITHOUT ROWID" in sql
        assert conn.execute("SELECT dropped_count FROM drop_rules").fetchone()[0] == 7
    # The upgrade starts with no history: totals from before it are not spread over days
    assert _daily_rows(db_file) == []
    flt = DropFilter(db_file)
    flt.should_drop("srv", "10.0.0.1", "app", "kept line")
    flt.flush_counts()
    assert _daily_rows(db_file) == [(_today(), 1, 1)]
