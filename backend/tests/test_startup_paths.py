"""
Start-up paths: Docker hosts seeded from DOCKER_ADDITIONAL_HOSTS when the app starts, and one
cycle of the background model refresh worker.

The lifespan runs for real with Docker collection stubbed out (seeded hosts would otherwise be
contacted), and the model refresh worker runs with its sleeps and provider calls replaced.
"""

import asyncio
import json
import logging
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

import app.main as main_mod
from app.core import pipeline as pipeline_mod
from app.core.config import get_docker_additional_hosts
from app.core.migrations import DatabaseNewerThanAppError, get_connection, run_migrations
from app.core.security import decrypt_value, encrypt_value, get_or_create_master_key, reset_crypto_cache

CLIENT_KEY = "-----BEGIN PRIVATE KEY-----\nMIIBVQIBADANBgkqhkiG9w0BAQEFAASCAT8wggE7AgEAAkEA\n-----END PRIVATE KEY-----"


@pytest.fixture
def startup_env(tmp_path: Path, monkeypatch, free_syslog_port) -> Path:
    pipeline_mod._log_queue = None
    reset_crypto_cache()
    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    monkeypatch.setenv("ENABLE_DOCKER", "false")
    run_migrations(db_file)
    get_or_create_master_key(key_file)
    # The seeded hosts are real network URLs; the collector pool must not contact them
    monkeypatch.setattr(main_mod.DockerCollectorPool, "start", AsyncMock())
    yield db_file
    pipeline_mod._log_queue = None
    reset_crypto_cache()


def _additional_hosts() -> str:
    return json.dumps([
        {
            "name": "nas",
            "url": "tcp://192.168.1.20:2376",
            "source_alias": "nas-docker",
            "tls_enabled": "yes",
            "ca_cert": "CA PEM",
            "client_cert": "CERT PEM",
            "client_key": CLIENT_KEY,
            "exclude_containers": "watchtower, *-backup",
        },
        {"name": "pi", "url": "tcp://socket-proxy.lan:2375", "enabled": "off"},
        "not an object",
        {"name": "no-url"},
        {"url": "tcp://10.0.0.9:2375"},
    ])


def _endpoints(db_file: Path) -> dict[str, sqlite3.Row]:
    conn = get_connection(db_file)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM docker_endpoints").fetchall()
    conn.close()
    return {row["name"]: row for row in rows}


async def _start_and_stop() -> None:
    app = main_mod.create_app.uncached()
    async with main_mod.lifespan(app):
        pass


class TestDockerHostsFromTheEnvironment:

    async def test_hosts_are_created_with_the_client_key_encrypted(self, startup_env, monkeypatch):
        monkeypatch.setenv("DOCKER_ADDITIONAL_HOSTS", _additional_hosts())

        await _start_and_stop()

        rows = _endpoints(startup_env)
        assert {"nas", "pi"} <= set(rows)
        nas, pi = rows["nas"], rows["pi"]
        assert (nas["url"], nas["source_alias"], nas["enabled"], nas["tls_enabled"]) == (
            "tcp://192.168.1.20:2376", "nas-docker", 1, 1
        )
        assert (nas["ca_cert"], nas["client_cert"], nas["exclude_containers"]) == ("CA PEM", "CERT PEM", "watchtower, *-backup")
        assert nas["client_key"] != CLIENT_KEY and "PRIVATE KEY" not in nas["client_key"]
        assert decrypt_value(nas["client_key"]) == CLIENT_KEY
        assert (pi["source_alias"], pi["enabled"], pi["tls_enabled"], pi["client_key"]) == ("docker", 0, 0, None)
        assert "no-url" not in rows

    async def test_a_second_start_does_not_duplicate_or_overwrite_them(self, startup_env, monkeypatch):
        monkeypatch.setenv("DOCKER_ADDITIONAL_HOSTS", _additional_hosts())
        await _start_and_stop()
        conn = get_connection(startup_env)
        conn.execute("UPDATE docker_endpoints SET source_alias = 'renamed-in-ui' WHERE name = 'nas'")
        conn.commit()
        conn.close()

        await _start_and_stop()

        conn = get_connection(startup_env)
        counts = dict(conn.execute("SELECT name, COUNT(*) FROM docker_endpoints GROUP BY name").fetchall())
        conn.close()
        assert counts["nas"] == 1 and counts["pi"] == 1
        assert _endpoints(startup_env)["nas"]["source_alias"] == "renamed-in-ui"

    def test_bad_entries_are_skipped_with_a_warning(self, monkeypatch, caplog):
        monkeypatch.setenv("DOCKER_ADDITIONAL_HOSTS", _additional_hosts())
        caplog.set_level(logging.WARNING, logger="app.core.config")

        hosts = get_docker_additional_hosts()

        assert [h["name"] for h in hosts] == ["nas", "pi"]
        warnings = [r.getMessage() for r in caplog.records]
        assert "DOCKER_ADDITIONAL_HOSTS entry 3 is not a JSON object and is skipped." in warnings
        assert "DOCKER_ADDITIONAL_HOSTS entry 4 has no name or url and is skipped." in warnings
        assert "DOCKER_ADDITIONAL_HOSTS entry 5 has no name or url and is skipped." in warnings

    @pytest.mark.parametrize("raw, message", [
        ("{not json", "Invalid JSON in DOCKER_ADDITIONAL_HOSTS"),
        ('{"name": "nas", "url": "tcp://nas:2375"}', "must be a JSON array of objects"),
    ])
    def test_a_value_that_is_not_a_json_array_is_ignored_with_a_warning(self, monkeypatch, caplog, raw, message):
        monkeypatch.setenv("DOCKER_ADDITIONAL_HOSTS", raw)
        caplog.set_level(logging.WARNING, logger="app.core.config")
        assert get_docker_additional_hosts() == []
        assert any(message in r.getMessage() for r in caplog.records)


def _store_settings(db_file: Path, values: dict[str, tuple[str, bool]]) -> None:
    conn = get_connection(db_file)
    for key, (value, encrypted) in values.items():
        conn.execute(
            "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES (?, ?, datetime('now'), ?)",
            (key, encrypt_value(value) if encrypted else value, 1 if encrypted else 0),
        )
    conn.commit()
    conn.close()


def _one_cycle_sleeps() -> tuple[list[float], object]:
    """A stand-in for the worker's sleeps: the start-up wait returns at once and the 12-hour wait ends the loop."""
    waits: list[float] = []

    async def _sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) > 1:
            raise asyncio.CancelledError

    return waits, _sleep


class TestDatabaseNewerThanApp:
    async def test_start_up_fails_with_the_message_and_starts_nothing(self, startup_env, monkeypatch, caplog):
        conn = sqlite3.connect(str(startup_env))
        conn.execute("PRAGMA user_version = 99")
        conn.close()
        before = startup_env.read_bytes()
        master_key = Mock()
        queue_consumer = Mock()
        syslog_server = Mock()
        monkeypatch.setattr(main_mod, "get_or_create_master_key", master_key)
        monkeypatch.setattr(main_mod, "QueueConsumer", queue_consumer)
        monkeypatch.setattr(main_mod, "SyslogServer", syslog_server)

        with caplog.at_level(logging.ERROR, logger="app.main"):
            with pytest.raises(DatabaseNewerThanAppError):
                await _start_and_stop()

        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR and r.name == "app.main"]
        assert len(errors) == 1
        assert str(startup_env) in errors[0] and "schema 99" in errors[0]
        assert "/configuration/upgrading#going-back-to-an-older-version" in errors[0]
        master_key.assert_not_called()
        queue_consumer.assert_not_called()
        syslog_server.assert_not_called()
        assert startup_env.read_bytes() == before


class TestDataFolderFileSystem:
    """The file system warning comes first at every start, before the database is opened."""

    def _start_failing(self, startup_env, monkeypatch, mountinfo_line: str) -> None:
        info = startup_env.parent / "mountinfo"
        info.write_text("22 1 0:21 / / rw - overlay overlay rw\n" + mountinfo_line + "\n")
        monkeypatch.setattr(main_mod.data_filesystem, "MOUNTINFO", info)
        # A database too new for this version stops start-up right after the check
        conn = sqlite3.connect(str(startup_env))
        conn.execute("PRAGMA user_version = 99")
        conn.close()

    async def test_a_user_share_logs_the_warning_even_when_start_up_then_fails(self, startup_env, monkeypatch, caplog):
        self._start_failing(startup_env, monkeypatch, f"1235 22 0:50 /appdata/logshed {startup_env.parent} rw - fuse.shfs shfs rw")
        with caplog.at_level(logging.WARNING, logger="app"):
            with pytest.raises(DatabaseNewerThanAppError):
                await _start_and_stop()
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings == [
            f"The data folder {startup_env.parent} is on a fuse.shfs file system (an Unraid user share under /mnt/user). "
            "SQLite can corrupt its database on network and FUSE file systems: "
            f"map {startup_env.parent} to /mnt/cache/appdata/logshed or another local disk. See https://docs.logshed.dev/configuration/data-folder"
        ]

    async def test_a_local_disk_logs_no_warning(self, startup_env, monkeypatch, caplog):
        self._start_failing(startup_env, monkeypatch, f"1234 22 0:45 /appdata/logshed {startup_env.parent} rw - xfs /dev/sdb1 rw")
        with caplog.at_level(logging.WARNING, logger="app"):
            with pytest.raises(DatabaseNewerThanAppError):
                await _start_and_stop()
        assert [r for r in caplog.records if r.levelno == logging.WARNING] == []

    async def test_a_full_start_logs_it_again_once_the_stored_log_is_attached(self, startup_env, monkeypatch, caplog):
        info = startup_env.parent / "mountinfo"
        info.write_text(f"22 1 0:21 / / rw - overlay overlay rw\n1236 22 0:60 / {startup_env.parent} rw - nfs4 nas:/x rw\n")
        monkeypatch.setattr(main_mod.data_filesystem, "MOUNTINFO", info)
        with caplog.at_level(logging.INFO, logger="app"):
            await _start_and_stop()
        messages = [r.getMessage() for r in caplog.records]
        warnings = [i for i, m in enumerate(messages) if m.startswith(f"The data folder {startup_env.parent} is on a network share (nfs4).")]
        attached = next(i for i, m in enumerate(messages) if m.startswith("InternalLogHandler attached"))
        assert len(warnings) == 2
        assert warnings[0] < attached < warnings[1]
