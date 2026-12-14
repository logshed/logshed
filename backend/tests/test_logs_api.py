"""
Tests for logs API: FTS5 queries, multi-source/app filters, facets, surrounding context, and SSE streaming.
"""

import asyncio
import datetime
from pathlib import Path
import sqlite3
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
from app.services.fts_indexer import index_pending_logs
from tests.db_helpers import open_db, insert_logs_sql, insert_logs_sql_many


@pytest.fixture(autouse=True)
def reset_logs_env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()

    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))

    run_migrations(db_file)
    get_or_create_master_key(key_file)

    yield

    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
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


def _seed_logs(db_path: Path, entries: list[dict]):
    query = """
        INSERT INTO logs (
            timestamp, received_at, source_ip, source_alias,
            app_name, facility, severity, message, raw
        ) VALUES (
            :timestamp, :received_at, :source_ip, :source_alias,
            :app_name, :facility, :severity, :message, :raw
        )
    """
    with open_db(db_path) as conn:
        insert_logs_sql_many(conn, query, entries)
        conn.commit()
    index_pending_logs(db_path)


# ===================================================================
# 1. Log Querying & Native FTS5 Filtering
# ===================================================================

class TestLogQuerying:

    @pytest.mark.asyncio
    async def test_logs_filtering_and_fts(self, client: AsyncClient, auth_cookie: dict, tmp_path: Path):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        test_entries = [
            {
                "timestamp": "2026-08-29T10:00:00Z",
                "received_at": "2026-08-29T10:00:01Z",
                "source_ip": "192.168.1.50",
                "source_alias": "homelab-host",
                "app_name": "nginx",
                "facility": 1,
                "severity": 3,
                "message": "Connection refused upstream failure on backend pool",
                "raw": "<11>1 2026-08-29T10:00:00Z homelab-host nginx - - - Connection refused upstream failure",
            },
            {
                "timestamp": "2026-08-29T11:00:00Z",
                "received_at": "2026-08-29T11:00:01Z",
                "source_ip": "192.168.1.60",
                "source_alias": "pve-node1",
                "app_name": "kernel",
                "facility": 0,
                "severity": 2,
                "message": "Out of Memory: Killed process 412 (mysqld)",
                "raw": "<10>1 2026-08-29T11:00:00Z pve-node1 kernel - - - Out of Memory: Killed process",
            },
            {
                "timestamp": "2026-08-29T12:00:00Z",
                "received_at": "2026-08-29T12:00:01Z",
                "source_ip": "192.168.1.50",
                "source_alias": "homelab-host",
                "app_name": "nextcloud",
                "facility": 1,
                "severity": 6,
                "message": "User admin logged in successfully from 192.168.1.100",
                "raw": "<14>1 2026-08-29T12:00:00Z homelab-host nextcloud - - - User admin logged in",
            },
        ]
        _seed_logs(db_file, test_entries)

        # 1. Unfiltered query
        res = await client.get("/api/logs")
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 3
        assert len(data["logs"]) == 3
        assert data["logs"][0]["app_name"] == "nextcloud"

        # 2. FTS query for 'refused'
        res_fts = await client.get("/api/logs", params={"query": "refused"})
        assert res_fts.status_code == 200
        data_fts = res_fts.json()
        assert data_fts["total"] == 1
        assert data_fts["logs"][0]["app_name"] == "nginx"

        # 3. Source filter (matches alias or IP)
        res_src = await client.get("/api/logs", params={"source": "homelab-host"})
        assert res_src.json()["total"] == 2

        res_src_ip = await client.get("/api/logs", params={"source": "192.168.1.60"})
        assert res_src_ip.json()["total"] == 1
        assert res_src_ip.json()["logs"][0]["source_alias"] == "pve-node1"

        # 4. App name filter
        res_app = await client.get("/api/logs", params={"app_name": "kernel"})
        assert res_app.json()["total"] == 1

        # 5. Severity max filter
        res_sev = await client.get("/api/logs", params={"severity_max": 3})
        assert res_sev.json()["total"] == 2
        for log in res_sev.json()["logs"]:
            assert log["severity"] <= 3

        # 6. Time bounds
        res_time = await client.get(
            "/api/logs",
            params={
                "from": "2026-08-29T10:30:00Z",
                "to": "2026-08-29T11:30:00Z",
            },
        )
        assert res_time.json()["total"] == 1
        assert res_time.json()["logs"][0]["app_name"] == "kernel"

        # 7. Multi-source filtering: comma-separated and repeated params
        res_multi_src_comma = await client.get("/api/logs", params={"source": "homelab-host,pve-node1"})
        assert res_multi_src_comma.status_code == 200
        assert res_multi_src_comma.json()["total"] == 3

        res_multi_src_repeat = await client.get("/api/logs?source=homelab-host&source=pve-node1")
        assert res_multi_src_repeat.status_code == 200
        assert res_multi_src_repeat.json()["total"] == 3

        # 8. Multi-app filtering: comma-separated and repeated params
        res_multi_app_comma = await client.get("/api/logs", params={"app_name": "nginx,kernel"})
        assert res_multi_app_comma.status_code == 200
        assert res_multi_app_comma.json()["total"] == 2
        app_names = {log["app_name"] for log in res_multi_app_comma.json()["logs"]}
        assert app_names == {"nginx", "kernel"}

        res_multi_app_repeat = await client.get("/api/logs?app_name=nginx&app_name=nextcloud")
        assert res_multi_app_repeat.status_code == 200
        assert res_multi_app_repeat.json()["total"] == 2
        app_names_repeat = {log["app_name"] for log in res_multi_app_repeat.json()["logs"]}
        assert app_names_repeat == {"nginx", "nextcloud"}

        # 9. Multi-host and multi-app combined
        res_combined = await client.get("/api/logs?source=homelab-host&app_name=nginx,kernel")
        assert res_combined.status_code == 200
        assert res_combined.json()["total"] == 1
        assert res_combined.json()["logs"][0]["app_name"] == "nginx"
        assert res_combined.json()["logs"][0]["source_alias"] == "homelab-host"

        # 10. Leaving hosts and apps out (Storage Insights' Other row), alone, with the other
        # filters and with a word search, in the list and in the volume chart
        async def total(**params) -> int:
            res = await client.get("/api/logs", params=params)
            assert res.status_code == 200, res.text
            return res.json()["total"]

        async def charted(**params) -> int:
            params |= {"from": "2026-08-29T00:00:00Z", "to": "2026-08-30T00:00:00Z"}
            res = await client.get("/api/logs/histogram", params=params)
            assert res.status_code == 200, res.text
            return sum(sum(v for k, v in b.items() if k not in ("start", "end")) for b in res.json()["buckets"])

        for params, expected in [
            ({"exclude_source": "pve-node1"}, 2),
            ({"exclude_source": "192.168.1.50"}, 1),
            ({"exclude_app": "nginx,kernel"}, 1),
            ({"exclude_app": ["nginx", "kernel"]}, 1),
            ({"source": "homelab-host", "exclude_app": "nginx"}, 1),
            ({"exclude_source": "homelab-host", "exclude_app": "kernel"}, 0),
            ({"query": "upstream", "exclude_source": "homelab-host"}, 0),
            ({"query": "upstream", "exclude_source": "pve-node1"}, 1),
            ({"severity_max": 3, "exclude_app": "kernel"}, 1),
        ]:
            assert await total(**params) == expected, params
            assert await charted(**params) == expected, params

    @pytest.mark.asyncio
    async def test_native_fts5_syntax_and_syntax_error_fallback(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        entries = [
            ("2026-08-30T10:00:00Z", "2026-08-30T10:00:01Z", "10.0.0.1", "server1", "nginx", 1, 3, "Connection refused to backend upstream", "<11>nginx: Connection refused to backend upstream"),
            ("2026-08-30T10:01:00Z", "2026-08-30T10:01:01Z", "10.0.0.1", "server1", "nginx", 1, 3, "Connection timeout to redis", "<11>nginx: Connection timeout to redis"),
            ("2026-08-30T10:02:00Z", "2026-08-30T10:02:01Z", "10.0.0.2", "server2", "auth", 1, 2, "Authentication error: password mismatch", "<10>auth: Authentication error: password mismatch"),
        ]
        with open_db(db_file) as conn:
            insert_logs_sql_many(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                entries,
            )
            conn.commit()
        index_pending_logs(db_file)

        # 1. Column filter syntax: app_name:auth
        res_col = await client.get("/api/logs", params={"query": "app_name:auth"})
        assert res_col.status_code == 200
        data_col = res_col.json()
        assert data_col["total"] == 1
        assert data_col["logs"][0]["app_name"] == "auth"

        # 2. Boolean operators: "Connection NOT timeout"
        res_bool = await client.get("/api/logs", params={"query": "Connection NOT timeout"})
        assert res_bool.status_code == 200
        data_bool = res_bool.json()
        assert data_bool["total"] == 1
        assert "refused" in data_bool["logs"][0]["message"]

        # 3. Wildcard prefix search: "refus*"
        res_prefix = await client.get("/api/logs", params={"query": "refus*"})
        assert res_prefix.status_code == 200
        assert res_prefix.json()["total"] == 1

        # 4. Partial word search as you type (auto prefix matching)
        res_partial = await client.get("/api/logs", params={"query": "passwor"})
        assert res_partial.status_code == 200
        assert res_partial.json()["total"] == 1
        assert "password mismatch" in res_partial.json()["logs"][0]["message"]

        # 5. Malformed syntax (unbalanced quote): fallback should execute without 500 error
        res_bad = await client.get("/api/logs", params={"query": 'Connection "refused'})
        assert res_bad.status_code == 200
        assert res_bad.json()["total"] == 1

    @pytest.mark.asyncio
    async def test_total_capped_indication(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Verify that total_capped is True when row count reaches or exceeds count_limit."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        # Insert 1005 log entries
        bulk_entries = [
            (
                f"2026-08-30T10:00:{i % 60:02d}Z",
                f"2026-08-30T10:00:{i % 60:02d}Z",
                "10.0.0.1",
                "srv1",
                "app1",
                1,
                6,
                f"Log message {i}",
                f"raw {i}",
            )
            for i in range(1005)
        ]
        with open_db(db_file) as conn:
            insert_logs_sql_many(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                bulk_entries,
            )

        # Query with default limit=100, offset=0 -> count_limit = max(1001, 101) = 1001
        res = await client.get("/api/logs", params={"limit": 100, "offset": 0})
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 1001
        assert data["total_capped"] is True

        # Query with offset=1000, limit=50 -> count_limit = max(1001, 1000 + 50 + 1) = 1051
        # DB has 1005 entries, so total is 1005 (< 1051) and total_capped is False
        res_page = await client.get("/api/logs", params={"limit": 50, "offset": 1000})
        assert res_page.status_code == 200
        data_page = res_page.json()
        assert data_page["total"] == 1005
        assert data_page["total_capped"] is False

    @pytest.mark.asyncio
    async def test_malformed_fts5_queries_safety(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Verify that malformed FTS5 search queries fall back cleanly and never raise OperationalError."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        entries = [
            ("2026-08-30T10:00:00Z", "2026-08-30T10:00:01Z", "10.0.0.1", "server1", "nginx", 1, 3, "Connection refused to backend upstream", "<11>nginx: Connection refused to backend upstream"),
            ("2026-08-30T10:01:00Z", "2026-08-30T10:01:01Z", "10.0.0.1", "server1", "nginx", 1, 3, "Connection timeout to redis", "<11>nginx: Connection timeout to redis"),
            ("2026-08-30T10:02:00Z", "2026-08-30T10:02:01Z", "10.0.0.2", "server2", "auth", 1, 2, "Authentication error: password mismatch", "<10>auth: Authentication error: password mismatch"),
        ]
        with open_db(db_file) as conn:
            insert_logs_sql_many(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                entries,
            )
            conn.commit()
        index_pending_logs(db_file)

        malformed_queries = [
            # 1. Unallowlisted or incomplete column prefix
            "bad_col:nginx",
            "foo:bar",
            "status:500",
            "app_name:",
            "app_name:*",
            "source_alias:",
            "source_alias:*",
            "message:",
            "message:*",
            # 2. Dangling boolean operators
            "AND",
            "OR",
            "NOT",
            "NEAR",
            "Connection AND",
            "AND Connection",
            "Connection AND AND refused",
            "Connection OR",
            "Connection NOT",
            # 3. Unbalanced parentheses
            "(Connection refused",
            "Connection refused)",
            "()",
            ")(",
            "Connection (refused",
            # 4. Asterisks and special queries
            "*",
            "**",
            "***",
            "*refused",
            # 5. Unbalanced quotes
            '"',
            '"""',
            '"refused',
            'refused"',
            # 6. Punctuation / URLs
            ":::",
            "http://example.com/api",
            "   ",
        ]

        for q in malformed_queries:
            res = await client.get("/api/logs", params={"query": q})
            assert res.status_code == 200, f"Query {q!r} failed with status {res.status_code}: {res.text}"
            data = res.json()
            assert "logs" in data
            assert "total" in data

        # Fallback reasons are reported for queries read as plain words, and None for valid syntax
        res_not = await client.get("/api/logs", params={"query": "NOT error"})
        assert res_not.status_code == 200
        assert res_not.json()["query_fallback_reason"] == "NOT needs a word before it"

        res_quote = await client.get("/api/logs", params={"query": '"unbalanced'})
        assert res_quote.status_code == 200
        assert res_quote.json()["query_fallback_reason"] == "unbalanced quotes"

        res_bracket = await client.get("/api/logs", params={"query": "(error OR timeout"})
        assert res_bracket.status_code == 200
        assert res_bracket.json()["query_fallback_reason"] == "unbalanced brackets"

        res_ok = await client.get("/api/logs", params={"query": "Connection OR refused"})
        assert res_ok.status_code == 200
        assert res_ok.json()["query_fallback_reason"] is None

    @pytest.mark.asyncio
    async def test_fts_queries_with_dots_and_ip_addresses(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        entries = [
            ("2026-08-30T10:00:00Z", "2026-08-30T10:00:01Z", "192.168.1.1", "gw-router", "nginx", 1, 3, "Incoming request from 192.168.1.1 accepted", "<11>nginx: Incoming request from 192.168.1.1 accepted"),
            ("2026-08-30T10:01:00Z", "2026-08-30T10:01:01Z", "10.0.0.1", "backend-srv", "nginx", 1, 3, "Proxy pass to 10.0.0.1 failed", "<11>nginx: Proxy pass to 10.0.0.1 failed"),
            ("2026-08-30T10:02:00Z", "2026-08-30T10:02:01Z", "10.0.0.2", "auth-srv", "auth", 1, 2, "User login from 10.0.0.1 authenticated", "<10>auth: User login from 10.0.0.1 authenticated"),
        ]
        with open_db(db_file) as conn:
            insert_logs_sql_many(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                entries,
            )
            conn.commit()
        index_pending_logs(db_file)

        # 1. Search for IP address with dots (e.g. 192.168.1.1)
        res_ip = await client.get("/api/logs", params={"query": "192.168.1.1"})
        assert res_ip.status_code == 200
        data_ip = res_ip.json()
        assert data_ip["total"] == 1
        assert "192.168.1.1" in data_ip["logs"][0]["message"]

        # 2. Search for column filter and IP address (e.g. app_name:nginx AND 10.0.0.1)
        res_col_and_ip = await client.get("/api/logs", params={"query": "app_name:nginx AND 10.0.0.1"})
        assert res_col_and_ip.status_code == 200
        data_col_and_ip = res_col_and_ip.json()
        assert data_col_and_ip["total"] == 1
        assert data_col_and_ip["logs"][0]["app_name"] == "nginx"
        assert "10.0.0.1" in data_col_and_ip["logs"][0]["message"]

    @pytest.mark.asyncio
    async def test_fts_prefix_query_combined_with_app_filter_is_evaluated_once(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """
        Regression: combining an app filter with an auto-prefixed search term (e.g. 'existing' -> existing*)
        must not let the planner drive the join from the app index and re-evaluate the FTS5 MATCH
        (rebuilding the full prefix doclist) once per candidate row.
        """
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        entries = []
        for i in range(6000):
            # Many rows outside the app filter contain the search term (large prefix doclist)
            entries.append((
                f"2026-09-01T10:{(i // 60) % 60:02d}:{i % 60:02d}Z", "2026-09-01T10:00:00Z",
                "10.0.0.2", "media-host", "sonarr", 1, 6,
                f"Skipping existing file episode{i}.mkv", "raw",
            ))
            # Many rows inside the app filter that do not contain the term (large scan candidate set)
            entries.append((
                f"2026-09-01T11:{(i // 60) % 60:02d}:{i % 60:02d}Z", "2026-09-01T11:00:00Z",
                "10.0.0.3", "media-host", "radarr", 1, 6,
                f"Refreshing movie{i} metadata", "raw",
            ))
        for i in range(5):
            entries.append((
                f"2026-09-01T09:00:0{i}Z", "2026-09-01T09:00:00Z",
                "10.0.0.3", "media-host", "radarr", 1, 6,
                f"Not importing movie{i}, existing file is better", "raw",
            ))
        with open_db(db_file) as conn:
            insert_logs_sql_many(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                entries,
            )
            conn.commit()
        index_pending_logs(db_file)

        loop = asyncio.get_running_loop()
        t0 = loop.time()
        res = await client.get("/api/logs", params={"query": "existing", "app_name": "radarr"})
        duration = loop.time() - t0

        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 5
        assert all(log["app_name"] == "radarr" for log in data["logs"])
        assert all("existing" in log["message"] for log in data["logs"])
        assert duration < 0.5, f"Prefix FTS query with app filter took {duration:.2f}s"


# ===================================================================
# 2. Surrounding Context
# ===================================================================

class TestLogContext:

    @pytest.mark.asyncio
    async def test_log_context_scoped_to_same_source_and_app(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        entries = [
            {"timestamp": f"2026-08-29T10:0{i}:00Z", "received_at": f"2026-08-29T10:0{i}:01Z",
             "source_ip": "10.0.0.1", "source_alias": "srv1", "app_name": "web", "facility": 1, "severity": 6,
             "message": f"web line {i}", "raw": f"raw web {i}"}
            for i in range(1, 6)
        ]
        entries.append({
            "timestamp": "2026-08-29T10:02:30Z", "received_at": "2026-08-29T10:02:30Z",
            "source_ip": "10.0.0.1", "source_alias": "srv1", "app_name": "cron", "facility": 1, "severity": 6,
            "message": "cron job ran", "raw": "raw cron",
        })
        entries.append({
            "timestamp": "2026-08-29T10:03:30Z", "received_at": "2026-08-29T10:03:30Z",
            "source_ip": "10.0.0.2", "source_alias": "srv2", "app_name": "database", "facility": 1, "severity": 3,
            "message": "other host message", "raw": "other raw",
        })
        _seed_logs(db_file, entries)

        target_id = 3

        # Default same_app=False
        res = await client.get(f"/api/logs/{target_id}/context", params={"lines": 10, "same_app": "false"})
        assert res.status_code == 200
        data = res.json()
        assert data["target_id"] == target_id
        context_logs = data["logs"]
        for log in context_logs:
            assert log["source_alias"] == "srv1"
        apps = {log["app_name"] for log in context_logs}
        assert "web" in apps
        assert "cron" in apps
        assert all(log["source_alias"] != "srv2" for log in context_logs)

        # same_app=True
        res_app = await client.get(f"/api/logs/{target_id}/context", params={"lines": 4, "same_app": "true"})
        assert res_app.status_code == 200
        app_logs = res_app.json()["logs"]
        assert len(app_logs) == 5
        for log in app_logs:
            assert log["source_alias"] == "srv1"
            assert log["app_name"] == "web"

        # lines=2 -> 1 before + target + 1 after = 3 logs
        res_small = await client.get(f"/api/logs/{target_id}/context", params={"lines": 2, "same_app": "true"})
        assert res_small.status_code == 200
        assert len(res_small.json()["logs"]) == 3

        # Earliest log boundary
        res_first = await client.get("/api/logs/1/context", params={"lines": 10})
        assert res_first.status_code == 200
        assert res_first.json()["logs"][0]["id"] == 1

        # Latest log boundary
        latest_id = max(context_logs, key=lambda log: (log["timestamp"], log["id"]))["id"]
        res_last = await client.get(f"/api/logs/{latest_id}/context", params={"lines": 10})
        assert res_last.status_code == 200
        assert res_last.json()["logs"][-1]["id"] == latest_id

    @pytest.mark.asyncio
    async def test_log_context_404_on_missing_id(self, client: AsyncClient, auth_cookie: dict):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        res = await client.get("/api/logs/99999/context")
        assert res.status_code == 404


# ===================================================================
# 3. Real-Time SSE Streaming & Facets
# ===================================================================

class TestLogStreamAndFacets:

    @pytest.mark.asyncio
    async def test_log_stream_sse(self, client: AsyncClient, auth_cookie: dict):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        test_entry = {
            "id": 999,
            "timestamp": "2026-08-29T15:00:00Z",
            "received_at": "2026-08-29T15:00:01Z",
            "source_ip": "192.168.1.50",
            "source_alias": "homelab-host",
            "app_name": "nginx",
            "facility": 1,
            "severity": 3,
            "message": "SSE test log message",
            "raw": "raw sse",
        }

        async def _trigger_broadcast():
            for _ in range(50):
                if sse_manager.subscriber_count() > 0:
                    break
                await asyncio.sleep(0.01)
            await sse_manager.broadcast(test_entry)

        broadcast_task = asyncio.create_task(_trigger_broadcast())

        async with client.stream("GET", "/api/logs/stream", params={"max_events": 1}) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            lines = []
            async for line in response.aiter_lines():
                if line.strip():
                    lines.append(line.strip())

            assert any("event: log" in line for line in lines)
            assert any("SSE test log message" in line for line in lines)

        await broadcast_task

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "filters", ["source=homelab-host,pve-node1", "exclude_source=other-node", "exclude_app=other-app"]
    )
    async def test_log_stream_sse_multi_filter(self, client: AsyncClient, auth_cookie: dict, filters: str):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        entry1 = {
            "id": 1001,
            "timestamp": "2026-08-29T15:01:00Z",
            "received_at": "2026-08-29T15:01:01Z",
            "source_ip": "192.168.1.50",
            "source_alias": "homelab-host",
            "app_name": "nginx",
            "facility": 1,
            "severity": 3,
            "message": "Filtered log 1",
            "raw": "raw 1",
        }
        entry2 = {
            "id": 1002,
            "timestamp": "2026-08-29T15:01:02Z",
            "received_at": "2026-08-29T15:01:03Z",
            "source_ip": "192.168.1.60",
            "source_alias": "pve-node1",
            "app_name": "corosync",
            "facility": 1,
            "severity": 3,
            "message": "Filtered log 2",
            "raw": "raw 2",
        }
        entry3 = {
            "id": 1003,
            "timestamp": "2026-08-29T15:01:04Z",
            "received_at": "2026-08-29T15:01:05Z",
            "source_ip": "192.168.1.70",
            "source_alias": "other-node",
            "app_name": "other-app",
            "facility": 1,
            "severity": 3,
            "message": "Ignored log 3",
            "raw": "raw 3",
        }

        async def _trigger_broadcast():
            for _ in range(50):
                if sse_manager.subscriber_count() > 0:
                    break
                await asyncio.sleep(0.01)
            await sse_manager.broadcast(entry3)
            await sse_manager.broadcast(entry1)
            await sse_manager.broadcast(entry2)

        broadcast_task = asyncio.create_task(_trigger_broadcast())

        async with client.stream("GET", f"/api/logs/stream?{filters}&max_events=2") as response:
            assert response.status_code == 200
            lines = []
            async for line in response.aiter_lines():
                if line.strip():
                    lines.append(line.strip())

            assert not any("Ignored log 3" in line for line in lines)
            assert any("Filtered log 1" in line for line in lines)
            assert any("Filtered log 2" in line for line in lines)

        await broadcast_task

    @pytest.mark.asyncio
    async def test_log_facets_returns_full_database_distinct_items_and_mappings(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        ts1 = (now_utc - datetime.timedelta(hours=3)).isoformat()
        ts2 = (now_utc - datetime.timedelta(hours=2)).isoformat()
        ts3 = (now_utc - datetime.timedelta(hours=1)).isoformat()

        test_entries = [
            {
                "timestamp": ts1,
                "received_at": ts1,
                "source_ip": "192.168.1.50",
                "source_alias": "homelab-host",
                "app_name": "nginx",
                "facility": 1,
                "severity": 3,
                "message": "Nginx upstream error",
                "raw": f"<11>1 {ts1} homelab-host nginx - - - error",
            },
            {
                "timestamp": ts2,
                "received_at": ts2,
                "source_ip": "192.168.1.60",
                "source_alias": "pve-node1",
                "app_name": "corosync",
                "facility": 0,
                "severity": 2,
                "message": "Corosync quorum lost",
                "raw": f"<10>1 {ts2} pve-node1 corosync - - - quorum lost",
            },
            {
                "timestamp": ts3,
                "received_at": ts3,
                "source_ip": "172.22.2.4",
                "source_alias": "NPM",
                "app_name": "nginx-proxy",
                "facility": 1,
                "severity": 6,
                "message": "GET 200 OK",
                "raw": "raw npm",
            },
        ]
        _seed_logs(db_file, test_entries)

        with open_db(db_file, connect=sqlite3.connect) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO host_aliases (ip, alias, created_at) VALUES (?, ?, ?)",
                ("172.22.2.4", "NPM", ts1),
            )

        response = await client.get("/api/logs/facets")
        assert response.status_code == 200
        data = response.json()

        assert "sources" in data
        assert "apps" in data
        assert "host_to_apps" in data
        assert "app_to_hosts" in data

        assert "homelab-host" in data["sources"]
        assert "pve-node1" in data["sources"]
        assert "NPM" in data["sources"]
        assert "172.22.2.4" not in data["sources"]
        assert "nginx" in data["apps"]
        assert "corosync" in data["apps"]
        assert "nginx-proxy" in data["apps"]

        assert "nginx" in data["host_to_apps"]["homelab-host"]
        assert "corosync" in data["host_to_apps"]["pve-node1"]
        assert "nginx-proxy" in data["host_to_apps"]["NPM"]
        assert "172.22.2.4" not in data["host_to_apps"]

        assert "homelab-host" in data["app_to_hosts"]["nginx"]
        assert "pve-node1" in data["app_to_hosts"]["corosync"]
        assert "NPM" in data["app_to_hosts"]["nginx-proxy"]

    @pytest.mark.asyncio
    async def test_log_facets_unions_configured_host_aliases_with_recent_facets(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Active configured host aliases (and their historical logs/apps) must union with recent 7-day facets."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        recent_ts = (now_utc - datetime.timedelta(hours=1)).isoformat()
        old_ts = (now_utc - datetime.timedelta(days=20)).isoformat()

        test_entries = [
            # Recent log within 7 days from an unaliased active container
            {
                "timestamp": recent_ts,
                "received_at": recent_ts,
                "source_ip": "10.0.0.5",
                "source_alias": "active-k8s",
                "app_name": "coredns",
                "facility": 1,
                "severity": 6,
                "message": "dns query answered",
                "raw": "dns query answered",
            },
            # Historical log (> 7 days ago, e.g. 20 days ago) from a configured host alias that logs infrequently (e.g. monthly backup)
            {
                "timestamp": old_ts,
                "received_at": old_ts,
                "source_ip": "192.168.1.99",
                "source_alias": "truenas-backup",
                "app_name": "zfs-scrub",
                "facility": 1,
                "severity": 4,
                "message": "Scrub finished with 0 errors",
                "raw": "Scrub finished",
            },
        ]
        _seed_logs(db_file, test_entries)

        with open_db(db_file, connect=sqlite3.connect) as conn:
            # 1. Configured host alias with historical logs (> 7 days old)
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, ?)",
                ("192.168.1.99", "truenas-backup", recent_ts),
            )
            # 2. Configured host alias that has NEVER logged anything yet
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, ?)",
                ("192.168.1.254", "switch-core", recent_ts),
            )
            conn.commit()

        response = await client.get("/api/logs/facets")
        assert response.status_code == 200
        data = response.json()

        # All 3 systems must be in sources
        assert "active-k8s" in data["sources"]
        assert "truenas-backup" in data["sources"]
        assert "switch-core" in data["sources"]

        # Apps should include both recent coredns and historical zfs-scrub
        assert "coredns" in data["apps"]
        assert "zfs-scrub" in data["apps"]

        # host_to_apps mappings
        assert "coredns" in data["host_to_apps"]["active-k8s"]
        assert "zfs-scrub" in data["host_to_apps"]["truenas-backup"]
        assert data["host_to_apps"]["switch-core"] == []

        # app_to_hosts mappings
        assert "active-k8s" in data["app_to_hosts"]["coredns"]
        assert "truenas-backup" in data["app_to_hosts"]["zfs-scrub"]

    @pytest.mark.asyncio
    async def test_log_facets_canonicalizes_historical_raw_ip_logs(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Historical logs containing raw IP in source_alias or source_ip must resolve to configured alias."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        recent_ts = (now_utc - datetime.timedelta(hours=1)).isoformat()
        old_ts = (now_utc - datetime.timedelta(days=30)).isoformat()

        test_entries = [
            # Recent log for an unrelated host
            {
                "timestamp": recent_ts,
                "received_at": recent_ts,
                "source_ip": "10.0.0.1",
                "source_alias": "gateway",
                "app_name": "dnsmasq",
                "facility": 1,
                "severity": 6,
                "message": "query",
                "raw": "query",
            },
            # Historical log where source_alias was saved as raw IP (before alias was configured)
            {
                "timestamp": old_ts,
                "received_at": old_ts,
                "source_ip": "192.168.1.50",
                "source_alias": "192.168.1.50",
                "app_name": "smartd",
                "facility": 1,
                "severity": 4,
                "message": "Disk healthy",
                "raw": "Disk healthy",
            },
            # Historical log where source_ip is empty but source_alias is raw IP
            {
                "timestamp": old_ts,
                "received_at": old_ts,
                "source_ip": "",
                "source_alias": "192.168.1.50",
                "app_name": "zfs-scrub",
                "facility": 1,
                "severity": 4,
                "message": "Scrub done",
                "raw": "Scrub done",
            },
        ]
        _seed_logs(db_file, test_entries)

        with open_db(db_file, connect=sqlite3.connect) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, ?)",
                ("192.168.1.50", "nas-box", recent_ts),
            )
            conn.commit()

        response = await client.get("/api/logs/facets")
        assert response.status_code == 200
        data = response.json()

        # "nas-box" must be in sources; raw IP "192.168.1.50" must NOT be in sources
        assert "nas-box" in data["sources"]
        assert "192.168.1.50" not in data["sources"]
        assert "gateway" in data["sources"]

        # Both apps from historical logs must appear and be mapped to "nas-box"
        assert "smartd" in data["apps"]
        assert "zfs-scrub" in data["apps"]
        assert "smartd" in data["host_to_apps"]["nas-box"]
        assert "zfs-scrub" in data["host_to_apps"]["nas-box"]
        assert "192.168.1.50" not in data["host_to_apps"]

        # app_to_hosts should map to "nas-box", not the raw IP
        assert "nas-box" in data["app_to_hosts"]["smartd"]
        assert "nas-box" in data["app_to_hosts"]["zfs-scrub"]
        assert "192.168.1.50" not in data["app_to_hosts"]["smartd"]

    @pytest.mark.asyncio
    async def test_log_facets_resolves_stale_source_alias_during_background_update(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """
        When an alias is modified while logs still contain an older source_alias in SQLite,
        facets must resolve the host to the active alias and omit the stale alias.
        """
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        recent_ts = (now_utc - datetime.timedelta(hours=1)).isoformat()

        test_entries = [
            {
                "timestamp": recent_ts,
                "received_at": recent_ts,
                "source_ip": "192.168.1.50",
                "source_alias": "nas-legacy-name",
                "app_name": "samba",
                "facility": 1,
                "severity": 6,
                "message": "SMB connection established",
                "raw": "SMB connection established",
            },
        ]
        _seed_logs(db_file, test_entries)

        with open_db(db_file, connect=sqlite3.connect) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, ?)",
                ("192.168.1.50", "nas-renamed", recent_ts),
            )
            conn.commit()

        response = await client.get("/api/logs/facets")
        assert response.status_code == 200
        data = response.json()

        assert "nas-renamed" in data["sources"]
        assert "nas-legacy-name" not in data["sources"]
        assert "192.168.1.50" not in data["sources"]
        assert "samba" in data["host_to_apps"].get("nas-renamed", [])
        assert "nas-legacy-name" not in data["host_to_apps"]
        assert "nas-renamed" in data["app_to_hosts"].get("samba", [])
        assert "nas-legacy-name" not in data["app_to_hosts"].get("samba", [])


    @pytest.mark.asyncio
    async def test_log_facets_preserves_infrequent_unaliased_hosts_beyond_seven_days(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Issue 6: An unaliased host with only 1 log beyond 7 days (e.g. 25 days old) within retention must be discovered."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        recent_ts = (now_utc - datetime.timedelta(hours=1)).isoformat()
        old_ts = (now_utc - datetime.timedelta(days=25)).isoformat()

        test_entries = [
            # Active host logging recently
            {
                "timestamp": recent_ts,
                "received_at": recent_ts,
                "source_ip": "10.0.0.1",
                "source_alias": "primary-server",
                "app_name": "nginx",
                "facility": 1,
                "severity": 6,
                "message": "request handled",
                "raw": "request handled",
            },
            # Infrequent UNALIASED host that logged only once 25 days ago
            {
                "timestamp": old_ts,
                "received_at": old_ts,
                "source_ip": "192.168.1.200",
                "source_alias": "quarterly-backup-vm",
                "app_name": "borgbackup",
                "facility": 1,
                "severity": 4,
                "message": "backup completed",
                "raw": "backup completed",
            },
            # Host that logged only with empty app_name
            {
                "timestamp": old_ts,
                "received_at": old_ts,
                "source_ip": "192.168.1.201",
                "source_alias": "sensor-device",
                "app_name": "",
                "facility": 1,
                "severity": 5,
                "message": "temperature 22C",
                "raw": "temperature 22C",
            },
        ]
        _seed_logs(db_file, test_entries)

        response = await client.get("/api/logs/facets")
        assert response.status_code == 200
        data = response.json()

        # Both unaliased historical host and sensor device must be present in sources
        assert "primary-server" in data["sources"]
        assert "quarterly-backup-vm" in data["sources"]
        assert "sensor-device" in data["sources"]

        # Borgbackup app must be present
        assert "nginx" in data["apps"]
        assert "borgbackup" in data["apps"]

        # Mappings
        assert "nginx" in data["host_to_apps"]["primary-server"]
        assert "borgbackup" in data["host_to_apps"]["quarterly-backup-vm"]
        assert data["host_to_apps"]["sensor-device"] == []

        assert "primary-server" in data["app_to_hosts"]["nginx"]
        assert "quarterly-backup-vm" in data["app_to_hosts"]["borgbackup"]

    @pytest.mark.asyncio
    async def test_log_facets_preserves_host_when_alias_equals_ip(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Edge case: When an alias in host_aliases equals the IP address, it must not be pruned from sources or host_to_apps."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        ts = (now_utc - datetime.timedelta(days=5)).isoformat()

        test_entries = [
            {
                "timestamp": ts,
                "received_at": ts,
                "source_ip": "10.0.0.99",
                "source_alias": "10.0.0.99",
                "app_name": "coredns",
                "facility": 1,
                "severity": 6,
                "message": "dns query",
                "raw": "dns query",
            }
        ]
        _seed_logs(db_file, test_entries)

        with open_db(db_file, connect=sqlite3.connect) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, notes, created_at) VALUES (?, ?, ?, ?)",
                ("10.0.0.99", "10.0.0.99", "Self-referential alias note", ts),
            )
            conn.commit()

        response = await client.get("/api/logs/facets")
        assert response.status_code == 200
        data = response.json()

        assert "10.0.0.99" in data["sources"]
        assert "coredns" in data["apps"]
        assert "coredns" in data["host_to_apps"]["10.0.0.99"]
        assert "10.0.0.99" in data["app_to_hosts"]["coredns"]

    @pytest.mark.asyncio
    async def test_logs_datetime_parameters_validation(self, client: AsyncClient, auth_cookie: dict):
        """Validates ISO-8601 or relative time formatting for from and to query params on /api/logs."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])

        # Valid ISO datetime
        res_valid = await client.get(
            "/api/logs",
            params={"from": "2026-09-08T00:00:00Z", "to": "2026-09-09T00:00:00+00:00"},
        )
        assert res_valid.status_code == 200

        # Malformed 'from' parameter
        res_bad_from = await client.get("/api/logs", params={"from": "invalid-datetime"})
        assert res_bad_from.status_code == 422
        assert "Invalid datetime format" in res_bad_from.json()["detail"]

        # Malformed 'to' parameter
        res_bad_to = await client.get("/api/logs", params={"to": "the day before"})
        assert res_bad_to.status_code == 422
        assert "Invalid datetime format" in res_bad_to.json()["detail"]

    @pytest.mark.asyncio
    async def test_source_filter_decouples_docker_and_syslog_on_same_ip(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Verifies filtering by Syslog or Docker alias never returns the other's logs even when sharing the same host IP."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        ts1 = (now_utc - datetime.timedelta(minutes=2)).isoformat()
        ts2 = (now_utc - datetime.timedelta(minutes=1)).isoformat()

        with open_db(db_file, connect=sqlite3.connect) as conn:
            # 1. Host aliases (Syslog)
            conn.execute(
                "INSERT OR REPLACE INTO host_aliases (ip, alias, notes, created_at) VALUES (?, ?, ?, ?)",
                ("192.168.1.50", "host-a-new", "Host A Syslog", ts1),
            )
            # 2. Docker endpoint (Docker)
            conn.execute(
                """
                INSERT OR REPLACE INTO docker_endpoints (
                    id, name, url, source_alias, enabled, tls_enabled, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (2, "Host A Docker", "tcp://192.168.1.50:2375", "host-a-docker-new", 1, 0, ts1, ts1),
            )
            # 3. Seed Syslog log
            insert_logs_sql(conn, """
                INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts1, ts1, "192.168.1.50", "host-a-new", "unraid-os", 1, 6, "Array started cleanly", "<14>1 unraid-os Array started cleanly"),
            )
            # 4. Seed Docker log on the same host IP
            insert_logs_sql(conn, """
                INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts2, ts2, "192.168.1.50", "host-a-docker-new", "plex-container", 1, 6, "Plex Media Server ready", "Plex Media Server ready"),
            )
            conn.commit()

        # Filtering by Syslog alias returns ONLY Syslog log
        res_syslog = await client.get("/api/logs", params={"source": "host-a-new"})
        assert res_syslog.status_code == 200
        data_syslog = res_syslog.json()
        assert data_syslog["total"] == 1
        assert data_syslog["logs"][0]["source_alias"] == "host-a-new"
        assert data_syslog["logs"][0]["app_name"] == "unraid-os"

        # Filtering by Docker alias returns ONLY Docker log
        res_docker = await client.get("/api/logs", params={"source": "host-a-docker-new"})
        assert res_docker.status_code == 200
        data_docker = res_docker.json()
        assert data_docker["total"] == 1
        assert data_docker["logs"][0]["source_alias"] == "host-a-docker-new"
        assert data_docker["logs"][0]["app_name"] == "plex-container"

        # Facets correctly distinguish host identities and their app scopes
        res_facets = await client.get("/api/logs/facets")
        assert res_facets.status_code == 200
        facets = res_facets.json()
        assert "host-a-new" in facets["sources"]
        assert "host-a-docker-new" in facets["sources"]
        assert "unraid-os" in facets["host_to_apps"]["host-a-new"]
        assert "plex-container" not in facets["host_to_apps"]["host-a-new"]
        assert "plex-container" in facets["host_to_apps"]["host-a-docker-new"]
        assert "unraid-os" not in facets["host_to_apps"]["host-a-docker-new"]




# ===================================================================
# 4. Time bounds, FTS error handling and database busy mapping
# ===================================================================

class _LockedFtsCursor:
    """Cursor proxy that fails every FTS MATCH statement with a lock error."""

    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, sql, *args, **kwargs):
        if "MATCH" in sql:
            raise sqlite3.OperationalError("database is locked")
        return self._cursor.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _LockedFtsConnection:
    """Connection proxy whose FTS MATCH statements fail with a lock error."""

    def __init__(self, conn):
        self._conn = conn

    def cursor(self):
        return _LockedFtsCursor(self._conn.cursor())

    def execute(self, sql, *args, **kwargs):
        if "MATCH" in sql:
            raise sqlite3.OperationalError("database is locked")
        return self._conn.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _patch_locked_fts(monkeypatch, module) -> None:
    """Make FTS statements fail as locked, for module's own queries and its searches."""
    from app.api import deps

    real_run_db_query = deps.run_db_query

    async def _locked_run_db_query(fn, *args, **kwargs):
        return await real_run_db_query(lambda conn: fn(_LockedFtsConnection(conn)), *args, **kwargs)

    monkeypatch.setattr(module, "run_db_query", _locked_run_db_query)
    # Searches reach run_db_query through run_search_query, which imports it from deps
    monkeypatch.setattr(deps, "run_db_query", _locked_run_db_query)
    # The logs are in day files, each read through its own connection
    import dataclasses

    from app.services import day_store

    real_parts = day_store.parts
    monkeypatch.setattr(
        day_store,
        "parts",
        lambda *a, **kw: [dataclasses.replace(p, _conn=_LockedFtsConnection(p.conn)) for p in real_parts(*a, **kw)],
    )


def _utc_row(ts: str, app_name: str = "web", message: str = "boundary row") -> dict:
    return {
        "timestamp": ts,
        "received_at": ts,
        "source_ip": "10.0.0.1",
        "source_alias": "srv1",
        "app_name": app_name,
        "facility": 1,
        "severity": 6,
        "message": message,
        "raw": message,
    }


class TestTimeBoundsAndErrors:

    @pytest.mark.asyncio
    async def test_row_exactly_at_browser_bound_is_included(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """The browser sends toISOString() (milliseconds and Z); a row stored at that instant must match."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        stored = datetime.datetime(2026, 10, 15, 12, 0, tzinfo=datetime.timezone.utc).isoformat()
        _seed_logs(tmp_path / "logs.db", [_utc_row(stored)])

        res_from = await client.get("/api/logs", params={"from": "2026-10-15T12:00:00.000Z"})
        assert res_from.status_code == 200
        assert res_from.json()["total"] == 1

        res_to = await client.get("/api/logs", params={"to": "2026-10-15T12:00:00.000Z"})
        assert res_to.status_code == 200
        assert res_to.json()["total"] == 1

    @pytest.mark.asyncio
    async def test_offset_bounds_are_converted_to_utc(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        inside = datetime.datetime(2026, 10, 15, 10, 30, tzinfo=datetime.timezone.utc).isoformat()
        outside = datetime.datetime(2026, 10, 15, 11, 30, tzinfo=datetime.timezone.utc).isoformat()
        _seed_logs(tmp_path / "logs.db", [_utc_row(inside, message="inside"), _utc_row(outside, message="outside")])

        # 12:00+02:00 to 13:00+02:00 is 10:00 to 11:00 UTC
        res = await client.get(
            "/api/logs",
            params={"from": "2026-10-15T12:00:00+02:00", "to": "2026-10-15T13:00:00+02:00"},
        )
        assert res.status_code == 200
        assert [log["message"] for log in res.json()["logs"]] == ["inside"]

    @pytest.mark.asyncio
    async def test_relative_from_is_accepted(self, client: AsyncClient, auth_cookie: dict, tmp_path: Path):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        now = datetime.datetime.now(datetime.timezone.utc)
        recent = (now - datetime.timedelta(minutes=10)).isoformat()
        old = (now - datetime.timedelta(hours=3)).isoformat()
        _seed_logs(tmp_path / "logs.db", [_utc_row(recent, message="recent"), _utc_row(old, message="old")])

        res = await client.get("/api/logs", params={"from": "1h"})
        assert res.status_code == 200
        assert [log["message"] for log in res.json()["logs"]] == ["recent"]

    @pytest.mark.asyncio
    async def test_delete_preview_count_matches_list_at_boundaries(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        rows = [
            _utc_row(datetime.datetime(2026, 10, 15, 10, 0, tzinfo=datetime.timezone.utc).isoformat()),
            _utc_row(datetime.datetime(2026, 10, 15, 10, 30, 0, 250000, tzinfo=datetime.timezone.utc).isoformat()),
            _utc_row(datetime.datetime(2026, 10, 15, 11, 0, tzinfo=datetime.timezone.utc).isoformat()),
            _utc_row(datetime.datetime(2026, 10, 15, 11, 0, 1, tzinfo=datetime.timezone.utc).isoformat()),
        ]
        _seed_logs(tmp_path / "logs.db", rows)

        bounds = {"from": "2026-10-15T12:00:00.000+02:00", "to": "2026-10-15T11:00:00.000Z"}
        res_list = await client.get("/api/logs", params=bounds)
        assert res_list.status_code == 200
        assert res_list.json()["total"] == 3

        res_preview = await client.post("/api/logs/delete/preview", json=bounds)
        assert res_preview.status_code == 200
        assert res_preview.json()["matched_count"] == 3

        res_delete = await client.post("/api/logs/delete", json=bounds)
        assert res_delete.status_code == 200
        assert res_delete.json()["deleted_count"] == 3

    @pytest.mark.asyncio
    async def test_fts_lock_error_returns_503_not_empty_results(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, monkeypatch
    ):
        """Only FTS syntax errors fall back to escaped tokens; a locked database is reported as busy."""
        from app.api import logs as logs_mod

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        _seed_logs(tmp_path / "logs.db", [_utc_row("2026-10-15T12:00:00+00:00")])
        _patch_locked_fts(monkeypatch, logs_mod)

        res = await client.get("/api/logs", params={"query": "boundary"})
        assert res.status_code == 503
        assert "locked" not in res.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_delete_routes_map_lock_errors_to_503(
        self, client: AsyncClient, auth_cookie: dict, monkeypatch
    ):
        from app.api import logs as logs_mod

        async def _locked(*args, **kwargs):
            raise sqlite3.OperationalError("database is locked")

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        monkeypatch.setattr(logs_mod, "execute_delete_logs_async", _locked)
        monkeypatch.setattr(logs_mod, "count_matching_logs_async", _locked)

        res_batch = await client.post("/api/logs/delete", json={"apps": ["web"]})
        assert res_batch.status_code == 503
        assert "busy" in res_batch.json()["detail"].lower()

        res_single = await client.delete("/api/logs/1")
        assert res_single.status_code == 503

        res_preview = await client.post("/api/logs/delete/preview", json={"apps": ["web"]})
        assert res_preview.status_code == 503


class TestAliasLessContext:

    def _seed_two_aliasless_hosts(self, db_file: Path) -> None:
        rows = []
        for i in range(1, 8):
            ip = "10.0.0.1" if i % 2 else "10.0.0.2"
            row = _utc_row(f"2026-10-15T12:00:0{i}+00:00", message=f"line {i} from {ip}")
            row["source_ip"] = ip
            row["source_alias"] = ""
            rows.append(row)
        _seed_logs(db_file, rows)

    @pytest.mark.asyncio
    async def test_context_for_aliasless_log_stays_on_target_host(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        self._seed_two_aliasless_hosts(tmp_path / "logs.db")

        # id 3 is from 10.0.0.1; its neighbours on that host are ids 1 and 5
        res = await client.get("/api/logs/3/context", params={"lines": 4})
        assert res.status_code == 200
        logs = res.json()["logs"]
        assert {log["source_ip"] for log in logs} == {"10.0.0.1"}
        assert [log["id"] for log in logs] == [1, 3, 5, 7]

    @pytest.mark.asyncio
    async def test_context_lines_one_returns_one_line_each_side(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        self._seed_two_aliasless_hosts(tmp_path / "logs.db")

        res = await client.get("/api/logs/3/context", params={"lines": 1})
        assert res.status_code == 200
        assert [log["id"] for log in res.json()["logs"]] == [1, 3, 5]


class TestSseLimitsAndPayload:

    @pytest.mark.asyncio
    async def test_21st_stream_gets_503(self, client: AsyncClient, auth_cookie: dict):
        from app.core.sse import MAX_SSE_SUBSCRIBERS

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        assert MAX_SSE_SUBSCRIBERS == 20
        queues = [await sse_manager.subscribe() for _ in range(MAX_SSE_SUBSCRIBERS)]
        try:
            res = await client.get("/api/logs/stream", params={"max_events": 1})
            assert res.status_code == 503
            assert sse_manager.subscriber_count() == MAX_SSE_SUBSCRIBERS
        finally:
            for q in queues:
                await sse_manager.unsubscribe(q)

    @pytest.mark.asyncio
    async def test_subscriber_cap_is_enforced_by_the_broadcaster(self):
        from app.core.sse import MAX_SSE_SUBSCRIBERS, SSESubscriberLimitError

        queues = [await sse_manager.subscribe() for _ in range(MAX_SSE_SUBSCRIBERS)]
        with pytest.raises(SSESubscriberLimitError):
            await sse_manager.subscribe()
        await sse_manager.unsubscribe(queues.pop())
        queues.append(await sse_manager.subscribe())
        assert sse_manager.subscriber_count() == MAX_SSE_SUBSCRIBERS

    @pytest.mark.asyncio
    async def test_streamed_event_has_no_internal_keys(self, client: AsyncClient, auth_cookie: dict):
        import json as json_mod

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        entry = {
            "id": 7,
            "timestamp": "2026-10-15T12:00:00+00:00",
            "received_at": "2026-10-15T12:00:00+00:00",
            "source_ip": "10.0.0.1",
            "source_alias": "srv1",
            "app_name": "web",
            "facility": 1,
            "severity": 3,
            "message": "internal keys test",
            "raw": "raw",
            "_epoch_ts": 1.0,
        }

        async def _broadcast_then_mutate():
            for _ in range(50):
                if sse_manager.subscriber_count() > 0:
                    break
                await asyncio.sleep(0.01)
            await sse_manager.broadcast_batch([entry])
            # The alert evaluator adds private keys to the shared dict after the broadcast
            entry["_skip_alert_rules"] = True

        task = asyncio.create_task(_broadcast_then_mutate())
        async with client.stream("GET", "/api/logs/stream", params={"max_events": 1}) as response:
            data_lines = [line[len("data: "):] async for line in response.aiter_lines() if line.startswith("data: ")]
        await task

        assert len(data_lines) == 1
        payload = json_mod.loads(data_lines[0])
        assert payload["message"] == "internal keys test"
        assert not [k for k in payload if k.startswith("_")]

    @pytest.mark.asyncio
    async def test_stream_says_how_many_entries_it_skipped(self, client: AsyncClient, auth_cookie: dict):
        """When a stream falls behind and its queue drops entries, the browser is told how many."""
        import json as json_mod

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        batch = [
            {
                "id": n,
                "timestamp": "2026-10-15T12:00:00+00:00",
                "received_at": "2026-10-15T12:00:00+00:00",
                "source_ip": "10.0.0.1",
                "source_alias": "srv1",
                "app_name": "web" if n % 2 else "db",
                "facility": 1,
                "severity": 6,
                "message": f"flood {n}",
                "raw": "raw",
            }
            for n in range(1400)
        ]

        async def _flood():
            for _ in range(50):
                if sse_manager.subscriber_count() > 0:
                    break
                await asyncio.sleep(0.01)
            # One batch larger than the stream's queue of 500
            await sse_manager.broadcast_batch(batch)

        task = asyncio.create_task(_flood())
        # Filtered to one app: 700 entries match, so 200 are skipped
        async with client.stream("GET", "/api/logs/stream", params={"app_name": "web", "max_events": 500}) as response:
            lines = [line async for line in response.aiter_lines() if line.strip()]
        await task

        assert lines[0] == "event: skipped"
        assert json_mod.loads(lines[1][len("data: "):]) == {"count": 200}
        payloads = [json_mod.loads(line[len("data: "):]) for line in lines[2:] if line.startswith("data: ")]
        assert len(payloads) == 500
        assert {p["app_name"] for p in payloads} == {"web"}
        assert payloads[0]["message"] == "flood 401"

    @pytest.mark.asyncio
    async def test_queued_entries_are_sent_together_filtered_and_in_order(self, auth_cookie: dict):
        import json as json_mod

        app = create_app()
        bodies: list[bytes] = []

        async def recording_app(scope, receive, send):
            async def recording_send(message):
                if message["type"] == "http.response.body" and message.get("body"):
                    bodies.append(message["body"])
                await send(message)

            await app(scope, receive, recording_send)

        client = AsyncClient(
            transport=ASGITransport(app=recording_app),
            base_url="http://test",
            headers={"X-Requested-With": "XMLHttpRequest"},
            cookies=auth_cookie,
        )
        batch = [
            {"id": n, "source_ip": "10.0.0.1", "source_alias": "srv1", "app_name": app, "severity": 6, "message": f"m{n}"}
            for n, app in enumerate(["web", "db", "web", "web", "db", "web"], start=1)
        ]

        async def _broadcast():
            for _ in range(50):
                if sse_manager.subscriber_count() > 0:
                    break
                await asyncio.sleep(0.01)
            await sse_manager.broadcast_batch(batch)

        task = asyncio.create_task(_broadcast())
        async with client:
            response = await client.get("/api/logs/stream", params={"max_events": 3, "app_name": "web"})
        await task

        body = response.text
        ids = [json_mod.loads(line[len("data: "):])["id"] for line in body.splitlines() if line.startswith("data: ")]
        assert ids == [1, 3, 4]
        assert body.count("event: log\n") == 3
        assert len([b for b in bodies if b"event: log" in b]) == 1

    def test_ping_interval_is_15_seconds(self):
        from app.api import logs as logs_mod

        assert logs_mod.SSE_PING_INTERVAL_SECONDS == 15

    @pytest.mark.asyncio
    async def test_idle_stream_pings_with_an_event_the_page_can_see(self, client, auth_cookie, monkeypatch):
        """A ping is an event with an empty data line: a comment or a data-less event never reaches page code."""
        from app.api import logs as logs_mod

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        monkeypatch.setattr(logs_mod, "SSE_PING_INTERVAL_SECONDS", 0.02)

        async def _broadcast_after_pings():
            for _ in range(200):
                if sse_manager.subscriber_count() > 0:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.1)
            await sse_manager.broadcast({"id": 1, "message": "after the pings", "severity": 6})

        task = asyncio.create_task(_broadcast_after_pings())
        response = await client.get("/api/logs/stream", params={"max_events": 1})
        await task

        body = response.text
        assert body.startswith("event: ping\ndata:\n\n")
        assert ": ping" not in body.splitlines()
        assert "after the pings" in body.split("event: log\n", 1)[1]


class TestUiFilterValueCap:
    """The web UI list and stream routes refuse more than 500 source or app_name values."""

    @pytest.fixture(autouse=True)
    def _log_in(self, client, auth_cookie):
        client.cookies.update(auth_cookie)

    @pytest.mark.parametrize("param", ["source", "app_name"])
    @pytest.mark.asyncio
    async def test_list_over_cap_is_422(self, client, param):
        values = [f"v{i}" for i in range(501)]
        res = await client.get("/api/logs", params={param: values})
        assert res.status_code == 422
        assert param in res.json()["detail"]
        assert "500" in res.json()["detail"]

    @pytest.mark.parametrize("param", ["source", "app_name"])
    @pytest.mark.asyncio
    async def test_list_at_cap_works(self, client, param):
        values = [f"v{i}" for i in range(500)]
        res = await client.get("/api/logs", params={param: values})
        assert res.status_code == 200

    @pytest.mark.asyncio
    async def test_list_comma_separated_values_count_too(self, client):
        joined = ",".join(f"v{i}" for i in range(501))
        res = await client.get("/api/logs", params={"source": joined})
        assert res.status_code == 422

    @pytest.mark.parametrize("param", ["source", "app_name"])
    @pytest.mark.asyncio
    async def test_stream_over_cap_is_422(self, client, param):
        values = [f"v{i}" for i in range(501)]
        res = await client.get(
            "/api/logs/stream", params={param: values, "max_events": 0}
        )
        assert res.status_code == 422
        assert param in res.json()["detail"]

    @pytest.mark.parametrize("param", ["source", "app_name"])
    @pytest.mark.asyncio
    async def test_stream_at_cap_works(self, client, param):
        values = [f"v{i}" for i in range(500)]
        async with client.stream(
            "GET", "/api/logs/stream", params={param: values, "max_events": 0}
        ) as response:
            assert response.status_code == 200


# ===================================================================
# Search prefixes shared with the live stream
# ===================================================================

class TestSearchPrefixAliases:

    @staticmethod
    def _entries() -> list[dict]:
        def row(minute: int, alias: str, app: str, message: str) -> dict:
            return {
                "timestamp": f"2026-10-20T10:0{minute}:00Z",
                "received_at": f"2026-10-20T10:0{minute}:01Z",
                "source_ip": "10.0.0.9",
                "source_alias": alias,
                "app_name": app,
                "facility": 1,
                "severity": 4,
                "message": message,
                "raw": message,
            }

        return [
            row(0, "pve1", "nginx", "upstream connection refused"),
            row(1, "pve-node2", "sshd", "session opened for user root"),
            row(2, "nas", "nginx", "worker started"),
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "query, expected_messages",
        [
            ("host:pve1", {"upstream connection refused"}),
            ("source:pve1", {"upstream connection refused"}),
            ("HOST:pve1", {"upstream connection refused"}),
            ("source_alias:pve1", {"upstream connection refused"}),
            ("app:sshd", {"session opened for user root"}),
            ("app:nginx", {"upstream connection refused", "worker started"}),
            ("msg:refused", {"upstream connection refused"}),
            ("message:refused", {"upstream connection refused"}),
            ("app:nginx AND host:nas", {"worker started"}),
        ],
    )
    async def test_prefix_aliases_filter_history(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, query, expected_messages
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        _seed_logs(tmp_path / "logs.db", self._entries())

        res = await client.get("/api/logs", params={"query": query})
        assert res.status_code == 200
        assert {log["message"] for log in res.json()["logs"]} == expected_messages

    @pytest.mark.asyncio
    async def test_host_prefix_returns_that_hosts_rows(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        _seed_logs(tmp_path / "logs.db", self._entries())

        res = await client.get("/api/logs", params={"query": "host:nas"})
        assert res.status_code == 200
        data = res.json()
        assert data["total"] == 1
        assert data["logs"][0]["source_alias"] == "nas"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("query", ["pve-node2", "host:pve-node2", "source:pve-node2"])
    async def test_hyphenated_terms_do_not_error(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, query
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        _seed_logs(tmp_path / "logs.db", self._entries())

        res = await client.get("/api/logs", params={"query": query})
        assert res.status_code == 200
        data = res.json()
        assert [log["source_alias"] for log in data["logs"]] == ["pve-node2"]

    @pytest.mark.asyncio
    async def test_unknown_prefix_is_still_literal_text(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        _seed_logs(tmp_path / "logs.db", self._entries())

        res = await client.get("/api/logs", params={"query": "hostname:pve1"})
        assert res.status_code == 200
        assert res.json()["total"] == 0


class TestSearchBooleanOperators:
    """Pins how history search groups AND, OR and NOT (FTS5 precedence, tightest first: words side
    by side, NOT, AND, OR). The live stream filter (matchesSearchQuery in LiveLogStream.tsx)
    mirrors it for incoming rows."""

    MESSAGES = [
        "alpha",
        "bravo",
        "charlie",
        "alpha charlie",
        "bravo charlie",
        "alpha bravo",
        "alpha bravo charlie",
    ]

    @classmethod
    def _entries(cls) -> list[dict]:
        return [
            {
                "timestamp": f"2026-10-20T10:0{i}:00Z",
                "received_at": f"2026-10-20T10:0{i}:01Z",
                "source_ip": "10.0.0.9",
                "source_alias": "h1",
                "app_name": "svc",
                "facility": 1,
                "severity": 4,
                "message": message,
                "raw": message,
            }
            for i, message in enumerate(cls.MESSAGES)
        ]

    @pytest.mark.asyncio
    async def test_group_beside_a_term_with_punctuation(self, client: AsyncClient, auth_cookie: dict, tmp_path: Path):
        # user=root must be quoted for FTS5; unquoted, the whole query fell back and found nothing
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        rows = self._entries()
        for row, message in zip(rows, ["failed user=root", "invalid user=root", "failed user=admin", "ok user=root"]):
            row["message"] = row["raw"] = message
        _seed_logs(tmp_path / "logs.db", rows[:4])

        res = await client.get("/api/logs", params={"query": "(failed OR invalid) user=root"})
        assert res.status_code == 200
        assert {log["message"] for log in res.json()["logs"]} == {"failed user=root", "invalid user=root"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "query, expected_messages",
        [
            ("alpha OR bravo", {"alpha", "bravo", "alpha charlie", "bravo charlie", "alpha bravo", "alpha bravo charlie"}),
            ("alpha or bravo", {"alpha", "bravo", "alpha charlie", "bravo charlie", "alpha bravo", "alpha bravo charlie"}),
            ("charlie NOT alpha", {"charlie", "bravo charlie"}),
            ("charlie not alpha", {"charlie", "bravo charlie"}),
            # OR binds loosest: alpha OR (bravo AND charlie)
            ("alpha OR bravo charlie", {"alpha", "alpha charlie", "alpha bravo", "alpha bravo charlie", "bravo charlie"}),
            ("alpha OR bravo AND charlie", {"alpha", "alpha charlie", "alpha bravo", "alpha bravo charlie", "bravo charlie"}),
            # NOT binds tighter than AND and OR: (alpha NOT bravo) AND charlie, (alpha NOT bravo) OR charlie
            ("alpha NOT bravo AND charlie", {"alpha charlie"}),
            # Words side by side (implicit AND) bind tightest of all: alpha NOT (bravo charlie)
            ("alpha NOT bravo charlie", {"alpha", "alpha charlie", "alpha bravo"}),
            ("alpha charlie NOT bravo", {"alpha charlie"}),
            ("alpha bravo OR charlie", {"alpha bravo", "alpha bravo charlie", "charlie", "alpha charlie", "bravo charlie"}),
            ("alpha NOT bravo OR charlie", {"alpha", "alpha charlie", "charlie", "bravo charlie", "alpha bravo charlie"}),
            ("alpha OR bravo NOT charlie", {"alpha", "alpha charlie", "alpha bravo", "alpha bravo charlie", "bravo"}),
            ("(alpha OR bravo) AND charlie", {"alpha charlie", "bravo charlie", "alpha bravo charlie"}),
            # A group beside a word or another group needs FTS5's explicit AND, which LogShed adds
            # (a beta tester's "(error OR timeout) host:pve-node2" returned nothing, 2026-11-26)
            ("(alpha OR bravo) charlie", {"alpha charlie", "bravo charlie", "alpha bravo charlie"}),
            ("charlie (alpha OR bravo)", {"alpha charlie", "bravo charlie", "alpha bravo charlie"}),
            ("(alpha OR bravo) (charlie)", {"alpha charlie", "bravo charlie", "alpha bravo charlie"}),
            ("(alpha OR bravo) msg:charlie", {"alpha charlie", "bravo charlie", "alpha bravo charlie"}),
            ('"alpha bravo"', {"alpha bravo", "alpha bravo charlie"}),
            ('"alpha bravo" OR charlie', {"alpha bravo", "alpha bravo charlie", "charlie", "alpha charlie", "bravo charlie"}),
        ],
    )
    async def test_operators_group_like_fts5(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, query, expected_messages
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        _seed_logs(tmp_path / "logs.db", self._entries())

        res = await client.get("/api/logs", params={"query": query})
        assert res.status_code == 200
        assert {log["message"] for log in res.json()["logs"]} == expected_messages

    WORD_MESSAGES = [
        "cron job started",
        "crontab updated",
        "microns measured",
        "acronym list",
        "disk full on node",
        "full disk",
        "key=value pair",
        "pve-node2 up",
        "caf\u00e9 ouvert",
    ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "query, expected_messages",
        [
            # A term matches the start of a word, never the middle of one
            ("cron", {"cron job started", "crontab updated"}),
            ("rons", set()),
            ("microns OR acronym NOT cron", {"microns measured", "acronym list"}),
            ("msg:cron", {"cron job started", "crontab updated"}),
            # Words side by side in any order; a quoted phrase as consecutive whole words
            ("disk full", {"disk full on node", "full disk"}),
            ('"disk full"', {"disk full on node"}),
            ('"disk fu"', set()),
            # Punctuation splits words, and the last word of the term is a prefix
            ("pve-node", {"pve-node2 up"}),
            ("key=val", {"key=value pair"}),
            # Accents are ignored, as the unicode61 tokenizer folds them
            ("cafe", {"caf\u00e9 ouvert"}),
        ],
    )
    async def test_terms_match_word_starts_like_fts5(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path, query, expected_messages
    ):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        template = self._entries()[0]
        entries = [
            {**template, "message": m, "raw": m, "timestamp": f"2026-10-20T11:0{i}:00Z"}
            for i, m in enumerate(self.WORD_MESSAGES)
        ]
        _seed_logs(tmp_path / "logs.db", entries)

        res = await client.get("/api/logs", params={"query": query})
        assert res.status_code == 200
        assert {log["message"] for log in res.json()["logs"]} == expected_messages


class TestSearchesStopWithTheirClient:

    @pytest.mark.asyncio
    async def test_search_watches_its_request(self, client: AsyncClient, auth_cookie: dict, monkeypatch):
        """The endpoint passes its request on, so a disconnected client stops its query."""
        from app.api import logs as logs_mod
        from app.services.log_query import run_search_query

        seen = []

        async def _spy(fn, request=None):
            seen.append(request)
            return await run_search_query(fn, request)

        monkeypatch.setattr(logs_mod, "run_search_query", _spy)
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        assert (await client.get("/api/logs", params={"query": "anything"})).status_code == 200
        assert len(seen) == 1 and hasattr(seen[0], "is_disconnected")
