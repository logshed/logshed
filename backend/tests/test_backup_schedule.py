"""
Tests for scheduled database backups: due-time logic, settings-only and full archives,
keep-last-N retention, space floor, operation guard, API endpoints, config transfer and worker.
"""

import collections
import datetime
import tarfile
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app import cli
from app.core import backup as db_backup
from app.core import day_files
from app.core.migrations import run_migrations
from app.core.rate_limiter import login_rate_limiter
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.main import create_app
from app.models import BackupScheduleUpdateRequest
from app.services import backup_scheduler, config_transfer, day_store, log_store
from app.services.log_query import LogFilter
from app.services.operation_guard import operation_guard
from app.services.system_settings import put_setting
from tests.db_helpers import open_db

DiskUsage = collections.namedtuple("DiskUsage", "total used free")
GiB = 1024**3
_UTC = datetime.timezone.utc


@pytest.fixture(autouse=True)
def backup_schedule_env(tmp_path: Path, monkeypatch):
    login_rate_limiter.reset()
    reset_crypto_cache()
    day_store.forget_connections()
    day_store.forget_id_blocks()

    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    monkeypatch.setattr(db_backup.shutil, "disk_usage", lambda p: DiskUsage(100 * GiB, 10 * GiB, 90 * GiB))

    run_migrations(db_file)
    get_or_create_master_key(key_file)

    yield db_file

    day_store.forget_connections()
    day_store.forget_id_blocks()
    login_rate_limiter.reset()
    reset_crypto_cache()


@pytest_asyncio.fixture
async def client():
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac


@pytest.fixture
def auth_headers():
    token = create_session_token(user_id=1)
    return {
        "Cookie": f"{SESSION_COOKIE_NAME}={token}",
        "x-requested-with": "XMLHttpRequest",
    }


def _write_day_log(db_file: Path, day: str, message: str) -> None:
    ts = datetime.datetime.fromisoformat(day).replace(hour=12, tzinfo=_UTC).isoformat()
    with open_db(db_file) as conn:
        log_store.insert_rows(
            conn,
            [
                {
                    "timestamp": ts,
                    "received_at": ts,
                    "source_ip": "10.0.0.1",
                    "source_alias": "nas",
                    "app_name": "kernel",
                    "facility": 1,
                    "severity": 6,
                    "message": message,
                    "raw": message,
                }
            ],
        )
        conn.commit()


class TestIsBackupDue:
    def test_disabled_is_never_due(self):
        rows = {"backup_schedule_enabled": "false", "backup_schedule_frequency": "daily", "backup_schedule_time": "03:00"}
        assert not backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 3, 10, 0, tzinfo=_UTC))

    def test_daily_waits_for_slot_and_respects_armed_and_last_run(self):
        tz = ZoneInfo("Europe/London")
        rows = {
            "backup_schedule_enabled": "true",
            "backup_schedule_frequency": "daily",
            "backup_schedule_time": "03:00",
        }
        # Before today's time
        assert not backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 3, 2, 59, tzinfo=tz))
        # At scheduled time
        assert backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 3, 3, 0, tzinfo=tz))
        # Armed after today's slot: waits for tomorrow
        rows["backup_schedule_armed_at"] = datetime.datetime(2026, 12, 3, 9, 0, tzinfo=tz).isoformat()
        assert not backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 3, 10, 0, tzinfo=tz))
        assert backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 4, 3, 5, tzinfo=tz))
        # Already ran today
        rows["backup_schedule_last_run"] = datetime.datetime(2026, 12, 4, 3, 5, tzinfo=tz).isoformat()
        assert not backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 4, 15, 0, tzinfo=tz))
        # Next day due again
        assert backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 5, 3, 0, tzinfo=tz))

    def test_weekly_schedule_and_missed_slot_catchup(self):
        # 2026-12-06 is Sunday (day_of_week = 0)
        rows = {
            "backup_schedule_enabled": "true",
            "backup_schedule_frequency": "weekly",
            "backup_schedule_day_of_week": "0",
            "backup_schedule_time": "03:00",
            # Armed on Wednesday 2026-12-02: must wait until Sunday 2026-12-06 03:00
            "backup_schedule_armed_at": "2026-12-02T10:00:00+00:00",
        }
        assert not backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 5, 23, 59, tzinfo=_UTC))
        assert not backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 6, 2, 59, tzinfo=_UTC))
        assert backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 6, 3, 0, tzinfo=_UTC))
        # Missed Sunday while down: catches up Monday morning
        assert backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 7, 8, 0, tzinfo=_UTC))
        # Once run on Monday, waits until next Sunday
        rows["backup_schedule_last_run"] = "2026-12-07T08:00:00+00:00"
        assert not backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 12, 23, 0, tzinfo=_UTC))
        assert backup_scheduler.is_backup_due(rows, datetime.datetime(2026, 12, 13, 3, 0, tzinfo=_UTC))


class TestRunScheduledBackup:
    @pytest.mark.asyncio
    async def test_settings_only_scheduled_backup_and_restore(self, backup_schedule_env: Path):
        _write_day_log(backup_schedule_env, "2026-12-01", "hello log")
        with open_db(backup_schedule_env) as conn:
            put_setting(conn, "app_url", "https://logs.example.test")
            backup_scheduler.save_backup_schedule(
                conn,
                BackupScheduleUpdateRequest(enabled=True, include_logs=False, keep_count=4),
            )

        res = await backup_scheduler.run_scheduled_backup(backup_schedule_env)
        assert res["status"] == "ok"
        assert "-settings-" in res["filename"]

        folder = db_backup.backups_dir(backup_schedule_env)
        archive = folder / res["filename"]
        assert archive.exists()
        with tarfile.open(archive) as tar:
            assert tar.getnames() == ["logs.db", "manifest.json"]

        # Modify setting and restore from the settings-only scheduled archive
        with open_db(backup_schedule_env) as conn:
            put_setting(conn, "app_url", "https://changed.example.test")
            conn.commit()

        assert cli.restore_database(str(archive), str(backup_schedule_env)) == 0
        with open_db(backup_schedule_env) as conn:
            row = conn.execute("SELECT value FROM system_settings WHERE key = 'app_url'").fetchone()
            assert row[0] == "https://logs.example.test"
            # Catalogue is clean (no dangling day files) and search works returning no logs
            assert conn.execute("SELECT COUNT(*) FROM log_files WHERE day != 'legacy'").fetchone()[0] == 0
            _, rows = log_store.search(conn, LogFilter(), fetch=10, count_limit=10)
            assert rows == []

    @pytest.mark.asyncio
    async def test_opt_in_include_logs_archives_day_files(self, backup_schedule_env: Path):
        _write_day_log(backup_schedule_env, "2026-12-01", "important event")
        with open_db(backup_schedule_env) as conn:
            backup_scheduler.save_backup_schedule(
                conn,
                BackupScheduleUpdateRequest(enabled=True, include_logs=True, keep_count=4),
            )

        res = await backup_scheduler.run_scheduled_backup(backup_schedule_env)
        assert res["status"] == "ok"
        assert "-settings-" not in res["filename"]

        archive = db_backup.backups_dir(backup_schedule_env) / res["filename"]
        with tarfile.open(archive) as tar:
            names = tar.getnames()
        assert day_files.file_name("2026-12-01") in names
        assert "logs.db" in names

    @pytest.mark.asyncio
    async def test_keep_last_n_prunes_only_scheduled_and_age_expiry_skips_scheduled(self, backup_schedule_env: Path):
        folder = db_backup.backups_dir(backup_schedule_env)
        # One manual backup and two older scheduled ones. Dated from today, because create_backup
        # also deletes expired backups by the real clock
        today = datetime.datetime.now(_UTC).replace(microsecond=0)
        manual = db_backup.create_backup(
            backup_schedule_env,
            kind=db_backup.manual_kind(),
            schema_version=5,
            method=db_backup.METHOD_WITHOUT_LOGS,
            now=today - datetime.timedelta(days=10),
        )
        s1 = db_backup.create_backup(
            backup_schedule_env,
            kind=db_backup.scheduled_kind(without_logs=True),
            schema_version=5,
            method=db_backup.METHOD_WITHOUT_LOGS,
            now=today - datetime.timedelta(days=90),
        )
        s2 = db_backup.create_backup(
            backup_schedule_env,
            kind=db_backup.scheduled_kind(without_logs=True),
            schema_version=5,
            method=db_backup.METHOD_WITHOUT_LOGS,
            now=today - datetime.timedelta(days=60),
        )

        # Age expiry (> 30 days) must NOT delete scheduled backups s1/s2
        deleted_age, _ = db_backup.prune_backups(folder, now=today.timestamp())
        assert deleted_age == 0
        assert s1.path.exists() and s2.path.exists() and manual.path.exists()

        # Run a scheduled backup with keep_count=2: s1 is pruned, s2 + new + manual remain
        with open_db(backup_schedule_env) as conn:
            backup_scheduler.save_backup_schedule(
                conn,
                BackupScheduleUpdateRequest(enabled=True, include_logs=False, keep_count=2),
            )
        res = await backup_scheduler.run_scheduled_backup(backup_schedule_env)
        assert res["status"] == "ok"
        assert res["pruned"] == 1
        assert not s1.path.exists()
        assert s2.path.exists()
        assert (folder / res["filename"]).exists()
        assert manual.path.exists()

    @pytest.mark.asyncio
    async def test_space_error_records_failed_status(self, backup_schedule_env: Path, monkeypatch):
        with open_db(backup_schedule_env) as conn:
            backup_scheduler.save_backup_schedule(
                conn,
                BackupScheduleUpdateRequest(enabled=True, include_logs=False, keep_count=4),
            )
        monkeypatch.setattr(db_backup.shutil, "disk_usage", lambda p: DiskUsage(10 * GiB, 9 * GiB, 1024))

        res = await backup_scheduler.run_scheduled_backup(backup_schedule_env)
        assert res["status"] == "failed"
        assert "Not enough free space" in res["error"]

        with open_db(backup_schedule_env) as conn:
            sched = backup_scheduler.read_backup_schedule(conn)
        assert sched.last_status == "failed"
        assert sched.last_run is not None
        assert "Not enough free space" in (sched.last_error or "")

    @pytest.mark.asyncio
    async def test_a_failed_prune_still_records_the_backup(self, backup_schedule_env: Path, monkeypatch):
        with open_db(backup_schedule_env) as conn:
            backup_scheduler.save_backup_schedule(
                conn,
                BackupScheduleUpdateRequest(enabled=True, include_logs=False, keep_count=4),
            )

        def broken_prune(folder, keep_count):
            raise OSError("Permission denied")

        monkeypatch.setattr(db_backup, "prune_scheduled_backups", broken_prune)
        res = await backup_scheduler.run_scheduled_backup(backup_schedule_env)
        assert res["status"] == "ok" and res["pruned"] == 0
        with open_db(backup_schedule_env) as conn:
            sched = backup_scheduler.read_backup_schedule(conn)
            due = backup_scheduler.is_backup_due(backup_scheduler._read_schedule_rows(conn))
        assert sched.last_status == "ok" and sched.last_run is not None
        # Recorded, so not due again at once
        assert not due

    @pytest.mark.asyncio
    async def test_an_unexpected_error_is_recorded_as_failed(self, backup_schedule_env: Path, monkeypatch):
        with open_db(backup_schedule_env) as conn:
            backup_scheduler.save_backup_schedule(
                conn,
                BackupScheduleUpdateRequest(enabled=True, include_logs=False, keep_count=4),
            )

        def broken_backup(*args, **kwargs):
            raise ValueError("unexpected")

        monkeypatch.setattr(db_backup, "create_backup", broken_backup)
        res = await backup_scheduler.run_scheduled_backup(backup_schedule_env)
        assert res == {"status": "failed", "error": "unexpected"}
        with open_db(backup_schedule_env) as conn:
            sched = backup_scheduler.read_backup_schedule(conn)
        assert sched.last_status == "failed" and sched.last_run is not None

    @pytest.mark.asyncio
    async def test_deferred_when_operation_guard_is_busy(self, backup_schedule_env: Path):
        with open_db(backup_schedule_env) as conn:
            backup_scheduler.save_backup_schedule(
                conn,
                BackupScheduleUpdateRequest(enabled=True, include_logs=False, keep_count=4),
            )
        with operation_guard("prune"):
            res = await backup_scheduler.run_scheduled_backup(backup_schedule_env)
        assert res["status"] == "busy"
        with open_db(backup_schedule_env) as conn:
            sched = backup_scheduler.read_backup_schedule(conn)
        assert sched.last_run is None
        assert sched.last_status is None


class TestBackupScheduleApiAndConfig:
    @pytest.mark.asyncio
    async def test_get_and_put_schedule_and_list_scheduled_archive(
        self, client: AsyncClient, auth_headers: dict, backup_schedule_env: Path
    ):
        res = await client.get("/api/system/backups/schedule", headers=auth_headers)
        assert res.status_code == 200
        assert res.json() == {
            "enabled": False,
            "frequency": "weekly",
            "day_of_week": 0,
            "schedule_time": "03:00",
            "keep_count": 4,
            "include_logs": False,
            "last_run": None,
            "last_status": None,
            "last_error": None,
            "last_filename": None,
        }

        put = await client.put(
            "/api/system/backups/schedule",
            headers=auth_headers,
            json={
                "enabled": True,
                "frequency": "daily",
                "day_of_week": 3,
                "schedule_time": "04:30",
                "keep_count": 7,
                "include_logs": True,
            },
        )
        assert put.status_code == 200
        body = put.json()
        assert body["enabled"] is True
        assert body["frequency"] == "daily"
        assert body["schedule_time"] == "04:30"
        assert body["keep_count"] == 7
        assert body["include_logs"] is True

        # Create a scheduled archive and confirm /api/system/backups lists it with null expiry
        db_backup.create_backup(
            backup_schedule_env,
            kind=db_backup.scheduled_kind(without_logs=True),
            schema_version=5,
            method=db_backup.METHOD_WITHOUT_LOGS,
        )
        listing = await client.get("/api/system/backups", headers=auth_headers)
        assert listing.status_code == 200
        items = listing.json()["backups"]
        assert len(items) == 1
        assert items[0]["kind"] == "scheduled"
        assert items[0]["logs_included"] is False
        assert items[0]["expires_at"] is None
        assert items[0]["days_until_expiry"] is None

    @pytest.mark.asyncio
    async def test_schedule_validation_auth_and_csrf(self, client: AsyncClient, auth_headers: dict):
        # Unauthenticated
        assert (await client.get("/api/system/backups/schedule")).status_code == 401
        assert (
            await client.put(
                "/api/system/backups/schedule",
                headers={"x-requested-with": "XMLHttpRequest"},
                json={"enabled": True},
            )
        ).status_code == 401

        # Missing CSRF header
        token = create_session_token(user_id=1)
        assert (
            await client.put(
                "/api/system/backups/schedule",
                headers={"Cookie": f"{SESSION_COOKIE_NAME}={token}"},
                json={"enabled": True},
            )
        ).status_code == 403

        # Validation errors
        bad_time = await client.put(
            "/api/system/backups/schedule",
            headers=auth_headers,
            json={"enabled": True, "schedule_time": "25:00"},
        )
        assert bad_time.status_code == 422

        bad_keep = await client.put(
            "/api/system/backups/schedule",
            headers=auth_headers,
            json={"enabled": True, "keep_count": 0},
        )
        assert bad_keep.status_code == 422

    @pytest.mark.asyncio
    async def test_config_export_and_import_preserve_backup_schedule(
        self, client: AsyncClient, auth_headers: dict, backup_schedule_env: Path
    ):
        with open_db(backup_schedule_env) as conn:
            backup_scheduler.save_backup_schedule(
                conn,
                BackupScheduleUpdateRequest(
                    enabled=True,
                    frequency="daily",
                    day_of_week=2,
                    schedule_time="02:15",
                    keep_count=6,
                    include_logs=True,
                ),
            )
            doc, _ = config_transfer.build_export(conn, include_secrets=False, app_version="1.5.0")

        settings = doc["sections"]["settings"]
        assert settings["backup_schedule_enabled"] is True
        assert settings["backup_schedule_frequency"] == "daily"
        assert settings["backup_schedule_time"] == "02:15"
        assert settings["backup_schedule_keep_count"] == 6
        assert settings["backup_schedule_include_logs"] is True

        # Reset schedule, then import the exported config via API
        with open_db(backup_schedule_env) as conn:
            backup_scheduler.save_backup_schedule(conn, BackupScheduleUpdateRequest(enabled=False))

        imp = await client.post(
            "/api/config/import",
            headers=auth_headers,
            json={"file": doc, "sections": ["settings"]},
        )
        assert imp.status_code == 200
        with open_db(backup_schedule_env) as conn:
            restored = backup_scheduler.read_backup_schedule(conn)
        assert restored.enabled is True
        assert restored.frequency == "daily"
        assert restored.schedule_time == "02:15"
        assert restored.keep_count == 6
        assert restored.include_logs is True

    @pytest.mark.asyncio
    async def test_config_import_invalid_schedule_does_not_partially_apply_other_settings(
        self, client: AsyncClient, auth_headers: dict, backup_schedule_env: Path
    ):
        with open_db(backup_schedule_env) as conn:
            put_setting(conn, "app_url", "https://keep-me.example.test")
            conn.commit()

        doc = {
            "format": "logshed-config",
            "version": 1,
            "logshed_version": "1.5.0",
            "exported_at": "2026-12-03T00:00:00+00:00",
            "secrets_included": False,
            "sections": {
                "settings": {
                    "app_url": "https://should-not-apply.example.test",
                    "backup_schedule_enabled": True,
                    "backup_schedule_time": "99:99",
                }
            },
        }
        imp = await client.post(
            "/api/config/import",
            headers=auth_headers,
            json={"file": doc, "sections": ["settings"]},
        )
        assert imp.status_code == 200
        sections = imp.json()["sections"]
        assert sections[0]["failed"]
        with open_db(backup_schedule_env) as conn:
            row = conn.execute("SELECT value FROM system_settings WHERE key = 'app_url'").fetchone()
            assert row[0] == "https://keep-me.example.test"

    @pytest.mark.asyncio
    async def test_config_import_with_only_backup_schedule_keys_applies_and_wakes_worker(
        self, client: AsyncClient, auth_headers: dict, backup_schedule_env: Path
    ):
        doc = {
            "format": "logshed-config",
            "version": 1,
            "logshed_version": "1.5.0",
            "exported_at": "2026-12-03T00:00:00+00:00",
            "secrets_included": False,
            "sections": {
                "settings": {
                    "backup_schedule_enabled": True,
                    "backup_schedule_frequency": "daily",
                    "backup_schedule_time": "05:45",
                    "backup_schedule_keep_count": 3,
                }
            },
        }
        fake_worker = mock.MagicMock()
        with mock.patch("app.main.get_backup_schedule_worker", return_value=fake_worker):
            imp = await client.post(
                "/api/config/import",
                headers=auth_headers,
                json={"file": doc, "sections": ["settings"]},
            )
        assert imp.status_code == 200
        assert not imp.json()["sections"][0]["failed"]
        fake_worker.wake.assert_called_once()
        with open_db(backup_schedule_env) as conn:
            sched = backup_scheduler.read_backup_schedule(conn)
        assert sched.enabled is True
        assert sched.frequency == "daily"
        assert sched.schedule_time == "05:45"
        assert sched.keep_count == 3


@pytest.mark.asyncio
async def test_worker_runs_when_due_and_stops_cleanly(backup_schedule_env: Path):
    import asyncio
    from tests.wait_helpers import wait_until

    worker = backup_scheduler.BackupScheduleWorker(backup_schedule_env)
    worker.CHECK_INTERVAL = 0.05

    with open_db(backup_schedule_env) as conn:
        backup_scheduler.save_backup_schedule(
            conn,
            BackupScheduleUpdateRequest(enabled=True, frequency="daily", schedule_time="00:00", keep_count=2),
            now_iso="2020-01-01T00:00:00+00:00",
        )

    with mock.patch.object(backup_scheduler, "is_backup_due", side_effect=[True, False, False, False]):
        task = asyncio.create_task(worker.run())
        try:
            await wait_until(
                lambda: bool(db_backup.list_backups(db_backup.backups_dir(backup_schedule_env))),
                timeout=5.0,
            )
        finally:
            await worker.stop()
            await asyncio.wait_for(task, timeout=5.0)

    archives = db_backup.list_backups(db_backup.backups_dir(backup_schedule_env))
    assert len(archives) == 1
    assert archives[0].kind == "scheduled"


@pytest.mark.asyncio
async def test_worker_waits_after_a_run_it_could_not_record(backup_schedule_env: Path, monkeypatch):
    import asyncio
    from tests.wait_helpers import stays_true, wait_until

    worker = backup_scheduler.BackupScheduleWorker(backup_schedule_env)
    worker.CHECK_INTERVAL = 0.02
    worker.ERROR_BACKOFF = 0.01
    runs: list[int] = []

    async def unrecorded_run(db_path, cancel=None):
        runs.append(1)
        raise RuntimeError("database is locked")

    monkeypatch.setattr(backup_scheduler, "run_scheduled_backup", unrecorded_run)
    with mock.patch.object(backup_scheduler, "is_backup_due", return_value=True):
        task = asyncio.create_task(worker.run())
        try:
            await wait_until(lambda: len(runs) == 1, timeout=5.0)
            # Still due, but no second backup within the hold
            await stays_true(lambda: len(runs) == 1, seconds=0.3)
            # A schedule change wakes the worker and ends the hold
            worker.wake()
            await wait_until(lambda: len(runs) >= 2, timeout=5.0)
        finally:
            await worker.stop()
            await asyncio.wait_for(task, timeout=5.0)
