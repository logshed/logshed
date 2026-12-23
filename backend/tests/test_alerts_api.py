"""
Integration tests for Alerts API: CRUD endpoints, security presets, pattern testing, and alert history.
"""

from datetime import datetime, timedelta, timezone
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
from app.services.alert_evaluator import get_alert_evaluator, init_alert_evaluator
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


class TestAlertsApi:
    """Tests for Alert Rules, Presets, and History API endpoints."""

    @pytest.mark.asyncio
    async def test_crud_alert_rule(self, client: AsyncClient, auth_headers: dict):
        # 1. Initial list should be empty
        list_res = await client.get("/api/alerts/rules", headers=auth_headers)
        assert list_res.status_code == 200
        assert list_res.json() == []

        # 2. Create an alert rule
        create_payload = {
            "name": "Nginx 5xx Error Spike",
            "rule_type": "threshold",
            "channel_id": None,
            "filter_app": "nginx",
            "filter_severity": 3,
            "match_pattern": r"HTTP/\d\.\d\"\s+5\d\d",
            "threshold_count": 10,
            "window_seconds": 60,
            "cooldown_seconds": 300,
            "ai_enrichment": True,
            "is_enabled": True,
        }
        create_res = await client.post("/api/alerts/rules", json=create_payload, headers=auth_headers)
        assert create_res.status_code == 201
        created = create_res.json()
        rule_id = created["id"]
        assert created["name"] == "Nginx 5xx Error Spike"
        assert created["threshold_count"] == 10
        assert created["ai_enrichment"] is True

        # 3. The rule is listed
        list_res = await client.get("/api/alerts/rules", headers=auth_headers)
        assert [r["id"] for r in list_res.json()] == [rule_id]

        # 4. Update rule
        update_payload = {
            "name": "Nginx Critical 5xx Spike",
            "threshold_count": 15,
            "is_enabled": False,
            "reset_cooldown": True,
        }
        update_res = await client.put(f"/api/alerts/rules/{rule_id}", json=update_payload, headers=auth_headers)
        assert update_res.status_code == 200
        updated = update_res.json()
        assert updated["name"] == "Nginx Critical 5xx Spike"
        assert updated["threshold_count"] == 15
        assert updated["is_enabled"] is False

        # 4b. Update rule to unset optional fields (channel_id, filter_app, filter_severity)
        clear_payload = {
            "channel_id": None,
            "filter_app": None,
            "filter_severity": None,
        }
        clear_res = await client.put(f"/api/alerts/rules/{rule_id}", json=clear_payload, headers=auth_headers)
        assert clear_res.status_code == 200
        cleared = clear_res.json()
        assert cleared["channel_id"] is None
        assert cleared["filter_app"] is None
        assert cleared["filter_severity"] is None

        # 5. Delete rule
        del_res = await client.delete(f"/api/alerts/rules/{rule_id}", headers=auth_headers)
        assert del_res.status_code == 200
        assert del_res.json()["status"] == "ok"

        # 6. The deleted rule is gone
        assert (await client.get("/api/alerts/rules", headers=auth_headers)).json() == []
        update_deleted = await client.put(f"/api/alerts/rules/{rule_id}", json={"name": "x"}, headers=auth_headers)
        assert update_deleted.status_code == 404

    @pytest.mark.asyncio
    async def test_unused_routes_are_removed(self, client: AsyncClient, auth_headers: dict):
        """Reading one rule and the old maintenance aliases were never used by the UI and are gone."""
        create_res = await client.post(
            "/api/alerts/rules",
            json={"name": "Probe", "match_pattern": "x", "threshold_count": 1, "window_seconds": 60},
            headers=auth_headers,
        )
        rule_id = create_res.json()["id"]
        # 405 from the routes left on these paths, or 404 from the web interface's fallback once it is built
        res = await client.get(f"/api/alerts/rules/{rule_id}", headers=auth_headers)
        assert res.status_code in (404, 405)
        res = await client.post("/api/alerts/maintenance/sessions/abc/disable", headers=auth_headers)
        assert res.status_code in (404, 405)
        res = await client.put("/api/alerts/maintenance/schedules", json={"schedules": []}, headers=auth_headers)
        assert res.status_code in (404, 405)

    @pytest.mark.asyncio
    async def test_create_rule_invalid_channel_returns_400(self, client: AsyncClient, auth_headers: dict):
        payload = {
            "name": "Invalid Channel Rule",
            "rule_type": "threshold",
            "channel_id": 99999,
            "threshold_count": 1,
            "window_seconds": 60,
            "cooldown_seconds": 60,
        }
        res = await client.post("/api/alerts/rules", json=payload, headers=auth_headers)
        assert res.status_code == 400
        assert "does not exist" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_update_and_preset_install_refuse_an_unknown_channel(self, client: AsyncClient, auth_headers: dict):
        rule = (await client.post("/api/alerts/rules", json={"name": "Channel Check"}, headers=auth_headers)).json()
        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"channel_id": 99999}, headers=auth_headers)
        assert res.status_code == 400
        assert res.json()["detail"] == "Notification channel 99999 does not exist."

        preset_id = (await client.get("/api/alerts/presets", headers=auth_headers)).json()[0]["id"]
        res = await client.post(
            f"/api/alerts/presets/{preset_id}/install", json={"channel_id": 99999}, headers=auth_headers
        )
        assert res.status_code == 400
        assert res.json()["detail"] == "Notification channel 99999 does not exist."
        assert len((await client.get("/api/alerts/rules", headers=auth_headers)).json()) == 1

    @pytest.mark.asyncio
    async def test_test_pattern_endpoint(self, client: AsyncClient, auth_headers: dict):
        # 1. Match with IP extraction
        payload = {
            "rule_type": "threshold",
            "filter_app": "sshd",
            "filter_severity": 6,
            "match_pattern": r"Failed password.*from",
            "sample_message": "Failed password for root from 192.168.1.45 port 22 ssh2",
            "sample_app": "sshd",
            "sample_severity": 5,
        }
        res = await client.post("/api/alerts/test", json=payload, headers=auth_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["matched"] is True
        assert data["extracted_ip"] == "192.168.1.45"
        assert data["error"] is None

        # 2. Non-matching sample
        payload_no_match = {
            "rule_type": "threshold",
            "filter_app": "sshd",
            "match_pattern": "Failed password",
            "sample_message": "Accepted publickey for ubuntu",
            "sample_app": "sshd",
        }
        res_no = await client.post("/api/alerts/test", json=payload_no_match, headers=auth_headers)
        assert res_no.status_code == 200
        assert res_no.json()["matched"] is False

        # 3. Invalid regex syntax returns error message
        payload_bad_regex = {
            "rule_type": "threshold",
            "match_pattern": "[invalid(regex",
            "sample_message": "test line",
        }
        res_bad = await client.post("/api/alerts/test", json=payload_bad_regex, headers=auth_headers)
        assert res_bad.status_code == 200
        assert "Invalid regex syntax" in (res_bad.json()["error"] or "")

    @pytest.mark.asyncio
    async def test_test_pattern_endpoint_hides_unexpected_error_text(
        self, client: AsyncClient, auth_headers: dict, monkeypatch
    ):
        from app.api import alerts as alerts_mod

        def _boom(_message):
            raise RuntimeError("internal-secret-detail")

        monkeypatch.setattr(alerts_mod, "extract_ip_from_message", _boom)
        payload = {"rule_type": "threshold", "match_pattern": "error", "sample_message": "test line"}
        res = await client.post("/api/alerts/test", json=payload, headers=auth_headers)
        assert res.status_code == 200
        body = res.json()
        assert body["matched"] is False
        assert "internal-secret-detail" not in (body["error"] or "")
        assert "See server logs" in body["error"]

    @pytest.mark.asyncio
    async def test_security_presets_endpoints(self, client: AsyncClient, auth_headers: dict):
        # 1. List presets
        res = await client.get("/api/alerts/presets", headers=auth_headers)
        assert res.status_code == 200
        presets = res.json()
        preset_ids = [p["id"] for p in presets]
        assert len(set(preset_ids)) == len(presets)
        assert "ssh_bruteforce" in preset_ids
        assert "proxy_auth_flood" in preset_ids
        assert "sudo_escalation" in preset_ids
        assert "oom_killer" in preset_ids
        assert "log_storm_detection" in preset_ids

        # 2. 1-Click install preset
        install_res = await client.post(
            "/api/alerts/presets/ssh_bruteforce/install",
            json={},
            headers=auth_headers,
        )
        assert install_res.status_code == 201
        installed_rule = install_res.json()
        assert installed_rule["name"] == "SSH Brute-Force Detection"
        assert installed_rule["is_enabled"] is True
        assert installed_rule["ai_enrichment"] is True

        # 3. Installing unknown preset returns 404
        bad_install = await client.post(
            "/api/alerts/presets/unknown_preset/install",
            json={},
            headers=auth_headers,
        )
        assert bad_install.status_code == 404

    @pytest.mark.asyncio
    async def test_alert_history_endpoints(self, client: AsyncClient, auth_headers: dict):
        # Insert sample history into database
        from app.core.config import get_db_path
        db_path = get_db_path()
        conn = get_connection(db_path)
        now_iso = datetime.now(timezone.utc).isoformat()
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO alert_history
            (rule_id, rule_name, channel_id, trigger_count, sample_log, sample_log_id, incident_summary, ai_enrichment, triggered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                None,
                "Test Security Spike",
                None,
                5,
                "Failed password from 10.0.0.1",
                4321,
                "SSH brute-force attack detected.",
                1,
                now_iso,
            ),
        )
        history_id = cur.lastrowid
        conn.commit()
        conn.close()

        # 1. List history
        res = await client.get("/api/alerts/history", headers=auth_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 1
        assert data["items"][0]["id"] == history_id
        assert data["items"][0]["rule_name"] == "Test Security Spike"
        assert data["items"][0]["sample_log_id"] == 4321

        # 2. Read one record by id, as a notification link does
        one = await client.get(f"/api/alerts/history/{history_id}", headers=auth_headers)
        assert one.status_code == 200
        assert one.json() == data["items"][0]

        # 3. Delete single history record
        del_item = await client.delete(f"/api/alerts/history/{history_id}", headers=auth_headers)
        assert del_item.status_code == 200

        # 4. Verify empty, and the deleted record is not found by id
        res_after = await client.get("/api/alerts/history", headers=auth_headers)
        assert res_after.json()["total"] == 0
        gone = await client.get(f"/api/alerts/history/{history_id}", headers=auth_headers)
        assert gone.status_code == 404

        # 5. Clear all history
        clear_res = await client.delete("/api/alerts/history", headers=auth_headers)
        assert clear_res.status_code == 200

    @pytest.mark.asyncio
    async def test_unauthenticated_requests_rejected(self, client: AsyncClient):
        # Unauthenticated request without session cookie
        res = await client.get("/api/alerts/rules")
        assert res.status_code == 401

    @pytest.mark.asyncio
    async def test_update_rule_cooldown_recomputes_suppress_until(self, client: AsyncClient, auth_headers: dict):
        # Create rule with 300s cooldown
        create_res = await client.post(
            "/api/alerts/rules",
            json={"name": "Cooldown Rule", "rule_type": "threshold", "cooldown_seconds": 300},
            headers=auth_headers,
        )
        assert create_res.status_code == 201
        rule_id = create_res.json()["id"]

        # Simulate that it fired 10 seconds ago and was suppressed for 300s
        from app.core.config import get_db_path
        db_path = get_db_path()
        conn = get_connection(db_path)
        past_time = datetime.now(timezone.utc) - timedelta(seconds=10)
        future_suppress = past_time + timedelta(seconds=300)
        cur = conn.cursor()
        cur.execute(
            "UPDATE alert_rules SET last_triggered_at = ?, suppress_until = ? WHERE id = ?",
            (past_time.isoformat(), future_suppress.isoformat(), rule_id),
        )
        conn.commit()
        conn.close()

        # Update cooldown from 300s to 5s
        update_res = await client.put(
            f"/api/alerts/rules/{rule_id}",
            json={"cooldown_seconds": 5},
            headers=auth_headers,
        )
        assert update_res.status_code == 200
        # Since last trigger was 10s ago, 5s cooldown is already over, so suppress_until must be None!
        assert update_res.json()["suppress_until"] is None
        assert update_res.json()["cooldown_seconds"] == 5

        # Verify cooldown_seconds < 5 is rejected by validation (422)
        invalid_res = await client.put(
            f"/api/alerts/rules/{rule_id}",
            json={"cooldown_seconds": 4},
            headers=auth_headers,
        )
        assert invalid_res.status_code == 422

    @pytest.mark.asyncio
    async def test_create_alert_rule_invalid_syntax_rejected(self, client: AsyncClient, auth_headers: dict):
        # Invalid regex syntax
        res = await client.post(
            "/api/alerts/rules",
            json={"name": "Bad Syntax Rule", "rule_type": "pattern", "match_pattern": "[invalid(regex"},
            headers=auth_headers,
        )
        assert res.status_code == 400
        assert "invalid" in res.json().get("detail", "").lower()

    @pytest.mark.asyncio
    async def test_update_alert_rule_invalid_syntax_rejected(self, client: AsyncClient, auth_headers: dict):
        create_res = await client.post(
            "/api/alerts/rules",
            json={"name": "Safe Rule", "rule_type": "pattern", "match_pattern": "Failed login"},
            headers=auth_headers,
        )
        assert create_res.status_code == 201
        rule_id = create_res.json()["id"]

        update_res = await client.put(
            f"/api/alerts/rules/{rule_id}",
            json={"match_pattern": "[invalid(regex", "is_regex": True},
            headers=auth_headers,
        )
        assert update_res.status_code == 400
        assert "invalid" in update_res.json().get("detail", "").lower()

    @pytest.mark.asyncio
    async def test_test_pattern_endpoint_slow_pattern_times_out_within_bound(self, client: AsyncClient, auth_headers: dict):
        payload = {
            "rule_type": "pattern",
            "match_pattern": r"(a|a)+$",
            "sample_message": "a" * 4000 + "!",
        }
        res = await client.post("/api/alerts/test", json=payload, headers=auth_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["matched"] is False
        assert data["error"] is None


class TestAlertRuleCounterReset:
    """Reset counters: every rule's or one rule's trigger count goes to 0, and Last triggered stays."""

    @staticmethod
    async def _rule(client: AsyncClient, headers: dict, name: str, pattern: str) -> int:
        payload = {"name": name, "rule_type": "threshold", "match_pattern": pattern, "threshold_count": 1,
                   "window_seconds": 60, "cooldown_seconds": 300, "is_enabled": True}
        res = await client.post("/api/alerts/rules", json=payload, headers=headers)
        assert res.status_code == 201
        return res.json()["id"]

    @staticmethod
    async def _fire(message: str) -> None:
        evaluator = get_alert_evaluator()
        for rule in evaluator._rules:
            rule.suppress_until_epoch = None
        now = datetime.now(timezone.utc).isoformat()
        await evaluator.evaluate_batch([{"id": 1, "app_name": "app", "source_alias": "nas", "message": message,
                                         "raw": message, "severity": 3, "timestamp": now}])
        await evaluator.stop()

    @staticmethod
    async def _counts(client: AsyncClient, headers: dict) -> dict:
        rules = (await client.get("/api/alerts/rules", headers=headers)).json()
        return {r["id"]: (r["trigger_count"], r["last_triggered_at"] is not None) for r in rules}

    @pytest.mark.asyncio
    async def test_reset_all_and_one(self, client: AsyncClient, auth_headers: dict, monkeypatch):
        from app.services.notifier import NotifierService

        async def mock_send(self, title, body, channel_id=None, **kwargs):
            return True

        monkeypatch.setattr(NotifierService, "send_notification", mock_send)
        disk = await self._rule(client, auth_headers, "Disk", "disk failed")
        fan = await self._rule(client, auth_headers, "Fan", "fan stopped")
        for _ in range(3):
            await self._fire("disk failed")
        await self._fire("fan stopped")
        assert await self._counts(client, auth_headers) == {disk: (3, True), fan: (1, True)}

        res = await client.post(f"/api/alerts/rules/{disk}/reset", headers=auth_headers)
        assert res.status_code == 200
        assert res.json()["trigger_count"] == 0 and res.json()["last_triggered_at"] is not None
        assert await self._counts(client, auth_headers) == {disk: (0, True), fan: (1, True)}
        # A firing after the reset counts from 1, not from the count the evaluator held
        await self._fire("disk failed")
        assert await self._counts(client, auth_headers) == {disk: (1, True), fan: (1, True)}

        res = await client.post("/api/alerts/rules/reset", headers=auth_headers)
        assert res.status_code == 200 and res.json()["detail"] == "Reset the counters of 2 alert rules."
        assert await self._counts(client, auth_headers) == {disk: (0, True), fan: (0, True)}
        await self._fire("fan stopped")
        assert await self._counts(client, auth_headers) == {disk: (0, True), fan: (1, True)}

    @pytest.mark.asyncio
    async def test_reset_needs_a_session_and_a_rule(self, client: AsyncClient, auth_headers: dict):
        assert (await client.post("/api/alerts/rules/reset")).status_code == 401
        assert (await client.post("/api/alerts/rules/1/reset")).status_code == 401
        assert (await client.post("/api/drop-rules/reset")).status_code == 401
        assert (await client.post("/api/alerts/rules/999/reset", headers=auth_headers)).status_code == 404


class TestMaintenanceWindowApi:
    """Tests for GET and POST /api/alerts/maintenance."""

    @pytest.mark.asyncio
    async def test_get_maintenance_initial_inactive(self, client: AsyncClient, auth_headers: dict):
        res = await client.get("/api/alerts/maintenance", headers=auth_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["active"] is False
        assert data["until"] is None

        # Verify dual route
        res2 = await client.get("/api/alerts/maintenance", headers=auth_headers)
        assert res2.status_code == 200
        assert res2.json()["active"] is False

    @pytest.mark.asyncio
    async def test_set_and_clear_maintenance_window(self, client: AsyncClient, auth_headers: dict):
        future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()

        # Set maintenance window
        res = await client.post(
            "/api/alerts/maintenance",
            json={"until": future_iso},
            headers=auth_headers,
        )
        assert res.status_code == 200
        data = res.json()
        assert data["active"] is True
        assert data["until"] is not None

        # Verify GET returns active
        get_res = await client.get("/api/alerts/maintenance", headers=auth_headers)
        assert get_res.status_code == 200
        assert get_res.json()["active"] is True

        # Clear maintenance window
        clear_res = await client.post(
            "/api/alerts/maintenance",
            json={"until": None},
            headers=auth_headers,
        )
        assert clear_res.status_code == 200
        clear_data = clear_res.json()
        assert clear_data["active"] is False
        assert clear_data["until"] is None

        # Verify GET now returns inactive
        get_res2 = await client.get("/api/alerts/maintenance", headers=auth_headers)
        assert get_res2.status_code == 200
        assert get_res2.json()["active"] is False
        assert get_res2.json()["until"] is None

    @pytest.mark.asyncio
    async def test_clear_maintenance_and_session_deactivation(self, client: AsyncClient, auth_headers: dict):
        from app.services.maintenance_service import create_maintenance_session

        # Create active sessions
        def _add_sessions(conn):
            create_maintenance_session(conn, duration_minutes=60, reason="Session 1", initiated_by="test-user")
            create_maintenance_session(conn, duration_minutes=60, reason="Session 2", initiated_by="test-user")

        from app.api.deps import run_db_query
        await run_db_query(_add_sessions)

        # Confirm active
        get_res = await client.get("/api/alerts/maintenance", headers=auth_headers)
        assert get_res.status_code == 200
        sessions = get_res.json()["sessions"]
        assert len(sessions) == 2

        # Terminate single session via DELETE endpoint
        target_id = sessions[0]["session_id"]
        del_res = await client.delete(f"/api/alerts/maintenance/sessions/{target_id}", headers=auth_headers)
        assert del_res.status_code == 200
        remaining_sessions = del_res.json()["sessions"]
        assert len(remaining_sessions) == 1
        assert remaining_sessions[0]["session_id"] != target_id

        # Clear on-demand window should terminate all remaining sessions
        clear_res = await client.post("/api/alerts/maintenance", json={"until": None}, headers=auth_headers)
        assert clear_res.status_code == 200
        assert clear_res.json()["active"] is False
        assert len(clear_res.json()["sessions"]) == 0


    @pytest.mark.asyncio
    async def test_set_maintenance_invalid_format(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/maintenance",
            json={"until": "not-a-datetime"},
            headers=auth_headers,
        )
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_maintenance_schedules_crud_and_evaluation(self, client: AsyncClient, auth_headers: dict):
        schedules_payload = {
            "schedules": [
                {
                    "id": "sched_daily",
                    "name": "Daily Early Updates",
                    "enabled": True,
                    "recurrence": "daily",
                    "start_time": "03:00",
                    "duration_minutes": 60,
                },
                {
                    "id": "sched_weekly",
                    "name": "Sunday Night Scrub",
                    "enabled": False,
                    "recurrence": "weekly",
                    "start_time": "02:00",
                    "duration_minutes": 120,
                    "day_of_week": 0,
                },
                {
                    "id": "sched_monthly",
                    "name": "First of Month Backup",
                    "enabled": True,
                    "recurrence": "monthly",
                    "start_time": "04:00",
                    "duration_minutes": 180,
                    "day_of_month": 1,
                },
            ]
        }

        # Save schedules
        save_res = await client.post(
            "/api/alerts/maintenance/schedules",
            json=schedules_payload,
            headers=auth_headers,
        )
        assert save_res.status_code == 200
        data = save_res.json()
        assert len(data["schedules"]) == 3
        assert data["schedules"][0]["name"] == "Daily Early Updates"
        assert data["schedules"][0]["next_run"] is not None

        # Verify GET returns the saved schedules
        get_res = await client.get("/api/alerts/maintenance", headers=auth_headers)
        assert get_res.status_code == 200
        get_data = get_res.json()
        assert len(get_data["schedules"]) == 3
        assert get_data["server_time"] is not None
        assert get_data["server_timezone"] is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("start_time", ["25:00", "12:99", "2:00", "02:00:00", ""])
    async def test_maintenance_schedule_start_time_must_be_hh_mm(
        self, client: AsyncClient, auth_headers: dict, start_time: str
    ):
        schedule = {"name": "Nightly", "enabled": True, "recurrence": "daily", "start_time": start_time, "duration_minutes": 60}
        res = await client.post("/api/alerts/maintenance/schedules", json={"schedules": [schedule]}, headers=auth_headers)
        assert res.status_code == 422
        assert "start_time" in res.text

        # Nothing was saved, so status still works
        status_res = await client.get("/api/alerts/maintenance", headers=auth_headers)
        assert status_res.status_code == 200
        assert status_res.json()["schedules"] == []

    @pytest.mark.asyncio
    async def test_reorder_alert_rules(self, client: AsyncClient, auth_headers: dict):
        # 1. Create three alert rules
        r1 = (await client.post("/api/alerts/rules", json={"name": "Alert Alpha", "rule_type": "threshold"}, headers=auth_headers)).json()
        r2 = (await client.post("/api/alerts/rules", json={"name": "Alert Beta", "rule_type": "threshold"}, headers=auth_headers)).json()
        r3 = (await client.post("/api/alerts/rules", json={"name": "Alert Gamma", "rule_type": "threshold"}, headers=auth_headers)).json()
        r1_id, r2_id, r3_id = r1["id"], r2["id"], r3["id"]

        cur_rules = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        all_ids = [r["id"] for r in cur_rules]

        # 2. Duplicate rule IDs rejected with 400
        bad_dup = [r1_id, r1_id] + [i for i in all_ids if i not in (r1_id,)]
        res_dup = await client.put("/api/alerts/rules/reorder", json={"rule_ids": bad_dup}, headers=auth_headers)
        assert res_dup.status_code == 400

        # 3. Partial rule IDs rejected with 400
        res_partial = await client.put("/api/alerts/rules/reorder", json={"rule_ids": [r1_id, r2_id]}, headers=auth_headers)
        assert res_partial.status_code == 400

        # 4. Unknown rule ID rejected with 400
        bad_unk = all_ids[:-1] + [999999]
        res_unk = await client.put("/api/alerts/rules/reorder", json={"rule_ids": bad_unk}, headers=auth_headers)
        assert res_unk.status_code == 400

        # 5. Successful reorder: move r3 to front
        other_ids = [i for i in all_ids if i not in (r1_id, r2_id, r3_id)]
        new_order = [r3_id, r1_id, r2_id] + other_ids
        reorder_res = await client.put("/api/alerts/rules/reorder", json={"rule_ids": new_order}, headers=auth_headers)
        assert reorder_res.status_code == 200
        reordered_items = reorder_res.json()
        assert [r["id"] for r in reordered_items] == new_order

        # Verify display_order values are sequential 1, 2, 3...
        for idx, item in enumerate(reordered_items, start=1):
            assert item["display_order"] == idx

        # 6. GET /api/alerts/rules returns the updated order
        get_res = await client.get("/api/alerts/rules", headers=auth_headers)
        assert get_res.status_code == 200
        assert [r["id"] for r in get_res.json()] == new_order

        # 7. In-memory alert evaluator rules are synchronized
        from app.services.alert_evaluator import get_alert_evaluator
        evaluator_rules = get_alert_evaluator()._rules
        eval_ids = [r.id for r in evaluator_rules]
        assert eval_ids.index(r3_id) < eval_ids.index(r1_id) < eval_ids.index(r2_id)




class TestAlertRuleRegressions:
    """Regression tests for alert rule API fixes in 1.3.0."""

    @pytest.mark.asyncio
    async def test_reorder_reloads_rules_off_the_event_loop(self, client: AsyncClient, auth_headers: dict, monkeypatch):
        import threading

        from app.services.alert_evaluator import AlertEvaluator

        created = await client.post(
            "/api/alerts/rules", json={"name": "Reorder Probe", "rule_type": "threshold"}, headers=auth_headers
        )
        assert created.status_code == 201
        all_ids = [r["id"] for r in (await client.get("/api/alerts/rules", headers=auth_headers)).json()]

        loop_thread = threading.get_ident()
        reload_threads: list[int] = []
        original_reload = AlertEvaluator.reload_rules

        def _spy_reload(self, conn=None):
            reload_threads.append(threading.get_ident())
            return original_reload(self, conn)

        monkeypatch.setattr(AlertEvaluator, "reload_rules", _spy_reload)
        res = await client.put("/api/alerts/rules/reorder", json={"rule_ids": all_ids}, headers=auth_headers)
        assert res.status_code == 200
        assert reload_threads, "reorder must reload the alert evaluator"
        assert loop_thread not in reload_threads

    @pytest.mark.asyncio
    async def test_create_rejects_unknown_rule_type(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/rules", json={"name": "Bogus Type", "rule_type": "bogus"}, headers=auth_headers
        )
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_update_rejects_unknown_rule_type(self, client: AsyncClient, auth_headers: dict):
        created = await client.post(
            "/api/alerts/rules", json={"name": "Typed Rule", "rule_type": "pattern", "match_pattern": "x"}, headers=auth_headers
        )
        rule_id = created.json()["id"]
        res = await client.put(f"/api/alerts/rules/{rule_id}", json={"rule_type": "bogus"}, headers=auth_headers)
        assert res.status_code == 422
        res_ok = await client.put(f"/api/alerts/rules/{rule_id}", json={"rule_type": "rate"}, headers=auth_headers)
        assert res_ok.status_code == 200
        assert res_ok.json()["rule_type"] == "rate"

    @pytest.mark.asyncio
    async def test_update_returns_404_when_rule_deleted_mid_request(self, client: AsyncClient, auth_headers: dict, monkeypatch):
        from app.api import alerts as alerts_api

        created = await client.post(
            "/api/alerts/rules", json={"name": "Vanishing Rule", "rule_type": "threshold"}, headers=auth_headers
        )
        rule_id = created.json()["id"]
        real_run_db_query = alerts_api.run_db_query

        async def _delete_before_update(fn, *args, **kwargs):
            if getattr(fn, "__name__", "") == "_update":
                def _delete_then_update(conn):
                    conn.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,))
                    return fn(conn)
                return await real_run_db_query(_delete_then_update, *args, **kwargs)
            return await real_run_db_query(fn, *args, **kwargs)

        monkeypatch.setattr(alerts_api, "run_db_query", _delete_before_update)
        res = await client.put(f"/api/alerts/rules/{rule_id}", json={"name": "Renamed"}, headers=auth_headers)
        assert res.status_code == 404

    @pytest.mark.asyncio
    async def test_dry_run_regex_is_case_insensitive(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/test",
            json={"rule_type": "pattern", "match_pattern": r"failed (password|publickey)", "sample_message": "FAILED PASSWORD for root"},
            headers=auth_headers,
        )
        assert res.status_code == 200
        assert res.json()["matched"] is True
        assert res.json()["error"] is None


class TestAlertRunTestBackslashCodes:
    """Run Test treats backslash codes the same way as the live rule."""

    @pytest.mark.asyncio
    async def test_word_boundary_code_matches_in_run_test(self, client: AsyncClient, auth_headers: dict):
        hit = await client.post(
            "/api/alerts/test",
            json={"rule_type": "pattern", "match_pattern": r"\bKilled", "sample_message": "process Killed"},
            headers=auth_headers,
        )
        assert hit.status_code == 200
        assert hit.json()["matched"] is True
        assert hit.json()["error"] is None

        miss = await client.post(
            "/api/alerts/test",
            json={"rule_type": "pattern", "match_pattern": r"\bKilled", "sample_message": "unKilled"},
            headers=auth_headers,
        )
        assert miss.json()["matched"] is False

    @pytest.mark.asyncio
    async def test_invalid_backslash_pattern_as_regex_reports_error_without_rule_warning(
        self, client: AsyncClient, auth_headers: dict, caplog
    ):
        import logging

        caplog.set_level(logging.WARNING, logger="app.services.alert_evaluator")
        res = await client.post(
            "/api/alerts/test",
            json={"rule_type": "pattern", "match_pattern": r"C:\Temp", "is_regex": True, "sample_message": r"C:\Temp"},
            headers=auth_headers,
        )
        assert res.status_code == 200
        # Saving this pattern as a regex is refused, so Run Test reports the syntax error too
        assert res.json()["matched"] is False
        assert "invalid regex syntax" in res.json()["error"].lower()
        assert not [r for r in caplog.records if "failed regex validation" in r.getMessage()]

    @pytest.mark.asyncio
    async def test_backslash_pattern_without_the_choice_is_plain_text(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/test",
            json={"rule_type": "pattern", "match_pattern": r"C:\Temp", "sample_message": r"copied C:\Temp\a"},
            headers=auth_headers,
        )
        assert res.json() == {"matched": True, "extracted_ip": None, "error": None}


class TestAlertRuleHostFilterApi:
    """Alert rules limited to hosts: stored, returned, exported, imported and tried in the test endpoint."""

    @pytest.mark.asyncio
    async def test_create_update_and_clear_host_filter(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/rules",
            json={"name": "NAS disks", "match_pattern": "disk", "filter_host": " nas ,, NAS, 10.0.0.* "},
            headers=auth_headers,
        )
        assert res.status_code == 201, res.text
        rule = res.json()
        assert rule["filter_host"] == "nas, 10.0.0.*"

        listed = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        assert [r["filter_host"] for r in listed] == ["nas, 10.0.0.*"]

        # An update that leaves the field out keeps it
        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"name": "NAS disk"}, headers=auth_headers)
        assert res.json()["filter_host"] == "nas, 10.0.0.*"

        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"filter_host": "router"}, headers=auth_headers)
        assert res.json()["filter_host"] == "router"

        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"filter_host": ""}, headers=auth_headers)
        assert res.json()["filter_host"] is None

    @pytest.mark.asyncio
    async def test_host_filter_longer_than_255_is_refused(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/rules",
            json={"name": "long", "match_pattern": "x", "filter_host": "h" * 256},
            headers=auth_headers,
        )
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_export_and_import_keep_the_host_filter(self, client: AsyncClient, auth_headers: dict):
        await client.post(
            "/api/alerts/rules",
            json={"name": "NAS disks", "match_pattern": "disk", "filter_host": "nas"},
            headers=auth_headers,
        )
        bundle = (await client.get("/api/alerts/rules/export", headers=auth_headers)).json()
        assert bundle["alert_rules"][0]["filter_host"] == "nas"

        bundle["alert_rules"][0]["name"] = "NAS disks copy"
        res = await client.post("/api/alerts/rules/import", json=bundle, headers=auth_headers)
        assert res.json()["imported"] == 1
        listed = {r["name"]: r for r in (await client.get("/api/alerts/rules", headers=auth_headers)).json()}
        assert listed["NAS disks copy"]["filter_host"] == "nas"

    @pytest.mark.asyncio
    async def test_import_of_a_1_3_file_gives_no_host_filter(self, client: AsyncClient, auth_headers: dict):
        old_file = {
            "version": "1",
            "exported_at": "2026-10-01T00:00:00+00:00",
            "alert_rules": [{"name": "Old rule", "rule_type": "threshold", "filter_app": "sshd", "match_pattern": "fail"}],
        }
        res = await client.post("/api/alerts/rules/import", json=old_file, headers=auth_headers)
        assert res.json()["imported"] == 1
        listed = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        assert listed[0]["filter_host"] is None

    @pytest.mark.asyncio
    async def test_import_refuses_a_host_filter_longer_than_255(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/rules/import",
            json={"name": "long", "match_pattern": "x", "filter_host": "h" * 256},
            headers=auth_headers,
        )
        body = res.json()
        assert body["imported"] == 0
        assert "filter_host" in body["errors"][0]

    @pytest.mark.asyncio
    async def test_test_endpoint_uses_the_sample_host(self, client: AsyncClient, auth_headers: dict):
        payload = {"filter_host": "nas, 10.0.0.*", "match_pattern": "disk", "sample_message": "disk failing"}
        for sample_host, expected in (("NAS", True), ("10.0.0.4", True), ("router", False), (None, False)):
            res = await client.post("/api/alerts/test", json={**payload, "sample_host": sample_host}, headers=auth_headers)
            assert res.json()["matched"] is expected, sample_host

    @pytest.mark.asyncio
    async def test_saved_host_filter_reaches_the_evaluator(self, client: AsyncClient, auth_headers: dict):
        from app.services.alert_evaluator import get_alert_evaluator

        await client.post(
            "/api/alerts/rules",
            json={"name": "NAS disks", "match_pattern": "disk", "filter_host": "nas"},
            headers=auth_headers,
        )
        (rule,) = get_alert_evaluator()._rules
        assert rule.matches({"source_alias": "nas", "message": "disk"})
        assert not rule.matches({"source_alias": "router", "message": "disk"})


class TestAlertRuleRegexChoiceApi:
    """Alert rules store whether their pattern is a regular expression; plain text is never checked as one."""

    @pytest.mark.asyncio
    async def test_plain_text_rule_saves_a_windows_path(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/rules",
            json={"name": "Temp", "match_pattern": r"C:\Temp", "is_regex": False},
            headers=auth_headers,
        )
        assert res.status_code == 201, res.text
        assert res.json()["is_regex"] is False
        listed = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        assert listed[0]["is_regex"] is False

    @pytest.mark.asyncio
    async def test_regex_rule_with_invalid_syntax_is_refused(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/rules",
            json={"name": "Temp", "match_pattern": r"C:\Temp", "is_regex": True},
            headers=auth_headers,
        )
        assert res.status_code == 400
        assert "invalid regex syntax" in res.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_unsafe_pattern_is_fine_as_plain_text(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/rules",
            json={"name": "Odd", "match_pattern": "(a|a)+$", "is_regex": False},
            headers=auth_headers,
        )
        assert res.status_code == 201

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "pattern, expected",
        [("Failed login", False), ("failed (password|key)", True), (r"error \d+", True), (r"C:\Temp", False)],
    )
    async def test_left_out_the_choice_follows_the_pattern(
        self, client: AsyncClient, auth_headers: dict, pattern: str, expected: bool
    ):
        res = await client.post("/api/alerts/rules", json={"name": "Guess", "match_pattern": pattern}, headers=auth_headers)
        assert res.status_code == 201, res.text
        assert res.json()["is_regex"] is expected

    @pytest.mark.asyncio
    async def test_switching_to_regex_checks_the_stored_pattern(self, client: AsyncClient, auth_headers: dict):
        created = (
            await client.post(
                "/api/alerts/rules", json={"name": "T", "match_pattern": r"C:\Temp", "is_regex": False}, headers=auth_headers
            )
        ).json()
        res = await client.put(f"/api/alerts/rules/{created['id']}", json={"is_regex": True}, headers=auth_headers)
        assert res.status_code == 400
        res = await client.put(f"/api/alerts/rules/{created['id']}", json={"name": "T2"}, headers=auth_headers)
        assert res.json()["is_regex"] is False
        res = await client.put(
            f"/api/alerts/rules/{created['id']}", json={"match_pattern": r"C:\\Temp", "is_regex": True}, headers=auth_headers
        )
        assert res.status_code == 200
        assert res.json()["is_regex"] is True

    @pytest.mark.asyncio
    async def test_export_and_import_keep_the_choice(self, client: AsyncClient, auth_headers: dict):
        await client.post(
            "/api/alerts/rules", json={"name": "Text", "match_pattern": "a.b", "is_regex": False}, headers=auth_headers
        )
        await client.post(
            "/api/alerts/rules", json={"name": "Regex", "match_pattern": "a.b", "is_regex": True}, headers=auth_headers
        )
        bundle = (await client.get("/api/alerts/rules/export", headers=auth_headers)).json()
        assert {r["name"]: r["is_regex"] for r in bundle["alert_rules"]} == {"Text": False, "Regex": True}

        for rule in bundle["alert_rules"]:
            rule["name"] += " copy"
        res = await client.post("/api/alerts/rules/import", json=bundle, headers=auth_headers)
        assert res.json()["imported"] == 2
        listed = {r["name"]: r["is_regex"] for r in (await client.get("/api/alerts/rules", headers=auth_headers)).json()}
        assert listed["Text copy"] is False and listed["Regex copy"] is True

    @pytest.mark.asyncio
    async def test_import_of_a_1_3_file_reads_patterns_as_1_3_did(self, client: AsyncClient, auth_headers: dict):
        old_file = {
            "alert_rules": [
                {"name": "Words", "match_pattern": "out of memory"},
                {"name": "Alternation", "match_pattern": "fail(ed|ure)"},
            ]
        }
        res = await client.post("/api/alerts/rules/import", json=old_file, headers=auth_headers)
        assert res.json()["imported"] == 2
        listed = {r["name"]: r["is_regex"] for r in (await client.get("/api/alerts/rules", headers=auth_headers)).json()}
        assert listed == {"Words": False, "Alternation": True}

    @pytest.mark.asyncio
    async def test_import_skips_the_regex_check_for_plain_text(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/alerts/rules/import",
            json={"name": "Plain", "match_pattern": "(a|a)+$", "is_regex": False},
            headers=auth_headers,
        )
        assert res.json()["imported"] == 1

    @pytest.mark.asyncio
    async def test_test_endpoint_follows_the_choice(self, client: AsyncClient, auth_headers: dict):
        base = {"rule_type": "pattern", "match_pattern": "a.b", "sample_message": "axb"}
        text = await client.post("/api/alerts/test", json={**base, "is_regex": False}, headers=auth_headers)
        regex_res = await client.post("/api/alerts/test", json={**base, "is_regex": True}, headers=auth_headers)
        assert text.json()["matched"] is False
        assert regex_res.json()["matched"] is True

    @pytest.mark.asyncio
    async def test_presets_say_whether_their_pattern_is_a_regex(self, client: AsyncClient, auth_headers: dict):
        presets = (await client.get("/api/alerts/presets", headers=auth_headers)).json()
        by_id = {p["id"]: p for p in presets}
        assert by_id["ssh_bruteforce"]["is_regex"] is True
        res = await client.post("/api/alerts/presets/ssh_bruteforce/install", headers=auth_headers)
        assert res.status_code == 201
        assert res.json()["is_regex"] is True


class TestQuietSourceRulesApi:
    """Quiet-source (silence) rules: their limits, the fields they keep, import, and the sources preview."""

    @staticmethod
    def _rows(sql: str, *params) -> list:
        import os
        conn = get_connection(Path(os.environ["DB_PATH"]))
        try:
            rows = conn.execute(sql, params).fetchall()
            conn.commit()
            return [tuple(r) for r in rows]
        finally:
            conn.close()

    @pytest.mark.asyncio
    async def test_a_silence_rule_keeps_no_pattern_severity_count_or_ai(self, client: AsyncClient, auth_headers: dict):
        res = await client.post("/api/alerts/rules", json={
            "name": "NAS quiet", "rule_type": "silence", "filter_host": "nas", "filter_app": " plex , sonarr ",
            "match_pattern": "x", "filter_severity": 3, "threshold_count": 9, "ai_enrichment": True,
            "window_seconds": 1800,
        }, headers=auth_headers)
        assert res.status_code == 201, res.text
        rule = res.json()
        assert (rule["match_pattern"], rule["filter_severity"], rule["threshold_count"], rule["ai_enrichment"]) == (None, None, 1, False)
        assert rule["filter_app"] == "plex, sonarr" and rule["notify_recovery"] is True
        assert [r.name for r in get_alert_evaluator().silence_rules()] == ["NAS quiet"]
        assert all(r.rule_type != "silence" for r in get_alert_evaluator()._rules)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload,word", [
        ({"rule_type": "silence", "window_seconds": 299}, "5 minutes"),
        ({"rule_type": "silence", "window_seconds": 7 * 86400 + 1}, "less than or equal"),
        ({"rule_type": "silence", "window_seconds": 1800, "filter_app": "plex*"}, "exactly"),
        ({"rule_type": "threshold", "window_seconds": 86401}, "one day"),
    ])
    async def test_limits_per_rule_type(self, client: AsyncClient, auth_headers: dict, payload, word):
        res = await client.post("/api/alerts/rules", json={"name": "R", **payload}, headers=auth_headers)
        assert res.status_code == 422 and word in res.text

    @pytest.mark.asyncio
    async def test_an_update_is_checked_against_the_rule_type(self, client: AsyncClient, auth_headers: dict):
        rule = (await client.post("/api/alerts/rules", json={"name": "R", "window_seconds": 60}, headers=auth_headers)).json()
        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"rule_type": "silence"}, headers=auth_headers)
        assert res.status_code == 422 and "5 minutes" in res.text
        res = await client.put(
            f"/api/alerts/rules/{rule['id']}", json={"rule_type": "silence", "window_seconds": 600}, headers=auth_headers
        )
        assert res.status_code == 200 and res.json()["rule_type"] == "silence"

    @pytest.mark.asyncio
    async def test_editing_or_enabling_starts_the_watch_afresh(self, client: AsyncClient, auth_headers: dict):
        rule = (await client.post("/api/alerts/rules", json={
            "name": "Quiet", "rule_type": "silence", "window_seconds": 600,
        }, headers=auth_headers)).json()
        insert = "INSERT INTO alert_silence_state (rule_id, source_key, fingerprint, state, since_us) VALUES (?, 'alias:nas', 'f', 'quiet', 1)"
        self._rows(insert, rule["id"])
        await client.put(f"/api/alerts/rules/{rule['id']}", json={"display_order": 3, "notify_recovery": True}, headers=auth_headers)
        assert self._rows("SELECT count(*) FROM alert_silence_state") == [(1,)]
        await client.put(f"/api/alerts/rules/{rule['id']}", json={"window_seconds": 900}, headers=auth_headers)
        assert self._rows("SELECT count(*) FROM alert_silence_state") == [(0,)]
        self._rows(insert, rule["id"])
        await client.put(f"/api/alerts/rules/{rule['id']}", json={"notify": False}, headers=auth_headers)
        assert self._rows("SELECT count(*) FROM alert_silence_state") == [(0,)]
        self._rows(insert, rule["id"])
        await client.put(f"/api/alerts/rules/{rule['id']}", json={"is_enabled": False}, headers=auth_headers)
        assert self._rows("SELECT count(*) FROM alert_silence_state") == [(0,)]
        self._rows(insert, rule["id"])
        await client.delete(f"/api/alerts/rules/{rule['id']}", headers=auth_headers)
        assert self._rows("SELECT count(*) FROM alert_silence_state") == [(0,)]

    @pytest.mark.asyncio
    async def test_a_reset_new_cooldown_or_new_grouping_deletes_stored_bucket_cooldowns(
        self, client: AsyncClient, auth_headers: dict
    ):
        rule = (await client.post("/api/alerts/rules", json={
            "name": "Per host", "match_pattern": "fail", "group_by": "host", "cooldown_seconds": 600,
        }, headers=auth_headers)).json()
        insert = "INSERT INTO alert_group_cooldown (rule_id, bucket_key, until_us) VALUES (?, 'host:nas', 99999999999999999)"
        count = "SELECT count(*) FROM alert_group_cooldown"
        self._rows(insert, rule["id"])
        await client.put(f"/api/alerts/rules/{rule['id']}", json={"name": "Renamed"}, headers=auth_headers)
        assert self._rows(count) == [(1,)]
        await client.put(f"/api/alerts/rules/{rule['id']}", json={"reset_cooldown": True}, headers=auth_headers)
        assert self._rows(count) == [(0,)]
        self._rows(insert, rule["id"])
        await client.put(f"/api/alerts/rules/{rule['id']}", json={"cooldown_seconds": 900}, headers=auth_headers)
        assert self._rows(count) == [(0,)]
        self._rows(insert, rule["id"])
        await client.put(f"/api/alerts/rules/{rule['id']}", json={"group_by": "app"}, headers=auth_headers)
        assert self._rows(count) == [(0,)]
        self._rows(insert, rule["id"])
        await client.delete(f"/api/alerts/rules/{rule['id']}", headers=auth_headers)
        assert self._rows(count) == [(0,)]

    @pytest.mark.asyncio
    async def test_export_and_import_keep_a_silence_rule(self, client: AsyncClient, auth_headers: dict):
        await client.post("/api/alerts/rules", json={
            "name": "Quiet", "rule_type": "silence", "window_seconds": 3600, "notify_recovery": False,
        }, headers=auth_headers)
        bundle = (await client.get("/api/alerts/rules/export", headers=auth_headers)).json()
        item = bundle["alert_rules"][0]
        assert (item["rule_type"], item["window_seconds"], item["notify_recovery"]) == ("silence", 3600, False)
        item["name"] = "Quiet copy"
        res = await client.post("/api/alerts/rules/import", json=bundle, headers=auth_headers)
        assert res.json()["imported"] == 1
        listed = {r["name"]: r for r in (await client.get("/api/alerts/rules", headers=auth_headers)).json()}
        assert (listed["Quiet copy"]["rule_type"], listed["Quiet copy"]["notify_recovery"]) == ("silence", False)

    @pytest.mark.asyncio
    async def test_import_refuses_an_unknown_rule_type_instead_of_making_it_a_threshold_rule(
        self, client: AsyncClient, auth_headers: dict
    ):
        bundle = {"version": "1", "exported_at": "2026-12-02T00:00:00+00:00", "alert_rules": [
            {"name": "From the future", "rule_type": "heartbeat", "window_seconds": 600},
            {"name": "Too short", "rule_type": "silence", "window_seconds": 60},
            {"name": "Fine", "rule_type": "threshold", "window_seconds": 999999},
        ]}
        res = (await client.post("/api/alerts/rules/import", json=bundle, headers=auth_headers)).json()
        assert res["imported"] == 1
        assert any("unknown rule type 'heartbeat'" in e for e in res["errors"])
        assert any("Too short" in e and "5 minutes" in e for e in res["errors"])
        listed = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        assert [(r["name"], r["window_seconds"]) for r in listed] == [("Fine", 86400)]

    @pytest.mark.asyncio
    async def test_the_preset_installs_a_30_minute_silence_rule(self, client: AsyncClient, auth_headers: dict):
        res = await client.post("/api/alerts/presets/quiet_source/install", headers=auth_headers)
        assert res.status_code == 201, res.text
        rule = res.json()
        assert (rule["rule_type"], rule["window_seconds"], rule["ai_enrichment"], rule["notify_recovery"]) == ("silence", 1800, False, True)

    @pytest.mark.asyncio
    async def test_grouped_threshold_crud_and_export_import(self, client: AsyncClient, auth_headers: dict):
        # Create a per-host threshold rule
        res = await client.post("/api/alerts/rules", json={
            "name": "SSH Brute Force", "rule_type": "threshold", "group_by": "host",
            "threshold_count": 5, "window_seconds": 300,
        }, headers=auth_headers)
        assert res.status_code == 201, res.text
        rule = res.json()
        assert rule["group_by"] == "host"

        # Update to host_app, then switch to pattern (group_by clears)
        upd = await client.put(f"/api/alerts/rules/{rule['id']}", json={"group_by": "host_app"}, headers=auth_headers)
        assert upd.status_code == 200 and upd.json()["group_by"] == "host_app"

        # Export preserves group_by and import restores it
        bundle = (await client.get("/api/alerts/rules/export", headers=auth_headers)).json()
        assert bundle["alert_rules"][0]["group_by"] == "host_app"
        bundle["alert_rules"][0]["name"] = "SSH Copy"
        imp = (await client.post("/api/alerts/rules/import", json=bundle, headers=auth_headers)).json()
        assert imp["imported"] == 1
        listed = {r["name"]: r for r in (await client.get("/api/alerts/rules", headers=auth_headers)).json()}
        assert listed["SSH Copy"]["group_by"] == "host_app"

        # Switching rule_type away from threshold clears group_by
        upd2 = await client.put(f"/api/alerts/rules/{rule['id']}", json={"rule_type": "pattern"}, headers=auth_headers)
        assert upd2.status_code == 200 and upd2.json()["group_by"] is None

    @pytest.mark.asyncio
    async def test_preview_lists_the_sources_with_their_last_log(self, client: AsyncClient, auth_headers: dict):
        from app.services.source_activity import get_source_activity

        self._rows("INSERT INTO host_aliases (ip, alias, created_at) VALUES ('192.168.1.20', 'nas', '2026-01-01')")
        self._rows("INSERT INTO host_aliases (ip, alias, created_at) VALUES ('192.168.1.1', 'router', '2026-01-01')")
        get_source_activity().note([{"source_ip": "192.168.1.20", "source_kind": 1}])
        res = await client.post("/api/alerts/silence/sources", json={"window_seconds": 1800}, headers=auth_headers)
        assert res.status_code == 200, res.text
        sources = {s["name"]: s for s in res.json()["sources"] if s["kind"] == "alias"}
        assert sources["nas"]["quiet"] is False and sources["nas"]["last_seen"]
        assert sources["router"]["quiet"] is True and sources["router"]["last_seen"] is None
        res = await client.post("/api/alerts/silence/sources", json={"window_seconds": 60}, headers=auth_headers)
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_history_items_carry_the_event(self, client: AsyncClient, auth_headers: dict):
        self._rows(
            "INSERT INTO alert_history (rule_name, trigger_count, incident_summary, triggered_at, event) "
            "VALUES ('Quiet', 2, 'No logs', '2026-12-02T10:00:00+00:00', 'silence')"
        )
        items = (await client.get("/api/alerts/history", headers=auth_headers)).json()["items"]
        assert [(i["event"], i["sample_log"]) for i in items] == [("silence", None)]

    @pytest.mark.asyncio
    async def test_a_rule_stored_with_a_longer_window_can_still_be_toggled(self, client: AsyncClient, auth_headers: dict):
        rule = (await client.post("/api/alerts/rules", json={"name": "Old", "window_seconds": 60}, headers=auth_headers)).json()
        self._rows("UPDATE alert_rules SET window_seconds = 172800 WHERE id = ?", rule["id"])
        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"is_enabled": False, "name": "Old 2"}, headers=auth_headers)
        assert res.status_code == 200, res.text
        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"window_seconds": 172801}, headers=auth_headers)
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_custom_quiet_source_presets_are_checked(self, client: AsyncClient, auth_headers: dict, tmp_path: Path):
        import json

        folder = tmp_path / "presets" / "alerts"
        folder.mkdir(parents=True, exist_ok=True)
        base = {"category": "Mine", "description": "d", "rule_type": "silence", "threshold_count": 1,
                "cooldown_seconds": 300, "ai_enrichment": False}
        (folder / "a.json").write_text(json.dumps({**base, "id": "q_text", "name": "Text window", "window_seconds": "900"}))
        (folder / "b.json").write_text(json.dumps({**base, "id": "q_bad", "name": "Bad window", "window_seconds": "soon"}))
        (folder / "c.json").write_text(json.dumps({**base, "id": "q_short", "name": "Short", "window_seconds": 60}))
        res = await client.post("/api/alerts/presets/q_text/install", headers=auth_headers)
        assert res.status_code == 201 and res.json()["window_seconds"] == 900
        # A window that is not a number leaves the preset out of the list; one below the limit is refused
        for preset_id, code in (("q_bad", 404), ("q_short", 422)):
            res = await client.post(f"/api/alerts/presets/{preset_id}/install", headers=auth_headers)
            assert res.status_code == code, (preset_id, res.text)


class TestHistoryOnlyRulesApi:
    """A rule with notify off records to History only: it keeps no channel, and its choice travels with exports."""

    @staticmethod
    def _add_channel() -> int:
        import os
        conn = get_connection(Path(os.environ["DB_PATH"]))
        try:
            cur = conn.execute(
                "INSERT INTO notification_channels (name, url, is_enabled, created_at, updated_at) "
                "VALUES ('Ops', 'x', 1, '2026-01-01', '2026-01-01')"
            )
            conn.commit()
            return cur.lastrowid
        finally:
            conn.close()

    @pytest.mark.asyncio
    async def test_notify_off_stores_no_channel_and_back_on_targets_every_channel(
        self, client: AsyncClient, auth_headers: dict
    ):
        channel_id = self._add_channel()
        res = await client.post("/api/alerts/rules", json={
            "name": "Quiet log", "rule_type": "pattern", "match_pattern": "fan", "channel_id": channel_id, "notify": False,
        }, headers=auth_headers)
        assert res.status_code == 201, res.text
        rule = res.json()
        assert (rule["notify"], rule["channel_id"]) == (False, None)

        # A channel sent while notify stays off is ignored, so an unknown one is not refused either
        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"channel_id": 99999}, headers=auth_headers)
        assert res.status_code == 200, res.text
        assert (res.json()["notify"], res.json()["channel_id"]) == (False, None)

        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"notify": True}, headers=auth_headers)
        assert (res.json()["notify"], res.json()["channel_id"]) == (True, None)
        res = await client.put(
            f"/api/alerts/rules/{rule['id']}", json={"channel_id": channel_id}, headers=auth_headers
        )
        assert (res.json()["notify"], res.json()["channel_id"]) == (True, channel_id)
        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"notify": False}, headers=auth_headers)
        assert (res.json()["notify"], res.json()["channel_id"]) == (False, None)
        listed = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        assert [(r["name"], r["notify"], r["channel_id"]) for r in listed] == [("Quiet log", False, None)]

    @pytest.mark.asyncio
    async def test_a_rule_left_without_notify_notifies(self, client: AsyncClient, auth_headers: dict):
        res = await client.post("/api/alerts/rules", json={"name": "Fan", "rule_type": "pattern", "match_pattern": "fan"}, headers=auth_headers)
        assert res.json()["notify"] is True

    @pytest.mark.asyncio
    async def test_a_preset_installs_history_only(self, client: AsyncClient, auth_headers: dict):
        channel_id = self._add_channel()
        res = await client.post(
            "/api/alerts/presets/quiet_source/install", json={"channel_id": channel_id, "notify": False}, headers=auth_headers
        )
        assert res.status_code == 201, res.text
        assert (res.json()["notify"], res.json()["channel_id"]) == (False, None)
        listed = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        assert [(r["notify"], r["channel_id"]) for r in listed] == [(False, None)]

    @pytest.mark.asyncio
    async def test_export_keeps_notify_and_an_old_export_imports_notifying(self, client: AsyncClient, auth_headers: dict):
        await client.post("/api/alerts/rules", json={
            "name": "Quiet log", "rule_type": "pattern", "match_pattern": "fan", "notify": False,
        }, headers=auth_headers)
        bundle = (await client.get("/api/alerts/rules/export", headers=auth_headers)).json()
        [item] = bundle["alert_rules"]
        assert item["notify"] is False
        old_item = {k: v for k, v in item.items() if k != "notify"}
        bundle["alert_rules"] = [{**item, "name": "Copy"}, {**old_item, "name": "From 1.4"}]
        res = await client.post("/api/alerts/rules/import", json=bundle, headers=auth_headers)
        assert res.json()["imported"] == 2
        listed = {r["name"]: r["notify"] for r in (await client.get("/api/alerts/rules", headers=auth_headers)).json()}
        assert listed == {"Quiet log": False, "Copy": False, "From 1.4": True}


class TestNewPatternRulesApi:
    """New-pattern rules: the fields they keep, the evaluator's list, import, and no AI retry from History."""

    @pytest.mark.asyncio
    async def test_a_new_pattern_rule_keeps_no_text_or_count_and_takes_errors_by_default(
        self, client: AsyncClient, auth_headers: dict
    ):
        res = await client.post("/api/alerts/rules", json={
            "name": "New errors", "rule_type": "new_pattern", "filter_host": "nas", "match_pattern": "x",
            "threshold_count": 9, "ai_enrichment": True,
        }, headers=auth_headers)
        assert res.status_code == 201, res.text
        rule = res.json()
        assert (rule["match_pattern"], rule["filter_severity"], rule["threshold_count"], rule["ai_enrichment"]) == (None, 3, 1, True)
        assert [r.name for r in get_alert_evaluator().new_pattern_rules()] == ["New errors"]
        assert all(r.rule_type != "new_pattern" for r in get_alert_evaluator()._rules)
        res = await client.put(f"/api/alerts/rules/{rule['id']}", json={"filter_severity": 4}, headers=auth_headers)
        assert res.json()["filter_severity"] == 4

    @pytest.mark.asyncio
    async def test_import_takes_a_new_pattern_rule(self, client: AsyncClient, auth_headers: dict):
        res = await client.post("/api/alerts/rules/import", json={"alert_rules": [
            {"name": "Imported new", "rule_type": "new_pattern", "match_pattern": "x", "threshold_count": 5},
        ]}, headers=auth_headers)
        assert res.status_code == 200, res.text
        rules = (await client.get("/api/alerts/rules", headers=auth_headers)).json()
        imported = next(r for r in rules if r["name"] == "Imported new")
        assert (imported["rule_type"], imported["match_pattern"], imported["filter_severity"]) == ("new_pattern", None, 3)
