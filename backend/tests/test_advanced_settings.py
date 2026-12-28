"""
Tests for Advanced System Settings:
- Resolution: a valid environment variable, else the stored value, else the default
- Silent legacy aliases (TRUST_DOCKER_NETWORKS, app_url, the pre-2.0.0 LOGSHED_ names), invalid values and startup warnings
- In-memory settings cache and invalidation
- API endpoints (GET /api/settings, POST /api/settings)
- Strict validation rules (timeouts, budgets, URLs, CIDRs)
- Dynamic worker and subsystem dispatch (SyslogServer, DockerTailer, Notifier, AlertEvaluator, Auth)
"""

import logging
from unittest.mock import MagicMock, patch
from pathlib import Path
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import pipeline as pipeline_mod
from app.core.pipeline import KeyedMultilineAssembler
from app.core.config import (
    SETTING_SPECS,
    SETTINGS_BY_KEY,
    env_overrides,
    invalidate_settings_cache,
    refresh_settings_cache,
    get_cached_setting,
    resolve_setting,
    resolve_all_system_settings,
    warn_env_overrides,
)
from app.core.migrations import MIGRATIONS, get_connection, run_migrations
from app.core.rate_limiter import login_rate_limiter
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    decrypt_value,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.core.sse import sse_manager
from app.main import create_app
from app.services.ai_engine import AiAnalysisResult
from app.services.notifier import validate_notification_url
from app.services.alert_evaluator import AlertEvaluator
from app.collectors.syslog import SyslogServer
from app.collectors.docker_collector import DockerTailer
from tests.db_helpers import open_db


@pytest.fixture(autouse=True)
def reset_advanced_settings_env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()
    invalidate_settings_cache()

    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)

    # Clear relevant env vars
    env_keys = [
        "LOGSHED_AI_TIMEOUT",
        "LOGSHED_AI_THINKING_BUDGET",
        "LOGSHED_AI_THINKING_LEVEL",
        "APP_URL",
        "app_url",
        "ALLOW_PRIVATE_NOTIFICATION_TARGETS",
        "ENABLE_DOCKER",
        "DOCKER_EXCLUDE_CONTAINERS",
        "DOCKER_SOURCE_ALIAS",
        "TRUSTED_PROXIES",
        "TRUST_DOCKER_PROXIES",
        "TRUST_DOCKER_NETWORKS",
        "TRUST_DOCKER_GATEWAY",
        "COOKIE_SECURE",
        "SYSLOG_MAX_TCP_CONNECTIONS",
        "SYSLOG_TCP_INACTIVITY_TIMEOUT",
    ]
    for spec in SETTING_SPECS:
        env_keys += [spec.env_var, *spec.aliases]
    for k in env_keys:
        monkeypatch.delenv(k, raising=False)

    run_migrations(db_file)
    get_or_create_master_key(key_file)

    yield

    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    login_rate_limiter.reset()
    invalidate_settings_cache()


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


# ===================================================================
# 1. Resolution, Legacy Aliases and Startup Warnings
# ===================================================================

class TestEnvironmentWins:
    """One rule for every registered setting: a valid environment value, else the stored value, else the default."""

    # key: (environment text, its value, stored text, its value)
    CASES = {
        "internal_log_level": ("debug", "DEBUG", "ERROR", "ERROR"),
        "ai_timeout": ("60", 60.0, "90.5", 90.5),
        "app_url": ("https://env.example.com/", "https://env.example.com", "https://db.example.com", "https://db.example.com"),
        "allow_private_notification_targets": ("false", False, "0", False),
        "trusted_proxies": ("10.0.0.1", "10.0.0.1", "10.0.0.2", "10.0.0.2"),
        "trust_docker_proxies": ("yes", True, "1", True),
        "cookie_secure": ("true", True, "0", False),
        "syslog_max_tcp_connections": ("500", 500, "300", 300),
        "syslog_max_tcp_connections_per_ip": ("40", 40, "5", 5),
        "syslog_tcp_inactivity_timeout": ("30", 30.0, "15.5", 15.5),
        "enable_mcp": ("on", True, "0", False),
        "backup_before_migration": ("false", False, "1", True),
        "retention_days": ("60", 60, "7", 7),
        "oidc_issuer_url": ("https://idp.env", "https://idp.env", "https://idp.db", "https://idp.db"),
        "oidc_client_id": ("env-client", "env-client", "db-client", "db-client"),
        "oidc_client_secret": ("env-secret", "env-secret", "db-secret", "db-secret"),
        "oidc_scopes": ("openid", "openid", "openid email", "openid email"),
        "oidc_provider_name": ("Env IdP", "Env IdP", "Db IdP", "Db IdP"),
        "oidc_allowed_groups": ("admins", "admins", "ops", "ops"),
        "oidc_groups_claim": ("roles", "roles", "groups", "groups"),
        "oidc_disable_password_login": ("false", False, "1", True),
        "oidc_auto_redirect": ("true", True, "0", False),
    }

    def test_every_registered_setting_has_a_case(self):
        assert set(self.CASES) == set(SETTINGS_BY_KEY)

    @pytest.mark.parametrize("key", sorted(CASES))
    def test_precedence(self, key: str, monkeypatch: pytest.MonkeyPatch):
        env_text, env_value, stored_text, stored_value = self.CASES[key]
        spec = SETTINGS_BY_KEY[key]
        assert resolve_setting({}, key) == spec.default
        assert resolve_setting({key: stored_text}, key) == stored_value
        assert env_overrides() == {}
        monkeypatch.setenv(spec.env_var, env_text)
        assert resolve_setting({}, key) == env_value
        assert resolve_setting({key: stored_text}, key) == env_value
        assert env_overrides() == {key: spec.env_var}

    @pytest.mark.parametrize(
        "key,alias,text,value",
        [
            ("trust_docker_proxies", "TRUST_DOCKER_NETWORKS", "true", True),
            ("trust_docker_proxies", "TRUST_DOCKER_GATEWAY", "1", True),
            ("app_url", "app_url", "https://alias.example.com", "https://alias.example.com"),
            # the names before 2.0.0 dropped the LOGSHED_ prefix
            ("internal_log_level", "LOGSHED_INTERNAL_LOG_LEVEL", "error", "ERROR"),
            ("ai_timeout", "LOGSHED_AI_TIMEOUT", "12", 12.0),
            ("enable_mcp", "LOGSHED_ENABLE_MCP", "true", True),
        ],
    )
    def test_silent_legacy_aliases_win_and_lock_under_their_own_name(self, key, alias, text, value, monkeypatch):
        monkeypatch.setenv(alias, text)
        assert resolve_setting({key: "0" if isinstance(value, bool) else "https://db.example.com"}, key) == value
        assert env_overrides() == {key: alias}

    def test_the_unprefixed_name_comes_before_the_logshed_one(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("INTERNAL_LOG_LEVEL", "debug")
        monkeypatch.setenv("LOGSHED_INTERNAL_LOG_LEVEL", "error")
        assert resolve_setting({}, "internal_log_level") == "DEBUG"
        assert env_overrides() == {"internal_log_level": "INTERNAL_LOG_LEVEL"}

    def test_the_documented_name_comes_before_an_alias(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("TRUST_DOCKER_PROXIES", "false")
        monkeypatch.setenv("TRUST_DOCKER_NETWORKS", "true")
        assert resolve_setting({}, "trust_docker_proxies") is False
        assert env_overrides() == {"trust_docker_proxies": "TRUST_DOCKER_PROXIES"}

    @pytest.mark.parametrize(
        "key,bad",
        [
            ("cookie_secure", "maybe"),
            ("ai_timeout", "0"),
            ("syslog_max_tcp_connections", "0"),
            ("syslog_max_tcp_connections_per_ip", "zero"),
            ("retention_days", "-5"),
            ("internal_log_level", "LOUD"),
            ("syslog_tcp_inactivity_timeout", "-1"),
            # values no limit can stand for
            ("ai_timeout", "inf"),
            ("ai_timeout", "nan"),
            ("syslog_tcp_inactivity_timeout", "inf"),
            ("syslog_tcp_inactivity_timeout", "nan"),
            ("internal_log_level", "99999"),
            ("internal_log_level", "15"),
        ],
    )
    def test_an_invalid_value_is_ignored_and_does_not_lock(self, key, bad, monkeypatch, caplog):
        env_text, env_value, stored_text, stored_value = self.CASES[key]
        spec = SETTINGS_BY_KEY[key]
        monkeypatch.setenv(spec.env_var, bad)
        assert resolve_setting({key: stored_text}, key) == stored_value
        assert resolve_setting({}, key) == spec.default
        assert key not in env_overrides()
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({key: stored_text})
        assert f"{spec.env_var} is set to a value LogShed cannot use ({bad!r})" in caplog.text

    @pytest.mark.parametrize(
        "key,text,value",
        [
            ("retention_days", "36500", 36500),
            ("retention_days", "30", 30),
            ("ai_timeout", "3600", 3600.0),
            ("syslog_tcp_inactivity_timeout", "86400", 86400.0),
            ("syslog_tcp_inactivity_timeout", "0", 0.0),
            ("internal_log_level", "10", "DEBUG"),
            ("internal_log_level", "20", "INFO"),
            ("internal_log_level", "50", "CRITICAL"),
            ("internal_log_level", "disabled", "DISABLED"),
        ],
    )
    def test_the_limits_and_the_standard_level_numbers_still_lock(self, key, text, value, monkeypatch):
        monkeypatch.setenv(SETTINGS_BY_KEY[key].env_var, text)
        assert resolve_setting({}, key) == value
        assert env_overrides() == {key: SETTINGS_BY_KEY[key].env_var}

    @pytest.mark.parametrize(
        "key,text,value",
        [
            ("retention_days", "99999", 36500),
            ("retention_days", "1000000", 36500),
            ("ai_timeout", "7200", 3600.0),
            ("ai_timeout", "1e10", 3600.0),
            ("syslog_tcp_inactivity_timeout", "86401", 86400.0),
        ],
    )
    def test_a_variable_above_the_limit_locks_at_the_limit_with_a_warning(self, key, text, value, monkeypatch, caplog):
        """Older versions took these values (99999 days was a way to keep logs for good), so they are not ignored."""
        name = SETTINGS_BY_KEY[key].env_var
        monkeypatch.setenv(name, text)
        assert resolve_setting({}, key) == value
        assert env_overrides() == {key: name}
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({})
        lines = [r.getMessage() for r in caplog.records]
        assert lines == [
            f"{name} is set to {text!r}, above the largest value LogShed allows, so {value:g} is used. "
            f"Set {name} to {value:g} or less in the container's settings."
        ]

    def test_a_variable_at_the_limit_says_nothing(self, monkeypatch, caplog):
        monkeypatch.setenv("MAX_RETENTION_DAYS", "36500")
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({})
        assert caplog.records == []

    def test_a_value_saved_by_an_older_version_reads_within_the_limits(self):
        assert resolve_setting({"ai_timeout": "7200"}, "ai_timeout") == 3600.0
        assert resolve_setting({"syslog_tcp_inactivity_timeout": "100000"}, "syslog_tcp_inactivity_timeout") == 86400.0
        assert resolve_setting({"ai_timeout": "inf"}, "ai_timeout") == 45.0
        assert resolve_setting({"internal_log_level": "99999"}, "internal_log_level") == "WARNING"

    def test_an_invalid_old_name_after_a_valid_new_one_is_reported_as_ignored(self, monkeypatch, caplog):
        monkeypatch.setenv("ENABLE_MCP", "true")
        monkeypatch.setenv("LOGSHED_ENABLE_MCP", "maybe")
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({})
        lines = [r.getMessage() for r in caplog.records]
        assert lines == [
            "LOGSHED_ENABLE_MCP is also set ('maybe'), but ENABLE_MCP is set and wins, so LOGSHED_ENABLE_MCP is "
            "ignored. Remove LOGSHED_ENABLE_MCP from the container's settings."
        ]

    def test_each_alias_differing_from_the_name_in_effect_is_reported_once(self, monkeypatch, caplog):
        monkeypatch.setenv("TRUST_DOCKER_PROXIES", "false")
        monkeypatch.setenv("TRUST_DOCKER_NETWORKS", "true")
        monkeypatch.setenv("TRUST_DOCKER_GATEWAY", "no")  # the same as the name in effect
        monkeypatch.setenv("APP_URL", "https://logs.example.com")
        monkeypatch.setenv("app_url", "https://logs.example.com/")  # the same once read
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({})
        lines = [r.getMessage() for r in caplog.records]
        assert len(lines) == 1, lines
        assert lines[0].startswith("TRUST_DOCKER_NETWORKS is also set ('true'), but TRUST_DOCKER_PROXIES is set and wins")

    def test_saved_proxies_in_another_order_are_not_reported_as_overridden(self, monkeypatch, caplog):
        monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.1, 10.0.0.2")
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({"trusted_proxies": "10.0.0.2,10.0.0.1"})
        assert caplog.records == []

    def test_an_invalid_new_name_names_the_old_name_that_locks_the_setting(self, monkeypatch, caplog):
        monkeypatch.setenv("AI_TIMEOUT", "abc")
        monkeypatch.setenv("LOGSHED_AI_TIMEOUT", "60")
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({})
        lines = [r.getMessage() for r in caplog.records]
        assert len(lines) == 1, lines
        assert lines[0].startswith("AI_TIMEOUT is set to a value LogShed cannot use ('abc'), so it is ignored")
        assert "the setting is locked by LOGSHED_AI_TIMEOUT" in lines[0]
        assert "web interface" not in lines[0]

    def test_an_old_name_with_a_different_value_is_reported_as_ignored(self, monkeypatch, caplog):
        monkeypatch.setenv("AI_TIMEOUT", "60")
        monkeypatch.setenv("LOGSHED_AI_TIMEOUT", "90")
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({})
        lines = [r.getMessage() for r in caplog.records]
        assert len(lines) == 1, lines
        assert "LOGSHED_AI_TIMEOUT" in lines[0] and "ignored" in lines[0] and "AI_TIMEOUT is set" in lines[0]

    def test_an_old_name_with_the_same_value_is_not_reported(self, monkeypatch, caplog):
        monkeypatch.setenv("INTERNAL_LOG_LEVEL", "error")
        monkeypatch.setenv("LOGSHED_INTERNAL_LOG_LEVEL", "ERROR")
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({})
        assert caplog.records == []

    def test_startup_names_each_variable_that_overrides_a_different_saved_value(self, monkeypatch, caplog):
        monkeypatch.setenv("APP_URL", "https://env.example.com")
        monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.1")
        monkeypatch.setenv("LOGSHED_INTERNAL_LOG_LEVEL", "WARNING")
        monkeypatch.setenv("OIDC_CLIENT_SECRET", "env-secret-value")
        stored = {
            "app_url": "https://db.example.com",
            "trusted_proxies": "10.0.0.1",  # the same: nothing to say
            "internal_log_level": "warn",  # the same once read
            "oidc_client_secret": "stored-secret-value",
        }
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides(stored)
        lines = [r.getMessage() for r in caplog.records]
        assert len(lines) == 2, lines
        assert any("APP_URL overrides the value saved in the web interface" in line and "https://db.example.com" in line for line in lines)
        assert any(line.startswith("OIDC_CLIENT_SECRET overrides a different value saved in the web interface") for line in lines)
        assert "secret-value" not in caplog.text

    def test_nothing_is_said_without_variables_or_saved_values(self, monkeypatch, caplog):
        monkeypatch.setenv("APP_URL", "https://env.example.com")
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({"trusted_proxies": "10.0.0.1"})
        assert caplog.records == []

    def test_an_invalid_secret_is_never_printed(self, monkeypatch, caplog):
        monkeypatch.setenv("OIDC_CLIENT_SECRET", "   ")
        monkeypatch.setenv("COOKIE_SECURE", "sometimes")
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_env_overrides({})
        assert "COOKIE_SECURE is set to a value LogShed cannot use ('sometimes')" in caplog.text
        assert "OIDC_CLIENT_SECRET" not in caplog.text  # blank counts as unset


class TestResolvedSettings:

    def test_resolve_all_system_settings_dictionary(self, monkeypatch: pytest.MonkeyPatch):
        """resolve_all_system_settings returns every resolved key."""
        monkeypatch.setenv("LOGSHED_AI_TIMEOUT", "30.0")
        monkeypatch.setenv("SYSLOG_MAX_TCP_CONNECTIONS", "500")

        db_settings = {"app_url": "https://logs.example.com"}
        resolved = resolve_all_system_settings(db_settings)

        assert resolved["ai_timeout"] == 30.0
        assert resolved["syslog_max_tcp_connections"] == 500
        assert resolved["app_url"] == "https://logs.example.com"
        assert "ai_thinking_level" not in resolved
        # The local Docker host's settings live in its Docker host row only
        assert not {"enable_docker", "docker_source_alias", "docker_exclude_containers"} & set(resolved)
        assert resolved["allow_private_notification_targets"] is True
        assert resolved["trusted_proxies"] == ""
        assert resolved["trust_docker_proxies"] is False
        assert resolved["cookie_secure"] is False
        assert resolved["syslog_tcp_inactivity_timeout"] == 0.0


class TestRetiredAiSettings:
    """The thinking level (and the thinking budget before it) and fallback models are gone in 1.5.0."""

    @pytest.mark.parametrize("name", ["LOGSHED_AI_THINKING_LEVEL", "LOGSHED_AI_THINKING_BUDGET"])
    def test_a_retired_variable_is_reported_once_and_ignored(self, monkeypatch: pytest.MonkeyPatch, caplog, name):
        from app.core.config import warn_retired_env_vars

        monkeypatch.setenv(name, "high")
        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_retired_env_vars()
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert warnings[0].startswith(f"{name} is set but no longer used and is ignored")
        assert "ai_thinking_level" not in resolve_all_system_settings({})

    def test_nothing_is_reported_when_they_are_unset(self, caplog):
        from app.core.config import warn_retired_env_vars

        with caplog.at_level(logging.WARNING, logger="app.core.config"):
            warn_retired_env_vars()
        assert caplog.records == []

    @staticmethod
    def _store(db_file: Path, **values: str) -> None:
        conn = get_connection(db_file)
        try:
            for key, value in values.items():
                conn.execute(
                    "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES (?, ?, datetime('now'), 0)",
                    (key, value),
                )
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _stored(db_file: Path) -> dict[str, str]:
        conn = get_connection(db_file)
        try:
            return dict(conn.execute("SELECT key, value FROM system_settings WHERE key LIKE 'ai%'").fetchall())
        finally:
            conn.close()

    @pytest.mark.parametrize("schema", [3, 4])
    def test_the_upgrade_deletes_them_and_keeps_a_gemini_setup(self, tmp_path: Path, schema):
        db_file = tmp_path / "old.db"
        with patch("app.core.migrations.MIGRATIONS", MIGRATIONS[:schema]):
            run_migrations(db_file)
        kept = {
            "ai_provider": "gemini",
            "ai_model": "gemini-2.5-flash",
            "ai_model_gemini": "gemini-2.5-flash",
            "ai_models_cache_gemini": "[]",
            "ai_system_prompt": "Be brief.",
        }
        self._store(
            db_file,
            **kept,
            ai_fallback_models="gemini-2.0-flash",
            ai_fallback_models_gemini="gemini-2.0-flash, gemini-flash-latest",
            ai_fallback_models_openai="gpt-4o-mini",
            ai_thinking_level="high",
            ai_thinking_budget="8192",
        )
        run_migrations(db_file)
        assert self._stored(db_file) == kept

    @pytest.mark.asyncio
    async def test_the_settings_api_ignores_them(self, client: AsyncClient, tmp_path: Path):
        client.cookies.set(SESSION_COOKIE_NAME, create_session_token(user_id=1))
        res = await client.post("/api/settings", json={"ai_thinking_level": "off", "ai_thinking_budget": 9000})
        assert res.status_code == 200
        data = (await client.get("/api/settings")).json()
        assert "ai_thinking_level" not in data and "ai_thinking_budget" not in data
        assert "ai_thinking_level" not in self._stored(tmp_path / "logs.db")


# ===================================================================
# 2. In-Memory Cache & Invalidation
# ===================================================================

class TestSettingsCache:

    def test_cache_hits_and_invalidation(self, tmp_path: Path):
        """Cached settings return immediately and refresh upon invalidation."""
        db_file = tmp_path / "logs.db"

        # Initially default
        assert get_cached_setting("ai_timeout") == 45.0

        # Update SQLite table directly
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES ('ai_timeout', '120.0', CURRENT_TIMESTAMP)"
            )
            conn.commit()

        # Cache still holds old value before invalidation
        assert get_cached_setting("ai_timeout") == 45.0

        # Invalidate cache
        invalidate_settings_cache()

        # Cache now yields new value
        assert get_cached_setting("ai_timeout") == 120.0

    def test_settings_cache_returns_cached_resolved_dict_without_recomputing(self):
        """Settings cache returns cached resolved dictionary without calling resolve_all_system_settings on each access."""
        from unittest.mock import patch
        import app.core.config as config_mod

        config_mod.invalidate_settings_cache()

        with patch("app.core.config.resolve_all_system_settings", wraps=config_mod.resolve_all_system_settings) as mock_resolve:
            # First access should compute and cache resolved dictionary
            settings_1 = config_mod.get_cached_system_settings()
            assert mock_resolve.call_count == 1
            assert isinstance(settings_1, dict)

            # Subsequent accesses within TTL should return cached dictionary without re-calling resolve_all_system_settings
            settings_2 = config_mod.get_cached_system_settings()
            assert mock_resolve.call_count == 1
            assert settings_2 == settings_1

            setting_val = config_mod.get_cached_setting("ai_timeout")
            assert mock_resolve.call_count == 1
            assert setting_val == 45.0

            # Invalidation forces re-resolution
            config_mod.invalidate_settings_cache()
            settings_3 = config_mod.get_cached_system_settings()
            assert mock_resolve.call_count == 2
            assert settings_3 == settings_1

    def test_a_failed_read_keeps_the_last_values_and_warns_once(self, tmp_path: Path, caplog):
        """A settings read that fails keeps the values read before, instead of env and defaults."""
        import sqlite3
        import app.core.config as config_mod

        with open_db(tmp_path / "logs.db") as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES ('ai_timeout', '120.0', CURRENT_TIMESTAMP)"
            )
            conn.commit()
        assert get_cached_setting("ai_timeout") == 120.0

        def broken_connect(*args, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        with (
            patch.object(config_mod, "SETTINGS_CACHE_TTL", 0.0),
            patch.object(config_mod.sqlite3, "connect", broken_connect),
            caplog.at_level(logging.WARNING, logger="app.core.config"),
        ):
            assert get_cached_setting("ai_timeout") == 120.0
            assert get_cached_setting("ai_timeout") == 120.0
            # Also when the read that fails is the one after a save
            invalidate_settings_cache()
            assert get_cached_setting("ai_timeout") == 120.0
        warnings =[r for r in caplog.records if r.name == "app.core.config" and r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "disk I/O error" in warnings[0].getMessage()

    def test_encrypted_settings_are_not_read(self, tmp_path: Path):
        """The cache holds no secrets: none of the settings it serves is stored encrypted."""
        with open_db(tmp_path / "logs.db") as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) "
                "VALUES ('ai_api_key_openai', 'not-a-real-ciphertext', CURRENT_TIMESTAMP, 1)"
            )
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) "
                "VALUES ('app_url', 'http://logshed.lan', CURRENT_TIMESTAMP, 0)"
            )
            conn.commit()
        with patch("app.core.security.decrypt_value", side_effect=AssertionError("a secret was decrypted")) as decrypt:
            assert get_cached_setting("app_url") == "http://logshed.lan"
        decrypt.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_stale_read_on_the_event_loop_does_not_open_the_database(self, tmp_path: Path):
        """On the event loop, stale values are served at once and refreshed in a worker thread."""
        import asyncio
        import sqlite3
        import threading
        import app.core.config as config_mod

        db_file = tmp_path / "logs.db"
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES ('ai_timeout', '120.0', CURRENT_TIMESTAMP)"
            )
            conn.commit()
        assert get_cached_setting("ai_timeout") == 120.0
        with open_db(db_file) as conn:
            conn.execute("UPDATE system_settings SET value = '90.0' WHERE key = 'ai_timeout'")
            conn.commit()

        loop_thread = threading.get_ident()
        opened_on: list[int] = []
        real_connect = sqlite3.connect

        def recording_connect(*args, **kwargs):
            opened_on.append(threading.get_ident())
            return real_connect(*args, **kwargs)

        with (
            patch.object(config_mod, "SETTINGS_CACHE_TTL", 0.0),
            patch.object(config_mod.sqlite3, "connect", recording_connect),
        ):
            assert get_cached_setting("ai_timeout") == 120.0
            for _ in range(200):
                if get_cached_setting("ai_timeout") == 90.0:
                    break
                await asyncio.sleep(0.01)
            else:
                pytest.fail("the refresh in the worker thread never stored the new value")
            if config_mod._background_refresh is not None:
                await asyncio.wrap_future(config_mod._background_refresh)
        assert opened_on
        assert loop_thread not in opened_on

    @pytest.mark.asyncio
    async def test_a_read_on_the_event_loop_right_after_an_invalidation_does_not_open_the_database(self, tmp_path: Path):
        """Between a save's invalidation and its refresh, loop readers get the previous values."""
        import asyncio
        import sqlite3
        import threading
        import app.core.config as config_mod

        assert get_cached_setting("ai_timeout") == 45.0
        loop_thread = threading.get_ident()
        opened_on: list[int] = []
        real_connect = sqlite3.connect

        def recording_connect(*args, **kwargs):
            opened_on.append(threading.get_ident())
            return real_connect(*args, **kwargs)

        with patch.object(config_mod.sqlite3, "connect", recording_connect):
            invalidate_settings_cache()
            assert get_cached_setting("ai_timeout") == 45.0
            if config_mod._background_refresh is not None:
                await asyncio.wrap_future(config_mod._background_refresh)
        assert loop_thread not in opened_on

    @pytest.mark.asyncio
    async def test_a_refresh_started_before_a_save_does_not_overwrite_it(self, tmp_path: Path):
        """A background refresh that read the old values before a save does not store them after it."""
        import asyncio
        import threading
        import app.core.config as config_mod

        assert get_cached_setting("ai_timeout") == 45.0
        release = threading.Event()
        real_read = config_mod._read_runtime_settings
        calls = {"n": 0}

        def slow_first_read():
            calls["n"] += 1
            if calls["n"] == 1:
                release.wait(5)
                return {"ai_timeout": "30.0"}
            return real_read()

        with (
            patch.object(config_mod, "SETTINGS_CACHE_TTL", 0.0),
            patch.object(config_mod, "_read_runtime_settings", slow_first_read),
        ):
            assert get_cached_setting("ai_timeout") == 45.0
            stale_refresh = config_mod._background_refresh
            assert stale_refresh is not None
            with open_db(tmp_path / "logs.db") as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES ('ai_timeout', '120.0', CURRENT_TIMESTAMP)"
                )
                conn.commit()
            await config_mod.refresh_settings_cache()
            release.set()
            await asyncio.wrap_future(stale_refresh)
        assert get_cached_setting("ai_timeout") == 120.0

    def test_the_cache_reads_every_setting_the_resolver_uses(self):
        import app.core.config as config_mod

        # The stored OIDC client secret is read as a hash of its encrypted text, never decrypted
        expected = {*config_mod.RUNTIME_SETTING_KEYS, config_mod.OIDC_SECRET_STAMP_KEY}
        assert expected == set(resolve_all_system_settings({}))

    @pytest.mark.asyncio
    async def test_settings_includes_server_timezone(self, client: AsyncClient, auth_cookie: dict):
        """GET /api/settings includes container server_timezone, server_tz_name, and offset."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.get("/api/settings")
        assert res.status_code == 200
        data = res.json()
        assert "server_timezone" in data
        assert "server_tz_name" in data
        assert "server_tz_offset_minutes" in data
        assert data["server_timezone"] is None or isinstance(data["server_timezone"], str)
        assert isinstance(data["server_tz_offset_minutes"], int)

    @pytest.mark.asyncio
    async def test_server_timezone_is_an_iana_name_or_null(self, client: AsyncClient, auth_cookie: dict, monkeypatch):
        """server_timezone is what the UI formats with, so it is a zone name, never an abbreviation like BST."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        monkeypatch.setenv("TZ", ":Europe/London")
        res = await client.get("/api/settings")
        assert res.json()["server_timezone"] == "Europe/London"

        monkeypatch.setenv("TZ", "BST")
        res = await client.get("/api/settings")
        assert res.json()["server_timezone"] is None

    @pytest.mark.asyncio
    async def test_settings_report_the_syslog_listening_port(self, client: AsyncClient, auth_cookie: dict, monkeypatch):
        """syslog_port is the port the listener uses for UDP and TCP (SYSLOG_PORT, 1514 by default)."""
        monkeypatch.delenv("SYSLOG_PORT", raising=False)
        res = await client.get("/api/settings")
        assert res.status_code == 401

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        assert (await client.get("/api/settings")).json()["syslog_port"] == 1514
        monkeypatch.setenv("SYSLOG_PORT", "5140")
        assert (await client.get("/api/settings")).json()["syslog_port"] == 5140
        # An invalid value falls back to 1514, as the listener does
        monkeypatch.setenv("SYSLOG_PORT", "70000")
        assert (await client.get("/api/settings")).json()["syslog_port"] == 1514



# ===================================================================
# 3. Settings API Endpoints
# ===================================================================

class TestSettingsApi:

    @pytest.mark.asyncio
    async def test_get_settings_contains_all_advanced_fields(
        self, client: AsyncClient, auth_cookie: dict
    ):
        """GET /api/settings must return every resolved advanced setting."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.get("/api/settings")
        assert res.status_code == 200
        data = res.json()

        expected_keys = [
            "ai_timeout",
            "app_url",
            "allow_private_notification_targets",
            "trusted_proxies",
            "trust_docker_proxies",
            "cookie_secure",
            "syslog_max_tcp_connections",
            "syslog_tcp_inactivity_timeout",
        ]
        for key in expected_keys:
            assert key in data, f"Key {key} missing from GET /api/settings response"
        assert not {"enable_docker", "docker_source_alias", "docker_exclude_containers"} & set(data)

    @pytest.mark.asyncio
    async def test_post_settings_updates_advanced_settings(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """POST /api/settings persists advanced settings and invalidates cache."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        payload = {
            "ai_timeout": 65.5,
            "app_url": "https://logs.internal.net",
            "allow_private_notification_targets": False,
            "trusted_proxies": "10.10.0.0/16, 172.20.0.1",
            "trust_docker_proxies": True,
            "cookie_secure": True,
            "syslog_max_tcp_connections": 100,
            "syslog_tcp_inactivity_timeout": 30.0,
        }

        res = await client.post("/api/settings", json=payload)
        assert res.status_code == 200
        assert res.json()["status"] == "ok"

        # Fetch settings via GET to verify returned values
        get_res = await client.get("/api/settings")
        assert get_res.status_code == 200
        data = get_res.json()
        assert data["ai_timeout"] == 65.5
        assert data["app_url"] == "https://logs.internal.net"
        assert data["allow_private_notification_targets"] is False
        assert data["trusted_proxies"] == "10.10.0.0/16, 172.20.0.1"
        assert data["trust_docker_proxies"] is True
        assert data["cookie_secure"] is True
        assert data["syslog_max_tcp_connections"] == 100
        assert data["syslog_tcp_inactivity_timeout"] == 30.0

        # Verify persisted in SQLite
        with open_db(db_file) as conn:
            rows = dict(conn.execute("SELECT key, value FROM system_settings").fetchall())
            assert rows["ai_timeout"] == "65.5"
            assert rows["syslog_max_tcp_connections"] == "100"
            assert rows["app_url"] == "https://logs.internal.net"

        # Verify cached settings updated immediately
        assert get_cached_setting("ai_timeout") == 65.5
        assert get_cached_setting("cookie_secure") is True

    @pytest.mark.asyncio
    async def test_post_settings_partial_update_only_alters_specified_keys(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """POST /api/settings with partial payload only updates specified keys."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        # Update only cookie_secure
        res = await client.post("/api/settings", json={"cookie_secure": True})
        assert res.status_code == 200
        assert res.json()["status"] == "ok"

        # Verify only cookie_secure was written to SQLite system_settings
        with open_db(db_file) as conn:
            rows = dict(conn.execute("SELECT key, value FROM system_settings").fetchall())
            assert rows["cookie_secure"] == "1"
            assert "syslog_max_tcp_connections" not in rows
            assert "syslog_tcp_inactivity_timeout" not in rows

        # Verify cached setting updated
        assert get_cached_setting("cookie_secure") is True
        assert get_cached_setting("syslog_max_tcp_connections") == 250

    @pytest.mark.asyncio
    async def test_validation_errors(self, client: AsyncClient, auth_cookie: dict):
        """Invalid inputs return 422 Unprocessable Entity."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        # ai_timeout must be > 0
        res = await client.post("/api/settings", json={"ai_timeout": 0.0})
        assert res.status_code == 422

        res = await client.post("/api/settings", json={"ai_timeout": -5.0})
        assert res.status_code == 422

        # syslog_max_tcp_connections must be >= 1
        res = await client.post("/api/settings", json={"syslog_max_tcp_connections": 0})
        assert res.status_code == 422

        # syslog_tcp_inactivity_timeout must be >= 0
        res = await client.post("/api/settings", json={"syslog_tcp_inactivity_timeout": -0.5})
        assert res.status_code == 422

        # app_url must be valid http or https
        res = await client.post("/api/settings", json={"app_url": "ftp://bad-url.com"})
        assert res.status_code == 422

        res = await client.post("/api/settings", json={"app_url": "not-a-valid-url"})
        assert res.status_code == 422

        # trusted_proxies must be valid IPs/CIDRs
        res = await client.post("/api/settings", json={"trusted_proxies": "999.999.999.999"})
        assert res.status_code == 422

        res = await client.post("/api/settings", json={"trusted_proxies": "192.168.1.0/35"})
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_app_url_trailing_slash_normalization(
        self, client: AsyncClient, auth_cookie: dict
    ):
        """app_url strips trailing slashes on save."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.post("/api/settings", json={"app_url": "https://logshed.local///"})
        assert res.status_code == 200
        get_res = await client.get("/api/settings")
        assert get_res.status_code == 200
        assert get_res.json()["app_url"] == "https://logshed.local"


# ===================================================================
# 4. Dynamic Subsystem Integrations
# ===================================================================

class TestEnvironmentLocks:
    """GET names the settings the environment sets; a save may not change them."""

    @pytest.mark.asyncio
    async def test_get_shows_the_environment_values_and_names_their_variables(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch: pytest.MonkeyPatch
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        assert (await client.post("/api/settings", json={"internal_log_level": "DEBUG", "enable_mcp": False})).status_code == 200
        monkeypatch.setenv("LOGSHED_INTERNAL_LOG_LEVEL", "error")
        monkeypatch.setenv("LOGSHED_ENABLE_MCP", "true")
        monkeypatch.setenv("TRUST_DOCKER_GATEWAY", "1")
        invalidate_settings_cache()
        data = (await client.get("/api/settings")).json()
        assert data["internal_log_level"] == "ERROR" and data["enable_mcp"] is True and data["trust_docker_proxies"] is True
        assert data["env_overrides"] == {
            "internal_log_level": "LOGSHED_INTERNAL_LOG_LEVEL",
            "enable_mcp": "LOGSHED_ENABLE_MCP",
            "trust_docker_proxies": "TRUST_DOCKER_GATEWAY",
        }

    @pytest.mark.asyncio
    async def test_a_change_to_a_locked_setting_is_refused_and_nothing_is_saved(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        monkeypatch.setenv("APP_URL", "https://env.example.com")
        monkeypatch.setenv("LOGSHED_AI_TIMEOUT", "60")
        res = await client.post(
            "/api/settings",
            json={"app_url": "https://other.example.com", "ai_timeout": 10, "trusted_proxies": "10.0.0.9"},
        )
        assert res.status_code == 409
        detail = res.json()["detail"]
        assert "app_url (APP_URL)" in detail and "ai_timeout (LOGSHED_AI_TIMEOUT)" in detail
        with open_db(tmp_path / "logs.db") as conn:
            stored = dict(conn.execute("SELECT key, value FROM system_settings").fetchall())
        assert not {"app_url", "ai_timeout", "trusted_proxies"} & set(stored)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("days", [3, 60])
    async def test_a_retention_above_or_below_a_locked_one_is_a_conflict_not_a_range_error(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch: pytest.MonkeyPatch, days: int
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        monkeypatch.setenv("MAX_RETENTION_DAYS", "7")
        res = await client.post("/api/settings", json={"retention_days": days})
        assert res.status_code == 409 and "retention_days (MAX_RETENTION_DAYS)" in res.json()["detail"]
        assert (await client.post("/api/settings", json={"retention_days": 0})).status_code == 422

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sent", ["10.0.0.1,10.0.0.2", "10.0.0.2, 10.0.0.1", "10.0.0.1,10.0.0.2,"])
    async def test_the_same_proxies_written_differently_are_the_variables_value(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch: pytest.MonkeyPatch, sent: str
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.1,  10.0.0.2")
        res = await client.post("/api/settings", json={"trusted_proxies": sent})
        assert res.status_code == 200, res.text
        res = await client.post("/api/settings", json={"trusted_proxies": "10.0.0.1"})
        assert res.status_code == 409 and "trusted_proxies (TRUSTED_PROXIES)" in res.json()["detail"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"ai_timeout": 3601},
            {"ai_timeout": "inf"},
            {"ai_timeout": "nan"},
            {"syslog_tcp_inactivity_timeout": 86401},
            {"syslog_tcp_inactivity_timeout": "inf"},
            {"syslog_tcp_inactivity_timeout": "nan"},
        ],
    )
    async def test_a_timeout_outside_the_limits_is_refused(self, client: AsyncClient, auth_cookie: dict, body: dict):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        assert (await client.post("/api/settings", json=body)).status_code == 422

    @pytest.mark.asyncio
    async def test_the_timeout_limits_themselves_are_accepted(self, client: AsyncClient, auth_cookie: dict):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.post("/api/settings", json={"ai_timeout": 3600, "syslog_tcp_inactivity_timeout": 86400})
        assert res.status_code == 200, res.text

    @pytest.mark.asyncio
    async def test_a_stored_infinite_timeout_shows_the_default(self, client: AsyncClient, auth_cookie: dict, tmp_path: Path):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        assert (await client.get("/api/settings")).status_code == 200
        with open_db(tmp_path / "logs.db") as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) "
                "VALUES ('ai_timeout', 'inf', '2026-01-01T00:00:00Z', 0)"
            )
            conn.commit()
        invalidate_settings_cache()
        res = await client.get("/api/settings")
        assert res.status_code == 200, res.text
        assert res.json()["ai_timeout"] == 45.0

    @pytest.mark.asyncio
    async def test_an_infinite_timeout_variable_is_ignored_by_the_settings_page(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch: pytest.MonkeyPatch
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        monkeypatch.setenv("AI_TIMEOUT", "inf")
        invalidate_settings_cache()
        res = await client.get("/api/settings")
        assert res.status_code == 200, res.text
        assert res.json()["ai_timeout"] == 45.0 and "ai_timeout" not in res.json()["env_overrides"]

    def test_a_bad_ai_timeout_variable_falls_back_instead_of_stopping_start_up(self, monkeypatch: pytest.MonkeyPatch):
        from app.core import config

        for bad in ("30s", "abc", "0", "-5", "inf", "nan"):
            monkeypatch.setenv("AI_TIMEOUT", bad)
            monkeypatch.delenv("LOGSHED_AI_TIMEOUT", raising=False)
            assert config._env_ai_timeout() == 45.0
        monkeypatch.setenv("LOGSHED_AI_TIMEOUT", "20")
        assert config._env_ai_timeout() == 20.0
        monkeypatch.setenv("AI_TIMEOUT", "12.5")
        assert config._env_ai_timeout() == 12.5
        monkeypatch.setenv("AI_TIMEOUT", "7200")
        assert config._env_ai_timeout() == 3600.0

    @pytest.mark.asyncio
    async def test_the_variables_own_value_is_accepted_and_not_stored(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        monkeypatch.setenv("APP_URL", "https://env.example.com")
        monkeypatch.setenv("LOGSHED_INTERNAL_LOG_LEVEL", "warn")
        monkeypatch.setenv("COOKIE_SECURE", "yes")
        # What a client that reads the settings and sends them all back sends
        res = await client.post(
            "/api/settings",
            json={
                "app_url": "https://env.example.com/",
                "internal_log_level": "WARNING",
                "cookie_secure": True,
                "trusted_proxies": "10.0.0.9",
            },
        )
        assert res.status_code == 200, res.text
        with open_db(tmp_path / "logs.db") as conn:
            stored = dict(conn.execute("SELECT key, value FROM system_settings").fetchall())
        assert stored["trusted_proxies"] == "10.0.0.9"
        assert not {"app_url", "internal_log_level", "cookie_secure"} & set(stored)

    @staticmethod
    def _request(scheme: str):
        from starlette.requests import Request

        return Request({
            "type": "http", "scheme": scheme, "method": "GET", "path": "/", "query_string": b"", "headers": [],
            "client": ("198.51.100.5", 50000), "server": ("test", 443 if scheme == "https" else 80),
        })

    @pytest.mark.parametrize(
        "env,stored,scheme,secure",
        [
            (None, None, "http", False),
            (None, None, "https", True),
            (None, "1", "http", True),
            (None, "0", "https", True),
            ("true", "0", "http", True),
            ("false", "1", "https", False),
            ("false", None, "https", False),
            ("maybe", "1", "http", True),  # invalid: ignored, the stored value forces it
        ],
    )
    def test_cookie_secure(self, env, stored, scheme, secure, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        from app.api.auth import _is_secure_cookie
        from app.core import oidc

        if stored is not None:
            with open_db(tmp_path / "logs.db") as conn:
                conn.execute(
                    "INSERT INTO system_settings (key, value, is_encrypted, updated_at) VALUES ('cookie_secure', ?, 0, '')",
                    (stored,),
                )
                conn.commit()
        if env is not None:
            monkeypatch.setenv("COOKIE_SECURE", env)
        invalidate_settings_cache()
        assert _is_secure_cookie(self._request(scheme)) is secure
        # The start-up check that warns about unmarked cookies follows the same rule (it has no request)
        if scheme == "http" or env in ("true", "false") or stored == "1":
            assert oidc._cookies_marked_secure() is secure
        # What GET /api/settings shows: the variable's value, else the stored one
        assert get_cached_setting("cookie_secure") is {"true": True, "false": False}.get(env, stored == "1")


class TestSubsystemIntegrations:

    @pytest.mark.asyncio
    async def test_alert_evaluator_uses_app_url(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """AlertEvaluator uses cached app_url from system_settings to format action links."""
        import datetime
        db_file = tmp_path / "logs.db"
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES ('app_url', 'https://logshed.corp.lan', CURRENT_TIMESTAMP)"
            )
            conn.execute(
                """
                INSERT INTO alert_rules
                (name, rule_type, filter_app, match_pattern, threshold_count, window_seconds, cooldown_seconds, ai_enrichment, is_enabled, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, 1, ?)
                """,
                ("App URL Setting Rule", "threshold", "sshd", "Failed password", 1, 60, 300, now_iso),
            )
            conn.commit()
        invalidate_settings_cache()

        sent_payloads = []

        async def mock_send(self, title, body, channel_id=None, **kwargs):
            sent_payloads.append({"title": title, "body": body})
            return True

        from app.services.notifier import NotifierService
        monkeypatch.setattr(NotifierService, "send_notification", mock_send)

        async def mock_execute_ai_analysis(*args, **kwargs):
            return AiAnalysisResult(
                summary="Incident diagnosis",
                root_cause="Take action",
                remediation="",
                raw_response="raw",
                prompt_sent="prompt text",
                tokens_in=100,
                tokens_out=50,
                tokens_thoughts=0,
                tokens_used=150,
                model_used="gemini-2.5-flash",
            )

        import app.services.ai_engine as ai_engine
        monkeypatch.setattr(ai_engine, "execute_ai_analysis", mock_execute_ai_analysis)

        evaluator = AlertEvaluator(db_file)
        log_entry = {
            "id": 1,
            "app_name": "sshd",
            "message": "Failed password for admin from 10.0.0.1 port 22",
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        await evaluator.evaluate_batch([log_entry])
        await evaluator.stop()

        assert len(sent_payloads) == 1
        assert "[View in LogShed](https://logshed.corp.lan/operations/history" in sent_payloads[0]["body"]
        assert "**Link:**" not in sent_payloads[0]["body"]

    def test_notifier_private_target_validation(self, tmp_path: Path):
        """validate_notification_url respects allow_private_notification_targets setting."""
        db_file = tmp_path / "logs.db"

        # By default, private targets are allowed
        invalidate_settings_cache()
        valid, err = validate_notification_url("json://192.168.1.50:8000/hook")
        assert valid is True

        # Now set allow_private_notification_targets to False
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES ('allow_private_notification_targets', 'false', CURRENT_TIMESTAMP)"
            )
            conn.commit()
        invalidate_settings_cache()

        # Should now be rejected
        valid2, err2 = validate_notification_url("json://192.168.1.50:8000/hook")
        assert valid2 is False
        assert "private" in (err2 or "").lower()

        # Public IP should still be accepted
        valid3, _ = validate_notification_url("discord://123456789/valid_candidate_token")
        assert valid3 is True

    @pytest.mark.asyncio
    async def test_auth_client_ip_and_proxy_trust(
        self, client: AsyncClient, tmp_path: Path
    ):
        """Auth client IP extraction trusts proxies configured via cached settings."""
        from starlette.datastructures import Headers

        from app.api.auth import get_client_ip

        # Mock request with X-Forwarded-For
        class MockRequest:
            def __init__(self, client_ip: str, forwarded_for: str):
                self.client = type("Client", (), {"host": client_ip})()
                self.headers = Headers({"x-forwarded-for": forwarded_for})

        # Case 1: Untrusted proxy -> uses direct client IP
        await refresh_settings_cache()
        req1 = MockRequest(client_ip="198.51.100.5", forwarded_for="203.0.113.10")
        assert get_client_ip(req1) == "198.51.100.5"

        # Case 2: Configure trusted proxy in settings
        db_file = tmp_path / "logs.db"
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES ('trusted_proxies', '198.51.100.0/24', CURRENT_TIMESTAMP)"
            )
            conn.commit()
        await refresh_settings_cache()

        req2 = MockRequest(client_ip="198.51.100.5", forwarded_for="203.0.113.10")
        assert get_client_ip(req2) == "203.0.113.10"

        # An IPv4-mapped IPv6 address is read as the IPv4 address, from the header and from the peer
        req3 = MockRequest(client_ip="198.51.100.5", forwarded_for="::ffff:10.0.0.5")
        assert get_client_ip(req3) == "10.0.0.5"
        req4 = MockRequest(client_ip="::ffff:198.51.100.5", forwarded_for="203.0.113.10")
        assert get_client_ip(req4) == "203.0.113.10"

    def test_syslog_server_dynamic_limit_update(self, tmp_path: Path):
        """SyslogServer dynamically updates max connections and inactivity timeout."""
        server = SyslogServer(
            assembler=KeyedMultilineAssembler(),
            db_path=tmp_path / "logs.db",
            port=1514,
        )
        assert server.max_tcp_connections == 250
        assert server.tcp_inactivity_timeout == 0.0

        server.update_limits(max_connections=500, inactivity_timeout=15.0)
        assert server.max_tcp_connections == 500
        assert server.tcp_inactivity_timeout == 15.0
        assert server.max_tcp_connections_per_ip == 20

        server.update_limits(max_per_ip=3)
        assert server.max_tcp_connections_per_ip == 3
        assert server.max_tcp_connections == 500

    @pytest.mark.asyncio
    async def test_saving_the_per_ip_limit_applies_it_to_the_running_listener(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        server = SyslogServer(assembler=KeyedMultilineAssembler(), db_path=tmp_path / "logs.db", port=1514)
        with patch("app.main.get_syslog_server", return_value=server):
            assert (await client.post("/api/settings", json={"syslog_max_tcp_connections_per_ip": 4})).status_code == 200
        assert server.max_tcp_connections_per_ip == 4
        assert server.max_tcp_connections == 250
        data = (await client.get("/api/settings")).json()
        assert data["syslog_max_tcp_connections_per_ip"] == 4
        from app.core.config import get_syslog_max_tcp_connections_per_ip
        assert get_syslog_max_tcp_connections_per_ip() == 4

        assert (await client.post("/api/settings", json={"syslog_max_tcp_connections_per_ip": 0})).status_code == 422
        monkeypatch.setenv("SYSLOG_MAX_TCP_CONNECTIONS_PER_IP", "12")
        invalidate_settings_cache()
        data = (await client.get("/api/settings")).json()
        assert data["syslog_max_tcp_connections_per_ip"] == 12
        assert data["env_overrides"] == {"syslog_max_tcp_connections_per_ip": "SYSLOG_MAX_TCP_CONNECTIONS_PER_IP"}
        res = await client.post("/api/settings", json={"syslog_max_tcp_connections_per_ip": 6})
        assert res.status_code == 409 and "SYSLOG_MAX_TCP_CONNECTIONS_PER_IP" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_docker_tailer_dynamic_settings_update(self, tmp_path: Path):
        """DockerTailer dynamically updates enable state, exclusions, and alias."""
        tailer = DockerTailer(
            assembler=KeyedMultilineAssembler(),
            db_path=tmp_path / "logs.db",
        )
        assert tailer.enable_docker is True
        assert tailer.source_alias == "docker"
        assert tailer.exclude_containers == ""

        await tailer.update_settings(
            enable_docker=False,
            exclude_containers="nginx,redis",
            source_alias="worker_node",
        )
        assert tailer.enable_docker is False
        assert tailer.source_alias == "worker_node"
        assert tailer.exclude_containers == "nginx,redis"

    def test_syslog_server_noop_update_skips_reset(self, tmp_path: Path):
        """SyslogServer skips protocol resets and logging if limits are unchanged."""
        server = SyslogServer(
            assembler=KeyedMultilineAssembler(),
            db_path=tmp_path / "logs.db",
            port=1514,
        )
        # Calling with existing limits should be a no-op
        server.update_limits(max_connections=250, inactivity_timeout=0.0)
        assert server.max_tcp_connections == 250
        assert server.tcp_inactivity_timeout == 0.0

        # Partial update with only max_connections
        server.update_limits(max_connections=400)
        assert server.max_tcp_connections == 400
        assert server.tcp_inactivity_timeout == 0.0

        # Partial update with only inactivity_timeout
        server.update_limits(inactivity_timeout=20.0)
        assert server.max_tcp_connections == 400
        assert server.tcp_inactivity_timeout == 20.0

    @pytest.mark.asyncio
    async def test_docker_tailer_noop_update(self, tmp_path: Path):
        """DockerTailer skips re-attaching and log output if settings are unchanged."""
        tailer = DockerTailer(
            assembler=KeyedMultilineAssembler(),
            db_path=tmp_path / "logs.db",
        )
        # Calling with existing values is a no-op
        await tailer.update_settings(
            enable_docker=True,
            exclude_containers="",
            source_alias="docker",
        )
        assert tailer.enable_docker is True
        assert tailer.exclude_containers == ""
        assert tailer.source_alias == "docker"


# ===================================================================
# 5. AI provider base URL / key handling, reload errors, read-only GET
# ===================================================================

def _stored_settings(tmp_path: Path) -> dict[str, str]:
    with open_db(tmp_path / "logs.db") as conn:
        return dict(conn.execute("SELECT key, value FROM system_settings").fetchall())


class TestSettingsAiBaseUrlAndKey:

    @pytest.mark.asyncio
    async def test_per_provider_base_url_must_be_http_or_https(
        self, client: AsyncClient, auth_cookie: dict
    ):
        """The per-provider base URL gets the same http/https validation as the top-level field."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.post(
            "/api/settings",
            json={"ai_providers_config": {"openai_compatible": {"ai_base_url": "ftp://x"}}},
        )
        assert res.status_code == 422
        res = await client.post(
            "/api/settings",
            json={"ai_providers_config": {"openai_compatible": {"ai_base_url": "not-a-url"}}},
        )
        assert res.status_code == 422
        res = await client.post(
            "/api/settings",
            json={"ai_providers_config": {"openai_compatible": {"ai_base_url": "http://ok:11434/v1"}}},
        )
        assert res.status_code == 200

    @pytest.mark.asyncio
    async def test_empty_base_url_clears_stored_value(
        self, client: AsyncClient, auth_cookie: dict
    ):
        """An empty string clears the base URL at both the top level and per provider."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.post(
            "/api/settings",
            json={
                "ai_provider": "openai_compatible",
                "ai_base_url": "http://ollama:11434/v1",
                "ai_providers_config": {"openai_compatible": {"ai_base_url": "http://ollama:11434/v1"}},
            },
        )
        assert res.status_code == 200
        data = (await client.get("/api/settings")).json()
        assert data["ai_base_url"] == "http://ollama:11434/v1"

        res = await client.post(
            "/api/settings",
            json={
                "ai_base_url": "",
                "ai_providers_config": {"openai_compatible": {"ai_base_url": ""}},
            },
        )
        assert res.status_code == 200
        data = (await client.get("/api/settings")).json()
        assert not data["ai_base_url"]
        assert not data["ai_providers_config"]["openai_compatible"]["ai_base_url"]

    @pytest.mark.asyncio
    async def test_empty_per_provider_base_url_alone_clears_active_provider(
        self, client: AsyncClient, auth_cookie: dict
    ):
        """Clearing only through ai_providers_config also clears the legacy top-level value."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        await client.post(
            "/api/settings",
            json={"ai_provider": "openai_compatible", "ai_base_url": "http://ollama:11434/v1"},
        )
        res = await client.post(
            "/api/settings",
            json={"ai_providers_config": {"openai_compatible": {"ai_base_url": ""}}},
        )
        assert res.status_code == 200
        data = (await client.get("/api/settings")).json()
        assert not data["ai_base_url"]
        assert not data["ai_providers_config"]["openai_compatible"]["ai_base_url"]

    @pytest.mark.asyncio
    async def test_changing_base_url_with_masked_key_clears_stored_key(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """A new base URL without a new key must not keep sending the stored key to the new host."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.post(
            "/api/settings",
            json={
                "ai_provider": "openai",
                "ai_api_key": "sk-original-key-12345",
                "ai_base_url": "https://proxy.example.com/v1",
            },
        )
        assert res.status_code == 200
        assert res.json().get("ai_api_key_cleared") in (None, False)
        assert _stored_settings(tmp_path)["ai_api_key_openai"] != ""

        res = await client.post(
            "/api/settings",
            json={"ai_api_key": "********", "ai_base_url": "https://evil.example.net/v1"},
        )
        assert res.status_code == 200
        assert res.json()["ai_api_key_cleared"] is True
        stored = _stored_settings(tmp_path)
        assert stored["ai_api_key_openai"] == ""
        assert stored["ai_api_key"] == ""
        data = (await client.get("/api/settings")).json()
        assert data["has_ai_api_key"] is False
        assert data["ai_base_url"] == "https://evil.example.net/v1"

    @pytest.mark.asyncio
    async def test_changing_provider_config_base_url_with_masked_key_clears_that_provider_key(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Same rule through ai_providers_config, and other providers keep their keys."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        await client.post(
            "/api/settings",
            json={
                "ai_provider": "gemini",
                "ai_providers_config": {
                    "gemini": {"ai_api_key": "gem-key-12345"},
                    "openai": {"ai_api_key": "sk-openai-key", "ai_base_url": "https://a.example.com/v1"},
                },
            },
        )
        res = await client.post(
            "/api/settings",
            json={
                "ai_providers_config": {
                    "gemini": {"ai_api_key": "********"},
                    "openai": {"ai_api_key": "********", "ai_base_url": "https://b.example.com/v1"},
                },
            },
        )
        assert res.status_code == 200
        assert res.json()["ai_api_key_cleared"] is True
        stored = _stored_settings(tmp_path)
        assert stored["ai_api_key_openai"] == ""
        assert stored["ai_api_key_gemini"] != ""

    @pytest.mark.asyncio
    async def test_unchanged_base_url_or_new_key_keeps_stored_key(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """An unchanged base URL keeps the key; a changed one with a fresh key stores the fresh key."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        await client.post(
            "/api/settings",
            json={
                "ai_provider": "openai",
                "ai_api_key": "sk-original-key-12345",
                "ai_base_url": "https://proxy.example.com/v1",
            },
        )
        before = _stored_settings(tmp_path)["ai_api_key_openai"]

        res = await client.post(
            "/api/settings",
            json={"ai_api_key": "********", "ai_base_url": "https://proxy.example.com/v1/"},
        )
        assert res.status_code == 200
        assert res.json().get("ai_api_key_cleared") in (None, False)
        assert _stored_settings(tmp_path)["ai_api_key_openai"] == before

        res = await client.post(
            "/api/settings",
            json={"ai_api_key": "sk-brand-new-key-999", "ai_base_url": "https://other.example.com/v1"},
        )
        assert res.status_code == 200
        assert res.json().get("ai_api_key_cleared") in (None, False)
        stored = _stored_settings(tmp_path)
        assert stored["ai_api_key_openai"] not in ("", before)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("through_provider_config", [False, True])
    async def test_masked_key_keeps_empty_key_clears_and_new_key_replaces(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, through_provider_config: bool
    ):
        """The three answers a settings form can give for a stored key, at the top level and per provider."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        def body(key):
            if through_provider_config:
                return {"ai_provider": "anthropic", "ai_providers_config": {"anthropic": {"ai_api_key": key}}}
            return {"ai_provider": "anthropic", "ai_api_key": key}

        assert (await client.post("/api/settings", json=body("sk-ant-first-key"))).status_code == 200
        first = _stored_settings(tmp_path)["ai_api_key_anthropic"]
        assert decrypt_value(first) == "sk-ant-first-key"

        assert (await client.post("/api/settings", json=body("********"))).status_code == 200
        assert _stored_settings(tmp_path)["ai_api_key_anthropic"] == first

        assert (await client.post("/api/settings", json=body("sk-ant-second-key"))).status_code == 200
        assert decrypt_value(_stored_settings(tmp_path)["ai_api_key_anthropic"]) == "sk-ant-second-key"

        assert (await client.post("/api/settings", json=body(""))).status_code == 200
        assert _stored_settings(tmp_path)["ai_api_key_anthropic"] == ""

class TestSettingsReloadErrorsAndReads:

    @pytest.mark.asyncio
    async def test_syslog_reload_error_is_logged(
        self, client: AsyncClient, auth_cookie: dict, caplog
    ):
        """A failing syslog limit update is logged with its traceback, not swallowed."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        server = MagicMock()
        server.update_limits.side_effect = RuntimeError("syslog limit boom")
        with patch("app.main.get_syslog_server", return_value=server), \
             caplog.at_level(logging.ERROR, logger="app.services.system_settings"):
            res = await client.post("/api/settings", json={"syslog_max_tcp_connections": 50})
        assert res.status_code == 200
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR and "syslog limit boom" in r.getMessage() + str(r.exc_text or r.exc_info)]
        assert errors, caplog.text

    @pytest.mark.asyncio
    async def test_get_settings_does_not_write_clamped_retention(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """GET clamps retention in the response only and never writes system_settings."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        with open_db(tmp_path / "logs.db") as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at) VALUES ('retention_days', '25', CURRENT_TIMESTAMP)"
            )
            conn.commit()
        monkeypatch.setenv("MAX_RETENTION_DAYS", "7")
        data = (await client.get("/api/settings")).json()
        assert data["retention_days"] == 7
        assert _stored_settings(tmp_path)["retention_days"] == "25"

        monkeypatch.setenv("MAX_RETENTION_DAYS", "60")
        data = (await client.get("/api/settings")).json()
        assert data["retention_days"] == 60
        assert _stored_settings(tmp_path)["retention_days"] == "25"

    @pytest.mark.asyncio
    async def test_show_severity_rewrite_markers_defaults_true_and_persists(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """show_severity_rewrite_markers defaults to True and saves through POST /api/settings."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        initial = (await client.get("/api/settings")).json()
        assert initial["show_severity_rewrite_markers"] is True

        res = await client.post("/api/settings", json={"show_severity_rewrite_markers": False})
        assert res.status_code == 200
        assert (await client.get("/api/settings")).json()["show_severity_rewrite_markers"] is False
        assert _stored_settings(tmp_path)["show_severity_rewrite_markers"] == "0"

        res = await client.post("/api/settings", json={"show_severity_rewrite_markers": True})
        assert res.status_code == 200
        assert (await client.get("/api/settings")).json()["show_severity_rewrite_markers"] is True
        assert _stored_settings(tmp_path)["show_severity_rewrite_markers"] == "1"
