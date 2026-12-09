"""
Unit and integration tests for decoupled asynchronous FTS5 indexing,
FTSIndexWorker lifecycle, catch-up latency, and chunked batch inserts.
"""

import asyncio
from pathlib import Path
import threading
import time
import pytest

from app.core import pipeline as pipeline_mod
from app.core.migrations import run_migrations
from tests.db_helpers import fts_matches, store_logs, stored_logs
from app.core.pipeline import QueueConsumer, get_queue
from app.core.sse import sse_manager
import app.services.fts_indexer as fts_indexer_mod
from app.services.fts_indexer import FTSIndexWorker, index_pending_logs


def _store(db_path: Path, messages: list[str], ts: str = "2026-09-01T12:00:00+00:00") -> None:
    """Store one log per message in the day files, as ingest does."""
    store_logs(db_path, *({
        "timestamp": ts, "source_ip": "10.0.0.1", "source_alias": "h1", "app_name": "app",
        "facility": 1, "severity": 6, "message": m, "raw": m,
    } for m in messages))


def _make_entry(i: int, message: str = "test message", timestamp: str | None = None) -> dict:
    ts = timestamp or f"2026-09-01T12:{i // 60:02d}:{i % 60:02d}+00:00"
    return {
        "timestamp": ts,
        "received_at": ts,
        "source_ip": "10.0.0.1",
        "source_alias": "worker-host",
        "app_name": "app-service",
        "facility": 1,
        "severity": 6,
        "message": f"{message} item {i}",
        "raw": f"<14> {ts} worker-host app-service: {message} item {i}",
    }


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Create a migrated v2 database and return path."""
    p = tmp_path / "logs.db"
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


class TestFTSIndexWorkerCatchUpLatency:

    @pytest.mark.asyncio
    async def test_catch_up_latency_with_notification_under_one_second(self, db_path: Path):
        """Ingested logs are indexed and searchable via FTS within 1000ms via QueueConsumer notification."""
        worker = FTSIndexWorker(db_path, batch_size=500, poll_interval=0.5)
        consumer = QueueConsumer(db_path, debounce_seconds=0.02, fts_indexer=worker)

        worker_task = asyncio.create_task(worker.run())
        consumer_task = asyncio.create_task(consumer.run())

        q = get_queue()
        unique_token = f"speedtoken_{int(time.time() * 1000)}"

        # Enqueue 50 logs
        start_time = time.monotonic()
        for i in range(50):
            q.put_nowait(_make_entry(i, message=f"searching for {unique_token}"))

        # Poll database until all 50 logs appear in logs_fts
        indexed_count = 0
        deadline = start_time + 2.0
        while time.monotonic() < deadline:
            matched = fts_matches(db_path, unique_token)
            if matched == 50:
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

        assert indexed_count == 50
        assert elapsed <= 1.0, f"Catch-up latency was {elapsed:.3f}s, expected <= 1.0s"

    @pytest.mark.asyncio
    async def test_catch_up_latency_via_polling_fallback_under_one_second(self, db_path: Path):
        """Worker automatically catches up within 1000ms using polling fallback even without notify signal."""
        worker = FTSIndexWorker(db_path, batch_size=500, poll_interval=0.4)
        worker_task = asyncio.create_task(worker.run())

        unique_token = f"fallback_{int(time.time() * 1000)}"

        # Direct SQL insert to logs table without calling worker.notify_new_logs()
        start_time = time.monotonic()
        _store(db_path, [f"direct insert {unique_token} {i}" for i in range(20)])

        # Wait for worker polling pass
        indexed_count = 0
        deadline = start_time + 2.0
        while time.monotonic() < deadline:
            matched = fts_matches(db_path, unique_token)
            if matched == 20:
                indexed_count = matched
                break
            await asyncio.sleep(0.05)

        elapsed = time.monotonic() - start_time

        await worker.stop()
        worker_task.cancel()
        try:
            await worker_task
        except (asyncio.CancelledError, Exception):
            pass

        assert indexed_count == 20
        assert elapsed <= 1.0, f"Polling catch-up latency was {elapsed:.3f}s, expected <= 1.0s"


class TestFTSIndexWorkerDurableRecovery:

    @pytest.mark.asyncio
    async def test_durable_last_indexed_id_recovery_across_worker_restarts(self, db_path: Path):
        """A new indexing pass picks up where the last one stopped, without duplicate or omitted index rows."""
        # 1. Store 40 logs and index them
        _store(db_path, [f"batch1 message {i}" for i in range(1, 41)])
        assert index_pending_logs(db_path) == 40
        assert fts_matches(db_path, "batch1") == 40

        # 2. Ingest 30 more logs while no pass runs: they are not in the index yet
        _store(db_path, [f"batch2 message {i}" for i in range(41, 71)])
        assert fts_matches(db_path, "batch2") == 0

        # 3. The next pass indexes only the 30 new ones
        assert index_pending_logs(db_path) == 30
        assert fts_matches(db_path, "batch2") == 30
        assert fts_matches(db_path, "batch1") == 40
        assert index_pending_logs(db_path) == 0

    @pytest.mark.asyncio
    async def test_worker_stop_drains_pending_logs(self, db_path: Path):
        """Calling worker.stop() drains all remaining unindexed logs to logs_fts before returning."""
        _store(db_path, [f"shutdown drain message {i}" for i in range(1, 26)])

        worker = FTSIndexWorker(db_path, batch_size=100)
        # Without starting worker.run(), call stop()
        await worker.stop()

        assert fts_matches(db_path, "shutdown") == 25

    @pytest.mark.asyncio
    async def test_stop_waits_for_running_pass_before_closing_connection(self, db_path: Path, monkeypatch):
        """
        stop() must not close the persistent connection while an indexing pass still uses it in a
        worker thread (closing a sqlite3 connection that another thread is using crashes the process).
        """
        worker = FTSIndexWorker(db_path, batch_size=10, poll_interval=0.05)
        in_pass = threading.Event()
        release = threading.Event()
        drained = threading.Event()
        events: list[str] = []
        real_close = worker.close
        real_drain = fts_indexer_mod.index_pending_logs

        def _slow_pass(batch_size: int) -> int:
            worker._get_connection()
            in_pass.set()
            release.wait(timeout=5)
            events.append("pass done")
            return 0

        def _recording_close() -> None:
            events.append("close")
            real_close()

        def _recording_drain(*args, **kwargs):
            try:
                return real_drain(*args, **kwargs)
            finally:
                drained.set()

        monkeypatch.setattr(worker, "_index_pending_chunk", _slow_pass)
        monkeypatch.setattr(worker, "close", _recording_close)
        monkeypatch.setattr(fts_indexer_mod, "index_pending_logs", _recording_drain)

        run_task = asyncio.create_task(worker.run())
        try:
            assert await asyncio.to_thread(in_pass.wait, 2)
            stop_task = asyncio.create_task(worker.stop())
            assert await asyncio.to_thread(drained.wait, 2)
            # Leave stop() time to reach the close step while the pass is still running
            await asyncio.sleep(0.05)
        finally:
            release.set()
        await asyncio.wait_for(stop_task, timeout=5)
        await asyncio.wait_for(run_task, timeout=5)

        assert events == ["pass done", "close"]
        assert worker._conn is None


class TestChunkedBatchInsertsWithReturningID:

    def test_chunked_inserts_assigns_sequential_returning_ids(self, db_path: Path):
        """QueueConsumer._insert_batch assigns valid RETURNING IDs across multiple chunk boundaries."""
        consumer = QueueConsumer(db_path)

        # Batch size 1,200 entries (will be split into chunks: 500, 500, 200)
        total_records = 1200
        batch = [_make_entry(i, message="chunked_insert_test") for i in range(total_records)]

        try:
            consumer._insert_batch(batch)
        finally:
            consumer._close_conn()

        # 1. Verify every entry in memory now has a valid integer id
        for i, entry in enumerate(batch):
            assert "id" in entry, f"Entry {i} missing 'id'"
            assert isinstance(entry["id"], int), f"Entry {i} id is not int"
            assert entry["id"] == i + 1, f"Expected id {i + 1}, got {entry['id']}"

        # 2. Verify all records are stored
        rows = stored_logs(db_path)

        assert len(rows) == total_records
        for i, row in enumerate(rows):
            assert row["id"] == i + 1
            assert f"chunked_insert_test item {i}" in row["message"]

    @pytest.mark.asyncio
    async def test_chunked_inserts_via_queue_and_sse_broadcast(self, db_path: Path):
        """End-to-end ingestion via QueueConsumer broadcasts entries with valid assigned IDs over SSE."""
        worker = FTSIndexWorker(db_path)
        consumer = QueueConsumer(db_path, debounce_seconds=0.02, fts_indexer=worker)

        # Subscribe to SSE broadcasts with sufficient capacity
        sse_q = await sse_manager.subscribe(maxsize=1000)

        q = get_queue()
        entry_count = 600
        for i in range(entry_count):
            q.put_nowait(_make_entry(i, message="sse_broadcast_test"))

        consumer_task = asyncio.create_task(consumer.run())

        # Collect broadcast entries from SSE queue
        received_ids = []
        try:
            while len(received_ids) < entry_count:
                item = await asyncio.wait_for(sse_q.get(), timeout=3.0)
                assert "id" in item
                assert isinstance(item["id"], int)
                received_ids.append(item["id"])
        finally:
            await sse_manager.unsubscribe(sse_q)
            await consumer.stop()
            await consumer_task

        assert len(received_ids) == entry_count
        assert received_ids == list(range(1, entry_count + 1))


class TestFTSIndexWorkerPersistentConnection:

    @pytest.mark.asyncio
    async def test_worker_reuses_persistent_connection_without_descriptor_leaks(self, db_path: Path):
        """Verify that FTSIndexWorker reuses persistent connection across iterations and cleans up on pause/close."""
        _store(db_path, [f"message {i}" for i in range(1, 11)])

        worker = FTSIndexWorker(db_path, batch_size=5)
        assert worker._conn is None

        # First chunk
        c1 = worker._index_pending_chunk(5)
        assert c1 == 5
        conn1 = worker._conn
        assert conn1 is not None

        # Second chunk reuses the exact same persistent connection instance
        c2 = worker._index_pending_chunk(5)
        assert c2 == 5
        conn2 = worker._conn
        assert conn2 is conn1

        # Pausing indexing closes and clears the persistent connection for database maintenance
        await worker.pause_indexing()
        assert worker._conn is None

        # Resuming and indexing next chunk re-opens connection lazily
        worker.resume_indexing()
        c3 = worker._index_pending_chunk(5)
        assert c3 == 0
        conn3 = worker._conn
        assert conn3 is not None
        assert conn3 is not conn1

        # Stop closes connection cleanly without descriptor leaks
        await worker.stop()
        assert worker._conn is None


async def _poll_until(predicate, timeout: float = 2.0) -> None:
    """Poll predicate() until it is true, failing the test after timeout seconds."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.005)


class TestFTSIndexWorkerCancelledPass:
    """A cancelled run() keeps the index lock until its worker thread has finished the pass."""

    @pytest.mark.asyncio
    async def test_cancel_mid_pass_holds_lock_and_stop_waits(self, db_path: Path, monkeypatch):
        worker = FTSIndexWorker(db_path, batch_size=10, poll_interval=0.01)
        entered = threading.Event()
        release = threading.Event()
        state = {"finished": False, "closed_while_busy": None}

        def blocking_chunk(batch_size):
            entered.set()
            release.wait(timeout=10)
            state["finished"] = True
            return 0

        real_close = worker.close

        def recording_close():
            state["closed_while_busy"] = not state["finished"]
            real_close()

        monkeypatch.setattr(worker, "_index_pending_chunk", blocking_chunk)
        monkeypatch.setattr(worker, "close", recording_close)
        monkeypatch.setattr(fts_indexer_mod, "index_pending_logs", lambda *args, **kwargs: 0)

        run_task = asyncio.create_task(worker.run())
        stop_task = None
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            run_task.cancel()
            for _ in range(20):
                await asyncio.sleep(0)
            # The thread is still working on the connection, so the lock must still be held
            assert worker._index_lock.locked()
            assert not run_task.done()

            stop_task = asyncio.create_task(worker.stop())
            await _poll_until(lambda: bool(worker._index_lock._waiters))
            assert not stop_task.done()
            assert state["closed_while_busy"] is None

            release.set()
            await asyncio.wait_for(stop_task, timeout=2.0)
            await asyncio.wait_for(run_task, timeout=2.0)
            assert state["closed_while_busy"] is False
            assert not worker._index_lock.locked()
        finally:
            release.set()
            if stop_task is not None and not stop_task.done():
                await stop_task
            if not run_task.done():
                run_task.cancel()
                await asyncio.gather(run_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_indexing_resumes_only_when_every_pause_has_resumed(tmp_path):
    """A compaction and a delete of all logs can each pause the indexer while the other runs."""
    db_file = tmp_path / "logs.db"
    run_migrations(db_file)
    worker = FTSIndexWorker(db_file)
    try:
        await worker.pause_indexing()
        await worker.pause_indexing()
        worker.resume_indexing()
        assert worker.is_paused
        worker.resume_indexing()
        assert not worker.is_paused
        # A resume without a pause does not leave a later pause ineffective
        worker.resume_indexing()
        await worker.pause_indexing()
        assert worker.is_paused
        worker.resume_indexing()
        assert not worker.is_paused
    finally:
        fts_indexer_mod.set_fts_worker(None)
