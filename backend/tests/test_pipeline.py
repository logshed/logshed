"""
Tests for KeyedMultilineAssembler, bounded queue, dropped counter, live ingestion rate tracking, and QueueConsumer.
"""

import asyncio
import concurrent.futures
import datetime
import json
from pathlib import Path
import pytest

import sqlite3
from unittest.mock import patch
from app.api.deps import run_db_query
from app.core.migrations import run_migrations
from tests.db_helpers import stored_logs
from tests.wait_helpers import wait_until
from app.core import pipeline as pipeline_mod
from app.core.pipeline import (
    InternalLogHandler,
    KeyedMultilineAssembler,
    QueueConsumer,
    IngestionRateTracker,
    MAX_STREAM_LINES,
    MAX_STREAM_BYTES,
    MAX_TOTAL_STREAMS,
    MAX_STREAM_LIFETIME,
    _is_continuation,
    get_dropped_count,
    get_ingest_rate,
    get_queue,
    increment_dropped_count,
    record_ingest,
    reset_ingest_rate,
)
from app.core.sse import sse_manager
from app.collectors.docker_collector import _make_log_entry


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    p = tmp_path / "pipeline_test.db"
    run_migrations(p)
    return p


@pytest.fixture
def short_retry_backoff(monkeypatch):
    """Batch insert retries wait milliseconds instead of the production 0.5 s to 10 s (0.05 s to 1 s during shutdown)."""
    monkeypatch.setattr(QueueConsumer, "RETRY_BACKOFF", 0.01)
    monkeypatch.setattr(QueueConsumer, "RETRY_BACKOFF_MAX", 0.02)
    monkeypatch.setattr(QueueConsumer, "SHUTDOWN_RETRY_BACKOFF", 0.001)
    monkeypatch.setattr(QueueConsumer, "SHUTDOWN_RETRY_BACKOFF_MAX", 0.002)


@pytest.fixture(autouse=True)
def reset_pipeline_state():
    """Reset the global queue, drop counter, and ingest rate between tests."""
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    reset_ingest_rate()
    yield
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    reset_ingest_rate()


def _make_entry(**overrides) -> dict:
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    base = {
        "timestamp": now,
        "received_at": now,
        "source_ip": "10.0.0.1",
        "source_alias": "test-host",
        "app_name": "test-app",
        "facility": 1,
        "severity": 6,
        "message": "hello world",
        "raw": "<14>Jan  5 10:30:00 test-host test-app: hello world",
    }
    base.update(overrides)
    return base


# ===================================================================
# 1. Keyed Multiline Assembly
# ===================================================================

class TestMultilineAssembly:

    def test_continuation_detection(self):
        assert _is_continuation("  indented line") is True
        assert _is_continuation("\ttabbed line") is True
        assert _is_continuation("Caused by: NullPointerException") is True
        assert _is_continuation("Traceback (most recent call last):") is True
        assert _is_continuation("at com.example.Main.run(Main.java:42)") is True
        assert _is_continuation("... 15 more") is True
        assert _is_continuation("Normal log line") is False
        assert _is_continuation("") is False

    def test_python_exception_continuation_detection(self):
        # Python standard and custom exception classes
        assert _is_continuation("ConnectionResetError: [Errno 104] Connection reset by peer") is True
        assert _is_continuation("ValueError: invalid literal for int() with base 10: 'abc'") is True
        assert _is_continuation("ZeroDivisionError: division by zero") is True
        assert _is_continuation("pydantic.error_wrappers.ValidationError: 1 validation error") is True
        assert _is_continuation("asyncio.exceptions.TimeoutError: operation timed out") is True
        assert _is_continuation("sqlite3.OperationalError: database is locked") is True
        assert _is_continuation("KeyboardInterrupt") is True
        assert _is_continuation("SystemExit: 1") is True

        # Chained exception banners
        assert _is_continuation("During handling of the above exception, another exception occurred:") is True
        assert _is_continuation("The above exception was the direct cause of the following exception:") is True
        assert _is_continuation("Exception Group Traceback (most recent call last):") is True

        # Custom exception class with active traceback buffer
        tb_buf = 'Traceback (most recent call last):\n  File "/app/svc.py", line 12, in do_work'
        assert _is_continuation("CustomAppFailure: service degraded", buffered_text=tb_buf) is True

        # Standard log levels should not be treated as exception continuations
        assert _is_continuation("INFO: Application started", buffered_text=tb_buf) is False
        assert _is_continuation("WARNING: High memory usage", buffered_text=tb_buf) is False
        assert _is_continuation("ERROR: Failed to process event", buffered_text=tb_buf) is False

    @pytest.mark.asyncio
    async def test_single_line_flushes(self):
        """A buffered line is flushed by the timer once the stream stays quiet for flush_timeout."""
        asm = KeyedMultilineAssembler(flush_timeout=0.02)
        entry = _make_entry(message="single line")
        await asm.feed("s1:app", entry)

        q = get_queue()
        await wait_until(lambda: not q.empty())
        item = q.get_nowait()
        assert item["message"] == "single line"

    @pytest.mark.asyncio
    async def test_multiline_merging(self):
        asm = KeyedMultilineAssembler()

        await asm.feed("s1:app", _make_entry(message="Exception in thread main", severity=3))
        await asm.feed("s1:app", _make_entry(message="  at com.example.Foo.bar(Foo.java:10)", severity=6))
        await asm.feed("s1:app", _make_entry(message="Caused by: IOException", severity=4))

        await asm.flush_all()

        q = get_queue()
        assert not q.empty()
        item = q.get_nowait()
        assert "Exception in thread main" in item["message"]
        assert "at com.example.Foo.bar" in item["message"]
        assert "Caused by: IOException" in item["message"]
        assert item["severity"] == 3

    @pytest.mark.asyncio
    async def test_new_header_flushes_previous(self):
        asm = KeyedMultilineAssembler()

        await asm.feed("s1:app", _make_entry(message="First log line"))
        await asm.feed("s1:app", _make_entry(message="Second log line"))

        await asm.flush_all()

        q = get_queue()
        items = []
        while not q.empty():
            items.append(q.get_nowait())

        assert len(items) == 2
        assert items[0]["message"] == "First log line"
        assert items[1]["message"] == "Second log line"

    @pytest.mark.asyncio
    async def test_flush_all(self):
        asm = KeyedMultilineAssembler()

        await asm.feed("s1:app", _make_entry(message="stream1"))
        await asm.feed("s2:app", _make_entry(message="stream2"))
        await asm.flush_all()

        q = get_queue()
        items = []
        while not q.empty():
            items.append(q.get_nowait())
        assert len(items) == 2


# ===================================================================
# 2. Docker Multiline Assembly
# ===================================================================

class TestDockerMultilineAssembly:

    @pytest.mark.asyncio
    async def test_docker_stream_key_format(self):
        asm = KeyedMultilineAssembler()
        container_id = "abc123def456"
        stream_key = f"docker:{container_id}"

        entry = _make_entry(message="Java exception")
        await asm.feed(stream_key, entry)
        await asm.flush_all()

        q = get_queue()
        assert not q.empty()
        item = q.get_nowait()
        assert item["message"] == "Java exception"

    @pytest.mark.asyncio
    async def test_docker_java_stacktrace_merging(self):
        asm = KeyedMultilineAssembler()
        stream_key = "docker:container123"

        await asm.feed(stream_key, _make_entry(
            message='Exception in thread "main" java.lang.NullPointerException',
            severity=3,
        ))
        await asm.feed(stream_key, _make_entry(
            message="  at com.example.Main.process(Main.java:42)",
            severity=6,
        ))
        await asm.feed(stream_key, _make_entry(
            message="  at com.example.Main.main(Main.java:10)",
            severity=6,
        ))
        await asm.feed(stream_key, _make_entry(
            message="Caused by: java.io.IOException: Connection refused",
            severity=4,
        ))
        await asm.feed(stream_key, _make_entry(
            message="  at java.net.Socket.connect(Socket.java:591)",
            severity=6,
        ))

        await asm.flush_all()

        q = get_queue()
        assert not q.empty()
        item = q.get_nowait()

        assert "NullPointerException" in item["message"]
        assert "com.example.Main.process" in item["message"]
        assert "Caused by:" in item["message"]
        assert "java.net.Socket.connect" in item["message"]
        assert item["severity"] == 3

    @pytest.mark.asyncio
    async def test_docker_python_traceback_merging(self):
        asm = KeyedMultilineAssembler()
        stream_key = "docker:py_container_456"

        await asm.feed(stream_key, _make_entry(
            message="Traceback (most recent call last):",
            severity=3,
        ))
        await asm.feed(stream_key, _make_entry(
            message='  File "/app/main.py", line 42, in handle',
            severity=6,
        ))
        await asm.feed(stream_key, _make_entry(
            message="    return process(data)",
            severity=6,
        ))
        await asm.feed(stream_key, _make_entry(
            message="ValueError: invalid literal for int()",
            severity=3,
        ))

        await asm.flush_all()

        q = get_queue()
        items = []
        while not q.empty():
            items.append(q.get_nowait())

        assert len(items) == 1
        assert "Traceback (most recent call last):" in items[0]["message"]
        assert 'File "/app/main.py"' in items[0]["message"]
        assert "ValueError: invalid literal for int()" in items[0]["message"]
        assert items[0]["severity"] == 3

    @pytest.mark.asyncio
    async def test_docker_separate_containers_isolated(self):
        asm = KeyedMultilineAssembler()

        await asm.feed("docker:container_a", _make_entry(
            message="Error from container A",
            app_name="nginx",
        ))
        await asm.feed("docker:container_b", _make_entry(
            message="Error from container B",
            app_name="redis",
        ))
        await asm.feed("docker:container_a", _make_entry(
            message="  detail line for A",
            app_name="nginx",
        ))

        await asm.flush_all()

        q = get_queue()
        items = []
        while not q.empty():
            items.append(q.get_nowait())

        b_items = [i for i in items if i["app_name"] == "redis"]
        assert len(b_items) == 1
        assert b_items[0]["message"] == "Error from container B"

        a_items = [i for i in items if i["app_name"] == "nginx"]
        assert len(a_items) == 1
        assert "Error from container A" in a_items[0]["message"]
        assert "detail line for A" in a_items[0]["message"]

    def test_docker_source_alias(self):
        entry = _make_log_entry("my-nginx", "abc123", "Started server")
        assert entry["source_alias"] == "docker"
        assert entry["app_name"] == "my-nginx"
        assert entry["source_ip"] == "docker"


# ===================================================================
# 3. Bounded Queue & Dropped Counter
# ===================================================================

class TestBoundedQueueAndDrops:

    @pytest.mark.asyncio
    async def test_queue_maxsize(self):
        q = get_queue()
        assert q.maxsize == 10000

    @pytest.mark.asyncio
    async def test_drop_counter_on_saturation(self):
        q = get_queue()

        for i in range(10000):
            q.put_nowait(_make_entry(message=f"msg{i}"))

        assert q.full()

        asm = KeyedMultilineAssembler()
        for i in range(5):
            await asm.feed(f"k{i}:app", _make_entry(message=f"dropped{i}"))
        await asm.flush_all()

        assert get_dropped_count() == 5

    @pytest.mark.asyncio
    async def test_no_drops_when_space_available(self):
        asm = KeyedMultilineAssembler()
        for i in range(10):
            await asm.feed(f"k{i}:app", _make_entry(message=f"ok{i}"))
        await asm.flush_all()

        assert get_dropped_count() == 0
        q = get_queue()
        assert q.qsize() == 10

    def test_drop_counter_thread_safety(self):
        pipeline_mod._dropped_logs_total = 0
        num_threads = 10
        increments_per_thread = 500

        def _worker():
            for _ in range(increments_per_thread):
                increment_dropped_count(1)

        with concurrent.futures.ThreadPoolExecutor(max_workers=num_threads) as executor:
            futures = [executor.submit(_worker) for _ in range(num_threads)]
            concurrent.futures.wait(futures)

        assert get_dropped_count() == num_threads * increments_per_thread


class _FakeDropFilter:
    """Drops entries whose message contains the given text."""

    def __init__(self, needle: str):
        self.needle = needle

    def should_drop(self, source_alias, source_ip, app_name, message, severity=None):
        return 7 if self.needle in (message or "") else None


class TestFilterAndEnqueue:
    """The shared drop rule, maintenance and enqueue path used by every log source."""

    @pytest.fixture(autouse=True)
    def _isolate(self, monkeypatch):
        from app.services import drop_filter as drop_filter_mod
        from app.services import maintenance_service

        monkeypatch.setattr(drop_filter_mod, "_drop_filter", _FakeDropFilter("NOISE"))
        monkeypatch.setattr(maintenance_service, "_active_maintenance_sessions", [])
        monkeypatch.setattr(maintenance_service, "_dropped_counters", {})
        monkeypatch.setattr(pipeline_mod, "_dropped_by_filter_total", 0)

    def test_kept_entry_is_queued(self):
        assert pipeline_mod.filter_and_enqueue(_make_entry(message="useful")) is True
        assert get_queue().qsize() == 1

    def test_drop_rule_discards_and_counts(self):
        assert pipeline_mod.filter_and_enqueue(_make_entry(message="NOISE here")) is False
        assert get_queue().qsize() == 0
        assert pipeline_mod.get_dropped_by_filter_count() == 1

    def test_a_dropped_log_still_marks_its_source_as_seen(self):
        from app.services.source_activity import get_source_activity

        assert pipeline_mod.filter_and_enqueue(_make_entry(message="NOISE here", source_kind=1)) is False
        assert get_source_activity().last_seen("10.0.0.1", 1) is not None

    def test_maintenance_drop_errors_discards_and_counts(self, monkeypatch):
        from app.services import maintenance_service

        future = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)).isoformat()
        # Restored at teardown; the setter below fills it as the sweep does
        monkeypatch.setattr(maintenance_service, "_active_maintenance_sessions", [])
        maintenance_service.update_cached_maintenance_sessions(
            [{"session_id": "m1", "log_handling": "drop_errors", "expires_at": future}]
        )
        assert pipeline_mod.filter_and_enqueue(_make_entry(severity=3, message="boom")) is False
        assert pipeline_mod.filter_and_enqueue(_make_entry(severity=6, message="fine")) is True
        assert get_queue().qsize() == 1
        assert maintenance_service.get_pending_dropped_counts() == {"m1": 1}
        assert pipeline_mod.get_dropped_by_filter_count() == 1

    def test_full_queue_counts_drop(self):
        q = get_queue()
        while not q.full():
            q.put_nowait(_make_entry())
        assert pipeline_mod.filter_and_enqueue(_make_entry(message="late")) is False
        assert get_dropped_count() == 1


# ===================================================================
# 4. Ingestion Rate Tracking
# ===================================================================

class TestIngestionRateTracking:

    def test_rate_calculation_rolling_window(self):
        reset_ingest_rate()
        assert get_ingest_rate() == 0.0

        record_ingest(10)
        assert get_ingest_rate() == 2.0

        record_ingest(15)
        assert get_ingest_rate() == 5.0

        reset_ingest_rate()
        assert get_ingest_rate() == 0.0

    def test_rate_tracker_window_pruning(self):
        tracker = IngestionRateTracker(window_seconds=1.0)
        tracker.record(10)
        assert tracker.get_rate() == 10.0

        with tracker._lock:
            old_time, count = tracker._samples.popleft()
            tracker._samples.append((old_time - 2.0, count))

        assert tracker.get_rate() == 0.0

    def test_concurrent_ingest_recording(self):
        reset_ingest_rate()
        tracker = IngestionRateTracker(window_seconds=5.0)
        num_threads = 10
        records_per_thread = 20

        def _worker():
            for _ in range(records_per_thread):
                tracker.record(5)

        with concurrent.futures.ThreadPoolExecutor(max_workers=num_threads) as executor:
            futures = [executor.submit(_worker) for _ in range(num_threads)]
            concurrent.futures.wait(futures)

        assert tracker.get_rate() == 200.0


# ===================================================================
# 5. Queue Consumer
# ===================================================================

class TestQueueConsumer:

    @pytest.mark.asyncio
    async def test_queue_consumer_deadline_drain(self, db_path: Path):
        consumer = QueueConsumer(db_path)
        q = get_queue()

        for i in range(100):
            q.put_nowait(_make_entry(message=f"consumer_test_{i}"))

        consumer_task = asyncio.create_task(consumer.run())

        await wait_until(q.empty)
        await consumer.stop()
        await consumer_task

        count = sum(1 for r in stored_logs(db_path) if r["message"].startswith("consumer_test_"))
        assert count == 100

    @pytest.mark.asyncio
    async def test_queue_consumer_populates_entry_id_and_broadcasts(self, db_path: Path):
        consumer = QueueConsumer(db_path)
        q = get_queue()
        sse_q = await sse_manager.subscribe()

        try:
            entry = _make_entry(message="test_log_with_id_broadcast")
            assert "id" not in entry
            q.put_nowait(entry)

            consumer_task = asyncio.create_task(consumer.run())

            received_entry = await asyncio.wait_for(sse_q.get(), timeout=3.5)
            assert "id" in received_entry
            assert isinstance(received_entry["id"], int)
            assert received_entry["id"] > 0
            assert received_entry["message"] == "test_log_with_id_broadcast"

            row = next((r for r in stored_logs(db_path) if r["id"] == received_entry["id"]), None)
            assert row is not None
            assert row["message"] == "test_log_with_id_broadcast"

            await consumer.stop()
            await consumer_task
        finally:
            await sse_manager.unsubscribe(sse_q)

    @pytest.mark.asyncio
    async def test_queue_consumer_batch_insert_retry_succeeds(self, db_path: Path, short_retry_backoff):
        """Transient SQLite error during _insert_batch is retried with backoff and succeeds without dropping logs."""
        consumer = QueueConsumer(db_path)
        q = get_queue()

        for i in range(5):
            q.put_nowait(_make_entry(message=f"retry_test_{i}"))

        original_insert = consumer._insert_batch
        attempts = 0

        def _flaky_insert(batch):
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                raise sqlite3.OperationalError("database is locked")
            return original_insert(batch)

        consumer._insert_batch = _flaky_insert

        consumer_task = asyncio.create_task(consumer.run())

        # Allow consumer to reach batch deadline (2.0s) and retry to succeed
        await wait_until(lambda: attempts >= 3)

        await consumer.stop()
        await consumer_task

        assert attempts == 3
        assert get_dropped_count() == 0

        count = sum(1 for r in stored_logs(db_path) if r["message"].startswith("retry_test_"))
        assert count == 5

    @pytest.mark.asyncio
    async def test_queue_consumer_retries_without_dropping_and_does_not_drain_queue(self, db_path: Path, short_retry_backoff):
        """
        When database is locked or failing, QueueConsumer retains the batch in memory,
        retries without incrementing dropped log counter, and does NOT pop subsequent queue items.
        """
        consumer = QueueConsumer(db_path)
        q = get_queue()

        # Enqueue first batch
        q.put_nowait(_make_entry(message="batch_1_msg"))

        attempts = 0

        def _failing_insert(batch):
            nonlocal attempts
            attempts += 1
            raise sqlite3.OperationalError("database is locked")

        consumer._insert_batch = _failing_insert

        consumer_task = asyncio.create_task(consumer.run())

        # Wait for the first insert failure
        await wait_until(lambda: attempts >= 1)

        # While consumer is retrying batch 1, enqueue a second item
        q.put_nowait(_make_entry(message="batch_2_msg"))

        # Let the consumer retry batch 1 a few more times
        first_retry = attempts
        await wait_until(lambda: attempts >= first_retry + 3)

        # batch_2_msg must NOT have been popped/drained from queue
        assert q.qsize() == 1
        assert get_dropped_count() == 0

        # Now signal shutdown
        await consumer.stop()
        await consumer_task

        # Dropped logs count must still be 0 (no batch was dropped permanently)
        assert get_dropped_count() == 0

    @pytest.mark.asyncio
    async def test_run_db_query_closes_connection(self, db_path: Path):
        """run_db_query reuses thread-local connections across sequential queries on the same thread."""
        import threading
        import app.api.deps as deps_mod

        deps_mod.close_thread_local_connections()

        # Verify sequential calls on the same thread reuse the exact same sqlite3.Connection
        def _run_sequential_queries():
            conn1 = deps_mod.get_thread_connection(db_path)
            res1 = conn1.execute("SELECT 1").fetchone()[0]
            conn2 = deps_mod.get_thread_connection(db_path)
            res2 = conn2.execute("SELECT 2").fetchone()[0]
            assert conn1 is conn2
            return res1, res2

        res1, res2 = await asyncio.to_thread(_run_sequential_queries)
        assert res1 == 1
        assert res2 == 2

        # Verify sequential run_db_query calls
        recorded = []

        def _record_query(conn: sqlite3.Connection):
            recorded.append((threading.get_ident(), conn))
            return conn.execute("SELECT 42").fetchone()[0]

        r1 = await run_db_query(_record_query, custom_db_path=db_path)
        r2 = await run_db_query(_record_query, custom_db_path=db_path)
        assert r1 == 42
        assert r2 == 42
        assert len(recorded) == 2
        if recorded[0][0] == recorded[1][0]:
            assert recorded[0][1] is recorded[1][1]

    @pytest.mark.asyncio
    async def test_run_db_query_closes_connection_on_exception(self, db_path: Path):
        """When an exception is raised, conn.in_transaction is rolled back and connection remains valid."""
        import app.api.deps as deps_mod

        deps_mod.close_thread_local_connections()

        # Create a test table for transaction testing
        await run_db_query(
            lambda conn: conn.execute("CREATE TABLE IF NOT EXISTS test_fail (val INT)"),
            custom_db_path=db_path,
        )

        def _failing_query(conn: sqlite3.Connection):
            conn.execute("INSERT INTO test_fail VALUES (999)")
            assert conn.in_transaction
            raise RuntimeError("query error")

        with pytest.raises(RuntimeError, match="query error"):
            await run_db_query(_failing_query, custom_db_path=db_path)

        def _verify_clean(conn: sqlite3.Connection):
            assert not conn.in_transaction
            row_count = conn.execute("SELECT COUNT(*) FROM test_fail WHERE val = 999").fetchone()[0]
            assert row_count == 0
            return conn.execute("SELECT 100").fetchone()[0]

        result = await run_db_query(_verify_clean, custom_db_path=db_path)
        assert result == 100

    def test_internal_log_handler_suppresses_db_loop_loggers(self):
        """InternalLogHandler must ignore logs from the pipeline and loggers that never reach it."""
        handler = InternalLogHandler()
        import logging

        q = get_queue()
        assert q.empty()

        for name in [
            "app.core.pipeline",
            "app.core.pipeline.submodule",
            "uvicorn.access",
            "httpx",
        ]:
            record = logging.LogRecord(
                name=name,
                level=logging.ERROR,
                pathname="test.py",
                lineno=1,
                msg=f"Error in {name}",
                args=(),
                exc_info=None,
            )
            handler.emit(record)

        # None of the above should have been enqueued
        assert q.empty()

    @pytest.mark.asyncio
    async def test_queue_consumer_normalizes_timezone_and_clamps_future_timestamps(self, db_path: Path):
        """
        Entries with non-UTC timezone offsets, naive timestamps, or future dates are
        normalized to UTC and clamped so that newer logs always sort ahead of older logs.
        """
        consumer = QueueConsumer(db_path)
        q = get_queue()

        # Older log emitted at 17:11 UTC with +01:00 (18:11 local)
        q.put_nowait({
            "timestamp": "2026-09-05T18:11:00+01:00",
            "received_at": "2026-09-05T17:11:00.000000+00:00",
            "source_ip": "192.168.1.1",
            "source_alias": "gateway",
            "app_name": "syslog",
            "facility": 1,
            "severity": 6,
            "message": "Older 18:11 BST log with +01:00",
            "raw": "raw",
        })

        # Newer log emitted at 17:29 UTC (18:29 local)
        q.put_nowait({
            "timestamp": "2026-09-05T17:29:00+00:00",
            "received_at": "2026-09-05T17:29:00.000000+00:00",
            "source_ip": "docker",
            "source_alias": "docker",
            "app_name": "nginx",
            "facility": 1,
            "severity": 6,
            "message": "Newer 18:29 BST log in UTC",
            "raw": "raw",
        })

        consumer_task = asyncio.create_task(consumer.run())

        await wait_until(q.empty)
        await consumer.stop()
        await consumer_task

        rows = [
            (r["message"], r["timestamp"])
            for r in sorted(stored_logs(db_path), key=lambda r: (r["timestamp"], r["id"]), reverse=True)
        ]

        assert len(rows) == 2
        # The 17:29 log MUST sort before the 18:11+01:00 (17:11 UTC) log
        assert "Newer 18:29 BST" in rows[0][0]
        assert "Older 18:11 BST" in rows[1][0]
        assert rows[0][1] > rows[1][1]

    @pytest.mark.asyncio
    async def test_shutdown_queue_drain_preserves_all_logs(self, db_path: Path):
        """
        During application shutdown, QueueConsumer.stop() signals shutdown, drains all remaining
        items in _log_queue, commits them to SQLite in final batch(es), and drops 0 logs.
        """
        consumer = QueueConsumer(db_path)
        q = get_queue()

        # Enqueue 150 items into the shared queue
        for i in range(150):
            q.put_nowait(_make_entry(message=f"shutdown_drain_msg_{i}"))

        # Start consumer and immediately stop it to simulate SIGTERM during active queue
        consumer_task = asyncio.create_task(consumer.run())
        await consumer.stop()
        await consumer_task

        # Queue must be completely drained
        assert q.empty()

        # All 150 items must be safely committed to SQLite
        count = sum(1 for r in stored_logs(db_path) if r["message"].startswith("shutdown_drain_msg_"))
        assert count == 150
        assert get_dropped_count() == 0

    @pytest.mark.asyncio
    async def test_shutdown_queue_drain_when_consumer_not_running(self, db_path: Path):
        """
        If QueueConsumer.run() was not running or already stopped, calling stop() directly drains
        any remaining items in _log_queue into SQLite.
        """
        consumer = QueueConsumer(db_path)
        q = get_queue()

        for i in range(30):
            q.put_nowait(_make_entry(message=f"unstarted_drain_msg_{i}"))

        # consumer.run() was never started
        await consumer.stop()

        assert q.empty()
        count = sum(1 for r in stored_logs(db_path) if r["message"].startswith("unstarted_drain_msg_"))
        assert count == 30
        assert get_dropped_count() == 0

    @pytest.mark.asyncio
    async def test_low_rate_ingestion_flushes_with_low_latency_without_two_second_delay(self, db_path: Path):
        """
        In low-rate ingestion, QueueConsumer commits the batch after the brief debounce window (e.g. 50ms)
        rather than waiting for a full 2.0-second timeout.
        """
        import time

        consumer = QueueConsumer(db_path, debounce_seconds=0.05)
        consumer_task = asyncio.create_task(consumer.run())
        q = get_queue()

        # Record monotonic time right before putting single log
        start_time = time.monotonic()
        q.put_nowait(_make_entry(message="low_latency_single_log"))

        # Poll database for row to appear
        found = False
        elapsed = 0.0
        for _ in range(50):
            await asyncio.sleep(0.02)
            elapsed = time.monotonic() - start_time
            row = next((r for r in stored_logs(db_path) if r["message"] == "low_latency_single_log"), None)
            if row is not None:
                found = True
                break

        await consumer.stop()
        await consumer_task

        assert found is True
        # Latency should be well under the previous 2.0-second delay (typically < 0.3s)
        assert elapsed < 0.6

    @pytest.mark.asyncio
    async def test_shutdown_queue_drain_retries_transient_sqlite_lock(self, db_path: Path):
        """
        If SQLite encounters a transient OperationalError during shutdown drain,
        QueueConsumer retries and successfully commits pending logs without drops.
        """
        import sqlite3

        consumer = QueueConsumer(db_path)
        q = get_queue()

        for i in range(25):
            q.put_nowait(_make_entry(message=f"transient_lock_msg_{i}"))

        orig_insert = consumer._insert_batch
        attempts = 0

        def flaky_insert(batch):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise sqlite3.OperationalError("database is locked")
            return orig_insert(batch)

        consumer._insert_batch = flaky_insert

        await consumer.stop()

        assert attempts >= 2
        assert q.empty()

        count = sum(1 for r in stored_logs(db_path) if r["message"].startswith("transient_lock_msg_"))

        assert count == 25
        assert get_dropped_count() == 0

    @pytest.mark.asyncio
    async def test_shutdown_queue_drain_exits_cleanly_when_db_permanently_fails(self, db_path: Path, short_retry_backoff):
        """
        If database fails permanently during shutdown, all items are marked done,
        queue is cleared, and the consumer exits cleanly without deadlocking.
        """
        import sqlite3

        consumer = QueueConsumer(db_path)
        q = get_queue()

        for i in range(12):
            q.put_nowait(_make_entry(message=f"perm_fail_msg_{i}"))

        def broken_insert(batch):
            raise sqlite3.OperationalError("disk I/O error")

        consumer._insert_batch = broken_insert

        # stop() must not hang or deadlock even if DB writes permanently fail
        await consumer.stop()

        assert q.empty()

    @pytest.mark.asyncio
    async def test_shutdown_queue_drain_concurrent_stop_calls(self, db_path: Path):
        """
        Multiple concurrent consumer.stop() calls must execute safely without race conditions
        or SQLite lock contention.
        """
        consumer = QueueConsumer(db_path)
        consumer_task = asyncio.create_task(consumer.run())
        q = get_queue()

        for i in range(40):
            q.put_nowait(_make_entry(message=f"concurrent_stop_msg_{i}"))

        # Launch concurrent stop() calls
        await asyncio.gather(
            consumer.stop(),
            consumer.stop(),
            consumer.stop(),
        )
        await consumer_task

        assert q.empty()
        count = sum(1 for r in stored_logs(db_path) if r["message"].startswith("concurrent_stop_msg_"))
        assert count == 40

    @pytest.mark.asyncio
    async def test_sse_broadcast_batch(self):
        """SSEBroadcaster.broadcast_batch correctly delivers all entries to subscribers."""
        sse_q = await sse_manager.subscribe()
        try:
            batch = [{"id": 1, "message": "msg1"}, {"id": 2, "message": "msg2"}]
            await sse_manager.broadcast_batch(batch)

            item1 = await asyncio.wait_for(sse_q.get(), timeout=1.0)
            item2 = await asyncio.wait_for(sse_q.get(), timeout=1.0)
            assert item1["id"] == 1
            assert item2["id"] == 2

            # Empty batch or empty subscribers does not raise
            await sse_manager.broadcast_batch([])
        finally:
            await sse_manager.unsubscribe(sse_q)

    @pytest.mark.asyncio
    async def test_sse_broadcast_keeps_the_newest_entries_like_one_put_at_a_time(self):
        """A full subscriber queue ends with the same entries as dropping the oldest for each new one."""
        from app.core.sse import SSEBroadcaster

        for maxsize, queued, batch_size in [(5, 0, 3), (5, 0, 5), (5, 0, 12), (5, 3, 1), (5, 3, 2), (5, 3, 4),
                                            (5, 5, 1), (5, 5, 9), (1, 1, 3), (0, 4, 6)]:
            broadcaster = SSEBroadcaster()
            q = await broadcaster.subscribe(maxsize=maxsize)
            expected: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
            for n in range(queued):
                q.put_nowait({"id": -1 - n})
                expected.put_nowait({"id": -1 - n})
            batch = [{"id": n, "_epoch_ts": 1.0, "message": f"m{n}"} for n in range(batch_size)]
            for entry in batch:
                event = {k: v for k, v in entry.items() if not k.startswith("_")}
                try:
                    expected.put_nowait(event)
                except asyncio.QueueFull:
                    expected.get_nowait()
                    expected.put_nowait(event)

            await broadcaster.broadcast_batch(batch)

            got = [q.get_nowait() for _ in range(q.qsize())]
            want = [expected.get_nowait() for _ in range(expected.qsize())]
            assert [dict(e) for e in got] == want, (maxsize, queued, batch_size)
            for event in got:
                if event["id"] >= 0:
                    assert json.loads(event.data) == {"id": event["id"], "message": f"m{event['id']}"}


    @pytest.mark.asyncio
    async def test_sse_subscriber_gets_only_accepted_entries_and_counts_what_it_drops(self):
        """A filtered queue holds only what its filter accepts, and counts accepted entries it had to drop."""
        from app.core.sse import SSEBroadcaster

        broadcaster = SSEBroadcaster()
        everything = await broadcaster.subscribe(maxsize=5)
        errors_only = await broadcaster.subscribe(maxsize=5, accept=lambda e: e["severity"] <= 3)
        # 12 entries, 4 of them errors
        batch = [{"id": n, "severity": 3 if n % 3 == 0 else 6, "message": f"m{n}"} for n in range(12)]
        await broadcaster.broadcast_batch(batch)

        assert [e["id"] for e in [errors_only.get_nowait() for _ in range(errors_only.qsize())]] == [0, 3, 6, 9]
        assert errors_only.skipped == 0
        assert [e["id"] for e in [everything.get_nowait() for _ in range(everything.qsize())]] == [7, 8, 9, 10, 11]
        assert everything.skipped == 7

        # Entries still queued and dropped by a later batch count too
        await broadcaster.broadcast_batch(batch[:3])
        await broadcaster.broadcast_batch(batch[3:7])
        assert everything.qsize() == 5
        assert everything.skipped == 7 + 2

    @pytest.mark.asyncio
    async def test_sse_filter_that_fails_leaves_the_entry_out_and_the_batch_goes_on(self):
        from app.core.sse import SSEBroadcaster

        def broken(event):
            if event["id"] == 2:
                raise KeyError("severity")
            return True

        broadcaster = SSEBroadcaster()
        filtered = await broadcaster.subscribe(accept=broken)
        everything = await broadcaster.subscribe()
        await broadcaster.broadcast_batch([{"id": n, "message": "m"} for n in range(1, 4)])
        assert [filtered.get_nowait()["id"] for _ in range(filtered.qsize())] == [1, 3]
        assert everything.qsize() == 3

    @pytest.mark.asyncio
    async def test_sse_events_are_built_off_the_event_loop(self, monkeypatch):
        """Encoding and filtering a batch run in a worker thread, so web requests do not wait for them."""
        import threading
        import app.core.sse as sse_mod
        from app.core.sse import SSEBroadcaster

        threads: list[str] = []
        original = sse_mod._events_per_subscriber

        def recording(batch, subscribers):
            threads.append(threading.current_thread().name)
            return original(batch, subscribers)

        monkeypatch.setattr(sse_mod, "_events_per_subscriber", recording)
        broadcaster = SSEBroadcaster()
        q = await broadcaster.subscribe()
        await broadcaster.broadcast_batch([{"id": 1, "message": "m"}])
        assert q.get_nowait()["id"] == 1
        assert threads and threads[0] != threading.main_thread().name

    @pytest.mark.asyncio
    async def test_sse_stream_closed_while_events_are_built_gets_nothing(self, monkeypatch):
        import app.core.sse as sse_mod
        from app.core.sse import SSEBroadcaster

        broadcaster = SSEBroadcaster()
        q = await broadcaster.subscribe()
        original = sse_mod._events_per_subscriber

        def closing(batch, subscribers):
            broadcaster._subscribers.discard(q)
            return original(batch, subscribers)

        monkeypatch.setattr(sse_mod, "_events_per_subscriber", closing)
        await broadcaster.broadcast_batch([{"id": 1, "message": "m"}])
        assert q.empty()


class TestKeyedMultilineAssemblerLimits:
    """Unit tests for multiline assembler bounds, eviction, and timeout guards."""

    @pytest.mark.asyncio
    async def test_standalone_empty_line_is_ignored(self):
        """A standalone empty or whitespace-only line is not enqueued."""
        asm = KeyedMultilineAssembler(flush_timeout=0.01)
        q = get_queue()

        await asm.feed("s1:radarr", _make_entry(message=""))
        await asm.feed("s1:radarr", _make_entry(message="   "))
        await asm.flush_all()

        assert q.empty()

    @pytest.mark.asyncio
    async def test_empty_line_flushes_pending_non_traceback_entry_without_enqueuing_empty(self):
        """An empty line flushes previous pending log but does not enqueue itself."""
        asm = KeyedMultilineAssembler(flush_timeout=10.0)
        q = get_queue()

        await asm.feed("s1:radarr", _make_entry(message="Server started"))
        assert q.empty()

        # Feeding empty line flushes 'Server started' and is not enqueued itself
        await asm.feed("s1:radarr", _make_entry(message=""))
        assert not q.empty()
        item = q.get_nowait()
        assert item["message"] == "Server started"
        assert q.empty()

    @pytest.mark.asyncio
    async def test_empty_line_inside_traceback_is_preserved(self):
        """An empty line inside an active traceback continuation is preserved as part of the multiline entry."""
        asm = KeyedMultilineAssembler(flush_timeout=0.01)
        q = get_queue()

        await asm.feed("s1:app", _make_entry(message="Traceback (most recent call last):"))
        await asm.feed("s1:app", _make_entry(message='  File "main.py", line 1'))
        await asm.feed("s1:app", _make_entry(message=""))
        await asm.feed("s1:app", _make_entry(message="ValueError: boom"))

        asm.flush_stream("s1:app")
        assert not q.empty()
        item = q.get_nowait()
        assert item["message"] == 'Traceback (most recent call last):\n  File "main.py", line 1\n\nValueError: boom'

    def test_constants_defined(self):
        assert MAX_STREAM_LINES == 500
        assert MAX_STREAM_BYTES == 256 * 1024
        assert MAX_TOTAL_STREAMS == 2000
        assert MAX_STREAM_LIFETIME == 5.0

    @pytest.mark.asyncio
    async def test_stream_line_count_limit_triggers_immediate_flush(self):
        """When a stream reaches max_stream_lines, it flushes immediately without timer."""
        asm = KeyedMultilineAssembler(flush_timeout=10.0, max_stream_lines=5)
        q = get_queue()

        # Feed 4 continuation lines
        await asm.feed("s1:app", _make_entry(message="Traceback (most recent call last):"))
        for i in range(3):
            await asm.feed("s1:app", _make_entry(message=f"  line {i}"))
        assert q.empty()

        # 5th line hits the threshold and immediately flushes
        await asm.feed("s1:app", _make_entry(message="  line 3"))
        assert not q.empty()
        item = q.get_nowait()
        assert "Traceback (most recent call last):" in item["message"]
        assert "line 3" in item["message"]

        # 6th line starts a fresh buffer
        await asm.feed("s1:app", _make_entry(message="  line 4"))
        assert q.empty()

    @pytest.mark.asyncio
    async def test_stream_byte_limit_triggers_immediate_flush(self):
        """When a stream accumulates max_stream_bytes, it flushes immediately without timer."""
        asm = KeyedMultilineAssembler(flush_timeout=10.0, max_stream_bytes=1000)
        q = get_queue()

        # First line of 600 bytes
        await asm.feed("s1:app", _make_entry(message="Traceback:\n" + (" " * 580)))
        assert q.empty()

        # Continuation line of 500 bytes pushes it to 1100 bytes (> 1000 threshold)
        await asm.feed("s1:app", _make_entry(message="  " + ("x" * 498)))
        assert not q.empty()
        item = q.get_nowait()
        assert len(item["message"].encode("utf-8")) >= 1000

    @pytest.mark.asyncio
    async def test_max_total_streams_evicts_oldest_stream(self):
        """When active streams count reaches max_total_streams, the oldest stream is evicted and flushed."""
        asm = KeyedMultilineAssembler(flush_timeout=10.0, max_total_streams=3)
        q = get_queue()

        await asm.feed("stream1:app", _make_entry(message="stream 1 line 1"))
        await asm.feed("stream2:app", _make_entry(message="stream 2 line 1"))
        await asm.feed("stream3:app", _make_entry(message="stream 3 line 1"))
        assert q.empty()

        # 4th stream exceeds capacity of 3; stream 1 is the oldest and should be evicted
        await asm.feed("stream4:app", _make_entry(message="stream 4 line 1"))
        assert not q.empty()
        evicted = q.get_nowait()
        assert evicted["message"] == "stream 1 line 1"

    @pytest.mark.asyncio
    async def test_hard_lifetime_forces_flush_despite_continuous_feed(self):
        """Continuous continuation lines within debounce cannot postpone flush past max_stream_lifetime."""
        asm = KeyedMultilineAssembler(flush_timeout=10.0, max_stream_lifetime=0.15)
        q = get_queue()

        # Start stream
        await asm.feed("s1:app", _make_entry(message="Traceback (most recent call last):"))
        assert q.empty()

        # The stream started 0.08 s ago: within max_stream_lifetime (0.15 s), so it stays open
        asm._stream_start_times["s1:app"] -= 0.08
        await asm.feed("s1:app", _make_entry(message="  line 1"))
        assert q.empty()

        # 0.16 s ago: past max_stream_lifetime, so the next line flushes it
        asm._stream_start_times["s1:app"] -= 0.08
        await asm.feed("s1:app", _make_entry(message="  line 2"))

        # Stream must have been flushed due to max_stream_lifetime expiration
        assert not q.empty()
        item = q.get_nowait()
        assert "Traceback (most recent call last):" in item["message"]

    @pytest.mark.asyncio
    async def test_flush_deadline_is_capped_at_the_stream_lifetime(self):
        """A line late in a stream's life sets its flush for the end of that life, not flush_timeout away."""
        asm = KeyedMultilineAssembler(flush_timeout=10.0, max_stream_lifetime=0.15)
        q = get_queue()
        loop = asyncio.get_running_loop()
        await asm.feed("s1:app", _make_entry(message="Traceback (most recent call last):"))
        # The stream started 0.10 s ago, so 0.05 s of its life is left
        asm._stream_start_times["s1:app"] -= 0.10
        fed_at = loop.time()
        await asm.feed("s1:app", _make_entry(message="  line 1"))
        assert q.empty()
        assert asm._flush_deadlines["s1:app"] <= fed_at + 0.05 + 0.01
        await wait_until(lambda: not q.empty())
        assert q.get_nowait()["message"].count("\n") == 1

    @pytest.mark.asyncio
    async def test_continuation_check_matches_the_joined_buffer_text(self):
        """The markers kept line by line decide like _is_continuation with the whole buffered text."""
        import random

        rng = random.Random(3)
        lines = [
            "Traceback (most recent call last):", '  File "/app/x.py", line 3, in run', "    run()",
            "ValueError: bad", "KeyError: 'x'", "requests.exceptions.ConnectionError: refused", "error: disk",
            "plain message", "", "TRACEBACK follows", 'see FILE "notes"', "During handling of the above exception",
            "Caused by: java.io.IOException", "goroutine 7 [running]:", "custom.Thing: detail",
        ]
        asm = KeyedMultilineAssembler(flush_timeout=10.0)
        q = get_queue()
        for _ in range(400):
            key = rng.choice(["10.0.0.1:app", "10.0.0.1:other", "10.0.0.2:app"])
            text = asm.get_buffered_text(key)
            for probe in lines:
                assert asm.continues_stream(key, probe) == _is_continuation(probe, text), (key, probe, text)
            await asm.feed(key, _make_entry(message=rng.choice(lines)))
        await asm.flush_all()
        while not q.empty():
            q.get_nowait()

    @pytest.mark.asyncio
    async def test_active_stream_for_source_matches_a_scan_of_every_key(self):
        """Looking keys up by source gives what scanning every buffered key gives, IPv6 included."""

        def scan(asm, source_ip):
            named = [k for k in asm._buffers if k.startswith(f"{source_ip}:") and not k.endswith(":unknown") and asm._buffers[k]]
            if named:
                return named[0] if len(named) == 1 else max(named, key=lambda k: asm._buffers[k][-1].get("received_at", ""))
            return f"{source_ip}:unknown" if asm._buffers.get(f"{source_ip}:unknown") else None

        asm = KeyedMultilineAssembler(flush_timeout=10.0)
        q = get_queue()
        keys = [
            ("10.0.0.1:nginx", "2026-01-01T00:00:01"), ("10.0.0.1:unknown", "2026-01-01T00:00:02"),
            ("10.0.0.10:nginx", "2026-01-01T00:00:03"), ("10.0.0.1:sshd", "2026-01-01T00:00:01"),
            ("fe80::1:app", "2026-01-01T00:00:04"), ("fe80::1:5:app", "2026-01-01T00:00:05"),
            ("docker:1:abc", "2026-01-01T00:00:06"), ("10.0.0.2:unknown", "2026-01-01T00:00:07"),
        ]
        sources = ["10.0.0.1", "10.0.0.10", "10.0.0.2", "10.0.0.3", "fe80::1", "fe80::1:5", "docker"]
        for key, received in keys:
            await asm.feed(key, _make_entry(message="  continued", received_at=received))
            for source in sources:
                assert asm.get_active_stream_key_for_source(source) == scan(asm, source), (key, source)
        for key, _ in keys:
            asm.flush_stream(key)
            for source in sources:
                assert asm.get_active_stream_key_for_source(source) == scan(asm, source), (key, source)
        assert asm._keys_by_head == {}
        while not q.empty():
            q.get_nowait()

    @pytest.mark.asyncio
    async def test_single_lines_on_one_stream_keep_one_flush_timer(self):
        """Each single line flushes the one before it; the stream keeps its running timer instead of setting one per line."""
        asm = KeyedMultilineAssembler(flush_timeout=0.05)
        q = get_queue()
        await asm.feed("s1:app", _make_entry(message="first"))
        timer = asm._timers["s1:app"]
        for n in range(20):
            await asm.feed("s1:app", _make_entry(message=f"line {n}"))
            assert asm._timers["s1:app"] is timer
        assert [q.get_nowait()["message"] for _ in range(20)] == ["first"] + [f"line {n}" for n in range(19)]
        # The last line still flushes on time, and the timer ends with it
        await wait_until(lambda: not q.empty())
        assert q.get_nowait()["message"] == "line 19"
        assert asm._timers == {} and asm._flush_deadlines == {}

    @pytest.mark.asyncio
    async def test_each_line_moves_the_flush_deadline(self):
        """A stream flushes flush_timeout after its last line, however many lines came before."""
        asm = KeyedMultilineAssembler(flush_timeout=0.06)
        q = get_queue()
        loop = asyncio.get_running_loop()
        await asm.feed("s1:app", _make_entry(message="Traceback (most recent call last):"))
        deadline = asm._flush_deadlines["s1:app"]
        for line in ("  File a", "  File b", "  File c"):
            last_line_at = loop.time()
            await asm.feed("s1:app", _make_entry(message=line))
            assert asm._flush_deadlines["s1:app"] >= max(deadline, last_line_at + 0.06)
            deadline = asm._flush_deadlines["s1:app"]
        assert q.empty()
        # A timer that fires before the stream's latest deadline sets itself again for that deadline
        asm._flush_deadlines["s1:app"] += 0.05
        deadline = asm._flush_deadlines["s1:app"]
        first_timer = asm._timers["s1:app"]
        asm._on_flush_timer("s1:app")
        assert q.empty()
        assert asm._timers["s1:app"] is not first_timer
        assert asm._timers["s1:app"].when() == deadline
        # It flushes once, as one entry, and not before its latest deadline
        await wait_until(lambda: not q.empty())
        assert loop.time() >= deadline - 0.001
        assert q.get_nowait()["message"].count("\n") == 3
        assert asm._timers == {} and asm._flush_deadlines == {}

    @pytest.mark.asyncio
    async def test_byte_limit_counts_utf8_bytes_of_non_ascii_text(self):
        asm = KeyedMultilineAssembler(flush_timeout=10.0, max_stream_bytes=100)
        q = get_queue()
        await asm.feed("s1:app", _make_entry(message="Traceback " + "\u00e9" * 30))
        assert q.empty()
        # 60 bytes per line in UTF-8 (30 characters): the second line reaches the limit
        await asm.feed("s1:app", _make_entry(message="  " + "\u00e9" * 30))
        assert not q.empty()
        q.get_nowait()


class TestQueueConsumerPersistentConnection:
    """Unit tests for persistent SQLite connection reuse in QueueConsumer."""

    @pytest.mark.asyncio
    async def test_persistent_connection_reused_across_batches(self, db_path: Path):
        """Connection is created once and reused across multiple batch flushes, then closed on stop."""
        consumer = QueueConsumer(db_path, debounce_seconds=0.02)
        q = get_queue()
        consumer_task = asyncio.create_task(consumer.run())

        # Enqueue batch 1
        q.put_nowait(_make_entry(message="batch 1 msg"))
        await wait_until(lambda: len(stored_logs(db_path)) == 1)

        conn1 = consumer._conn
        assert conn1 is not None

        # Enqueue batch 2
        q.put_nowait(_make_entry(message="batch 2 msg"))
        await wait_until(lambda: len(stored_logs(db_path)) == 2)

        conn2 = consumer._conn
        # Must be the exact same persistent connection object
        assert conn1 is conn2

        await consumer.stop()
        await consumer_task

        # After stop(), persistent connection must be closed and cleared
        assert consumer._conn is None

    def test_closing_waits_for_an_insert_still_using_the_connection(self, db_path: Path):
        """
        A close from another thread (stop, pause_writes) must not close the connection under an
        insert that is still running on it: SQLite crashes the process when a connection is closed
        mid-statement (seen as a segmentation fault in a lifespan test).
        """
        import threading
        import time

        consumer = QueueConsumer(db_path)
        inserting = threading.Event()
        seen_open: list[bool] = []
        real_insert = pipeline_mod.log_store.insert_rows

        def slow_insert(conn, entries):
            inserting.set()
            time.sleep(0.3)
            # Still open: a closed connection raises ProgrammingError here
            conn.execute("SELECT 1").fetchone()
            seen_open.append(True)
            real_insert(conn, entries)

        with patch.object(pipeline_mod.log_store, "insert_rows", side_effect=slow_insert):
            writer = threading.Thread(target=consumer._insert_batch, args=([_make_entry(message="late")],))
            writer.start()
            assert inserting.wait(2)
            consumer._close_conn()
            writer.join(5)

        assert seen_open == [True]
        assert consumer._conn is None
        assert [r["message"] for r in stored_logs(db_path)] == ["late"]



class TestFutureTimestampWindow:
    """The consumer clamp uses the same 5 minute future window as HTTP ingest and syslog."""

    @staticmethod
    def _store(db_path: Path, entries: list[dict]) -> dict[str, str]:
        consumer = QueueConsumer(db_path)
        try:
            consumer._insert_batch(entries)
        finally:
            consumer._close_conn()
        return {row["message"]: row["timestamp"] for row in stored_logs(db_path)}

    def test_window_is_five_minutes(self):
        assert pipeline_mod.MAX_FUTURE_TIMESTAMP_SKEW_SECONDS == 300

    def test_consumer_keeps_timestamps_inside_the_window(self, db_path: Path):
        received = datetime.datetime(2026, 10, 19, 12, 0, tzinfo=datetime.timezone.utc)
        rows = self._store(db_path, [
            _make_entry(
                message="three minutes ahead",
                timestamp=(received + datetime.timedelta(minutes=3)).isoformat(),
                received_at=received.isoformat(),
            ),
            _make_entry(
                message="just inside, Z suffix",
                timestamp="2026-10-19T12:04:59Z",
                received_at=received.isoformat(),
            ),
        ])
        assert rows["three minutes ahead"] == (received + datetime.timedelta(minutes=3)).isoformat()
        assert rows["just inside, Z suffix"] == "2026-10-19T12:04:59+00:00"

    def test_consumer_resets_timestamps_beyond_the_window(self, db_path: Path):
        received = datetime.datetime(2026, 10, 19, 12, 0, tzinfo=datetime.timezone.utc)
        rows = self._store(db_path, [
            _make_entry(
                message="ten minutes ahead",
                timestamp=(received + datetime.timedelta(minutes=10)).isoformat(),
                received_at=received.isoformat(),
            ),
            _make_entry(
                message="just outside",
                timestamp=(received + datetime.timedelta(seconds=301)).isoformat(),
                received_at=received.isoformat(),
            ),
        ])
        assert rows["ten minutes ahead"] == received.isoformat()
        assert rows["just outside"] == received.isoformat()


class TestMultilineEntryCap:
    """A merged multiline entry never grows past MAX_MESSAGE_BYTES in message or raw."""

    @staticmethod
    def _drain() -> list[dict]:
        q = get_queue()
        items = []
        while not q.empty():
            items.append(q.get_nowait())
        return items

    @pytest.mark.asyncio
    async def test_long_stack_trace_is_split_without_losing_lines(self):
        cap = pipeline_mod.MAX_MESSAGE_BYTES
        asm = KeyedMultilineAssembler(flush_timeout=10.0)
        lines = ["Traceback (most recent call last):"] + [
            f"  frame {i:03d} " + "x" * 2036 for i in range(100)
        ]
        for line in lines:
            await asm.feed("10.0.0.1:app", _make_entry(message=line, raw=f"<11>host app: {line}"))
        await asm.flush_all()

        entries = self._drain()
        assert len(entries) > 1
        for entry in entries:
            assert len(entry["message"]) <= cap
            assert len(entry["raw"]) <= cap
        assert "\n".join(e["message"] for e in entries) == "\n".join(lines)
        assert "\n".join(e["raw"] for e in entries) == "\n".join(f"<11>host app: {line}" for line in lines)

    @pytest.mark.asyncio
    async def test_later_parts_keep_the_stream_and_its_severity(self):
        asm = KeyedMultilineAssembler(flush_timeout=10.0, max_entry_chars=100)
        await asm.feed("s:app", _make_entry(message="Exception in thread main", raw="Exception in thread main", severity=3))
        for i in range(6):
            line = f"  at com.example.Frame{i}.run(Frame.java:{i})"
            await asm.feed("s:app", _make_entry(message=line, raw=line, severity=6))
        # A new header still ends the split stack trace
        await asm.feed("s:app", _make_entry(message="next event", severity=6))
        await asm.flush_all()

        entries = self._drain()
        assert entries[-1]["message"] == "next event"
        assert entries[-1]["severity"] == 6
        trace_parts = entries[:-1]
        assert len(trace_parts) > 1
        assert all(len(e["message"]) <= 100 for e in trace_parts)
        assert all(e["severity"] == 3 for e in trace_parts)
        assert trace_parts[0]["message"].startswith("Exception in thread main\n")
        assert all(e["message"].startswith("  at com.example.") for e in trace_parts[1:])

    @pytest.mark.asyncio
    async def test_small_stack_trace_is_still_one_entry(self):
        asm = KeyedMultilineAssembler(flush_timeout=10.0)
        lines = ["Traceback (most recent call last):", '  File "/app/x.py", line 1, in <module>', "ValueError: bad"]
        for line in lines:
            await asm.feed("s:app", _make_entry(message=line))
        await asm.flush_all()
        entries = self._drain()
        assert len(entries) == 1
        assert entries[0]["message"] == "\n".join(lines)


class TestQueueConsumerRowsThatCannotBeStored:
    """A batch that can never be stored as it is must not stop ingestion."""

    @staticmethod
    def _take(entries: list[dict]) -> tuple[list[dict], asyncio.Queue]:
        """Put entries through the shared queue as the consumer would have taken them."""
        q = get_queue()
        for entry in entries:
            q.put_nowait(entry)
        return [q.get_nowait() for _ in entries], q

    @staticmethod
    def _messages(db_path: Path) -> list[str]:
        return [row["message"] for row in stored_logs(db_path)]

    @pytest.mark.asyncio
    async def test_lone_surrogates_are_replaced_and_the_whole_batch_is_stored(self, db_path: Path):
        consumer = QueueConsumer(db_path)
        consumer._running = True  # steady state, where a failing batch used to be retried forever
        batch, q = self._take([
            _make_entry(message="before"),
            _make_entry(message="disk \ud800 full", app_name="a\udc80pp", raw="r\udfff"),
            _make_entry(message="after"),
        ])

        stored = await asyncio.wait_for(consumer._flush_batch(batch, q), timeout=5)

        assert stored is True
        assert self._messages(db_path) == ["before", "disk \ufffd full", "after"]
        [disk] = [r for r in stored_logs(db_path) if r["message"].startswith("disk")]
        assert (disk["app_name"], disk["raw"]) == ("a\ufffdpp", "r\ufffd")
        assert all(isinstance(entry.get("id"), int) for entry in batch)
        await asyncio.to_thread(consumer._close_conn)

    @pytest.mark.asyncio
    async def test_a_row_that_cannot_be_stored_is_dropped_and_the_rest_are_kept(self, db_path: Path, caplog):
        import logging

        caplog.set_level(logging.ERROR, logger="app.core.pipeline")
        consumer = QueueConsumer(db_path)
        consumer._running = True  # steady state, where a failing batch used to be retried forever
        broadcast: list[dict] = []

        async def _capture(entries):
            broadcast.extend(entries)

        batch, q = self._take([
            _make_entry(message="good 1"),
            _make_entry(message=None, source_alias="bad-host"),  # NOT NULL: can never be stored
            _make_entry(message="good 2"),
        ])
        with patch("app.core.sse.sse_manager.broadcast_batch", side_effect=_capture):
            stored = await asyncio.wait_for(consumer._flush_batch(batch, q), timeout=5)

        assert stored is True
        assert self._messages(db_path) == ["good 1", "good 2"]
        # Only stored rows go on to the live stream (and the alert rules)
        assert [entry["message"] for entry in broadcast] == ["good 1", "good 2"]
        errors = [r.getMessage() for r in caplog.records if "could not be stored" in r.getMessage()]
        assert len(errors) == 1 and "1 log" in errors[0] and "bad-host" in errors[0]
        await asyncio.to_thread(consumer._close_conn)

    @pytest.mark.asyncio
    async def test_a_locked_database_during_row_by_row_storage_stores_nothing_twice(self, db_path: Path, monkeypatch):
        """A busy database while isolating rows rolls everything back, then the normal retry stores each row once."""
        consumer = QueueConsumer(db_path)
        consumer._running = True  # steady state, where a failing batch used to be retried forever
        batch, q = self._take([
            _make_entry(message="good 1"),
            _make_entry(message=None),
            _make_entry(message="good 2"),
        ])
        real_insert_rows = consumer._insert_rows_separately
        calls = 0

        def _locked_once(rows):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise sqlite3.OperationalError("database is locked")
            return real_insert_rows(rows)

        monkeypatch.setattr(consumer, "_insert_rows_separately", _locked_once)
        sleeps: list[float] = []

        async def _no_wait(seconds):
            sleeps.append(seconds)

        with patch("app.core.pipeline.asyncio.sleep", side_effect=_no_wait):
            stored = await asyncio.wait_for(consumer._flush_batch(batch, q), timeout=5)

        assert stored is True
        assert calls == 2 and len(sleeps) == 1
        assert self._messages(db_path) == ["good 1", "good 2"]
        await asyncio.to_thread(consumer._close_conn)
