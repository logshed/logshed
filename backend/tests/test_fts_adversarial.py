"""
Adversarial stress harness for Milestone 2:
- FTS catch-up latency verification under load (must be <= 1000ms)
- Crash resilience and worker recovery across restarts with partial batches
- Unindexed deletion safety (confirm NO database disk image is malformed)
- Mixed boundary deletions and updates across indexed and unindexed boundaries
- FTS indexer wake-up on search and retention coordination under stress
"""

import asyncio
import datetime
from pathlib import Path
import sqlite3
import time
import pytest

from app.core import pipeline as pipeline_mod
from app.core.migrations import get_connection, run_migrations
from app.core.pipeline import QueueConsumer, get_queue
from app.core.sse import sse_manager
from app.services.fts_indexer import FTSIndexWorker, index_pending_logs
from app.services.retention import execute_prune
from tests.db_helpers import count_logs, fts_matches, open_db, store_logs
from tests.wait_helpers import wait_until


def _store(db_path: Path, messages: list[str], ts: str = "2026-09-01T12:00:00+00:00") -> None:
    """Store one log per message in the day files, as ingest does."""
    store_logs(db_path, *({
        "timestamp": ts, "source_ip": "10.0.0.1", "source_alias": "h1", "app_name": "app",
        "facility": 1, "severity": 6, "message": m, "raw": m,
    } for m in messages))


def _make_entry(i: int, message: str = "adversarial log", timestamp: str | None = None) -> dict:
    ts = timestamp or f"2026-09-01T12:{i // 3600:02d}:{(i % 3600) // 60:02d}:{i % 60:02d}+00:00"
    return {
        "timestamp": ts,
        "received_at": ts,
        "source_ip": "192.168.1.100",
        "source_alias": "adversarial-host",
        "app_name": "stress-app",
        "facility": 1,
        "severity": 6,
        "message": f"{message} payload {i}",
        "raw": f"<14> {ts} adversarial-host stress-app: {message} payload {i}",
    }


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Create a freshly migrated v2 database."""
    p = tmp_path / "adversarial_logs.db"
    run_migrations(p)
    return p


@pytest.fixture(autouse=True)
def reset_pipeline():
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    sse_manager.reset()
    yield
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    sse_manager.reset()


# ===================================================================
# 1. Catch-Up Latency & Throughput Stress Tests
# ===================================================================

class TestAdversarialFTSLatency:

    @pytest.mark.asyncio
    async def test_latency_500_logs_burst_under_1000ms(self, db_path: Path):
        """Verify 500 logs burst catch-up latency is strictly <= 1000ms with notification."""
        worker = FTSIndexWorker(db_path, batch_size=1000, poll_interval=0.5)
        consumer = QueueConsumer(db_path, debounce_seconds=0.02, fts_indexer=worker)

        worker_task = asyncio.create_task(worker.run())
        consumer_task = asyncio.create_task(consumer.run())

        q = get_queue()
        unique_token = f"burst500_{int(time.time() * 1000)}"
        total_logs = 500

        start_time = time.monotonic()
        for i in range(total_logs):
            q.put_nowait(_make_entry(i, message=f"burst testing token {unique_token}"))

        # Poll database until all 500 logs appear in logs_fts
        indexed_count = 0
        deadline = start_time + 3.0
        while time.monotonic() < deadline:
            matched = fts_matches(db_path, unique_token)
            if matched == total_logs:
                indexed_count = matched
                break
            await asyncio.sleep(0.02)

        elapsed = time.monotonic() - start_time

        await consumer.stop()
        await consumer_task
        await worker.stop()
        worker_task.cancel()
        try:
            await worker_task
        except (asyncio.CancelledError, Exception):
            pass

        assert indexed_count == total_logs
        assert elapsed <= 1.0, f"Catch-up latency was {elapsed:.3f}s, expected <= 1.0s"

    @pytest.mark.asyncio
    async def test_polling_fallback_latency_under_1000ms(self, db_path: Path):
        """Worker with default 0.5s poll_interval catches up within 1000ms with NO notification."""
        worker = FTSIndexWorker(db_path, batch_size=500, poll_interval=0.5)
        worker_task = asyncio.create_task(worker.run())

        unique_token = f"pollfallback_{int(time.time() * 1000)}"
        total_logs = 100

        start_time = time.monotonic()
        _store(db_path, [f"polling log {unique_token} item {i}" for i in range(total_logs)])

        # Wait for worker polling pass
        indexed_count = 0
        deadline = start_time + 2.0
        while time.monotonic() < deadline:
            matched = fts_matches(db_path, unique_token)
            if matched == total_logs:
                indexed_count = matched
                break
            await asyncio.sleep(0.02)

        elapsed = time.monotonic() - start_time

        await worker.stop()
        worker_task.cancel()
        try:
            await worker_task
        except (asyncio.CancelledError, Exception):
            pass

        assert indexed_count == total_logs
        assert elapsed <= 1.0, f"Polling fallback latency was {elapsed:.3f}s, expected <= 1.0s"

    @pytest.mark.asyncio
    async def test_high_volume_multi_batch_indexing(self, db_path: Path):
        """Ingest 2,500 logs across multiple batches; verify worker drains completely without backpressure stall."""
        worker = FTSIndexWorker(db_path, batch_size=500, poll_interval=0.2)
        consumer = QueueConsumer(db_path, debounce_seconds=0.02, fts_indexer=worker)

        worker_task = asyncio.create_task(worker.run())
        consumer_task = asyncio.create_task(consumer.run())

        q = get_queue()
        unique_token = f"multibatch_{int(time.time() * 1000)}"
        total_logs = 2500

        for i in range(total_logs):
            q.put_nowait(_make_entry(i, message=f"multibatch token {unique_token}"))

        # Poll database until all 2500 logs appear in logs_fts
        start_time = time.monotonic()
        deadline = start_time + 10.0
        indexed_count = 0
        while time.monotonic() < deadline:
            matched = fts_matches(db_path, unique_token)
            if matched == total_logs:
                indexed_count = matched
                break
            await asyncio.sleep(0.05)

        await consumer.stop()
        await consumer_task
        await worker.stop()
        worker_task.cancel()
        try:
            await worker_task
        except (asyncio.CancelledError, Exception):
            pass

        assert indexed_count == total_logs

        # Verify state integrity: every day file is indexed up to its last row
        for day_file in db_path.parent.glob("logs-*-UTC.db"):
            with open_db(day_file, connect=sqlite3.connect) as conn:
                last_id = conn.execute("SELECT last_indexed_id FROM fts_index_state WHERE id = 1").fetchone()[0]
                assert last_id == conn.execute("SELECT MAX(id) FROM logs").fetchone()[0]
        assert count_logs(db_path) == total_logs


# ===================================================================
# 2. Crash Resilience & Worker Recovery Tests
# ===================================================================

class TestAdversarialCrashRecovery:

    @pytest.mark.asyncio
    async def test_abrupt_worker_cancellation_mid_backlog_resumes_cleanly(self, db_path: Path):
        """Simulate worker process crash mid-indexing: restart worker and verify zero duplicate or missing FTS rows."""
        total_logs = 1500
        _store(db_path, [f"crash test item {i}" for i in range(1, total_logs + 1)])

        # Step 1: Start Worker 1 with small batch_size=300 and deterministic sync on first chunk
        worker1 = FTSIndexWorker(db_path, batch_size=300, poll_interval=0.01)
        first_chunk_indexed = asyncio.Event()
        original_chunk_fn = worker1._index_pending_chunk
        test_loop = asyncio.get_running_loop()

        def intercepted_chunk(bs):
            res = original_chunk_fn(bs)
            test_loop.call_soon_threadsafe(first_chunk_indexed.set)
            return res

        worker1._index_pending_chunk = intercepted_chunk
        worker1_task = asyncio.create_task(worker1.run())

        # Wait for worker1 to index exactly 1 chunk (300 rows)
        await asyncio.wait_for(first_chunk_indexed.wait(), timeout=3.0)

        # Abruptly cancel worker1 task without calling worker1.stop() (simulates ungraceful crash)
        worker1_task.cancel()
        try:
            await worker1_task
        except (asyncio.CancelledError, Exception):
            pass
        # Its connection is left open by the crash; close it so the test leaks nothing
        worker1.close()

        # Inspect intermediate state: partly indexed
        inter_fts_count = fts_matches(db_path, "crash")
        assert 0 < inter_fts_count < total_logs, f"Expected partial indexing, but {inter_fts_count} are indexed"

        # Step 2: Start Worker 2 (new worker instance after simulated crash)
        worker2 = FTSIndexWorker(db_path, batch_size=400, poll_interval=0.01)
        worker2_task = asyncio.create_task(worker2.run())

        # Wait for worker2 to finish remaining logs
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and fts_matches(db_path, "crash") < total_logs:
            await asyncio.sleep(0.02)

        await worker2.stop()
        worker2_task.cancel()
        try:
            await worker2_task
        except (asyncio.CancelledError, Exception):
            pass

        # No missing or duplicate index rows
        assert fts_matches(db_path, "crash") == total_logs

    def test_repeated_index_pending_logs_is_idempotent(self, db_path: Path):
        """Calling index_pending_logs multiple times when up-to-date returns 0 and does not duplicate records."""
        _store(db_path, [f"idempotent message {i}" for i in range(1, 51)])

        first_run = index_pending_logs(db_path, batch_size=20)
        assert first_run == 50

        # Run 3 more times immediately
        for _ in range(3):
            subsequent_run = index_pending_logs(db_path, batch_size=20)
            assert subsequent_run == 0

        assert fts_matches(db_path, "idempotent") == 50


# ===================================================================
# 5. Search Wake-up, Special Tokens & Concurrency Stress
# ===================================================================

class TestAdversarialSearchWakeupAndConcurrency:

    @pytest.mark.asyncio
    async def test_search_query_wakes_indexer(self, db_path: Path, monkeypatch):
        """HTTP GET /api/logs?query= signals the running FTSIndexWorker via notify_new_logs (from the shared query path) without opening competing transactions."""
        from unittest.mock import MagicMock
        from httpx import ASGITransport, AsyncClient
        from app.main import app
        from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key
        from app.services.fts_indexer import set_fts_worker

        # Configure app to use the test database and secret key
        key_file = db_path.parent / ".secret_key"
        get_or_create_master_key(key_file)
        monkeypatch.setenv("DATA_DIR", str(db_path.parent))
        monkeypatch.setenv("DB_PATH", str(db_path))
        monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))

        unique_search_term = f"middlewaretest_{int(time.time() * 1000)}"

        # 1. Verify signaling with mock worker
        mock_worker = MagicMock()
        set_fts_worker(mock_worker)
        try:
            token = create_session_token(user_id=1)
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport,
                base_url="http://test",
                cookies={SESSION_COOKIE_NAME: token},
                headers={"X-Requested-With": "XMLHttpRequest"},
            ) as client:
                # Query without search query should not notify
                resp = await client.get("/api/logs")
                assert resp.status_code == 200
                assert not mock_worker.notify_new_logs.called

                # Query with search query should notify background worker
                resp = await client.get(f"/api/logs?query={unique_search_term}")
                assert resp.status_code == 200
                assert mock_worker.notify_new_logs.called
        finally:
            set_fts_worker(None)

        # 2. Verify with live worker: notification wakes worker to index pending logs
        worker = FTSIndexWorker(db_path, batch_size=1000, poll_interval=10.0)
        worker_task = asyncio.create_task(worker.run())
        try:
            # Store a log without indexing it
            _store(db_path, [f"user login event {unique_search_term} successful"])
            assert fts_matches(db_path, unique_search_term) == 0

            token = create_session_token(user_id=1)
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport,
                base_url="http://test",
                cookies={SESSION_COOKIE_NAME: token},
                headers={"X-Requested-With": "XMLHttpRequest"},
            ) as client:
                resp = await client.get(f"/api/logs?query={unique_search_term}")
                assert resp.status_code == 200

            # Worker was signaled by the search; wait for background indexing to complete
            await wait_until(lambda: fts_matches(db_path, unique_search_term) == 1)
        finally:
            await worker.stop()
            worker_task.cancel()
            try:
                await worker_task
            except (asyncio.CancelledError, Exception):
                pass
            set_fts_worker(None)

    def test_special_syntax_tokens_and_unicode_indexing(self, db_path: Path):
        """FTS indexing handles unicode, emojis, unbalanced quotes, and FTS syntax characters safely."""
        complex_payloads = [
            "normal message",
            'quotes: "unbalanced double quote',
            "single: 'unbalanced single quote",
            "boolean operators: AND OR NOT NEAR inside payload",
            "parentheses: (open and ((nested) unclosed",
            "wildcards: * * * and stars **",
            "unicode emojis: 🚀🔥💥⚡️ log alert from container",
            "CJK characters: 系统异常 警告 数据库连接失败",
            "sql injection payload: '; DROP TABLE logs; --",
            "null-byte representation: \\x00 and null \0 byte test",
        ]

        _store(db_path, complex_payloads)

        # Run indexer
        indexed = index_pending_logs(db_path)
        assert indexed == len(complex_payloads)

        assert fts_matches(db_path, "normal") == 1
        assert fts_matches(db_path, "payload") == 2  # the operators line and the injection line

    @pytest.mark.asyncio
    async def test_concurrent_ingestion_indexing_and_pruning_under_load(self, db_path: Path):
        """Stress test: concurrent queue ingestion, background FTS indexing, and retention pruning do not lock or crash."""
        worker = FTSIndexWorker(db_path, batch_size=100, poll_interval=0.05)
        consumer = QueueConsumer(db_path, debounce_seconds=0.02, fts_indexer=worker)

        worker_task = asyncio.create_task(worker.run())
        consumer_task = asyncio.create_task(consumer.run())

        q = get_queue()
        now_ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        old_ts = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30)).isoformat()

        # Producer task 1: Ingest 300 modern logs
        async def produce_modern():
            for i in range(300):
                q.put_nowait(_make_entry(i, message="concurrent modern log", timestamp=now_ts))
                if i % 50 == 0:
                    await asyncio.sleep(0.01)

        # Producer task 2: Ingest 200 old logs
        async def produce_old():
            for i in range(300, 500):
                q.put_nowait(_make_entry(i, message="concurrent old log", timestamp=old_ts))
                if i % 50 == 0:
                    await asyncio.sleep(0.01)

        # Prune task: Execute retention prune midway during ingestion
        async def run_prune():
            await asyncio.sleep(0.05)
            await asyncio.to_thread(execute_prune, db_path, retention_days=14)

        await asyncio.gather(produce_modern(), produce_old(), run_prune())

        # Wait for all logs to be processed
        await consumer.stop()
        await consumer_task
        await worker.stop()
        worker_task.cancel()
        try:
            await worker_task
        except (asyncio.CancelledError, Exception):
            pass

        # Final consistency check
        conn = get_connection(db_path)
        prg = conn.execute("PRAGMA integrity_check").fetchall()
        assert prg == [("ok",)]
        conn.close()

