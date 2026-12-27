"""
Integration tests for Zero-Zip JSON Export and Import API endpoints.
Tests export/import of drop rules and alert rules across bundle, single-rule, and raw formats.
"""

from pathlib import Path
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import pipeline as pipeline_mod
from app.core.migrations import run_migrations
from app.core.rate_limiter import login_rate_limiter
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.core.sse import sse_manager
from app.main import create_app
from app.services.alert_evaluator import init_alert_evaluator
from app.services.drop_filter import init_drop_filter


@pytest.fixture(autouse=True)
def reset_test_env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    pipeline_mod._dropped_by_filter_total = 0
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()

    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)

    run_migrations(db_file)
    get_or_create_master_key(key_file)
    init_drop_filter(db_file)
    init_alert_evaluator(db_file)

    yield

    pipeline_mod._log_queue = None
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()


@pytest_asyncio.fixture
async def client():
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
        headers={"x-requested-with": "XMLHttpRequest"},
    ) as ac:
        yield ac


@pytest.fixture
def auth_headers():
    token = create_session_token(user_id=1)
    return {
        "Cookie": f"{SESSION_COOKIE_NAME}={token}",
        "x-requested-with": "XMLHttpRequest",
    }


class TestDropRulesExportImport:
    """Test drop rules export and import endpoints."""

    @pytest.mark.asyncio
    async def test_export_all_empty(self, client: AsyncClient, auth_headers: dict):
        res = await client.get("/api/drop-rules/export", headers=auth_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["version"] == "1"
        assert "exported_at" in data
        assert data["drop_rules"] == []

    @pytest.mark.asyncio
    async def test_export_all_and_single(self, client: AsyncClient, auth_headers: dict):
        # Create a rule
        create_res = await client.post(
            "/api/drop-rules",
            headers=auth_headers,
            json={
                "source_pattern": "192.168.1.*",
                "app_pattern": "noisy-daemon",
                "message_pattern": "heartbeat*",
                "is_regex": False,
                "is_enabled": True,
                "severity_threshold": 6,
            },
        )
        assert create_res.status_code == 201
        created = create_res.json()
        rule_id = created["id"]

        # Export all via /api
        res_all = await client.get("/api/drop-rules/export", headers=auth_headers)
        assert res_all.status_code == 200
        all_data = res_all.json()
        assert all_data["version"] == "1"
        assert len(all_data["drop_rules"]) == 1
        exported_rule = all_data["drop_rules"][0]
        assert exported_rule["source_pattern"] == "192.168.1.*"
        assert exported_rule["app_pattern"] == "noisy-daemon"
        assert exported_rule["message_pattern"] == "heartbeat*"
        assert exported_rule["is_regex"] is False
        assert exported_rule["is_enabled"] is True
        assert exported_rule["severity_threshold"] == 6
        assert "id" not in exported_rule
        assert "dropped_count" not in exported_rule
        assert "created_at" not in exported_rule

        # Export single rule via /api
        res_single = await client.get(f"/api/drop-rules/{rule_id}/export", headers=auth_headers)
        assert res_single.status_code == 200
        single_data = res_single.json()
        assert single_data["version"] == "1"
        assert single_data["drop_rule"]["app_pattern"] == "noisy-daemon"
        assert "id" not in single_data["drop_rule"]


        # 404 for non-existent rule
        res_404 = await client.get("/api/drop-rules/9999/export", headers=auth_headers)
        assert res_404.status_code == 404

    @pytest.mark.asyncio
    async def test_import_polymorphic_payloads(self, client: AsyncClient, auth_headers: dict):
        # 1. Import bundle format
        bundle_payload = {
            "version": "1",
            "exported_at": "2026-09-25T12:00:00Z",
            "drop_rules": [
                {
                    "source_pattern": "10.0.0.1",
                    "app_pattern": "dhcpd",
                    "message_pattern": "ACK",
                    "is_regex": False,
                    "is_enabled": True,
                    "severity_threshold": 6,
                },
                {
                    "source_pattern": None,
                    "app_pattern": "docker",
                    "message_pattern": "healthcheck",
                    "is_regex": False,
                    "is_enabled": True,
                    "severity_threshold": None,
                },
            ],
        }
        res_bundle = await client.post("/api/drop-rules/import", headers=auth_headers, json=bundle_payload)
        assert res_bundle.status_code == 200
        data = res_bundle.json()
        assert data["imported"] == 2
        assert data["skipped"] == 0
        assert data["errors"] == []

        # 2. Deduplication check: re-importing the same bundle should skip all
        res_dedup = await client.post("/api/drop-rules/import", headers=auth_headers, json=bundle_payload)
        assert res_dedup.status_code == 200
        assert res_dedup.json()["imported"] == 0
        assert res_dedup.json()["skipped"] == 2

        # 3. Import single-rule container format { "drop_rule": { ... } }
        single_payload = {
            "version": "1",
            "drop_rule": {
                "source_pattern": "10.0.0.2",
                "app_pattern": "cron",
                "message_pattern": "*",
                "is_regex": False,
                "is_enabled": True,
            },
        }
        res_single = await client.post("/api/drop-rules/import", headers=auth_headers, json=single_payload)
        assert res_single.status_code == 200
        assert res_single.json()["imported"] == 1
        assert res_single.json()["skipped"] == 0

        # 4. Import raw single rule dictionary
        raw_payload = {
            "source_pattern": "10.0.0.3",
            "app_pattern": "kernel",
            "message_pattern": "TCP: drop",
            "is_regex": False,
        }
        res_raw = await client.post("/api/drop-rules/import", headers=auth_headers, json=raw_payload)
        assert res_raw.status_code == 200
        assert res_raw.json()["imported"] == 1

        # 5. Import via /api/drop-rules/import
        v1_payload = {
            "source_pattern": "10.0.0.4",
            "app_pattern": "nginx",
            "message_pattern": "test",
        }
        res_v1 = await client.post("/api/drop-rules/import", headers=auth_headers, json=v1_payload)
        assert res_v1.status_code == 200
        assert res_v1.json()["imported"] == 1

    @pytest.mark.asyncio
    async def test_import_validation_and_errors(self, client: AsyncClient, auth_headers: dict):
        bad_payload = {
            "drop_rules": [
                # Invalid regex syntax
                {
                    "app_pattern": "app1",
                    "message_pattern": "[invalid(regex",
                    "is_regex": True,
                },
                # Invalid severity threshold
                {
                    "app_pattern": "app2",
                    "message_pattern": "foo",
                    "severity_threshold": 99,
                },
                # Empty criteria
                {
                    "source_pattern": None,
                    "app_pattern": None,
                    "message_pattern": "*",
                    "severity_threshold": None,
                },
                # Valid rule
                {
                    "app_pattern": "valid-app",
                    "message_pattern": "valid-pattern",
                    "is_regex": False,
                },
            ]
        }
        res = await client.post("/api/drop-rules/import", headers=auth_headers, json=bad_payload)
        assert res.status_code == 200
        data = res.json()
        assert data["imported"] == 1
        assert len(data["errors"]) == 3


class TestAlertRulesExportImport:
    """Test alert rules export and import endpoints."""

    @pytest.mark.asyncio
    async def test_export_all_empty(self, client: AsyncClient, auth_headers: dict):
        res = await client.get("/api/alerts/export", headers=auth_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["version"] == "1"
        assert "exported_at" in data
        assert data["alert_rules"] == []

        # Also via /api/alerts/rules/export
        res2 = await client.get("/api/alerts/rules/export", headers=auth_headers)
        assert res2.status_code == 200
        assert res2.json()["alert_rules"] == []

    @pytest.mark.asyncio
    async def test_export_all_and_single(self, client: AsyncClient, auth_headers: dict):
        # Create an alert rule
        create_res = await client.post(
            "/api/alerts/rules",
            headers=auth_headers,
            json={
                "name": "Nginx Error Spike",
                "rule_type": "threshold",
                "channel_id": None,
                "filter_app": "nginx",
                "filter_severity": 3,
                "match_pattern": "502 Bad Gateway",
                "threshold_count": 5,
                "window_seconds": 60,
                "cooldown_seconds": 300,
                "ai_enrichment": True,
                "is_enabled": True,
            },
        )
        assert create_res.status_code == 201
        created = create_res.json()
        rule_id = created["id"]

        # Export all via /api/alerts/export, /api/alerts/rules/export
        res_all = await client.get("/api/alerts/export", headers=auth_headers)
        assert res_all.status_code == 200
        all_data = res_all.json()
        assert all_data["version"] == "1"
        assert len(all_data["alert_rules"]) == 1
        exported = all_data["alert_rules"][0]
        assert exported["name"] == "Nginx Error Spike"
        assert exported["rule_type"] == "threshold"
        assert exported["filter_app"] == "nginx"
        assert exported["filter_severity"] == 3
        assert exported["match_pattern"] == "502 Bad Gateway"
        assert exported["threshold_count"] == 5
        assert exported["window_seconds"] == 60
        assert exported["cooldown_seconds"] == 300
        assert exported["ai_enrichment"] is True
        assert exported["is_enabled"] is True
        assert "id" not in exported
        assert "channel_id" not in exported
        assert "trigger_count" not in exported
        assert "created_at" not in exported


        # Export single rule via /api/alerts/{id}/export, /api/alerts/rules/{id}/export
        res_single = await client.get(f"/api/alerts/{rule_id}/export", headers=auth_headers)
        assert res_single.status_code == 200
        assert res_single.json()["alert_rule"]["name"] == "Nginx Error Spike"

        res_single_rules = await client.get(f"/api/alerts/rules/{rule_id}/export", headers=auth_headers)
        assert res_single_rules.status_code == 200
        assert res_single_rules.json()["alert_rule"]["name"] == "Nginx Error Spike"


        # 404 for non-existent rule
        res_404 = await client.get("/api/alerts/9999/export", headers=auth_headers)
        assert res_404.status_code == 404

    @pytest.mark.asyncio
    async def test_import_polymorphic_payloads_and_deduplication(self, client: AsyncClient, auth_headers: dict):
        # 1. Import bundle format
        bundle_payload = {
            "version": "1",
            "exported_at": "2026-09-25T12:00:00Z",
            "alert_rules": [
                {
                    "name": "Database Connection Lost",
                    "rule_type": "pattern",
                    "filter_app": "postgres",
                    "filter_severity": None,
                    "match_pattern": "database connection lost",
                    "threshold_count": 1,
                    "window_seconds": 60,
                    "cooldown_seconds": 300,
                    "ai_enrichment": False,
                    "is_enabled": True,
                },
                {
                    "name": "Redis OOM",
                    "rule_type": "threshold",
                    "filter_app": "redis",
                    "filter_severity": 3,
                    "match_pattern": "OOM command not allowed",
                    "threshold_count": 3,
                    "window_seconds": 120,
                    "cooldown_seconds": 600,
                    "ai_enrichment": True,
                    "is_enabled": True,
                },
            ],
        }
        res = await client.post("/api/alerts/import", headers=auth_headers, json=bundle_payload)
        assert res.status_code == 200
        data = res.json()
        assert data["imported"] == 2
        assert data["skipped"] == 0
        assert data["errors"] == []

        # Verify channel_id is null on imported rules
        rules_res = await client.get("/api/alerts/rules", headers=auth_headers)
        rules = rules_res.json()
        assert len(rules) == 2
        assert all(r["channel_id"] is None for r in rules)

        # 2. Re-import should skip duplicate names case-insensitively
        dupe_payload = {
            "alert_rules": [
                {
                    "name": "database connection lost",  # lower-case duplicate
                    "rule_type": "threshold",
                }
            ]
        }
        res_dupe = await client.post("/api/alerts/rules/import", headers=auth_headers, json=dupe_payload)
        assert res_dupe.status_code == 200
        assert res_dupe.json()["imported"] == 0
        assert res_dupe.json()["skipped"] == 1

        # 3. Single-rule container format { "alert_rule": { ... } }
        single_payload = {
            "alert_rule": {
                "name": "SSH Brute-Force",
                "rule_type": "pattern",
                "match_pattern": "Failed password for",
            }
        }
        res_single = await client.post("/api/alerts/import", headers=auth_headers, json=single_payload)
        assert res_single.status_code == 200
        assert res_single.json()["imported"] == 1

        # 4. Raw single rule format { "name": ... }
        raw_payload = {
            "name": "Kernel Panic",
            "rule_type": "pattern",
            "match_pattern": "Kernel panic",
        }
        res_raw = await client.post("/api/alerts/import", headers=auth_headers, json=raw_payload)
        assert res_raw.status_code == 200
        assert res_raw.json()["imported"] == 1

    @pytest.mark.asyncio
    async def test_import_validation_and_errors(self, client: AsyncClient, auth_headers: dict):
        bad_payload = {
            "alert_rules": [
                # Missing name
                {
                    "rule_type": "threshold",
                    "match_pattern": "foo",
                },
                # Invalid regex
                {
                    "name": "Bad Regex Rule",
                    "match_pattern": "[a-z(invalid",
                },
                # Invalid severity
                {
                    "name": "Bad Severity Rule",
                    "filter_severity": 10,
                },
                # Valid rule
                {
                    "name": "Valid Rule",
                    "match_pattern": "healthy",
                },
            ]
        }
        res = await client.post("/api/alerts/import", headers=auth_headers, json=bad_payload)
        assert res.status_code == 200
        data = res.json()
        assert data["imported"] == 1
        assert len(data["errors"]) == 3


class TestAlertRulesExportImportPaths:
    """The /api/alerts/rules/... paths are canonical in OpenAPI and the old paths still work."""

    @pytest.mark.asyncio
    async def test_openapi_lists_rules_paths_and_hides_old_aliases(self, client: AsyncClient, auth_headers: dict):
        res = await client.get("/openapi.json", headers=auth_headers)
        if res.status_code != 200:
            pytest.skip("OpenAPI document is not served in this configuration")
        paths = res.json()["paths"]
        assert "/api/alerts/rules/export" in paths
        assert "/api/alerts/rules/{rule_id}/export" in paths
        assert "/api/alerts/rules/import" in paths
        assert "/api/alerts/export" not in paths
        assert "/api/alerts/import" not in paths

    @pytest.mark.asyncio
    async def test_both_path_forms_work(self, client: AsyncClient, auth_headers: dict):
        for path in ("/api/alerts/export", "/api/alerts/rules/export"):
            res = await client.get(path, headers=auth_headers)
            assert res.status_code == 200, path
            assert res.json()["alert_rules"] == []
        for path in ("/api/alerts/import", "/api/alerts/rules/import"):
            res = await client.post(path, json={"version": "1", "alert_rules": []}, headers=auth_headers)
            assert res.status_code == 200, path


class TestEveryInsertPathStoresTheWholeRule:
    """Create, preset install and import store every field and add the rule at the end of the order."""

    @staticmethod
    async def _first_preset(client: AsyncClient, auth_headers: dict, path: str) -> dict:
        res = await client.get(path, headers=auth_headers)
        assert res.status_code == 200
        return res.json()[0]

    @pytest.mark.asyncio
    async def test_alert_rules(self, client: AsyncClient, auth_headers: dict):
        created = await client.post(
            "/api/alerts/rules",
            json={
                "name": "Created",
                "rule_type": "rate",
                "filter_app": "sshd",
                "filter_severity": 4,
                "match_pattern": "Failed password",
                "threshold_count": 7,
                "window_seconds": 120,
                "cooldown_seconds": 600,
                "ai_enrichment": True,
                "is_enabled": False,
            },
            headers=auth_headers,
        )
        assert created.status_code == 201
        preset = await self._first_preset(client, auth_headers, "/api/alerts/presets")
        installed = await client.post(f"/api/alerts/presets/{preset['id']}/install", headers=auth_headers)
        assert installed.status_code == 201
        imported = await client.post(
            "/api/alerts/rules/import",
            json={
                "alert_rules": [
                    {
                        "name": "Imported",
                        "rule_type": "pattern",
                        "filter_app": "nginx",
                        "filter_severity": 3,
                        "match_pattern": "upstream timed out",
                        "threshold_count": 2,
                        "window_seconds": 30,
                        "cooldown_seconds": 90,
                        "ai_enrichment": False,
                        "is_enabled": True,
                        "channel_id": 99,
                        "display_order": 1,
                    }
                ]
            },
            headers=auth_headers,
        )
        assert imported.json()["imported"] == 1

        listed = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        assert [r["display_order"] for r in listed] == [1, 2, 3]
        assert listed[0] == created.json()
        assert listed[1] == installed.json()
        assert installed.json()["name"] == preset["name"]
        assert installed.json()["is_enabled"] is True
        stored = listed[2]
        assert {k: stored[k] for k in (
            "name", "rule_type", "channel_id", "filter_app", "filter_severity", "match_pattern",
            "threshold_count", "window_seconds", "cooldown_seconds", "ai_enrichment", "is_enabled", "trigger_count",
        )} == {
            "name": "Imported", "rule_type": "pattern", "channel_id": None, "filter_app": "nginx",
            "filter_severity": 3, "match_pattern": "upstream timed out", "threshold_count": 2,
            "window_seconds": 30, "cooldown_seconds": 90, "ai_enrichment": False, "is_enabled": True,
            "trigger_count": 0,
        }

    @pytest.mark.asyncio
    async def test_drop_rules(self, client: AsyncClient, auth_headers: dict):
        created = await client.post(
            "/api/drop-rules",
            json={
                "source_pattern": "10.0.0.*",
                "app_pattern": "cron",
                "message_pattern": "^session (opened|closed)",
                "is_regex": True,
                "is_enabled": False,
                "severity_threshold": 6,
            },
            headers=auth_headers,
        )
        assert created.status_code == 201
        preset = await self._first_preset(client, auth_headers, "/api/drop-rules/presets")
        installed = await client.post(f"/api/drop-rules/presets/{preset['id']}/install", headers=auth_headers)
        assert installed.status_code == 201
        imported = await client.post(
            "/api/drop-rules/import",
            json={"drop_rule": {"app_pattern": "healthcheck", "message_pattern": "GET /ping", "severity_threshold": 7}},
            headers=auth_headers,
        )
        assert imported.json()["imported"] == 1

        listed = (await client.get("/api/drop-rules", headers=auth_headers)).json()
        assert [r["display_order"] for r in listed] == [1, 2, 3]
        assert created.json()["dropped_count"] == 0
        assert listed[0] == created.json()
        assert listed[0]["name"] == "cron"
        assert listed[1] == installed.json()
        assert installed.json()["is_enabled"] is True
        assert {k: v for k, v in listed[2].items() if k not in ("id", "created_at")} == {
            "name": "healthcheck",
            "source_pattern": None,
            "app_pattern": "healthcheck",
            "message_pattern": "GET /ping",
            "is_regex": False,
            "is_enabled": True,
            "severity_threshold": 7,
            "display_order": 3,
            "dropped_count": 0,
            "pattern_template": None,
            "newer_pattern": None,
            "newer_pattern_rule_id": None,
        }


# Each import endpoint: its path, the payload key, the list path, rules breaking each create limit
# followed by one rule at every limit, the errors expected, and a rule factory for the size limit.
_IMPORT_LIMIT_CASES = {
    "alert": (
        "/api/alerts/rules/import",
        "alert_rules",
        "/api/alerts/rules",
        [
            {"name": "N" * 101, "rule_type": "threshold"},
            {"name": "Long app", "filter_app": "a" * 101},
            {"name": "Long pattern", "rule_type": "pattern", "match_pattern": "x" * 1001},
            {"name": "N" * 100, "filter_app": "a" * 100, "match_pattern": "x" * 1000},
        ],
        [
            "Item #1: name is longer than 100 characters.",
            "Rule 'Long app': filter_app is longer than 100 characters.",
            "Rule 'Long pattern': match_pattern is longer than 1000 characters.",
        ],
        lambda i: {"name": f"Rule {i}"},
    ),
    "drop": (
        "/api/drop-rules/import",
        "drop_rules",
        "/api/drop-rules",
        [
            {"name": "N" * 101, "message_pattern": "one"},
            {"source_pattern": ",".join(c * 50 for c in "abcdef"), "message_pattern": "two"},
            {"app_pattern": ",".join(c * 50 for c in "abcdef"), "message_pattern": "three"},
            {"message_pattern": "m" * 1001},
            {"name": "N" * 100, "app_pattern": "cron", "message_pattern": "m" * 1000},
        ],
        [
            "Item #1: name is longer than 100 characters.",
            "Item #2: source_pattern is longer than 255 characters.",
            "Item #3: app_pattern is longer than 255 characters.",
            "Item #4: message_pattern is longer than 1000 characters.",
        ],
        lambda i: {"app_pattern": f"app-{i}", "message_pattern": "x"},
    ),
}


@pytest.mark.parametrize("kind", list(_IMPORT_LIMIT_CASES))
class TestImportLimits:
    """Both rule imports apply the limits creating a rule applies, and refuse files of more than 500 rules."""

    @pytest.mark.asyncio
    async def test_import_applies_the_create_limits(self, client: AsyncClient, auth_headers: dict, kind: str):
        path, key, list_path, rules, errors, _ = _IMPORT_LIMIT_CASES[kind]
        res = await client.post(path, json={key: rules}, headers=auth_headers)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["errors"] == errors
        assert body["imported"] == 1
        names = [r["name"] for r in (await client.get(list_path, headers=auth_headers)).json()]
        assert names == ["N" * 100]

    @pytest.mark.asyncio
    async def test_import_of_more_than_500_rules_is_refused(self, client: AsyncClient, auth_headers: dict, kind: str):
        path, key, list_path, _, _, make_rule = _IMPORT_LIMIT_CASES[kind]
        rules = [make_rule(i) for i in range(501)]
        res = await client.post(path, json={key: rules}, headers=auth_headers)
        assert res.status_code == 422
        assert "500" in res.json()["detail"]
        assert (await client.get(list_path, headers=auth_headers)).json() == []

        res = await client.post(path, json={key: rules[:500]}, headers=auth_headers)
        assert res.status_code == 200
        assert res.json()["imported"] == 500
        assert len((await client.get(list_path, headers=auth_headers)).json()) == 500
