"""The settings service: the writes every module makes to system_settings."""

import ast
import re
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


APP_DIR = Path(__file__).resolve().parents[1] / "app"
_SETTINGS_WRITE = re.compile(r"\b(INTO|UPDATE|DELETE\s+FROM)\s+system_settings\b", re.IGNORECASE)


def test_only_the_service_and_the_migrations_write_settings():
    """A write elsewhere could skip the settings cache reload that save_settings makes after its commit."""
    allowed = {"services/system_settings.py", "core/migrations.py"}
    offenders = []
    for path in sorted(APP_DIR.rglob("*.py")):
        rel = path.relative_to(APP_DIR).as_posix()
        if rel in allowed:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and _SETTINGS_WRITE.search(node.value):
                offenders.append(f"{rel}: {node.value.strip()[:60]!r}")
    assert offenders == []
