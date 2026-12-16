"""
Tests for storage metrics, retention prune worker, healthcheck, settings encryption, and host aliases.
"""

import asyncio
import datetime
import os
import sqlite3
import stat
from pathlib import Path
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import pipeline as pipeline_mod
from app.core.pipeline import QueueConsumer
from app.core.migrations import get_connection, run_migrations
from app.core.rate_limiter import login_rate_limiter
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    decrypt_value,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.core.sse import sse_manager
from app.cli import seed_logs
from app.api.deps import run_db_query
from app.collectors.docker_collector import DockerTailer, _tail_container_logs
from app.main import _supervise_worker, create_app
from app.services.retention import (
    InsufficientDiskSpaceError,
    PruneWorker,
    check_vacuum_headroom,
    execute_prune,
    execute_vacuum,
)
from app.services.storage_metrics import (
    StorageMetricsWorker,
    prune_old_metrics,
    record_metrics,
    sample_storage_metrics,
)
from tests.db_helpers import open_db, stored_logs, count_logs, insert_logs_sql, insert_logs_sql_many
from tests.wait_helpers import stays_true, wait_until
from tests.alias_helpers import delete_alias, flat_aliases, set_alias


@pytest.fixture(autouse=True)
def reset_system_env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()

    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)

    run_migrations(db_file)
    get_or_create_master_key(key_file)

    yield

    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()


@pytest_asyncio.fixture
async def client():
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"X-Requested-With": "XMLHttpRequest"},
    ) as ac:
        yield ac


@pytest.fixture
def auth_cookie() -> dict[str, str]:
    token = create_session_token(user_id=1)
    return {SESSION_COOKIE_NAME: token}


def _seed_logs(db_path: Path, entries: list[dict]):
    query = """
        INSERT INTO logs (
            timestamp, received_at, source_ip, source_alias,
            app_name, facility, severity, message, raw
        ) VALUES (
            :timestamp, :received_at, :source_ip, :source_alias,
            :app_name, :facility, :severity, :message, :raw
        )
    """
    with open_db(db_path) as conn:
        insert_logs_sql_many(conn, query, entries)
        conn.commit()


# ===================================================================
# 1. Storage Metrics Sampling & History
# ===================================================================

class TestStorageMetrics:

    def test_sample_returns_correct_keys(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        metrics = sample_storage_metrics(db_file)
        assert "recorded_at" in metrics
        assert "db_size_bytes" in metrics
        assert "disk_free_bytes" in metrics
        assert "disk_total_bytes" in metrics
        assert "total_logs_count" in metrics

    def test_db_size_bytes_positive(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        metrics = sample_storage_metrics(db_file)
        assert metrics["db_size_bytes"] > 0

    def test_disk_values_sane(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        metrics = sample_storage_metrics(db_file)
        assert metrics["disk_total_bytes"] > 0
        assert metrics["disk_free_bytes"] >= 0
        assert metrics["disk_total_bytes"] >= metrics["disk_free_bytes"]

    def test_total_logs_count_zero_initially(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        metrics = sample_storage_metrics(db_file)
        assert metrics["total_logs_count"] == 0

    def test_total_logs_count_after_inserts(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        for i in range(5):
            insert_logs_sql(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias,
                   app_name, facility, severity, message, raw)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                ("2024-01-15T10:00:00", "2024-01-15T10:00:00",
                 "10.0.0.1", "myhost", "app", 1, 6, f"msg{i}", "raw"),
            )
        conn.commit()
        conn.close()

        metrics = sample_storage_metrics(db_file)
        assert metrics["total_logs_count"] == 5

    def test_record_metrics_writes_row(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        metrics = record_metrics(db_file)

        conn = get_connection(db_file)
        rows = conn.execute("SELECT * FROM storage_metrics").fetchall()
        conn.close()

        assert len(rows) == 1
        row = rows[0]
        assert row[1] == metrics["recorded_at"]
        assert row[2] == metrics["db_size_bytes"]
        assert row[3] == metrics["disk_free_bytes"]
        assert row[4] == metrics["disk_total_bytes"]
        assert row[5] == metrics["total_logs_count"]

    def test_prune_old_metrics(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        old_time = (
            datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=31)
        ).isoformat()
        conn.execute(
            """INSERT INTO storage_metrics 
            (recorded_at, db_size_bytes, disk_free_bytes, disk_total_bytes, total_logs_count)
            VALUES (?, ?, ?, ?, ?)""",
            (old_time, 1000, 2000, 3000, 0),
        )
        recent_time = datetime.datetime.now(datetime.timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO storage_metrics 
            (recorded_at, db_size_bytes, disk_free_bytes, disk_total_bytes, total_logs_count)
            VALUES (?, ?, ?, ?, ?)""",
            (recent_time, 1000, 2000, 3000, 0),
        )
        conn.commit()
        conn.close()

        deleted = prune_old_metrics(db_file)
        assert deleted == 1

        conn = get_connection(db_file)
        remaining = conn.execute("SELECT COUNT(*) FROM storage_metrics").fetchone()[0]
        conn.close()
        assert remaining == 1


# ===================================================================
# 2. Retention Prune Worker & Maintenance
# ===================================================================

class TestRetentionAndPruneWorker:

    @pytest.mark.asyncio
    async def test_maintenance_prune_and_storage_metrics(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        old_time = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=45)).isoformat()
        fresh_time = datetime.datetime.now(datetime.timezone.utc).isoformat()

        entries = [
            {
                "timestamp": old_time,
                "received_at": old_time,
                "source_ip": "10.0.0.1",
                "source_alias": "srv1",
                "app_name": "app",
                "facility": 1,
                "severity": 6,
                "message": "old log to prune",
                "raw": "raw old",
            },
            {
                "timestamp": fresh_time,
                "received_at": fresh_time,
                "source_ip": "10.0.0.1",
                "source_alias": "srv1",
                "app_name": "app",
                "facility": 1,
                "severity": 6,
                "message": "fresh log to keep",
                "raw": "raw fresh",
            },
        ]
        _seed_logs(db_file, entries)

        res_prune = await client.post("/api/maintenance/prune")
        assert res_prune.status_code == 200
        prune_data = res_prune.json()
        assert prune_data["status"] == "ok"
        assert prune_data["deleted_logs"] == 1
        assert "metrics" in prune_data
        assert prune_data["metrics"]["total_logs_count"] == 1

        res_storage = await client.get("/api/system/storage")
        assert res_storage.status_code == 200
        storage_data = res_storage.json()
        assert storage_data["total_logs_count"] == 1
        assert len(storage_data["history"]) >= 1

    @pytest.mark.asyncio
    async def test_prune_worker_daily_task(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        old_time = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=45)).isoformat()
        entries = [
            {
                "timestamp": old_time,
                "received_at": old_time,
                "source_ip": "10.0.0.1",
                "source_alias": "srv1",
                "app_name": "app",
                "facility": 1,
                "severity": 6,
                "message": "old log pruned by worker",
                "raw": "raw old",
            }
        ]
        _seed_logs(db_file, entries)

        worker = PruneWorker(db_file)
        task = asyncio.create_task(worker.run())

        await wait_until(lambda: not [r for r in stored_logs(db_file) if r["message"] == "old log pruned by worker"])
        await worker.stop()
        await task

    def test_execute_prune_safety_clamps_zero_and_negative_days(self, tmp_path: Path):
        """execute_prune must clamp retention_days <= 0 to at least 1 day so recent logs are preserved."""
        db_file = tmp_path / "logs.db"
        run_migrations(db_file)

        # Seed recent logs (from today)
        with open_db(db_file) as conn:
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            for i in range(10):
                insert_logs_sql(conn, """
                    INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                    VALUES (?, ?, '192.168.1.1', 'gw', 'app', 1, 6, 'recent log', 'recent log')
                    """,
                    (now, now),
                )
            conn.commit()

        # Calling prune with 0 or negative days must clamp to 1 and NOT delete today's logs
        res_zero = execute_prune(db_file, retention_days=0)
        assert res_zero["deleted_logs"] == 0

        res_neg = execute_prune(db_file, retention_days=-5)
        assert res_neg["deleted_logs"] == 0

        assert count_logs(db_file) == 10

    def test_execute_prune_iso_datetime_boundary_comparison(self, tmp_path: Path):
        """execute_prune accurately compares ISO-8601 timestamps containing 'T' against cutoff_iso."""
        db_file = tmp_path / "logs.db"
        run_migrations(db_file)

        now = datetime.datetime.now(datetime.timezone.utc)
        # 15 days ago (older than 14 days retention)
        old_ts = (now - datetime.timedelta(days=15)).isoformat()
        # 13 days ago (younger than 14 days retention)
        fresh_ts = (now - datetime.timedelta(days=13)).isoformat()

        with open_db(db_file) as conn:
            insert_logs_sql(conn, """
                INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                VALUES (?, ?, '192.168.1.1', 'gw', 'app', 1, 6, 'old iso log', 'old iso log')
                """,
                (old_ts, old_ts),
            )
            insert_logs_sql(conn, """
                INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                VALUES (?, ?, '192.168.1.1', 'gw', 'app', 1, 6, 'fresh iso log', 'fresh iso log')
                """,
                (fresh_ts, fresh_ts),
            )
            conn.commit()

        res = execute_prune(db_file, retention_days=14)
        assert res["deleted_logs"] == 1

        assert [r["message"] for r in stored_logs(db_file)] == ["fresh iso log"]


    @pytest.mark.asyncio
    async def test_storage_metrics_worker_manual_trigger_single_row(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        worker = StorageMetricsWorker(db_file)
        task = asyncio.create_task(worker.run())

        def samples() -> int:
            with open_db(db_file) as conn:
                return conn.execute("SELECT COUNT(*) FROM storage_metrics").fetchone()[0]

        await wait_until(lambda: samples() >= 1)

        with open_db(db_file) as conn:
            initial_count = conn.execute("SELECT COUNT(*) FROM storage_metrics").fetchone()[0]
            assert initial_count == 1

        # Trigger manual sample
        metrics = await worker.trigger_sample()
        assert metrics is not None
        assert "recorded_at" in metrics

        # Allow background loop time to execute if it were incorrectly woken
        await asyncio.sleep(0.1)

        with open_db(db_file) as conn:
            after_count = conn.execute("SELECT COUNT(*) FROM storage_metrics").fetchone()[0]
            # Must be exactly 2 (1 initial + 1 manual trigger), not 3 (no duplicate background sample)
            assert after_count == 2

        await worker.stop()
        await task

    def test_seed_logs_refuses_while_logshed_runs(self, tmp_path: Path, capsys):
        from app.core import instance_lock

        db_file = tmp_path / "logs.db"
        running = instance_lock.acquire(db_file, exclusive=False)
        try:
            with pytest.raises(SystemExit) as stopped:
                seed_logs(count=5, db_path=str(db_file))
        finally:
            instance_lock.release(running)
        assert stopped.value.code == 1
        assert "stop it" in capsys.readouterr().err
        assert not list(tmp_path.glob("logs-*-UTC.db"))

    def test_seed_logs_utility(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        inserted = seed_logs(count=100, days=45, db_path=str(db_file))
        assert inserted == 100

        rows = stored_logs(db_file)
        assert len(rows) == 100
        assert min(r["timestamp"] for r in rows) < max(r["timestamp"] for r in rows)

    @pytest.mark.asyncio
    async def test_storage_metrics_worker_exception_backoff(self, tmp_path: Path):
        invalid_path = tmp_path / "non_existent" / "db.sqlite"
        worker = StorageMetricsWorker(invalid_path)

        task = asyncio.create_task(worker.run())
        await asyncio.sleep(0.05)
        await worker.stop()
        await task
        assert not worker._running

    @pytest.mark.asyncio
    async def test_prune_worker_exception_backoff(self, tmp_path: Path):
        invalid_path = tmp_path / "non_existent" / "db.sqlite"
        worker = PruneWorker(invalid_path)

        task = asyncio.create_task(worker.run())
        await asyncio.sleep(0.05)
        await worker.stop()
        await task
        assert not worker._running

    @pytest.mark.asyncio
    async def test_supervise_worker_restarts_on_error(self, monkeypatch):
        import app.main as main_mod

        # The first restart waits the initial backoff (1 s in production)
        monkeypatch.setattr(main_mod, "_WORKER_INITIAL_BACKOFF_SECONDS", 0.01)
        attempts = 0

        async def failing_worker():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("Simulated transient worker crash")
            await asyncio.sleep(0.5)

        task = asyncio.create_task(_supervise_worker(failing_worker, "TestWorker"))
        await wait_until(lambda: attempts >= 2)
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    def test_wal_checkpoint_busy_falls_back_to_passive(self, tmp_path: Path, monkeypatch, caplog):
        """
        When PRAGMA wal_checkpoint(TRUNCATE) returns busy=1, execute_prune logs a warning
        and falls back to PRAGMA wal_checkpoint(PASSIVE) without raising unhandled errors.
        """
        import logging
        import app.services.retention as ret_mod

        db_file = tmp_path / "logs.db"
        orig_get_conn = ret_mod.get_connection
        executed_statements = []

        class MockCursor:
            def __init__(self, real_cursor):
                self._real = real_cursor
                self.last_query = None

            def execute(self, sql, params=None):
                executed_statements.append(sql)
                self.last_query = sql
                if "PRAGMA wal_checkpoint(TRUNCATE)" in sql:
                    return self
                elif "PRAGMA wal_checkpoint(PASSIVE)" in sql:
                    return self
                if params is not None:
                    return self._real.execute(sql, params)
                return self._real.execute(sql)

            def fetchone(self):
                if self.last_query and "PRAGMA wal_checkpoint(TRUNCATE)" in self.last_query:
                    # Return (busy=1, log_pages=15, checkpointed_pages=5)
                    return (1, 15, 5)
                elif self.last_query and "PRAGMA wal_checkpoint(PASSIVE)" in self.last_query:
                    return (0, 15, 10)
                return self._real.fetchone()

            def __getattr__(self, name):
                return getattr(self._real, name)

        class MockConn:
            def __init__(self, real_conn):
                self._real = real_conn

            def cursor(self):
                return MockCursor(self._real.cursor())

            def __getattr__(self, name):
                return getattr(self._real, name)

        monkeypatch.setattr(ret_mod, "get_connection", lambda p: MockConn(orig_get_conn(p)))

        with caplog.at_level(logging.WARNING):
            result = ret_mod.execute_prune(db_file, retention_days=14)

        assert result["status"] == "ok"
        # Must have attempted TRUNCATE and then fallen back to PASSIVE
        assert any("PRAGMA wal_checkpoint(TRUNCATE)" in s for s in executed_statements)
        assert any("PRAGMA wal_checkpoint(PASSIVE)" in s for s in executed_statements)
        assert any("blocked by active readers" in record.message for record in caplog.records)

    def test_wal_checkpoint_non_busy_does_not_fall_back(self, tmp_path: Path, monkeypatch):
        """
        When PRAGMA wal_checkpoint(TRUNCATE) returns busy=0, PASSIVE fallback is not triggered.
        """
        import app.services.retention as ret_mod

        db_file = tmp_path / "logs.db"
        orig_get_conn = ret_mod.get_connection
        executed_statements = []

        class MockCursor:
            def __init__(self, real_cursor):
                self._real = real_cursor
                self.last_query = None

            def execute(self, sql, params=None):
                executed_statements.append(sql)
                self.last_query = sql
                if "PRAGMA wal_checkpoint" in sql:
                    return self
                if params is not None:
                    return self._real.execute(sql, params)
                return self._real.execute(sql)

            def fetchone(self):
                if self.last_query and "PRAGMA wal_checkpoint(TRUNCATE)" in self.last_query:
                    # Succeeded without busy
                    return (0, 10, 10)
                return self._real.fetchone()

            def __getattr__(self, name):
                return getattr(self._real, name)

        class MockConn:
            def __init__(self, real_conn):
                self._real = real_conn

            def cursor(self):
                return MockCursor(self._real.cursor())

            def __getattr__(self, name):
                return getattr(self._real, name)

        monkeypatch.setattr(ret_mod, "get_connection", lambda p: MockConn(orig_get_conn(p)))

        result = ret_mod.execute_prune(db_file, retention_days=14)
        assert result["status"] == "ok"
        assert any("PRAGMA wal_checkpoint(TRUNCATE)" in s for s in executed_statements)
        assert not any("PRAGMA wal_checkpoint(PASSIVE)" in s for s in executed_statements)

    def test_wal_checkpoint_active_reader_lock_real_sqlite(self, tmp_path: Path, monkeypatch):
        """
        Real SQLite test: an active reader holding a read transaction during execute_prune
        is handled gracefully without raising sqlite3.OperationalError or crashing.
        """
        import app.services.retention as retention_mod

        def _short_busy_connection(path):
            # Production busy_timeout is 5s; the lock is held for the whole call, so shorten the wait
            conn = get_connection(path)
            conn.execute("PRAGMA busy_timeout=100;")
            return conn

        monkeypatch.setattr(retention_mod, "get_connection", _short_busy_connection)

        db_file = tmp_path / "logs.db"
        run_migrations(db_file)

        # Seed log
        with open_db(db_file) as conn:
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw) "
                "VALUES (?, ?, '10.0.0.1', 'host', 'app', 1, 6, 'test log', 'test raw')",
                (now, now),
            )
            conn.commit()

        # Hold a read lock in a separate connection
        reader_conn = get_connection(db_file)
        try:
            reader_conn.execute("BEGIN DEFERRED;")
            reader_conn.execute("SELECT COUNT(*) FROM logs;").fetchone()

            # Run execute_prune in another connection while reader holds read transaction
            res = execute_prune(db_file, retention_days=14)
            assert res["status"] == "ok"
        finally:
            reader_conn.close()

    @pytest.mark.asyncio
    async def test_lifespan_graceful_shutdown_drains_uncommitted_logs(self, tmp_path: Path):
        """
        Integration test: When FastAPI application shuts down via lifespan context manager,
        any pending uncommitted logs in the queue are drained and committed to SQLite.
        """
        from app.main import create_app, lifespan
        from app.core.pipeline import get_queue

        db_file = tmp_path / "logs.db"
        app = create_app()

        async with lifespan(app):
            # Enqueue 15 logs directly into the pipeline queue while app is running
            q = get_queue()
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            for i in range(15):
                q.put_nowait({
                    "timestamp": now,
                    "received_at": now,
                    "source_ip": "10.0.0.1",
                    "source_alias": "srv1",
                    "app_name": "lifespan_test",
                    "facility": 1,
                    "severity": 6,
                    "message": f"shutdown_lifespan_msg_{i}",
                    "raw": f"shutdown_lifespan_msg_{i}",
                })

        # Exiting lifespan triggers the shutdown sequence including queue draining
        count = sum(1 for r in stored_logs(db_file) if r["app_name"] == "lifespan_test")
        assert count == 15

    @pytest.mark.asyncio
    async def test_lifespan_graceful_shutdown_drains_even_if_collector_stop_raises(
        self, tmp_path: Path, monkeypatch
    ):
        """
        If a collector raises an unexpected exception during stop(), lifespan shutdown
        isolates the error and guarantees that QueueConsumer.stop() drains uncommitted logs.
        """
        import app.main as main_mod
        from app.main import create_app, lifespan
        from app.core.pipeline import get_queue

        db_file = tmp_path / "logs.db"
        app = create_app()

        class FaultyTailer:
            async def stop(self):
                raise RuntimeError("Docker socket severed")

        async with lifespan(app):
            # Inject faulty collector
            monkeypatch.setattr(main_mod, "_docker_tailer", FaultyTailer())

            q = get_queue()
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            for i in range(8):
                q.put_nowait({
                    "timestamp": now,
                    "received_at": now,
                    "source_ip": "10.0.0.1",
                    "source_alias": "srv1",
                    "app_name": "faulty_collector_test",
                    "facility": 1,
                    "severity": 6,
                    "message": f"faulty_collector_msg_{i}",
                    "raw": f"faulty_collector_msg_{i}",
                })

        count = sum(1 for r in stored_logs(db_file) if r["app_name"] == "faulty_collector_test")
        assert count == 8


# ===================================================================
# 3. System Healthcheck
# ===================================================================

class TestSystemHealthcheck:

    @pytest.mark.asyncio
    async def test_health_check(self, client: AsyncClient, auth_cookie: dict):
        # Unauthenticated request returns minimal {"status": "ok"}
        res = await client.get("/api/health")
        assert res.status_code == 200
        data = res.json()
        assert data == {"status": "ok"}

        # Authenticated request returns detailed queue and ingest metrics
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res_auth = await client.get("/api/health")
        assert res_auth.status_code == 200
        data_auth = res_auth.json()
        assert data_auth["status"] == "ok"
        assert data_auth["db"] == "ok"
        assert isinstance(data_auth["queue_depth"], int)
        assert isinstance(data_auth["dropped_logs"], int)
        assert "ingest_rate" in data_auth
        assert isinstance(data_auth["ingest_rate"], (int, float))
        assert data_auth["ingest_rate"] >= 0.0

    @pytest.mark.asyncio
    async def test_health_shows_syslog_tls_to_signed_in_users_only(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch
    ):
        from unittest.mock import MagicMock

        import app.main as main_mod

        monkeypatch.setattr(main_mod, "get_syslog_server", lambda: None)
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        assert (await client.get("/api/health")).json()["syslog_tls"] is None

        server = MagicMock()
        server.tls_snapshot.return_value = {
            "port": None,
            "not_after": datetime.datetime(2027, 3, 14, 9, 30, tzinfo=datetime.timezone.utc),
            "warn_from": datetime.datetime(2027, 2, 28, 9, 30, tzinfo=datetime.timezone.utc),
            "error": "could not listen on 0.0.0.0:6514: [Errno 98] Address in use",
            "error_stage": "listen",
            "error_at": datetime.datetime(2026, 12, 16, 8, 0, tzinfo=datetime.timezone.utc),
        }
        monkeypatch.setattr(main_mod, "get_syslog_server", lambda: server)
        data = (await client.get("/api/health")).json()
        assert data["status"] == "ok"
        assert data["syslog_tls"] == {
            "port": None,
            "not_after": "2027-03-14T09:30:00+00:00",
            "warn_from": "2027-02-28T09:30:00+00:00",
            "error": "could not listen on 0.0.0.0:6514: [Errno 98] Address in use",
            "error_stage": "listen",
            "error_at": "2026-12-16T08:00:00+00:00",
        }

        client.cookies.clear()
        assert (await client.get("/api/health")).json() == {"status": "ok"}

    @pytest.mark.asyncio
    async def test_health_check_database_failure_returns_503(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch
    ):
        from app.api import system as system_mod

        async def failing_db_query(func):
            raise sqlite3.OperationalError("database is locked or disk error")

        monkeypatch.setattr(system_mod, "run_db_query", failing_db_query)

        # Unauthenticated request returns minimal {"status": "degraded"}
        res = await client.get("/api/health")
        assert res.status_code == 503
        data = res.json()
        assert data == {"status": "degraded"}

        # Authenticated request returns detailed metrics with db error
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res_auth = await client.get("/api/health")
        assert res_auth.status_code == 503
        data_auth = res_auth.json()
        assert data_auth["status"] == "degraded"
        assert data_auth["db"] == "error"


# ===================================================================
# 4. Settings Encryption & Key Management
# ===================================================================

class TestSettingsEncryptionAndKeyManagement:

    def test_secret_key_generated_with_0600_permissions(self, tmp_path: Path, monkeypatch):
        reset_crypto_cache()
        key_file = tmp_path / "perms_test" / ".secret_key"
        monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))

        key = get_or_create_master_key(key_file)
        assert len(key) > 0
        assert key_file.exists()

        mode = stat.S_IMODE(os.stat(key_file).st_mode)
        assert mode == 0o600

    def test_unreadable_secret_key_is_kept_and_start_up_fails(self, tmp_path: Path, monkeypatch):
        """A read error must not replace the key: every stored secret depends on it."""
        reset_crypto_cache()
        monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
        key_file = tmp_path / ".secret_key"
        key_file.write_bytes(b"existing-key-material")
        real_read_bytes = Path.read_bytes

        def failing_read_bytes(self):
            if self == key_file:
                raise OSError(5, "Input/output error")
            return real_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", failing_read_bytes)
        with pytest.raises(RuntimeError, match=str(key_file)):
            get_or_create_master_key(key_file)
        monkeypatch.setattr(Path, "read_bytes", real_read_bytes)
        assert key_file.read_bytes() == b"existing-key-material"
        reset_crypto_cache()

    def test_secret_key_path_that_is_not_a_readable_file_is_left_alone(self, tmp_path: Path, monkeypatch):
        reset_crypto_cache()
        monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
        target = tmp_path / "elsewhere" / "key"
        link = tmp_path / "linked_secret_key"
        link.symlink_to(target)
        with pytest.raises(RuntimeError, match=str(link)):
            get_or_create_master_key(link)
        assert link.is_symlink()
        assert not target.exists()

        directory = tmp_path / "dir_key"
        directory.mkdir()
        with pytest.raises(RuntimeError, match=str(directory)):
            get_or_create_master_key(directory)
        reset_crypto_cache()

    def test_secret_key_path_that_links_to_a_key_file_reads_that_key(self, tmp_path: Path, monkeypatch):
        reset_crypto_cache()
        monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
        target = tmp_path / "mounted" / "key"
        target.parent.mkdir()
        expected = get_or_create_master_key(target)
        reset_crypto_cache()
        link = tmp_path / "linked_secret_key"
        link.symlink_to(target)
        assert get_or_create_master_key(link) == expected
        assert link.is_symlink()
        reset_crypto_cache()

    def test_secret_key_path_that_links_to_an_empty_file_is_refused_and_kept(self, tmp_path: Path, monkeypatch):
        reset_crypto_cache()
        monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
        target = tmp_path / "mounted" / "key"
        target.parent.mkdir()
        target.write_bytes(b"")
        link = tmp_path / "linked_secret_key"
        link.symlink_to(target)
        with pytest.raises(RuntimeError, match="empty"):
            get_or_create_master_key(link)
        assert link.is_symlink()
        assert target.read_bytes() == b""
        reset_crypto_cache()

    def test_existing_secret_key_is_reused_and_an_empty_one_replaced(self, tmp_path: Path, monkeypatch):
        reset_crypto_cache()
        monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
        key_file = tmp_path / ".secret_key"
        first = get_or_create_master_key(key_file)
        reset_crypto_cache()
        assert get_or_create_master_key(key_file) == first

        reset_crypto_cache()
        key_file.write_bytes(b"")
        replaced = get_or_create_master_key(key_file)
        assert replaced and key_file.read_bytes() == replaced
        assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600
        reset_crypto_cache()

    def test_secret_key_environment_variable_override(self, monkeypatch):
        reset_crypto_cache()
        override_key = "custom_super_secret_override_key_12345"
        monkeypatch.setenv("LOGSHED_SECRET_KEY", override_key)

        key = get_or_create_master_key()
        assert key is not None
        reset_crypto_cache()
        key2 = get_or_create_master_key()
        assert key == key2

    @pytest.mark.asyncio
    async def test_settings_encrypted_at_rest_and_never_exposed(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        payload = {
            "ai_provider": "openai",
            "ai_model": "gpt-4o",
            "ai_api_key": "sk-1234567890abcdef1234567890",
            "ai_base_url": "https://api.openai.com/v1",
            "retention_days": 14,
        }
        res_post = await client.post("/api/settings", json=payload)
        assert res_post.status_code == 200

        db_file = tmp_path / "logs.db"
        with open_db(db_file) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT key, value, is_encrypted FROM system_settings")
            rows = {r[0]: (r[1], bool(r[2])) for r in cursor.fetchall()}

        assert rows["ai_api_key"][1] is True
        assert rows["ai_api_key"][0] != "sk-1234567890abcdef1234567890"
        assert decrypt_value(rows["ai_api_key"][0]) == "sk-1234567890abcdef1234567890"

        assert rows["retention_days"][1] is False
        assert rows["retention_days"][0] == "14"

        res_get = await client.get("/api/settings")
        assert res_get.status_code == 200
        data = res_get.json()

        assert data["ai_api_key"] == "********"
        assert data["has_ai_api_key"] is True
        assert data["retention_days"] == 14
        assert data["max_retention_days"] == 30
        assert data["ai_provider"] == "openai"

        update2 = {
            "ai_provider": "gemini",
            "ai_api_key": "********",
            "retention_days": 28,
        }
        res_post2 = await client.post("/api/settings", json=update2)
        assert res_post2.status_code == 200

        with open_db(db_file) as conn:
            cursor = conn.cursor()
            # The masked key keeps OpenAI's key as OpenAI's; the switch does not hand it to Gemini
            cursor.execute("SELECT value FROM system_settings WHERE key = 'ai_api_key_openai'")
            assert decrypt_value(cursor.fetchone()[0]) == "sk-1234567890abcdef1234567890"
            cursor.execute("SELECT value FROM system_settings WHERE key = 'ai_api_key'")
            assert cursor.fetchone()[0] == ""

        # By default, MAX_RETENTION_DAYS is 30
        res_valid = await client.post("/api/settings", json={"retention_days": 30})
        assert res_valid.status_code == 200

        res_invalid = await client.post("/api/settings", json={"retention_days": 31})
        assert res_invalid.status_code == 422

        res_invalid_low = await client.post("/api/settings", json={"retention_days": 0})
        assert res_invalid_low.status_code == 422

        res_invalid2 = await client.post("/api/settings", json={"retention_days": 365})
        assert res_invalid2.status_code == 422

    @pytest.mark.asyncio
    async def test_max_retention_days_env_override(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch: pytest.MonkeyPatch
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        monkeypatch.setenv("MAX_RETENTION_DAYS", "90")

        res_get = await client.get("/api/settings")
        assert res_get.status_code == 200
        assert res_get.json()["max_retention_days"] == 90

        # With MAX_RETENTION_DAYS=90, 90 is valid but 91 is invalid
        res_valid = await client.post("/api/settings", json={"retention_days": 90})
        assert res_valid.status_code == 200

        res_invalid = await client.post("/api/settings", json={"retention_days": 91})
        assert res_invalid.status_code == 422

    @pytest.mark.asyncio
    async def test_default_retention_days_is_14(self, client: AsyncClient, auth_cookie: dict):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res_get = await client.get("/api/settings")
        assert res_get.status_code == 200
        assert res_get.json()["retention_days"] == 14
        assert res_get.json()["max_retention_days"] == 30

    @pytest.mark.asyncio
    async def test_max_retention_days_clamps_active_retention_when_lower(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch: pytest.MonkeyPatch
    ):
        """When MAX_RETENTION_DAYS is set below default (e.g. 7), GET /api/settings must clamp retention_days to 7."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        monkeypatch.setenv("MAX_RETENTION_DAYS", "7")

        res_get = await client.get("/api/settings")
        assert res_get.status_code == 200
        data = res_get.json()
        assert data["max_retention_days"] == 7
        assert data["retention_days"] == 7

        # Updating to 7 succeeds, 8 fails
        res_ok = await client.post("/api/settings", json={"retention_days": 7})
        assert res_ok.status_code == 200

        res_fail = await client.post("/api/settings", json={"retention_days": 8})
        assert res_fail.status_code == 422

    @pytest.mark.asyncio
    async def test_max_retention_days_invalid_and_boundary_values(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch: pytest.MonkeyPatch
    ):
        """Invalid strings fall back to default 30; values <= 0 are clamped to 1."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        # Non-integer falls back to 30
        monkeypatch.setenv("MAX_RETENTION_DAYS", "invalid-str")
        res = await client.get("/api/settings")
        assert res.json()["max_retention_days"] == 30

        # Empty string falls back to 30
        monkeypatch.setenv("MAX_RETENTION_DAYS", "")
        res = await client.get("/api/settings")
        assert res.json()["max_retention_days"] == 30

        # Zero is clamped to 1
        monkeypatch.setenv("MAX_RETENTION_DAYS", "0")
        res = await client.get("/api/settings")
        assert res.json()["max_retention_days"] == 1
        assert res.json()["retention_days"] == 1

        # Negative is clamped to 1
        monkeypatch.setenv("MAX_RETENTION_DAYS", "-10")
        res = await client.get("/api/settings")
        assert res.json()["max_retention_days"] == 1
        assert res.json()["retention_days"] == 1

    @pytest.mark.asyncio
    async def test_retention_overridden_flag_and_reboot_fallback(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch: pytest.MonkeyPatch
    ):
        """
        Verify retention_overridden flag is True when MAX_RETENTION_DAYS is set,
        and, once saved at startup, the override value stays after the variable is removed (1.2.x outcome).
        """
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        # Step 1: User previously had 7 days saved in database
        monkeypatch.delenv("MAX_RETENTION_DAYS", raising=False)
        res_set_7 = await client.post("/api/settings", json={"retention_days": 7})
        assert res_set_7.status_code == 200

        # Step 2: Override set to 60 days (slider locked in UI, so no manual POST)
        monkeypatch.setenv("MAX_RETENTION_DAYS", "60")
        res_override = await client.get("/api/settings")
        assert res_override.status_code == 200
        data_override = res_override.json()
        assert data_override["retention_overridden"] is True
        assert data_override["max_retention_days"] == 60
        assert data_override["retention_days"] == 60

        # Startup saves the override value; a read never does
        from app.api.deps import run_db_query
        from app.services.system_settings import persist_retention_override
        assert await run_db_query(persist_retention_override) is True

        # Step 3: Remove MAX_RETENTION_DAYS (simulating container restart without env var)
        monkeypatch.delenv("MAX_RETENTION_DAYS", raising=False)
        res_reboot = await client.get("/api/settings")
        assert res_reboot.status_code == 200
        data_reboot = res_reboot.json()
        assert data_reboot["retention_overridden"] is False
        assert data_reboot["max_retention_days"] == 30
        # The saved value became the override (60), which the default maximum of 30 then caps
        # (without the startup save the old 7 days would come back)
        assert data_reboot["retention_days"] == 30

    @pytest.mark.asyncio
    async def test_ai_enabled_setting_toggle_and_persistence(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        # Fresh install without API key should default ai_enabled to False
        res_initial = await client.get("/api/settings")
        assert res_initial.status_code == 200
        assert res_initial.json()["ai_enabled"] is False

        # Enable AI and configure an API key
        res_enable = await client.post(
            "/api/settings",
            json={
                "ai_enabled": True,
                "ai_provider": "openai",
                "ai_api_key": "sk-test-key-12345",
            },
        )
        assert res_enable.status_code == 200

        res_check = await client.get("/api/settings")
        assert res_check.status_code == 200
        assert res_check.json()["ai_enabled"] is True

        # Disable AI
        res_disable = await client.post(
            "/api/settings",
            json={"ai_enabled": False},
        )
        assert res_disable.status_code == 200

        res_check_disabled = await client.get("/api/settings")
        assert res_check_disabled.status_code == 200
        assert res_check_disabled.json()["ai_enabled"] is False

        # Verify DB value directly
        db_file = tmp_path / "logs.db"
        with open_db(db_file) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM system_settings WHERE key = 'ai_enabled'")
            row = cursor.fetchone()
            assert row is not None
            assert row[0] == "0"

        # Re-enable AI
        res_re_enable = await client.post(
            "/api/settings",
            json={"ai_enabled": True},
        )
        assert res_re_enable.status_code == 200

        res_check_re_enabled = await client.get("/api/settings")
        assert res_check_re_enabled.status_code == 200
        assert res_check_re_enabled.json()["ai_enabled"] is True

        with open_db(db_file) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT value FROM system_settings WHERE key = 'ai_enabled'")
            row = cursor.fetchone()
            assert row is not None
            assert row[0] == "1"



# ===================================================================
# 5. Host Aliases CRUD & Retroactive Updates
# ===================================================================

class TestHostAliases:

    @pytest.mark.asyncio
    async def test_host_alias_crud_workflow(self, client: AsyncClient, auth_cookie: dict):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        create_res = await client.post(
            "/api/aliases",
            json={"alias": "router-primary", "notes": "Main OPNsense router", "ips": ["192.168.1.10", "2001:DB8::1"]},
        )
        assert create_res.status_code == 200
        host = create_res.json()
        assert host["alias"] == "router-primary"
        assert [a["ip"] for a in host["addresses"]] == ["192.168.1.10", "2001:db8::1"]

        list_res = await client.get("/api/aliases")
        assert list_res.status_code == 200
        assert [(h["id"], h["alias"], len(h["addresses"])) for h in list_res.json()] == [(host["id"], "router-primary", 2)]

        # With its id the host is renamed and keeps exactly the addresses sent
        update_res = await client.post(
            "/api/aliases",
            json={"id": host["id"], "alias": "router-gateway", "notes": "Updated note", "ips": ["2001:db8::1"]},
        )
        assert update_res.status_code == 200
        assert update_res.json()["alias"] == "router-gateway"
        assert [a["ip"] for a in update_res.json()["addresses"]] == ["2001:db8::1"]

        del_res = await client.delete(f"/api/aliases/{host['id']}")
        assert del_res.status_code == 200
        assert del_res.json()["status"] == "ok"
        assert (await client.get("/api/aliases")).json() == []

        del_404 = await client.delete(f"/api/aliases/{host['id']}")
        assert del_404.status_code == 404

    @pytest.mark.asyncio
    async def test_saving_a_name_that_exists_adds_the_addresses_to_that_host(self, client: AsyncClient, auth_cookie: dict):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        first = (await client.post("/api/aliases", json={"alias": "NAS", "notes": "Rack 2", "ips": ["10.0.0.5"]})).json()

        res = await client.post("/api/aliases", json={"alias": " nas ", "ips": ["fd00::5"]})

        assert res.status_code == 200
        # The host keeps its spelling and, with no notes sent, its notes
        assert (res.json()["id"], res.json()["alias"], res.json()["notes"]) == (first["id"], "NAS", "Rack 2")
        assert [a["ip"] for a in res.json()["addresses"]] == ["10.0.0.5", "fd00::5"]

    @pytest.mark.asyncio
    async def test_an_address_another_host_names_is_refused(self, client: AsyncClient, auth_cookie: dict):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        await client.post("/api/aliases", json={"alias": "nas", "ips": ["10.0.0.5"]})
        printer = (await client.post("/api/aliases", json={"alias": "printer", "ips": ["10.0.0.9"]})).json()

        res = await client.post("/api/aliases", json={"alias": "office", "ips": ["10.0.0.7", "10.0.0.5"]})
        assert res.status_code == 409
        assert "10.0.0.5 already belongs to the host alias 'nas'" in res.json()["detail"]
        res = await client.post("/api/aliases", json={"id": printer["id"], "alias": "printer", "ips": ["10.0.0.5"]})
        assert res.status_code == 409
        # Renaming a host to another host's name is refused too
        res = await client.post("/api/aliases", json={"id": printer["id"], "alias": "NAS", "ips": ["10.0.0.9"]})
        assert res.status_code == 409
        assert "already called 'nas'" in res.json()["detail"]
        assert sorted((h["alias"], len(h["addresses"])) for h in (await client.get("/api/aliases")).json()) == [
            ("nas", 1), ("printer", 1)
        ]

    @pytest.mark.asyncio
    async def test_the_local_docker_alias_can_share_a_host_with_syslog_addresses(
        self, client: AsyncClient, auth_cookie: dict
    ):
        # As in v5, the machine LogShed runs on can name its container logs and its syslog alike
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        assert (await client.post("/api/aliases", json={"alias": "unraid", "ips": ["docker"]})).status_code == 200
        res = await client.post("/api/aliases", json={"alias": "Unraid", "ips": ["10.0.0.2"]})
        assert res.status_code == 200
        host = res.json()
        assert [a["ip"] for a in host["addresses"]] == ["docker", "10.0.0.2"]
        # Its notes and name can still be edited with both addresses
        res = await client.post(
            "/api/aliases", json={"id": host["id"], "alias": "tower", "notes": "Rack", "ips": ["docker", "10.0.0.2"]}
        )
        assert res.status_code == 200
        assert (res.json()["alias"], res.json()["notes"]) == ("tower", "Rack")
        res = await client.post("/api/aliases", json={"alias": "nas", "ips": ["docker", "10.0.0.3"]})
        assert res.status_code == 409  # 'docker' belongs to tower

    @pytest.mark.asyncio
    async def test_a_host_needs_at_least_one_address_and_a_name(self, client: AsyncClient, auth_cookie: dict):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        assert (await client.post("/api/aliases", json={"alias": "nas", "ips": []})).status_code == 422
        assert (await client.post("/api/aliases", json={"alias": "  ", "ips": ["10.0.0.1"]})).status_code == 422
        too_many = [f"10.0.1.{n}" for n in range(33)]
        assert (await client.post("/api/aliases", json={"alias": "nas", "ips": too_many})).status_code == 422
        # The same address twice is kept once
        res = await client.post("/api/aliases", json={"alias": "nas", "ips": ["10.0.0.1", " 10.0.0.1 "]})
        assert [a["ip"] for a in res.json()["addresses"]] == ["10.0.0.1"]

    @pytest.mark.asyncio
    async def test_host_alias_whitespace_trimming(self, client: AsyncClient, auth_cookie: dict):
        """Host alias creation/update trims leading and trailing whitespace on IP and alias."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        res = await set_alias(client, "  192.168.1.55  ", "  nas-backup  ", notes="Trim test")
        assert res.status_code == 200
        data = res.json()
        assert data["addresses"][0]["ip"] == "192.168.1.55"
        assert data["alias"] == "nas-backup"

        list_res = await client.get("/api/aliases")
        assert list_res.status_code == 200
        aliases = {a["ip"]: a["alias"] for a in flat_aliases(list_res.json())}
        assert "192.168.1.55" in aliases
        assert aliases["192.168.1.55"] == "nas-backup"

        del_res = await delete_alias(client, "192.168.1.55")
        assert del_res.status_code == 200

    @pytest.mark.asyncio
    async def test_host_alias_retroactively_updates_existing_logs(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_file) as conn:
            insert_logs_sql(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, '192.168.1.99', '192.168.1.99', 'kernel', 1, 3, 'Link down on eth0', 'raw log 1')""",
                (now, now),
            )
            insert_logs_sql(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, '192.168.1.99', '192.168.1.99', 'dhcp', 1, 6, 'Assigned 192.168.1.105', 'raw log 2')""",
                (now, now),
            )
            conn.commit()

        res_before = await client.get("/api/logs", params={"source": "192.168.1.99"})
        assert res_before.status_code == 200
        assert res_before.json()["total"] == 2

        create_res = await set_alias(client, "192.168.1.99", "switch-core", notes="Core Managed Switch")
        assert create_res.status_code == 200

        res_alias = await client.get("/api/logs", params={"source": "switch-core"})
        assert res_alias.status_code == 200
        assert res_alias.json()["total"] == 2
        for log in res_alias.json()["logs"]:
            assert log["source_alias"] == "switch-core"
            assert log["source_ip"] == "192.168.1.99"

        update_res = await set_alias(client, "192.168.1.99", "switch-aggregation", notes="Renamed switch")
        assert update_res.status_code == 200

        res_updated = await client.get("/api/logs", params={"source": "switch-aggregation"})
        assert res_updated.status_code == 200
        assert res_updated.json()["total"] == 2
        for log in res_updated.json()["logs"]:
            assert log["source_alias"] == "switch-aggregation"

        del_res = await delete_alias(client, "192.168.1.99")
        assert del_res.status_code == 200

        res_reverted = await client.get("/api/logs", params={"source": "192.168.1.99"})
        assert res_reverted.status_code == 200
        assert res_reverted.json()["total"] == 2
        for log in res_reverted.json()["logs"]:
            assert log["source_alias"] == "192.168.1.99"

    @pytest.mark.asyncio
    async def test_each_address_added_or_removed_has_its_past_logs_renamed(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_file) as conn:
            for ip in ("192.168.1.20", "2001:db8::20", "192.168.1.21"):
                insert_logs_sql(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                       VALUES (?, ?, ?, ?, 'kernel', 1, 6, 'hello', 'hello')""", (now, now, ip, ip))
            conn.commit()

        def names() -> dict:
            return {r["source_ip"]: r["source_alias"] for r in stored_logs(db_file)}

        host = (await client.post("/api/aliases", json={"alias": "nas", "ips": ["192.168.1.20"]})).json()
        res = await client.post("/api/aliases", json={"alias": "NAS", "ips": ["2001:db8::20"]})
        assert res.json()["id"] == host["id"]
        assert names() == {"192.168.1.20": "nas", "2001:db8::20": "nas", "192.168.1.21": "192.168.1.21"}

        # Renamed with one address swapped: the kept one is renamed, the new one named, the removed one reverts
        res = await client.post(
            "/api/aliases", json={"id": host["id"], "alias": "storage", "ips": ["2001:db8::20", "192.168.1.21"]}
        )
        assert res.status_code == 200
        assert names() == {"192.168.1.20": "192.168.1.20", "2001:db8::20": "storage", "192.168.1.21": "storage"}

        assert (await client.delete(f"/api/aliases/{host['id']}")).status_code == 200
        assert names() == {"192.168.1.20": "192.168.1.20", "2001:db8::20": "2001:db8::20", "192.168.1.21": "192.168.1.21"}

    @pytest.mark.asyncio
    async def test_chunked_alias_update_interleaves_with_concurrent_writes(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"
        target_ip = "192.168.10.200"

        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        # Seed 1200 logs (more than 2 batches of 500) for target_ip
        with open_db(db_file) as conn:
            insert_logs_sql_many(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, ?, ?, 'app', 1, 6, ?, 'raw')""",
                [(now, now, target_ip, target_ip, f"log msg {i}") for i in range(1200)],
            )
            conn.commit()

        concurrent_inserted = []
        stop_concurrent = asyncio.Event()

        # Concurrent background writer inserting logs while alias update runs
        async def concurrent_writer():
            writer_idx = 0
            while not stop_concurrent.is_set():
                def _write(conn):
                    c = conn.cursor()
                    insert_logs_sql(c, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                           VALUES (?, ?, '10.99.99.99', 'other-host', 'writer', 1, 6, ?, 'raw')""",
                        (now, now, f"concurrent msg {writer_idx}"),
                    )
                    conn.commit()
                await run_db_query(_write)
                concurrent_inserted.append(writer_idx)
                writer_idx += 1
                await asyncio.sleep(0.002)

        writer_task = asyncio.create_task(concurrent_writer())

        try:
            # Upsert alias: retroactively updates 1200 rows in chunks of 500
            res = await set_alias(client, target_ip, "chunked-switch", notes="Chunked test")
            assert res.status_code == 200
        finally:
            stop_concurrent.set()
            await writer_task

        # Ensure concurrent writer succeeded without lock errors and inserted records
        assert len(concurrent_inserted) > 0

        # Verify all 1200 logs were updated to chunked-switch
        updated_count = len(
            [r for r in stored_logs(db_file) if r["source_ip"] == target_ip and r["source_alias"] == "chunked-switch"]
        )
        assert updated_count == 1200

        # Test delete alias chunked update with concurrent writes
        stop_concurrent.clear()
        concurrent_deleted = []

        async def concurrent_writer_2():
            w_idx = 0
            while not stop_concurrent.is_set():
                def _write(conn):
                    c = conn.cursor()
                    insert_logs_sql(c, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                           VALUES (?, ?, '10.99.99.99', 'other-host', 'writer', 1, 6, ?, 'raw')""",
                        (now, now, f"concurrent delete msg {w_idx}"),
                    )
                    conn.commit()
                await run_db_query(_write)
                concurrent_deleted.append(w_idx)
                w_idx += 1
                await asyncio.sleep(0.002)

        writer_task_2 = asyncio.create_task(concurrent_writer_2())
        try:
            del_res = await delete_alias(client, target_ip)
            assert del_res.status_code == 200
        finally:
            stop_concurrent.set()
            await writer_task_2

        assert len(concurrent_deleted) > 0

        # Verify all 1200 logs reverted to target_ip
        reverted_count = len(
            [r for r in stored_logs(db_file) if r["source_ip"] == target_ip and r["source_alias"] == target_ip]
        )
        assert reverted_count == 1200

    @pytest.mark.asyncio
    async def test_docker_host_alias_crud_retroactive_and_collector_sync(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """End-to-end: Docker alias created via API retroactively updates DB and synchronizes DockerTailer."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()

        # Seed initial Docker logs
        with open_db(db_file) as conn:
            insert_logs_sql(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, 'docker', 'docker', 'caddy', 1, 6, 'Serving HTTP traffic', 'raw 1')""",
                (now, now),
            )
            insert_logs_sql(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, 'docker', 'docker', 'nextcloud', 1, 6, 'User login', 'raw 2')""",
                (now, now),
            )
            conn.commit()

        # Instantiate DockerTailer pointing to this db
        assembler = pipeline_mod.KeyedMultilineAssembler()
        tailer = DockerTailer(assembler, db_path=db_file)
        assert tailer.alias_cache.resolve("docker") == "docker"

        # 1. Verify before alias creation: source=docker finds both
        res_before = await client.get("/api/logs", params={"source": "docker"})
        assert res_before.status_code == 200
        assert res_before.json()["total"] == 2

        # 2. Create alias via API: 'docker' -> 'docker-unraid'
        create_res = await set_alias(client, "docker", "docker-unraid", notes="Unraid Docker Host")
        assert create_res.status_code == 200
        assert create_res.json()["alias"] == "docker-unraid"

        # 3. Verify existing logs in DB were retroactively updated to docker-unraid
        res_alias = await client.get("/api/logs", params={"source": "docker-unraid"})
        assert res_alias.status_code == 200
        assert res_alias.json()["total"] == 2
        for item in res_alias.json()["logs"]:
            assert item["source_alias"] == "docker-unraid"
            assert item["source_ip"] == "docker"

        # 4. Verify DockerTailer's alias cache was immediately reloaded
        assert tailer.alias_cache.resolve("docker") == "docker-unraid"

        # 5. Ingest a new Docker log line: verify it adopts 'docker-unraid'
        captured_entries = []
        async def capture_feed(key, entry):
            captured_entries.append(entry)
        assembler.feed = capture_feed

        cancel_event = asyncio.Event()
        ts = "2026-09-08T08:52:35.000000000Z"
        msg = f"{ts} Live incoming log line\n".encode("utf-8")
        payload = b"\x01\x00\x00\x00" + len(msg).to_bytes(4, "big") + msg

        class MockResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield payload
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockResp()

        await _tail_container_logs(
            MockClient(), "cid_live", "app_live",
            assembler, cancel_event,
            alias_cache=tailer.alias_cache,
            heartbeat_interval=0,
        )

        assert len(captured_entries) == 1
        assert captured_entries[0]["source_ip"] == "docker"
        assert captured_entries[0]["source_alias"] == "docker-unraid"

        # 6. Delete the alias via API
        del_res = await delete_alias(client, "docker")
        assert del_res.status_code == 200

        # Verify logs in DB reverted to 'docker'
        res_reverted = await client.get("/api/logs", params={"source": "docker"})
        assert res_reverted.status_code == 200
        assert res_reverted.json()["total"] == 2
        for item in res_reverted.json()["logs"]:
            assert item["source_alias"] == "docker"

        # Verify DockerTailer's cache reverted to 'docker'
        assert tailer.alias_cache.resolve("docker") == "docker"

        # 7. Test container restart persistence:
        # Create alias again
        await set_alias(client, "docker", "docker-unraid")
        await tailer.stop()

        # Restart LogShed: new DockerTailer instance
        tailer_restarted = DockerTailer(assembler, db_path=db_file)
        assert tailer_restarted.alias_cache.resolve("docker") == "docker-unraid"
        await tailer_restarted.stop()

    @pytest.mark.asyncio
    async def test_host_alias_ip_validation(self, client: AsyncClient, auth_cookie: dict):
        """HostAliasCreate validates IP address format and rejects malformed values with 422."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        # Valid IPv4
        res_ipv4 = await set_alias(client, "192.168.10.50", "valid-ipv4")
        assert res_ipv4.status_code == 200
        assert res_ipv4.json()["addresses"][0]["ip"] == "192.168.10.50"

        # Valid IPv6
        res_ipv6 = await set_alias(client, "2001:db8::1", "valid-ipv6")
        assert res_ipv6.status_code == 200
        assert res_ipv6.json()["addresses"][0]["ip"] == "2001:db8::1"

        # Valid Docker key
        res_docker = await set_alias(client, "docker", "docker-host")
        assert res_docker.status_code == 200
        assert res_docker.json()["addresses"][0]["ip"] == "docker"

        # Invalid formats must return 422
        invalid_ips = ["not-an-ip", "999.999.999.999", "1.2.3.4.5", "http://bad"]
        for bad_ip in invalid_ips:
            res_bad = await set_alias(client, bad_ip, "should-fail")
            assert res_bad.status_code == 422
            assert "is not an IPv4 or IPv6 address" in res_bad.json()["detail"]

    @pytest.mark.asyncio
    async def test_ipv6_alias_is_saved_in_the_form_peers_arrive_in(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """An IPv6 alias typed in capitals or long form matches the compressed lower-case peer address."""
        from app.collectors.syslog import AliasCache

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await set_alias(client, " 2001:DB8:0:0::A ", "router")
        assert res.status_code == 200
        assert res.json()["addresses"][0]["ip"] == "2001:db8::a"

        # Another form of the same address updates that row rather than adding one
        res = await set_alias(client, "2001:0db8::000a", "core-router")
        assert res.json()["addresses"][0]["ip"] == "2001:db8::a"
        rows = [a for a in flat_aliases((await client.get("/api/aliases")).json()) if a["ip"] != "docker"]
        assert [(a["ip"], a["alias"]) for a in rows] == [("2001:db8::a", "core-router")]

        cache = AliasCache(tmp_path / "logs.db")
        assert cache.resolve("2001:db8::a") == "core-router"

        res = await delete_alias(client, "2001:DB8::A")
        assert res.status_code == 200
        assert [a for a in flat_aliases((await client.get("/api/aliases")).json()) if a["ip"] != "docker"] == []

    def test_batch_update_log_aliases_orders_by_id_desc(self, tmp_path: Path, monkeypatch):
        """_batch_update_log_aliases processes the newest logs (highest id) first."""
        from app.api.aliases import _batch_update_log_aliases
        from app.services import log_store
        from app.services.log_query import LogFilter

        db_file = tmp_path / "logs.db"
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()

        def _alias_by_id(conn) -> dict[int, str]:
            _, rows = log_store.search(conn, LogFilter(), fetch=10, count_limit=10)
            return {r["id"]: r["source_alias"] for r in rows}

        with open_db(db_file) as conn:
            insert_logs_sql_many(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, '192.168.1.50', '192.168.1.50', 'app', 1, 6, 'msg', 'raw')""",
                [(now, now)] * 4,
            )
            conn.commit()
            ids = sorted(_alias_by_id(conn))
            assert len(ids) == 4

            seen: list[dict[int, str]] = []

            def mock_sleep(_duration):
                if not seen:
                    seen.append(_alias_by_id(conn))

            monkeypatch.setattr("time.sleep", mock_sleep)
            _batch_update_log_aliases(conn, "192.168.1.50", "target-alias", batch_size=2)

            # After the first batch of 2 rows, the two newest are updated and the two oldest are not yet
            assert [seen[0][i] for i in ids] == ["192.168.1.50", "192.168.1.50", "target-alias", "target-alias"]
            # All 4 rows should now be updated
            assert set(_alias_by_id(conn).values()) == {"target-alias"}

    @pytest.mark.asyncio
    async def test_background_alias_update_logs_cleanly_on_db_error(self, client: AsyncClient, auth_cookie: dict, caplog):
        from unittest.mock import patch
        import logging
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        with patch("app.api.aliases._batch_update_log_aliases", side_effect=Exception("Simulated SQLite lock error")):
            with caplog.at_level(logging.ERROR):
                create_res = await set_alias(client, "192.168.1.100", "failing-alias", notes="Test fail")
                assert create_res.status_code == 200
                assert "Background retroactive alias update failed for failing-alias: Simulated SQLite lock error" in caplog.text

    @pytest.mark.asyncio
    async def test_background_alias_delete_logs_cleanly_on_db_error(self, client: AsyncClient, auth_cookie: dict, caplog):
        from unittest.mock import patch
        import logging
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        create_res = await set_alias(client, "192.168.1.101", "delete-fail-alias")
        assert create_res.status_code == 200

        with patch("app.api.aliases._batch_update_log_aliases", side_effect=Exception("Simulated disk I/O failure")):
            with caplog.at_level(logging.ERROR):
                del_res = await delete_alias(client, "192.168.1.101")
                assert del_res.status_code == 200
                assert "Background retroactive alias reversion failed for delete-fail-alias: Simulated disk I/O failure" in caplog.text


# ===================================================================
# 6. Database Compaction (Vacuum)
# ===================================================================

class TestDatabaseVacuum:
    """Tests for on-demand database vacuum compaction (v1 API) and headroom protection."""

    @pytest.fixture(autouse=True)
    def _reset_op_guard(self):
        from app.services.operation_guard import reset_operation_state
        reset_operation_state()
        yield
        reset_operation_state()

    async def _write_token_headers(self, client: AsyncClient, auth_cookie: dict) -> dict[str, str]:
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.post("/api/tokens", json={"name": "Vacuum", "scopes": ["system:write"]})
        assert res.status_code == 200
        return {"Authorization": f"Bearer {res.json()['raw_token']}"}

    @pytest.mark.asyncio
    async def test_web_ui_vacuum_route_is_removed(self, client: AsyncClient, auth_cookie: dict):
        """The web UI /api/system/vacuum route is removed; only /api/v1/system/vacuum remains."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.post("/api/system/vacuum")
        assert res.status_code in (404, 405)

    @pytest.mark.asyncio
    async def test_vacuum_v1_requires_authentication(self, client: AsyncClient):
        """Unauthenticated requests to /api/v1/system/vacuum are rejected with 401."""
        res = await client.post("/api/v1/system/vacuum")
        assert res.status_code == 401

    @pytest.mark.asyncio
    async def test_vacuum_insufficient_disk_space_guard(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch
    ):
        """Vacuum fails with 400 when free disk headroom is below database size plus safe margin."""
        headers = await self._write_token_headers(client, auth_cookie)

        # Mock shutil.disk_usage to return a small amount of free bytes (e.g. 10 MB)
        from collections import namedtuple
        Usage = namedtuple("Usage", ["total", "used", "free"])
        monkeypatch.setattr(
            "shutil.disk_usage",
            lambda path: Usage(total=10**10, used=10**10 - 10 * 1024 * 1024, free=10 * 1024 * 1024),
        )

        res = await client.post("/api/v1/system/vacuum", headers=headers)
        assert res.status_code == 400
        detail = res.json()["detail"]
        assert "Insufficient temporary disk headroom" in detail

    @pytest.mark.asyncio
    async def test_vacuum_endpoint_success_and_metrics_update(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Vacuum successfully repacks the database file and records fresh storage metrics."""
        headers = await self._write_token_headers(client, auth_cookie)
        db_file = tmp_path / "logs.db"

        # Seed 1000 logs (in day files)
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        entries = [
            {
                "timestamp": now,
                "received_at": now,
                "source_ip": "192.168.1.100",
                "source_alias": "test-host",
                "app_name": "app",
                "facility": 1,
                "severity": 6,
                "message": f"Log entry {i} padding " + ("x" * 500),
                "raw": f"raw {i}",
            }
            for i in range(1000)
        ]
        _seed_logs(db_file, entries)

        res = await client.post("/api/v1/system/vacuum", headers=headers)
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "ok"
        assert data["previous_size_bytes"] > 0
        assert data["new_size_bytes"] > 0
        assert data["reclaimed_bytes"] >= 0
        assert "metrics" in data
        metrics = data["metrics"]
        assert metrics["db_size_bytes"] > data["new_size_bytes"]  # logs.db plus the day files
        assert metrics["total_logs_count"] == 1000

    @pytest.mark.asyncio
    async def test_vacuum_shrinks_file_while_another_connection_is_open(self, tmp_path: Path):
        """
        One vacuum shrinks logs.db after a big table (far larger than the empty schema) is dropped, even while another connection
        stays open. In WAL mode the vacuumed pages sit in the WAL until a checkpoint, and an
        almost empty result is too small to trigger one automatically.
        """
        db_file = tmp_path / "logs.db"
        run_migrations(db_file)
        with open_db(db_file) as conn:
            conn.execute("CREATE TABLE padding (x TEXT)")
            conn.executemany("INSERT INTO padding VALUES (?)", [("x" * 500,)] * 10000)
            conn.commit()
            conn.execute("DROP TABLE padding")
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        full_size = db_file.stat().st_size

        other = sqlite3.connect(str(db_file))
        try:
            other.execute("SELECT COUNT(*) FROM system_settings").fetchone()
            result = await execute_vacuum(db_file, queue_consumer=None, fts_worker=None)
        finally:
            other.close()

        assert db_file.stat().st_size < full_size / 10
        assert result["new_size_bytes"] < full_size / 10
        assert result["reclaimed_bytes"] > full_size * 0.9

    @pytest.mark.asyncio
    async def test_vacuum_pauses_and_resumes_queue_consumer(self, tmp_path: Path):
        """Vacuum pauses QueueConsumer writes while buffering incoming logs in memory."""
        db_file = tmp_path / "logs.db"
        consumer = QueueConsumer(db_file)
        assert not consumer.is_paused

        # Run consumer in background task
        task = asyncio.create_task(consumer.run())
        try:
            # Pause writes
            await consumer.pause_writes()
            assert consumer.is_paused

            # Put logs into queue while paused
            queue = pipeline_mod.get_queue()
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            test_entry = {
                "timestamp": now,
                "received_at": now,
                "source_ip": "10.0.0.1",
                "source_alias": "buffered-host",
                "app_name": "test-app",
                "facility": 1,
                "severity": 6,
                "message": "Buffered message during vacuum",
                "raw": "Buffered message during vacuum",
            }
            queue.put_nowait(test_entry)

            # Check that log was NOT inserted into db while paused
            await stays_true(lambda: not any(r["app_name"] == "test-app" for r in stored_logs(db_file)), 0.1)
            assert queue.qsize() == 1

            # Resume writes
            consumer.resume_writes()
            assert not consumer.is_paused

            # Wait for consumer to drain buffered log to database
            for _ in range(20):
                await asyncio.sleep(0.05)
                count = sum(1 for r in stored_logs(db_file) if r["app_name"] == "test-app")
                if count == 1:
                    break

            count = sum(1 for r in stored_logs(db_file) if r["app_name"] == "test-app")
            assert count == 1
        finally:
            await consumer.stop()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    @pytest.mark.asyncio
    async def test_vacuum_conflict_when_already_running(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch
    ):
        """Concurrent vacuum requests return 409 Conflict."""
        headers = await self._write_token_headers(client, auth_cookie)

        async def _delayed_vacuum(*args, **kwargs):
            await asyncio.sleep(0.3)
            return {
                "status": "ok",
                "previous_size_bytes": 1000,
                "new_size_bytes": 800,
                "reclaimed_bytes": 200,
                "metrics": {
                    "recorded_at": "2026-09-28T00:00:00Z",
                    "db_size_bytes": 800,
                    "disk_free_bytes": 1000000000,
                    "disk_total_bytes": 2000000000,
                    "total_logs_count": 0,
                },
            }

        monkeypatch.setattr("app.api.system.execute_vacuum", _delayed_vacuum)

        res1, res2 = await asyncio.gather(
            client.post("/api/v1/system/vacuum", headers=headers),
            client.post("/api/v1/system/vacuum", headers=headers),
        )

        statuses = {res1.status_code, res2.status_code}
        assert 200 in statuses
        assert 409 in statuses

    def test_check_vacuum_headroom_helper(self, tmp_path: Path, monkeypatch):
        """check_vacuum_headroom verifies disk headroom against safe margin."""
        from collections import namedtuple
        db_file = tmp_path / "logs.db"
        Usage = namedtuple("Usage", ["total", "used", "free"])

        # Sufficient headroom
        monkeypatch.setattr(
            "shutil.disk_usage",
            lambda p: Usage(total=10**10, used=10**9, free=9 * 10**9),
        )
        db_size, free, required = check_vacuum_headroom(db_file, safe_margin_bytes=100 * 1024 * 1024)
        assert free >= required

        # Insufficient headroom
        monkeypatch.setattr(
            "shutil.disk_usage",
            lambda p: Usage(total=10**10, used=10**10 - 1000, free=1000),
        )
        with pytest.raises(InsufficientDiskSpaceError) as exc_info:
            check_vacuum_headroom(db_file, safe_margin_bytes=100 * 1024 * 1024)
        assert "Insufficient temporary disk headroom" in str(exc_info.value)

    @staticmethod
    def _disks(monkeypatch, free_by_dir: dict, device_by_dir: dict):
        """Give each folder a free-space figure and a filesystem id."""
        from collections import namedtuple
        Usage = namedtuple("Usage", ["total", "used", "free"])
        monkeypatch.setattr(
            "shutil.disk_usage", lambda p: Usage(total=10**12, used=0, free=free_by_dir[str(p)])
        )
        monkeypatch.setattr("app.services.retention._filesystem_id", lambda p: device_by_dir[str(p)])

    def test_compact_needs_twice_the_database_size_when_the_temporary_folder_shares_its_disk(
        self, tmp_path: Path, monkeypatch
    ):
        """VACUUM writes a temporary copy and then the whole database again into the WAL."""
        db_file = tmp_path / "logs.db"
        db_file.write_bytes(b"x" * 1000)
        temp_dir = tmp_path / ".tmp"
        temp_dir.mkdir()
        monkeypatch.setenv("SQLITE_TMPDIR", str(temp_dir))
        devices = {str(tmp_path): 1, str(temp_dir): 1}

        self._disks(monkeypatch, {str(tmp_path): 1500, str(temp_dir): 1500}, devices)
        with pytest.raises(InsufficientDiskSpaceError) as exc_info:
            check_vacuum_headroom(db_file, safe_margin_bytes=0)
        assert "Insufficient temporary disk headroom" in str(exc_info.value)
        assert "2000 bytes" in str(exc_info.value)

        self._disks(monkeypatch, {str(tmp_path): 2000, str(temp_dir): 2000}, devices)
        db_size, free, required = check_vacuum_headroom(db_file, safe_margin_bytes=0)
        assert (db_size, free, required) == (1000, 2000, 2000)

    def test_compact_checks_the_temporary_folder_on_its_own_disk(self, tmp_path: Path, monkeypatch):
        db_file = tmp_path / "logs.db"
        db_file.write_bytes(b"x" * 1000)
        temp_dir = tmp_path / "scratch"
        temp_dir.mkdir()
        monkeypatch.setenv("SQLITE_TMPDIR", str(temp_dir))
        devices = {str(tmp_path): 1, str(temp_dir): 2}

        self._disks(monkeypatch, {str(tmp_path): 1000, str(temp_dir): 1000}, devices)
        check_vacuum_headroom(db_file, safe_margin_bytes=0)

        self._disks(monkeypatch, {str(tmp_path): 10**9, str(temp_dir): 999}, devices)
        with pytest.raises(InsufficientDiskSpaceError) as exc_info:
            check_vacuum_headroom(db_file, safe_margin_bytes=0)
        assert str(temp_dir) in str(exc_info.value)

    def test_sqlite_temp_dir_follows_sqlite_tmpdir_then_tmpdir(self, tmp_path: Path, monkeypatch):
        from app.services.retention import sqlite_temp_dir

        first = tmp_path / "first"
        second = tmp_path / "second"
        second.mkdir()
        monkeypatch.setenv("SQLITE_TMPDIR", str(first))
        monkeypatch.setenv("TMPDIR", str(second))
        # SQLite skips a folder that does not exist, as this check does
        assert sqlite_temp_dir() == second
        first.mkdir()
        assert sqlite_temp_dir() == first


class TestSuperviseWorkerBackoff:
    """The restart backoff starts again from 1 s after a worker ran for a while before failing."""

    @pytest.mark.asyncio
    async def test_backoff_resets_after_a_long_successful_run(self, monkeypatch):
        import app.main as main_mod

        clock = [1000.0]
        monkeypatch.setattr(main_mod, "_monotonic", lambda: clock[0], raising=False)

        delays: list[float] = []
        real_sleep = asyncio.sleep

        async def recording_sleep(delay, *args, **kwargs):
            delays.append(delay)
            return await real_sleep(0)

        monkeypatch.setattr(main_mod.asyncio, "sleep", recording_sleep)

        calls = 0

        async def flaky_worker():
            nonlocal calls
            calls += 1
            if calls == 5:
                clock[0] += 120.0  # this run stays up for two minutes before failing
            if calls <= 6:
                raise RuntimeError(f"crash {calls}")

        await asyncio.wait_for(_supervise_worker(flaky_worker, "FlakyWorker"), timeout=5.0)

        assert calls == 7
        assert delays == [1.0, 2.0, 4.0, 8.0, 1.0, 2.0]

    @pytest.mark.asyncio
    async def test_backoff_keeps_growing_for_quick_failures(self, monkeypatch):
        import app.main as main_mod

        clock = [1000.0]
        monkeypatch.setattr(main_mod, "_monotonic", lambda: clock[0], raising=False)

        delays: list[float] = []
        real_sleep = asyncio.sleep

        async def recording_sleep(delay, *args, **kwargs):
            delays.append(delay)
            return await real_sleep(0)

        monkeypatch.setattr(main_mod.asyncio, "sleep", recording_sleep)

        calls = 0

        async def failing_worker():
            nonlocal calls
            calls += 1
            clock[0] += 5.0
            if calls <= 8:
                raise RuntimeError("quick crash")

        await asyncio.wait_for(_supervise_worker(failing_worker, "QuickWorker"), timeout=5.0)

        assert delays == [1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]


class TestRetentionOverridePersistence:
    """MAX_RETENTION_DAYS is saved at startup, never by a read (1.2.x outcome without the GET write)."""

    @staticmethod
    def _stored(db_file: Path):
        with open_db(db_file) as conn:
            row = conn.execute(
                "SELECT value, updated_at FROM system_settings WHERE key = 'retention_days'"
            ).fetchone()
        return (row[0], row[1]) if row else None

    @staticmethod
    def _store(db_file: Path, days: int):
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT INTO system_settings (key, value, is_encrypted, updated_at) "
                "VALUES ('retention_days', ?, 0, '2026-01-01T00:00:00+00:00') "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (str(days),),
            )
            conn.commit()

    @pytest.mark.asyncio
    async def test_startup_stores_the_override_value(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from app.main import lifespan

        db_file = tmp_path / "logs.db"
        self._store(db_file, 7)
        monkeypatch.setenv("MAX_RETENTION_DAYS", "30")

        async with lifespan(create_app.uncached()):
            pass

        assert self._stored(db_file)[0] == "30"

    @pytest.mark.asyncio
    async def test_get_reports_override_without_writing(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"
        self._store(db_file, 7)
        monkeypatch.setenv("MAX_RETENTION_DAYS", "30")

        res = await client.get("/api/settings")
        assert res.status_code == 200
        assert res.json()["retention_days"] == 30
        assert self._stored(db_file) == ("7", "2026-01-01T00:00:00+00:00")

    @pytest.mark.asyncio
    async def test_value_stays_after_variable_is_removed_and_restarted(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from app.main import lifespan

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"
        self._store(db_file, 7)

        monkeypatch.setenv("MAX_RETENTION_DAYS", "30")
        async with lifespan(create_app.uncached()):
            pass

        monkeypatch.delenv("MAX_RETENTION_DAYS")
        async with lifespan(create_app.uncached()):
            pass

        res = await client.get("/api/settings")
        assert res.json()["retention_overridden"] is False
        assert res.json()["retention_days"] == 30

    @pytest.mark.asyncio
    async def test_persist_function_writes_only_when_needed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from app.api.deps import run_db_query
        from app.services.system_settings import persist_retention_override

        db_file = tmp_path / "logs.db"
        self._store(db_file, 7)

        # Variable not set: nothing is written
        monkeypatch.delenv("MAX_RETENTION_DAYS", raising=False)
        assert await run_db_query(persist_retention_override) is False
        assert self._stored(db_file) == ("7", "2026-01-01T00:00:00+00:00")

        # Variable set and different: stored
        monkeypatch.setenv("MAX_RETENTION_DAYS", "30")
        assert await run_db_query(persist_retention_override) is True
        value, updated_at = self._stored(db_file)
        assert value == "30"
        assert updated_at != "2026-01-01T00:00:00+00:00"

        # Already equal: not written again
        self._store(db_file, 30)
        assert await run_db_query(persist_retention_override) is False
        assert self._stored(db_file) == ("30", "2026-01-01T00:00:00+00:00")

    @pytest.mark.asyncio
    async def test_persist_function_inserts_when_nothing_is_stored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        from app.api.deps import run_db_query
        from app.services.system_settings import persist_retention_override

        monkeypatch.setenv("MAX_RETENTION_DAYS", "21")
        assert await run_db_query(persist_retention_override) is True
        assert self._stored(tmp_path / "logs.db")[0] == "21"


class TestHealthUdpReceiveErrors:
    """The authenticated health response reports kernel UDP receive drops since start."""

    @pytest.mark.asyncio
    async def test_health_reports_change_since_baseline(self, client: AsyncClient, auth_cookie: dict, monkeypatch):
        import app.collectors.syslog as syslog_mod

        monkeypatch.setattr(syslog_mod, "_udp_receive_errors_baseline", 1000)
        monkeypatch.setattr(syslog_mod, "read_udp_receive_buffer_errors", lambda path=None: 1375)

        res = await client.get("/api/health")
        assert res.json() == {"status": "ok"}

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        data = (await client.get("/api/health")).json()
        assert data["udp_receive_errors"] == 375
        assert isinstance(data["dropped_logs"], int)

    @pytest.mark.asyncio
    async def test_health_reports_null_when_unknown(self, client: AsyncClient, auth_cookie: dict, monkeypatch):
        import app.collectors.syslog as syslog_mod

        monkeypatch.setattr(syslog_mod, "_udp_receive_errors_baseline", 1000)
        monkeypatch.setattr(syslog_mod, "read_udp_receive_buffer_errors", lambda path=None: None)

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        data = (await client.get("/api/health")).json()
        assert "udp_receive_errors" in data
        assert data["udp_receive_errors"] is None


class TestHealthLoopLag:
    """The authenticated health response reports event loop lag over the last 60 s."""

    @pytest.mark.asyncio
    async def test_health_reports_loop_lag_to_signed_in_callers_only(self, client: AsyncClient, auth_cookie: dict):
        import time

        from app.core.loop_lag import get_loop_lag_monitor

        monitor = get_loop_lag_monitor()
        monitor.reset()
        try:
            now = time.monotonic()
            monitor.record(0.012, now=now)
            monitor.record(0.4, now=now)
            monitor.record(0.003, now=now)

            assert (await client.get("/api/health")).json() == {"status": "ok"}

            client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
            data = (await client.get("/api/health")).json()
            assert data["loop_lag_ms"] == 3.0
            assert data["loop_lag_p95_ms"] == 400.0
            assert data["loop_lag_max_ms"] == 400.0
        finally:
            monitor.reset()

    @pytest.mark.asyncio
    async def test_health_reports_null_before_the_first_sample(self, client: AsyncClient, auth_cookie: dict):
        from app.core.loop_lag import get_loop_lag_monitor

        get_loop_lag_monitor().reset()
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        data = (await client.get("/api/health")).json()
        for key in ("loop_lag_ms", "loop_lag_p95_ms", "loop_lag_max_ms"):
            assert key in data
            assert data[key] is None

