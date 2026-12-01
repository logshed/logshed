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
