"""Tests for the chunked retroactive alias backfills (host aliases and Docker endpoint aliases) in the day files."""

from tests.db_helpers import insert_logs_sql_many
from pathlib import Path

import pytest

from app.api.aliases import _batch_update_log_aliases
from app.api.docker_hosts import _batch_update_docker_aliases
from app.core.migrations import get_connection, run_migrations
from app.services import log_store
from app.services.log_query import LogFilter

ROWS = 350
BATCH = 100


@pytest.fixture
def conn(tmp_path: Path):
    db_file = tmp_path / "alias_backfill.db"
    run_migrations(db_file)
    c = get_connection(db_file)
    try:
        yield c
    finally:
        c.close()


def _seed(conn, source_ip: str, source_alias: str, count: int = ROWS, kind: int = 0) -> None:
    insert_logs_sql_many(conn, """
        INSERT INTO logs (timestamp, received_at, source_ip, source_alias, source_kind, app_name, facility, severity, message, raw)
        VALUES ('2026-10-12T00:00:00Z', '2026-10-12T00:00:00Z', ?, ?, ?, 'app', 1, 6, 'm', 'm')
        """,
        [(source_ip, source_alias, kind)] * count,
    )
    # Unrelated rows interleaved at the end so the target rows are not the newest ones only
    insert_logs_sql_many(conn, """
        INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
        VALUES ('2026-10-12T00:00:00Z', '2026-10-12T00:00:00Z', '10.1.1.1', '10.1.1.1', 'other', 1, 6, 'm', 'm')
        """,
        [()] * 50,
    )
    conn.commit()


def _aliases(conn, source_ip: str) -> set:
    total = log_store.count_rows(conn)
    _, rows = log_store.search(conn, LogFilter(), fetch=max(total, 1), count_limit=max(total, 1))
    return {r["source_alias"] for r in rows if r["source_ip"] == source_ip}


def test_host_alias_backfill_renames_every_row_of_the_address_in_batches(conn, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    _seed(conn, "192.168.1.50", "192.168.1.50")
    _batch_update_log_aliases(conn, "192.168.1.50", "nas", batch_size=BATCH)
    assert _aliases(conn, "192.168.1.50") == {"nas"}
    assert _aliases(conn, "10.1.1.1") == {"10.1.1.1"}


def test_primary_docker_alias_backfill_renames_every_row_in_batches(conn, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    _seed(conn, "docker", "docker", kind=2)
    _batch_update_docker_aliases(conn, "docker", "unraid", old_alias="docker", batch_size=BATCH)
    assert _aliases(conn, "docker") == {"unraid"}


def test_remote_docker_alias_backfill_renames_every_row_in_batches(conn, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    _seed(conn, "10.0.0.5", "node-old", kind=2)
    _batch_update_docker_aliases(conn, "10.0.0.5", "node-new", old_alias="node-old", batch_size=BATCH)
    assert _aliases(conn, "10.0.0.5") == {"node-new"}


def test_backfill_handles_exact_multiple_and_partial_batches(conn, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    _seed(conn, "192.168.1.60", "192.168.1.60", count=7)
    _batch_update_log_aliases(conn, "192.168.1.60", "box", batch_size=7)
    assert _aliases(conn, "192.168.1.60") == {"box"}

    _seed(conn, "10.0.0.6", "a", count=5, kind=2)
    _batch_update_docker_aliases(conn, "10.0.0.6", "b", old_alias="a", batch_size=2)
    assert _aliases(conn, "10.0.0.6") == {"b"}
