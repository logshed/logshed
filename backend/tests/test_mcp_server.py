"""
Integration tests for LogShed Model Context Protocol (MCP) server.
Verifies MCPServer tools, resources, prompts, network endpoints, authentication,
scope enforcement, settings toggle, and CLI subcommand.
"""

from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional
import asyncio
import os
import sys
import json
import pytest
import pytest_asyncio
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from mcp.server.mcpserver import MCPServer

from app.core import pipeline as pipeline_mod
from app.core.api_tokens import api_token_rate_limiter, _last_used_timestamps
from app.core.config import invalidate_settings_cache
from app.core.migrations import run_migrations
from app.core.rate_limiter import login_rate_limiter
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.core.sse import sse_manager
from app.services.operation_guard import reset_operation_state
from app.main import create_app
from app.mcp.server import McpAccess, McpRefusal, create_mcp_server, mcp_access_context
from app.services.drop_filter import init_drop_filter
from app.services.alert_evaluator import init_alert_evaluator
from app.services.fts_indexer import index_pending_logs
import app.services.system_metrics as metrics_mod
import app.api.mcp as mcp_api_mod
import app.cli as cli_mod
from tests.db_helpers import open_db
from tests.wait_helpers import stays_true


@pytest.fixture(autouse=True)
def reset_test_env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    pipeline_mod._dropped_by_filter_total = 0
    login_rate_limiter.reset()
    api_token_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()
    _last_used_timestamps.clear()
    invalidate_settings_cache()
    reset_operation_state()
    metrics_mod._cached_error_stats = None
    metrics_mod._cached_error_stats_time = 0.0
    # Token ids restart at 1 in every test database, so per-token MCP state must not leak between tests
    mcp_api_mod._sse_sessions.clear()
    mcp_api_mod._sse_token_cache.clear()

    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    monkeypatch.delenv("LOGSHED_ENABLE_MCP", raising=False)

    run_migrations(db_file)
    get_or_create_master_key(key_file)
    init_drop_filter(db_file)
    init_alert_evaluator(db_file)

    yield

    pipeline_mod._log_queue = None
    login_rate_limiter.reset()
    api_token_rate_limiter.reset()
    _last_used_timestamps.clear()
    invalidate_settings_cache()
    mcp_api_mod._sse_sessions.clear()
    mcp_api_mod._sse_token_cache.clear()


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
    from app.api.mcp import stop_mcp_session_manager
    await stop_mcp_session_manager()


@pytest.fixture
def auth_headers():
    token = create_session_token(user_id=1)
    return {
        "Cookie": f"{SESSION_COOKIE_NAME}={token}",
        "x-requested-with": "XMLHttpRequest",
    }


def seed_sample_data(db_path: Path) -> dict:
    now_iso = datetime.now(timezone.utc).isoformat()
    past_iso = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()

    with open_db(db_path) as conn:
        # Seed logs
        conn.execute(
            """
            INSERT INTO logs (id, timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
            VALUES (1, ?, ?, '192.168.1.50', 'k3s-master', 'traefik', 1, 3, 'Router connection failed to upstream', 'raw1')
            """,
            (past_iso, past_iso),
        )
        conn.execute(
            """
            INSERT INTO logs (id, timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
            VALUES (2, ?, ?, '192.168.1.50', 'k3s-master', 'traefik', 1, 6, 'HTTP GET /api/v1/health 200 OK', 'raw2')
            """,
            (now_iso, now_iso),
        )
        conn.execute(
            """
            INSERT INTO logs (id, timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
            VALUES (3, ?, ?, '192.168.1.20', 'truenas', 'zfs', 1, 3, 'Pool degraded due to read checksum errors', 'raw3')
            """,
            (now_iso, now_iso),
        )

        # Seed alert rule & incident
        conn.execute(
            """
            INSERT INTO alert_rules (id, name, rule_type, match_pattern, is_enabled, created_at)
            VALUES (1, 'Critical Storage Alert', 'match', 'severity <= 3', 1, ?)
            """,
            (now_iso,),
        )
        conn.execute(
            """
            INSERT INTO alert_history (rule_id, rule_name, triggered_at, trigger_count, sample_log, incident_summary)
            VALUES (1, 'Critical Storage Alert', ?, 1, 'Pool degraded due to read checksum errors', 'ZFS storage pool reported degraded state.')
            """,
            (now_iso,),
        )
        conn.commit()

    index_pending_logs(db_path)

    return {"now": now_iso, "past": past_iso}


FULL_MCP_SCOPES = ["logs:read", "alerts:read", "system:read", "maintenance:write"]

INIT_PAYLOAD = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "pytest-client", "version": "1.0.0"},
    },
}
INITIALIZED_NOTIFICATION = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def tool_call_payload(request_id: int, name: str, arguments: Optional[dict] = None) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


async def create_token(client: AsyncClient, auth_headers: dict, scopes: list[str], name: str = "MCP Test") -> dict:
    res = await client.post("/api/tokens", json={"name": name, "scopes": scopes}, headers=auth_headers)
    assert res.status_code == 200, res.text
    body = res.json()
    return {"id": body["token"]["id"], "raw": body["raw_token"], "name": name}


async def enable_mcp(client: AsyncClient, auth_headers: dict) -> None:
    res = await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
    assert res.status_code == 200


def bearer(raw_token: str) -> dict:
    return {"Authorization": f"Bearer {raw_token}"}


class LegacySseClient:
    """
    Drives GET /api/v1/mcp/sse directly over ASGI so the event stream stays open while the
    test posts JSON-RPC messages to /api/v1/mcp/messages through the regular httpx client.
    """

    def __init__(self, raw_token: Optional[str] = None, query: str = ""):
        self.headers = [(b"host", b"testserver")]
        if raw_token:
            self.headers.append((b"authorization", f"Bearer {raw_token}".encode()))
        self.query = query
        self.status: Optional[int] = None
        self.endpoint: Optional[str] = None
        self.ended = asyncio.Event()
        self._events: asyncio.Queue = asyncio.Queue()
        self._disconnect = asyncio.Event()
        self._started = asyncio.Event()
        self._buffer = b""
        self._task: Optional[asyncio.Task] = None

    async def _receive(self):
        await self._disconnect.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message):
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self._started.set()
        elif message["type"] == "http.response.body":
            self._buffer += message.get("body", b"")
            while b"\r\n\r\n" in self._buffer:
                raw, self._buffer = self._buffer.split(b"\r\n\r\n", 1)
                event: dict[str, str] = {}
                for line in raw.decode().splitlines():
                    if line.startswith("event:"):
                        event["event"] = line[6:].strip()
                    elif line.startswith("data:"):
                        event["data"] = line[5:].strip()
                if event:
                    self._events.put_nowait(event)
            if not message.get("more_body", False):
                self.ended.set()

    async def connect(self) -> "LegacySseClient":
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/mcp/sse",
            "raw_path": b"/api/v1/mcp/sse",
            "query_string": self.query.encode(),
            "headers": self.headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        self._task = asyncio.create_task(create_app()(scope, self._receive, self._send))
        await asyncio.wait_for(self._started.wait(), timeout=5.0)
        if self.status == 200:
            first = await self.next_event()
            assert first["event"] == "endpoint"
            self.endpoint = first["data"]
        return self

    async def next_event(self, timeout: float = 5.0) -> dict:
        return await asyncio.wait_for(self._events.get(), timeout=timeout)

    async def next_message(self) -> dict:
        while True:
            event = await self.next_event()
            if event.get("event") == "message":
                return json.loads(event["data"])

    async def close(self) -> None:
        self._disconnect.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._task.cancel()


async def sse_initialize(client: AsyncClient, sse: LegacySseClient, headers: Optional[dict] = None) -> None:
    res = await client.post(sse.endpoint, json=INIT_PAYLOAD, headers=headers or {})
    assert res.status_code == 202, res.text
    reply = await sse.next_message()
    assert reply["id"] == 1 and "serverInfo" in reply["result"]
    res = await client.post(sse.endpoint, json=INITIALIZED_NOTIFICATION, headers=headers or {})
    assert res.status_code == 202, res.text


async def sse_call_tool(
    client: AsyncClient, sse: LegacySseClient, request_id: int, name: str, arguments: Optional[dict] = None
) -> dict:
    res = await client.post(sse.endpoint, json=tool_call_payload(request_id, name, arguments))
    assert res.status_code == 202, res.text
    reply = await sse.next_message()
    assert reply["id"] == request_id
    return reply["result"]


def _streamable_headers(raw_token: str, session_id: Optional[str] = None) -> dict:
    headers = {
        **bearer(raw_token),
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session_id:
        headers["mcp-session-id"] = session_id
    return headers


def _sse_body_json(text: str) -> dict:
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    raise AssertionError(f"No SSE data line in response: {text!r}")


async def http_initialize(client: AsyncClient, raw_token: str, path: str = "/mcp") -> str:
    res = await client.post(path, headers=_streamable_headers(raw_token), json=INIT_PAYLOAD)
    assert res.status_code == 200, res.text
    session_id = res.headers["mcp-session-id"]
    res = await client.post(path, headers=_streamable_headers(raw_token, session_id), json=INITIALIZED_NOTIFICATION)
    assert res.status_code == 202, res.text
    return session_id


async def http_request(
    client: AsyncClient, raw_token: str, session_id: str, payload: dict, path: str = "/mcp"
) -> dict:
    res = await client.post(path, headers=_streamable_headers(raw_token, session_id), json=payload)
    assert res.status_code == 200, res.text
    reply = _sse_body_json(res.text)
    assert reply["id"] == payload["id"]
    return reply


async def http_call_tool(
    client: AsyncClient, raw_token: str, session_id: str, request_id: int, name: str, arguments: Optional[dict] = None
) -> dict:
    reply = await http_request(client, raw_token, session_id, tool_call_payload(request_id, name, arguments))
    return reply["result"]


def tool_error_text(result: dict) -> str:
    assert result["isError"] is True, result
    return " ".join(block.get("text", "") for block in result["content"])


class TestLegacySseSessionAuth:
    """Legacy SSE sessions are bound to the token that opened them and re-verified on every post."""

    @pytest.mark.asyncio
    async def test_session_only_post_rejected_after_revocation_and_stream_closes(
        self, client: AsyncClient, auth_headers: dict
    ):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        sse = await LegacySseClient(token["raw"]).connect()
        try:
            await sse_initialize(client, sse)
            result = await sse_call_tool(client, sse, 2, "list_services")
            assert result["isError"] is False

            assert (await client.delete(f"/api/tokens/{token['id']}", headers=auth_headers)).status_code == 200

            res = await client.post(sse.endpoint, json=tool_call_payload(3, "list_services"))
            assert res.status_code in (401, 403)
            await asyncio.wait_for(sse.ended.wait(), timeout=5.0)

            # Presenting the revoked token itself is rejected too
            res = await client.post(sse.endpoint, json=tool_call_payload(4, "list_services"), headers=bearer(token["raw"]))
            assert res.status_code == 401
        finally:
            await sse.close()

    @pytest.mark.asyncio
    async def test_session_only_post_rejected_after_token_expiry(
        self, client: AsyncClient, auth_headers: dict, tmp_path: Path
    ):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        sse = await LegacySseClient(token["raw"]).connect()
        try:
            await sse_initialize(client, sse)
            past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            with open_db(tmp_path / "logs.db") as conn:
                conn.execute("UPDATE api_tokens SET expires_at = ? WHERE id = ?", (past, token["id"]))
                conn.commit()
            mcp_api_mod._sse_token_cache.clear()

            res = await client.post(sse.endpoint, json=tool_call_payload(2, "list_services"))
            assert res.status_code == 401
            assert "expired" in res.json()["detail"]
            await asyncio.wait_for(sse.ended.wait(), timeout=5.0)
        finally:
            await sse.close()

    @pytest.mark.asyncio
    async def test_expiry_is_checked_even_while_the_token_record_is_cached(
        self, client: AsyncClient, auth_headers: dict
    ):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        sse = await LegacySseClient(token["raw"]).connect()
        try:
            await sse_initialize(client, sse)
            # Simulate a cached record whose expiry time has since passed
            cached_at, info = mcp_api_mod._sse_token_cache[token["id"]]
            past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            mcp_api_mod._sse_token_cache[token["id"]] = (cached_at, {**info, "expires_at": past})

            res = await client.post(sse.endpoint, json=tool_call_payload(2, "list_services"))
            assert res.status_code == 401
        finally:
            await sse.close()

    @pytest.mark.asyncio
    async def test_session_only_posts_count_toward_rate_limit(
        self, client: AsyncClient, auth_headers: dict, monkeypatch
    ):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        monkeypatch.setattr(api_token_rate_limiter, "max_requests", 3)
        sse = await LegacySseClient(token["raw"]).connect()  # request 1
        try:
            await sse_initialize(client, sse)  # requests 2 and 3
            res = await client.post(sse.endpoint, json=tool_call_payload(2, "list_services"))
            assert res.status_code == 429
            assert int(res.headers["Retry-After"]) >= 1
            assert res.headers["X-RateLimit-Remaining"] == "0"
            # A rate limited session stays open
            assert not sse.ended.is_set()
        finally:
            await sse.close()

    @pytest.mark.asyncio
    async def test_post_with_a_different_token_is_rejected(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        owner = await create_token(client, auth_headers, FULL_MCP_SCOPES, name="Owner")
        other = await create_token(client, auth_headers, FULL_MCP_SCOPES, name="Other")
        sse = await LegacySseClient(owner["raw"]).connect()
        try:
            res = await client.post(sse.endpoint, json=INIT_PAYLOAD, headers=bearer(other["raw"]))
            assert res.status_code == 403
            # The owner's own token is accepted
            await sse_initialize(client, sse, headers=bearer(owner["raw"]))
        finally:
            await sse.close()

    @pytest.mark.asyncio
    async def test_unknown_session_rejected(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        unknown = "/api/v1/mcp/messages?session_id=deadbeefdeadbeefdeadbeefdeadbeef"
        assert (await client.post(unknown, json=INIT_PAYLOAD)).status_code == 401
        assert (await client.post(unknown, json=INIT_PAYLOAD, headers=bearer(token["raw"]))).status_code == 404

    @pytest.mark.asyncio
    async def test_session_binding_removed_on_disconnect(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        sse = await LegacySseClient(token["raw"]).connect()
        assert len(mcp_api_mod._sse_sessions) == 1
        await sse.close()
        assert mcp_api_mod._sse_sessions == {}
        res = await client.post(sse.endpoint, json=INIT_PAYLOAD)
        assert res.status_code == 401


class TestTokenEditOverLegacySse:
    """Editing a token's name or scopes reaches its live legacy SSE sessions without waiting for the recheck."""

    @pytest.mark.asyncio
    async def test_session_closes_when_the_token_loses_logs_read(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        sse = await LegacySseClient(token["raw"]).connect()
        try:
            await sse_initialize(client, sse)
            res = await client.patch(
                f"/api/tokens/{token['id']}", json={"scopes": ["alerts:read", "system:read"]}, headers=auth_headers
            )
            assert res.status_code == 200
            await asyncio.wait_for(sse.ended.wait(), timeout=5.0)
            assert mcp_api_mod._sse_sessions == {}
            assert token["id"] not in mcp_api_mod._sse_token_cache
        finally:
            await sse.close()

    @pytest.mark.asyncio
    async def test_tool_works_once_the_token_gains_its_scope(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        sse = await LegacySseClient(token["raw"]).connect()
        try:
            await sse_initialize(client, sse)
            assert "maintenance:write" in tool_error_text(
                await sse_call_tool(client, sse, 2, "enable_maintenance", {"duration_minutes": 5})
            )
            # The session's token record is cached for SSE_TOKEN_RECHECK_SECONDS; the edit drops it
            assert token["id"] in mcp_api_mod._sse_token_cache

            res = await client.patch(
                f"/api/tokens/{token['id']}", json={"scopes": ["logs:read", "maintenance:write"]}, headers=auth_headers
            )
            assert res.status_code == 200
            assert not sse.ended.is_set()
            result = await sse_call_tool(client, sse, 3, "enable_maintenance", {"duration_minutes": 5})
            assert result["isError"] is False
        finally:
            await sse.close()

    @pytest.mark.asyncio
    async def test_rename_keeps_the_session_and_labels_later_maintenance(
        self, client: AsyncClient, auth_headers: dict, tmp_path: Path
    ):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES, name="Claude Read-Only")
        sse = await LegacySseClient(token["raw"]).connect()
        try:
            await sse_initialize(client, sse)
            assert (await sse_call_tool(client, sse, 2, "list_services"))["isError"] is False

            res = await client.patch(
                f"/api/tokens/{token['id']}", json={"name": "Claude Maintenance"}, headers=auth_headers
            )
            assert res.status_code == 200
            assert not sse.ended.is_set()
            assert len(mcp_api_mod._sse_sessions) == 1

            result = await sse_call_tool(client, sse, 3, "enable_maintenance", {"duration_minutes": 5})
            assert result["isError"] is False
        finally:
            await sse.close()
        row = _maintenance_row(tmp_path / "logs.db", result["structuredContent"]["session_id"])
        assert row["trigger_label"] == "MCP - Claude Maintenance"


class TestPerToolScopes:
    """Connecting needs only logs:read; every tool and resource checks its own scope."""

    @pytest.mark.asyncio
    async def test_logs_read_token_over_streamable_http(
        self, client: AsyncClient, auth_headers: dict, tmp_path: Path
    ):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        sid = await http_initialize(client, token["raw"])

        for request_id, name in enumerate(("query_logs", "count_logs", "list_services"), start=2):
            assert (await http_call_tool(client, token["raw"], sid, request_id, name))["isError"] is False
        ctx = await http_call_tool(client, token["raw"], sid, 9, "get_log_context", {"log_id": 1})
        assert "maintenance:write" not in str(ctx) and "scope" not in str(ctx)  # not found, not a scope error

        for request_id, (name, scope) in enumerate(
            (
                ("enable_maintenance", "maintenance:write"),
                ("disable_maintenance", "maintenance:write"),
                ("get_recent_alerts", "alerts:read"),
                ("get_system_metrics", "system:read"),
            ),
            start=10,
        ):
            text = tool_error_text(await http_call_tool(client, token["raw"], sid, request_id, name))
            assert scope in text

        # Nothing was started by the refused enable_maintenance call
        with open_db(tmp_path / "logs.db") as conn:
            assert conn.execute("SELECT COUNT(*) FROM maintenance_sessions").fetchone()[0] == 0

    @pytest.mark.asyncio
    async def test_logs_read_token_over_legacy_sse(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        sse = await LegacySseClient(token["raw"]).connect()
        assert sse.status == 200
        try:
            await sse_initialize(client, sse)
            assert (await sse_call_tool(client, sse, 2, "query_logs"))["isError"] is False
            assert "maintenance:write" in tool_error_text(
                await sse_call_tool(client, sse, 3, "enable_maintenance", {"duration_minutes": 5})
            )
            assert "alerts:read" in tool_error_text(await sse_call_tool(client, sse, 4, "get_recent_alerts"))
        finally:
            await sse.close()

    @pytest.mark.asyncio
    async def test_resources_follow_the_tool_scopes(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        sid = await http_initialize(client, token["raw"])

        def read(request_id: int, uri: str) -> dict:
            return {"jsonrpc": "2.0", "id": request_id, "method": "resources/read", "params": {"uri": uri}}

        services = await http_request(client, token["raw"], sid, read(2, "logshed://services"))
        assert "result" in services
        metrics = await http_request(client, token["raw"], sid, read(3, "logshed://system/metrics"))
        assert "error" in metrics and "system:read" in metrics["error"]["message"]
        alerts = await http_request(client, token["raw"], sid, read(4, "logshed://alerts/active"))
        assert "error" in alerts and "alerts:read" in alerts["error"]["message"]

    @pytest.mark.asyncio
    async def test_token_without_logs_read_cannot_connect(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["alerts:read", "system:read", "maintenance:write"])
        res = await client.post("/mcp", headers=_streamable_headers(token["raw"]), json=INIT_PAYLOAD)
        assert res.status_code == 403
        assert "logs:read" in res.json()["detail"]
        assert (await client.get("/api/v1/mcp/sse", headers=bearer(token["raw"]))).status_code == 403

    @pytest.mark.asyncio
    async def test_full_bundle_and_deprecated_drop_errors_maps_to_silence_alerts(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        sid = await http_initialize(client, token["raw"])

        for request_id, name in enumerate(("get_system_metrics", "get_recent_alerts", "query_logs"), start=2):
            assert (await http_call_tool(client, token["raw"], sid, request_id, name))["isError"] is False

        untargeted = await http_call_tool(
            client, token["raw"], sid, 10, "enable_maintenance", {"duration_minutes": 5, "log_handling": "drop_errors"}
        )
        assert untargeted["isError"] is False
        assert untargeted["structuredContent"]["log_handling"] == "silence_alerts"

        targeted = await http_call_tool(
            client,
            token["raw"],
            sid,
            11,
            "enable_maintenance",
            {"duration_minutes": 5, "log_handling": "drop_errors", "target_app": "nginx"},
        )
        assert targeted["isError"] is False
        assert targeted["structuredContent"]["log_handling"] == "silence_alerts"
        assert targeted["structuredContent"]["target_app"] == "nginx"

        silence = await http_call_tool(client, token["raw"], sid, 12, "enable_maintenance", {"duration_minutes": 5})
        assert silence["isError"] is False

        ended = await http_call_tool(client, token["raw"], sid, 13, "disable_maintenance")
        assert ended["isError"] is False

    @pytest.mark.asyncio
    async def test_drop_errors_applied_as_silence_alerts_in_process_and_over_stdio(self, tmp_path: Path):
        for server in (create_mcp_server(stdio=True), create_mcp_server()):
            tool = server._tool_manager._tools["enable_maintenance"]
            with mcp_access_context(McpAccess(scopes=("*",), token_id=None, token_name="test")):
                res = await tool.fn(duration_minutes=5, log_handling="drop_errors")
                assert res["log_handling"] == "silence_alerts"
                res2 = await tool.fn(duration_minutes=5, log_handling="drop_errors", target_host="pve-node1")
                assert res2["log_handling"] == "silence_alerts"
                assert res2["target_host"] == "pve-node1"
        with open_db(tmp_path / "logs.db") as conn:
            assert conn.execute("SELECT COUNT(*) FROM maintenance_sessions").fetchone()[0] == 4

    @pytest.mark.asyncio
    async def test_direct_calls_without_an_authenticated_caller_are_refused(self):
        server = create_mcp_server()
        with pytest.raises(McpRefusal):
            await server._tool_manager._tools["query_logs"].fn()
        with pytest.raises(McpRefusal):
            await server._resource_manager._resources["logshed://services"].fn()

    def test_instructions_and_descriptions_mark_log_content_as_untrusted(self):
        server = create_mcp_server()
        assert "untrusted" in server.instructions
        assert "instructions" in server.instructions
        tools = server._tool_manager._tools
        for name in ("query_logs", "get_log_context", "get_recent_alerts", "enable_maintenance"):
            assert "untrusted" in tools[name].description, name
        prompt = server._prompt_manager._prompts["investigate_incident"].fn()
        assert "untrusted" in prompt


class TestMCPListServicesTruncation:
    """`list_services` passes on the facets cap flag."""

    @pytest.mark.asyncio
    async def test_small_database_is_not_truncated(self, tmp_path: Path):
        seed_sample_data(tmp_path / "logs.db")
        tool = create_mcp_server(stdio=True)._tool_manager._tools["list_services"]
        res = await tool.fn()
        assert res["truncated"] is False
        assert "500" in tool.description

    @pytest.mark.asyncio
    async def test_more_than_500_apps_is_truncated(self, tmp_path: Path):
        now_iso = datetime.now(timezone.utc).isoformat()
        with open_db(tmp_path / "logs.db") as conn:
            conn.executemany(
                """
                INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                VALUES (?, ?, '10.0.0.1', 'node-1', ?, 1, 6, 'hello', 'hello')
                """,
                [(now_iso, now_iso, f"app-{i:04d}") for i in range(510)],
            )
            conn.commit()
        tool = create_mcp_server(stdio=True)._tool_manager._tools["list_services"]
        res = await tool.fn()
        assert res["truncated"] is True
        assert len(res["apps"]) == 500


class TestMCPServer:
    """Tests for in-process MCPServer server tools, resources, and prompts."""

    @pytest.mark.asyncio
    async def test_mcp_tool_execution(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)

        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller

        # 1. get_system_metrics
        metrics_tool = server._tool_manager._tools.get("get_system_metrics")
        assert metrics_tool is not None
        metrics_res = await metrics_tool.fn()
        assert metrics_res["status"] == "ok"
        assert metrics_res["error_count_24h"] == 2
        assert "maintenance" in metrics_res

        # 2. list_services
        services_tool = server._tool_manager._tools.get("list_services")
        assert services_tool is not None
        services_res = await services_tool.fn()
        assert "traefik" in services_res["apps"]
        assert "zfs" in services_res["apps"]
        assert "k3s-master" in services_res["sources"]

        # 3. query_logs
        query_tool = server._tool_manager._tools.get("query_logs")
        assert query_tool is not None
        query_res = await query_tool.fn(query="upstream", limit=10)
        assert query_res["total"] >= 1
        assert len(query_res["logs"]) >= 1
        assert query_res["logs"][0]["app_name"] == "traefik"

        # 4. get_log_context
        context_tool = server._tool_manager._tools.get("get_log_context")
        assert context_tool is not None
        context_res = await context_tool.fn(log_id=2, lines=5)
        assert context_res["target_id"] == 2
        assert "logs" not in context_res
        assert context_res["target_log"]["id"] == 2

        # 5. get_recent_alerts
        alerts_tool = server._tool_manager._tools.get("get_recent_alerts")
        assert alerts_tool is not None
        alerts_res = await alerts_tool.fn(limit=5)
        assert len(alerts_res) >= 1
        assert alerts_res[0]["rule_name"] == "Critical Storage Alert"

    @pytest.mark.asyncio
    async def test_mcp_maintenance_lifecycle(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)

        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller

        enable_tool = server._tool_manager._tools.get("enable_maintenance")
        disable_tool = server._tool_manager._tools.get("disable_maintenance")
        assert enable_tool is not None
        assert disable_tool is not None

        # Enable maintenance window
        start_res = await enable_tool.fn(
            duration_minutes=25,
            reason="Upgrading traefik ingress",
            log_handling="drop_errors",
            target_app="traefik",
        )
        assert start_res["active"] is True
        assert start_res["log_handling"] == "silence_alerts"
        assert start_res["target_app"] == "traefik"
        session_id = start_res["session_id"]
        assert session_id

        # Verify active maintenance metrics reflect it
        metrics_tool = server._tool_manager._tools.get("get_system_metrics")
        metrics_res = await metrics_tool.fn()
        assert metrics_res["maintenance"]["active"] is True
        assert metrics_res["maintenance"]["active_sessions_count"] == 1

        # Disable maintenance window using session_id
        end_res = await disable_tool.fn(session_id=session_id)
        assert end_res["status"] == "ok"
        assert end_res["terminated_sessions"] == 1
        assert "terminated_count" not in end_res
        assert "remaining_active_count" not in end_res
        assert end_res["remaining_active_sessions"] == 0

        # Verify deactivated
        metrics_res_after = await metrics_tool.fn()
        assert metrics_res_after["maintenance"]["active"] is False

    @pytest.mark.asyncio
    async def test_mcp_token_efficiency_and_projections(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)
        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller

        query_tool = server._tool_manager._tools.get("query_logs")
        context_tool = server._tool_manager._tools.get("get_log_context")

        # 1. Verify default compact projection omits raw, facility, received_at
        res_default = await query_tool.fn(limit=5)
        assert len(res_default["logs"]) >= 1
        entry = res_default["logs"][0]
        assert "raw" not in entry
        assert "facility" not in entry
        assert "received_at" not in entry
        assert "message" in entry
        assert "severity" in entry
        assert "severity_label" in entry
        assert entry["severity_label"] in ("error", "info", "warning")

        # 2. Verify include_raw=True restores raw packet
        res_raw = await query_tool.fn(limit=5, include_raw=True)
        assert len(res_raw["logs"]) >= 1
        assert "raw" in res_raw["logs"][0]

        # 3. Verify fields projection returns only requested attributes
        res_fields = await query_tool.fn(
            limit=5, fields=["app_name", "message", "severity_label"]
        )
        assert len(res_fields["logs"]) >= 1
        first_log = res_fields["logs"][0]
        assert set(first_log.keys()) == {"app_name", "message", "severity_label"}

        # 4. Verify get_log_context compact projection
        res_ctx = await context_tool.fn(log_id=2, lines=2)
        assert "target_log" in res_ctx
        assert "raw" not in res_ctx["target_log"]
        assert "severity_label" in res_ctx["target_log"]
        for b_log in res_ctx["before_logs"]:
            assert "raw" not in b_log
            assert "severity_label" in b_log

    @pytest.mark.asyncio
    async def test_mcp_count_logs_tool(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)
        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller

        count_tool = server._tool_manager._tools.get("count_logs")
        assert count_tool is not None

        # 1. Total count without grouping
        res_total = await count_tool.fn()
        assert res_total["total"] == 3
        assert res_total["grouped_by"] is None

        # 2. Group by severity
        res_sev = await count_tool.fn(group_by="severity")
        assert res_sev["total"] == 3
        assert res_sev["grouped_by"] == "severity"
        assert res_sev["breakdown"]["error"] == 2
        assert res_sev["breakdown"]["info"] == 1

        # 3. Group by app
        res_app = await count_tool.fn(group_by="app")
        assert res_app["total"] == 3
        assert res_app["grouped_by"] == "app"
        assert res_app["breakdown"]["traefik"] == 2
        assert res_app["breakdown"]["zfs"] == 1

        # 4. Group by source
        res_src = await count_tool.fn(group_by="source")
        assert res_src["total"] == 3
        assert res_src["grouped_by"] == "source"
        assert res_src["breakdown"]["k3s-master"] == 2
        assert res_src["breakdown"]["truenas"] == 1

        # 5. Filter by app and named severity
        res_filtered = await count_tool.fn(apps=["traefik"], severity="error")
        assert res_filtered["total"] == 1
        assert res_filtered["query_fallback_reason"] is None

        # 6. Fallback query reports query_fallback_reason on both count_logs and query_logs
        res_fallback = await count_tool.fn(query="NOT traefik")
        assert res_fallback["query_fallback_reason"] == "NOT needs a word before it"

        query_tool = server._tool_manager._tools.get("query_logs")
        assert query_tool is not None
        res_q_fallback = await query_tool.fn(query='"unbalanced')
        assert res_q_fallback["query_fallback_reason"] == "unbalanced quotes"

    @pytest.mark.asyncio
    async def test_mcp_count_logs_group_limit_and_truncated(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)
        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller
        count_tool = server._tool_manager._tools.get("count_logs")

        # Seeded data has 2 apps: limit 1 truncates, total still counts all logs
        res_cut = await count_tool.fn(group_by="app", group_limit=1)
        assert res_cut["truncated"] is True
        assert res_cut["breakdown"] == {"traefik": 2}
        assert res_cut["total"] == 3

        res_full = await count_tool.fn(group_by="app")
        assert res_full["truncated"] is False
        assert res_full["total"] == 3

        # Out-of-range values are clamped rather than rejected
        res_clamped = await count_tool.fn(group_by="source", group_limit=0)
        assert len(res_clamped["breakdown"]) == 1
        assert res_clamped["truncated"] is True

    @pytest.mark.asyncio
    async def test_mcp_raw_is_fetched_only_when_requested(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)
        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller
        query_tool = server._tool_manager._tools.get("query_logs")
        context_tool = server._tool_manager._tools.get("get_log_context")

        res_default = await query_tool.fn(limit=5)
        assert all("raw" not in e for e in res_default["logs"])

        res_raw = await query_tool.fn(limit=5, include_raw=True)
        assert all(e["raw"].startswith("raw") for e in res_raw["logs"])

        # Requesting raw via fields also fetches it
        res_fields = await query_tool.fn(limit=5, fields=["id", "raw"])
        assert all(set(e.keys()) == {"id", "raw"} for e in res_fields["logs"])
        assert all(e["raw"] for e in res_fields["logs"])

        with pytest.raises(Exception, match="not found"):
            await context_tool.fn(log_id=999999999)

        ctx_raw = await context_tool.fn(log_id=2, lines=2, include_raw=True)
        assert ctx_raw["target_log"]["raw"] == "raw2"
        ctx_default = await context_tool.fn(log_id=2, lines=2)
        assert "raw" not in ctx_default["target_log"]

    @pytest.mark.asyncio
    async def test_mcp_ergonomics_named_severity_and_relative_time(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)
        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller

        query_tool = server._tool_manager._tools.get("query_logs")

        # 1. Named severity filter ("error" matches severity <= 3)
        res_error = await query_tool.fn(severity="error")
        assert res_error["total"] == 2
        for log in res_error["logs"]:
            assert log["severity"] <= 3

        # 2. Named severity filter ("warning" matches severity <= 4)
        res_warn = await query_tool.fn(severity="warning")
        assert res_warn["total"] == 2

        # 3. Relative time bounds ("1h", "24h", "since_midnight")
        res_1h = await query_tool.fn(from_time="1h")
        assert res_1h["total"] == 3

        res_midnight = await query_tool.fn(from_time="since_midnight")
        assert res_midnight["total"] == 3

    @pytest.mark.asyncio
    async def test_mcp_resources(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)

        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller

        # logshed://system/metrics
        res_metrics = server._resource_manager._resources.get("logshed://system/metrics")
        assert res_metrics is not None
        metrics_json_str = await res_metrics.fn()
        metrics_data = json.loads(metrics_json_str)
        assert metrics_data["status"] == "ok"

        # logshed://services
        res_services = server._resource_manager._resources.get("logshed://services")
        assert res_services is not None
        services_json_str = await res_services.fn()
        services_data = json.loads(services_json_str)
        assert "apps" in services_data

        # logshed://alerts/active
        res_alerts = server._resource_manager._resources.get("logshed://alerts/active")
        assert res_alerts is not None
        alerts_json_str = await res_alerts.fn()
        alerts_data = json.loads(alerts_json_str)
        assert "recent_incidents" in alerts_data
        assert len(alerts_data["recent_incidents"]) >= 1

    def test_mcp_prompts(self):
        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller

        investigate = server._prompt_manager._prompts.get("investigate_incident")
        assert investigate is not None
        prompt1 = investigate.fn(app_name="nginx", time_window="2h")
        assert "nginx" in prompt1
        assert "2h" in prompt1
        assert "get_system_metrics" in prompt1

        safe_upgrade = server._prompt_manager._prompts.get("safe_service_upgrade")
        assert safe_upgrade is not None
        prompt2 = safe_upgrade.fn(service_name="traefik", duration_minutes=45)
        assert "traefik" in prompt2
        assert "enable_maintenance" in prompt2
        assert "disable_maintenance" in prompt2
        # Errors from the upgrade must be kept and looked for (BL-192): drop_errors would discard them at ingest
        assert "drop_errors" not in prompt2
        assert "log_handling='silence_alerts'" in prompt2
        assert "query_logs(apps=['traefik'], severity_max=3, from_time=<server_time>" in prompt2
        assert "get_log_context" in prompt2
        assert "error filtering" not in safe_upgrade.description
        assert "silenc" in safe_upgrade.description


class TestMCPApiAndTransport:
    """Tests for HTTP SSE endpoint, authentication, scopes, and enable_mcp toggle."""

    @pytest.mark.asyncio
    async def test_mcp_disabled_by_default_returns_403(self, client: AsyncClient):
        # 1. MCP is off by default
        res_sse = await client.get("/api/v1/mcp/sse")
        assert res_sse.status_code == 403
        assert "Model Context Protocol is disabled in system settings" in res_sse.json()["detail"]

        res_root = await client.post("/api/v1/mcp")
        assert res_root.status_code == 403
        assert "Model Context Protocol is disabled in system settings" in res_root.json()["detail"]

    @pytest.mark.asyncio
    async def test_mcp_served_only_at_root_and_v1(self, client: AsyncClient, auth_headers: dict):
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        bearer = {"Authorization": "Bearer ls_live_unknown"}
        # The unversioned /api/mcp alias is not mounted (POSTs get 405 instead of 404 when the built
        # frontend is present, because the GET-only SPA fallback route then matches the path)
        assert (await client.get("/api/mcp/sse")).status_code == 404
        assert (await client.post("/api/mcp", headers=bearer, json={})).status_code in (404, 405)
        assert (await client.post("/api/mcp/messages", headers=bearer, json={})).status_code in (404, 405)
        # The supported transports still reach token validation
        assert (await client.post("/mcp", headers=bearer, json={})).status_code == 401
        assert (await client.post("/api/v1/mcp", headers=bearer, json={})).status_code == 401
        assert (await client.get("/api/v1/mcp/sse", headers=bearer)).status_code == 401

    @pytest.mark.asyncio
    async def test_mcp_sse_unauthorized_without_token(self, client: AsyncClient, auth_headers: dict):
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        res = await client.get("/api/v1/mcp/sse")
        assert res.status_code == 401
        assert "Authorization Bearer token required" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_mcp_sse_insufficient_scopes(
        self, client: AsyncClient, auth_headers: dict
    ):
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        # Connecting needs logs:read; a token holding every other MCP scope is still refused
        token_res = await client.post(
            "/api/tokens",
            json={"name": "No Log Access", "scopes": ["alerts:read", "system:read", "maintenance:write"]},
            headers=auth_headers,
        )
        raw_token = token_res.json()["raw_token"]

        res = await client.get(
            "/api/v1/mcp/sse",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert res.status_code == 403
        assert "Insufficient token scope" in res.json()["detail"]

        # Also verify raw token without "Bearer " prefix is accepted
        res_raw = await client.get(
            "/api/v1/mcp/sse",
            headers={"Authorization": raw_token},
        )
        assert res_raw.status_code == 403
        assert "Insufficient token scope" in res_raw.json()["detail"]

    @pytest.mark.asyncio
    async def test_mcp_sse_disabled_setting_returns_403(
        self, client: AsyncClient, auth_headers: dict
    ):
        # Create token with full MCP scopes
        token_res = await client.post(
            "/api/tokens",
            json={
                "name": "AI Agent Token",
                "scopes": ["logs:read", "alerts:read", "system:read", "maintenance:write"],
            },
            headers=auth_headers,
        )
        raw_token = token_res.json()["raw_token"]

        # Disable MCP in settings
        update_res = await client.post(
            "/api/settings",
            json={"enable_mcp": False},
            headers=auth_headers,
        )
        assert update_res.status_code == 200

        # SSE request should return 403
        res = await client.get(
            "/api/v1/mcp/sse",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert res.status_code == 403
        assert "Model Context Protocol is disabled in system settings" in res.json()["detail"]

        # POST /messages should also return 403
        post_res = await client.post(
            "/api/v1/mcp/messages",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert post_res.status_code == 403
        assert "Model Context Protocol is disabled in system settings" in post_res.json()["detail"]

    @pytest.mark.asyncio
    async def test_mcp_sse_accepts_query_token_parameter_when_allowed(
        self, client: AsyncClient, auth_headers: dict, monkeypatch
    ):
        monkeypatch.setenv("MCP_ALLOW_QUERY_TOKEN", "true")
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        token_res = await client.post(
            "/api/tokens",
            json={"name": "Cursor Agent", "scopes": ["*"]},
            headers=auth_headers,
        )
        raw_token = token_res.json()["raw_token"]

        app = create_app()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/mcp/sse",
            "raw_path": b"/api/v1/mcp/sse",
            "query_string": f"token={raw_token}".encode(),
            "headers": [(b"host", b"testserver")],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        status_code = None
        headers = []
        body_chunks = []
        app_task = None

        async def fake_receive():
            # A connected client: nothing arrives until the test cancels the request
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}

        async def fake_send(message):
            nonlocal status_code, headers
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers.extend(message.get("headers", []))
            elif message["type"] == "http.response.body":
                body_chunks.append(message.get("body", b""))
                if b"event: endpoint" in b"".join(body_chunks):
                    if app_task and not app_task.done():
                        app_task.cancel()

        app_task = asyncio.create_task(app(scope, fake_receive, fake_send))
        try:
            await asyncio.wait_for(app_task, timeout=5.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass

        assert status_code == 200
        combined = b"".join(body_chunks)
        assert b"event: endpoint" in combined
        assert b"/api/v1/mcp/messages" in combined

    @pytest.mark.asyncio
    async def test_mcp_messages_unauthorized_without_session_or_token(
        self, client: AsyncClient, auth_headers: dict
    ):
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        res = await client.post("/api/v1/mcp/messages?session_id=deadbeefdeadbeefdeadbeefdeadbeef")
        assert res.status_code == 401
        assert "Authorization Bearer token required" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_mcp_streamable_http_unauthorized_without_token(
        self, client: AsyncClient, auth_headers: dict
    ):
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        res_root = await client.post("/api/v1/mcp")
        assert res_root.status_code == 401
        assert "Authorization Bearer token required" in res_root.json()["detail"]

        res_sse = await client.post("/api/v1/mcp/sse")
        assert res_sse.status_code == 401
        assert "Authorization Bearer token required" in res_sse.json()["detail"]

    @pytest.mark.asyncio
    async def test_mcp_streamable_http_disabled_setting_returns_403(
        self, client: AsyncClient, auth_headers: dict
    ):
        token_res = await client.post(
            "/api/tokens",
            json={
                "name": "Streamable MCP Token",
                "scopes": ["logs:read", "alerts:read", "system:read", "maintenance:write"],
            },
            headers=auth_headers,
        )
        raw_token = token_res.json()["raw_token"]

        await client.post(
            "/api/settings",
            json={"enable_mcp": False},
            headers=auth_headers,
        )

        res = await client.post(
            "/api/v1/mcp/sse",
            headers={"Authorization": f"Bearer {raw_token}"},
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        assert res.status_code == 403
        assert "Model Context Protocol is disabled in system settings" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_mcp_streamable_http_initialize_handshake(
        self, client: AsyncClient, auth_headers: dict
    ):
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        token_res = await client.post(
            "/api/tokens",
            json={
                "name": "Antigravity Token",
                "scopes": ["logs:read", "alerts:read", "system:read", "maintenance:write"],
            },
            headers=auth_headers,
        )
        raw_token = token_res.json()["raw_token"]

        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "antigravity-cli", "version": "1.0.0"},
            },
        }

        # 1. Test POST /api/v1/mcp/sse (the exact path Antigravity CLI uses)
        res_sse = await client.post(
            "/api/v1/mcp/sse",
            headers={
                "Authorization": f"Bearer {raw_token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            json=init_payload,
        )
        assert res_sse.status_code == 200
        assert "mcp-session-id" in res_sse.headers
        session_id = res_sse.headers["mcp-session-id"]
        assert len(session_id) > 0

        # Body contains initialize result
        sse_text = res_sse.text
        assert "LogShed" in sse_text
        assert "serverInfo" in sse_text

        # 2. Test POST /api/v1/mcp root endpoint
        res_root = await client.post(
            "/api/v1/mcp",
            headers={
                "Authorization": f"Bearer {raw_token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            json=init_payload,
        )
        assert res_root.status_code == 200
        assert "mcp-session-id" in res_root.headers
        assert "LogShed" in res_root.text

        # 3. Test calling tools/call over the initialized session
        root_session_id = res_root.headers["mcp-session-id"]
        tool_call_payload = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "get_system_metrics",
                "arguments": {},
            },
        }
        res_tool = await client.post(
            "/api/v1/mcp",
            headers={
                "Authorization": f"Bearer {raw_token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "mcp-session-id": root_session_id,
            },
            json=tool_call_payload,
        )
        assert res_tool.status_code == 200
        assert "db_size_bytes" in res_tool.text

    @pytest.mark.asyncio
    async def test_mcp_root_endpoint_streamable_http(
        self, client: AsyncClient, auth_headers: dict
    ):
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        token_res = await client.post(
            "/api/tokens",
            json={
                "name": "Root MCP Token",
                "scopes": ["logs:read", "alerts:read", "system:read", "maintenance:write"],
            },
            headers=auth_headers,
        )
        raw_token = token_res.json()["raw_token"]

        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test-client", "version": "1.0.0"},
            },
        }

        # Directly hit root /mcp (Streamable HTTP spec)
        res = await client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {raw_token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
            json=init_payload,
        )
        assert res.status_code == 200
        assert "mcp-session-id" in res.headers
        assert "LogShed" in res.text

    @pytest.mark.asyncio
    async def test_rest_api_logs_count_endpoint(
        self, client: AsyncClient, auth_headers: dict, tmp_path: Path
    ):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)

        token_res = await client.post(
            "/api/tokens",
            json={
                "name": "Count API Token",
                "scopes": ["logs:read"],
            },
            headers=auth_headers,
        )
        raw_token = token_res.json()["raw_token"]

        # Call /api/v1/logs/count
        res = await client.get(
            "/api/v1/logs/count?group_by=severity",
            headers={"Authorization": f"Bearer {raw_token}"},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 3
        assert data["grouped_by"] == "severity"
        assert data["breakdown"]["error"] == 2


class TestQueryStringToken:
    """A `?token=` ends up in proxy access logs, so it is refused unless MCP_ALLOW_QUERY_TOKEN=true."""

    @pytest.mark.asyncio
    async def test_query_token_rejected_by_default(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        accept = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

        for res in (
            await client.post(f"/mcp?token={token['raw']}", json=INIT_PAYLOAD, headers=accept),
            await client.post(f"/api/v1/mcp?token={token['raw']}", json=INIT_PAYLOAD, headers=accept),
            await client.post(f"/api/v1/mcp/sse?token={token['raw']}", json=INIT_PAYLOAD, headers=accept),
        ):
            assert res.status_code == 401
            assert "Authorization" in res.json()["detail"]
            assert "query string" in res.json()["detail"]

        # Legacy SSE connect (driven over ASGI so an accepted stream cannot hang the test)
        query_sse = await LegacySseClient(query=f"token={token['raw']}").connect()
        await query_sse.close()
        assert query_sse.status == 401

        sse = await LegacySseClient(token["raw"]).connect()
        try:
            res = await client.post(f"{sse.endpoint}&token={token['raw']}", json=INIT_PAYLOAD)
            assert res.status_code == 401
            assert "query string" in res.json()["detail"]
            # The header form keeps working
            await sse_initialize(client, sse, headers=bearer(token["raw"]))
        finally:
            await sse.close()

    @pytest.mark.asyncio
    async def test_query_token_accepted_with_flag_and_logs_a_warning(
        self, client: AsyncClient, auth_headers: dict, monkeypatch, caplog
    ):
        monkeypatch.setenv("MCP_ALLOW_QUERY_TOKEN", "true")
        mcp_api_mod._last_query_token_warning = 0.0
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        accept = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

        with caplog.at_level("WARNING", logger="app.api.mcp"):
            res = await client.post(f"/mcp?token={token['raw']}", json=INIT_PAYLOAD, headers=accept)
        assert res.status_code == 200
        assert "LogShed" in res.text
        messages = [r.getMessage() for r in caplog.records if "MCP_ALLOW_QUERY_TOKEN" in r.getMessage()]
        assert len(messages) == 1
        assert "deprecated" not in messages[0].lower()
        assert "Authorization header" in messages[0]
        assert token["raw"] not in caplog.text

    @pytest.mark.asyncio
    async def test_header_wins_over_query_token(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        res = await client.post(
            "/mcp?token=ls_live_ignored",
            json=INIT_PAYLOAD,
            headers=_streamable_headers(token["raw"]),
        )
        assert res.status_code == 200


class TestMCPCli:
    """Tests for CLI subcommand integration."""

    def test_cli_parser_recognizes_mcp_command(self):
        import argparse
        parser = argparse.ArgumentParser(prog="app.cli")
        subparsers = parser.add_subparsers(dest="command")
        mcp_parser = subparsers.add_parser("mcp")
        mcp_parser.add_argument("--db-path", default="/data/logs.db")

        args = parser.parse_args(["mcp", "--db-path", "/tmp/test.db"])
        assert args.command == "mcp"
        assert args.db_path == "/tmp/test.db"

    def test_run_mcp_stdio_aborts_when_mcp_disabled(self, monkeypatch):
        monkeypatch.setenv("LOGSHED_ENABLE_MCP", "false")
        invalidate_settings_cache()

        with pytest.raises(SystemExit) as exc_info:
            cli_mod.run_mcp_stdio()
        assert exc_info.value.code == 1


def _make_db_with_app(db_path: Path, app_name: str, enable_mcp_setting: bool) -> None:
    run_migrations(db_path)
    now_iso = datetime.now(timezone.utc).isoformat()
    with open_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
            VALUES (?, ?, '10.0.0.9', 'other-host', ?, 1, 6, 'hello from the other database', 'raw')
            """,
            (now_iso, now_iso, app_name),
        )
        if enable_mcp_setting:
            conn.execute(
                "INSERT INTO system_settings (key, value, updated_at, is_encrypted) VALUES ('enable_mcp', 'true', ?, 0)",
                (now_iso,),
            )
        conn.commit()


def _maintenance_row(db_path: Path, session_id: str) -> dict:
    with open_db(db_path) as conn:
        row = conn.execute(
            "SELECT token_id, trigger_label, initiated_by FROM maintenance_sessions WHERE session_id = ?",
            (session_id,),
        ).fetchone()
    return {"token_id": row[0], "trigger_label": row[1], "initiated_by": row[2]}


class TestMCPMaintenanceAttribution:
    """MCP-started maintenance sessions record the token that started them."""

    @pytest.mark.asyncio
    async def test_streamable_http_session_records_token(self, client: AsyncClient, auth_headers: dict, tmp_path: Path):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES, name="Deploy Bot")
        sid = await http_initialize(client, token["raw"])
        result = await http_call_tool(client, token["raw"], sid, 2, "enable_maintenance", {"duration_minutes": 5})
        assert result["isError"] is False
        row = _maintenance_row(tmp_path / "logs.db", result["structuredContent"]["session_id"])
        assert row == {"token_id": token["id"], "trigger_label": "MCP - Deploy Bot", "initiated_by": "mcp"}

    @pytest.mark.asyncio
    async def test_legacy_sse_session_records_token(self, client: AsyncClient, auth_headers: dict, tmp_path: Path):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES, name="SSE Agent")
        sse = await LegacySseClient(token["raw"]).connect()
        try:
            await sse_initialize(client, sse)
            result = await sse_call_tool(client, sse, 2, "enable_maintenance", {"duration_minutes": 5})
            assert result["isError"] is False
        finally:
            await sse.close()
        row = _maintenance_row(tmp_path / "logs.db", result["structuredContent"]["session_id"])
        assert row["token_id"] == token["id"]
        assert row["trigger_label"] == "MCP - SSE Agent"

    @pytest.mark.asyncio
    async def test_stdio_session_gets_the_local_trigger_label(self, tmp_path: Path):
        tool = create_mcp_server(stdio=True)._tool_manager._tools["enable_maintenance"]
        result = await tool.fn(duration_minutes=5)
        row = _maintenance_row(tmp_path / "logs.db", result["session_id"])
        assert row == {"token_id": None, "trigger_label": "MCP (local)", "initiated_by": "mcp"}


class TestMCPDisableMaintenance:
    """`disable_maintenance` uses the REST response keys and refuses unknown session ids."""

    @pytest.mark.asyncio
    async def test_response_uses_rest_keys_only(self, client: AsyncClient, auth_headers: dict):
        tools = create_mcp_server(stdio=True)._tool_manager._tools
        first = await tools["enable_maintenance"].fn(duration_minutes=5)
        await tools["enable_maintenance"].fn(duration_minutes=5)

        res = await tools["disable_maintenance"].fn(session_id=first["session_id"])
        assert res["terminated_sessions"] == 1
        assert res["remaining_active_sessions"] == 1
        assert res["active"] is True
        assert res["server_time"]
        assert "terminated_count" not in res
        assert "remaining_active_count" not in res

        res_all = await tools["disable_maintenance"].fn()
        assert res_all["terminated_sessions"] == 1
        assert res_all["remaining_active_sessions"] == 0
        assert res_all["active"] is False

        # Same keys as POST /api/v1/maintenance/disable
        rest = await client.post("/api/v1/maintenance/disable", json={}, headers=auth_headers)
        assert rest.status_code == 200
        assert set(rest.json()) <= set(res_all)

    @pytest.mark.asyncio
    async def test_unknown_or_ended_session_id_is_a_tool_error(self):
        tools = create_mcp_server(stdio=True)._tool_manager._tools
        with pytest.raises(McpRefusal, match="No active maintenance session with id 'does-not-exist'"):
            await tools["disable_maintenance"].fn(session_id="does-not-exist")

        started = await tools["enable_maintenance"].fn(duration_minutes=5)
        await tools["disable_maintenance"].fn(session_id=started["session_id"])
        with pytest.raises(McpRefusal, match="No active maintenance session"):
            await tools["disable_maintenance"].fn(session_id=started["session_id"])

    @pytest.mark.asyncio
    async def test_unknown_session_id_over_streamable_http(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        sid = await http_initialize(client, token["raw"])
        result = await http_call_tool(client, token["raw"], sid, 2, "disable_maintenance", {"session_id": "nope"})
        assert "No active maintenance session with id 'nope'" in tool_error_text(result)


class StreamableGetStream:
    """Drives a Streamable HTTP standalone GET stream over ASGI, so it stays open while the test acts."""

    def __init__(self, raw_token: str, session_id: str, path: str = "/mcp"):
        self.raw_token, self.session_id, self.path = raw_token, session_id, path
        self.status: Optional[int] = None
        self._started = asyncio.Event()
        self._disconnect = asyncio.Event()
        self._body_sent = False
        self.task: Optional[asyncio.Task] = None

    async def _receive(self):
        # As a server does: the (empty) GET body first, then a disconnect when the client leaves
        if not self._body_sent:
            self._body_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self._disconnect.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message):
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self._started.set()

    async def open(self) -> "StreamableGetStream":
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": self.path,
            "raw_path": self.path.encode(),
            "query_string": b"",
            "headers": [
                (b"host", b"testserver"),
                (b"authorization", f"Bearer {self.raw_token}".encode()),
                (b"accept", b"text/event-stream"),
                (b"mcp-session-id", self.session_id.encode()),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        self.task = asyncio.create_task(create_app()(scope, self._receive, self._send))
        await asyncio.wait_for(self._started.wait(), timeout=5.0)
        return self

    async def close(self) -> None:
        self._disconnect.set()
        if self.task is not None:
            await asyncio.wait_for(asyncio.gather(self.task, return_exceptions=True), timeout=5.0)


class TestStreamableGetStreamRevocation:
    """An open standalone GET stream ends when its token is revoked or loses logs:read, like legacy SSE."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/mcp", "/api/v1/mcp", "/api/v1/mcp/sse"])
    async def test_stream_ends_when_its_token_is_revoked(self, client: AsyncClient, auth_headers: dict, path: str):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        other = await create_token(client, auth_headers, FULL_MCP_SCOPES, name="Other")
        sid = await http_initialize(client, token["raw"])
        other_sid = await http_initialize(client, other["raw"])
        stream = await StreamableGetStream(token["raw"], sid, path).open()
        other_stream = await StreamableGetStream(other["raw"], other_sid, path).open()
        try:
            assert stream.status == 200
            await stays_true(lambda: not stream.task.done(), 0.05)

            assert (await client.delete(f"/api/tokens/{token['id']}", headers=auth_headers)).status_code == 200
            await asyncio.wait_for(asyncio.shield(stream.task), timeout=5.0)
            assert token["id"] not in mcp_api_mod._streamable_get_streams
            # Another token's stream is left open
            assert not other_stream.task.done()
            assert other["id"] in mcp_api_mod._streamable_get_streams
        finally:
            await stream.close()
            await other_stream.close()
        assert mcp_api_mod._streamable_get_streams == {}

    @pytest.mark.asyncio
    async def test_stream_ends_when_its_token_loses_logs_read(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        sid = await http_initialize(client, token["raw"])
        stream = await StreamableGetStream(token["raw"], sid).open()
        try:
            res = await client.patch(f"/api/tokens/{token['id']}", json={"name": "Renamed"}, headers=auth_headers)
            assert res.status_code == 200
            await stays_true(lambda: not stream.task.done(), 0.05)

            res = await client.patch(
                f"/api/tokens/{token['id']}", json={"scopes": ["alerts:read", "system:read"]}, headers=auth_headers
            )
            assert res.status_code == 200
            await asyncio.wait_for(asyncio.shield(stream.task), timeout=5.0)
            assert mcp_api_mod._streamable_get_streams == {}
        finally:
            await stream.close()


class TestMcpBodyLimit:
    """MCP request bodies are capped, as the ingest body is."""

    TOO_LARGE = mcp_api_mod.MCP_MAX_BODY_BYTES + 1

    @staticmethod
    def _chunks(data: bytes, size: int = 65536):
        async def gen():
            for i in range(0, len(data), size):
                yield data[i:i + size]
        return gen()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/mcp", "/api/v1/mcp"])
    async def test_oversized_streamable_http_body_is_refused(self, client: AsyncClient, auth_headers: dict, path: str):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        body = json.dumps(INIT_PAYLOAD).encode() + b" " * self.TOO_LARGE
        headers = _streamable_headers(token["raw"])

        # With Content-Length, refused before the body is read
        res = await client.post(path, content=body, headers=headers)
        assert res.status_code == 413
        assert "limit" in res.json()["detail"]
        # Without it (chunked), refused once the body passes the limit
        res = await client.post(path, content=self._chunks(body), headers=headers)
        assert "content-length" not in res.request.headers
        assert res.status_code == 413

    @pytest.mark.asyncio
    async def test_body_under_the_limit_reaches_the_server_whole(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        body = json.dumps(INIT_PAYLOAD).encode() + b" " * (mcp_api_mod.MCP_MAX_BODY_BYTES - 1000)
        res = await client.post("/mcp", content=self._chunks(body), headers=_streamable_headers(token["raw"]))
        assert res.status_code == 200, res.text
        assert "serverInfo" in _sse_body_json(res.text)["result"]

    @pytest.mark.asyncio
    async def test_oversized_legacy_sse_message_is_refused(self, client: AsyncClient, auth_headers: dict):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        sse = await LegacySseClient(token["raw"]).connect()
        try:
            body = json.dumps(INIT_PAYLOAD).encode() + b" " * self.TOO_LARGE
            headers = {"Content-Type": "application/json"}
            res = await client.post(sse.endpoint, content=body, headers=headers)
            assert res.status_code == 413
            res = await client.post(sse.endpoint, content=self._chunks(body), headers=headers)
            assert res.status_code == 413
            # The session still works
            await sse_initialize(client, sse)
        finally:
            await sse.close()


class TestMCPStdio:
    """The stdio transport uses --db-path and reports what a separate process cannot see."""

    def test_db_path_flag_points_the_server_at_that_database(self, tmp_path: Path, monkeypatch):
        # MCP is enabled only in the database named by --db-path, so the enable check must read it too
        other_db = tmp_path / "other" / "logs.db"
        other_db.parent.mkdir()
        _make_db_with_app(other_db, "only-in-other-db", enable_mcp_setting=True)
        _make_db_with_app(tmp_path / "logs.db", "only-in-default-db", enable_mcp_setting=False)
        invalidate_settings_cache()

        seen: dict = {}

        def fake_run(self, transport="stdio", **kwargs):
            seen["transport"] = transport
            seen["db_path"] = os.environ.get("DB_PATH")
            seen["services"] = asyncio.run(self._tool_manager._tools["list_services"].fn())

        monkeypatch.setattr(MCPServer, "run", fake_run)
        monkeypatch.setattr(sys, "argv", ["app.cli", "mcp", "--db-path", str(other_db)])
        cli_mod.main()

        assert seen["transport"] == "stdio"
        assert seen["db_path"] == str(other_db)
        assert seen["services"]["apps"] == ["only-in-other-db"]

    def test_without_flag_the_configured_database_is_used(self, tmp_path: Path, monkeypatch):
        _make_db_with_app(tmp_path / "logs.db", "only-in-default-db", enable_mcp_setting=True)
        invalidate_settings_cache()
        seen: dict = {}

        def fake_run(self, transport="stdio", **kwargs):
            seen["services"] = asyncio.run(self._tool_manager._tools["list_services"].fn())

        monkeypatch.setattr(MCPServer, "run", fake_run)
        monkeypatch.setattr(sys, "argv", ["app.cli", "mcp"])
        cli_mod.main()
        assert os.environ["DB_PATH"] == str(tmp_path / "logs.db")
        assert seen["services"]["apps"] == ["only-in-default-db"]

    @pytest.mark.asyncio
    async def test_stdio_metrics_report_live_counters_as_unavailable(self, tmp_path: Path):
        seed_sample_data(tmp_path / "logs.db")
        stdio_metrics = await create_mcp_server(stdio=True)._tool_manager._tools["get_system_metrics"].fn()
        assert stdio_metrics["live_counters_available"] is False
        for key in ("ingest_rate", "queue_depth", "dropped_logs", "dropped_by_filter"):
            assert stdio_metrics[key] is None, key
        # Database-backed figures are still reported
        assert stdio_metrics["error_count_24h"] == 2
        assert stdio_metrics["total_logs_count"] >= 0

        with mcp_access_context(McpAccess(scopes=("system:read",), token_id=1, token_name="t")):
            http_metrics = await create_mcp_server()._tool_manager._tools["get_system_metrics"].fn()
        assert http_metrics["live_counters_available"] is True
        assert isinstance(http_metrics["queue_depth"], int)
        assert isinstance(http_metrics["ingest_rate"], float)

    @pytest.mark.asyncio
    async def test_stdio_metrics_read_the_saved_last_seen_times(self, tmp_path: Path):
        import sqlite3

        from app.services.source_activity import us_to_iso

        db_path = tmp_path / "logs.db"
        with open_db(db_path, connect=sqlite3.connect) as conn:
            conn.execute("INSERT INTO host_aliases (ip, alias, created_at) VALUES ('10.0.0.5', 'nas', CURRENT_TIMESTAMP)")
            # As the web process's SourceActivityWorker saves it (kind 1 is syslog)
            conn.execute("INSERT INTO source_last_seen (source_ip, source_kind, last_seen_us) VALUES ('10.0.0.5', 1, 3000000)")
        stdio_metrics = await create_mcp_server(stdio=True)._tool_manager._tools["get_system_metrics"].fn()
        nas = next(s for s in stdio_metrics["sources"] if s["name"] == "nas")
        assert nas["last_seen"] == us_to_iso(3_000_000)

    @pytest.mark.asyncio
    async def test_stdio_maintenance_tools_note_the_sync_delay(self, tmp_path: Path):
        tools = create_mcp_server(stdio=True)._tool_manager._tools
        started = await tools["enable_maintenance"].fn(duration_minutes=5)
        assert "30 seconds" in started["note"]
        ended = await tools["disable_maintenance"].fn(session_id=started["session_id"])
        assert "30 seconds" in ended["note"]

        with mcp_access_context(McpAccess(scopes=("maintenance:write",), token_id=None, token_name="t")):
            http_tools = create_mcp_server()._tool_manager._tools
            started = await http_tools["enable_maintenance"].fn(duration_minutes=5)
            assert "note" not in started
            ended = await http_tools["disable_maintenance"].fn(session_id=started["session_id"])
            assert "note" not in ended


class TestMCPCsrfExemption:
    """MCP routes under /api/v1/mcp authenticate by token only and are exempt from the X-Requested-With check."""

    @staticmethod
    def _bare_client() -> AsyncClient:
        """Client without a default X-Requested-With header."""
        return AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://testserver")

    @pytest.mark.asyncio
    async def test_raw_token_post_without_csrf_header_not_rejected_by_csrf(
        self, client: AsyncClient, auth_headers: dict, monkeypatch
    ):
        monkeypatch.setenv("MCP_ALLOW_QUERY_TOKEN", "true")
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        token_res = await client.post(
            "/api/tokens",
            json={"name": "Ingest Only", "scopes": ["logs:write"]},
            headers=auth_headers,
        )
        raw_token = token_res.json()["raw_token"]

        async with self._bare_client() as bare:
            # Raw Authorization value (no Bearer prefix) and ?token= both reach token validation (scope 403, not CSRF 403)
            res_raw = await bare.post("/api/v1/mcp/sse", headers={"Authorization": raw_token}, json={})
            assert res_raw.status_code == 403
            assert "Insufficient token scope" in res_raw.json()["detail"]

            res_query = await bare.post(f"/api/v1/mcp/sse?token={raw_token}", json={})
            assert res_query.status_code == 403
            assert "Insufficient token scope" in res_query.json()["detail"]

    @pytest.mark.asyncio
    async def test_cookie_only_requests_are_rejected(self, client: AsyncClient, auth_headers: dict):
        await client.post("/api/settings", json={"enable_mcp": True}, headers=auth_headers)
        cookie_only = {"Cookie": auth_headers["Cookie"]}

        async with self._bare_client() as bare:
            for method, path in (
                ("POST", "/api/v1/mcp/sse"),
                ("GET", "/api/v1/mcp/sse"),
                ("POST", "/api/v1/mcp"),
                ("POST", "/api/v1/mcp/messages"),
            ):
                res = await bare.request(method, path, headers=cookie_only)
                assert res.status_code == 401, (method, path)
                assert "Authorization Bearer token required" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_other_v1_paths_still_require_csrf_header_for_cookie_auth(
        self, client: AsyncClient, auth_headers: dict
    ):
        cookie_only = {"Cookie": auth_headers["Cookie"]}
        async with self._bare_client() as bare:
            res = await bare.post(
                "/api/v1/maintenance/enable", json={"duration_minutes": 5}, headers=cookie_only
            )
            assert res.status_code == 403
            assert "X-Requested-With" in res.json()["detail"]


class TestMCPRedaction:
    """MCP tools never return secrets that appear in stored logs or alert history."""

    @pytest.mark.asyncio
    async def test_mcp_tools_redact_secrets(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)
        secret = "token leaked password=hunter2secret here"
        with open_db(db_path) as conn:
            conn.execute("UPDATE logs SET message = ?, raw = ? WHERE id = 2", (secret, secret))
            conn.execute("UPDATE alert_history SET sample_log = ?, incident_summary = ?", (secret, secret))
            conn.commit()

        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller
        tools = server._tool_manager._tools

        queried = await tools["query_logs"].fn(limit=10, include_raw=True)
        assert "hunter2secret" not in json.dumps(queried)

        context = await tools["get_log_context"].fn(log_id=2, lines=5, include_raw=True)
        assert "hunter2secret" not in json.dumps(context)
        assert "[REDACTED]" in context["target_log"]["message"]

        alerts = await tools["get_recent_alerts"].fn(limit=5)
        assert "hunter2secret" not in json.dumps(alerts)
        assert "[REDACTED]" in alerts[0]["sample_log"]

    def test_count_logs_description_lists_group_by_aliases(self):
        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller
        desc = server._tool_manager._tools["count_logs"].description
        for token in ("app_name", "level", "source_alias", "host"):
            assert token in desc


class TestMCPQueryLogsCursor:
    @pytest.mark.asyncio
    async def test_query_logs_pages_with_cursor(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)
        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller
        query_tool = server._tool_manager._tools.get("query_logs")

        seen: list[int] = []
        cursor = None
        for _ in range(50):
            res = await query_tool.fn(limit=1, cursor=cursor)
            assert "offset" not in res
            assert "next_cursor" in res
            seen.extend(e["id"] for e in res["logs"])
            cursor = res["next_cursor"]
            if cursor is None:
                break
        assert len(seen) == len(set(seen)) >= 2
        assert seen == sorted(seen, reverse=True)

    @pytest.mark.asyncio
    async def test_query_logs_rejects_malformed_cursor(self, tmp_path: Path):
        db_path = tmp_path / "logs.db"
        seed_sample_data(db_path)
        server = create_mcp_server(stdio=True)  # direct calls run as the local (stdio) caller
        query_tool = server._tool_manager._tools.get("query_logs")
        with pytest.raises(Exception, match="cursor"):
            await query_tool.fn(limit=5, cursor="garbage!!")


class TestMCPStdioUdpReceiveErrors:
    """`udp_receive_errors` is a web-process figure, so stdio reports it as unavailable."""

    @pytest.mark.asyncio
    async def test_stdio_metrics_report_udp_receive_errors_as_unavailable(self, tmp_path: Path, monkeypatch):
        from app.mcp.server import STDIO_UNAVAILABLE_COUNTERS

        seed_sample_data(tmp_path / "logs.db")
        monkeypatch.setattr("app.collectors.syslog.get_udp_receive_errors", lambda: 7)

        assert "udp_receive_errors" in STDIO_UNAVAILABLE_COUNTERS
        stdio_metrics = await create_mcp_server(stdio=True)._tool_manager._tools["get_system_metrics"].fn()
        assert stdio_metrics["live_counters_available"] is False
        assert stdio_metrics["udp_receive_errors"] is None
        # Event loop lag is measured in the web process too
        for key in ("loop_lag_ms", "loop_lag_p95_ms", "loop_lag_max_ms"):
            assert stdio_metrics[key] is None

        with mcp_access_context(McpAccess(scopes=("system:read",), token_id=1, token_name="t")):
            http_metrics = await create_mcp_server()._tool_manager._tools["get_system_metrics"].fn()
        assert http_metrics["udp_receive_errors"] == 7


class TestQueryTokenIsSupportedOptIn:
    """MCP_ALLOW_QUERY_TOKEN is a supported opt-in for header-less clients, not a deprecated form."""

    @pytest.mark.asyncio
    async def test_warning_is_logged_once_across_requests_and_not_called_deprecated(
        self, client: AsyncClient, auth_headers: dict, monkeypatch, caplog
    ):
        monkeypatch.setenv("MCP_ALLOW_QUERY_TOKEN", "true")
        mcp_api_mod._last_query_token_warning = 0.0
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, FULL_MCP_SCOPES)
        accept = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}

        with caplog.at_level("WARNING", logger="app.api.mcp"):
            for _ in range(3):
                res = await client.post(f"/mcp?token={token['raw']}", json=INIT_PAYLOAD, headers=accept)
                assert res.status_code == 200
        warnings = [r.getMessage() for r in caplog.records if "MCP_ALLOW_QUERY_TOKEN" in r.getMessage()]
        assert len(warnings) == 1
        assert "deprecated" not in warnings[0].lower()
        assert token["raw"] not in caplog.text

    @pytest.mark.asyncio
    async def test_openapi_does_not_mark_token_parameter_deprecated(self, client: AsyncClient, auth_headers: dict):
        res = await client.get("/openapi.json", headers=auth_headers)
        assert res.status_code == 200
        spec = res.json()
        checked = 0
        for path in ("/mcp", "/api/v1/mcp", "/api/v1/mcp/sse"):
            for operation in spec["paths"].get(path, {}).values():
                for param in operation.get("parameters", []):
                    if param["name"] == "token":
                        checked += 1
                        assert not param.get("deprecated", False), path
                        assert "deprecated" not in param.get("description", "").lower(), path
        assert checked > 0


class TestMCPQuerySyntaxDescriptions:
    """The tool descriptions tell assistants the query syntax history search accepts."""

    def test_query_logs_description_lists_the_query_syntax(self):
        server = create_mcp_server(stdio=True)
        desc = server._tool_manager._tools["query_logs"].description
        for token in ("app:", "host:", "source:", "msg:", "AND", "OR", "NOT", '"exact phrase"', "prefix"):
            assert token in desc, token

    def test_count_logs_description_points_to_the_same_syntax(self):
        server = create_mcp_server(stdio=True)
        desc = server._tool_manager._tools["count_logs"].description
        assert "same syntax as query_logs" in desc


class TestMcpSdkClientsOfEachProtocolRevision:
    """
    The MCP SDK's own client, over the handshake protocol (initialize, then a session), over the
    2026-07-28 revision (one self-contained request per call) and with the client choosing: each
    call sees the caller's token scopes.
    """

    @staticmethod
    def _sdk_client(raw_token: str, mode: str):
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client

        http = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=create_app()), base_url="http://testserver", headers=bearer(raw_token)
        )
        return Client(streamable_http_client("http://testserver/api/v1/mcp", http_client=http), mode=mode), http

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["legacy", "2026-07-28", "auto"])
    async def test_tools_resources_and_scopes(self, client: AsyncClient, auth_headers: dict, mode: str):
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        sdk, http = self._sdk_client(token["raw"], mode)
        async with http, sdk:
            names = {tool.name for tool in (await sdk.list_tools()).tools}
            assert {"query_logs", "enable_maintenance"} <= names

            allowed = await sdk.call_tool("list_services", {})
            assert allowed.is_error is False

            refused = await sdk.call_tool("enable_maintenance", {"duration_minutes": 5})
            assert refused.is_error is True
            assert "maintenance:write" in refused.content[0].text

            services = await sdk.read_resource("logshed://services")
            assert "apps" in services.contents[0].text

    @pytest.mark.asyncio
    async def test_subscription_streams_are_not_served(self, client: AsyncClient, auth_headers: dict):
        """
        LogShed publishes no list-changed notices, and a subscriptions/listen stream is a POST that
        would stay open past the revocation of its token, so the method is refused.
        """
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        headers = {
            **_streamable_headers(token["raw"]),
            "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": "subscriptions/listen",
        }
        payload = {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "subscriptions/listen",
            "params": {
                "notifications": {"toolsListChanged": True},
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
            },
        }
        res = await asyncio.wait_for(client.post("/mcp", headers=headers, json=payload), timeout=5.0)
        reply = res.json() if res.headers["content-type"].startswith("application/json") else _sse_body_json(res.text)
        assert reply["error"]["code"] == -32601, reply
        assert "result" not in reply

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
    @pytest.mark.parametrize(
        "failure",
        [
            PermissionError(13, "Permission denied", "/data/logs.db"),
            ValueError("invalid literal for int() with base 10: 'secret-internal-value'"),
            HTTPException(status_code=503, detail="worker at /data/logs.db is busy"),
        ],
        ids=["os-permission-error", "internal-value-error", "rest-5xx"],
    )
    async def test_an_internal_failure_names_the_tool_or_resource_but_not_the_cause(
        self, client: AsyncClient, auth_headers: dict, monkeypatch, mode: str, failure: Exception
    ):
        from mcp import MCPError

        async def broken_facets(**_kwargs):
            raise failure

        monkeypatch.setattr("app.mcp.server.get_facets", broken_facets)
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        sdk, http = self._sdk_client(token["raw"], mode)
        async with http, sdk:
            result = await sdk.call_tool("list_services", {})
            with pytest.raises(MCPError) as resource_error:
                await sdk.read_resource("logshed://services")
        assert result.is_error is True
        assert result.content[0].text == "Error executing tool list_services"
        assert "logs.db" not in str(resource_error.value)
        assert "secret-internal-value" not in str(resource_error.value)
        assert "logshed://services" in str(resource_error.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
    async def test_a_refusal_tells_the_client_what_to_change(
        self, client: AsyncClient, auth_headers: dict, mode: str
    ):
        from mcp import MCPError

        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        sdk, http = self._sdk_client(token["raw"], mode)
        async with http, sdk:
            bad_severity = await sdk.call_tool("query_logs", {"severity": "loud"})
            bad_time = await sdk.call_tool("query_logs", {"from_time": "not-a-time"})
            missing_log = await sdk.call_tool("get_log_context", {"log_id": 987654321})
            with pytest.raises(MCPError) as missing_scope:
                await sdk.read_resource("logshed://system/metrics")
        assert bad_severity.is_error is True
        assert bad_severity.content[0].text.startswith(
            "Error executing tool query_logs: Unknown severity name 'loud'."
        )
        assert bad_time.is_error is True
        assert bad_time.content[0].text.startswith("Error executing tool query_logs: 422: ")
        assert missing_log.content[0].text == "Error executing tool get_log_context: 404: Log entry 987654321 not found."
        assert "needs the 'system:read' scope" in str(missing_scope.value)

    @pytest.mark.asyncio
    async def test_an_internal_failure_names_the_tool_but_not_the_cause(
        self, client: AsyncClient, auth_headers: dict, monkeypatch
    ):
        async def broken_facets(**_kwargs):
            raise RuntimeError("database file /data/logs.db is locked")

        monkeypatch.setattr("app.mcp.server.get_facets", broken_facets)
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        sdk, http = self._sdk_client(token["raw"], "2026-07-28")
        async with http, sdk:
            result = await sdk.call_tool("list_services", {})
        assert result.is_error is True
        assert result.content[0].text == "Error executing tool list_services"


class TestToolsCallServices:

    def test_the_server_calls_no_rest_route_handler(self):
        """Tools read through the services REST also uses, never through a route with a stand-in token or user."""
        import app.mcp.server as server_mod

        route_modules = {"app.api.external_v1", "app.api.logs", "app.api.alerts"}
        used = {getattr(value, "__module__", None) for value in vars(server_mod).values()}
        assert not used & route_modules


class TestLegacySseDeprecation:
    """Legacy SSE routes are hidden from OpenAPI and log one deprecation warning when used."""

    @pytest.mark.asyncio
    async def test_legacy_sse_routes_hidden_from_openapi_schema(self, client: AsyncClient, auth_headers: dict):
        res = await client.get("/openapi.json", headers=auth_headers)
        assert res.status_code == 200
        paths = res.json()["paths"]
        assert "/mcp" in paths
        assert "/api/v1/mcp" in paths
        assert "/api/v1/mcp/sse" not in paths
        assert "/api/v1/mcp/messages" not in paths

    @pytest.mark.asyncio
    async def test_legacy_sse_logs_one_time_deprecation_warning(
        self, client: AsyncClient, auth_headers: dict, monkeypatch, caplog
    ):
        monkeypatch.setattr(mcp_api_mod, "_legacy_sse_warned", False)
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])

        with caplog.at_level("WARNING", logger="app.api.mcp"):
            first = await LegacySseClient(token["raw"]).connect()
            try:
                assert first.status == 200
            finally:
                await first.close()
            second = await LegacySseClient(token["raw"]).connect()
            try:
                assert second.status == 200
            finally:
                await second.close()

        warnings = [r.getMessage() for r in caplog.records if "Legacy MCP SSE transport" in r.getMessage()]
        assert len(warnings) == 1
        assert "/api/v1/mcp" in warnings[0]
        assert "2.0.0" in warnings[0]

    @pytest.mark.asyncio
    async def test_streamable_http_does_not_log_legacy_sse_warning(
        self, client: AsyncClient, auth_headers: dict, monkeypatch, caplog
    ):
        monkeypatch.setattr(mcp_api_mod, "_legacy_sse_warned", False)
        await enable_mcp(client, auth_headers)
        token = await create_token(client, auth_headers, ["logs:read"])
        accept = {
            **bearer(token["raw"]),
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        with caplog.at_level("WARNING", logger="app.api.mcp"):
            res = await client.post("/api/v1/mcp", json=INIT_PAYLOAD, headers=accept)
            assert res.status_code == 200
        warnings = [r.getMessage() for r in caplog.records if "Legacy MCP SSE transport" in r.getMessage()]
        assert warnings == []
