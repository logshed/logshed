"""Database helpers shared by the test modules."""

from contextlib import contextmanager

from app.core.migrations import get_connection


@contextmanager
def open_db(db_path, row_factory=None, connect=get_connection):
    """
    Open a connection that commits on success, rolls back on an error and is always closed.

    `with sqlite3.connect(...) as conn:` alone commits but leaves the connection open, and
    Python 3.13 and later warn about every connection freed without `close()`.
    """
    conn = connect(str(db_path))
    if row_factory is not None:
        conn.row_factory = row_factory
    try:
        with conn:
            yield conn
    finally:
        conn.close()



def store_logs(db_path, *entries: dict) -> list[int]:
    """
    Store log rows through the log store, as ingest does, and return their ids. Each entry
    holds the row fields (timestamp, received_at, source_ip, source_alias, app_name, facility,
    severity, message, raw); a missing received_at is the timestamp.
    """
    from app.services import log_store

    rows = [{"received_at": e.get("timestamp"), **e} for e in entries]
    with open_db(db_path) as conn:
        log_store.insert_rows(conn, rows)
    return [row["id"] for row in rows]


def stored_logs(db_path) -> list[dict]:
    """Every stored log (in day files and the legacy table) as a dict of its row fields, by id."""
    import sqlite3

    from app.services import log_store
    from app.services.log_query import LogFilter

    with open_db(db_path, sqlite3.Row) as conn:
        total = log_store.count_rows(conn)
        _, rows = log_store.search(conn, LogFilter(), fetch=max(total, 1), count_limit=max(total, 1))
    return sorted((dict(r) for r in rows), key=lambda r: r["id"])


def count_logs(db_path) -> int:
    """How many logs are stored, in day files and the legacy table."""
    from app.services import log_store

    with open_db(db_path) as conn:
        return log_store.count_rows(conn)


def fts_matches(db_path, term: str) -> int:
    """
    How many rows match a full-text term in the legacy logs_fts and every day file's, read
    directly (a search through the store would wake the indexer itself).
    """
    import sqlite3
    from pathlib import Path

    total = 0
    with open_db(db_path) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'logs_fts'").fetchone():
            total += conn.execute("SELECT COUNT(*) FROM logs_fts WHERE logs_fts MATCH ?", (term,)).fetchone()[0]
    for day_file in sorted(Path(db_path).parent.glob("logs-*-UTC.db")):
        with open_db(day_file, connect=lambda p: sqlite3.connect(p)) as conn:
            total += conn.execute("SELECT COUNT(*) FROM logs_fts WHERE logs_fts MATCH ?", (term,)).fetchone()[0]
    return total


_LEGACY_COLUMNS = ("timestamp", "received_at", "source_ip", "source_alias", "app_name", "facility", "severity", "message", "raw")


def insert_legacy_rows(db_path, *rows: dict) -> None:
    """
    Store rows in the legacy logs table by plain SQL, as 1.3.x stored them (the one way tests make
    legacy rows: the log store writes only day files). Each row holds the row fields; a missing
    received_at is the timestamp, raw is the message, and the rest get the column defaults.
    """
    defaults = {"source_ip": "", "source_alias": "", "app_name": "", "facility": 1, "severity": 6, "message": ""}
    values = []
    for row in rows:
        full = {**defaults, **row}
        full.setdefault("received_at", full["timestamp"])
        full.setdefault("raw", full["message"])
        values.append(tuple(full[c] for c in _LEGACY_COLUMNS))
    with open_db(db_path) as conn:
        conn.executemany(
            f"INSERT INTO logs ({', '.join(_LEGACY_COLUMNS)}) VALUES ({', '.join('?' * len(_LEGACY_COLUMNS))})",
            values,
        )


def make_upgraded_with_legacy(db_path, *rows: dict) -> None:
    """
    A database as an upgrade from 1.3.x leaves it: built to schema 3, given `rows` in the logs
    table (insert_legacy_rows), then migrated to the latest schema, so the catalogue's legacy
    entry has the rows' figures.
    """
    from unittest import mock

    import app.core.migrations as migrations_mod

    with mock.patch.object(migrations_mod, "MIGRATIONS", migrations_mod.MIGRATIONS[:3]):
        migrations_mod.run_migrations(db_path)
    insert_legacy_rows(db_path, *rows)
    migrations_mod.run_migrations(db_path, backup=False)


_PLAIN_LOGS_TABLE = """
CREATE TABLE logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME NOT NULL,
    received_at DATETIME NOT NULL,
    source_ip TEXT NOT NULL,
    source_alias TEXT,
    source_kind INTEGER NOT NULL DEFAULT 0,
    app_name TEXT,
    facility INTEGER NOT NULL DEFAULT 1,
    severity INTEGER NOT NULL DEFAULT 6,
    message TEXT NOT NULL,
    raw TEXT NOT NULL
)
"""


def insert_logs_sql(conn, sql: str, params=(), *, many: bool = False):
    """
    Store the rows an `INSERT INTO logs (...) VALUES (...)` statement describes, through the log
    store (into day files), so a test can keep its plain SQL seed. The statement runs against a
    scratch table of the old shape, which fills in the column defaults; its rows are then stored
    in the order they were inserted. `conn` is the connection of the database to store them in.
    Returns an object with `lastrowid`, the id of the last row stored.
    """
    import sqlite3

    from app.services import log_store

    conn = getattr(conn, "connection", conn)  # a cursor stands for its connection
    scratch = sqlite3.connect(":memory:")
    scratch.row_factory = sqlite3.Row
    try:
        scratch.execute(_PLAIN_LOGS_TABLE)
        (scratch.executemany if many else scratch.execute)(sql, params)
        rows = [dict(r) for r in scratch.execute("SELECT * FROM logs ORDER BY id")]
    finally:
        scratch.close()
    for row in rows:
        row.pop("id")
    if conn.in_transaction:
        conn.commit()
    log_store.insert_rows(conn, rows)
    from types import SimpleNamespace

    return SimpleNamespace(lastrowid=rows[-1]["id"] if rows else None)


def insert_logs_sql_many(conn, sql: str, params) -> None:
    """insert_logs_sql for a statement run once for each of several parameter rows (executemany)."""
    insert_logs_sql(conn, sql, params, many=True)


def set_log_message(db_path, log_id: int, message: str) -> None:
    """Make the stored log log_id read message (its raw line the same), in the day file that holds it."""
    from app.services import day_store

    with open_db(db_path) as conn:
        for part in day_store.parts(conn):
            if part.min_id is not None and part.min_id <= log_id <= part.max_id:
                part.conn.execute(
                    "UPDATE logs SET message = ?, raw = NULL, raw_kind = 0 WHERE id = ?", (message, log_id)
                )
                part.conn.commit()
                return
    raise AssertionError(f"no stored log {log_id}")
