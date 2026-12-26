"""
Integration tests for LogShed Telemetry API and system operations:
GET /api/v1/system/metrics, GET /api/v1/system/version, error caching, alert_state sliding window, and operation cooldowns.
"""

from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import pipeline as pipeline_mod
from app.core.api_tokens import api_token_rate_limiter, _last_used_timestamps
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
from app.services.version_service import clear_version_cache
from app.version import APP_VERSION
from app.main import create_app
from app.services.drop_filter import init_drop_filter
from app.services.alert_evaluator import init_alert_evaluator
import app.services.system_metrics as metrics_mod
from tests.db_helpers import open_db, insert_logs_sql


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
    reset_operation_state()
    metrics_mod._cached_error_stats = None
    metrics_mod._cached_error_stats_time = 0.0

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
    api_token_rate_limiter.reset()
    _last_used_timestamps.clear()
    reset_operation_state()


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


@pytest_asyncio.fixture
async def full_token_headers(client: AsyncClient, auth_headers: dict):
    res = await client.post(
        "/api/tokens",
        json={"name": "Full Access Automation", "scopes": ["*"]},
        headers=auth_headers,
    )
    raw = res.json()["raw_token"]
    return {"Authorization": f"Bearer {raw}"}


class TestSystemMetricsApi:
    """Tests for GET /api/v1/system/metrics and system operations."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scopes, sees_text",
        [
            (["system:read"], False),
            (["system:*", "maintenance:write", "alerts:read"], False),
            (["system:read", "logs:write"], False),
            (["system:read", "logs:read"], True),
            (["system:read", "logs:*"], True),
            (["*"], True),
        ],
    )
    async def test_new_error_pattern_text_needs_logs_read(
        self, client: AsyncClient, auth_headers: dict, monkeypatch, scopes: list[str], sees_text: bool
    ):
        found = (3, [("nginx", "upstream <*> refused", "2026-12-26T10:00:00Z", 3)])
        monkeypatch.setattr(metrics_mod, "new_error_patterns", lambda conn: found)
        raw = (await client.post("/api/tokens", json={"name": "t", "scopes": scopes}, headers=auth_headers)).json()["raw_token"]
        res = await client.get("/api/v1/system/metrics", headers={"Authorization": f"Bearer {raw}"})
        assert res.status_code == 200
        assert res.json()["new_error_patterns"]["count"] == 3
        assert ("upstream" in res.text) is sees_text

    @pytest.mark.asyncio
    async def test_metrics_payload_structure(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path
    ):
        db_path = tmp_path / "logs.db"
        now_iso = datetime.now(timezone.utc).isoformat()

        # Seed sample logs: 3 recent errors (now), and 2 errors from 2 hours ago
        two_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        with open_db(db_path) as conn:
            for i in range(3):
                insert_logs_sql(conn, """
                    INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                    VALUES (?, ?, '192.168.1.50', 'compute-01', 'postgres', 1, 3, 'Fatal DB error', 'raw')
                    """,
                    (now_iso, now_iso),
                )
            for i in range(2):
                insert_logs_sql(conn, """
                    INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                    VALUES (?, ?, '192.168.1.50', 'compute-01', 'postgres', 1, 3, 'Old DB error', 'raw')
                    """,
                    (two_hours_ago, two_hours_ago),
                )
            conn.commit()

        res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res.status_code == 200
        data = res.json()

        assert data["status"] == "ok"
        assert "version" in data
        assert "instance_id" in data
        assert data["server_name"] == "LogShed"
        assert isinstance(data["ingest_rate"], (int, float))
        # 24h count includes both recent and 2h-old errors (5 total)
        assert data["error_count_24h"] == 5
        # 1h count strictly includes only recent errors (3 total), not 2h-old errors
        assert data["error_count_1h"] == 3

        # Breakdown
        breakdown = data["top_error_breakdown"]
        assert len(breakdown["top_apps"]) >= 1
        assert breakdown["top_apps"][0]["name"] == "postgres"
        assert breakdown["top_apps"][0]["count"] == 5

        # Storage & telemetry
        assert data["total_logs_count"] >= 5
        assert data["db_size_bytes"] > 0
        assert data["db_size_mb"] >= 0.0
        assert "maintenance" in data
        assert data["maintenance"]["active"] is False

    @pytest.mark.asyncio
    async def test_alert_state_sliding_window(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path
    ):
        db_path = tmp_path / "logs.db"
        # 1. Alert fired 2 hours ago (outside 15-minute sliding window)
        old_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                """
                INSERT INTO alert_history (rule_name, trigger_count, sample_log, incident_summary, ai_enrichment, triggered_at)
                VALUES ('Old Fired Rule', 1, 'error msg', 'old alert', 0, ?)
                """,
                (old_iso,),
            )
            conn.commit()

        res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res.status_code == 200
        state = res.json()["alert_state"]
        # Inactive because older than 15 minutes, but last_rule_name is retained
        assert state["active"] is False
        assert state["recent_firing_count"] == 0
        assert state["last_rule_name"] == "Old Fired Rule"

        # 2. Add an alert fired 5 minutes ago and an alert fired 1 minute ago
        five_min_ago = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        one_min_ago = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                """
                INSERT INTO alert_history (rule_name, trigger_count, sample_log, incident_summary, ai_enrichment, triggered_at)
                VALUES ('Earlier Rule', 3, 'earlier msg', 'earlier alert', 0, ?)
                """,
                (five_min_ago,),
            )
            conn.execute(
                """
                INSERT INTO alert_history (rule_name, trigger_count, sample_log, incident_summary, ai_enrichment, triggered_at)
                VALUES ('Latest Rule', 5, 'latest msg', 'latest alert', 0, ?)
                """,
                (one_min_ago,),
            )
            conn.commit()

        res2 = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res2.status_code == 200
        state2 = res2.json()["alert_state"]
        assert state2["active"] is True
        assert state2["recent_firing_count"] == 2
        # Deterministically the latest alert
        assert state2["last_rule_name"] == "Latest Rule"

    @pytest.mark.asyncio
    async def test_severity_counts_24h_breakdown(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path
    ):
        db_path = tmp_path / "logs.db"
        now_iso = datetime.now(timezone.utc).isoformat()
        two_hours_ago = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        two_days_ago = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        # (severity, timestamp, how many)
        seed = [
            (0, now_iso, 1),
            (1, two_hours_ago, 2),
            (2, now_iso, 3),
            (3, now_iso, 4),
            (3, two_hours_ago, 1),
            (4, now_iso, 6),
            (4, two_hours_ago, 1),
            (5, now_iso, 7),
            (6, now_iso, 8),
            (3, two_days_ago, 9),
            (4, two_days_ago, 9),
        ]
        with open_db(db_path) as conn:
            for severity, ts, count in seed:
                for _ in range(count):
                    insert_logs_sql(conn, """
                        INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                        VALUES (?, ?, '192.168.1.50', 'compute-01', 'nginx', 1, ?, 'msg', 'raw')
                        """,
                        (ts, ts, severity),
                    )
            conn.commit()

        res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res.status_code == 200
        data = res.json()

        assert data["severity_counts_24h"] == {
            "emergency": 1,
            "alert": 2,
            "critical": 3,
            "error": 5,
            "warning": 7,
        }
        # The combined error totals still cover severities 0 to 3 only, not warnings
        assert data["error_count_24h"] == 11
        assert data["error_count_1h"] == 8
        assert data["top_error_breakdown"]["top_apps"] == [{"name": "nginx", "count": 11}]

    @pytest.mark.asyncio
    async def test_severity_counts_24h_empty(
        self, client: AsyncClient, full_token_headers: dict
    ):
        res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["severity_counts_24h"] == {
            "emergency": 0,
            "alert": 0,
            "critical": 0,
            "error": 0,
            "warning": 0,
        }
        assert data["error_count_24h"] == 0
        assert data["error_count_1h"] == 0

    @pytest.mark.asyncio
    async def test_alert_state_ignores_digest_and_on_demand_rows(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path
    ):
        db_path = tmp_path / "logs.db"
        ten_min_ago = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        one_min_ago = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                """
                INSERT INTO alert_history (rule_name, trigger_count, sample_log, incident_summary, ai_enrichment, triggered_at)
                VALUES ('Real Rule', 1, 'error msg', 'real alert', 0, ?)
                """,
                (ten_min_ago,),
            )
            conn.execute(
                """
                INSERT INTO alert_history (rule_id, rule_name, trigger_count, incident_summary, ai_enrichment, triggered_at)
                VALUES (NULL, 'Daily Digest', 0, 'digest', 0, ?)
                """,
                (one_min_ago,),
            )
            conn.execute(
                """
                INSERT INTO alert_history (rule_id, rule_name, trigger_count, incident_summary, ai_enrichment, triggered_at)
                VALUES (NULL, 'On-Demand Analysis', 5, 'diagnosis', 1, ?)
                """,
                (one_min_ago,),
            )
            conn.commit()

        res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res.status_code == 200
        state = res.json()["alert_state"]
        assert state["active"] is True
        assert state["recent_firing_count"] == 1
        assert state["last_rule_name"] == "Real Rule"

        # With no alert firing at all, the newer digest and analysis rows still do not count
        with open_db(db_path) as conn:
            conn.execute("DELETE FROM alert_history WHERE rule_name = 'Real Rule'")
            conn.commit()

        res2 = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        state2 = res2.json()["alert_state"]
        assert state2["active"] is False
        assert state2["recent_firing_count"] == 0
        assert state2["last_triggered_at"] is None
        assert state2["last_rule_name"] is None

    @pytest.mark.asyncio
    async def test_operation_cooldown_enforcement(
        self, client: AsyncClient, full_token_headers: dict
    ):
        # 1. First prune execution succeeds
        res_prune1 = await client.post("/api/v1/system/prune", headers=full_token_headers)
        assert res_prune1.status_code == 200

        # 2. Immediate second prune execution rejected by cooldown (429)
        res_prune2 = await client.post("/api/v1/system/prune", headers=full_token_headers)
        assert res_prune2.status_code == 429
        assert "cooldown active" in res_prune2.json()["detail"].lower()

        # 3. First vacuum execution succeeds
        res_vac1 = await client.post("/api/v1/system/vacuum", headers=full_token_headers)
        assert res_vac1.status_code == 200

        # 4. Immediate second vacuum execution rejected by cooldown (429)
        res_vac2 = await client.post("/api/v1/system/vacuum", headers=full_token_headers)
        assert res_vac2.status_code == 429
        assert "cooldown active" in res_vac2.json()["detail"].lower()


class TestSystemMetricsUdpReceiveErrors:
    """System metrics (REST and the MCP tool) report kernel UDP receive drops since start."""

    @pytest.mark.asyncio
    async def test_metrics_report_change_since_baseline(self, client: AsyncClient, full_token_headers: dict, monkeypatch):
        import app.collectors.syslog as syslog_mod

        monkeypatch.setattr(syslog_mod, "_udp_receive_errors_baseline", 10)
        monkeypatch.setattr(syslog_mod, "read_udp_receive_buffer_errors", lambda path=None: 52)
        res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res.status_code == 200
        assert res.json()["udp_receive_errors"] == 42

        monkeypatch.setattr(syslog_mod, "read_udp_receive_buffer_errors", lambda path=None: None)
        res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res.json()["udp_receive_errors"] is None

    @pytest.mark.asyncio
    async def test_mcp_system_metrics_include_the_field(self, monkeypatch):
        import app.collectors.syslog as syslog_mod
        from app.mcp.server import McpAccess, create_mcp_server, mcp_access_context

        monkeypatch.setattr(syslog_mod, "_udp_receive_errors_baseline", 10)
        monkeypatch.setattr(syslog_mod, "read_udp_receive_buffer_errors", lambda path=None: 17)
        with mcp_access_context(McpAccess(scopes=("system:read",), token_id=1, token_name="t")):
            metrics = await create_mcp_server()._tool_manager._tools["get_system_metrics"].fn()
        assert metrics["udp_receive_errors"] == 7

    @pytest.mark.asyncio
    async def test_metrics_and_mcp_report_loop_lag(self, client: AsyncClient, full_token_headers: dict):
        import time

        from app.core.loop_lag import get_loop_lag_monitor
        from app.mcp.server import McpAccess, create_mcp_server, mcp_access_context

        monitor = get_loop_lag_monitor()
        monitor.reset()
        try:
            res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
            assert res.json()["loop_lag_ms"] is None

            monitor.record(0.25, now=time.monotonic())
            data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
            assert (data["loop_lag_ms"], data["loop_lag_p95_ms"], data["loop_lag_max_ms"]) == (250.0, 250.0, 250.0)

            with mcp_access_context(McpAccess(scopes=("system:read",), token_id=1, token_name="t")):
                metrics = await create_mcp_server()._tool_manager._tools["get_system_metrics"].fn()
            assert metrics["loop_lag_p95_ms"] == 250.0
        finally:
            monitor.reset()


class TestSystemMetricsSyslogTLS:
    """System metrics carry the syslog over TLS state, as /api/health does, for the Home Assistant sensor."""

    @pytest.mark.asyncio
    async def test_metrics_report_the_certificate_expiry(self, client: AsyncClient, full_token_headers: dict, monkeypatch):
        import datetime
        from unittest.mock import MagicMock

        import app.main as main_mod

        monkeypatch.setattr(main_mod, "get_syslog_server", lambda: None)
        res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res.json()["syslog_tls"] is None

        server = MagicMock()
        server.tls_snapshot.return_value = {
            "port": 6514,
            "not_after": datetime.datetime(2027, 3, 14, 9, 30, tzinfo=datetime.timezone.utc),
            "warn_from": datetime.datetime(2027, 2, 28, 9, 30, tzinfo=datetime.timezone.utc),
            "error": None,
            "error_stage": None,
            "error_at": None,
        }
        monkeypatch.setattr(main_mod, "get_syslog_server", lambda: server)
        res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        assert res.json()["syslog_tls"] == {
            "port": 6514, "not_after": "2027-03-14T09:30:00+00:00", "warn_from": "2027-02-28T09:30:00+00:00", "error": None, "error_stage": None, "error_at": None,
        }


class TestSystemMetricsSourcesAndBackup:
    """The configured sources' last-seen times and the newest backup, for the Home Assistant integration."""

    @staticmethod
    def _seed_sources(db_path: Path) -> None:
        with open_db(db_path) as conn:
            conn.executemany(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
                [("10.0.0.5", "nas"), ("10.0.0.9", "printer"), ("docker", "containers")],
            )
            conn.execute(
                "INSERT INTO docker_endpoints (name, url, source_alias, enabled, created_at, updated_at) "
                "VALUES ('Media server', 'tcp://10.0.0.20:2375', 'media', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
            conn.execute(
                "INSERT INTO docker_endpoints (name, url, source_alias, enabled, created_at, updated_at) "
                "VALUES ('Old box', 'tcp://10.0.0.30:2375', 'old', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
            conn.commit()

    @pytest.mark.asyncio
    async def test_sources_list_aliases_and_enabled_docker_hosts_with_last_seen(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path
    ):
        from app.core.day_files import KIND_DOCKER, KIND_SYSLOG
        from app.services.source_activity import get_source_activity, us_to_iso

        self._seed_sources(tmp_path / "logs.db")
        activity = get_source_activity()
        activity.note([{"source_ip": "10.0.0.5", "source_kind": KIND_SYSLOG}], now_us=2_000_000)
        # Container logs from an alias's address belong to the Docker host, not the alias
        activity.note([{"source_ip": "10.0.0.5", "source_kind": KIND_DOCKER}], now_us=9_000_000)
        activity.note([{"source_ip": "10.0.0.20", "source_kind": KIND_DOCKER}], now_us=5_000_000)

        data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        by_name = {s["name"]: s for s in data["sources"]}
        # The "docker" alias row names container logs, it is not an address; a disabled host is left out
        assert set(by_name) == {"nas", "printer", "Primary Docker", "Media server"}
        assert by_name["nas"] == {
            "name": "nas", "kind": "alias", "address": "10.0.0.5", "last_seen": us_to_iso(2_000_000)
        }
        assert by_name["printer"]["last_seen"] is None
        assert by_name["Media server"] == {
            "name": "Media server", "kind": "docker", "address": "10.0.0.20", "last_seen": us_to_iso(5_000_000)
        }
        assert by_name["Primary Docker"]["address"] == "docker"

    @pytest.mark.asyncio
    async def test_a_host_with_two_addresses_is_one_source_with_its_newest_log(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path
    ):
        from app.core.day_files import KIND_SYSLOG
        from app.services.source_activity import get_source_activity, us_to_iso

        with open_db(tmp_path / "logs.db") as conn:
            conn.executemany(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, 'nas', ?)",
                [("10.0.0.5", "2026-01-01"), ("2001:db8::5", "2026-01-02")],
            )
            conn.commit()
        # Only the IPv6 address sends: the host is not silent, and keeps its first address
        get_source_activity().note([{"source_ip": "2001:db8::5", "source_kind": KIND_SYSLOG}], now_us=3_000_000)
        data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        assert [s for s in data["sources"] if s["kind"] == "alias"] == [
            {"name": "nas", "kind": "alias", "address": "10.0.0.5", "last_seen": us_to_iso(3_000_000)}
        ]

    @pytest.mark.asyncio
    async def test_a_host_named_by_certificate_names_is_one_source_with_their_newest_log(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path
    ):
        from app.core.day_files import CERTIFICATE_NAME_KEY, KIND_SYSLOG
        from app.services.source_activity import get_source_activity, us_to_iso

        with open_db(tmp_path / "logs.db") as conn:
            conn.execute("INSERT INTO host_aliases (ip, alias, created_at) VALUES ('10.0.0.5', 'nas', '2026-01-01')")
            conn.execute("INSERT INTO syslog_hosts (alias, created_at) VALUES ('vps', '2026-01-02')")
            conn.executemany(
                "INSERT INTO syslog_host_certificates (name, host_id, created_at)"
                " VALUES (?, (SELECT id FROM syslog_hosts WHERE alias = 'vps'), ?)",
                [("vps.example", "2026-01-02"), ("vps2.example", "2026-01-03")],
            )
            # A certificate name added to a host by address: the host keeps its address
            conn.execute(
                "INSERT INTO syslog_host_certificates (name, host_id, created_at)"
                " VALUES ('nas.example', (SELECT host_id FROM syslog_host_addresses WHERE ip = '10.0.0.5'), '2026-01-04')"
            )
            conn.commit()
        activity = get_source_activity()
        activity.note([{"source_ip": "198.51.100.9", "source_kind": KIND_SYSLOG, CERTIFICATE_NAME_KEY: "vps.example"}], now_us=2_000_000)
        activity.note([{"source_ip": "198.51.100.7", "source_kind": KIND_SYSLOG, CERTIFICATE_NAME_KEY: "VPS2.example"}], now_us=4_000_000)
        activity.note([{"source_ip": "198.51.100.8", "source_kind": KIND_SYSLOG, CERTIFICATE_NAME_KEY: "nas.example"}], now_us=6_000_000)
        data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        assert [s for s in data["sources"] if s["kind"] == "alias"] == [
            {"name": "nas", "kind": "alias", "address": "10.0.0.5", "last_seen": us_to_iso(6_000_000)},
            {"name": "vps", "kind": "alias", "address": "", "last_seen": us_to_iso(4_000_000)},
        ]

    @pytest.mark.asyncio
    async def test_primary_docker_host_left_out_when_env_turns_it_off(
        self, client: AsyncClient, full_token_headers: dict, monkeypatch
    ):
        monkeypatch.setenv("ENABLE_DOCKER", "false")
        data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        assert data["sources"] == []

    @pytest.mark.asyncio
    async def test_primary_docker_host_listed_when_env_turns_on_a_host_saved_as_off(
        self, client: AsyncClient, full_token_headers: dict, monkeypatch, tmp_path: Path
    ):
        with open_db(tmp_path / "logs.db") as conn:
            conn.execute("UPDATE docker_endpoints SET enabled = 0 WHERE id = 1")
            conn.commit()
        monkeypatch.setenv("ENABLE_DOCKER", "true")
        monkeypatch.setenv("DOCKER_HOST", "tcp://socket-proxy:2375")
        data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        assert [(s["name"], s["address"]) for s in data["sources"]] == [("Primary Docker", "socket-proxy")]

    @pytest.mark.asyncio
    async def test_last_backup_is_the_newest_archive(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path
    ):
        data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        assert "last_backup" in data and data["last_backup"] is None

        folder = tmp_path / "backups"
        folder.mkdir()
        (folder / "logshed-backup-pre-v3-to-v4-20261101T020304Z.tar.gz").write_bytes(b"x" * 10)
        (folder / "logshed-backup-manual-v4-20261110T080000Z.tar.gz").write_bytes(b"x" * 1234)
        (folder / "logshed-backup-manual-v4-20261120T080000Z.tar.gz.part").write_bytes(b"x" * 99)

        data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        assert data["last_backup"] == {"created_at": "2026-11-10T08:00:00+00:00", "size_bytes": 1234}

        # Names with LogShed versions and names with schemas, newest across both
        (folder / "logshed-backup-upgrade-1.3-to-1.4.0-20261111T080000Z.tar.gz").write_bytes(b"x" * 55)
        data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        assert data["last_backup"] == {"created_at": "2026-11-11T08:00:00+00:00", "size_bytes": 55}
        (folder / "logshed-backup-manual-v4-20261112T080000Z-2.tar.gz").write_bytes(b"x" * 66)
        data = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        assert data["last_backup"] == {"created_at": "2026-11-12T08:00:00+00:00", "size_bytes": 66}

    @pytest.mark.asyncio
    async def test_unreadable_backups_folder_leaves_last_backup_empty(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path
    ):
        folder = tmp_path / "backups"
        folder.mkdir()
        (folder / "logshed-backup-manual-v4-20261110T080000Z.tar.gz").write_bytes(b"x")
        folder.chmod(0)
        try:
            res = await client.get("/api/v1/system/metrics", headers=full_token_headers)
        finally:
            folder.chmod(0o755)
        assert res.status_code == 200
        assert res.json()["last_backup"] is None

    @pytest.mark.asyncio
    async def test_mcp_system_metrics_include_sources_and_last_backup(self, tmp_path: Path):
        from app.mcp.server import McpAccess, create_mcp_server, mcp_access_context

        self._seed_sources(tmp_path / "logs.db")
        with mcp_access_context(McpAccess(scopes=("system:read",), token_id=1, token_name="t")):
            metrics = await create_mcp_server()._tool_manager._tools["get_system_metrics"].fn()
        assert {s["name"] for s in metrics["sources"]} == {"nas", "printer", "Primary Docker", "Media server"}
        assert metrics["last_backup"] is None


class TestSystemVersionApi:
    """Tests for GET /api/v1/system/version."""

    @pytest.fixture(autouse=True)
    def reset_version_cache(self):
        clear_version_cache()
        yield
        clear_version_cache()

    @pytest.mark.asyncio
    async def test_update_available(self, client: AsyncClient, full_token_headers: dict):
        with patch("app.services.version_service.fetch_ghcr_tags", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = ["latest", "1.0.0", "99.0.0", "100.0.0-beta.1"]
            res = await client.get("/api/v1/system/version", headers=full_token_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["current_version"] == APP_VERSION
        assert data["latest_version"] == "99.0.0"
        assert data["update_available"] is True
        assert data["check_enabled"] is True
        assert isinstance(data["checked_at"], float)

    @pytest.mark.asyncio
    async def test_no_update(self, client: AsyncClient, full_token_headers: dict):
        with patch("app.services.version_service.fetch_ghcr_tags", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = ["0.0.1"]
            res = await client.get("/api/v1/system/version", headers=full_token_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["latest_version"] == "0.0.1"
        assert data["update_available"] is False

    @pytest.mark.asyncio
    async def test_check_disabled(self, client: AsyncClient, full_token_headers: dict, tmp_path: Path):
        with open_db(tmp_path / "logs.db") as conn:
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at) "
                "VALUES ('check_for_updates', 'false', datetime('now'))"
            )
            conn.commit()
        with patch("app.services.version_service.fetch_ghcr_tags", new_callable=AsyncMock) as mock_fetch:
            res = await client.get("/api/v1/system/version", headers=full_token_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["current_version"] == APP_VERSION
        assert data["check_enabled"] is False
        assert data["latest_version"] is None
        assert data["update_available"] is False
        mock_fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_ghcr_failure(self, client: AsyncClient, full_token_headers: dict):
        with patch("app.services.version_service.fetch_ghcr_tags", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.side_effect = Exception("GHCR unreachable")
            res = await client.get("/api/v1/system/version", headers=full_token_headers)
        assert res.status_code == 200
        data = res.json()
        assert data["current_version"] == APP_VERSION
        assert data["check_enabled"] is True
        assert data["latest_version"] is None
        assert data["update_available"] is False

    @pytest.mark.asyncio
    async def test_refresh_parameter_does_not_force_a_query(self, client: AsyncClient, full_token_headers: dict):
        with patch("app.services.version_service.fetch_ghcr_tags", new_callable=AsyncMock) as mock_fetch:
            mock_fetch.return_value = ["99.0.0"]
            await client.get("/api/v1/system/version", headers=full_token_headers)
            await client.get("/api/v1/system/version?refresh=true", headers=full_token_headers)
        assert mock_fetch.call_count == 1

    @pytest.mark.asyncio
    async def test_requires_system_read(self, client: AsyncClient, auth_headers: dict):
        created = await client.post(
            "/api/tokens",
            json={"name": "Logs Only", "scopes": ["logs:read"]},
            headers=auth_headers,
        )
        headers = {"Authorization": f"Bearer {created.json()['raw_token']}"}
        with patch("app.services.version_service.fetch_ghcr_tags", new_callable=AsyncMock) as mock_fetch:
            res = await client.get("/api/v1/system/version", headers=headers)
        assert res.status_code == 403
        mock_fetch.assert_not_called()

    @pytest.mark.asyncio
    async def test_requires_token(self, client: AsyncClient):
        res = await client.get("/api/v1/system/version")
        assert res.status_code == 401


class TestSystemMetricsQuietSources:
    """quiet_sources: absent without an enabled quiet-source rule, else the sources reported quiet."""

    @pytest.mark.asyncio
    async def test_null_without_a_rule_then_the_reported_sources(
        self, client: AsyncClient, full_token_headers: dict, tmp_path: Path, monkeypatch
    ):
        from app.services.alert_evaluator import get_alert_evaluator
        from app.services.silence_watcher import SilenceWatcher, WatchedSource, set_silence_watcher

        body = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        assert body["quiet_sources"] is None

        with open_db(tmp_path / "logs.db") as conn:
            conn.execute(
                "INSERT INTO alert_rules (name, rule_type, window_seconds, is_enabled, created_at) "
                "VALUES ('Quiet', 'silence', 600, 1, '2026-01-01'), ('Also quiet', 'silence', 900, 1, '2026-01-01')"
            )
            conn.commit()
        get_alert_evaluator().reload_rules()
        watcher = SilenceWatcher(tmp_path / "logs.db")
        nas = WatchedSource(key="alias:nas", name="nas", kind="alias", addresses=("192.168.1.20",))
        plex = WatchedSource(key="app:plex", name="plex", kind="app", app="plex", any_host=True)
        monkeypatch.setattr(watcher, "_quiet_now", [
            (nas, 1_780_000_000_000_000, "Quiet"), (nas, 1_780_000_000_000_000, "Also quiet"), (plex, None, "Quiet"),
        ])
        set_silence_watcher(watcher)
        try:
            body = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()
        finally:
            set_silence_watcher(None)
        assert body["quiet_sources"] == [
            {"name": "nas", "kind": "alias", "app": None, "last_seen": "2026-05-28T20:26:40+00:00", "rules": ["Quiet", "Also quiet"]},
            {"name": "plex", "kind": "app", "app": "plex", "last_seen": None, "rules": ["Quiet"]},
        ]

    @pytest.mark.asyncio
    async def test_a_recovery_row_is_not_a_firing(self, client: AsyncClient, full_token_headers: dict, tmp_path: Path):
        now_iso = datetime.now(timezone.utc).isoformat()
        with open_db(tmp_path / "logs.db") as conn:
            conn.execute(
                "INSERT INTO alert_history (rule_name, triggered_at, event) VALUES ('Quiet', ?, 'silence'), ('Quiet', ?, 'recovery')",
                (now_iso, now_iso),
            )
            conn.commit()
        state = (await client.get("/api/v1/system/metrics", headers=full_token_headers)).json()["alert_state"]
        assert state["recent_firing_count"] == 1
