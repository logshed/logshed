"""The web UI's backups: list, Create backup now (a job), download and delete, and their path checks."""

from tests.db_helpers import insert_logs_sql
import asyncio
import collections
import os
import sqlite3
import tarfile
import threading
from contextlib import closing
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api import backups as backups_api
from app.core import backup as db_backup
from app.core import lifecycle
from app.core import pipeline as pipeline_mod
from app.core.migrations import run_migrations
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.main import create_app
from app.services.operation_guard import operation_guard

DiskUsage = collections.namedtuple("DiskUsage", "total used free")
GiB = 1024**3
CSRF = {"X-Requested-With": "XMLHttpRequest"}
MANUAL = "logshed-backup-manual-v3-20261101T120000Z.tar.gz"
PRE = "logshed-backup-pre-v2-to-v3-20261020T080000Z.tar.gz"


@pytest.fixture(autouse=True)
def env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    reset_crypto_cache()
    lifecycle.reset()
    backups_api.reset_backup_job()
    db_file = tmp_path / "logs.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    monkeypatch.setattr(db_backup.shutil, "disk_usage", lambda p: DiskUsage(100 * GiB, 10 * GiB, 90 * GiB))
    run_migrations(db_file)
    get_or_create_master_key(tmp_path / ".secret_key")
    yield db_file
    backups_api.reset_backup_job()
    reset_crypto_cache()


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test", headers=CSRF) as c:
        c.cookies.set(SESSION_COOKIE_NAME, create_session_token(user_id=1))
        yield c


def _folder(db: Path) -> Path:
    folder = db_backup.backups_dir(db)
    folder.mkdir(exist_ok=True)
    return folder


def _fake_archive(db: Path, name: str, size: int = 1000) -> Path:
    path = _folder(db) / name
    path.write_bytes(b"x" * size)
    return path


async def _finished_job(client: AsyncClient, timeout: float = 10.0) -> dict:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        job = (await client.get("/api/system/backups/current")).json()
        if job["state"] != "running":
            return job
        assert asyncio.get_running_loop().time() < deadline, "backup job did not finish"
        await asyncio.sleep(0.02)


async def test_every_route_needs_a_session():
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test", headers=CSRF) as c:
        assert (await c.get("/api/system/backups")).status_code == 401
        assert (await c.get("/api/system/backups/current")).status_code == 401
        assert (await c.post("/api/system/backups")).status_code == 401
        assert (await c.get(f"/api/system/backups/{MANUAL}/download")).status_code == 401
        assert (await c.delete(f"/api/system/backups/{MANUAL}")).status_code == 401


async def test_list_is_newest_first_from_the_names(env, client):
    _fake_archive(env, PRE, 2000)
    _fake_archive(env, MANUAL, 1000)
    _fake_archive(env, "notes.txt")
    _fake_archive(env, MANUAL + ".tmp")
    body = (await client.get("/api/system/backups")).json()
    assert [b["filename"] for b in body["backups"]] == [MANUAL, PRE]
    manual, pre = body["backups"]
    assert (manual["kind"], manual["schema_version"], manual["target_schema"]) == ("manual", 3, None)
    assert (pre["kind"], pre["schema_version"], pre["target_schema"]) == ("pre-migration", 2, 3)
    assert manual["created_at"].startswith("2026-11-01T12:00:00")
    assert manual["expires_at"].startswith("2026-12-01T12:00:00")
    assert body["total_size_bytes"] == 3000


# Names from 1.4.0's previews (schemas) next to names with LogShed versions, with "-<n>" suffixes
OLD_PRE = "logshed-backup-pre-v3-to-v4-20261118T093900Z.tar.gz"
OLD_MANUAL = "logshed-backup-manual-v4-20261118T100000Z-2.tar.gz"
NEW_UPGRADE = "logshed-backup-upgrade-1.3-to-1.4.0-beta.1-settings-20261119T080000Z.tar.gz"
NEW_MANUAL = "logshed-backup-manual-1.4.0-20261120T080000Z-3.tar.gz"


async def test_old_and_new_names_list_download_and_delete(env, client):
    for size, name in enumerate((OLD_PRE, OLD_MANUAL, NEW_UPGRADE, NEW_MANUAL), start=1):
        _fake_archive(env, name, size * 100)
    body = (await client.get("/api/system/backups")).json()
    described = [
        (b["filename"], b["kind"], b["from_release"], b["release"], b["schema_version"], b["target_schema"])
        for b in body["backups"]
    ]
    assert described == [
        (NEW_MANUAL, "manual", None, "1.4.0", None, None),
        (NEW_UPGRADE, "pre-migration", "1.3.x", "1.4.0-beta.1", None, None),
        (OLD_MANUAL, "manual", None, "1.4.x", 4, None),
        (OLD_PRE, "pre-migration", "1.3.x", "1.4.x", 3, 4),
    ]
    # The upgrade to 1.4 leaves the logs out; the new name says so, the old one by its schemas
    assert [b["logs_included"] for b in body["backups"]] == [True, False, True, False]
    for name in (OLD_PRE, OLD_MANUAL, NEW_UPGRADE, NEW_MANUAL):
        response = await client.get(f"/api/system/backups/{name}/download")
        assert response.status_code == 200 and len(response.content) > 0
        assert (await client.delete(f"/api/system/backups/{name}")).status_code == 200
    assert (await client.get("/api/system/backups")).json()["backups"] == []


async def test_only_an_upgrade_without_logs_is_settings_only(env, client):
    # 1.2 to 1.3 rewrote the logs, so its backup holds them; so does a new upgrade name without "-settings"
    _fake_archive(env, "logshed-backup-pre-v2-to-v3-20261101T000000Z.tar.gz")
    _fake_archive(env, "logshed-backup-pre-v2-to-v4-20261102T000000Z.tar.gz")
    _fake_archive(env, "logshed-backup-upgrade-1.2-to-1.4.0-20261103T000000Z.tar.gz")
    body = (await client.get("/api/system/backups")).json()
    assert [b["logs_included"] for b in body["backups"]] == [True, True, True]


async def test_create_backup_now_makes_an_archive_while_logs_are_written(env, client):
    stop = threading.Event()
    written = []

    def writer():
        with closing(sqlite3.connect(env, timeout=5)) as conn:
            while not stop.is_set():
                insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw) "
                    "VALUES ('2026-11-01T00:00:00+00:00', '2026-11-01T00:00:00+00:00', '10.0.0.1', 'nas', 'app', 1, 6, 'm', 'r')"
                )
                conn.commit()
                written.append(1)

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        while not written:  # the day file exists before the backup starts, so the archive holds it
            await asyncio.sleep(0.01)
        response = await client.post("/api/system/backups")
        assert response.status_code == 202
        assert response.json()["state"] == "running" and response.json()["stage"] == "copying"
        job = await _finished_job(client)
    finally:
        stop.set()
        thread.join()
    assert job["state"] == "done", job
    assert job["filename"].startswith(f"logshed-backup-manual-{db_backup.name_version()}-") and job["size_bytes"] > 0
    assert written
    archive = db_backup.backups_dir(env) / job["filename"]
    with tarfile.open(archive, "r:gz") as tar:
        assert sorted(tar.getnames()) == ["logs-2026-11-01-UTC.db", "logs.db", "manifest.json"]  # the day file holds the written logs
    listed = (await client.get("/api/system/backups")).json()["backups"]
    assert [b["filename"] for b in listed] == [job["filename"]]
    assert listed[0]["days_until_expiry"] == 30


async def test_create_backup_now_is_refused_during_a_prune(client):
    with operation_guard("prune"):
        response = await client.post("/api/system/backups")
    assert response.status_code == 409
    assert "prune or compaction" in response.json()["detail"]
    assert (await client.get("/api/system/backups/current")).json()["state"] == "idle"


async def test_prune_and_second_backup_are_refused_during_a_backup(client):
    with operation_guard("backup"):
        prune = await client.post("/api/maintenance/prune")
        second = await client.post("/api/system/backups")
    for response in (prune, second):
        assert response.status_code == 409
        assert "backup is in progress" in response.json()["detail"]


async def test_create_backup_now_without_room_gives_the_figures(env, client, monkeypatch):
    monkeypatch.setattr(db_backup.shutil, "disk_usage", lambda p: DiskUsage(50 * GiB, 49 * GiB, 1 * GiB))
    response = await client.post("/api/system/backups")
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "Not enough free space" in detail and "1.0 GiB is free" in detail and "5.0 GiB" in detail
    folder = db_backup.backups_dir(env)
    assert not folder.exists() or list(folder.iterdir()) == []


async def test_a_failed_backup_is_reported_by_the_job(env, client, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(db_backup, "_vacuum_into", fail)
    assert (await client.post("/api/system/backups")).status_code == 202
    job = await _finished_job(client)
    assert job["state"] == "failed" and "No space left on device" in job["error"]
    # The lock is free again
    with operation_guard("prune"):
        pass


async def test_stopping_a_backup_deletes_its_unfinished_files(env, client, monkeypatch):
    started = threading.Event()
    real = db_backup._vacuum_into

    def slow_vacuum(db_path, copy_path, cancel=None):
        started.set()
        assert cancel is not None and cancel.wait(5)
        real(db_path, copy_path, cancel)

    monkeypatch.setattr(db_backup, "_vacuum_into", slow_vacuum)
    assert (await client.post("/api/system/backups")).status_code == 202
    await asyncio.to_thread(started.wait, 5)
    await backups_api.stop_backup_job()
    job = (await client.get("/api/system/backups/current")).json()
    assert job["state"] == "failed" and "shutting down" in job["error"]
    assert list(db_backup.backups_dir(env).glob("*")) == []


async def test_download_returns_the_archive(env, client):
    _fake_archive(env, MANUAL, 1234)
    response = await client.get(f"/api/system/backups/{MANUAL}/download")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/gzip"
    assert MANUAL in response.headers["content-disposition"]
    assert len(response.content) == 1234


@pytest.mark.parametrize(
    "name",
    [
        "..",
        "logs.db",
        ".secret_key",
        "notes.txt",
        MANUAL + ".tmp",
        "logshed-backup-manual-v3-20261101T120000Z.tar.gz.bak",
        "logshed-backup-manual-v3-2026110T120000Z.tar.gz",
        "%2e%2e%2flogs.db",
        "..%2Flogs.db",
    ],
)
async def test_names_outside_the_archive_pattern_are_refused(env, client, name):
    _fake_archive(env, MANUAL)
    (env.parent / "notes.txt").write_text("secret")
    assert (await client.get(f"/api/system/backups/{name}/download")).status_code == 404
    assert (await client.delete(f"/api/system/backups/{name}")).status_code in (404, 405)
    assert env.exists() and (env.parent / "notes.txt").exists()


async def test_a_symlink_with_an_archive_name_is_refused(env, client):
    folder = _folder(env)
    os.symlink(env, folder / MANUAL)
    assert (await client.get(f"/api/system/backups/{MANUAL}/download")).status_code == 404
    assert (await client.delete(f"/api/system/backups/{MANUAL}")).status_code == 404
    assert (await client.get("/api/system/backups")).json()["backups"] == []
    assert env.exists() and (folder / MANUAL).is_symlink()


async def test_delete_removes_one_archive(env, client):
    _fake_archive(env, MANUAL)
    _fake_archive(env, PRE)
    response = await client.delete(f"/api/system/backups/{MANUAL}")
    assert response.status_code == 200
    assert [p.name for p in _folder(env).iterdir()] == [PRE]
    assert (await client.delete(f"/api/system/backups/{MANUAL}")).status_code == 404


async def test_a_backup_and_its_delete_log_under_one_app_name(env, client, caplog):
    # LogShed's own log lines take their app name from the last part of the logger's name
    caplog.set_level("INFO", logger="app")
    assert (await client.post("/api/system/backups")).status_code == 202
    job = await _finished_job(client)
    assert job["state"] == "done", job
    assert (await client.delete(f"/api/system/backups/{job['filename']}")).status_code == 200
    about = [r for r in caplog.records if r.name.startswith("app.") and job["filename"] in r.getMessage()]
    assert len(about) >= 2
    assert {r.name.rsplit(".", 1)[-1] for r in about} == {"backup"}


async def test_storage_overview_counts_the_backups(env, client):
    _fake_archive(env, MANUAL, 1000)
    _fake_archive(env, PRE, 500)
    body = (await client.get("/api/system/storage")).json()
    assert body["backups_size_bytes"] == 1500 and body["backups_count"] == 2


async def test_only_one_retry_runs_when_two_arrive_together():
    calls = []

    async def handler(skip_backup, marker):
        calls.append((skip_backup, marker))
        await asyncio.sleep(0.01)

    lifecycle.set_recovery({"stage": "migration", "from_schema": 3, "target_schema": 4})
    lifecycle.set_retry_handler(handler)
    try:
        results = await asyncio.gather(lifecycle.request_retry(False), lifecycle.request_retry(True))
    finally:
        lifecycle.set_retry_handler(None)
        lifecycle.reset()
    assert sorted(results) == [False, True]
    assert len(calls) == 1 and calls[0][1]["target_schema"] == 4


async def test_a_backup_that_outlives_the_shutdown_wait_stays_cancelled(env, client, monkeypatch):
    started, release = threading.Event(), threading.Event()
    real = db_backup._vacuum_into

    def stubborn(db_path, copy_path, cancel=None):
        started.set()
        release.wait(5)
        real(db_path, copy_path, cancel)

    monkeypatch.setattr(db_backup, "_vacuum_into", stubborn)
    assert (await client.post("/api/system/backups")).status_code == 202
    await asyncio.to_thread(started.wait, 5)
    await backups_api.stop_backup_job(timeout=0.05)
    assert backups_api._cancel.is_set()
    release.set()
    job = await _finished_job(client)
    assert job["state"] == "failed" and "shutting down" in job["error"]
    assert list(db_backup.backups_dir(env).glob("*")) == []
