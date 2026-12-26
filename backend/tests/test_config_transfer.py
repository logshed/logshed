"""
Whole-configuration export and import (/api/config): what a file holds with and without secrets,
moving everything to a second server with another secret key, merging with what a server already
has (the file wins, nothing else is removed), and files that cannot be read.
"""

import json
import sqlite3
from pathlib import Path

import pytest
from unittest.mock import patch
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import pipeline as pipeline_mod
from app.core.api_tokens import _last_used_timestamps, api_token_rate_limiter, hash_token
from app.core.config import invalidate_settings_cache
from app.core.migrations import run_migrations
from app.core.rate_limiter import login_rate_limiter
from app.core.security import (
    GCM_PREFIX,
    SESSION_COOKIE_NAME,
    create_session_token,
    decrypt_value,
    get_or_create_master_key,
    hash_password,
    reset_crypto_cache,
)
from app.main import create_app
from app.services import config_transfer
from tests.alias_helpers import set_alias
from tests.db_helpers import open_db

PASSWORD = "correct horse battery"
ADMIN_PASSWORD = "admin password for tests"
TARGET_URL = "discord://123456789/" + "example_target_token"
AI_KEY = "sk-ant-" + "example-export-key"
PEM_CERT = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----"
PEM_KEY = "-----BEGIN PRIVATE KEY-----\nMIID\n-----END PRIVATE KEY-----"
ALL_SECTIONS = list(config_transfer.SECTIONS)


def _use_server(tmp_path: Path, monkeypatch, name: str) -> Path:
    """Points LogShed at a fresh server (its own database and secret key) in tmp_path/name."""
    root = tmp_path / name
    root.mkdir()
    db_file = root / "logs.db"
    key_file = root / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(root))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    reset_crypto_cache()
    run_migrations(db_file)
    get_or_create_master_key(key_file)
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        "INSERT OR REPLACE INTO admin_auth (id, password_hash, created_at, updated_at) VALUES (1, ?, '', '')",
        (hash_password(ADMIN_PASSWORD),),
    )
    conn.commit()
    conn.close()
    invalidate_settings_cache()
    return db_file


@pytest.fixture(autouse=True)
def reset_test_env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    login_rate_limiter.reset()
    api_token_rate_limiter.reset()
    _last_used_timestamps.clear()
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    monkeypatch.delenv("MAX_RETENTION_DAYS", raising=False)
    # A cheap key for the tests; files still say which cost they used
    monkeypatch.setattr(config_transfer, "SCRYPT_N", 2**10)
    _use_server(tmp_path, monkeypatch, "a")
    yield
    pipeline_mod._log_queue = None
    reset_crypto_cache()
    invalidate_settings_cache()


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://testserver") as ac:
        yield ac


def _sign_in() -> dict:
    """Session headers for the server in use (each server signs sessions with its own key)."""
    token = create_session_token(user_id=1)
    return {"Cookie": f"{SESSION_COOKIE_NAME}={token}", "x-requested-with": "XMLHttpRequest"}


@pytest.fixture
def auth_headers():
    return _sign_in()


def _rows(db_file: Path, sql: str) -> list[sqlite3.Row]:
    conn = sqlite3.connect(str(db_file))
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


async def _seed(client: AsyncClient, h: dict) -> str:
    """Fills server A with one of everything; returns the raw API token."""
    res = await client.post("/api/notifications/channels", json={"name": "Ops", "url": TARGET_URL}, headers=h)
    assert res.status_code == 201, res.text
    channel_id = res.json()["id"]
    res = await client.post("/api/settings", json={
        "ai_enabled": True,
        "ai_provider": "anthropic",
        "ai_providers_config": {"anthropic": {"ai_api_key": AI_KEY, "ai_model": "claude-x"}},
        "retention_days": 7,
        "internal_log_level": "ERROR",
        "app_url": "https://logs.example.com",
        "daily_digest_enabled": True,
        "daily_digest_channel_id": channel_id,
        "daily_digest_schedule_time": "07:15",
    }, headers=h)
    assert res.status_code == 200, res.text
    res = await client.post("/api/docker/hosts", json={
        "name": "nas", "url": "tcp://192.168.1.60:2376", "source_alias": "nas-docker",
        "tls_enabled": True, "ca_cert": PEM_CERT, "client_cert": PEM_CERT, "client_key": PEM_KEY,
    }, headers=h)
    assert res.status_code == 200, res.text
    res = await set_alias(client, "192.168.1.1", "router", notes="the gateway", headers=h)
    assert res.status_code == 200, res.text
    res = await client.post("/api/alerts/rules", json={
        "name": "Disk errors", "rule_type": "pattern", "match_pattern": "I/O error", "is_regex": False,
        "filter_host": "router", "channel_id": channel_id, "threshold_count": 2,
    }, headers=h)
    assert res.status_code == 201, res.text
    res = await client.post("/api/drop-rules", json={"name": "Health checks", "message_pattern": "GET /health"}, headers=h)
    assert res.status_code == 201, res.text
    res = await client.post("/api/drop-rules", json={"app_pattern": "noisy", "message_pattern": "tick"}, headers=h)
    assert res.status_code == 201, res.text
    res = await client.post(
        "/api/severity-rules",
        json={"name": "Router errors", "app_pattern": "collectd", "sent_severity": 3, "new_severity": 6},
        headers=h,
    )
    assert res.status_code == 201, res.text
    res = await client.post("/api/saved-views", json={"name": "Router errors", "query_params": {"source": "router", "severity": "3"}}, headers=h)
    assert res.status_code == 201, res.text
    res = await client.post("/api/alerts/maintenance/schedules", json={"schedules": [{
        "id": "sched_1", "name": "Nightly backup", "recurrence": "daily", "start_time": "02:00",
        "duration_minutes": 30, "log_handling": "drop_errors", "target_host": "nas",
    }]}, headers=h)
    assert res.status_code == 200, res.text
    res = await client.post("/api/tokens", json={"name": "Home Assistant", "scopes": ["maintenance:write", "logs:read"]}, headers=h)
    assert res.status_code == 200, res.text
    return res.json()["raw_token"]


async def _export(client: AsyncClient, h: dict, **body) -> dict:
    res = await client.post("/api/config/export", json=body, headers=h)
    assert res.status_code == 200, res.text
    assert res.headers["content-disposition"].startswith('attachment; filename="logshed-config-')
    return res.json()


class TestExport:
    @pytest.mark.asyncio
    async def test_without_secrets_the_file_holds_no_secret(self, client, auth_headers):
        await _seed(client, auth_headers)
        doc = await _export(client, auth_headers)
        text = json.dumps(doc)
        assert doc["format"] == "logshed-config" and doc["version"] == 1
        assert doc["secrets_included"] is False and "secrets" not in doc
        for secret in (TARGET_URL, AI_KEY, PEM_KEY, "123456789"):
            assert secret not in text
        sections = doc["sections"]
        assert sections["notification_targets"] == [{"name": "Ops", "is_enabled": True}]
        assert sections["settings"]["daily_digest_target"] == "Ops"
        assert sections["settings"]["ai_providers"]["anthropic"] == {"ai_model": "claude-x"}
        nas = next(d for d in sections["docker_hosts"] if d["name"] == "nas")
        assert nas["has_client_key"] is True and nas["ca_cert"] == PEM_CERT
        assert sections["alert_rules"][0]["target"] == "Ops"
        assert [s["name"] for s in sections["maintenance_schedules"]] == ["Nightly backup"]
        assert "id" not in sections["maintenance_schedules"][0]
        assert "api_tokens" not in sections

    @pytest.mark.asyncio
    async def test_secrets_need_a_password_of_eight_characters(self, client, auth_headers):
        res = await client.post("/api/config/export", json={"include_secrets": True, "password": "short"}, headers=auth_headers)
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_with_secrets_they_are_encrypted_with_the_password(self, client, auth_headers):
        await _seed(client, auth_headers)
        doc = await _export(client, auth_headers, include_secrets=True, password=PASSWORD, admin_password=ADMIN_PASSWORD)
        text = json.dumps(doc)
        assert doc["secrets_included"] is True
        assert doc["secrets"]["kdf"] == "scrypt" and doc["secrets"]["n"] == 2**10
        for secret in (TARGET_URL, AI_KEY, PEM_KEY):
            assert secret not in text
        opened = config_transfer.decrypt_secrets(doc["secrets"], PASSWORD)
        assert opened["notification_urls"] == {"Ops": TARGET_URL}
        assert opened["ai_api_keys"] == {"anthropic": AI_KEY}
        assert opened["docker_client_keys"] == {"nas": PEM_KEY}
        assert [t["name"] for t in opened["api_tokens"]] == ["Home Assistant"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("admin_password", [None, "", "not the admin password"])
    async def test_secrets_need_the_admin_password(self, client, auth_headers, admin_password):
        body = {"include_secrets": True, "password": PASSWORD, "admin_password": admin_password}
        res = await client.post("/api/config/export", json=body, headers=auth_headers)
        assert res.status_code == 400
        assert res.json()["detail"] == "The admin password is incorrect."

    @pytest.mark.asyncio
    async def test_needs_sign_in(self, client):
        res = await client.post("/api/config/export", json={}, headers={"x-requested-with": "XMLHttpRequest"})
        assert res.status_code == 401


class TestMoveToAnotherServer:
    @pytest.mark.asyncio
    async def test_everything_arrives_with_its_secrets(self, client, auth_headers, tmp_path, monkeypatch):
        raw_token = await _seed(client, auth_headers)
        doc = await _export(client, auth_headers, include_secrets=True, password=PASSWORD, admin_password=ADMIN_PASSWORD)

        db_b = _use_server(tmp_path, monkeypatch, "b")
        auth_headers = _sign_in()
        res = await client.post("/api/config/import/preview", json={"file": doc, "password": PASSWORD}, headers=auth_headers)
        assert res.status_code == 200, res.text
        preview = res.json()
        assert preview["has_secrets"] is True and preview["secrets_read"] is True
        counts = {s["name"]: (s["add"], s["replace"], s["skip"]) for s in preview["sections"]}
        assert counts["notification_targets"] == (1, 0, 0)
        assert counts["docker_hosts"] == (1, 0, 0)  # nas added; the local host is the same on both
        assert counts["drop_rules"] == (2, 0, 0)
        assert counts["severity_rules"] == (1, 0, 0)
        assert counts["api_tokens"] == (1, 0, 0)
        # The preview changes nothing
        assert _rows(db_b, "SELECT COUNT(*) FROM alert_rules")[0][0] == 0

        res = await client.post("/api/config/import", json={"file": doc, "password": PASSWORD, "sections": ALL_SECTIONS}, headers=auth_headers)
        assert res.status_code == 200, res.text
        results = {s["name"]: s for s in res.json()["sections"]}
        assert all(not s["failed"] for s in results.values()), results

        channel = _rows(db_b, "SELECT id, url FROM notification_channels WHERE name = 'Ops'")[0]
        assert decrypt_value(channel["url"]) == TARGET_URL
        rule = _rows(db_b, "SELECT * FROM alert_rules")[0]
        assert (rule["name"], rule["channel_id"], rule["filter_host"], rule["is_enabled"]) == ("Disk errors", channel["id"], "router", 1)
        nas = _rows(db_b, "SELECT * FROM docker_endpoints WHERE name = 'nas'")[0]
        assert decrypt_value(nas["client_key"]) == PEM_KEY and nas["enabled"] == 1 and nas["source_alias"] == "nas-docker"
        assert [tuple(r) for r in _rows(db_b, "SELECT ip, alias, notes FROM host_aliases")] == [("192.168.1.1", "router", "the gateway")]
        assert sorted(r["message_pattern"] for r in _rows(db_b, "SELECT * FROM drop_rules")) == ["GET /health", "tick"]
        severity = _rows(db_b, "SELECT * FROM severity_rules")[0]
        assert (severity["name"], severity["app_pattern"], severity["sent_severity"], severity["new_severity"]) == (
            "Router errors", "collectd", 3, 6
        )
        assert json.loads(_rows(db_b, "SELECT query_params FROM saved_views")[0][0]) == {"source": "router", "severity": "3"}
        token = _rows(db_b, "SELECT * FROM api_tokens")[0]
        assert token["token_hash"] == hash_token(raw_token)
        assert json.loads(token["scopes"]) == ["maintenance:write", "logs:read"]

        settings = (await client.get("/api/settings", headers=auth_headers)).json()
        assert settings["ai_provider"] == "anthropic" and settings["has_ai_api_key"] is True
        assert settings["ai_model"] == "claude-x"
        assert (settings["retention_days"], settings["internal_log_level"], settings["app_url"]) == (7, "ERROR", "https://logs.example.com")
        assert settings["daily_digest_channel_id"] == channel["id"]
        assert settings["daily_digest_schedule_time"] == "07:15"
        stored = {r[0]: r[1] for r in _rows(db_b, "SELECT key, value FROM system_settings")}
        assert decrypt_value(stored["ai_api_key_anthropic"]) == AI_KEY
        schedules = json.loads(stored["maintenance_schedules"])
        assert [(s["name"], s["log_handling"], s["target_host"]) for s in schedules] == [("Nightly backup", "silence_alerts", "nas")]
        # Both servers store their secrets with AES-256-GCM, and the file carries them between the two
        assert all(v.startswith(GCM_PREFIX) for v in (channel["url"], nas["client_key"], stored["ai_api_key_anthropic"]))

        # The moved token signs in on the new server
        res = await client.get("/api/v1/logs?limit=1", headers={"Authorization": f"Bearer {raw_token}"})
        assert res.status_code == 200, res.text

    @pytest.mark.asyncio
    async def test_openrouter_travels_with_its_key_and_model_and_no_base_url(self, client, auth_headers, tmp_path, monkeypatch):
        or_key = "openrouter-test-" + "key-1234"
        res = await client.post("/api/settings", json={
            "ai_enabled": True,
            "ai_provider": "openrouter",
            "ai_providers_config": {"openrouter": {
                "ai_api_key": or_key, "ai_model": "openai/gpt-6-luna",
            }},
        }, headers=auth_headers)
        assert res.status_code == 200, res.text
        doc = await _export(client, auth_headers, include_secrets=True, password=PASSWORD, admin_password=ADMIN_PASSWORD)
        assert doc["sections"]["settings"]["ai_providers"]["openrouter"] == {
            "ai_model": "openai/gpt-6-luna",
        }
        assert or_key not in json.dumps(doc)

        db_b = _use_server(tmp_path, monkeypatch, "b")
        auth_headers = _sign_in()
        res = await client.post(
            "/api/config/import", json={"file": doc, "password": PASSWORD, "sections": ["settings"]}, headers=auth_headers
        )
        assert res.status_code == 200, res.text
        settings = (await client.get("/api/settings", headers=auth_headers)).json()
        assert settings["ai_provider"] == "openrouter" and settings["has_ai_api_key"] is True
        assert settings["ai_model"] == "openai/gpt-6-luna"
        stored = {r[0]: r[1] for r in _rows(db_b, "SELECT key, value FROM system_settings")}
        assert decrypt_value(stored["ai_api_key_openrouter"]) == or_key
        assert not stored.get("ai_base_url_openrouter")

    @pytest.mark.asyncio
    async def test_a_wrong_password_is_refused(self, client, auth_headers, tmp_path, monkeypatch):
        await _seed(client, auth_headers)
        doc = await _export(client, auth_headers, include_secrets=True, password=PASSWORD, admin_password=ADMIN_PASSWORD)
        _use_server(tmp_path, monkeypatch, "b")
        auth_headers = _sign_in()
        res = await client.post("/api/config/import/preview", json={"file": doc, "password": "not the password"}, headers=auth_headers)
        assert res.status_code == 400
        assert "password" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_without_the_secrets_a_target_is_skipped_and_a_tls_host_added_off(self, client, auth_headers, tmp_path, monkeypatch):
        await _seed(client, auth_headers)
        doc = await _export(client, auth_headers, include_secrets=True, password=PASSWORD, admin_password=ADMIN_PASSWORD)
        db_b = _use_server(tmp_path, monkeypatch, "b")
        auth_headers = _sign_in()
        # No password: the file is read without its secrets
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        preview = {s["name"]: s for s in res.json()["sections"]}
        assert res.json()["secrets_read"] is False
        assert preview["notification_targets"]["skip"] == 1
        assert "api_tokens" not in preview
        assert "TLS client key" in next(i["note"] for i in preview["docker_hosts"]["items"] if i["label"] == "nas")
        assert "will not be on this server" in preview["alert_rules"]["items"][0]["note"]

        res = await client.post("/api/config/import", json={"file": doc, "sections": ALL_SECTIONS}, headers=auth_headers)
        assert res.status_code == 200, res.text
        assert _rows(db_b, "SELECT COUNT(*) FROM notification_channels")[0][0] == 0
        nas = _rows(db_b, "SELECT enabled, client_key FROM docker_endpoints WHERE name = 'nas'")[0]
        assert (nas["enabled"], nas["client_key"]) == (0, None)
        # The rule's target did not come, so it waits turned off instead of going to every target
        rule = _rows(db_b, "SELECT channel_id, is_enabled FROM alert_rules")[0]
        assert (rule["channel_id"], rule["is_enabled"]) == (None, 0)
        stored = {r[0]: r[1] for r in _rows(db_b, "SELECT key, value FROM system_settings")}
        assert not stored.get("ai_api_key_anthropic")
        assert stored["daily_digest_channel_id"] == ""


class TestMerge:
    @pytest.mark.asyncio
    async def test_the_file_wins_and_nothing_else_is_removed(self, client, auth_headers, tmp_path, monkeypatch):
        await _seed(client, auth_headers)
        doc = await _export(client, auth_headers)

        db_b = _use_server(tmp_path, monkeypatch, "b")
        h = auth_headers = _sign_in()
        await client.post("/api/alerts/rules", json={"name": "disk ERRORS", "match_pattern": "x", "threshold_count": 50}, headers=h)
        await client.post("/api/alerts/rules", json={"name": "Only here", "match_pattern": "y"}, headers=h)
        await set_alias(client, "192.168.1.1", "old-router", headers=h)
        await client.post("/api/saved-views", json={"name": "Mine", "query_params": {"q": "a"}}, headers=h)

        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=h)
        preview = {s["name"]: s for s in res.json()["sections"]}
        assert (preview["alert_rules"]["add"], preview["alert_rules"]["replace"]) == (0, 1)
        assert (preview["host_aliases"]["add"], preview["host_aliases"]["replace"]) == (0, 1)

        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules", "host_aliases"]}, headers=h)
        results = {s["name"]: s for s in res.json()["sections"]}
        assert set(results) == {"alert_rules", "host_aliases"}
        assert results["alert_rules"]["replaced"] == 1 and results["alert_rules"]["added"] == 0

        rules = {r["name"]: r for r in _rows(db_b, "SELECT * FROM alert_rules")}
        assert set(rules) == {"Disk errors", "Only here"}
        assert (rules["Disk errors"]["threshold_count"], rules["Disk errors"]["match_pattern"]) == (2, "I/O error")
        assert [tuple(r) for r in _rows(db_b, "SELECT ip, alias FROM host_aliases")] == [("192.168.1.1", "router")]
        # Sections not ticked are not touched
        assert [r[0] for r in _rows(db_b, "SELECT name FROM saved_views")] == ["Mine"]
        assert _rows(db_b, "SELECT COUNT(*) FROM drop_rules")[0][0] == 0

    @pytest.mark.asyncio
    async def test_a_host_with_two_addresses_arrives_as_one_host(self, client, auth_headers, tmp_path, monkeypatch):
        res = await client.post(
            "/api/aliases", json={"alias": "nas", "notes": "Rack 2", "ips": ["192.168.1.20", "2001:db8::20"]}, headers=auth_headers
        )
        assert res.status_code == 200
        doc = await _export(client, auth_headers)
        # The file keeps one entry per address, as before hosts had several
        assert doc["sections"]["host_aliases"] == [
            {"ip": "192.168.1.20", "alias": "nas", "notes": "Rack 2"},
            {"ip": "2001:db8::20", "alias": "nas", "notes": "Rack 2"},
        ]

        db_b = _use_server(tmp_path, monkeypatch, "b")
        h = _sign_in()
        # Here the IPv6 address names another host, which the file's entry takes it from
        await set_alias(client, "2001:db8::20", "old-nas", headers=h)
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["host_aliases"]}, headers=h)
        assert res.status_code == 200
        assert [tuple(r) for r in _rows(db_b, "SELECT alias, notes FROM syslog_hosts")] == [("nas", "Rack 2")]
        assert sorted(tuple(r) for r in _rows(db_b, "SELECT ip, alias FROM host_aliases")) == [
            ("192.168.1.20", "nas"), ("2001:db8::20", "nas")
        ]

    @pytest.mark.asyncio
    async def test_the_local_docker_alias_and_an_address_with_one_name_arrive_as_one_host(
        self, client, auth_headers
    ):
        doc = await _export(client, auth_headers)
        # A file from 1.5.x may name the local Docker host and the same machine's syslog alike
        doc["sections"]["host_aliases"] = [
            {"ip": "192.168.1.10", "alias": "unraid", "notes": None},
            {"ip": "docker", "alias": "unraid", "notes": "Local Docker"},
        ]
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["host_aliases"]}, headers=auth_headers)
        assert res.status_code == 200, res.text
        hosts = (await client.get("/api/aliases", headers=auth_headers)).json()
        assert [(h["alias"], sorted(a["ip"] for a in h["addresses"])) for h in hosts] == [
            ("unraid", ["192.168.1.10", "docker"])
        ]

    @pytest.mark.asyncio
    async def test_an_ipv6_alias_written_in_another_form_matches_the_saved_one(self, client, auth_headers):
        await set_alias(client, "2001:db8::1", "router", headers=auth_headers)
        doc = await _export(client, auth_headers)
        # A file from before 1.5.0 kept the address as it was typed
        doc["sections"]["host_aliases"] = [{"ip": "2001:DB8:0::1", "alias": "router", "notes": None}]
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        aliases = next(s for s in res.json()["sections"] if s["name"] == "host_aliases")
        assert (aliases["add"], aliases["replace"], aliases["unchanged"]) == (0, 0, 1)

    @pytest.mark.asyncio
    async def test_importing_a_server_into_itself_changes_nothing(self, client, auth_headers, tmp_path):
        await _seed(client, auth_headers)
        doc = await _export(client, auth_headers, include_secrets=True, password=PASSWORD, admin_password=ADMIN_PASSWORD)
        res = await client.post("/api/config/import/preview", json={"file": doc, "password": PASSWORD}, headers=auth_headers)
        sections = res.json()["sections"]
        # Every match is already the same: nothing to add or replace, secrets included
        assert all(s["add"] == 0 and s["replace"] == 0 for s in sections), sections
        assert next(s for s in sections if s["name"] == "alert_rules")["unchanged"] == 1
        assert next(s for s in sections if s["name"] == "settings")["items"] == []

        res = await client.post("/api/config/import", json={"file": doc, "password": PASSWORD, "sections": ALL_SECTIONS}, headers=auth_headers)
        results = res.json()["sections"]
        assert all(not s["failed"] and s["added"] == 0 and s["replaced"] == 0 for s in results), results
        assert next(s for s in results if s["name"] == "drop_rules")["unchanged"] == 2
        assert next(s for s in results if s["name"] == "severity_rules")["unchanged"] == 1
        again = await _export(client, auth_headers)
        plain = await _export(client, auth_headers)
        assert again["sections"] == plain["sections"]
        assert again["sections"]["alert_rules"] == doc["sections"]["alert_rules"]
        assert again["sections"]["drop_rules"] == doc["sections"]["drop_rules"]


class TestHostAliasNotesAndAddressCap:
    """A file lists a host once per address; its notes and the 32-address cap are the host's."""

    FILE_15 = [
        {"ip": "10.0.0.1", "alias": "NAS", "notes": "rack 2"},
        {"ip": "fd00::1", "alias": "NAS", "notes": None},
    ]

    @pytest.mark.asyncio
    async def test_a_blank_entry_from_a_15x_file_keeps_the_hosts_note(self, client, auth_headers):
        h = auth_headers
        res = await client.post("/api/aliases", json={"alias": "NAS", "notes": "rack 2", "ips": ["10.0.0.1", "fd00::1"]}, headers=h)
        assert res.status_code == 200, res.text
        doc = await _export(client, h)
        doc["sections"]["host_aliases"] = self.FILE_15
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=h)
        aliases = next(s for s in res.json()["sections"] if s["name"] == "host_aliases")
        assert (aliases["add"], aliases["replace"], aliases["unchanged"]) == (0, 0, 2)
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["host_aliases"]}, headers=h)
        assert res.status_code == 200, res.text
        [host] = (await client.get("/api/aliases", headers=h)).json()
        assert host["notes"] == "rack 2"

    @pytest.mark.asyncio
    async def test_a_hosts_note_is_its_last_non_blank_one_or_cleared_when_all_are_blank(self, client, auth_headers):
        h = auth_headers
        await client.post("/api/aliases", json={"alias": "box", "notes": "old note", "ips": ["10.0.0.9"]}, headers=h)
        doc = await _export(client, h)
        doc["sections"]["host_aliases"] = [
            *reversed(self.FILE_15),
            {"ip": "10.0.0.2", "alias": "nas", "notes": "rack 3"},
            {"ip": "10.0.0.9", "alias": "box", "notes": "  "},
        ]
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["host_aliases"]}, headers=h)
        assert res.status_code == 200, res.text
        notes = {x["alias"]: x["notes"] for x in (await client.get("/api/aliases", headers=h)).json()}
        assert notes == {"NAS": "rack 3", "box": None}

    @pytest.mark.asyncio
    async def test_a_33rd_address_is_refused_by_name_but_import_restores_every_address(self, client, auth_headers):
        h = auth_headers
        ips = [f"10.1.0.{i}" for i in range(1, 33)]
        res = await client.post("/api/aliases", json={"alias": "big", "ips": ips}, headers=h)
        assert res.status_code == 200, res.text
        res = await client.post("/api/aliases", json={"alias": "big", "ips": ["10.1.0.99"]}, headers=h)
        assert res.status_code == 422, res.text
        assert "32" in res.json()["detail"]
        # As the v6 migration keeps every address of a host, a file restores them all
        doc = await _export(client, h)
        doc["sections"]["host_aliases"].append({"ip": "10.1.0.100", "alias": "big", "notes": None})
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["host_aliases"]}, headers=h)
        [result] = [s for s in res.json()["sections"] if s["name"] == "host_aliases"]
        assert result["failed"] == []
        [host] = (await client.get("/api/aliases", headers=h)).json()
        assert len(host["addresses"]) == 33

    def test_a_payload_of_thousands_of_addresses_is_refused_before_it_is_read(self):
        from pydantic import ValidationError

        from app.models import HostAliasCreate

        ips = [f"10.0.{i // 256 % 256}.{i % 256}" for i in range(4096)]
        assert len(HostAliasCreate(alias="big", ips=ips).ips) == 4096
        with pytest.raises(ValidationError):
            HostAliasCreate(alias="flood", ips=[*ips, "10.1.0.0"])

    @pytest.mark.asyncio
    async def test_a_host_over_the_cap_can_be_edited_without_adding_addresses(self, client, auth_headers, tmp_path):
        h = auth_headers
        host = (await client.post("/api/aliases", json={"alias": "migrated", "ips": ["10.2.0.1"]}, headers=h)).json()
        # The v6 migration joins every address of a 1.5.x alias name into one host, with no cap
        with open_db(tmp_path / "a" / "logs.db") as conn:
            conn.executemany(
                "INSERT INTO syslog_host_addresses (ip, host_id, created_at) VALUES (?, ?, '2026-10-12T00:00:00Z')",
                [(f"10.2.0.{i}", host["id"]) for i in range(2, 41)],
            )
        ips = [f"10.2.0.{i}" for i in range(1, 41)]
        res = await client.post("/api/aliases", json={"id": host["id"], "alias": "renamed", "ips": ips}, headers=h)
        assert res.status_code == 200, res.text
        assert (res.json()["alias"], len(res.json()["addresses"])) == ("renamed", 40)
        res = await client.post("/api/aliases", json={"id": host["id"], "alias": "renamed", "ips": ips[:35]}, headers=h)
        assert res.status_code == 200, res.text
        res = await client.post(
            "/api/aliases", json={"id": host["id"], "alias": "renamed", "ips": [*ips[:34], "10.2.0.99"]}, headers=h
        )
        assert res.status_code == 422, res.text


class TestCertificateNameAliases:
    @pytest.mark.asyncio
    async def test_certificate_names_go_with_their_host_and_move_from_another(self, client, auth_headers, tmp_path, monkeypatch):
        h = auth_headers
        res = await client.post(
            "/api/aliases",
            json={"alias": "vps", "notes": "rented", "ips": ["203.0.113.7"], "certificate_names": ["vps.example"]},
            headers=h,
        )
        assert res.status_code == 200, res.text
        await client.post("/api/aliases", json={"alias": "router", "certificate_names": ["router.example"]}, headers=h)
        doc = await _export(client, h)
        entries = doc["sections"]["host_aliases"]
        assert {"certificate_name": "vps.example", "alias": "vps", "notes": "rented"} in entries
        assert {"certificate_name": "router.example", "alias": "router", "notes": None} in entries

        db_b = _use_server(tmp_path, monkeypatch, "b")
        h = _sign_in()
        await client.post("/api/aliases", json={"alias": "old", "certificate_names": ["VPS.example"]}, headers=h)
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=h)
        preview = {s["name"]: s for s in res.json()["sections"]}
        assert (preview["host_aliases"]["add"], preview["host_aliases"]["replace"]) == (2, 1)

        res = await client.post("/api/config/import", json={"file": doc, "sections": ["host_aliases"]}, headers=h)
        assert res.status_code == 200, res.text
        rows = _rows(
            db_b,
            "SELECT c.name, h.alias, h.notes FROM syslog_host_certificates c JOIN syslog_hosts h ON h.id = c.host_id ORDER BY c.name",
        )
        assert [tuple(r) for r in rows] == [("router.example", "router", None), ("vps.example", "vps", "rented")]
        # The host left with no address or certificate name is gone
        assert [r[0] for r in _rows(db_b, "SELECT alias FROM syslog_hosts ORDER BY alias")] == ["router", "vps"]

        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=h)
        aliases = {s["name"]: s for s in res.json()["sections"]}["host_aliases"]
        assert (aliases["add"], aliases["replace"]) == (0, 0)


class TestFilesRefused:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("document, detail", [
        ({"alert_rules": []}, "not a LogShed configuration"),
        ({"format": "logshed-config", "version": 99, "sections": {}}, "newer version"),
        ({"format": "logshed-config", "version": 1, "sections": {"alert_rules": {}}}, "not a list"),
    ])
    async def test_unreadable_files(self, client, auth_headers, document, detail):
        res = await client.post("/api/config/import/preview", json={"file": document}, headers=auth_headers)
        assert res.status_code == 422
        assert detail in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_an_unknown_section_name_is_refused(self, client, auth_headers):
        doc = {"format": "logshed-config", "version": 1, "sections": {}}
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["logs"]}, headers=auth_headers)
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_a_bad_item_fails_alone(self, client, auth_headers):
        doc = {"format": "logshed-config", "version": 1, "sections": {"drop_rules": [
            {"name": "bad", "message_pattern": "(", "is_regex": True},
            {"name": "good", "message_pattern": "fine"},
        ]}}
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["drop_rules"]}, headers=auth_headers)
        result = res.json()["sections"][0]
        assert result["added"] == 1
        assert [f["label"] for f in result["failed"]] == ["bad"]


def _file(sections: dict, secrets: dict | None = None) -> dict:
    doc = {"format": "logshed-config", "version": 1, "sections": sections}
    if secrets is not None:
        doc["secrets"] = config_transfer.encrypt_secrets(secrets, PASSWORD)
    return doc


def _store_schedules(db_file: Path, schedules: list) -> None:
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        "INSERT INTO system_settings (key, value, updated_at, is_encrypted) VALUES ('maintenance_schedules', ?, '', 0) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps(schedules),),
    )
    conn.commit()
    conn.close()


class TestImportEdges:
    @pytest.mark.asyncio
    async def test_a_blank_alias_is_skipped_and_the_rest_of_the_file_imports(self, client, auth_headers):
        doc = _file({
            "host_aliases": [
                {"ip": "10.0.0.1", "alias": " "},
                "not an object",
                {"certificate_name": "nas.lan", "alias": ""},
                {"ip": "10.0.0.2", "alias": "nas", "notes": "attic"},
            ],
            "drop_rules": [{"name": "ticks", "message_pattern": "tick"}],
        })
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        assert res.status_code == 200, res.text
        aliases = next(s for s in res.json()["sections"] if s["name"] == "host_aliases")
        assert (aliases["add"], aliases["skip"]) == (1, 3)
        res = await client.post(
            "/api/config/import", json={"file": doc, "sections": ["host_aliases", "drop_rules"]}, headers=auth_headers
        )
        assert [(s["added"], s["skipped"], s["failed"]) for s in res.json()["sections"]] == [(1, 3, []), (1, 0, [])]

    @pytest.mark.asyncio
    async def test_a_drop_rules_log_pattern_moves_with_it_where_the_rule_can_keep_it(self, client, auth_headers, tmp_path):
        template = "Poster for <*> [<**>]"
        doc = _file({"drop_rules": [
            {"name": "from a pattern", "message_pattern": r"^\s*Poster\s+for\s+\S+\s*\[[^\]]+\]", "is_regex": True,
             "pattern_template": template},
            {"name": "plain", "message_pattern": "Poster for", "is_regex": False, "pattern_template": template},
            {"name": "older file", "message_pattern": "tick"},
        ]})
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["drop_rules"]}, headers=auth_headers)
        result = res.json()["sections"][0]
        assert result["added"] == 3 and not result["failed"], res.text
        db = tmp_path / "a" / "logs.db"
        rows = _rows(db, "SELECT name, pattern_template FROM drop_rules ORDER BY id")
        assert [tuple(r) for r in rows] == [("from a pattern", template), ("plain", None), ("older file", None)]
        exported = (await _export(client, auth_headers))["sections"]["drop_rules"]
        assert [r["pattern_template"] for r in exported] == [template, None, None]

    @pytest.mark.asyncio
    async def test_a_replace_restores_or_clears_the_log_pattern_and_then_is_unchanged(self, client, auth_headers, tmp_path):
        template = "Poster for <*> [<**>]"
        regex = r"^\s*Poster\s+for\s+\S+\s*\[[^\]]+\]"
        db = tmp_path / "a" / "logs.db"
        made = {"name": "posters", "message_pattern": regex, "is_regex": True, "pattern_template": template}
        res = await client.post("/api/config/import", json={"file": _file({"drop_rules": [made]}), "sections": ["drop_rules"]},
                                headers=auth_headers)
        assert res.json()["sections"][0]["added"] == 1, res.text
        rule_id = _rows(db, "SELECT id FROM drop_rules WHERE name = 'posters'")[0][0]
        exported = (await _export(client, auth_headers))["sections"]["drop_rules"][0]
        assert exported["pattern_template"] == template
        # Edited on this server: a new expression, so no pattern
        res = await client.put(f"/api/drop-rules/{rule_id}", json={"message_pattern": "^Poster"}, headers=auth_headers)
        assert res.status_code == 200 and res.json()["pattern_template"] is None
        without = {k: v for k, v in exported.items() if k != "pattern_template"}
        # The backup puts the expression and its pattern back; a file without a pattern clears it
        for wanted, doc_rule in ((template, exported), (None, without)):
            doc = _file({"drop_rules": [doc_rule]})
            res = await client.post("/api/config/import", json={"file": doc, "sections": ["drop_rules"]}, headers=auth_headers)
            assert res.json()["sections"][0]["replaced"] == 1, res.text
            row = _rows(db, f"SELECT message_pattern, pattern_template FROM drop_rules WHERE id = {rule_id}")[0]
            assert tuple(row) == (regex, wanted)
            res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
            drops = next(s for s in res.json()["sections"] if s["name"] == "drop_rules")
            assert (drops["replace"], drops["unchanged"]) == (0, 1), drops

    @pytest.mark.asyncio
    async def test_the_local_docker_host_keeps_this_servers_address(self, client, auth_headers, tmp_path):
        db = tmp_path / "a" / "logs.db"
        before = _rows(db, "SELECT url FROM docker_endpoints WHERE id = 1")[0][0]
        doc = _file({"docker_hosts": [{"name": "Primary Docker", "local": True, "url": "tcp://192.168.1.70:2375",
                                       "source_alias": "docker", "enabled": True, "exclude_containers": "noisy"}]})
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["docker_hosts"]}, headers=auth_headers)
        assert res.json()["sections"][0]["replaced"] == 1, res.text
        row = _rows(db, "SELECT url, exclude_containers FROM docker_endpoints WHERE id = 1")[0]
        assert (row["url"], row["exclude_containers"]) == (before, "noisy")

    @pytest.mark.asyncio
    async def test_a_schedule_stored_before_its_fields_existed_is_not_the_same(self, client, auth_headers, tmp_path):
        old = {"id": "s1", "name": "Nightly", "enabled": True, "recurrence": "daily", "start_time": "02:00",
               "duration_minutes": 60, "day_of_week": 0, "day_of_month": 1}
        _store_schedules(tmp_path / "a" / "logs.db", [old])
        doc = _file({"maintenance_schedules": [{**{k: v for k, v in old.items() if k != "id"},
                                                "log_handling": "drop_errors", "target_host": "nas"}]})
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        assert res.json()["sections"][0]["replace"] == 1

    @pytest.mark.asyncio
    async def test_one_schedule_save_refused_is_reported_and_the_rest_goes_on(self, client, auth_headers, tmp_path):
        db = tmp_path / "a" / "logs.db"
        # A row saved before start times were checked
        _store_schedules(db, [{"id": "s1", "name": "Old", "recurrence": "daily", "start_time": "25:00", "duration_minutes": 60}])
        doc = _file({
            "maintenance_schedules": [{"name": "New", "recurrence": "daily", "start_time": "03:00", "duration_minutes": 30}],
            "saved_views": [{"name": "After", "query_params": {"q": "x"}}],
        })
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["maintenance_schedules", "saved_views"]}, headers=auth_headers)
        assert res.status_code == 200, res.text
        results = {s["name"]: s for s in res.json()["sections"]}
        assert results["maintenance_schedules"]["added"] == 0
        assert results["maintenance_schedules"]["failed"][0]["error"].startswith("Nothing saved")
        assert results["saved_views"]["added"] == 1

    @pytest.mark.asyncio
    async def test_the_same_token_twice_fails_once(self, client, auth_headers):
        token = {"name": "HA", "token_hash": "a" * 64, "token_prefix": "ls_live_a...", "scopes": ["logs:read"], "expires_at": None}
        doc = _file({}, {"api_tokens": [token, {**token, "name": "HA again"}]})
        res = await client.post("/api/config/import", json={"file": doc, "password": PASSWORD, "sections": ["api_tokens"]}, headers=auth_headers)
        assert res.status_code == 200, res.text
        result = res.json()["sections"][0]
        assert (result["added"], len(result["failed"])) == (1, 1)

    @pytest.mark.asyncio
    async def test_severity_rules_with_one_name_are_matched_by_the_lines_they_change(self, client, auth_headers):
        # The default name repeats: two rules called "collectd as Info" are two rules
        await client.post("/api/severity-rules", json={
            "app_pattern": "collectd", "sent_severity": 3, "new_severity": 6,
        }, headers=auth_headers)
        rule = {"name": "collectd as Info", "source_pattern": None, "app_pattern": "collectd", "message_pattern": "*",
                "is_regex": False, "sent_severity": 3, "new_severity": 6, "is_enabled": True}
        other = {**rule, "sent_severity": 4}
        doc = _file({"severity_rules": [rule, other, {**other, "new_severity": 5}]})
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        assert res.status_code == 200, res.text
        [section] = res.json()["sections"]
        assert (section["add"], section["replace"], section["skip"], section["unchanged"]) == (1, 0, 1, 1)

        res = await client.post("/api/config/import", json={"file": doc, "sections": ["severity_rules"]}, headers=auth_headers)
        assert res.status_code == 200, res.text
        rules = (await client.get("/api/severity-rules", headers=auth_headers)).json()
        assert sorted((r["sent_severity"], r["new_severity"]) for r in rules) == [(3, 6), (4, 6)]

    @pytest.mark.asyncio
    async def test_a_token_whose_expiry_cannot_be_read_is_skipped(self, client, auth_headers):
        doc = _file({}, {"api_tokens": [{"name": "HA", "token_hash": "b" * 64, "scopes": ["logs:read"], "expires_at": "soon"}]})
        res = await client.post("/api/config/import/preview", json={"file": doc, "password": PASSWORD}, headers=auth_headers)
        assert res.json()["sections"][0]["skip"] == 1

    @pytest.mark.asyncio
    async def test_a_rule_whose_target_is_left_out_says_it_was_turned_off(self, client, auth_headers):
        doc = _file({
            "notification_targets": [{"name": "Pager", "is_enabled": True}],
            "alert_rules": [{"name": "Fan", "rule_type": "pattern", "match_pattern": "fan", "target": "Pager", "is_enabled": True}],
        }, {"notification_urls": {"Pager": TARGET_URL}})
        res = await client.post("/api/config/import/preview", json={"file": doc, "password": PASSWORD}, headers=auth_headers)
        rules = next(s for s in res.json()["sections"] if s["name"] == "alert_rules")
        assert "import Notification targets too" in rules["items"][0]["note"]
        res = await client.post("/api/config/import", json={"file": doc, "password": PASSWORD, "sections": ["alert_rules"]}, headers=auth_headers)
        assert any("Turned off" in n for n in res.json()["sections"][0]["notes"])

    @pytest.mark.asyncio
    async def test_settings_about_how_the_server_is_reached_are_named(self, client, auth_headers):
        doc = _file({"settings": {"cookie_secure": True, "internal_log_level": "ERROR"}})
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        notes = res.json()["sections"][0]["notes"]
        assert any(n.startswith("cookie_secure describe") and "plain HTTP" in n for n in notes)

    @pytest.mark.asyncio
    async def test_an_older_file_with_fallback_models_and_a_thinking_level_still_imports(self, client, auth_headers, tmp_path):
        doc = _file({"settings": {
            "ai_provider": "gemini",
            "ai_thinking_level": "high",
            "ai_timeout": 60.0,
            "ai_providers": {"gemini": {"ai_model": "gemini-2.5-flash", "ai_fallback_models": "gemini-2.0-flash"}},
        }})
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        notes = res.json()["sections"][0]["notes"]
        assert any(n.startswith("The AI thinking level in the file is no longer a setting") for n in notes)
        assert any(n.startswith("AI fallback models in the file are no longer a setting") for n in notes)

        res = await client.post("/api/config/import", json={"file": doc, "sections": ["settings"]}, headers=auth_headers)
        assert res.status_code == 200, res.text
        assert not res.json()["sections"][0]["failed"]
        settings = (await client.get("/api/settings", headers=auth_headers)).json()
        assert settings["ai_provider"] == "gemini" and settings["ai_model"] == "gemini-2.5-flash"
        assert settings["ai_timeout"] == 60.0
        stored = {r[0] for r in _rows(tmp_path / "a" / "logs.db", "SELECT key FROM system_settings")}
        assert not any(k.startswith(("ai_fallback_models", "ai_thinking")) for k in stored)

    @pytest.mark.asyncio
    async def test_a_changed_base_url_that_clears_a_key_is_reported(self, client, auth_headers):
        await client.post("/api/settings", json={"ai_providers_config": {"openai": {"ai_api_key": "sk-" + "kept", "ai_base_url": "https://a.example.com/v1"}}}, headers=auth_headers)
        doc = _file({"settings": {"ai_providers": {"openai": {"ai_base_url": "https://b.example.com/v1"}}}})
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["settings"]}, headers=auth_headers)
        assert any("openai API key was cleared" in n for n in res.json()["sections"][0]["notes"])

    @pytest.mark.asyncio
    async def test_a_base_url_whose_name_resolves_to_metadata_fails_the_settings_section(self, client, auth_headers):
        async def _resolve(host: str) -> list[str]:
            return ["169.254.169.254"] if host == "meta.example" else []

        doc = _file({"settings": {"ai_providers": {"openai_compatible": {"ai_base_url": "http://meta.example/v1"}}}})
        with patch("app.core.net_guard.resolve_host_addresses", side_effect=_resolve):
            res = await client.post("/api/config/import", json={"file": doc, "sections": ["settings"]}, headers=auth_headers)
        failed = res.json()["sections"][0]["failed"]
        assert failed and "link-local or cloud metadata" in failed[0]["error"]
        settings = (await client.get("/api/settings", headers=auth_headers)).json()
        assert settings["ai_providers_config"]["openai_compatible"]["ai_base_url"] in (None, "")

    @pytest.mark.asyncio
    async def test_key_settings_beyond_the_bounds_are_refused(self, client, auth_headers):
        doc = _file({}, {"api_tokens": []})
        doc["secrets"]["r"] = 16
        res = await client.post("/api/config/import/preview", json={"file": doc, "password": PASSWORD}, headers=auth_headers)
        assert res.status_code == 422


class TestQuietSourceRules:
    @pytest.mark.asyncio
    async def test_a_silence_rule_travels_with_its_recovery_choice(self, client, auth_headers, tmp_path, monkeypatch):
        await client.post("/api/alerts/rules", json={
            "name": "Quiet", "rule_type": "silence", "window_seconds": 1800, "notify_recovery": False,
        }, headers=auth_headers)
        doc = await _export(client, auth_headers)
        [rule] = doc["sections"]["alert_rules"]
        assert (rule["rule_type"], rule["notify_recovery"]) == ("silence", False)

        db_b = _use_server(tmp_path, monkeypatch, "b")
        h = _sign_in()
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules"]}, headers=h)
        assert res.json()["sections"][0]["added"] == 1
        row = _rows(db_b, "SELECT rule_type, window_seconds, notify_recovery FROM alert_rules")[0]
        assert tuple(row) == ("silence", 1800, 0)

    @pytest.mark.asyncio
    async def test_a_file_from_before_the_recovery_choice_leaves_a_rule_unchanged(self, client, auth_headers):
        await client.post("/api/alerts/rules", json={"name": "Fan", "rule_type": "pattern", "match_pattern": "fan"}, headers=auth_headers)
        doc = await _export(client, auth_headers)
        for rule in doc["sections"]["alert_rules"]:
            del rule["notify_recovery"]
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        rules = next(s for s in res.json()["sections"] if s["name"] == "alert_rules")
        assert (rules["replace"], rules["unchanged"]) == (0, 1)

    @pytest.mark.asyncio
    async def test_a_silence_rule_with_a_window_too_short_fails_alone(self, client, auth_headers):
        doc = _file({"alert_rules": [
            {"name": "Quiet", "rule_type": "silence", "window_seconds": 60, "is_enabled": True},
            {"name": "Fan", "rule_type": "pattern", "match_pattern": "fan", "is_enabled": True},
        ]})
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules"]}, headers=auth_headers)
        [section] = res.json()["sections"]
        assert section["added"] == 1
        assert [f["label"] for f in section["failed"]] == ["Quiet"] and "5 minutes" in section["failed"][0]["error"]


class TestGroupedThresholdConfigTransfer:
    @pytest.mark.asyncio
    async def test_group_by_round_trips_and_pre_150_file_clears_it_on_replace(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        await client.post("/api/alerts/rules", json={
            "name": "SSH Per Host", "rule_type": "threshold", "group_by": "host",
            "threshold_count": 5, "window_seconds": 300,
        }, headers=auth_headers)
        doc = await _export(client, auth_headers)
        [rule] = doc["sections"]["alert_rules"]
        assert rule["group_by"] == "host"

        db_b = _use_server(tmp_path, monkeypatch, "b")
        h = _sign_in()
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules"]}, headers=h)
        assert res.json()["sections"][0]["added"] == 1
        assert _rows(db_b, "SELECT group_by FROM alert_rules")[0][0] == "host"

        # A pre-1.5.0 file without group_by replaces the grouped rule back to ungrouped (NULL)
        del doc["sections"]["alert_rules"][0]["group_by"]
        res2 = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules"]}, headers=h)
        assert res2.json()["sections"][0]["replaced"] == 1
        assert _rows(db_b, "SELECT group_by FROM alert_rules")[0][0] is None


    @pytest.mark.asyncio
    async def test_a_pre_150_file_turns_the_recovery_notice_back_on_as_its_preview_says(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        await client.post("/api/alerts/rules", json={
            "name": "Quiet NAS", "rule_type": "silence", "window_seconds": 600, "notify_recovery": False,
        }, headers=auth_headers)
        doc = await _export(client, auth_headers)
        del doc["sections"]["alert_rules"][0]["notify_recovery"]

        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules"]}, headers=auth_headers)
        assert res.json()["sections"][0]["replaced"] == 1
        rows = await client.get("/api/alerts/rules", headers=auth_headers)
        assert [r["notify_recovery"] for r in rows.json()] == [True]


class TestHistoryOnlyRuleConfigTransfer:
    @pytest.mark.asyncio
    async def test_notify_round_trips_and_a_pre_150_file_makes_the_rule_notify(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        await client.post("/api/alerts/rules", json={
            "name": "Fan", "rule_type": "pattern", "match_pattern": "fan", "notify": False,
        }, headers=auth_headers)
        doc = await _export(client, auth_headers)
        [rule] = doc["sections"]["alert_rules"]
        assert (rule["notify"], rule["target"]) == (False, None)

        db_b = _use_server(tmp_path, monkeypatch, "b")
        h = _sign_in()
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules"]}, headers=h)
        assert res.json()["sections"][0]["added"] == 1
        assert tuple(_rows(db_b, "SELECT notify, channel_id FROM alert_rules")[0]) == (0, None)

        # A file from before notify existed: its rules notify, so the History-only rule is replaced
        del doc["sections"]["alert_rules"][0]["notify"]
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules"]}, headers=h)
        assert res.json()["sections"][0]["replaced"] == 1
        assert _rows(db_b, "SELECT notify FROM alert_rules")[0][0] == 1

    @pytest.mark.asyncio
    async def test_a_pre_150_file_leaves_a_notifying_rule_unchanged(self, client, auth_headers):
        await client.post("/api/alerts/rules", json={"name": "Fan", "rule_type": "pattern", "match_pattern": "fan"}, headers=auth_headers)
        doc = await _export(client, auth_headers)
        for rule in doc["sections"]["alert_rules"]:
            del rule["notify"]
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        rules = next(s for s in res.json()["sections"] if s["name"] == "alert_rules")
        assert (rules["replace"], rules["unchanged"]) == (0, 1)

    @pytest.mark.asyncio
    async def test_a_history_only_rule_naming_a_missing_target_stays_on(self, client, auth_headers, tmp_path):
        doc = _file({"alert_rules": [
            {"name": "Fan", "rule_type": "pattern", "match_pattern": "fan", "is_enabled": True,
             "notify": False, "target": "Gone"},
        ]})
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        rules = next(s for s in res.json()["sections"] if s["name"] == "alert_rules")
        assert all(not item.get("note") for item in rules["items"])
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules"]}, headers=auth_headers)
        assert res.json()["sections"][0]["added"] == 1
        listed = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        assert [(r["is_enabled"], r["notify"], r["channel_id"]) for r in listed] == [(True, False, None)]

    @pytest.mark.asyncio
    async def test_show_severity_rewrite_markers_round_trips_through_export_and_import(self, client, auth_headers):
        res = await client.post("/api/settings", json={"show_severity_rewrite_markers": False}, headers=auth_headers)
        assert res.status_code == 200
        doc = await _export(client, auth_headers)
        assert doc["sections"]["settings"]["show_severity_rewrite_markers"] is False

        # Flip back to True, then import the exported config and verify it restores False
        await client.post("/api/settings", json={"show_severity_rewrite_markers": True}, headers=auth_headers)
        assert (await client.get("/api/settings", headers=auth_headers)).json()["show_severity_rewrite_markers"] is True

        preview = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        settings_sec = next(s for s in preview.json()["sections"] if s["name"] == "settings")
        assert settings_sec["replace"] >= 1

        imp = await client.post("/api/config/import", json={"file": doc, "sections": ["settings"]}, headers=auth_headers)
        assert imp.status_code == 200
        assert (await client.get("/api/settings", headers=auth_headers)).json()["show_severity_rewrite_markers"] is False


class TestEnvironmentShadowedSettings:
    @pytest.mark.asyncio
    async def test_import_stores_settings_a_variable_sets_and_says_so(self, client, auth_headers, tmp_path, monkeypatch):
        monkeypatch.setenv("APP_URL", "https://env.example.com")
        monkeypatch.setenv("LOGSHED_INTERNAL_LOG_LEVEL", "ERROR")
        monkeypatch.setenv("OIDC_CLIENT_SECRET", "env-" + "client-value")
        invalidate_settings_cache()
        doc = _file(
            {"settings": {"app_url": "https://old.example.com", "internal_log_level": "DEBUG", "cookie_secure": True}},
            {"oidc_client_secret": "file-" + "client-value"},
        )
        res = await client.post("/api/config/import/preview", json={"file": doc, "password": PASSWORD}, headers=auth_headers)
        notes = next(s for s in res.json()["sections"] if s["name"] == "settings")["notes"]
        for key, name in (("app_url", "APP_URL"), ("internal_log_level", "LOGSHED_INTERNAL_LOG_LEVEL"),
                          ("oidc_client_secret", "OIDC_CLIENT_SECRET")):
            assert f"{key} is set by {name} on this server: the imported value is saved and takes effect only if {name} is removed." in notes
        # Only settings the environment does not set are named as how the old server was reached
        assert any(n.startswith("cookie_secure describe") for n in notes)
        assert not any(n.startswith("app_url") and "describe" in n for n in notes)

        res = await client.post(
            "/api/config/import", json={"file": doc, "password": PASSWORD, "sections": ["settings"]}, headers=auth_headers
        )
        result = res.json()["sections"][0]
        assert not result["failed"], res.text
        assert any(n.startswith("app_url is set by APP_URL") for n in result["notes"])
        stored = {r[0]: r[1] for r in _rows(tmp_path / "a" / "logs.db", "SELECT key, value FROM system_settings")}
        assert stored["app_url"] == "https://old.example.com" and stored["internal_log_level"] == "DEBUG"
        body = (await client.get("/api/settings", headers=auth_headers)).json()
        assert body["app_url"] == "https://env.example.com" and body["internal_log_level"] == "ERROR"
        assert body["oidc"]["client_secret"] == ""

    @pytest.mark.asyncio
    async def test_import_stores_the_local_docker_fields_variables_set_and_says_so(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("DOCKER_HOST", "tcp://socket-proxy:2375")
        monkeypatch.setenv("ENABLE_DOCKER", "true")
        monkeypatch.setenv("DOCKER_EXCLUDE_CONTAINERS", "env-excluded")
        local = {"local": True, "source_alias": "docker", "enabled": False, "exclude_containers": "file-excluded"}
        doc = _file({"docker_hosts": [local]})
        res = await client.post("/api/config/import/preview", json={"file": doc}, headers=auth_headers)
        notes = next(s for s in res.json()["sections"] if s["name"] == "docker_hosts")["notes"]
        assert notes == [
            "Primary Docker's enabled is set by ENABLE_DOCKER on this server: the imported value is saved and "
            "takes effect only if ENABLE_DOCKER is removed.",
            "Primary Docker's exclude_containers is set by DOCKER_EXCLUDE_CONTAINERS on this server: the imported "
            "value is saved and takes effect only if DOCKER_EXCLUDE_CONTAINERS is removed.",
        ]  # the import never writes the local host's URL, so DOCKER_HOST shadows nothing

        res = await client.post("/api/config/import", json={"file": doc, "sections": ["docker_hosts"]}, headers=auth_headers)
        assert not res.json()["sections"][0]["failed"], res.text
        row = _rows(tmp_path / "a" / "logs.db", "SELECT url, enabled, exclude_containers FROM docker_endpoints WHERE id = 1")[0]
        assert (row["enabled"], row["exclude_containers"]) == (0, "file-excluded")
        assert row["url"] == "unix:///var/run/docker.sock"
        host = (await client.get("/api/docker/hosts", headers=auth_headers)).json()[0]
        assert (host["url"], host["enabled"], host["exclude_containers"]) == ("tcp://socket-proxy:2375", True, "env-excluded")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("env_days,imported,stored", [("7", 20, "20"), ("90", 60, "30")])
    async def test_retention_a_variable_sets_is_saved_within_the_limit_without_it(
        self, client, auth_headers, tmp_path, monkeypatch, env_days, imported, stored
    ):
        """The saved value applies once MAX_RETENTION_DAYS is removed, so it is capped at 30, not at the variable."""
        monkeypatch.setenv("MAX_RETENTION_DAYS", env_days)
        invalidate_settings_cache()
        doc = _file({"settings": {"retention_days": imported}})
        res = await client.post(
            "/api/config/import", json={"file": doc, "password": PASSWORD, "sections": ["settings"]}, headers=auth_headers
        )
        result = res.json()["sections"][0]
        assert not result["failed"], res.text
        assert _rows(tmp_path / "a" / "logs.db", "SELECT value FROM system_settings WHERE key = 'retention_days'")[0][0] == stored
        capped = [n for n in result["notes"] if n.startswith("Retention saved as")]
        assert capped == ([] if stored == str(imported) else ["Retention saved as 30 days: once MAX_RETENTION_DAYS is removed, this server allows 1 to 30."])
        assert (await client.get("/api/settings", headers=auth_headers)).json()["max_retention_days"] == int(env_days)

    @pytest.mark.asyncio
    async def test_a_timeout_above_the_limit_is_imported_as_the_limit_with_a_note(self, client, auth_headers, tmp_path):
        """Older versions saved timeouts with no upper limit; such a file still imports its whole settings section."""
        doc = _file({"settings": {"ai_timeout": 7200, "syslog_tcp_inactivity_timeout": 100000, "app_url": "https://logs.example.com"}})
        res = await client.post(
            "/api/config/import", json={"file": doc, "password": PASSWORD, "sections": ["settings"]}, headers=auth_headers
        )
        result = res.json()["sections"][0]
        assert not result["failed"], res.text
        stored = dict(_rows(tmp_path / "a" / "logs.db", "SELECT key, value FROM system_settings"))
        assert (float(stored["ai_timeout"]), float(stored["syslog_tcp_inactivity_timeout"])) == (3600.0, 86400.0)
        assert stored["app_url"] == "https://logs.example.com"
        assert [n for n in result["notes"] if "the largest this server allows" in n] == [
            "AI request timeout set to 3600 seconds, the largest this server allows (the file has 7200).",
            "Syslog TCP inactivity timeout set to 86400 seconds, the largest this server allows (the file has 100000).",
        ]

    @pytest.mark.asyncio
    async def test_the_per_ip_syslog_limit_travels_in_the_file(self, client, auth_headers, tmp_path, monkeypatch):
        assert (await client.post("/api/settings", json={"syslog_max_tcp_connections_per_ip": 7}, headers=auth_headers)).status_code == 200
        doc = await _export(client, auth_headers)
        assert doc["sections"]["settings"]["syslog_max_tcp_connections_per_ip"] == 7
        db_b = _use_server(tmp_path, monkeypatch, "b")
        auth_headers = _sign_in()
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["settings"]}, headers=auth_headers)
        assert not res.json()["sections"][0]["failed"], res.text
        assert _rows(db_b, "SELECT value FROM system_settings WHERE key = 'syslog_max_tcp_connections_per_ip'")[0][0] == "7"
        assert (await client.get("/api/settings", headers=auth_headers)).json()["syslog_max_tcp_connections_per_ip"] == 7


def _section(res, name: str) -> dict:
    assert res.status_code == 200, res.text
    return next(s for s in res.json()["sections"] if s["name"] == name)


NAMED = ["notification_targets", "alert_rules", "drop_rules", "maintenance_schedules", "settings"]
URL_1, URL_2 = "https://discord.com/api/webhooks/1/one", "https://discord.com/api/webhooks/2/two"


async def _seed_same_names(client, h) -> list[int]:
    """Two of everything under one name, each rule and the digest on the second target; returns the target ids."""
    ids = []
    for url in (URL_1, URL_2):
        res = await client.post("/api/notifications/channels", json={"name": "Discord", "url": url}, headers=h)
        ids.append(res.json()["id"])
    for pattern, channel in (("fan", ids[0]), ("disk", ids[1])):
        res = await client.post("/api/alerts/rules", json={
            "name": "Hardware", "rule_type": "pattern", "match_pattern": pattern, "channel_id": channel,
        }, headers=h)
        assert res.status_code == 201, res.text
    for pattern in ("GET /health", "GET /metrics"):
        res = await client.post("/api/drop-rules", json={"name": "nginx", "app_pattern": "nginx", "message_pattern": pattern}, headers=h)
        assert res.status_code == 201, res.text
    res = await client.post("/api/alerts/maintenance/schedules", json={"schedules": [
        {"id": f"sched_{i}", "name": "Backup", "recurrence": "daily", "start_time": start, "duration_minutes": 30,
         "log_handling": "silence_alerts"} for i, start in enumerate(("02:00", "14:00"))
    ]}, headers=h)
    assert res.status_code == 200, res.text
    res = await client.post("/api/settings", json={"daily_digest_channel_id": ids[1]}, headers=h)
    assert res.status_code == 200, res.text
    return ids


def _state(db: Path) -> dict:
    """What the items of one name are, with the URL each rule and the digest send to."""
    urls = {r["id"]: decrypt_value(r["url"]) for r in _rows(db, "SELECT id, url FROM notification_channels")}
    settings = {r["key"]: r["value"] for r in _rows(db, "SELECT key, value FROM system_settings")}
    return {
        "urls": sorted(urls.values()),
        "alerts": sorted((r["match_pattern"], urls.get(r["channel_id"]), r["is_enabled"]) for r in _rows(db, "SELECT * FROM alert_rules")),
        "drops": sorted(r["message_pattern"] for r in _rows(db, "SELECT * FROM drop_rules")),
        "schedules": sorted(s["start_time"] for s in json.loads(settings["maintenance_schedules"])),
        "digest": urls.get(int(settings["daily_digest_channel_id"])),
    }


SAME_NAMES = {
    "urls": [URL_1, URL_2],
    "alerts": [("disk", URL_2, 1), ("fan", URL_1, 1)],
    "drops": ["GET /health", "GET /metrics"],
    "schedules": ["02:00", "14:00"],
    "digest": URL_2,
}


class TestSameNames:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_secrets", [True, False])
    async def test_into_the_same_server_everything_is_unchanged(self, client, auth_headers, tmp_path, with_secrets):
        await _seed_same_names(client, auth_headers)
        secrets = {"include_secrets": True, "password": PASSWORD, "admin_password": ADMIN_PASSWORD} if with_secrets else {}
        doc = await _export(client, auth_headers, **secrets)
        body = {"file": doc, "password": PASSWORD if with_secrets else None}
        res = await client.post("/api/config/import/preview", json=body, headers=auth_headers)
        for name in NAMED[:-1]:
            section = _section(res, name)
            assert (section["unchanged"], section["add"], section["replace"], section["skip"]) == (2, 0, 0, 0), section
        assert _section(res, "settings")["items"] == [] and not any("digest" in n for n in _section(res, "settings")["notes"])
        res = await client.post("/api/config/import", json={**body, "sections": NAMED}, headers=auth_headers)
        assert res.status_code == 200, res.text
        assert _state(tmp_path / "a" / "logs.db") == SAME_NAMES

    @pytest.mark.asyncio
    async def test_into_an_empty_server_every_item_arrives_with_its_own_target(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        await _seed_same_names(client, auth_headers)
        doc = await _export(client, auth_headers, include_secrets=True, password=PASSWORD, admin_password=ADMIN_PASSWORD)
        db = _use_server(tmp_path, monkeypatch, "b")
        h = _sign_in()
        res = await client.post("/api/config/import", json={"file": doc, "password": PASSWORD, "sections": NAMED}, headers=h)
        for name in NAMED[:-1]:
            section = _section(res, name)
            assert (section["added"], section["failed"], section["notes"]) == (2, [], []), section
        assert _state(db) == SAME_NAMES
        # And again: nothing to do
        res = await client.post("/api/config/import/preview", json={"file": doc, "password": PASSWORD}, headers=h)
        assert all(_section(res, name)["unchanged"] == 2 for name in NAMED[:-1])

    @pytest.mark.asyncio
    async def test_a_changed_item_replaces_the_one_left_over(self, client, auth_headers, tmp_path):
        await _seed_same_names(client, auth_headers)
        doc = await _export(client, auth_headers)
        # The second of each is as it was; the first is another one, and there is a third
        for name, field, value in (("drop_rules", "message_pattern", "GET /ready"), ("maintenance_schedules", "start_time", "05:00")):
            items = doc["sections"][name]
            items.insert(0, {**items[0], field: value})
            items[1][field] = value[:-1] + "1"
        res = await client.post(
            "/api/config/import", json={"file": doc, "sections": ["drop_rules", "maintenance_schedules"]}, headers=auth_headers
        )
        for name in ("drop_rules", "maintenance_schedules"):
            section = _section(res, name)
            assert (section["replaced"], section["added"], section["unchanged"], section["failed"]) == (1, 1, 1, []), section
        state = _state(tmp_path / "a" / "logs.db")
        assert state["drops"] == ["GET /metrics", "GET /read1", "GET /ready"]
        assert state["schedules"] == ["05:00", "05:01", "14:00"]

    @pytest.mark.asyncio
    async def test_a_rule_turned_off_in_the_file_changes_that_rule(self, client, auth_headers, tmp_path):
        await _seed_same_names(client, auth_headers)
        doc = await _export(client, auth_headers)
        doc["sections"]["drop_rules"][1]["is_enabled"] = False
        doc["sections"]["alert_rules"][1]["is_enabled"] = False
        doc["sections"]["drop_rules"].reverse()
        doc["sections"]["alert_rules"].reverse()
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules", "drop_rules"]}, headers=auth_headers)
        assert _section(res, "drop_rules")["replaced"] == _section(res, "alert_rules")["replaced"] == 1
        db = tmp_path / "a" / "logs.db"
        assert {r["message_pattern"]: r["is_enabled"] for r in _rows(db, "SELECT * FROM drop_rules")} == {"GET /health": 1, "GET /metrics": 0}
        assert _state(db)["alerts"] == [("disk", URL_2, 0), ("fan", URL_1, 1)]

    @pytest.mark.asyncio
    async def test_an_older_file_overwrites_no_url_and_moves_no_rule(self, client, auth_headers, tmp_path, monkeypatch):
        await _seed_same_names(client, auth_headers)
        doc = await _export(client, auth_headers, include_secrets=True, password=PASSWORD, admin_password=ADMIN_PASSWORD)
        # As exported before: one URL for the name, and no word on which target a rule means
        doc["secrets"] = config_transfer.encrypt_secrets({"notification_urls": {"Discord": URL_2}}, PASSWORD)
        for rule in doc["sections"]["alert_rules"]:
            del rule["target_index"]
        del doc["sections"]["settings"]["daily_digest_target_index"]
        doc["sections"]["alert_rules"][0]["is_enabled"] = False
        res = await client.post("/api/config/import", json={"file": doc, "password": PASSWORD, "sections": NAMED}, headers=auth_headers)
        assert res.status_code == 200, res.text
        expected = {**SAME_NAMES, "alerts": [("disk", URL_2, 1), ("fan", URL_1, 0)]}
        assert _state(tmp_path / "a" / "logs.db") == expected

        # On another server only the target whose URL the file has is added, and the preview says why
        _use_server(tmp_path, monkeypatch, "b")
        h = _sign_in()
        res = await client.post("/api/config/import/preview", json={"file": doc, "password": PASSWORD}, headers=h)
        targets = _section(res, "notification_targets")
        assert (targets["add"], targets["skip"]) == (1, 1)
        assert "another target of the same name" in next(i["note"] for i in targets["items"] if i["action"] == "skip")

    @pytest.mark.asyncio
    async def test_a_rule_whose_own_target_is_left_out_is_not_sent_to_its_namesake(
        self, client, auth_headers, tmp_path, monkeypatch
    ):
        await _seed_same_names(client, auth_headers)
        doc = await _export(client, auth_headers)
        db = _use_server(tmp_path, monkeypatch, "b")
        h = _sign_in()
        res = await client.post("/api/notifications/channels", json={"name": "Discord", "url": URL_1}, headers=h)
        assert res.status_code == 201
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["notification_targets", "alert_rules", "settings"]}, headers=h)
        assert any("Turned off" in n for n in _section(res, "alert_rules")["notes"])
        assert any("daily digest" in n for n in _section(res, "settings")["notes"])
        rules = {r["match_pattern"]: (r["channel_id"], r["is_enabled"]) for r in _rows(db, "SELECT * FROM alert_rules")}
        assert rules == {"fan": (1, 1), "disk": (None, 0)}

    @pytest.mark.asyncio
    async def test_a_file_whose_names_do_not_repeat_has_no_new_fields(self, client, auth_headers):
        await _seed(client, auth_headers)
        doc = await _export(client, auth_headers, include_secrets=True, password=PASSWORD, admin_password=ADMIN_PASSWORD)
        assert "target_index" not in doc["sections"]["alert_rules"][0]
        assert "daily_digest_target_index" not in doc["sections"]["settings"]
        assert "notification_target_urls" not in config_transfer.decrypt_secrets(doc["secrets"], PASSWORD)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("change", ["deleted", "turned off"])
    async def test_without_urls_a_rule_stays_on_the_namesake_it_uses(self, client, auth_headers, tmp_path, change):
        ids = await _seed_same_names(client, auth_headers)
        doc = await _export(client, auth_headers)
        if change == "deleted":
            res = await client.delete(f"/api/notifications/channels/{ids[0]}", headers=auth_headers)
        else:
            res = await client.put(f"/api/notifications/channels/{ids[0]}", json={"is_enabled": False}, headers=auth_headers)
        assert res.status_code in (200, 204), res.text
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules", "settings"]}, headers=auth_headers)
        assert res.status_code == 200, res.text
        state = _state(tmp_path / "a" / "logs.db")
        assert ("disk", URL_2, 1) in state["alerts"] and state["digest"] == URL_2
        if change == "turned off":
            assert ("fan", URL_1, 1) in state["alerts"]

    @pytest.mark.asyncio
    async def test_a_file_with_one_target_keeps_a_rule_on_its_namesake_here(self, client, auth_headers, tmp_path):
        await _seed_same_names(client, auth_headers)
        doc = _file({
            "notification_targets": [{"name": "Discord", "is_enabled": True}],
            "alert_rules": [{"name": "Hardware", "rule_type": "pattern", "match_pattern": "disk", "target": "Discord", "is_enabled": False}],
        })
        res = await client.post("/api/config/import", json={"file": doc, "sections": ["alert_rules"]}, headers=auth_headers)
        assert _section(res, "alert_rules")["replaced"] == 1
        assert _state(tmp_path / "a" / "logs.db")["alerts"] == [("disk", URL_2, 0), ("fan", URL_1, 1)]
