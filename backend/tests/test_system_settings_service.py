"""The settings service: the writes every module makes to system_settings."""

from pathlib import Path

from app.core.migrations import run_migrations
from app.services.system_settings import clear_setting_if, delete_settings, put_setting, put_settings
from tests.db_helpers import open_db


def _rows(path: Path) -> dict[str, tuple[str, int]]:
    with open_db(path) as conn:
        return {k: (v, e) for k, v, e in conn.execute("SELECT key, value, is_encrypted FROM system_settings")}


def test_put_adds_and_replaces_with_the_encrypted_flag(tmp_path: Path):
    db = tmp_path / "logs.db"
    run_migrations(db)
    with open_db(db) as conn:
        put_setting(conn, "app_url", "https://a.example")
        put_settings(conn, [("ai_api_key_openai", "secret-1", True), ("maintenance_until", "", False)], now="2026-12-01T00:00:00+00:00")
        conn.commit()
    with open_db(db) as conn:
        put_setting(conn, "app_url", "https://b.example")
        # A value stored encrypted and later written plain is no longer marked encrypted
        put_setting(conn, "ai_api_key_openai", "", encrypted=False)
        conn.commit()
    rows = _rows(db)
    assert rows["app_url"] == ("https://b.example", 0)
    assert rows["ai_api_key_openai"] == ("", 0)
    assert rows["maintenance_until"] == ("", 0)


def test_writes_wait_for_the_callers_commit(tmp_path: Path):
    db = tmp_path / "logs.db"
    run_migrations(db)
    with open_db(db) as conn:
        put_setting(conn, "app_url", "https://a.example")
        conn.rollback()
    assert "app_url" not in _rows(db)


def test_delete_and_clear_if(tmp_path: Path):
    db = tmp_path / "logs.db"
    run_migrations(db)
    with open_db(db) as conn:
        put_settings(conn, [("daily_digest_channel_id", "7", False), ("a_key", "x", False), ("b_key", "y", False)])
        conn.commit()
        clear_setting_if(conn, "daily_digest_channel_id", "8")
        conn.commit()
        assert _rows(db)["daily_digest_channel_id"] == ("7", 0)
        clear_setting_if(conn, "daily_digest_channel_id", "7")
        delete_settings(conn, ["a_key", "missing"])
        conn.commit()
    rows = _rows(db)
    assert rows["daily_digest_channel_id"] == ("", 0)
    assert "a_key" not in rows and rows["b_key"] == ("y", 0)
