"""
Tests for Ingestion Drop Filter, Drop Rules API, and Saved Views API.
"""

import asyncio
from pathlib import Path
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import pipeline as pipeline_mod
from app.core.migrations import get_connection, run_migrations
from app.core.rate_limiter import login_rate_limiter
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.core.sse import sse_manager
from app.main import create_app
from app.core.utils import normalize_pattern_list, split_pattern_list
from app.services.drop_filter import CompiledDropRule, DropFilter, get_drop_filter, init_drop_filter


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

    yield

    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    pipeline_mod._dropped_by_filter_total = 0
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()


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
# 1. DropFilter Service Unit Tests
# ===================================================================

class TestDropFilterUnit:

    def test_substring_matching(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            """
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at)
            VALUES (NULL, NULL, 'DHCPACK', 0, 1, 0, datetime('now'))
            """
        )
        conn.commit()
        conn.close()

        flt = DropFilter(db_file)
        assert flt.should_drop("router", "192.168.1.1", "dnsmasq", "DHCPACK(eth0) 192.168.1.50") is not None
        assert flt.should_drop("router", "192.168.1.1", "dnsmasq", "dhcpack lowercase match") is not None
        assert flt.should_drop("router", "192.168.1.1", "dnsmasq", "DHCPDISCOVER on eth0") is None

    def test_wildcard_source_and_app_matching(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            """
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at)
            VALUES ('192.168.1.*', 'smartbulb*', 'ping', 0, 1, 0, datetime('now'))
            """
        )
        conn.commit()
        conn.close()

        flt = DropFilter(db_file)
        # Matches both IP pattern and app pattern
        assert flt.should_drop("bulb-kitchen", "192.168.1.42", "smartbulb_kitchen", "periodic ping packet") is not None
        # Wrong IP
        assert flt.should_drop("bulb-kitchen", "10.0.0.42", "smartbulb_kitchen", "periodic ping packet") is None
        # Wrong App
        assert flt.should_drop("bulb-kitchen", "192.168.1.42", "smartswitch", "periodic ping packet") is None
        # Wrong message
        assert flt.should_drop("bulb-kitchen", "192.168.1.42", "smartbulb_kitchen", "error state") is None

    def test_regex_matching(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            r"""
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at)
            VALUES (NULL, NULL, 'GET /health\b.*200', 1, 1, 0, datetime('now'))
            """
        )
        conn.commit()
        conn.close()

        flt = DropFilter(db_file)
        assert flt.should_drop(None, None, "nginx", "GET /health HTTP/1.1 200") is not None
        assert flt.should_drop(None, None, "nginx", "GET /healthy HTTP/1.1 200") is None

    def test_regex_matching_empty_message(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            r"""
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at)
            VALUES (NULL, 'radarr', '^\s*$', 1, 1, 0, datetime('now'))
            """
        )
        conn.commit()
        conn.close()

        flt = DropFilter(db_file)
        assert flt.should_drop(None, None, "radarr", "") is not None
        assert flt.should_drop(None, None, "radarr", "   ") is not None
        assert flt.should_drop(None, None, "radarr", "normal line") is None

    def test_disabled_rules_ignored(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            """
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at)
            VALUES (NULL, NULL, 'noise', 0, 0, 0, datetime('now'))
            """
        )
        conn.commit()
        conn.close()

        flt = DropFilter(db_file)
        assert flt.should_drop("srv", "127.0.0.1", "app", "noise message") is None

    def test_severity_threshold_matching(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            """
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, severity_threshold, dropped_count, created_at)
            VALUES (NULL, 'sshd', '*', 0, 1, 6, 0, datetime('now'))
            """
        )
        conn.commit()
        conn.close()

        flt = DropFilter(db_file)
        # Severity 7 (Debug >= 6) and 6 (Info >= 6) are at or below threshold -> dropped
        assert flt.should_drop(None, None, "sshd", "debug details", severity=7) is not None
        assert flt.should_drop(None, None, "sshd", "info details", severity=6) is not None

        # Severity 5 (Notice < 6), 4 (Warning < 6), 3 (Error < 6) are more critical -> kept (not dropped)
        assert flt.should_drop(None, None, "sshd", "notice details", severity=5) is None
        assert flt.should_drop(None, None, "sshd", "warning details", severity=4) is None
        assert flt.should_drop(None, None, "sshd", "error details", severity=3) is None

        # Missing severity parameter defaults to None -> not blocked by threshold check
        assert flt.should_drop(None, None, "sshd", "unspecified severity") is not None

    def test_in_memory_counter_and_flush(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at)
            VALUES (NULL, NULL, 'dropme', 0, 1, 5, datetime('now'))
            """
        )
        rule_id = cur.lastrowid
        conn.commit()
        conn.close()

        flt = DropFilter(db_file)
        assert flt.get_pending_count(rule_id) == 0

        # Drop 3 entries
        for _ in range(3):
            matched = flt.should_drop("srv", "127.0.0.1", "app", "dropme now")
            assert matched == rule_id

        assert flt.get_pending_count(rule_id) == 3

        # Flush to DB
        flushed = flt.flush_counts()
        assert flushed == 3
        assert flt.get_pending_count(rule_id) == 0

        conn = get_connection(db_file)
        row = conn.execute("SELECT dropped_count FROM drop_rules WHERE id = ?", (rule_id,)).fetchone()
        conn.close()
        assert row[0] == 8  # 5 initial + 3 flushed

    def test_init_drop_filter_preserves_in_memory_counters(self, tmp_path):
        from app.services.drop_filter import init_drop_filter
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at)
            VALUES (NULL, NULL, 'dropme', 0, 1, 0, datetime('now'))
            """
        )
        rule_id = cur.lastrowid
        conn.commit()
        conn.close()

        flt1 = init_drop_filter(db_file)
        matched = flt1.should_drop("srv", "127.0.0.1", "app", "dropme now")
        assert matched == rule_id
        assert flt1.get_pending_count(rule_id) == 1

        # Re-initializing drop filter with init_drop_filter preserves active in-memory counters
        flt2 = init_drop_filter(db_file)
        assert flt2 is flt1
        assert flt2.get_pending_count(rule_id) == 1

    def test_drop_rule_ordering_first_match(self, tmp_path: Path):
        """Rules are evaluated in ascending display_order order, returning first matching rule."""
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        cur = conn.cursor()
        # Rule 1 has higher display_order (20)
        cur.execute(
            """
            INSERT INTO drop_rules (name, source_pattern, app_pattern, message_pattern, is_regex, is_enabled, display_order, dropped_count, created_at)
            VALUES ('Second Evaluated', NULL, NULL, 'order_test', 0, 1, 20, 0, datetime('now'))
            """
        )
        # Rule 2 has lower display_order (10)
        cur.execute(
            """
            INSERT INTO drop_rules (name, source_pattern, app_pattern, message_pattern, is_regex, is_enabled, display_order, dropped_count, created_at)
            VALUES ('First Evaluated', NULL, NULL, 'order_test', 0, 1, 10, 0, datetime('now'))
            """
        )
        rule2_id = cur.lastrowid
        conn.commit()
        conn.close()

        flt = DropFilter(db_file)
        matched_id = flt.should_drop("host", "10.0.0.1", "app", "order_test message")
        assert matched_id == rule2_id



# ===================================================================
# 2. Drop Rules API Endpoints Tests
# ===================================================================

class TestDropRulesApi:

    @pytest.mark.asyncio
    async def test_auth_required(self, client: AsyncClient):
        res = await client.get("/api/drop-rules")
        assert res.status_code == 401

    @pytest.mark.asyncio
    async def test_csrf_protection(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        # Missing X-Requested-With header
        res = await client.post(
            "/api/drop-rules",
            headers={"X-Requested-With": ""},
            json={"message_pattern": "test"},
        )
        assert res.status_code == 403

    @pytest.mark.asyncio
    async def test_crud_drop_rule(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        # 1. Create rule
        create_res = await client.post(
            "/api/drop-rules",
            json={
                "source_pattern": "192.168.1.*",
                "app_pattern": "dnsmasq",
                "message_pattern": "DHCPACK",
                "is_regex": False,
                "is_enabled": True,
            },
        )
        assert create_res.status_code == 201
        data = create_res.json()
        rule_id = data["id"]
        assert data["source_pattern"] == "192.168.1.*"
        assert data["app_pattern"] == "dnsmasq"
        assert data["message_pattern"] == "DHCPACK"
        assert data["dropped_count"] == 0

        # 2. List rules
        list_res = await client.get("/api/drop-rules")
        assert list_res.status_code == 200
        rules = list_res.json()
        assert len(rules) >= 1
        assert any(r["id"] == rule_id for r in rules)

        # 3. Update rule
        update_res = await client.put(
            f"/api/drop-rules/{rule_id}",
            json={
                "is_enabled": False,
                "message_pattern": "DHCPNAK",
            },
        )
        assert update_res.status_code == 200
        updated = update_res.json()
        assert updated["is_enabled"] is False
        assert updated["message_pattern"] == "DHCPNAK"
        assert updated["source_pattern"] == "192.168.1.*"

        # 4. Delete rule
        del_res = await client.delete(f"/api/drop-rules/{rule_id}")
        assert del_res.status_code == 200

        # Verify gone
        del_res2 = await client.delete(f"/api/drop-rules/{rule_id}")
        assert del_res2.status_code == 404

    @pytest.mark.asyncio
    async def test_invalid_regex_rejected(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await client.post(
            "/api/drop-rules",
            json={
                "message_pattern": "[invalid(regex",
                "is_regex": True,
            },
        )
        assert res.status_code == 400
        assert "Invalid regular expression" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_dry_run_test_endpoint(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        # Match case
        res1 = await client.post(
            "/api/drop-rules/test",
            json={
                "source_pattern": "192.168.1.*",
                "app_pattern": "traefik*",
                "message_pattern": "probe request",
                "is_regex": False,
                "sample_source": "192.168.1.100",
                "sample_app": "traefik-proxy",
                "sample_message": "Incoming probe request from scanner",
            },
        )
        assert res1.status_code == 200
        assert res1.json()["matched"] is True
        assert res1.json()["error"] is None

        # Non-match case
        res2 = await client.post(
            "/api/drop-rules/test",
            json={
                "source_pattern": "10.0.0.*",
                "app_pattern": "traefik*",
                "message_pattern": "probe request",
                "is_regex": False,
                "sample_source": "192.168.1.100",
                "sample_app": "traefik-proxy",
                "sample_message": "Incoming probe request",
            },
        )
        assert res2.status_code == 200
        assert res2.json()["matched"] is False

        # Invalid regex in test returns error instead of crashing
        res3 = await client.post(
            "/api/drop-rules/test",
            json={
                "message_pattern": "(unclosed parenthesis",
                "is_regex": True,
                "sample_message": "test",
            },
        )
        assert res3.status_code == 200
        assert res3.json()["matched"] is False
        assert res3.json()["error"] is not None

        # 4. Wildcard '*' message pattern with specific app matches any message
        res4 = await client.post(
            "/api/drop-rules/test",
            json={
                "app_pattern": "pvedaemon",
                "message_pattern": "*",
                "is_regex": False,
                "sample_app": "pvedaemon",
                "sample_message": "VM 104 backup completed successfully in 12.4s",
            },
        )
        assert res4.status_code == 200
        assert res4.json()["matched"] is True

        # 5. Severity threshold dry-run testing
        # Threshold 6 (Info and below): Debug (7) matches
        res_sev_debug = await client.post(
            "/api/drop-rules/test",
            json={
                "message_pattern": "*",
                "severity_threshold": 6,
                "sample_message": "debug level noise",
                "sample_severity": 7,
            },
        )
        assert res_sev_debug.status_code == 200
        assert res_sev_debug.json()["matched"] is True

        # Threshold 6: Warning (4) is more critical -> does not match
        res_sev_warn = await client.post(
            "/api/drop-rules/test",
            json={
                "message_pattern": "*",
                "severity_threshold": 6,
                "sample_message": "warning level event",
                "sample_severity": 4,
            },
        )
        assert res_sev_warn.status_code == 200
        assert res_sev_warn.json()["matched"] is False

        # 6. Empty criteria rejected
        empty_res = await client.post(
            "/api/drop-rules",
            json={"message_pattern": "*"},
        )
        assert empty_res.status_code == 400

        # 7. Rule created with app only (message_pattern defaults to '*')
        app_only_res = await client.post(
            "/api/drop-rules",
            json={"app_pattern": "pvedaemon"},
        )
        assert app_only_res.status_code == 201
        assert app_only_res.json()["message_pattern"] == "*"
        assert app_only_res.json()["app_pattern"] == "pvedaemon"

    @pytest.mark.asyncio
    async def test_reset_counter(self, client: AsyncClient, auth_cookie: dict, tmp_path: Path):
        client.cookies = auth_cookie
        create_res = await client.post(
            "/api/drop-rules",
            json={"name": "Custom Drop Rule", "message_pattern": "count_reset_test"},
        )
        rule_id = create_res.json()["id"]
        assert create_res.json()["name"] == "Custom Drop Rule"

        # Simulate dropped logs
        flt = get_drop_filter()
        flt.should_drop(None, None, None, "this is a count_reset_test line")
        flt.flush_counts()

        # Reset counter
        reset_res = await client.post(f"/api/drop-rules/{rule_id}/reset")
        assert reset_res.status_code == 200
        assert reset_res.json()["dropped_count"] == 0
        assert reset_res.json()["name"] == "Custom Drop Rule"

    @pytest.mark.asyncio
    async def test_reset_all_counters(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        first = (await client.post("/api/drop-rules", json={"message_pattern": "first_noise"})).json()["id"]
        second = (await client.post("/api/drop-rules", json={"message_pattern": "second_noise"})).json()["id"]
        flt = get_drop_filter()
        for _ in range(3):
            flt.should_drop(None, None, None, "a first_noise line")
        flt.flush_counts()
        # Not flushed yet: the reset clears it too
        flt.should_drop(None, None, None, "a second_noise line")

        res = await client.post("/api/drop-rules/reset")
        assert res.status_code == 200
        assert res.json()["detail"] == "Reset the counters of 2 drop rules."
        listed = {r["id"]: r["dropped_count"] for r in (await client.get("/api/drop-rules")).json()}
        assert listed == {first: 0, second: 0}

        # A drop after the reset counts from 1
        flt.should_drop(None, None, None, "a second_noise line")
        flt.flush_counts()
        listed = {r["id"]: r["dropped_count"] for r in (await client.get("/api/drop-rules")).json()}
        assert listed == {first: 0, second: 1}

    @pytest.mark.asyncio
    async def test_update_rule_resets_counter_on_criteria_change(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        create_res = await client.post(
            "/api/drop-rules",
            json={"message_pattern": "initial_pattern"},
        )
        rule_id = create_res.json()["id"]

        flt = get_drop_filter()
        flt.should_drop(None, None, None, "log with initial_pattern")
        flt.flush_counts()

        # Check count > 0
        get_res = await client.get("/api/drop-rules")
        rule = next(r for r in get_res.json() if r["id"] == rule_id)
        assert rule["dropped_count"] == 1

        # Update only is_enabled - should NOT reset counter
        toggle_res = await client.put(
            f"/api/drop-rules/{rule_id}",
            json={"is_enabled": False},
        )
        assert toggle_res.status_code == 200
        assert toggle_res.json()["dropped_count"] == 1

        # Update message_pattern (criteria change) - SHOULD reset counter to 0
        update_res = await client.put(
            f"/api/drop-rules/{rule_id}",
            json={"message_pattern": "new_pattern"},
        )
        assert update_res.status_code == 200
        assert update_res.json()["dropped_count"] == 0

        # Re-enable rule
        await client.put(
            f"/api/drop-rules/{rule_id}",
            json={"is_enabled": True},
        )

        # Simulate another drop
        flt.should_drop(None, None, None, "new_pattern")
        flt.flush_counts()
        get_res2 = await client.get("/api/drop-rules")
        rule2 = next(r for r in get_res2.json() if r["id"] == rule_id)
        assert rule2["dropped_count"] == 1

        # Update severity_threshold (criteria change) - SHOULD reset counter to 0
        update_sev_res = await client.put(
            f"/api/drop-rules/{rule_id}",
            json={"severity_threshold": 6},
        )
        assert update_sev_res.status_code == 200
        assert update_sev_res.json()["dropped_count"] == 0
        assert update_sev_res.json()["severity_threshold"] == 6

    @pytest.mark.asyncio
    async def test_severity_threshold_validation_and_crud(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        # 1. Invalid severity_threshold (< 0 or > 7) rejected
        invalid_high = await client.post(
            "/api/drop-rules",
            json={"message_pattern": "test", "severity_threshold": 8},
        )
        assert invalid_high.status_code == 422

        invalid_low = await client.post(
            "/api/drop-rules",
            json={"message_pattern": "test", "severity_threshold": -1},
        )
        assert invalid_low.status_code == 422

        # 2. Rule created with severity_threshold only (message defaults to '*')
        sev_only = await client.post(
            "/api/drop-rules",
            json={"severity_threshold": 7},
        )
        assert sev_only.status_code == 201
        assert sev_only.json()["severity_threshold"] == 7
        assert sev_only.json()["message_pattern"] == "*"
        rule_id = sev_only.json()["id"]

        # 3. Update clearing severity_threshold back to None (null)
        clear_res = await client.put(
            f"/api/drop-rules/{rule_id}",
            json={"severity_threshold": None, "app_pattern": "sshd"},
        )
        assert clear_res.status_code == 200
        assert clear_res.json()["severity_threshold"] is None
        assert clear_res.json()["app_pattern"] == "sshd"

    @pytest.mark.asyncio
    async def test_drop_rule_name_crud_and_fallback(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        # 1. Create rule with explicit name
        res = await client.post(
            "/api/drop-rules",
            json={
                "name": "Drop Noisy Nginx Health",
                "app_pattern": "nginx",
                "message_pattern": "GET /health 200",
            },
        )
        assert res.status_code == 201
        data = res.json()
        assert data["name"] == "Drop Noisy Nginx Health"
        rule_id = data["id"]

        # 2. Update name
        up_res = await client.put(
            f"/api/drop-rules/{rule_id}",
            json={"name": "Renamed Filter Rule"},
        )
        assert up_res.status_code == 200
        assert up_res.json()["name"] == "Renamed Filter Rule"

        # 3. Verify in list
        list_res = await client.get("/api/drop-rules")
        assert list_res.status_code == 200
        matched = [r for r in list_res.json() if r["id"] == rule_id]
        assert len(matched) == 1
        assert matched[0]["name"] == "Renamed Filter Rule"

        # 4. Clean up
        await client.delete(f"/api/drop-rules/{rule_id}")

    @pytest.mark.asyncio
    async def test_reorder_drop_rules(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie

        # 1. Create three drop rules
        r1 = (await client.post("/api/drop-rules", json={"name": "Rule One", "message_pattern": "p1"})).json()
        r2 = (await client.post("/api/drop-rules", json={"name": "Rule Two", "message_pattern": "p2"})).json()
        r3 = (await client.post("/api/drop-rules", json={"name": "Rule Three", "message_pattern": "p3"})).json()
        r1_id, r2_id, r3_id = r1["id"], r2["id"], r3["id"]

        # Fetch current list of all rule IDs
        cur_list = (await client.get("/api/drop-rules")).json()
        all_ids = [r["id"] for r in cur_list]

        # 2. Duplicate rule IDs rejected with 400
        bad_dup = [r1_id, r1_id] + [i for i in all_ids if i not in (r1_id,)]
        res_dup = await client.put("/api/drop-rules/reorder", json={"rule_ids": bad_dup})
        assert res_dup.status_code == 400

        # 3. Partial / missing rule IDs rejected with 400
        res_partial = await client.put("/api/drop-rules/reorder", json={"rule_ids": [r1_id, r2_id]})
        assert res_partial.status_code == 400

        # 4. Unknown rule ID rejected with 400
        bad_unknown = all_ids[:-1] + [999999]
        res_unk = await client.put("/api/drop-rules/reorder", json={"rule_ids": bad_unknown})
        assert res_unk.status_code == 400

        # 5. Successful reorder: move r3 to the front
        other_ids = [i for i in all_ids if i not in (r1_id, r2_id, r3_id)]
        new_order = [r3_id, r1_id, r2_id] + other_ids
        reorder_res = await client.put("/api/drop-rules/reorder", json={"rule_ids": new_order})
        assert reorder_res.status_code == 200
        reordered_items = reorder_res.json()
        assert [r["id"] for r in reordered_items] == new_order

        # Verify display_order values are sequential 1, 2, 3...
        for idx, item in enumerate(reordered_items, start=1):
            assert item["display_order"] == idx

        # 6. GET /api/drop-rules returns the updated order
        get_res = await client.get("/api/drop-rules")
        assert get_res.status_code == 200
        assert [r["id"] for r in get_res.json()] == new_order

        # 7. In-memory drop filter rules are synchronized
        filter_rules = get_drop_filter()._rules
        filter_ids = [r.id for r in filter_rules]
        assert filter_ids.index(r3_id) < filter_ids.index(r1_id) < filter_ids.index(r2_id)



# ===================================================================
# 3. Saved Views API Endpoints Tests
# ===================================================================

class TestSavedViewsApi:

    @pytest.mark.asyncio
    async def test_auth_required(self, client: AsyncClient):
        res = await client.get("/api/saved-views")
        assert res.status_code == 401

    @pytest.mark.asyncio
    async def test_crud_and_pin_ordering(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        # 1. Create two views: one unpinned 'Zebra', one pinned 'Alpha'
        v1_res = await client.post(
            "/api/saved-views",
            json={
                "name": "Zebra Unpinned",
                "query_params": {"q": "error", "severity": 3},
                "is_pinned": False,
            },
        )
        assert v1_res.status_code == 201
        v1_id = v1_res.json()["id"]
        assert v1_res.json()["name"] == "Zebra Unpinned"
        assert v1_res.json()["query_params"] == {"q": "error", "severity": 3}

        v2_res = await client.post(
            "/api/saved-views",
            json={
                "name": "Alpha Pinned",
                "query_params": {"app": "traefik"},
                "is_pinned": True,
            },
        )
        assert v2_res.status_code == 201
        v2_id = v2_res.json()["id"]

        # 2. List views: pinned views come first
        list_res = await client.get("/api/saved-views")
        assert list_res.status_code == 200
        views = list_res.json()
        assert len(views) >= 2
        # Alpha Pinned should be first because is_pinned = 1
        assert views[0]["name"] == "Alpha Pinned"
        assert views[0]["is_pinned"] is True

        # 3. Update view: toggle pin on Zebra Unpinned
        up_res = await client.put(
            f"/api/saved-views/{v1_id}",
            json={"is_pinned": True, "name": "A-Zebra Pinned"},
        )
        assert up_res.status_code == 200
        assert up_res.json()["is_pinned"] is True

        # 4. Delete view
        del_res = await client.delete(f"/api/saved-views/{v1_id}")
        assert del_res.status_code == 200
        del_res_404 = await client.delete(f"/api/saved-views/{v1_id}")
        assert del_res_404.status_code == 404

        # Clean up v2
        await client.delete(f"/api/saved-views/{v2_id}")


# ===================================================================
# 4. End-to-End Ingestion Pipeline Filtering Tests
# ===================================================================

class TestDropRulesIngestionPipeline:

    @pytest.mark.asyncio
    async def test_pipeline_discards_matching_log(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            """
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at)
            VALUES (NULL, 'noisy-app', 'heartbeat', 0, 1, 0, datetime('now'))
            """
        )
        conn.commit()
        conn.close()

        flt = get_drop_filter()
        flt.db_path = db_file
        flt.reload_rules()

        asm = pipeline_mod.KeyedMultilineAssembler()
        initial_filter_drops = pipeline_mod.get_dropped_by_filter_count()

        # Feed a matching log
        await asm.feed(
            "stream1",
            {
                "timestamp": "2024-01-01T00:00:00Z",
                "received_at": "2024-01-01T00:00:00Z",
                "source_ip": "10.0.0.1",
                "source_alias": "srv1",
                "app_name": "noisy-app",
                "facility": 1,
                "severity": 6,
                "message": "routine heartbeat check",
                "raw": "raw heartbeat",
            },
        )
        await asm.flush_all()

        # Queue should be empty because matching log was discarded
        queue = pipeline_mod.get_queue()
        assert queue.qsize() == 0

        # Global metric and rule-level metric incremented
        assert pipeline_mod.get_dropped_by_filter_count() == initial_filter_drops + 1
        assert sum(flt.get_all_pending_counts().values()) == 1

        # Feed a non-matching log
        await asm.feed(
            "stream2",
            {
                "timestamp": "2024-01-01T00:00:01Z",
                "received_at": "2024-01-01T00:00:01Z",
                "source_ip": "10.0.0.1",
                "source_alias": "srv1",
                "app_name": "noisy-app",
                "facility": 1,
                "severity": 3,
                "message": "critical disk failure",
                "raw": "raw failure",
            },
        )
        await asm.flush_all()

        # Queue should now have 1 item
        assert queue.qsize() == 1
        item = queue.get_nowait()
        assert item["message"] == "critical disk failure"

    @pytest.mark.asyncio
    async def test_internal_log_handler_filtering(self, tmp_path: Path):
        import logging
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            """
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at)
            VALUES (NULL, NULL, 'suppress_internal_token', 0, 1, 0, datetime('now'))
            """
        )
        conn.commit()
        conn.close()

        flt = get_drop_filter()
        flt.db_path = db_file
        flt.reload_rules()

        handler = pipeline_mod.InternalLogHandler(level=logging.INFO)
        queue = pipeline_mod.get_queue()
        while not queue.empty():
            queue.get_nowait()

        record = logging.LogRecord(
            name="app.test",
            level=logging.WARNING,
            pathname="test.py",
            lineno=1,
            msg="This contains suppress_internal_token test",
            args=(),
            exc_info=None,
        )
        handler.emit(record)

        # Should be dropped and not enqueued
        assert queue.qsize() == 0

    @pytest.mark.asyncio
    async def test_pipeline_severity_threshold_filtering(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            """
            INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, severity_threshold, dropped_count, created_at)
            VALUES (NULL, 'api-worker', '*', 0, 1, 6, 0, datetime('now'))
            """
        )
        conn.commit()
        conn.close()

        flt = get_drop_filter()
        flt.db_path = db_file
        flt.reload_rules()

        asm = pipeline_mod.KeyedMultilineAssembler()
        queue = pipeline_mod.get_queue()
        while not queue.empty():
            queue.get_nowait()

        # 1. Info log (severity 6 >= threshold 6) -> dropped
        await asm.feed(
            "stream_info",
            {
                "timestamp": "2024-01-01T00:00:00Z",
                "received_at": "2024-01-01T00:00:00Z",
                "source_ip": "10.0.0.1",
                "source_alias": "srv1",
                "app_name": "api-worker",
                "facility": 1,
                "severity": 6,
                "message": "Routine status ping",
                "raw": "raw ping",
            },
        )
        await asm.flush_all()
        assert queue.qsize() == 0

        # 2. Warning log (severity 4 < threshold 6) -> kept and enqueued
        await asm.feed(
            "stream_warn",
            {
                "timestamp": "2024-01-01T00:00:01Z",
                "received_at": "2024-01-01T00:00:01Z",
                "source_ip": "10.0.0.1",
                "source_alias": "srv1",
                "app_name": "api-worker",
                "facility": 1,
                "severity": 4,
                "message": "High memory consumption warning",
                "raw": "raw warning",
            },
        )
        await asm.flush_all()
        assert queue.qsize() == 1
        item = queue.get_nowait()
        assert item["message"] == "High memory consumption warning"
        assert item["severity"] == 4


# ===================================================================
# 5. Drop rule update and reorder regressions
# ===================================================================

class TestDropRuleUpdateRegressions:

    async def _create(self, client: AsyncClient) -> int:
        res = await client.post(
            "/api/drop-rules",
            json={
                "name": "Scoped Rule",
                "source_pattern": "192.168.1.*",
                "app_pattern": "dnsmasq",
                "message_pattern": "DHCPACK",
            },
        )
        assert res.status_code == 201
        return res.json()["id"]

    @pytest.mark.asyncio
    async def test_update_with_null_source_and_app_clears_them(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule_id = await self._create(client)
        res = await client.put(
            f"/api/drop-rules/{rule_id}",
            json={"source_pattern": None, "app_pattern": None},
        )
        assert res.status_code == 200
        assert res.json()["source_pattern"] is None
        assert res.json()["app_pattern"] is None
        listed = next(r for r in (await client.get("/api/drop-rules")).json() if r["id"] == rule_id)
        assert listed["source_pattern"] is None
        assert listed["app_pattern"] is None
        # The in-memory filter now drops the message from any host and app
        assert get_drop_filter().should_drop("other-host", "10.0.0.1", "nginx", "DHCPACK seen") == rule_id

    @pytest.mark.asyncio
    async def test_update_with_empty_string_clears_source_and_app(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule_id = await self._create(client)
        res = await client.put(
            f"/api/drop-rules/{rule_id}",
            json={"source_pattern": "", "app_pattern": "  "},
        )
        assert res.status_code == 200
        assert res.json()["source_pattern"] is None
        assert res.json()["app_pattern"] is None

    @pytest.mark.asyncio
    async def test_update_without_fields_keeps_source_app_and_name(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule_id = await self._create(client)
        res = await client.put(f"/api/drop-rules/{rule_id}", json={"is_enabled": False})
        assert res.status_code == 200
        data = res.json()
        assert data["source_pattern"] == "192.168.1.*"
        assert data["app_pattern"] == "dnsmasq"
        assert data["name"] == "Scoped Rule"

    @pytest.mark.asyncio
    async def test_update_with_null_name_falls_back_to_derived_name(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule_id = await self._create(client)
        res = await client.put(f"/api/drop-rules/{rule_id}", json={"name": None})
        assert res.status_code == 200
        assert res.json()["name"] == "dnsmasq"

    @pytest.mark.asyncio
    async def test_clearing_source_counts_as_criteria_change(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule_id = await self._create(client)
        flt = get_drop_filter()
        assert flt.should_drop("router", "192.168.1.5", "dnsmasq", "DHCPACK") == rule_id
        flt.flush_counts()
        res = await client.put(f"/api/drop-rules/{rule_id}", json={"source_pattern": None})
        assert res.status_code == 200
        assert res.json()["dropped_count"] == 0

    @pytest.mark.asyncio
    async def test_reorder_reloads_rules_off_the_event_loop(self, client: AsyncClient, auth_cookie: dict, monkeypatch):
        import threading

        client.cookies = auth_cookie
        rule_id = await self._create(client)
        loop_thread = threading.get_ident()
        reload_threads: list[int] = []
        original_reload = DropFilter.reload_rules

        def _spy_reload(self, conn=None):
            reload_threads.append(threading.get_ident())
            return original_reload(self, conn)

        monkeypatch.setattr(DropFilter, "reload_rules", _spy_reload)
        res = await client.put("/api/drop-rules/reorder", json={"rule_ids": [rule_id]})
        assert res.status_code == 200
        assert reload_threads, "reorder must reload the drop filter"
        assert loop_thread not in reload_threads

    def test_reload_uses_configured_connection_helper(self, tmp_path: Path, monkeypatch):
        from app.services import drop_filter as drop_filter_mod

        calls: list[str] = []
        real_get_connection = get_connection

        def _spy(db_path, *args, **kwargs):
            calls.append(str(db_path))
            return real_get_connection(db_path, *args, **kwargs)

        monkeypatch.setattr(drop_filter_mod, "get_connection", _spy)
        flt = DropFilter(tmp_path / "logs.db")
        flt.reload_rules()
        assert calls, "reload_rules must open SQLite through get_connection so the WAL and busy_timeout pragmas apply"

    @pytest.mark.asyncio
    async def test_failed_commit_keeps_in_memory_counter(self, client: AsyncClient, auth_cookie: dict, monkeypatch):
        import sqlite3

        from app.api import drop_rules as drop_rules_api

        client.cookies = auth_cookie
        rule_id = await self._create(client)
        flt = get_drop_filter()
        assert flt.should_drop("router", "192.168.1.5", "dnsmasq", "DHCPACK") == rule_id
        assert flt.get_pending_count(rule_id) == 1

        class _FailingCommitConn:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def commit(self):
                raise sqlite3.OperationalError("database is locked")

        real_run_db_query = drop_rules_api.run_db_query

        async def _run_with_failing_commit(fn, *args, **kwargs):
            return await real_run_db_query(lambda conn: fn(_FailingCommitConn(conn)), *args, **kwargs)

        monkeypatch.setattr(drop_rules_api, "run_db_query", _run_with_failing_commit)
        with pytest.raises(sqlite3.OperationalError):
            await client.put(f"/api/drop-rules/{rule_id}", json={"message_pattern": "DHCPNAK"})

        assert flt.get_pending_count(rule_id) == 1


# ===================================================================
# 6. User regex engine for drop rules
# ===================================================================

class TestDropRuleUserRegexEngine:

    @pytest.mark.asyncio
    async def test_dry_run_regex_is_case_insensitive(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await client.post(
            "/api/drop-rules/test",
            json={"message_pattern": r"health(check|_status)", "is_regex": True, "sample_message": "HEALTHCHECK ok"},
        )
        assert res.status_code == 200
        assert res.json() == {"matched": True, "error": None}

    @pytest.mark.asyncio
    async def test_dry_run_slow_pattern_times_out_within_bound(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await client.post(
            "/api/drop-rules/test",
            json={"message_pattern": r"(a|a)+$", "is_regex": True, "sample_message": "a" * 4000 + "!"},
        )
        assert res.status_code == 200
        assert res.json() == {"matched": False, "error": None}

    def test_slow_stored_rule_times_out_as_no_match(self, tmp_path: Path, caplog):
        import logging
        import time

        import app.core.regex_validator as regex_validator

        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        conn.execute(
            "INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at) "
            "VALUES (NULL, NULL, '(a|aa)+$', 1, 1, 0, datetime('now'))"
        )
        conn.commit()
        conn.close()

        regex_validator.reset_user_regex_timeout_stats()
        flt = DropFilter(db_file)
        assert len(flt._rules) == 1
        rule_id = flt._rules[0].id

        caplog.set_level(logging.WARNING, logger="app.core.regex_validator")
        started = time.monotonic()
        assert flt.should_drop(None, None, None, "a" * 16383 + "!") is None
        assert time.monotonic() - started < 0.5
        assert regex_validator.get_user_regex_timeout_counts() == {f"drop rule {rule_id}": 1}
        assert any(f"drop rule {rule_id}" in r.getMessage() for r in caplog.records)
        regex_validator.reset_user_regex_timeout_stats()


class TestDropRuleTimeoutAutoDisable:
    """A drop rule whose pattern keeps timing out is disabled automatically."""

    class _TimingOutPattern:
        def __init__(self, pattern):
            self.pattern = pattern
            self.calls = 0

        def search(self, text, timeout=None):
            self.calls += 1
            raise TimeoutError("injected")

    @pytest.fixture
    def setup(self, tmp_path: Path, monkeypatch):
        import app.core.regex_validator as regex_validator
        import app.services.drop_filter as drop_filter_mod

        db_file = tmp_path / "logs.db"
        conn = get_connection(db_file)
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at) "
            "VALUES (NULL, NULL, 'slow(x|y)', 1, 1, 0, datetime('now'))"
        )
        slow_id = cur.lastrowid
        cur.execute(
            "INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at) "
            "VALUES (NULL, NULL, 'noise', 0, 1, 0, datetime('now'))"
        )
        fast_id = cur.lastrowid
        conn.commit()
        conn.close()

        fake = self._TimingOutPattern("slow(x|y)")
        real_compile = drop_filter_mod.compile_user_pattern

        def _compile(pattern, flags=0):
            if pattern == "slow(x|y)":
                return fake
            return real_compile(pattern, flags)

        monkeypatch.setattr(drop_filter_mod, "compile_user_pattern", _compile)
        regex_validator.reset_user_regex_timeout_stats()
        clock = [100.0]
        flt = DropFilter(db_file)
        flt._timeout_tracker = regex_validator.RuleTimeoutTracker(clock=lambda: clock[0])
        yield {"db": db_file, "flt": flt, "fake": fake, "clock": clock, "slow_id": slow_id, "fast_id": fast_id}
        regex_validator.reset_user_regex_timeout_stats()

    @staticmethod
    def _is_enabled(db_file: Path, rule_id: int) -> int:
        conn = get_connection(db_file)
        try:
            return conn.execute("SELECT is_enabled FROM drop_rules WHERE id = ?", (rule_id,)).fetchone()[0]
        finally:
            conn.close()

    def test_rule_disabled_after_threshold_and_error_logged_once(self, setup, caplog):
        import logging

        caplog.set_level(logging.ERROR, logger="app.services.drop_filter")
        flt = setup["flt"]
        for i in range(19):
            assert flt.should_drop(None, None, None, f"line {i}") is None
        flt.flush_counts()
        assert self._is_enabled(setup["db"], setup["slow_id"]) == 1

        assert flt.should_drop(None, None, None, "line 19") is None
        # The rule stops running at once, before the database write
        assert setup["slow_id"] not in [r.id for r in flt._rules]
        for i in range(5):
            assert flt.should_drop(None, None, None, f"more {i}") is None
        assert setup["fake"].calls == 20

        # Without a running event loop the write happens with the next count flush
        flt.flush_counts()
        assert self._is_enabled(setup["db"], setup["slow_id"]) == 0
        assert [r.id for r in flt._rules] == [setup["fast_id"]]
        assert flt.should_drop(None, None, None, "noise here") == setup["fast_id"]

        errors = [r for r in caplog.records if "disabled automatically" in r.getMessage()]
        assert len(errors) == 1
        msg = errors[0].getMessage()
        assert "drop rule" in msg.lower() and str(setup["slow_id"]) in msg
        assert "timed out 20 times in 5 minutes" in msg

        # Flushing again does nothing more
        flt.flush_counts()
        assert len([r for r in caplog.records if "disabled automatically" in r.getMessage()]) == 1

    @pytest.mark.asyncio
    async def test_write_is_scheduled_at_once_inside_an_event_loop(self, setup):
        flt = setup["flt"]
        for i in range(20):
            flt.should_drop(None, None, None, f"line {i}")
        assert flt._auto_disable_tasks
        await asyncio.gather(*list(flt._auto_disable_tasks))
        assert self._is_enabled(setup["db"], setup["slow_id"]) == 0

    def test_reload_before_the_write_lands_keeps_the_rule_off(self, setup):
        flt = setup["flt"]
        for i in range(20):
            flt.should_drop(None, None, None, f"line {i}")
        flt.reload_rules()
        assert setup["slow_id"] not in [r.id for r in flt._rules]
        flt.flush_counts()
        assert self._is_enabled(setup["db"], setup["slow_id"]) == 0

    @staticmethod
    def _fail_disable_writes(monkeypatch, failures: int) -> list[int]:
        """Make the first `failures` disable writes fail as a locked database would; returns the attempt log."""
        import sqlite3

        import app.services.drop_filter as drop_filter_mod

        attempts: list[int] = []
        real_get = drop_filter_mod.get_connection

        class _Conn:
            def __init__(self, conn):
                self._conn = conn

            def __enter__(self):
                self._conn.__enter__()
                return self

            def __exit__(self, *exc):
                return self._conn.__exit__(*exc)

            def execute(self, sql, *args):
                if sql.startswith("UPDATE drop_rules SET is_enabled = 0"):
                    attempts.append(len(attempts) + 1)
                    if len(attempts) <= failures:
                        raise sqlite3.OperationalError("database is locked")
                return self._conn.execute(sql, *args)

            def __getattr__(self, name):
                return getattr(self._conn, name)

        monkeypatch.setattr(drop_filter_mod, "get_connection", lambda db: _Conn(real_get(db)))
        return attempts
    def test_re_enabled_rule_is_not_disabled_again_in_the_same_process(self, setup, caplog):
        import logging

        caplog.set_level(logging.ERROR, logger="app.services.drop_filter")
        flt = setup["flt"]
        for i in range(20):
            flt.should_drop(None, None, None, f"line {i}")
        flt.flush_counts()
        conn = get_connection(setup["db"])
        conn.execute("UPDATE drop_rules SET is_enabled = 1 WHERE id = ?", (setup["slow_id"],))
        conn.commit()
        conn.close()
        flt.reload_rules()
        for i in range(40):
            flt.should_drop(None, None, None, f"line {i}")
        flt.flush_counts()
        assert self._is_enabled(setup["db"], setup["slow_id"]) == 1
        assert len([r for r in caplog.records if "disabled automatically" in r.getMessage()]) == 1


    def test_failed_disable_write_is_retried_with_the_next_flush(self, setup, monkeypatch, caplog):
        attempts = self._fail_disable_writes(monkeypatch, failures=1)
        flt = setup["flt"]
        for i in range(20):
            flt.should_drop(None, None, None, f"line {i}")
        flt.flush_counts()
        assert attempts == [1]
        assert self._is_enabled(setup["db"], setup["slow_id"]) == 1
        flt.reload_rules()
        assert setup["slow_id"] not in [r.id for r in flt._rules]

        flt.flush_counts()
        assert attempts == [1, 2]
        assert self._is_enabled(setup["db"], setup["slow_id"]) == 0
        assert not flt._auto_disables.pending()
        assert any("retrying with the next count flush" in r.getMessage() for r in caplog.records)


# ===================================================================
# Saved view names are unique, ignoring case
# ===================================================================

class TestSavedViewUniqueNames:

    @staticmethod
    async def _create(client: AsyncClient, name: str, **extra):
        return await client.post(
            "/api/saved-views",
            json={"name": name, "query_params": {"q": "error"}, **extra},
        )

    @pytest.mark.asyncio
    async def test_duplicate_create_is_refused_ignoring_case(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        assert (await self._create(client, "Errors")).status_code == 201

        for name, shown in (("Errors", "Errors"), ("ERRORS", "ERRORS"), ("  errors  ", "errors")):
            res = await self._create(client, name)
            assert res.status_code == 409
            assert res.json()["detail"] == f'A saved view named "{shown}" already exists.'

        names = [v["name"] for v in (await client.get("/api/saved-views")).json()]
        assert names == ["Errors"]

    @pytest.mark.asyncio
    async def test_create_stores_the_trimmed_name(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await self._create(client, "  Disk warnings  ")
        assert res.status_code == 201
        assert res.json()["name"] == "Disk warnings"

    @pytest.mark.asyncio
    async def test_rename_to_another_views_name_is_refused(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        await self._create(client, "Errors")
        other_id = (await self._create(client, "Warnings")).json()["id"]

        res = await client.put(f"/api/saved-views/{other_id}", json={"name": "errors"})
        assert res.status_code == 409
        assert res.json()["detail"] == 'A saved view named "errors" already exists.'
        names = sorted(v["name"] for v in (await client.get("/api/saved-views")).json())
        assert names == ["Errors", "Warnings"]

    @pytest.mark.asyncio
    async def test_rename_to_own_name_in_another_case_works(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        view_id = (await self._create(client, "errors")).json()["id"]

        res = await client.put(f"/api/saved-views/{view_id}", json={"name": " Errors "})
        assert res.status_code == 200
        assert res.json()["name"] == "Errors"

    @pytest.mark.asyncio
    async def test_pin_and_filter_updates_do_not_check_the_name(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        first_id = (await self._create(client, "Errors")).json()["id"]
        second_id = (await self._create(client, "Warnings", is_pinned=True)).json()["id"]

        for view_id, pinned in ((first_id, True), (second_id, False)):
            res = await client.put(f"/api/saved-views/{view_id}", json={"is_pinned": pinned})
            assert res.status_code == 200
            assert res.json()["is_pinned"] is pinned
        res = await client.put(f"/api/saved-views/{first_id}", json={"query_params": {"app": "nginx"}})
        assert res.status_code == 200
        assert res.json()["name"] == "Errors"
        assert res.json()["query_params"] == {"app": "nginx"}

    @pytest.mark.asyncio
    async def test_blank_names_are_refused(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        for name in ("", "   ", "\t\n"):
            assert (await self._create(client, name)).status_code == 422

        view_id = (await self._create(client, "Errors")).json()["id"]
        res = await client.put(f"/api/saved-views/{view_id}", json={"name": "   "})
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_length_limit_is_checked_after_trimming(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await self._create(client, "  " + "x" * 100 + "  ")
        assert res.status_code == 201
        assert res.json()["name"] == "x" * 100
        assert (await self._create(client, "y" * 101)).status_code == 422

    @pytest.mark.asyncio
    async def test_unique_index_race_gives_409(self, client: AsyncClient, auth_cookie: dict, monkeypatch):
        """If two requests pass the name check together, the unique index still turns the second into a 409."""
        from app.api import saved_views as saved_views_mod

        client.cookies = auth_cookie
        await self._create(client, "Errors")
        other_id = (await self._create(client, "Warnings")).json()["id"]
        monkeypatch.setattr(saved_views_mod, "_raise_if_name_taken", lambda *args, **kwargs: None)

        res = await self._create(client, "errors")
        assert res.status_code == 409
        assert res.json()["detail"] == 'A saved view named "errors" already exists.'

        res = await client.put(f"/api/saved-views/{other_id}", json={"name": "ERRORS"})
        assert res.status_code == 409
        assert res.json()["detail"] == 'A saved view named "ERRORS" already exists.'

        names = sorted(v["name"] for v in (await client.get("/api/saved-views")).json())
        assert names == ["Errors", "Warnings"]


def _list_rule(source_pattern=None, app_pattern=None, message_pattern="*") -> CompiledDropRule:
    return CompiledDropRule(
        id=1,
        source_pattern=source_pattern,
        app_pattern=app_pattern,
        message_pattern=message_pattern,
        is_regex=False,
        is_enabled=True,
    )


class TestDropRulePatternLists:
    """A drop rule's host and app fields each hold a comma-separated list of patterns."""

    def test_split_and_normalise(self):
        assert split_pattern_list(None) == []
        assert split_pattern_list(" , ,") == []
        assert split_pattern_list(" sshd ,CRON,, cron , ngin* ") == ["sshd", "CRON", "ngin*"]
        assert normalize_pattern_list(" sshd ,CRON,, cron , ngin* ") == "sshd, CRON, ngin*"
        assert normalize_pattern_list(" , ") is None
        assert normalize_pattern_list("nginx") == "nginx"

    @pytest.mark.parametrize(
        ("pattern", "matching", "other"),
        [
            ("sshd, cron", ["sshd", "CRON", " Cron "], ["sshd2", "cro", "", "postfix"]),
            ("sshd, ngin*", ["sshd", "nginx", "NGINX-proxy"], ["ssh", "apache"]),
            ("ngin?, *proxy", ["nginx", "traefik-proxy"], ["ngin", "proxy-1"]),
            ("a,,b,", ["a", "b"], ["", "a,b"]),
        ],
    )
    def test_any_app_in_the_list_matches(self, pattern, matching, other):
        rule = _list_rule(app_pattern=pattern)
        for app in matching:
            assert rule.matches("host", "10.0.0.1", app, "msg"), app
        for app in other:
            assert not rule.matches("host", "10.0.0.1", app, "msg"), app
        assert not rule.matches("host", "10.0.0.1", None, "msg")

    def test_any_host_in_the_list_matches_by_alias_or_ip(self):
        rule = _list_rule(source_pattern="router, 192.168.1.*, NAS")
        assert rule.matches("Router", "10.0.0.1", "app", "msg")
        assert rule.matches("nas", None, "app", "msg")
        assert rule.matches("printer", "192.168.1.40", "app", "msg")
        assert rule.matches(None, "192.168.1.40", "app", "msg")
        assert not rule.matches("printer", "10.0.0.1", "app", "msg")
        assert not rule.matches(None, None, "app", "msg")

    def test_host_list_and_app_list_must_both_match(self):
        rule = _list_rule(source_pattern="web-01, web-02", app_pattern="nginx, php-fpm", message_pattern="slow")
        assert rule.matches("web-02", None, "php-fpm", "slow request")
        assert not rule.matches("web-03", None, "php-fpm", "slow request")
        assert not rule.matches("web-01", None, "redis", "slow request")
        assert not rule.matches("web-01", None, "nginx", "fast request")

    def test_filter_drops_from_each_listed_app(self, tmp_path: Path):
        db_file = tmp_path / "logs.db"
        run_migrations(db_file)
        conn = get_connection(db_file)
        conn.execute(
            "INSERT INTO drop_rules (source_pattern, app_pattern, message_pattern, is_regex, is_enabled, dropped_count, created_at) "
            "VALUES (NULL, 'cron, CRON.d, systemd-*', 'session', 0, 1, 0, datetime('now'))"
        )
        conn.commit()
        conn.close()

        flt = DropFilter(db_file)
        assert flt.should_drop("h", "10.0.0.1", "cron", "session opened") is not None
        assert flt.should_drop("h", "10.0.0.1", "cron.d", "session opened") is not None
        assert flt.should_drop("h", "10.0.0.1", "systemd-logind", "session opened") is not None
        assert flt.should_drop("h", "10.0.0.1", "sshd", "session opened") is None

    @pytest.mark.asyncio
    async def test_create_and_update_store_the_normalised_list(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await client.post(
            "/api/drop-rules",
            json={"source_pattern": " web-01 ,WEB-01,, web-02 ", "app_pattern": "sshd ,cron,SSHD", "message_pattern": "x"},
        )
        assert res.status_code == 201, res.text
        data = res.json()
        assert data["source_pattern"] == "web-01, web-02"
        assert data["app_pattern"] == "sshd, cron"
        # The default name is the app list
        assert data["name"] == "sshd, cron"

        res = await client.put(f"/api/drop-rules/{data['id']}", json={"app_pattern": "nginx,, ngin* ", "source_pattern": " , "})
        assert res.status_code == 200, res.text
        updated = res.json()
        assert updated["app_pattern"] == "nginx, ngin*"
        assert updated["source_pattern"] is None

        listed = (await client.get("/api/drop-rules")).json()
        assert [(r["source_pattern"], r["app_pattern"]) for r in listed] == [(None, "nginx, ngin*")]
        assert get_drop_filter().should_drop("h", "10.0.0.1", "nginx-proxy", "x") == data["id"]

    @pytest.mark.asyncio
    async def test_only_commas_is_no_filter(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await client.post("/api/drop-rules", json={"app_pattern": " , ,", "message_pattern": "*"})
        assert res.status_code == 400

    @pytest.mark.asyncio
    async def test_long_list_default_name_fits_the_name_limit(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        apps = [f"container-number-{i:02d}" for i in range(12)]
        res = await client.post("/api/drop-rules", json={"app_pattern": ",".join(apps), "message_pattern": "x"})
        assert res.status_code == 201, res.text
        name = res.json()["name"]
        assert name == "container-number-00 and 11 more"
        # The name can be sent back unchanged when the rule is edited
        res = await client.put(f"/api/drop-rules/{res.json()['id']}", json={"name": name})
        assert res.status_code == 200, res.text

    @pytest.mark.asyncio
    async def test_the_255_character_limit_is_for_the_whole_list(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        too_long = ",".join(["a" * 50] * 6)  # 305 characters
        res = await client.post("/api/drop-rules", json={"app_pattern": too_long, "message_pattern": "x"})
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_import_skips_the_same_lists_in_another_order_or_case(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await client.post(
            "/api/drop-rules", json={"source_pattern": "web-01, web-02", "app_pattern": "cron, sshd", "message_pattern": "x"}
        )
        assert res.status_code == 201

        res = await client.post(
            "/api/drop-rules/import",
            json={
                "drop_rules": [
                    {"source_pattern": "WEB-02,web-01", "app_pattern": "sshd , Cron,", "message_pattern": "X"},
                    {"source_pattern": " web-03 ,web-03", "app_pattern": "cron,sshd", "message_pattern": "x"},
                    {"source_pattern": "web-03", "app_pattern": "CRON, sshd", "message_pattern": "x"},
                ]
            },
        )
        assert res.status_code == 200, res.text
        assert res.json() == {"imported": 1, "skipped": 2, "errors": []}
        listed = (await client.get("/api/drop-rules")).json()
        assert [(r["source_pattern"], r["app_pattern"], r["name"]) for r in listed][-1] == ("web-03", "cron, sshd", "cron, sshd")

    @pytest.mark.asyncio
    async def test_export_and_import_keep_the_list(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await client.post("/api/drop-rules", json={"app_pattern": "cron, sshd", "message_pattern": "x"})
        rule_id = res.json()["id"]
        bundle = (await client.get("/api/drop-rules/export")).json()
        assert bundle["drop_rules"][0]["app_pattern"] == "cron, sshd"

        await client.delete(f"/api/drop-rules/{rule_id}")
        res = await client.post("/api/drop-rules/import", json=bundle)
        assert res.json()["imported"] == 1
        listed = (await client.get("/api/drop-rules")).json()
        assert listed[0]["app_pattern"] == "cron, sshd"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("sample_source", "sample_app", "matched"),
        [
            ("web-02", "php-fpm", True),
            ("10.0.0.4", "NGINX", True),
            ("web-03", "nginx", False),
            ("web-01", "redis", False),
        ],
    )
    async def test_dry_run_with_lists(self, client: AsyncClient, auth_cookie: dict, sample_source, sample_app, matched):
        client.cookies = auth_cookie
        res = await client.post(
            "/api/drop-rules/test",
            json={
                "source_pattern": "web-01, web-02 ,10.0.0.*",
                "app_pattern": "nginx,php-*",
                "message_pattern": "slow",
                "sample_message": "slow request",
                "sample_source": sample_source,
                "sample_app": sample_app,
            },
        )
        assert res.status_code == 200, res.text
        assert res.json() == {"matched": matched, "error": None}


def test_rule_from_a_pattern_matches_its_lines_only():
    """The regular expression the Console builds from a template (api/patterns.ts templateToDropRule)."""
    import regex

    from app.services.drop_filter import CompiledDropRule, compile_user_pattern

    def rule(pattern: str) -> CompiledDropRule:
        return CompiledDropRule(
            id=1, source_pattern=None, app_pattern=None, message_pattern=pattern, is_regex=True, is_enabled=True,
            compiled_regex=compile_user_pattern(pattern, regex.IGNORECASE),
        )

    ok = rule(r"^\s*\S+\s+ok")
    assert ok.match_message("Request ok")
    assert not ok.match_message("token invalid")
    started = rule(r"^\s*INFO\s+\[main\]\s+Started\s+\S+")
    assert started.match_message("info  [main]\tStarted server\nsecond line")
    assert not started.match_message("first line\nINFO [main] Started server")
    # A quoted JSON value with spaces ("<**>" in the template) matches any title, up to its closing quote
    overseerr = rule(
        r'^\s*\[Notifications\]:\s+Sending\s+notification\(s\)\s+for\s+MEDIA_AUTO_APPROVED\s+'
        r'\{"subject":"(?:[^"\\]|\\.)+"\}[^\S\n]*(?:\n|$)'
    )
    line = '[Notifications]: Sending notification(s) for MEDIA_AUTO_APPROVED {{"subject":"{}"}}'
    for title in ("Spaceballs: The New One (2027)", "Up", "The Lord of the Rings"):
        assert overseerr.match_message(line.format(title))
    assert not overseerr.match_message(line.format('Up"} {"subject":"Down'))
    assert not overseerr.match_message(line.format("Up") + " again")


TEMPLATE = "Downloading Poster for <*> [<**>] <*>"
TEMPLATE_REGEX = r"^\s*Downloading\s+Poster\s+for\s+\S+\s*\[[^\]]+\]\s+\S+[^\S\n]*(?:\n|$)"


class TestDropRulePatternTemplate:
    """A rule made from a pattern keeps the pattern to show, only while its expression is the one made from it."""

    async def _create(self, client: AsyncClient, **extra) -> dict:
        res = await client.post(
            "/api/drop-rules",
            json={"app_pattern": "sonarr", "message_pattern": TEMPLATE_REGEX, "is_regex": True, "pattern_template": TEMPLATE, **extra},
        )
        assert res.status_code == 201, res.text
        return res.json()

    @pytest.mark.asyncio
    async def test_create_and_list_keep_the_pattern(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule = await self._create(client)
        assert rule["pattern_template"] == TEMPLATE
        listed = (await client.get("/api/drop-rules")).json()
        assert [r["pattern_template"] for r in listed] == [TEMPLATE]

    @pytest.mark.asyncio
    async def test_a_plain_text_rule_cannot_have_a_pattern(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        res = await client.post(
            "/api/drop-rules", json={"message_pattern": "Downloading Poster", "is_regex": False, "pattern_template": TEMPLATE}
        )
        assert res.status_code == 422
        res = await client.post("/api/drop-rules", json={"app_pattern": "x", "is_regex": True, "pattern_template": TEMPLATE})
        assert res.status_code == 422
        rule = await self._create(client)
        res = await client.put(f"/api/drop-rules/{rule['id']}", json={"is_regex": False, "pattern_template": TEMPLATE})
        assert res.status_code == 422
        assert (await client.get("/api/drop-rules")).json()[0]["pattern_template"] == TEMPLATE
        # Without a pattern, an empty one is no pattern
        res = await client.post("/api/drop-rules", json={"message_pattern": "y", "pattern_template": "  "})
        assert res.status_code == 201 and res.json()["pattern_template"] is None

    @pytest.mark.asyncio
    async def test_reset_counter_returns_the_pattern(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule = await self._create(client)
        res = await client.post(f"/api/drop-rules/{rule['id']}/reset")
        assert res.status_code == 200 and res.json()["pattern_template"] == TEMPLATE

    @pytest.mark.asyncio
    async def test_other_edits_and_the_same_expression_keep_the_pattern(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule = await self._create(client)
        res = await client.put(
            f"/api/drop-rules/{rule['id']}",
            json={"name": "Posters", "severity_threshold": 6, "message_pattern": TEMPLATE_REGEX, "is_regex": True},
        )
        assert res.status_code == 200 and res.json()["pattern_template"] == TEMPLATE
        assert (await client.get("/api/drop-rules")).json()[0]["pattern_template"] == TEMPLATE

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"message_pattern": r"^Downloading\s+Poster"},
            {"is_regex": False},
            {"pattern_template": None},
            {"pattern_template": ""},
        ],
    )
    async def test_a_new_expression_or_an_empty_pattern_drops_it(self, client: AsyncClient, auth_cookie: dict, body):
        client.cookies = auth_cookie
        rule = await self._create(client)
        res = await client.put(f"/api/drop-rules/{rule['id']}", json=body)
        assert res.status_code == 200, res.text
        assert res.json()["pattern_template"] is None
        assert (await client.get("/api/drop-rules")).json()[0]["pattern_template"] is None

    @pytest.mark.asyncio
    async def test_a_new_expression_sent_with_its_own_pattern_keeps_that_one(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule = await self._create(client)
        res = await client.put(
            f"/api/drop-rules/{rule['id']}",
            json={"message_pattern": r"^Fetching\s+\S+$", "is_regex": True, "pattern_template": "Fetching <*>"},
        )
        assert res.status_code == 200 and res.json()["pattern_template"] == "Fetching <*>"
        assert (await client.get("/api/drop-rules")).json()[0]["pattern_template"] == "Fetching <*>"

    @pytest.mark.asyncio
    async def test_export_and_import_keep_it_and_drop_it_where_a_rule_cannot_keep_it(self, client: AsyncClient, auth_cookie: dict):
        client.cookies = auth_cookie
        rule = await self._create(client)
        bundle = (await client.get("/api/drop-rules/export")).json()
        assert bundle["drop_rules"][0]["pattern_template"] == TEMPLATE
        single = (await client.get(f"/api/drop-rules/{rule['id']}/export")).json()
        assert single["drop_rule"]["pattern_template"] == TEMPLATE
        await client.delete(f"/api/drop-rules/{rule['id']}")
        bundle["drop_rules"] += [
            {"app_pattern": "a", "message_pattern": "plain text", "is_regex": False, "pattern_template": TEMPLATE},
            {"app_pattern": "b", "message_pattern": "^x$", "is_regex": True, "pattern_template": ["not", "text"]},
            {"app_pattern": "c", "message_pattern": "older export"},
        ]
        res = await client.post("/api/drop-rules/import", json=bundle)
        assert res.json() == {"imported": 4, "skipped": 0, "errors": []}
        listed = (await client.get("/api/drop-rules")).json()
        assert [(r["app_pattern"], r["pattern_template"]) for r in listed] == [
            ("sonarr", TEMPLATE), ("a", None), ("b", None), ("c", None)
        ]
