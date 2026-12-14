"""
Tests for retrying a failed AI analysis on an alert history entry (POST /api/alerts/history/{id}/retry-ai).
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.migrations import run_migrations
from app.core.rate_limiter import ai_rate_limiter, login_rate_limiter
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    encrypt_value,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.main import create_app
from app.services import day_store, log_store
from app.services.ai_engine import AiAnalysisResult, AiServiceUnavailableError
from app.services.system_settings import put_setting
from tests.db_helpers import open_db


@pytest.fixture(autouse=True)
def retry_env(tmp_path: Path, monkeypatch):
    ai_rate_limiter.reset()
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

    run_migrations(db_file)
    get_or_create_master_key(key_file)

    with open_db(db_file) as conn:
        put_setting(conn, "ai_enabled", "true")
        put_setting(conn, "ai_provider", "openai")
        put_setting(conn, "ai_model", "gpt-4o-mini")
        put_setting(conn, "ai_api_key", encrypt_value("test-key-" + "value"), encrypted=True)
        conn.commit()

    yield db_file

    day_store.forget_connections()
    day_store.forget_id_blocks()
    ai_rate_limiter.reset()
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


def _insert_rule(
    db_file: Path,
    *,
    name: str = "DB Errors",
    rule_type: str = "threshold",
    filter_app: str | None = "postgres",
    filter_host: str | None = None,
    filter_severity: int | None = 3,
    match_pattern: str | None = "connection refused",
    window_seconds: int = 300,
    is_enabled: int = 1,
    group_by: str | None = None,
) -> int:
    with open_db(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO alert_rules
            (name, rule_type, filter_app, filter_host, filter_severity, match_pattern,
             is_regex, threshold_count, window_seconds, cooldown_seconds, ai_enrichment,
             is_enabled, group_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, 2, ?, 300, 1, ?, ?, '2026-12-03T00:00:00+00:00')
            """,
            (name, rule_type, filter_app, filter_host, filter_severity, match_pattern, window_seconds, is_enabled, group_by),
        )
        conn.commit()
        return int(cur.lastrowid)


def _insert_history(
    db_file: Path,
    *,
    rule_id: int | None,
    rule_name: str = "DB Errors",
    trigger_count: int = 2,
    sample_log: str | None = "ERROR connection refused",
    incident_summary: str | None = "AI analysis failed: 503 provider overloaded",
    ai_enrichment: int = 1,
    ai_model: str | None = None,
    ai_audit_id: int | None = None,
    triggered_at: str,
    trigger_host: str | None = None,
    trigger_app: str | None = None,
    event: str | None = None,
    trigger_bucket: str | None = None,
    trigger_source_ip: str | None = None,
) -> int:
    with open_db(db_file) as conn:
        cur = conn.execute(
            """
            INSERT INTO alert_history
            (rule_id, rule_name, trigger_count, sample_log, incident_summary, ai_enrichment,
             ai_model, ai_audit_id, triggered_at, trigger_host, trigger_app, event, trigger_bucket, trigger_source_ip)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rule_id,
                rule_name,
                trigger_count,
                sample_log,
                incident_summary,
                ai_enrichment,
                ai_model,
                ai_audit_id,
                triggered_at,
                trigger_host,
                trigger_app,
                event,
                trigger_bucket,
                trigger_source_ip,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)


def _insert_logs(db_file: Path, rows: list[dict]) -> None:
    with open_db(db_file) as conn:
        log_store.insert_rows(conn, rows)
        conn.commit()


def _make_log(
    ts: datetime,
    message: str,
    *,
    app_name: str = "postgres",
    source_alias: str = "nas",
    severity: int = 3,
    source_ip: str = "10.0.0.5",
) -> dict:
    iso = ts.isoformat()
    return {
        "timestamp": iso,
        "received_at": iso,
        "source_ip": source_ip,
        "source_alias": source_alias,
        "app_name": app_name,
        "facility": 1,
        "severity": severity,
        "message": message,
        "raw": message,
    }


def _mock_ai_result(prompt_sent: str = "", model_used: str = "gpt-4o-mini") -> AiAnalysisResult:
    return AiAnalysisResult(
        summary="Database refused connections twice.",
        root_cause="PostgreSQL was restarting during backup.",
        remediation="Check the container logs and restart policy.",
        raw_response="## Summary\nDatabase refused connections twice.",
        prompt_sent=prompt_sent,
        tokens_in=120,
        tokens_out=45,
        tokens_thoughts=0,
        tokens_used=165,
        model_used=model_used,
    )


class TestRetryFailedAiAnalysis:
    @pytest.mark.asyncio
    async def test_retry_rebuilds_logs_redacts_and_updates_entry_in_place(self, client: AsyncClient, auth_headers: dict, retry_env: Path):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env)
        history_id = _insert_history(retry_env, rule_id=rule_id, trigger_count=2, triggered_at=triggered.isoformat())

        secret_val = "s3cr3t_" + "db_pass_value"
        _insert_logs(
            retry_env,
            [
                _make_log(triggered - timedelta(seconds=60), f"connection refused password={secret_val}"),
                _make_log(triggered - timedelta(seconds=10), "connection refused on port 5432"),
                # Outside window: must not be included
                _make_log(triggered - timedelta(seconds=600), "connection refused way earlier"),
            ],
        )

        captured: dict = {}

        async def fake_execute(**kwargs):
            captured.update(kwargs)
            return _mock_ai_result(prompt_sent=kwargs.get("prompt_override", ""))

        with patch("app.services.ai_engine.execute_ai_analysis", new=AsyncMock(side_effect=fake_execute)):
            res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)

        assert res.status_code == 200
        body = res.json()
        assert body["logs_found"] == 2
        assert body["logs_expected"] == 2
        item = body["item"]
        assert item["id"] == history_id
        assert item["ai_model"] == "gpt-4o-mini"
        assert item["ai_audit_id"] is not None
        assert "Database refused connections twice." in item["incident_summary"]
        assert "### Root Cause" in item["incident_summary"]
        assert item["tokens_used"] == 165

        # Redaction applied before sending to the AI provider
        assert secret_val not in captured["prompt_override"]
        assert "[REDACTED]" in captured["prompt_override"]
        assert "way earlier" not in captured["prompt_override"]

        # Updated in place: still one alert_history row
        with open_db(retry_env) as conn:
            assert conn.execute("SELECT COUNT(*) FROM alert_history").fetchone()[0] == 1

    @pytest.mark.asyncio
    async def test_retry_reports_partial_log_count_when_some_logs_pruned(self, client: AsyncClient, auth_headers: dict, retry_env: Path):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env)
        history_id = _insert_history(retry_env, rule_id=rule_id, trigger_count=5, triggered_at=triggered.isoformat())
        _insert_logs(retry_env, [_make_log(triggered - timedelta(seconds=20), "connection refused")])

        with patch("app.services.ai_engine.execute_ai_analysis", new=AsyncMock(return_value=_mock_ai_result())):
            res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)

        assert res.status_code == 200
        body = res.json()
        assert body["logs_found"] == 1
        assert body["logs_expected"] == 5

    @pytest.mark.asyncio
    async def test_retry_scopes_grouped_rule_to_trigger_host_and_app(self, client: AsyncClient, auth_headers: dict, retry_env: Path):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env, filter_app=None, group_by="host_app")
        history_id = _insert_history(
            retry_env,
            rule_id=rule_id,
            trigger_count=1,
            triggered_at=triggered.isoformat(),
            trigger_host="db-node",
            trigger_app="postgres",
        )
        _insert_logs(
            retry_env,
            [
                _make_log(triggered - timedelta(seconds=15), "connection refused target", app_name="postgres", source_alias="db-node"),
                _make_log(triggered - timedelta(seconds=10), "connection refused other-host", app_name="postgres", source_alias="web-node"),
                _make_log(triggered - timedelta(seconds=5), "connection refused other-app", app_name="redis", source_alias="db-node"),
            ],
        )

        captured: dict = {}

        async def fake_execute(**kwargs):
            captured.update(kwargs)
            return _mock_ai_result(prompt_sent=kwargs.get("prompt_override", ""))

        with patch("app.services.ai_engine.execute_ai_analysis", new=AsyncMock(side_effect=fake_execute)):
            res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)

        assert res.status_code == 200
        assert res.json()["logs_found"] == 1
        assert "connection refused target" in captured["prompt_override"]
        assert "other-host" not in captured["prompt_override"]
        assert "other-app" not in captured["prompt_override"]

    async def _retry_prompt(self, client: AsyncClient, auth_headers: dict, history_id: int) -> tuple[int, str]:
        captured: dict = {}

        async def fake_execute(**kwargs):
            captured.update(kwargs)
            return _mock_ai_result(prompt_sent=kwargs.get("prompt_override", ""))

        with patch("app.services.ai_engine.execute_ai_analysis", new=AsyncMock(side_effect=fake_execute)):
            res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)
        assert res.status_code == 200, res.text
        return res.json()["logs_found"], captured["prompt_override"]

    @pytest.mark.asyncio
    async def test_retry_of_unknown_host_bucket_reads_only_logs_with_no_host(
        self, client: AsyncClient, auth_headers: dict, retry_env: Path
    ):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env, filter_app=None, group_by="host")
        history_id = _insert_history(
            retry_env, rule_id=rule_id, triggered_at=triggered.isoformat(), trigger_bucket="host:unknown"
        )
        _insert_logs(
            retry_env,
            [
                _make_log(triggered - timedelta(seconds=15), "connection refused hostless", source_alias="", source_ip=""),
                _make_log(triggered - timedelta(seconds=10), "connection refused named-host", source_alias="nas"),
            ],
        )
        found, prompt = await self._retry_prompt(client, auth_headers, history_id)
        assert found == 1
        assert "hostless" in prompt
        assert "named-host" not in prompt

    @pytest.mark.asyncio
    async def test_retry_of_unknown_app_bucket_reads_only_logs_with_no_app(
        self, client: AsyncClient, auth_headers: dict, retry_env: Path
    ):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env, filter_app=None, group_by="host_app")
        history_id = _insert_history(
            retry_env,
            rule_id=rule_id,
            triggered_at=triggered.isoformat(),
            trigger_host="nas",
            trigger_bucket="host_app:nas\x00unknown",
            trigger_source_ip="10.0.0.5",
        )
        _insert_logs(
            retry_env,
            [
                _make_log(triggered - timedelta(seconds=15), "connection refused appless", app_name=""),
                _make_log(triggered - timedelta(seconds=10), "connection refused with-app", app_name="postgres"),
            ],
        )
        found, prompt = await self._retry_prompt(client, auth_headers, history_id)
        assert found == 1
        assert "appless" in prompt
        assert "with-app" not in prompt

    @pytest.mark.asyncio
    async def test_retry_after_host_rename_finds_the_bucket_by_its_address(
        self, client: AsyncClient, auth_headers: dict, retry_env: Path
    ):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env, filter_app=None, group_by="host_app")
        history_id = _insert_history(
            retry_env,
            rule_id=rule_id,
            triggered_at=triggered.isoformat(),
            trigger_host="db-old",
            trigger_app="postgres",
            trigger_bucket="host_app:db-old\x00postgres",
            trigger_source_ip="10.0.0.5",
        )
        # The stored logs carry the host's new name, as after a rename in Settings > Sources
        _insert_logs(
            retry_env,
            [
                _make_log(triggered - timedelta(seconds=15), "connection refused renamed", source_alias="db-new"),
                _make_log(triggered - timedelta(seconds=12), "connection refused other-app", source_alias="db-new", app_name="redis"),
                _make_log(
                    triggered - timedelta(seconds=10), "connection refused other-host", source_alias="web", source_ip="10.0.0.9"
                ),
            ],
        )
        found, prompt = await self._retry_prompt(client, auth_headers, history_id)
        assert found == 1
        assert "renamed" in prompt
        assert "other-app" not in prompt
        assert "other-host" not in prompt

    @pytest.mark.asyncio
    async def test_retry_keeps_out_other_hosts_that_share_the_address(
        self, client: AsyncClient, auth_headers: dict, retry_env: Path
    ):
        # Devices behind one relay arrive from one address, each named by the host name it reports
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env, filter_app=None, group_by="host")
        history_id = _insert_history(
            retry_env,
            rule_id=rule_id,
            triggered_at=triggered.isoformat(),
            trigger_host="web1",
            trigger_bucket="host:web1",
            trigger_source_ip="10.0.0.5",
        )
        _insert_logs(
            retry_env,
            [
                _make_log(triggered - timedelta(seconds=15), "connection refused from-web1", source_alias="web1"),
                _make_log(triggered - timedelta(seconds=10), "connection refused from-web2", source_alias="web2"),
            ],
        )
        found, prompt = await self._retry_prompt(client, auth_headers, history_id)
        assert found == 1
        assert "from-web1" in prompt
        assert "from-web2" not in prompt

    @pytest.mark.asyncio
    async def test_retry_with_an_unreadable_bucket_matches_by_name(
        self, client: AsyncClient, auth_headers: dict, retry_env: Path
    ):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env, filter_app=None, group_by="host_app")
        history_id = _insert_history(
            retry_env,
            rule_id=rule_id,
            triggered_at=triggered.isoformat(),
            trigger_host="nas",
            trigger_app="postgres",
            trigger_bucket="host_app:nas",
        )
        _insert_logs(retry_env, [_make_log(triggered - timedelta(seconds=15), "connection refused named")])
        found, prompt = await self._retry_prompt(client, auth_headers, history_id)
        assert found == 1
        assert "named" in prompt

    @pytest.mark.asyncio
    async def test_retry_works_even_when_rule_was_disabled_later(self, client: AsyncClient, auth_headers: dict, retry_env: Path):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env, is_enabled=0)
        history_id = _insert_history(retry_env, rule_id=rule_id, trigger_count=1, triggered_at=triggered.isoformat())
        _insert_logs(retry_env, [_make_log(triggered - timedelta(seconds=10), "connection refused")])

        with patch("app.services.ai_engine.execute_ai_analysis", new=AsyncMock(return_value=_mock_ai_result())):
            res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)

        assert res.status_code == 200

    @pytest.mark.asyncio
    async def test_retry_failure_again_updates_failure_note_and_returns_502(self, client: AsyncClient, auth_headers: dict, retry_env: Path):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env)
        history_id = _insert_history(retry_env, rule_id=rule_id, trigger_count=1, triggered_at=triggered.isoformat())
        _insert_logs(retry_env, [_make_log(triggered - timedelta(seconds=10), "connection refused")])

        with patch(
            "app.services.ai_engine.execute_ai_analysis",
            new=AsyncMock(side_effect=AiServiceUnavailableError("Provider still overloaded")),
        ):
            res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)

        assert res.status_code == 502
        with open_db(retry_env) as conn:
            row = conn.execute(
                "SELECT incident_summary, ai_audit_id FROM alert_history WHERE id = ?", (history_id,)
            ).fetchone()
        assert "Provider still overloaded" in row[0]
        assert row[1] is None

    @pytest.mark.asyncio
    async def test_retry_refuses_when_all_logs_pruned(self, client: AsyncClient, auth_headers: dict, retry_env: Path):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env)
        history_id = _insert_history(retry_env, rule_id=rule_id, trigger_count=3, triggered_at=triggered.isoformat())

        res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)
        assert res.status_code == 400
        assert "no matching logs" in res.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_retry_refuses_when_rule_was_deleted(self, client: AsyncClient, auth_headers: dict, retry_env: Path):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env)
        history_id = _insert_history(retry_env, rule_id=rule_id, trigger_count=2, triggered_at=triggered.isoformat())
        with open_db(retry_env) as conn:
            conn.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,))
            conn.commit()

        res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)
        assert res.status_code == 400
        assert "no longer exists" in res.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_retry_refuses_when_ai_disabled(self, client: AsyncClient, auth_headers: dict, retry_env: Path):
        with open_db(retry_env) as conn:
            put_setting(conn, "ai_enabled", "false")
            conn.commit()
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env)
        history_id = _insert_history(retry_env, rule_id=rule_id, trigger_count=1, triggered_at=triggered.isoformat())
        _insert_logs(retry_env, [_make_log(triggered - timedelta(seconds=10), "connection refused")])

        res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)
        assert res.status_code == 400
        assert "disabled" in res.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_retry_refuses_non_failed_and_non_ai_entries(self, client: AsyncClient, auth_headers: dict, retry_env: Path):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc).isoformat()
        rule_id = _insert_rule(retry_env)

        succeeded_id = _insert_history(
            retry_env,
            rule_id=rule_id,
            incident_summary="Already analyzed successfully.",
            ai_enrichment=1,
            triggered_at=triggered,
        )
        plain_id = _insert_history(
            retry_env,
            rule_id=rule_id,
            incident_summary="Alert triggered with 2 matching event(s).",
            ai_enrichment=0,
            triggered_at=triggered,
        )
        on_demand_id = _insert_history(
            retry_env,
            rule_id=None,
            rule_name="On-Demand Analysis",
            incident_summary="AI analysis failed: timeout",
            ai_enrichment=1,
            triggered_at=triggered,
        )

        for hid in (succeeded_id, plain_id, on_demand_id):
            res = await client.post(f"/api/alerts/history/{hid}/retry-ai", headers=auth_headers)
            assert res.status_code == 400

        missing_res = await client.post("/api/alerts/history/98765/retry-ai", headers=auth_headers)
        assert missing_res.status_code == 404

    @pytest.mark.asyncio
    async def test_retry_requires_auth_and_csrf(self, client: AsyncClient, retry_env: Path):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc).isoformat()
        rule_id = _insert_rule(retry_env)
        history_id = _insert_history(retry_env, rule_id=rule_id, triggered_at=triggered)

        # Unauthenticated
        res_unauth = await client.post(
            f"/api/alerts/history/{history_id}/retry-ai",
            headers={"x-requested-with": "XMLHttpRequest"},
        )
        assert res_unauth.status_code == 401

        # Authenticated session cookie without CSRF header
        token = create_session_token(user_id=1)
        res_no_csrf = await client.post(
            f"/api/alerts/history/{history_id}/retry-ai",
            headers={"Cookie": f"{SESSION_COOKIE_NAME}={token}"},
        )
        assert res_no_csrf.status_code == 403

    @pytest.mark.asyncio
    async def test_retry_rejects_silence_and_daily_digest_and_enforces_409_and_429(
        self, client: AsyncClient, auth_headers: dict, retry_env: Path
    ):
        from app.services import alert_history

        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc).isoformat()
        rule_id = _insert_rule(retry_env)
        silence_id = _insert_history(
            retry_env, rule_id=rule_id, incident_summary="AI analysis failed: x", ai_enrichment=1, triggered_at=triggered, event="silence"
        )
        digest_id = _insert_history(
            retry_env, rule_id=None, rule_name="Daily Digest", incident_summary="AI analysis failed: x", ai_enrichment=1, triggered_at=triggered
        )
        for hid in (silence_id, digest_id):
            res = await client.post(f"/api/alerts/history/{hid}/retry-ai", headers=auth_headers)
            assert res.status_code == 400

        # Concurrent retry lock returns 409
        target_id = _insert_history(retry_env, rule_id=rule_id, triggered_at=triggered)
        alert_history._retrying_ids.add(target_id)
        try:
            res_busy = await client.post(f"/api/alerts/history/{target_id}/retry-ai", headers=auth_headers)
            assert res_busy.status_code == 409
        finally:
            alert_history._retrying_ids.discard(target_id)

        # Rate limiter returns 429 once 10 requests in the minute window are recorded
        ai_rate_limiter.reset()
        for _ in range(10):
            r = await client.post(f"/api/alerts/history/{silence_id}/retry-ai", headers=auth_headers)
            assert r.status_code == 400
        r_429 = await client.post(f"/api/alerts/history/{silence_id}/retry-ai", headers=auth_headers)
        assert r_429.status_code == 429

    @pytest.mark.asyncio
    async def test_retry_cleans_up_audit_row_when_history_deleted_mid_flight(
        self, client: AsyncClient, auth_headers: dict, retry_env: Path
    ):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env)
        history_id = _insert_history(retry_env, rule_id=rule_id, trigger_count=1, triggered_at=triggered.isoformat())
        _insert_logs(retry_env, [_make_log(triggered - timedelta(seconds=10), "connection refused")])

        async def delete_then_answer(**kwargs):
            with open_db(retry_env) as conn:
                conn.execute("DELETE FROM alert_history WHERE id = ?", (history_id,))
                conn.commit()
            return _mock_ai_result(prompt_sent=kwargs.get("prompt_override", ""))

        with patch("app.services.ai_engine.execute_ai_analysis", new=AsyncMock(side_effect=delete_then_answer)):
            res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)

        assert res.status_code == 404
        with open_db(retry_env) as conn:
            assert conn.execute("SELECT COUNT(*) FROM ai_audit_log").fetchone()[0] == 0

    @pytest.mark.asyncio
    async def test_retry_uses_optional_provider_and_model_overrides(
        self, client: AsyncClient, auth_headers: dict, retry_env: Path
    ):
        with open_db(retry_env) as conn:
            put_setting(
                conn,
                "ai_api_key_anthropic",
                encrypt_value("anth-key-" + "value"),
                encrypted=True,
            )
            conn.commit()

        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env)
        history_id = _insert_history(retry_env, rule_id=rule_id, trigger_count=1, triggered_at=triggered.isoformat())
        _insert_logs(retry_env, [_make_log(triggered - timedelta(seconds=10), "connection refused")])

        captured: dict = {}

        async def fake_execute(**kwargs):
            captured.update(kwargs)
            return _mock_ai_result(model_used=kwargs["model"], prompt_sent=kwargs.get("prompt_override", ""))

        with patch("app.services.ai_engine.execute_ai_analysis", new=AsyncMock(side_effect=fake_execute)):
            res = await client.post(
                f"/api/alerts/history/{history_id}/retry-ai",
                headers=auth_headers,
                json={"provider": "anthropic", "model": "claude-sonnet-5-5"},
            )

        assert res.status_code == 200
        assert captured["provider"] == "anthropic"
        assert captured["model"] == "claude-sonnet-5-5"
        assert captured["api_key"] == "anth-key-value"
        assert res.json()["item"]["ai_model"] == "claude-sonnet-5-5"

        # Model-only override keeps the active provider from Settings
        history_id_2 = _insert_history(retry_env, rule_id=rule_id, trigger_count=1, triggered_at=triggered.isoformat())
        captured.clear()
        with patch("app.services.ai_engine.execute_ai_analysis", new=AsyncMock(side_effect=fake_execute)):
            res2 = await client.post(
                f"/api/alerts/history/{history_id_2}/retry-ai",
                headers=auth_headers,
                json={"model": "gpt-4o"},
            )

        assert res2.status_code == 200
        assert captured["provider"] == "openai"
        assert captured["model"] == "gpt-4o"
        assert res2.json()["item"]["ai_model"] == "gpt-4o"

    @pytest.mark.asyncio
    async def test_retry_rejects_unknown_provider_and_missing_key_on_override(
        self, client: AsyncClient, auth_headers: dict, retry_env: Path
    ):
        triggered = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)
        rule_id = _insert_rule(retry_env)
        original_note = "AI analysis failed: original timeout"
        history_id = _insert_history(
            retry_env,
            rule_id=rule_id,
            trigger_count=1,
            incident_summary=original_note,
            triggered_at=triggered.isoformat(),
        )
        _insert_logs(retry_env, [_make_log(triggered - timedelta(seconds=10), "connection refused")])

        res_unknown = await client.post(
            f"/api/alerts/history/{history_id}/retry-ai",
            headers=auth_headers,
            json={"provider": "not_a_provider"},
        )
        assert res_unknown.status_code == 400
        assert "Unsupported AI provider" in res_unknown.json()["detail"]

        res_no_key = await client.post(
            f"/api/alerts/history/{history_id}/retry-ai",
            headers=auth_headers,
            json={"provider": "anthropic", "model": "claude-sonnet-5-5"},
        )
        assert res_no_key.status_code == 400
        assert "No API key configured for Anthropic Claude" in res_no_key.json()["detail"]

        # Stored failure note was not overwritten by validation errors
        with open_db(retry_env) as conn:
            row = conn.execute("SELECT incident_summary FROM alert_history WHERE id = ?", (history_id,)).fetchone()
            assert row[0] == original_note


@pytest.mark.asyncio
async def test_a_new_pattern_alert_is_not_retried_from_history(retry_env: Path, client, auth_headers):
    rule_id = _insert_rule(retry_env, name="New errors", rule_type="new_pattern", filter_app=None, match_pattern=None)
    history_id = _insert_history(
        retry_env, rule_id=rule_id, rule_name="New errors", sample_log="Upstream timed out",
        triggered_at=datetime.now(timezone.utc).isoformat(),
    )
    with patch("app.services.ai_engine.execute_ai_analysis", new_callable=AsyncMock) as ai:
        res = await client.post(f"/api/alerts/history/{history_id}/retry-ai", headers=auth_headers)
    assert res.status_code == 400 and res.json()["detail"] == "AI analysis cannot be run again for a new-pattern alert."
    ai.assert_not_called()
