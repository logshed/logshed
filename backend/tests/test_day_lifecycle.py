"""
A day file's life after its day: sealing (full-text index compacted, figures and counts in the
catalogue), a late batch opening it again, targeted deletes and relabels keeping the figures
right, whole-file retention, the legacy table's drop once retention has emptied it, the checks
at start-up, and the Storage page's figures.
"""

import datetime
import sqlite3
from pathlib import Path
from unittest import mock

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import day_files, lifecycle
from app.core import pipeline as pipeline_mod
from app.core.migrations import run_migrations
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.main import create_app
from app.models import LogDeleteRequest
from app.services import day_store, log_deletion, log_store, operation_guard, retention, storage_metrics
from app.services.fts_indexer import index_pending_logs
from app.services.log_query import LogFilter
from tests.db_helpers import open_db, stored_logs, make_upgraded_with_legacy

_UTC = datetime.timezone.utc
D1, D2, D3 = "2026-03-27", "2026-03-28", "2026-03-29"
CSRF = {"X-Requested-With": "XMLHttpRequest"}


def _us(day: str, hour: int = 0, minute: int = 0) -> int:
    return day_files.day_start_us(day) + (hour * 60 + minute) * 60_000_000


def _row(day: str, hour: int, host: str = "nas", app: str = "kernel", severity: int = 6, message: str = "disk full") -> dict:
    at = datetime.datetime.fromisoformat(day).replace(hour=hour, tzinfo=_UTC).isoformat()
    return {
        "timestamp": at, "received_at": at, "source_ip": "10.0.0.1", "source_alias": host,
        "app_name": app, "facility": 1, "severity": severity, "message": message, "raw": message,
    }


def _write(path: Path, rows: list[dict]) -> None:
    with open_db(path) as conn:
        day_store.write_rows(conn, [dict(r) for r in rows])


def _catalogue(path: Path) -> dict[str, dict]:
    with open_db(path, sqlite3.Row) as conn:
        return {r["day"]: dict(r) for r in conn.execute("SELECT * FROM log_files")}


def _counts(path: Path, day: str) -> dict:
    with open_db(path) as conn:
        return {
            (hour, host, app, sev): cnt
            for hour, host, app, sev, cnt in conn.execute(
                "SELECT hour, host, app, severity, count FROM log_file_counts WHERE day = ?", (day,)
            )
        }


@pytest.fixture
def db(tmp_path: Path) -> Path:
    day_store.forget_id_blocks()
    day_store.forget_connections()
    storage_metrics.clear_storage_snapshot_cache()
    path = tmp_path / "logs.db"
    run_migrations(path)
    yield path
    day_store.forget_connections()


@pytest.fixture
def three_days(db: Path) -> Path:
    _write(db, [
        _row(D1, 1), _row(D1, 1), _row(D1, 2, app="smartd", severity=3), _row(D1, 23, host="pve"),
        _row(D2, 5, host="pve", app="cron"), _row(D2, 6),
        _row(D3, 9, message="timeout"),
    ])
    index_pending_logs(db)
    return db


def _seal_all(path: Path) -> list[str]:
    with open_db(path) as conn:
        return day_store.seal_finished_days(conn, now_us=_us("2026-04-01"))


class TestSealing:
    def test_a_finished_fully_indexed_day_is_sealed_with_its_figures(self, db):
        _write(db, [_row(D1, 1), _row(D1, 1), _row(D1, 2, app="smartd", severity=3), _row(D1, 23, host="pve")])
        with open_db(db) as conn:
            # Not yet indexed: not sealed
            assert day_store.seal_finished_days(conn, now_us=_us(D2, 1)) == []
        index_pending_logs(db)
        with open_db(db) as conn:
            # Indexed, but the day ended only a minute ago: the queue may still be writing it
            assert day_store.seal_finished_days(conn, now_us=_us(D2, 0, 1)) == []
            assert day_store.seal_finished_days(conn, now_us=_us(D2, 0, 3)) == [D1]
        entry = _catalogue(db)[D1]
        assert entry["state"] == "sealed" and entry["sealed_at"]
        assert entry["row_count"] == 4
        assert (entry["min_ts"], entry["max_ts"]) == (_us(D1, 1), _us(D1, 23))
        assert entry["size_bytes"] > 0
        hour = lambda h: _us(D1, h) // 1_000_000  # noqa: E731
        assert _counts(db, D1) == {
            (hour(1), "nas", "kernel", 6): 2,
            (hour(2), "nas", "smartd", 3): 1,
            (hour(23), "pve", "kernel", 6): 1,
        }
        # Still searchable by word after the index was compacted
        with open_db(db, sqlite3.Row) as conn:
            total, _rows = log_store.search(conn, LogFilter(query="disk"), fetch=10, count_limit=10)
        assert total == 4

    def test_today_is_never_sealed(self, db):
        today = datetime.datetime.now(_UTC).date().isoformat()
        _write(db, [_row(today, 0)])
        index_pending_logs(db)
        with open_db(db) as conn:
            assert day_store.seal_finished_days(conn) == []
        assert _catalogue(db)[today]["state"] == "open"

    def test_a_late_batch_opens_a_sealed_day_again_until_it_is_sealed_again(self, three_days):
        _seal_all(three_days)
        _write(three_days, [_row(D1, 22, app="late")])
        entry = _catalogue(three_days)[D1]
        assert entry["state"] == "open" and entry["sealed_at"] is None
        index_pending_logs(three_days)
        assert _seal_all(three_days) == [D1]
        entry = _catalogue(three_days)[D1]
        assert entry["state"] == "sealed" and entry["row_count"] == 5
        assert sum(_counts(three_days, D1).values()) == 5

    def test_sealed_files_are_not_opened_for_ranges_or_whole_file_counts(self, three_days):
        _seal_all(three_days)
        day_store.forget_connections()
        opened = []
        real = day_store.connection

        def spy(path, create=False):
            opened.append(Path(path).name)
            return real(path, create)

        with mock.patch.object(day_store, "connection", spy), open_db(three_days) as conn:
            assert [p.day for p in day_store.parts(conn)] == [D3, D2, D1]
            assert log_store.count_rows(conn) == 7
            assert log_store.max_id(conn) == 7
            # Every row has a host name, so hosts come from the catalogue too
            assert log_store.count(conn, LogFilter(), "source") == (7, "source", {"nas": 5, "pve": 2}, False)
            assert log_store.count(conn, LogFilter(), "app")[2] == {"kernel": 5, "smartd": 1, "cron": 1}
            assert log_store.count(conn, LogFilter(), "severity")[0] == 7
            # A range that cuts a day reads that day's file
            cut = LogFilter(from_ts=datetime.datetime.fromisoformat(D1).replace(hour=2, tzinfo=_UTC).isoformat())
            assert log_store.count(conn, cut, None)[0] == 5
        assert opened == [day_files.file_name(D1)]

    def test_a_host_without_a_name_is_counted_by_address_from_the_file(self, db):
        _write(db, [_row(D1, 1, host=""), _row(D1, 2)])
        index_pending_logs(db)
        _seal_all(db)
        with open_db(db) as conn:
            assert log_store.count(conn, LogFilter(), "source")[2] == {"10.0.0.1": 1, "nas": 1}

    def test_a_targeted_delete_or_relabel_rewrites_a_sealed_days_figures(self, three_days):
        _seal_all(three_days)
        with open_db(three_days) as conn:
            deleted = log_store.delete(conn, LogFilter(apps=("smartd",)), 100, lambda: None)
        assert deleted == 1
        assert _catalogue(three_days)[D1]["row_count"] == 3
        assert {k[2] for k in _counts(three_days, D1)} == {"kernel"}
        with open_db(three_days) as conn:
            log_store.relabel_host(conn, "10.0.0.1", "storage")
        assert {k[1] for k in _counts(three_days, D1)} == {"storage"}
        assert _catalogue(three_days)[D1]["state"] == "sealed"
        with open_db(three_days) as conn:
            assert log_store.count(conn, LogFilter(), "source")[2] == {"storage": 6}

    @pytest.mark.parametrize("sealed", [True, False])
    def test_a_targeted_delete_that_empties_an_old_days_file_deletes_the_file(self, three_days, sealed):
        """The maintainer's report (2026-11-18): the emptied file stayed with 0 logs and its size until it expired."""
        if sealed:
            _seal_all(three_days)
        path = day_files.day_path(three_days, D2)
        with open_db(three_days) as conn:
            deleted = log_store.delete(conn, LogFilter.parse(from_=f"{D2}T00:00:00Z", to=f"{D2}T23:59:59Z"), 100, lambda: None)
        assert deleted == 2
        assert not path.exists() and not Path(f"{path}-wal").exists()
        assert set(_catalogue(three_days)) - {day_files.LEGACY_DAY} == {D1, D3}
        with open_db(three_days) as conn:
            assert log_store.count(conn, LogFilter())[0] == 5

    def test_a_failure_to_delete_the_emptied_file_still_reports_the_deleted_logs(self, three_days):
        with mock.patch.object(day_store, "delete_file", side_effect=OSError("read-only")), open_db(three_days) as conn:
            deleted = log_store.delete(conn, LogFilter.parse(from_=f"{D2}T00:00:00Z", to=f"{D2}T23:59:59Z"), 100, lambda: None)
        assert deleted == 2
        assert day_files.day_path(three_days, D2).exists()

    def test_a_targeted_delete_keeps_the_emptied_files_of_today_and_yesterday(self, db):
        """A batch waiting in the ingest queue may still be written to them."""
        today = datetime.datetime.now(_UTC).date()
        days = [today.isoformat(), (today - datetime.timedelta(days=1)).isoformat()]
        _write(db, [_row(day, 0, app="smartd") for day in days])
        index_pending_logs(db)
        with open_db(db) as conn:
            assert log_store.delete(conn, LogFilter(apps=("smartd",)), 100, lambda: None) == 2
        assert {day: entry["row_count"] for day, entry in _catalogue(db).items() if day in days} == dict.fromkeys(days, 0)
        assert all(day_files.day_path(db, day).exists() for day in days)


    def _seen_opening(self, path: Path) -> tuple[log_store.SeenNames, list[str]]:
        """The Console's host and app lists, and the day files opened to build them."""
        day_store.forget_connections()
        opened = []
        real = day_store.connection

        def spy(file_path, create=False):
            opened.append(Path(file_path).name)
            return real(file_path, create)

        with mock.patch.object(day_store, "connection", spy), open_db(path) as conn:
            return log_store.seen_names(conn, 502, 10000), opened

    def test_the_host_and_app_lists_of_sealed_days_come_from_logs_db(self, three_days):
        """A seal lists its file's sources in logs.db, so the lists open no sealed file."""
        from_files, _ = self._seen_opening(three_days)
        _seal_all(three_days)
        with open_db(three_days) as conn:
            assert conn.execute("SELECT COUNT(*) FROM log_file_sources WHERE day = ?", (D1,)).fetchone()[0] > 0
        sealed, opened = self._seen_opening(three_days)
        assert sealed == from_files
        assert opened == []
        # A file sealed before the list existed (nothing stored for it) is read instead
        with open_db(three_days) as conn:
            conn.execute("DELETE FROM log_file_sources WHERE day = ?", (D2,))
        fallback, opened = self._seen_opening(three_days)
        assert fallback == from_files
        assert opened == [day_files.file_name(D2)]

    def test_a_stored_list_at_its_cap_is_never_read_as_complete(self, three_days, monkeypatch):
        """The seal lists at most SOURCES_STORED_LIMIT sources; a list that long makes the lists walk the file."""
        from app.services import log_facets

        assert log_store._walk_limit(log_facets._FACET_SCAN_LIMIT, log_facets._FACET_PAIR_LIMIT) <= day_store.SOURCES_STORED_LIMIT
        monkeypatch.setattr(day_store, "SOURCES_STORED_LIMIT", 1)
        _seal_all(three_days)
        with open_db(three_days) as conn:
            assert conn.execute("SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM log_file_sources GROUP BY day)").fetchone()[0] == 1
        with mock.patch.object(log_store, "_walk_limit", lambda *a: 1):
            _seen, opened = self._seen_opening(three_days)
        assert sorted(opened) == sorted(day_files.file_name(d) for d in (D1, D2, D3))

    def test_a_relabel_in_a_sealed_day_rewrites_its_listed_sources(self, three_days):
        _seal_all(three_days)
        with open_db(three_days) as conn:
            log_store.relabel_host(conn, "10.0.0.1", "storage")
        seen, opened = self._seen_opening(three_days)
        assert opened == []
        # Both hosts sent from 10.0.0.1, so both took the new name
        assert [alias for alias, _ip in seen.aliases] == ["storage"]
        with open_db(three_days) as conn:
            conn.execute("DELETE FROM log_file_sources")
        assert self._seen_opening(three_days)[0] == seen
        # Dropped with the day's entry when retention deletes the file
        with open_db(three_days) as conn:
            log_store.prune(conn, f"{D2}T00:00:00+00:00", lambda: None)
            assert conn.execute("SELECT COUNT(*) FROM log_file_sources WHERE day = ?", (D1,)).fetchone()[0] == 0


class TestRetention:
    def test_day_files_go_whole_once_their_whole_day_is_past_the_cutoff(self, three_days):
        _seal_all(three_days)
        with open_db(three_days) as conn:
            # The cutoff is inside D2: D2 stays (a log is kept up to a day longer)
            assert log_store.prune(conn, datetime.datetime.fromisoformat(D2).replace(hour=12, tzinfo=_UTC).isoformat(), lambda: None) == 4
        assert set(_catalogue(three_days)) == {"legacy", D2, D3}
        assert not day_files.day_path(three_days, D1).exists()
        assert _counts(three_days, D1) == {}

    def test_a_day_file_with_no_logs_left_still_expires(self, three_days):
        with open_db(three_days) as conn:
            log_store.delete(conn, LogFilter(to_ts=f"{D1}T23:59:59+00:00"), 100, lambda: None)
            assert log_store.prune(conn, f"{D2}T00:00:00+00:00", lambda: None) == 0
        assert D1 not in _catalogue(three_days)
        assert not day_files.day_path(three_days, D1).exists()

    def test_a_crash_while_deleting_a_file_is_finished_by_the_next_prune(self, three_days):
        with open_db(three_days) as conn:
            conn.execute("UPDATE log_files SET state = 'deleting' WHERE day = ?", (D1,))
        with open_db(three_days) as conn:
            assert [p.day for p in day_store.parts(conn)] == [D3, D2]
            log_store.prune(conn, f"{D2}T00:00:00+00:00", lambda: None)
        assert D1 not in _catalogue(three_days)
        assert not day_files.day_path(three_days, D1).exists()


def _upgraded_with_legacy(path: Path, rows: list[tuple[str, str]]) -> None:
    make_upgraded_with_legacy(path, *(
        {"timestamp": ts, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "kernel",
         "message": msg + " " + "x" * 2000, "raw": msg}
        for ts, msg in rows
    ))


class TestStartUpCheck:
    def test_unfinished_deletes_are_finished_and_unlisted_files_named_not_used(self, three_days):
        folder = three_days.parent
        with open_db(three_days) as conn:
            conn.execute("UPDATE log_files SET state = 'deleting' WHERE day = ?", (D1,))
        stray = folder / "logs-2020-01-01-UTC.db"
        stray.write_bytes(b"not ours")
        half_built = folder / ".logs-2026-03-30-UTC.db.123.456.tmp"
        half_built.write_bytes(b"")
        with open_db(three_days) as conn:
            found = day_store.check_files(conn)
            assert found.finished_deletes == [D1]
            assert found.unlisted == ["logs-2020-01-01-UTC.db"]
            assert "2020-01-01" not in {p.day for p in day_store.parts(conn)}
        assert not day_files.day_path(three_days, D1).exists() and D1 not in _catalogue(three_days)
        assert stray.read_bytes() == b"not ours"
        assert not half_built.exists()


class TestStorageFigures:
    def test_the_snapshot_counts_day_files_and_lists_them(self, tmp_path):
        day_store.forget_id_blocks()
        storage_metrics.clear_storage_snapshot_cache()
        path = tmp_path / "logs.db"
        _upgraded_with_legacy(path, [])
        _write(path, [_row(D1, 1), _row(D1, 2), _row(D2, 3)])
        index_pending_logs(path)
        _seal_all(path)
        _write(path, [_row(D2, 4)])  # D2 is open again with a late log

        snap = storage_metrics.sample_storage_metrics(path)

        main = day_store.file_bytes(path)
        days = day_store.file_bytes(day_files.day_path(path, D1)) + day_store.file_bytes(day_files.day_path(path, D2))
        assert snap["main_db_size_bytes"] == main
        assert snap["day_files_size_bytes"] == days
        assert snap["db_size_bytes"] == main + days
        assert snap["total_logs_count"] == 4
        assert [(f["day"], f["state"], f["logs"]) for f in snap["log_files"]] == [
            (D2, "open", 2), (D1, "sealed", 2),
        ]
        day_store.forget_connections()


@pytest.fixture
def api_env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    reset_crypto_cache()
    lifecycle.reset()
    day_store.forget_id_blocks()
    storage_metrics.clear_storage_snapshot_cache()
    path = tmp_path / "logs.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    _upgraded_with_legacy(path, [])
    get_or_create_master_key(tmp_path / ".secret_key")
    yield path
    reset_crypto_cache()
    day_store.forget_connections()
    storage_metrics.clear_storage_snapshot_cache()


@pytest_asyncio.fixture
async def client(api_env):
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test", headers=CSRF) as c:
        c.cookies.set(SESSION_COOKIE_NAME, create_session_token(user_id=1))
        yield c


@pytest.mark.asyncio
async def test_the_storage_overview_lists_each_file_with_when_it_expires(api_env, client):
    _write(api_env, [_row(D1, 1)])
    with open_db(api_env) as conn:
        conn.execute("INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES ('retention_days', '7', datetime('now'))")
    body = (await client.get("/api/system/storage")).json()
    assert body["retention_days"] == 7
    assert body["db_size_bytes"] == body["main_db_size_bytes"] + body["day_files_size_bytes"]
    files = {f["day"]: f for f in body["log_files"]}
    assert files[D1]["logs"] == 1 and files[D1]["file_name"] == "logs-2026-03-27-UTC.db"
    # Deleted from the first prune once its whole day is 7 days old: 00:00 UTC, 8 days after its start
    assert files[D1]["expires_at"] == "2026-04-04T00:00:00+00:00"
    assert "legacy" not in files


def test_the_indexer_seals_finished_days_when_idle_at_most_once_a_minute(db):
    from app.services.fts_indexer import FTSIndexWorker

    _write(db, [_row(D1, 1)])
    worker = FTSIndexWorker(db, batch_size=100)
    try:
        # The pass that leaves the day fully indexed seals it
        assert worker._index_pending_chunk(100) == 1
        assert _catalogue(db)[D1]["state"] == "sealed"
        # A late log opens it again; the next idle pass inside the minute does not look
        _write(db, [_row(D1, 2)])
        worker._index_pending_chunk(100)
        worker._index_pending_chunk(100)
        assert _catalogue(db)[D1]["state"] == "open"
        worker._next_seal_check = 0.0
        worker._index_pending_chunk(100)
        assert _catalogue(db)[D1]["state"] == "sealed" and _catalogue(db)[D1]["row_count"] == 2
    finally:
        worker.close()


class TestReviewFixes:
    def test_compaction_headroom_counts_the_live_data_not_the_file(self, tmp_path):
        day_store.forget_id_blocks()
        path = tmp_path / "logs.db"
        _upgraded_with_legacy(path, [("2026-03-01T10:00:00+00:00", f"old {i} " + "x" * 200) for i in range(3000)])
        with open_db(path) as conn:
            assert log_store.drop_legacy(conn)  # the table goes; the file keeps its size
        footprint = retention.get_db_footprint_bytes(path)
        live = retention.get_db_live_bytes(path)
        assert live < footprint / 4
        free = 2 * live + 10 * 1024**2  # room for the live data twice, not for the file twice
        with mock.patch.object(retention, "_free_bytes", return_value=free):
            assert retention.check_vacuum_headroom(path, safe_margin_bytes=0)[0] == live

    def test_the_snapshot_keeps_its_figures_while_logs_db_cannot_be_written(self, three_days):
        storage_metrics.clear_storage_snapshot_cache()
        with mock.patch.object(day_store, "refresh_open_figures", side_effect=sqlite3.OperationalError("database is locked")):
            snap = storage_metrics.sample_storage_metrics(three_days)
        assert snap["total_logs_count"] == 7
        assert {f["day"] for f in snap["log_files"]} - {"legacy"} == {D1, D2, D3}
        assert snap["day_files_size_bytes"] > 0

    @pytest.mark.parametrize("how", ["delete", "relabel"])
    def test_a_change_to_a_sealed_file_that_stops_part_way_still_rewrites_its_figures(self, db, how):
        _write(db, [_row(D1, h % 24, message=f"disk {h}") for h in range(30)])
        index_pending_logs(db)
        _seal_all(db)

        def stop(*_a):
            raise RuntimeError("stopped")

        with open_db(db) as conn, pytest.raises(RuntimeError):
            if how == "delete":
                log_store.delete(conn, LogFilter(query="disk"), 10, stop)
            else:
                with mock.patch.object(log_store, "_pause", stop):
                    log_store.relabel_host(conn, "10.0.0.1", "storage", batch_size=10)
        with open_db(db) as conn:
            day_conn = day_store.connection(day_files.day_path(db, D1))
            left = day_conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0]
            renamed = day_conn.execute("SELECT COUNT(*) FROM logs JOIN hosts ON hosts.id = host_id WHERE hosts.name = 'storage'").fetchone()[0]
        entry = _catalogue(db)[D1]
        counts = _counts(db, D1)
        assert entry["row_count"] == left == sum(counts.values())
        assert sum(c for k, c in counts.items() if k[1] == "storage") == renamed
        assert (left, renamed) != (30, 0)  # one batch went through before the stop

    def test_a_reader_keeps_its_connections_when_another_thread_forgets_them(self, three_days):
        _seal_all(three_days)
        with open_db(three_days) as conn:
            parts = day_store.parts(conn)
            newest = parts[0].conn  # opened
            # Another thread deletes a file: only the generation moves for this one
            with day_store._generation_lock:
                day_store._generation += 1
            assert parts[2].conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0] == 4  # opens another file
            assert newest.execute("SELECT COUNT(*) FROM logs").fetchone()[0] == 1  # still usable
            # Set aside, then closed a few minutes later
            later = day_store.time.monotonic() + day_store.RETIRED_CLOSE_SECONDS + 1
            with mock.patch.object(day_store.time, "monotonic", return_value=later):
                day_store.connection(day_files.day_path(three_days, D2))
            with pytest.raises(sqlite3.ProgrammingError):
                newest.execute("SELECT 1")

    def test_connections_unused_for_a_while_are_closed(self, three_days):
        first = day_store.connection(day_files.day_path(three_days, D1))
        start = day_store.time.monotonic()
        with mock.patch.object(day_store.time, "monotonic", return_value=start + day_store.IDLE_CLOSE_SECONDS + 1):
            day_store.connection(day_files.day_path(three_days, D2))
        first.execute("SELECT 1")  # set aside, not yet closed: a caller may still hold it
        with mock.patch.object(
            day_store.time, "monotonic",
            return_value=start + day_store.IDLE_CLOSE_SECONDS + day_store.RETIRED_CLOSE_SECONDS + 2,
        ):
            day_store.connection(day_files.day_path(three_days, D2))
        with pytest.raises(sqlite3.ProgrammingError):
            first.execute("SELECT 1")
        assert day_store.connection(day_files.day_path(three_days, D1)) is not first

    def test_a_days_first_write_never_adopts_a_file_with_no_record(self, db):
        today = datetime.datetime.now(_UTC).date().isoformat()
        stray = day_files.day_path(db, today)
        stray.write_bytes(b"not ours")
        _write(db, [_row(today, 0)])
        assert [r["message"] for r in stored_logs(db)] == ["disk full"]
        (aside,) = db.parent.glob(f"{stray.name}.unlisted-*")
        assert aside.read_bytes() == b"not ours"


class TestSealedPartialDeleteCompaction:
    def _seed_day(self, db: Path, day: str, count: int = 2000, seal: bool = True) -> Path:
        rows = [
            _row(
                day,
                i % 24,
                host="noisy-host" if i % 2 == 0 else "quiet-host",
                app="noisy-app" if i % 2 == 0 else "quiet-app",
                message=f"req {i} GET /api/v1/items/{i} status=200 latency={i % 99}ms user=svc{i % 17} payload",
            )
            for i in range(count)
        ]
        _write(db, rows)
        index_pending_logs(db)
        if seal:
            with open_db(db) as conn:
                assert day_store.seal(conn, day) is True
        return day_files.day_path(db, day)

    def _delete_noisy(self, db: Path) -> None:
        with open_db(db) as conn:
            assert log_store.delete(conn, LogFilter(sources=("noisy-host",)), batch_size=500, between_batches=lambda: None) == 1000

    def _freelist(self, path: Path) -> int:
        return day_store.connection(path).execute("PRAGMA freelist_count").fetchone()[0]

    def test_delete_leaves_compaction_to_a_separate_step(self, db):
        path = self._seed_day(db, D1)
        self._delete_noisy(db)
        assert self._freelist(path) > 0

    def test_sparse_sealed_file_is_compacted_and_catalogue_updated(self, db):
        path = self._seed_day(db, D1)
        size_before = day_store.file_bytes(path)
        self._delete_noisy(db)

        with open_db(db) as conn:
            assert log_store.compact_sparse_sealed_files(conn) == [D1]

        size_after = day_store.file_bytes(path)
        assert size_after < size_before * 0.65
        entry = _catalogue(db)[D1]
        assert entry["state"] == "sealed"
        assert entry["row_count"] == 1000
        assert entry["size_bytes"] == size_after
        assert self._freelist(path) == 0
        with open_db(db, sqlite3.Row) as conn:
            total, _ = log_store.search(conn, LogFilter(query="payload"), fetch=5, count_limit=2000)
            assert total == 1000
            # Nothing left to compact the second time
            assert log_store.compact_sparse_sealed_files(conn) == []

    def test_small_delete_below_threshold_is_not_compacted(self, db):
        path = self._seed_day(db, D1)
        ids = tuple(r[0] for r in day_store.connection(path).execute("SELECT id FROM logs ORDER BY id LIMIT 5").fetchall())
        with open_db(db) as conn:
            assert log_store.delete(conn, LogFilter(log_ids=ids), batch_size=500, between_batches=lambda: None) == 5
            assert log_store.compact_sparse_sealed_files(conn) == []

    def test_open_day_file_is_not_compacted(self, db):
        path = self._seed_day(db, D1, seal=False)
        self._delete_noisy(db)
        with open_db(db) as conn:
            assert log_store.compact_sparse_sealed_files(conn) == []
        assert self._freelist(path) > 0

    def test_yesterdays_sealed_file_waits_for_a_later_run(self, db):
        yesterday = (datetime.datetime.now(_UTC).date() - datetime.timedelta(days=1)).isoformat()
        path = self._seed_day(db, yesterday)
        self._delete_noisy(db)
        with open_db(db) as conn:
            assert log_store.compact_sparse_sealed_files(conn) == []
        assert self._freelist(path) > 0

    def test_low_disk_headroom_skips_compaction_with_a_warning(self, db, caplog):
        path = self._seed_day(db, D1)
        self._delete_noisy(db)
        with mock.patch.object(retention, "check_vacuum_headroom", side_effect=retention.InsufficientDiskSpaceError("disk full")):
            with caplog.at_level("WARNING"), open_db(db) as conn:
                assert log_store.compact_sparse_sealed_files(conn) == []
        assert "Skipping compaction of sealed day file" in caplog.text
        assert self._freelist(path) > 0

    def test_failed_fts_optimize_rolls_back_transaction_on_cached_connection(self, db, caplog):
        path = self._seed_day(db, D1)
        self._delete_noisy(db)
        real_conn = day_store.connection(path)

        class _FailOptimizeProxy:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def execute(self, sql, *args, **kwargs):
                if "VALUES('optimize')" in sql:
                    # Simulate SQLite starting an implicit transaction before failing mid-optimize
                    self._inner.execute("BEGIN")
                    raise sqlite3.OperationalError("database is locked")
                return self._inner.execute(sql, *args, **kwargs)

        proxy = _FailOptimizeProxy(real_conn)
        with caplog.at_level("WARNING"), open_db(db) as conn, mock.patch.object(day_store, "connection", return_value=proxy):
            assert log_store.compact_sparse_sealed_files(conn) == []
        assert real_conn.in_transaction is False
        assert real_conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert "Could not compact the sealed day file" in caplog.text

    def test_blocked_post_vacuum_checkpoint_warns_and_still_compacts(self, db, caplog):
        path = self._seed_day(db, D1)
        self._delete_noisy(db)
        real_conn = day_store.connection(path)

        class _BusyTruncateProxy:
            def __init__(self, inner):
                self._inner = inner
                self._truncates = 0

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def execute(self, sql, *args, **kwargs):
                if sql == "PRAGMA wal_checkpoint(TRUNCATE)":
                    self._truncates += 1
                    if self._truncates == 2:
                        return mock.Mock(fetchone=lambda: (1, 10, 0))
                return self._inner.execute(sql, *args, **kwargs)

        proxy = _BusyTruncateProxy(real_conn)
        with caplog.at_level("WARNING"), open_db(db) as conn, mock.patch.object(day_store, "connection", return_value=proxy):
            assert day_store.compact_if_sparse(conn, D1) is True
        assert "it is left until they finish" in caplog.text

    def test_nightly_prune_compacts_sparse_sealed_files(self, db):
        path = self._seed_day(db, D1)
        self._delete_noisy(db)
        retention.execute_prune(db, retention_days=3650, index_pending=False)
        assert self._freelist(path) == 0
        assert _catalogue(db)[D1]["size_bytes"] == day_store.file_bytes(path)

    @pytest.mark.asyncio
    async def test_delete_request_compacts_in_the_background_under_the_operation_lock(self, db):
        path = self._seed_day(db, D1)
        started: list = []
        real_start = log_deletion.start_day_file_cleaning

        def _spy(db_path):
            task = real_start(db_path)
            started.append(task)
            # The lock is held until the compaction finishes
            with pytest.raises(operation_guard.OperationInProgressError):
                with operation_guard.operation_guard("prune"):
                    pass
            return task

        with mock.patch.object(log_deletion, "start_day_file_cleaning", side_effect=_spy):
            result = await log_deletion.execute_delete_logs_async(db, LogDeleteRequest(sources=["noisy-host"]), batch_size=500)
        assert result["deleted_count"] == 1000
        assert len(started) == 1 and started[0] is not None
        assert await started[0] == [D1]
        assert self._freelist(path) == 0
        with operation_guard.operation_guard("prune"):
            pass

    @pytest.mark.asyncio
    async def test_deletes_while_another_operation_runs_are_cleaned_once_it_has_finished(self, db, monkeypatch):
        monkeypatch.setattr(log_deletion, "CLEAN_RETRY_SECONDS", 0.01)
        path = self._seed_day(db, D1)
        with operation_guard.operation_guard("backup"):
            for app in ("noisy-app", "quiet-app"):
                result = await log_deletion.execute_delete_logs_async(
                    db, LogDeleteRequest(query="svc7", apps=[app]), batch_size=500
                )
                assert result["deleted_count"] > 0
            waiting = log_deletion._waiting_clean
            # One clean-up waits for both deletes
            assert log_deletion.start_day_file_cleaning(db) is waiting
            assert day_store.has_deleted_words(day_store.connection(path))
        assert await waiting == [D1]
        assert not day_store.has_deleted_words(day_store.connection(path))
        assert log_deletion._waiting_clean is None

    @pytest.mark.asyncio
    async def test_a_delete_that_fails_part_way_still_starts_the_clean_up(self, db):
        with (
            mock.patch.object(log_deletion, "execute_delete_logs", side_effect=sqlite3.OperationalError("database is locked")),
            mock.patch.object(log_deletion, "start_day_file_cleaning") as start,
            pytest.raises(sqlite3.OperationalError),
        ):
            await log_deletion.execute_delete_logs_async(db, LogDeleteRequest(query="x"))
        start.assert_called_once_with(db)

    @pytest.mark.asyncio
    async def test_delete_that_removes_nothing_starts_no_compaction(self, db):
        self._seed_day(db, D1)
        with mock.patch.object(log_deletion, "start_day_file_cleaning") as start:
            result = await log_deletion.execute_delete_logs_async(db, LogDeleteRequest(sources=["no-such-host"]), batch_size=500)
        assert result["deleted_count"] == 0
        start.assert_not_called()


SECRET = "zqxleaktoken"
TODAY = datetime.datetime.now(_UTC).date().isoformat()


def _files_holding(db: Path, text: str) -> list[str]:
    """The files beside the database whose raw bytes hold this text."""
    return sorted(p.name for p in db.parent.iterdir() if p.is_file() and text.encode() in p.read_bytes())


class TestDeletedTextLeavesTheFiles:
    """A deleted log's text is in no file, read as raw bytes, once the step after the delete has run."""

    @pytest.fixture(autouse=True)
    def _short_waits(self, monkeypatch):
        monkeypatch.setattr(day_store, "WAL_RETRY_SECONDS", 0.01)
        monkeypatch.setattr(day_store, "WAL_TRIES", 3)

    def _seed(self, db: Path, day: str, seal: bool, count: int = 600) -> None:
        rows = [_row(day, 0, message=f"req {i} GET /api/items/{i * 7} user=svc{i % 17}") for i in range(count)]
        rows[count // 2]["message"] = rows[count // 2]["raw"] = f"login password={SECRET} accepted"
        for start in range(0, count, 100):
            # Several batches, so the index of an open day has several segments
            _write(db, rows[start:start + 100])
            index_pending_logs(db)
        if seal:
            with open_db(db) as conn:
                assert day_store.seal(conn, day) is True

    def _delete(self, db: Path, **criteria) -> None:
        with open_db(db) as conn:
            assert log_store.delete(conn, LogFilter(**criteria), 100, lambda: None) == 1

    def _clean(self, db: Path) -> list[str]:
        with open_db(db) as conn:
            return log_store.remove_deleted_text(conn, lambda: None)

    def test_every_connection_that_writes_overwrites_deleted_text(self, db):
        from app.api.deps import get_thread_connection
        from app.core.migrations import get_connection
        from app.core.pipeline import QueueConsumer

        self._seed(db, D1, seal=False, count=100)
        consumer = QueueConsumer(db)
        opened = get_connection(db)
        try:
            for conn in (
                opened, get_thread_connection(db), consumer._get_connection(), day_store._main_write_conn(db),
                day_store.connection(day_files.day_path(db, D1)),
            ):
                assert conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
        finally:
            opened.close()
            consumer._close_conn()

    @pytest.mark.parametrize("day, seal", [(D1, True), (D1, False), (TODAY, False)])
    def test_words_leave_the_day_file_and_its_wal(self, db, day, seal):
        self._seed(db, day, seal)
        assert _files_holding(db, SECRET)
        self._delete(db, query=SECRET)
        # The index still holds the word: the step has something to do
        assert _files_holding(db, SECRET)
        assert self._clean(db) == [day]
        assert _files_holding(db, SECRET) == []
        with open_db(db, sqlite3.Row) as conn:
            assert log_store.count_matching(conn, LogFilter(query="req")) == 599
            assert log_store.count_matching(conn, LogFilter(query=SECRET)) == 0
            assert log_store.count_matching(conn, LogFilter(query="svc3")) == len([i for i in range(600) if i % 17 == 3])
        day_conn = day_store.connection(day_files.day_path(db, day))
        day_conn.execute("INSERT INTO logs_fts(logs_fts, rank) VALUES('integrity-check', 0)")
        day_conn.rollback()

    def test_a_deleted_log_not_yet_indexed_leaves_too(self, db):
        self._seed(db, TODAY, seal=False)
        _write(db, [_row(TODAY, 0, message="login password=otherzqxsecret accepted")])
        with open_db(db) as conn:
            last = log_store.max_id(conn)
        self._delete(db, log_ids=(last,))
        self._clean(db)
        assert _files_holding(db, "otherzqxsecret") == []

    @pytest.mark.parametrize("by_id", [True, False])
    def test_the_indexer_cannot_index_a_log_while_it_is_deleted(self, db, monkeypatch, by_id):
        """Its words would stay in the index with nothing marking them deleted."""
        self._seed(db, TODAY, seal=False)
        with open_db(db) as conn:
            # _seed puts the secret in the middle one of its 600 rows
            log_id = log_store.max_id(conn) - 299
        real, tried = day_store._unindex, []

        def unindex(day_conn, ids):
            with open_db(day_files.day_path(db, TODAY)) as indexer:
                indexer.execute("PRAGMA busy_timeout=0;")
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    indexer.execute("BEGIN IMMEDIATE")
            tried.append(ids)
            real(day_conn, ids)

        monkeypatch.setattr(day_store, "_unindex", unindex)
        self._delete(db, **({"log_ids": (log_id,)} if by_id else {"query": SECRET}))
        assert len(tried) == 1

    def test_small_steps_let_new_logs_in_between(self, db, monkeypatch):
        monkeypatch.setattr(day_store, "MERGE_STEP_PAGES", 1)
        self._seed(db, TODAY, seal=False)
        self._delete(db, query=SECRET)
        steps = 0

        def store_more() -> None:
            nonlocal steps
            steps += 1
            if steps <= 10:
                _write(db, [_row(TODAY, 0, message=f"late {steps}")])
                index_pending_logs(db)

        with open_db(db) as conn:
            assert log_store.remove_deleted_text(conn, store_more) == [TODAY]
        assert steps > 1
        assert _files_holding(db, SECRET) == []
        with open_db(db) as conn:
            assert log_store.count_matching(conn, LogFilter(query="late")) == min(steps, 10)

    def test_a_day_with_nothing_deleted_is_not_rewritten(self, db):
        self._seed(db, D1, seal=True)
        path = day_files.day_path(db, D1)
        before = path.read_bytes()
        assert self._clean(db) == []
        assert path.read_bytes() == before

    def test_an_interrupted_merge_is_finished_by_the_nightly_prune(self, db, monkeypatch, caplog):
        self._seed(db, D1, seal=True)
        self._delete(db, query=SECRET)

        def fail(*_args) -> None:
            raise sqlite3.OperationalError("disk I/O error")

        with monkeypatch.context() as patch, caplog.at_level("WARNING"):
            patch.setattr(day_store, "merge_deleted_words", fail)
            assert self._clean(db) == []
        assert "Could not remove the text of deleted logs" in caplog.text
        assert _files_holding(db, SECRET)
        retention.execute_prune(db, retention_days=3650, index_pending=False)
        assert _files_holding(db, SECRET) == []

    def test_a_wal_a_reader_holds_is_emptied_by_a_later_run(self, db, caplog):
        self._seed(db, D1, seal=True)
        reader = sqlite3.connect(day_files.day_path(db, D1))
        try:
            self._delete(db, query=SECRET)
            reader.execute("BEGIN")
            reader.execute("SELECT COUNT(*) FROM logs").fetchone()
            with caplog.at_level("WARNING"):
                assert self._clean(db) == [D1]
            assert "could not be emptied" in caplog.text
        finally:
            reader.close()
        # Nothing is left to merge, but the WAL is still emptied
        assert self._clean(db) == []
        assert _files_holding(db, SECRET) == []
