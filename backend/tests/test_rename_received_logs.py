"""
A host rename also renames the logs received just before it: entries already named, but still
buffered as multi-line entries, queued or being written when the rename starts.
"""

import asyncio
import datetime
import logging
import threading
import time
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import BackgroundTasks
from httpx import ASGITransport, AsyncClient

import app.main as main_mod
from app.core import pipeline as pipeline_mod
from app.core.migrations import run_migrations
from app.core.pipeline import KeyedMultilineAssembler, QueueConsumer, get_queue, wait_for_received_logs
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.main import create_app
from app.services import alias_rename, log_store
from app.services.log_query import LogFilter
from tests.alias_helpers import delete_alias, set_alias
from tests.db_helpers import open_db
from tests.wait_helpers import wait_until

IP = "192.168.1.20"


def _entry(alias: str, message: str = "m", **fields) -> dict:
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return {
        "timestamp": now, "received_at": now, "source_ip": IP, "source_alias": alias, "app_name": "app",
        "facility": 1, "severity": 6, "message": message, "raw": message, **fields,
    }


@pytest.fixture
def db_file(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    # A lock that was waited on belongs to that test's event loop
    monkeypatch.setattr(alias_rename, "_rename_lock", asyncio.Lock())
    reset_crypto_cache()
    path = tmp_path / "rename_received.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    run_migrations(path)
    get_or_create_master_key(tmp_path / ".secret_key")
    yield path
    pipeline_mod._log_queue = None


@pytest_asyncio.fixture
async def client():
    headers = {"Cookie": f"{SESSION_COOKIE_NAME}={create_session_token(user_id=1)}", "x-requested-with": "XMLHttpRequest"}
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://testserver", headers=headers) as ac:
        yield ac


@pytest_asyncio.fixture
async def consumer(db_file, monkeypatch):
    """A running consumer; the first batch after `consumer.hold.clear()` waits up to 0.3 s before it is written."""
    c = QueueConsumer(db_file, debounce_seconds=0.0)
    c.hold = threading.Event()
    c.hold.set()
    insert = c._insert_batch

    def slow_insert(batch):
        c.hold.wait(0.3)
        c.hold.set()
        insert(batch)

    monkeypatch.setattr(c, "_insert_batch", slow_insert)
    task = asyncio.create_task(c.run())
    await wait_until(lambda: c._running)
    yield c
    c.hold.set()
    await c.stop()
    await task


def _stored(path: Path) -> dict[str, str]:
    """Each stored log's host name by message."""
    with open_db(path) as conn:
        _, rows = log_store.search(conn, LogFilter(), fetch=100, count_limit=100)
        return {r["message"]: r["source_alias"] for r in rows}


@pytest.mark.asyncio
async def test_a_log_being_written_during_a_rename_takes_the_new_name(db_file, client, consumer):
    assert (await set_alias(client, IP, "old")).status_code == 200
    consumer.hold.clear()
    get_queue().put_nowait(_entry("old", "in the batch"))
    await wait_until(get_queue().empty)
    get_queue().put_nowait(_entry("old", "in the queue"))
    assert (await set_alias(client, IP, "new")).status_code == 200
    await get_queue().join()
    assert _stored(db_file) == {"in the batch": "new", "in the queue": "new"}


@pytest.mark.asyncio
async def test_a_buffered_multiline_entry_takes_the_new_name(db_file, client, consumer, monkeypatch):
    assembler = KeyedMultilineAssembler(flush_timeout=0.1)
    monkeypatch.setattr(main_mod, "_assembler", assembler)
    assert (await set_alias(client, IP, "old")).status_code == 200
    await assembler.feed(f"{IP}:app", _entry("old", "buffered"))
    assert (await set_alias(client, IP, "new")).status_code == 200
    await wait_until(lambda: _stored(db_file))
    assert _stored(db_file) == {"buffered": "new"}


@pytest.mark.asyncio
async def test_a_log_being_written_during_an_alias_delete_goes_back_to_the_address(db_file, client, consumer):
    assert (await set_alias(client, IP, "old")).status_code == 200
    consumer.hold.clear()
    get_queue().put_nowait(_entry("old"))
    assert (await delete_alias(client, IP)).status_code == 200
    await get_queue().join()
    assert _stored(db_file) == {"m": IP}


@pytest.mark.asyncio
async def test_a_container_log_being_written_during_a_docker_rename_takes_the_new_name(db_file, client, consumer):
    consumer.hold.clear()
    get_queue().put_nowait(_entry("docker", source_ip="docker"))
    resp = await client.put("/api/docker/hosts/1", json={"source_alias": "tower"})
    assert resp.status_code == 200, resp.text
    await get_queue().join()
    assert _stored(db_file) == {"m": "tower"}


@pytest.mark.asyncio
async def test_the_rename_still_runs_when_received_logs_stay_unstored(db_file, client, consumer, monkeypatch, caplog):
    assert (await set_alias(client, IP, "old")).status_code == 200
    get_queue().put_nowait(_entry("old", "stored"))
    await get_queue().join()
    await consumer.pause_writes()
    get_queue().put_nowait(_entry("old", "waiting"))
    monkeypatch.setattr(pipeline_mod, "RECEIVED_LOGS_TIMEOUT", 0.05)
    with caplog.at_level(logging.WARNING):
        assert (await set_alias(client, IP, "new")).status_code == 200
    assert _stored(db_file) == {"stored": "new"}
    assert "are not stored yet" in caplog.text
    consumer.resume_writes()


@pytest.mark.asyncio
async def test_logs_received_later_are_not_waited_for(consumer, monkeypatch):
    """A busy sender keeps the queue and the multi-line buffers filled: the wait ends all the same."""
    assembler = KeyedMultilineAssembler(flush_timeout=0.02)
    stop = False

    async def send():
        n = 0
        while not stop:
            n += 1
            await assembler.feed(f"{IP}:app{n % 5}", _entry("old", f"line {n}"))
            get_queue().put_nowait(_entry("old", f"queued {n}"))
            await asyncio.sleep(0.001)

    sender = asyncio.create_task(send())
    await wait_until(lambda: assembler._buffers)
    assert await wait_for_received_logs(assembler, timeout=4.0)
    stop = True
    await sender
    await assembler.flush_all()


@pytest.mark.asyncio
async def test_nothing_to_wait_for_without_a_running_consumer(db_file):
    get_queue().put_nowait(_entry("old"))
    QueueConsumer(db_file)
    assert await wait_for_received_logs(None, timeout=0.0)


@pytest.mark.asyncio
async def test_two_quick_renames_run_in_the_order_they_were_saved(db_file):
    ran = []
    first, second = BackgroundTasks(), BackgroundTasks()

    def slow(conn):
        time.sleep(0.1)
        ran.append("first")

    alias_rename.schedule_stored_rename(first, slow)
    alias_rename.schedule_stored_rename(second, lambda conn: ran.append("second"))
    await asyncio.gather(first(), second())
    assert ran == ["first", "second"]


@pytest.mark.asyncio
async def test_renames_scheduled_together_wait_once(db_file, monkeypatch):
    waits, ran = [], []

    async def wait(assembler):
        waits.append(1)
        return False

    monkeypatch.setattr(alias_rename, "wait_for_received_logs", wait)
    tasks = BackgroundTasks()
    for n in range(3):
        alias_rename.schedule_stored_rename(tasks, lambda conn, n=n: ran.append(n))
    await tasks()
    assert (len(waits), ran) == (1, [0, 1, 2])
    # A later rename has later logs to wait for
    later = BackgroundTasks()
    alias_rename.schedule_stored_rename(later, lambda conn: ran.append(3))
    await later()
    assert (len(waits), ran) == (2, [0, 1, 2, 3])
