"""
Logs from before 1.4.0 at 2.0.0: LogShed stops at a screen until the admin keeps them (copied into
the day files, ids kept) or deletes them. The conversion and delete themselves, the progress a
stopped conversion leaves, the space figures, and the start paths, routes and notification.
"""

import collections
import datetime
import json
import sqlite3
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

import app.core.migrations as migrations_mod
import app.main as main_mod
from app.api import backups as backups_api
from app.core import day_files, lifecycle
from app.core import pipeline as pipeline_mod
from app.core.migrations import MIGRATIONS
from app.core.rate_limiter import login_rate_limiter
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.services import day_store, legacy_logs, log_store
from app.services.log_query import LogFilter
from app.services.notifier import NotifierService
from tests.db_helpers import make_upgraded_with_legacy, open_db, stored_logs
from tests.wait_helpers import wait_until

_UTC = datetime.timezone.utc
DiskUsage = collections.namedtuple("DiskUsage", "total used free")
GiB = 1024**3
CSRF = {"X-Requested-With": "XMLHttpRequest"}
OLD_DAY = "2025-10-14"


def _at(day: str, hour: int, minute: int = 0) -> str:
    return datetime.datetime.fromisoformat(day).replace(hour=hour, minute=minute, tzinfo=_UTC).isoformat()


def _legacy(n: int, day: str = OLD_DAY, **fields) -> list[dict]:
    return [
        {"timestamp": _at(day, i % 24, i // 24 % 60), "source_ip": "10.0.0.5", "source_alias": "nas",
         "app_name": "kernel", "message": f"legacy line {i}", **fields}
        for i in range(n)
    ]


def _legacy_ids(db: Path) -> list[int]:
    with open_db(db) as conn:
        return [r[0] for r in conn.execute("SELECT id FROM logs ORDER BY id")]


def _has_table(db: Path, name: str) -> bool:
    with open_db(db) as conn:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone() is not None


def _search(db: Path, text: str) -> int:
    with open_db(db, sqlite3.Row) as conn:
        return log_store.search(conn, LogFilter(query=text), fetch=10, count_limit=100)[0]


def _no_progress(*_args) -> None:
    pass


def _write_new(db: Path, entries: list[dict]) -> None:
    with open_db(db) as conn:
        log_store.insert_rows(conn, entries)


# --- The conversion and the delete ---


def test_keep_copies_every_row_with_its_id_fields_and_source_kind(tmp_path):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(
        db,
        {"timestamp": _at(OLD_DAY, 1), "received_at": _at(OLD_DAY, 1, 5), "source_ip": "10.0.0.5", "source_alias": "nas",
         "app_name": "kernel", "facility": 3, "severity": 2, "message": "disk failing", "raw": "<26>disk failing"},
        {"timestamp": _at(OLD_DAY, 2), "source_ip": "10.0.0.9", "source_alias": "docker", "app_name": "plex",
         "message": "container line"},
        {"timestamp": _at(OLD_DAY, 3), "source_ip": "127.0.0.1", "source_alias": "logshed", "app_name": "retention",
         "message": "own line"},
        {"timestamp": _at(OLD_DAY, 4), "source_ip": "127.0.0.1", "source_alias": "127.0.0.1", "app_name": "cron",
         "message": "host networking sender"},
        {"timestamp": _at("2025-10-15", 4), "source_ip": "10.0.0.7", "source_alias": "10.0.0.7", "app_name": "api",
         "message": "sent by http"},
    )
    ids = _legacy_ids(db)
    before = stored_logs(db)

    legacy_logs.convert(db, _no_progress, threading.Event())

    assert not _has_table(db, "logs") and not _has_table(db, "logs_fts") and not _has_table(db, "fts_index_state")
    after = stored_logs(db)
    assert [r["id"] for r in after] == ids
    for old, new in zip(before, after):
        for key in ("timestamp", "received_at", "source_ip", "source_alias", "app_name", "facility", "severity", "message", "raw"):
            assert new[key] == old[key], key
    with open_db(db) as conn:
        days = dict(day_store.catalogue_days(conn))
        kinds = {}
        for day in (OLD_DAY, "2025-10-15"):
            day_conn = day_store.connection(day_files.day_path(db, day))
            kinds.update(dict(day_conn.execute("SELECT message, source_kind FROM logs")))
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
    # Finished days are sealed, and the legacy entry is gone
    assert days == {OLD_DAY: "sealed", "2025-10-15": "sealed"}
    assert kinds == {
        "disk failing": day_files.KIND_SYSLOG, "container line": day_files.KIND_DOCKER,
        "own line": day_files.KIND_INTERNAL, "sent by http": day_files.KIND_SYSLOG,
        "host networking sender": day_files.KIND_SYSLOG,
    }
    assert _search(db, "failing") == 1 and _search(db, "container") == 1
    assert not legacy_logs.progress_path(db).exists()


def test_rows_converted_into_a_day_file_that_already_has_rows_are_searchable(tmp_path):
    # The upgrade to 1.4.0 left rows of its day in the legacy table and new ones in that day's file;
    # the converted rows' ids lie below the file's, so the indexer alone would never index them
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(3, message="before the upgrade"))
    _write_new(db, [{"timestamp": _at(OLD_DAY, 20), "received_at": _at(OLD_DAY, 20), "source_ip": "10.0.0.5",
                     "source_alias": "nas", "app_name": "kernel", "message": "after the upgrade"}])
    from app.services.fts_indexer import index_pending_logs
    index_pending_logs(db)
    with open_db(db) as conn:
        assert day_store.seal(conn, OLD_DAY)

    legacy_logs.convert(db, _no_progress, threading.Event())

    assert _search(db, "before") == 3 and _search(db, "after") == 1
    with open_db(db) as conn:
        state, rows = conn.execute("SELECT state, row_count FROM log_files WHERE day = ?", (OLD_DAY,)).fetchone()
    # The sealed day was opened for the copies, then sealed again with the new figures
    assert (state, rows) == ("sealed", 4)
    # A new row of that day is still indexed by the indexer
    _write_new(db, [{"timestamp": _at(OLD_DAY, 21), "received_at": _at(OLD_DAY, 21), "message": "late arrival"}])
    index_pending_logs(db)
    assert _search(db, "arrival") == 1


def test_a_stopped_conversion_carries_on_where_it_stopped_and_stores_each_row_once(tmp_path):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(25))
    ids = _legacy_ids(db)
    cancel = threading.Event()
    seen: list[tuple[str, int, int]] = []

    def stop_after_two_chunks(stage, done, total):
        seen.append((stage, done, total))
        if done >= 20:
            cancel.set()

    with pytest.raises(legacy_logs.LegacyStopped):
        legacy_logs.convert(db, stop_after_two_chunks, cancel, chunk_rows=10)
    assert seen == [("converting", 0, 25), ("converting", 10, 25), ("converting", 20, 25)]
    assert json.loads(legacy_logs.progress_path(db).read_text())["done"] == 20
    assert _has_table(db, "logs")
    found = legacy_logs.figures(db)
    assert (found.count, found.converted) == (25, 20)

    # A crash after a chunk was stored but before its progress was written: the rerun stores it again
    state = json.loads(legacy_logs.progress_path(db).read_text())
    legacy_logs.progress_path(db).write_text(json.dumps({**state, "last_id": ids[9], "done": 10}))
    seen.clear()
    legacy_logs.convert(db, lambda *a: seen.append(a), threading.Event(), chunk_rows=10)

    assert seen[0] == ("converting", 10, 25)
    assert [r["id"] for r in stored_logs(db)] == ids
    assert _search(db, "legacy") == 25
    assert not legacy_logs.progress_path(db).exists()


def test_progress_left_beside_another_table_is_not_used(tmp_path):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(5))
    legacy_logs.progress_path(db).write_text(json.dumps({"last_id": 10**6, "done": 4, "total": 99, "top_id": 10**6}))
    assert legacy_logs.figures(db).converted == 0
    legacy_logs.convert(db, _no_progress, threading.Event())
    assert len(stored_logs(db)) == 5


def test_delete_drops_the_table_and_the_copies_a_stopped_conversion_made(tmp_path):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(10), *_legacy(10, day="2025-10-16"))
    _write_new(db, [{"timestamp": _at(OLD_DAY, 22), "received_at": _at(OLD_DAY, 22), "message": "kept new"}])
    cancel = threading.Event()
    with pytest.raises(legacy_logs.LegacyStopped):
        legacy_logs.convert(db, lambda s, d, t: cancel.set() if d >= 15 else None, cancel, chunk_rows=15)
    stages: list[str] = []

    legacy_logs.delete(db, lambda stage, done, total: stages.append(stage))

    assert stages == ["deleting", "shrinking"]
    assert not _has_table(db, "logs") and not legacy_logs.progress_path(db).exists()
    assert [r["message"] for r in stored_logs(db)] == ["kept new"]
    with open_db(db) as conn:
        # The day only the copies were in is gone; the other keeps its own row
        assert set(dict(day_store.catalogue_days(conn))) == {OLD_DAY}
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
    assert not day_files.day_path(db, "2025-10-16").exists()


def test_a_matching_progress_file_without_the_copies_does_not_lose_rows(tmp_path):
    # A progress file ahead of the day files: after a power loss, or beside a table restored from a backup
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(25))
    ids = _legacy_ids(db)
    legacy_logs.progress_path(db).write_text(
        json.dumps({"last_id": ids[19], "done": 20, "total": 25, "top_id": ids[-1]})
    )
    assert legacy_logs.figures(db).converted == 20

    legacy_logs.convert(db, _no_progress, threading.Event(), chunk_rows=10)

    assert [r["id"] for r in stored_logs(db)] == ids
    assert _search(db, "legacy") == 25
    assert not _has_table(db, "logs")


def test_the_table_stays_when_the_copies_never_reach_the_day_files(tmp_path, monkeypatch):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(5))
    monkeypatch.setattr(log_store, "legacy_copies_on_disk", lambda conn, top: 3)
    with pytest.raises(RuntimeError, match="Only 3 of 5"):
        legacy_logs.convert(db, _no_progress, threading.Event())
    assert _legacy_ids(db) and len(_legacy_ids(db)) == 5


def test_keep_after_a_delete_stopped_before_the_drop_copies_every_row(tmp_path, monkeypatch):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(25))
    ids = _legacy_ids(db)
    cancel = threading.Event()
    with pytest.raises(legacy_logs.LegacyStopped):
        legacy_logs.convert(db, lambda s, d, t: cancel.set() if d >= 20 else None, cancel, chunk_rows=10)

    def full_disk(conn):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as m:
        m.setattr(log_store, "drop_legacy", full_disk)
        with pytest.raises(sqlite3.OperationalError):
            legacy_logs.delete(db, _no_progress)
    # The copies are gone, and so is the progress that counted them; the legacy rows are all still there
    assert stored_logs(db) == []
    assert _legacy_ids(db) == ids
    assert legacy_logs.figures(db).converted == 0

    legacy_logs.convert(db, _no_progress, threading.Event(), chunk_rows=10)
    assert [r["id"] for r in stored_logs(db)] == ids


def test_delete_finds_copies_the_catalogue_does_not_list(tmp_path):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(5))
    _write_new(db, [{"timestamp": _at(OLD_DAY, 22), "received_at": _at(OLD_DAY, 22), "message": "kept new"}])
    new_id = max(r["id"] for r in stored_logs(db))
    with open_db(db) as conn:
        log_store.convert_legacy_chunk(conn, 0, 10)
        # A crash after a copy's commit into a sealed day, before the catalogue saw it: the sealed
        # figures still name only the day's own row, whose id lies above every copy
        conn.execute(
            "UPDATE log_files SET state = 'sealed', row_count = 1, min_id = ?, max_id = ? WHERE day = ?",
            (new_id, new_id, OLD_DAY),
        )
        conn.commit()

    legacy_logs.delete(db, _no_progress)

    assert [r["message"] for r in stored_logs(db)] == ["kept new"]
    # Read the file itself: a search goes by the catalogue's id range, so it would not show copies left behind
    with open_db(db) as conn:
        day_conn = day_store.connection(day_files.day_path(db, OLD_DAY))
        assert [r[0] for r in day_conn.execute("SELECT message FROM logs")] == ["kept new"]


def test_a_failed_compaction_after_the_drop_still_finishes(tmp_path, monkeypatch, caplog):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(3))

    def broken(conn, path):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(legacy_logs, "_shrink", broken)
    legacy_logs.convert(db, _no_progress, threading.Event())
    assert not _has_table(db, "logs") and len(stored_logs(db)) == 3
    assert "not compacted" in caplog.text


def test_an_empty_legacy_table_is_dropped_without_stopping(tmp_path):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(2))
    with open_db(db) as conn:
        conn.execute("DELETE FROM logs")
    assert legacy_logs.pending(db) is False
    assert not _has_table(db, "logs")
    assert legacy_logs.pending(db) is False


def test_space_figures(tmp_path, monkeypatch):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *[{**r, "message": "x" * 400} for r in _legacy(2000)])
    monkeypatch.setattr(legacy_logs.shutil, "disk_usage", lambda p: DiskUsage(100 * GiB, 10 * GiB, 90 * GiB))
    found = legacy_logs.figures(db)
    assert found.count == 2000 and found.free_bytes == 90 * GiB
    assert (found.oldest, found.newest) == (_at(OLD_DAY, 0), _at(OLD_DAY, 23, 59))
    # Keep needs room for the copies on top of the drop and the compaction, which is all Delete needs
    assert found.keep_needed_bytes - legacy_logs.SAFE_MARGIN_BYTES > found.delete_needed_bytes - legacy_logs.DELETE_MARGIN_BYTES + 2000 * 400
    assert legacy_logs.DELETE_MARGIN_BYTES < found.delete_needed_bytes < 2 * legacy_logs.DELETE_MARGIN_BYTES
    legacy_logs.progress_path(db).write_text(json.dumps({"last_id": 0, "done": 1000, "total": 2000, "top_id": found_top(db)}))
    half = legacy_logs.figures(db)
    assert half.converted == 1000
    margins = legacy_logs.SAFE_MARGIN_BYTES - legacy_logs.DELETE_MARGIN_BYTES
    assert half.keep_needed_bytes - half.delete_needed_bytes - margins == pytest.approx(
        (found.keep_needed_bytes - found.delete_needed_bytes - margins) / 2, abs=1
    )


def found_top(db: Path) -> int:
    return max(_legacy_ids(db))


@pytest.mark.parametrize("choice", ["keep", "delete"])
def test_the_drop_writes_little_and_leaves_no_old_text(tmp_path, monkeypatch, choice):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *[{**r, "message": f"oldtext {i} " + "x" * 400} for i, r in enumerate(_legacy(4000))])
    with open_db(db) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    size = db.stat().st_size
    assert b"oldtext" in db.read_bytes()
    wal = Path(f"{db}-wal")
    after_drop = []
    shrink = legacy_logs._shrink

    def measured(conn, path):
        after_drop.append(wal.stat().st_size)
        shrink(conn, path)
        assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1

    monkeypatch.setattr(legacy_logs, "_shrink", measured)
    if choice == "keep":
        legacy_logs.convert(db, _no_progress, threading.Event())
    else:
        legacy_logs.delete(db, _no_progress)
    assert len(after_drop) == 1 and after_drop[0] < size / 10
    assert db.stat().st_size < size / 2
    assert b"oldtext" not in db.read_bytes()
    assert not wal.exists() or b"oldtext" not in wal.read_bytes()


def test_delete_counts_the_copies_it_removes_first_as_room(tmp_path, monkeypatch):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *[{**r, "message": "x" * 400} for r in _legacy(2000)])
    before = legacy_logs.figures(db)
    with open_db(db) as conn:
        log_store.convert_legacy_chunk(conn, 0, 1000)
    after = legacy_logs.figures(db)
    copies = day_files.day_path(db, OLD_DAY).stat().st_size
    assert after.delete_needed_bytes == pytest.approx(before.delete_needed_bytes - copies, abs=65536)
    # Copies larger than the whole need: a full disk does not stop Delete
    monkeypatch.setattr(log_store, "legacy_copy_file_bytes", lambda conn, top_id: GiB)
    assert legacy_logs.figures(db).delete_needed_bytes == 0


def test_delete_removes_a_file_of_copies_whole_before_it_deletes_rows(tmp_path, monkeypatch):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(5), *_legacy(5, day="2025-10-15"))
    _write_new(db, [{**_legacy(1, day="2025-10-15")[0], "received_at": _at("2025-10-15", 12), "message": "new line"}])
    with open_db(db) as conn:
        log_store.convert_legacy_chunk(conn, 0, 100)
    steps = []
    delete_file, delete_rows = day_store.delete_file, day_store.delete_rows
    monkeypatch.setattr(day_store, "delete_file", lambda conn, day: (steps.append(day), delete_file(conn, day)))

    def rows(*args):
        steps.append("rows")
        return delete_rows(*args)

    monkeypatch.setattr(day_store, "delete_rows", rows)
    legacy_logs.delete(db, _no_progress)
    assert steps == [OLD_DAY, "rows"]
    assert [r["message"] for r in stored_logs(db)] == ["new line"]


@pytest.mark.parametrize("choice", ["keep", "delete"])
def test_a_compaction_that_did_not_run_is_done_at_the_next_start(tmp_path, monkeypatch, choice):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(300))
    with monkeypatch.context() as m:
        def killed(conn, path):
            raise SystemExit

        m.setattr(legacy_logs, "_after_drop", killed)
        with pytest.raises(SystemExit):
            if choice == "keep":
                legacy_logs.convert(db, _no_progress, threading.Event())
            else:
                legacy_logs.delete(db, _no_progress)
    with open_db(db) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert not _has_table(db, "logs") and b"legacy line" in db.read_bytes()
    assert legacy_logs.pending(db) is False
    assert b"legacy line" not in db.read_bytes()
    assert not legacy_logs.progress_path(db).exists()


def test_a_stop_just_before_the_drop_carries_on_with_every_row_copied(tmp_path, monkeypatch):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(30))
    with monkeypatch.context() as m:
        def killed(conn):
            raise SystemExit

        m.setattr(log_store, "drop_legacy", killed)
        with pytest.raises(SystemExit):
            legacy_logs.convert(db, _no_progress, threading.Event())
    assert legacy_logs.pending(db) is True
    assert legacy_logs.figures(db).converted == 30
    legacy_logs.convert(db, _no_progress, threading.Event())
    assert len(stored_logs(db)) == 30 and not _has_table(db, "logs")


def test_an_empty_table_dropped_before_a_stop_is_compacted_at_the_next_start(tmp_path, monkeypatch):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(2))
    with open_db(db) as conn:
        conn.execute("DELETE FROM logs")
    drop = log_store.drop_empty_legacy
    with monkeypatch.context() as m:
        def killed(conn):
            drop(conn)
            raise SystemExit

        m.setattr(log_store, "drop_empty_legacy", killed)
        with pytest.raises(SystemExit):
            legacy_logs.pending(db)
    assert legacy_logs.read_progress(db).get("shrink") and not _has_table(db, "logs")
    assert legacy_logs.pending(db) is False and not legacy_logs.progress_path(db).exists()


def test_an_empty_table_waits_when_the_compaction_cannot_be_noted(tmp_path, monkeypatch, caplog):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(2))
    with open_db(db) as conn:
        conn.execute("DELETE FROM logs")

    def full_disk(path, progress):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(legacy_logs, "_write_progress", full_disk)
        assert legacy_logs.pending(db) is False
    assert _has_table(db, "logs") and "No space left" in caplog.text
    assert legacy_logs.pending(db) is False and not _has_table(db, "logs")


def test_a_stopped_keeps_progress_survives_the_next_start(tmp_path):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(4))
    state = {"last_id": 2, "done": 2, "total": 4, "top_id": found_top(db)}
    legacy_logs.progress_path(db).write_text(json.dumps(state))
    assert legacy_logs.pending(db) is True and legacy_logs.read_progress(db) == state


def test_a_damaged_day_file_does_not_stop_the_figures(tmp_path, caplog):
    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(4))
    with open_db(db) as conn:
        log_store.convert_legacy_chunk(conn, 0, 2)
    day_store.forget_connections()
    path = day_files.day_path(db, OLD_DAY)
    for extra in ("-wal", "-shm"):
        Path(f"{path}{extra}").unlink(missing_ok=True)
    path.write_bytes(b"not a database" * 1000)
    found = legacy_logs.figures(db)
    assert found.count == 4 and found.delete_needed_bytes > legacy_logs.DELETE_MARGIN_BYTES
    assert "could not be measured" in caplog.text


def test_the_compaction_is_left_out_when_there_is_no_room(tmp_path, monkeypatch, caplog):
    from app.services import retention

    db = tmp_path / "logs.db"
    make_upgraded_with_legacy(db, *_legacy(3))

    def no_room(path, safe_margin_bytes=0):
        raise retention.InsufficientDiskSpaceError("1 MiB free, 2 MiB needed")

    monkeypatch.setattr(retention, "check_vacuum_headroom", no_room)
    legacy_logs.delete(db, _no_progress)
    assert not _has_table(db, "logs")
    assert "not compacted" in caplog.text
    # Tried again at each start until there is room
    assert legacy_logs.pending(db) is False and legacy_logs.progress_path(db).exists()
    monkeypatch.undo()
    assert legacy_logs.pending(db) is False and not legacy_logs.progress_path(db).exists()


# --- Start-up, routes and notification ---


@pytest.fixture
def env(tmp_path: Path, monkeypatch, free_syslog_port):
    pipeline_mod._log_queue = None
    reset_crypto_cache()
    login_rate_limiter.reset()
    lifecycle.reset()
    backups_api.reset_backup_job()
    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    monkeypatch.delenv("AUTO_BACKUP_ON_MIGRATION", raising=False)
    monkeypatch.setenv("ENABLE_DOCKER", "false")
    monkeypatch.setattr(legacy_logs.shutil, "disk_usage", lambda p: DiskUsage(100 * GiB, 10 * GiB, 90 * GiB))
    make_upgraded_with_legacy(db_file, *_legacy(30))
    get_or_create_master_key(key_file)
    started, stopped = AsyncMock(), AsyncMock()
    monkeypatch.setattr(main_mod, "_start_services", started)
    monkeypatch.setattr(main_mod, "_stop_services", stopped)
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(NotifierService, "send_notification", send)
    yield SimpleNamespace(db=db_file, started=started, stopped=stopped, send=send)
    lifecycle.reset()
    pipeline_mod._log_queue = None
    reset_crypto_cache()


@asynccontextmanager
async def _running():
    app = main_mod.create_app()
    async with main_mod.lifespan(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield client


def _signed_in(client: AsyncClient) -> None:
    client.cookies.set(SESSION_COOKIE_NAME, create_session_token(user_id=1))


async def test_a_database_with_legacy_logs_stops_at_the_screen_until_they_are_kept(env):
    async with _running() as client:
        assert lifecycle.status() == lifecycle.LEGACY_LOGS
        env.started.assert_not_called()
        env.send.assert_awaited_once()
        title, body = env.send.await_args.args[:2]
        assert title == "LogShed is waiting for a decision"
        assert "found 30 logs from before LogShed 1.4.0" in body and "not receiving logs" in body

        health = (await client.get("/api/health")).json()
        assert health["status"] == "legacy_logs" and health["upgrade"]["stage"] == "choose"
        api = await client.get("/api/logs")
        assert api.status_code == 503 and "before 1.4.0" in api.json()["detail"]
        assert (await client.get("/api/settings")).status_code == 503
        assert (await client.get("/storage")).status_code != 503
        assert (await client.get("/api/auth/status")).status_code == 200
        assert (await client.get("/api/system/legacy-logs")).status_code == 401
        assert (await client.get("/api/system/recovery")).status_code == 503

        _signed_in(client)
        details = (await client.get("/api/system/legacy-logs")).json()
        assert details["status"] == "legacy_logs" and details["stage"] == "choose"
        assert details["count"] == 30 and details["converted"] == 0 and details["free_bytes"] == 90 * GiB
        assert details["oldest"] == _at(OLD_DAY, 0) and details["error"] is None
        assert (await client.post("/api/system/legacy-logs/convert")).status_code == 403  # no CSRF header

        response = await client.post("/api/system/legacy-logs/convert", headers=CSRF)
        assert response.status_code == 200 and response.json()["status"] == "converting"
        assert (await client.post("/api/system/legacy-logs/delete", headers=CSRF)).status_code in (409, 503)
        await wait_until(lifecycle.is_ready)
        env.started.assert_awaited_once()
    assert not _has_table(env.db, "logs") and len(stored_logs(env.db)) == 30

    # The next start goes straight on
    env.send.reset_mock()
    env.started.reset_mock()
    async with _running():
        assert lifecycle.is_ready()
        env.started.assert_awaited_once()
        env.send.assert_not_called()


async def test_delete_from_the_screen_starts_logshed_without_the_logs(env):
    async with _running() as client:
        _signed_in(client)
        assert (await client.post("/api/system/legacy-logs/delete", headers=CSRF)).json()["status"] == "deleting"
        await wait_until(lifecycle.is_ready)
        env.started.assert_awaited_once()
    assert not _has_table(env.db, "logs") and stored_logs(env.db) == []


async def test_each_choice_is_refused_without_the_space_it_needs(env, monkeypatch):
    free = [1024]
    monkeypatch.setattr(legacy_logs.shutil, "disk_usage", lambda p: DiskUsage(100 * GiB, 100 * GiB, free[0]))
    async with _running() as client:
        _signed_in(client)
        details = (await client.get("/api/system/legacy-logs")).json()
        assert details["free_bytes"] == 1024 and details["delete_needed_bytes"] > 1024
        refused = await client.post("/api/system/legacy-logs/delete", headers=CSRF)
        assert refused.status_code == 409 and "Needs about" in refused.json()["detail"]
        assert lifecycle.snapshot()["stage"] == "choose"
        # Room for Delete, which asks for far less than Keep
        free[0] = details["delete_needed_bytes"]
        assert free[0] < details["keep_needed_bytes"]
        refused = await client.post("/api/system/legacy-logs/convert", headers=CSRF)
        assert refused.status_code == 409 and "Needs about" in refused.json()["detail"]
        assert lifecycle.snapshot()["stage"] == "choose"
        assert (await client.post("/api/system/legacy-logs/delete", headers=CSRF)).status_code == 200
        await wait_until(lifecycle.is_ready)


async def test_a_failed_conversion_comes_back_to_the_screen_with_the_error(env, monkeypatch):
    real_write = day_store.write_with_ids
    calls = {"n": 0}

    def full_disk(conn, entries):
        calls["n"] += 1
        if calls["n"] == 2:
            raise sqlite3.OperationalError("database or disk is full")
        return real_write(conn, entries)

    monkeypatch.setattr(legacy_logs, "CHUNK_ROWS", 10)
    monkeypatch.setattr(day_store, "write_with_ids", full_disk)
    async with _running() as client:
        _signed_in(client)
        await client.post("/api/system/legacy-logs/convert", headers=CSRF)
        await wait_until(lambda: lifecycle.snapshot().get("stage") == "choose")
        details = (await client.get("/api/system/legacy-logs")).json()
        assert "disk is full" in details["error"] and details["converted"] == 10
        env.started.assert_not_called()

        monkeypatch.setattr(day_store, "write_with_ids", real_write)
        assert (await client.post("/api/system/legacy-logs/convert", headers=CSRF)).status_code == 200
        await wait_until(lifecycle.is_ready)
    assert len(stored_logs(env.db)) == 30


async def test_the_upgrade_path_stops_at_the_screen_after_migrating(env, monkeypatch):
    latest = MIGRATIONS[-1][0]
    monkeypatch.setattr(
        migrations_mod, "MIGRATIONS",
        list(MIGRATIONS) + [(latest + 1, lambda conn: conn.execute("CREATE TABLE next_marker (id INTEGER)"))],
    )
    monkeypatch.setenv("AUTO_BACKUP_ON_MIGRATION", "false")
    async with _running() as client:
        await wait_until(lambda: lifecycle.status() == lifecycle.LEGACY_LOGS)
        assert _has_table(env.db, "next_marker")
        env.started.assert_not_called()
        env.send.assert_awaited_once()
        _signed_in(client)
        await client.post("/api/system/legacy-logs/convert", headers=CSRF)
        await wait_until(lifecycle.is_ready)
        env.started.assert_awaited_once()


async def test_stopping_during_the_conversion_keeps_the_progress(env, monkeypatch):
    gate, entered = threading.Event(), threading.Event()
    real_write = day_store.write_with_ids

    def slow_write(conn, entries):
        result = real_write(conn, entries)
        entered.set()
        assert gate.wait(5)
        return result

    monkeypatch.setattr(legacy_logs, "CHUNK_ROWS", 10)
    monkeypatch.setattr(day_store, "write_with_ids", slow_write)
    async with _running() as client:
        _signed_in(client)
        await client.post("/api/system/legacy-logs/convert", headers=CSRF)
        await wait_until(entered.is_set)
        assert (await client.get("/api/health")).json()["upgrade"]["stage"] == "converting"
        lifecycle.cancel_event().set()
        gate.set()
    env.started.assert_not_called()
    assert json.loads(legacy_logs.progress_path(env.db).read_text())["done"] == 10
    assert _has_table(env.db, "logs")

