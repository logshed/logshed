"""
Tests for LogShed targeted log deletion endpoints and service.
Covers single-line deletion, multi-line deletion, deletion by host,
by application, by time range, combined criteria, preview endpoint,
and FTS5 synchronization.
"""

import datetime
from pathlib import Path
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import pipeline as pipeline_mod
from app.core.config import get_db_path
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
from app.models import LogDeleteRequest
from tests.db_helpers import store_logs
from app.services import day_store, log_deletion
from app.services.fts_indexer import FTSIndexWorker, index_pending_logs, set_fts_worker
from tests.db_helpers import open_db, insert_logs_sql, insert_logs_sql_many, stored_logs, count_logs, fts_matches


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


def _seed_test_logs(db_path: Path, base_time: datetime.datetime = datetime.datetime(2026, 9, 1, 12, 0, 0)):
    """Seed sample logs across hosts, apps, and dates (from base_time on, one day apart)."""
    entries = [
        # Host pve1 - nginx
        {
            "timestamp": (base_time + datetime.timedelta(days=1)).isoformat(),
            "received_at": (base_time + datetime.timedelta(days=1)).isoformat(),
            "source_ip": "192.168.1.10",
            "source_alias": "pve1",
            "app_name": "nginx",
            "facility": 1,
            "severity": 3,
            "message": "Nginx connection timed out to backend upstream",
            "raw": "<11>Sep  2 12:00:00 pve1 nginx: Nginx connection timed out",
        },
        {
            "timestamp": (base_time + datetime.timedelta(days=2)).isoformat(),
            "received_at": (base_time + datetime.timedelta(days=2)).isoformat(),
            "source_ip": "192.168.1.10",
            "source_alias": "pve1",
            "app_name": "nginx",
            "facility": 1,
            "severity": 6,
            "message": "Nginx GET /index.html 200 OK",
            "raw": "<14>Sep  3 12:00:00 pve1 nginx: Nginx GET /index.html 200 OK",
        },
        # Host pve1 - sshd
        {
            "timestamp": (base_time + datetime.timedelta(days=3)).isoformat(),
            "received_at": (base_time + datetime.timedelta(days=3)).isoformat(),
            "source_ip": "192.168.1.10",
            "source_alias": "pve1",
            "app_name": "sshd",
            "facility": 4,
            "severity": 4,
            "message": "Failed password for root from 10.0.0.99 port 22",
            "raw": "<36>Sep  4 12:00:00 pve1 sshd: Failed password for root",
        },
        # Host pve2 - docker
        {
            "timestamp": (base_time + datetime.timedelta(days=4)).isoformat(),
            "received_at": (base_time + datetime.timedelta(days=4)).isoformat(),
            "source_ip": "192.168.1.20",
            "source_alias": "pve2",
            "app_name": "dockerd",
            "facility": 1,
            "severity": 6,
            "message": "Container started logshed-frontend",
            "raw": "<14>Sep  5 12:00:00 pve2 dockerd: Container started",
        },
        # Host pve2 - kernel
        {
            "timestamp": (base_time + datetime.timedelta(days=5)).isoformat(),
            "received_at": (base_time + datetime.timedelta(days=5)).isoformat(),
            "source_ip": "192.168.1.20",
            "source_alias": "pve2",
            "app_name": "kernel",
            "facility": 0,
            "severity": 2,
            "message": "Out of memory: Kill process 1234 (python)",
            "raw": "<2>Sep  6 12:00:00 pve2 kernel: Out of memory",
        },
    ]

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

    # Index into FTS5
    index_pending_logs(db_path)


# ===================================================================
# 1. Single Log Deletion
# ===================================================================

@pytest.mark.asyncio
async def test_delete_single_log_success(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    # Fetch initial logs
    list_res = await client.get("/api/logs")
    assert list_res.status_code == 200
    logs = list_res.json()["logs"]
    assert len(logs) == 5

    target_id = logs[0]["id"]

    # Delete single log
    del_res = await client.delete(f"/api/logs/{target_id}")
    assert del_res.status_code == 200
    data = del_res.json()
    assert data["status"] == "ok"
    assert data["deleted_count"] == 1

    # Verify deleted from logs
    check_res = await client.get("/api/logs")
    remaining = check_res.json()["logs"]
    assert len(remaining) == 4
    assert not any(log["id"] == target_id for log in remaining)

    # Verify deleted from FTS5
    conn = get_connection(db_path)
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM logs_fts WHERE rowid = ?", (target_id,))
    assert cursor.fetchone()[0] == 0
    conn.close()


@pytest.mark.asyncio
async def test_delete_single_log_not_found(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    del_res = await client.delete("/api/logs/999999")
    assert del_res.status_code == 404
    assert "not found" in del_res.json()["detail"].lower()


# ===================================================================
# 2. Multi-Log Deletion by IDs
# ===================================================================

@pytest.mark.asyncio
async def test_delete_multiple_logs_by_id(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    list_res = await client.get("/api/logs")
    logs = list_res.json()["logs"]
    ids_to_delete = [logs[0]["id"], logs[1]["id"]]

    del_res = await client.post(
        "/api/logs/delete",
        json={"log_ids": ids_to_delete},
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 2

    check_res = await client.get("/api/logs")
    remaining = check_res.json()["logs"]
    assert len(remaining) == 3
    for deleted_id in ids_to_delete:
        assert not any(log["id"] == deleted_id for log in remaining)


# ===================================================================
# 3. Scoped Deletions: Host, App, Time Range
# ===================================================================

@pytest.mark.asyncio
async def test_delete_all_logs_for_host(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    # Delete all logs for host pve1 (should be 3 logs)
    del_res = await client.post(
        "/api/logs/delete",
        json={"sources": ["pve1"]},
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 3

    # Check remaining: only pve2 logs remain
    check_res = await client.get("/api/logs")
    remaining = check_res.json()["logs"]
    assert len(remaining) == 2
    assert all(log["source_alias"] == "pve2" for log in remaining)


@pytest.mark.asyncio
async def test_delete_and_filter_symmetric_alias_expansion(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    """
    Verify symmetric alias expansion:
    Deleting or filtering by an alias (e.g. 'LogShed Server') matches logs that were recorded
    with historical alias casing ('logshed') or raw IP ('127.0.0.1').
    """
    db_path = get_db_path()
    base_time = datetime.datetime(2026, 9, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)

    # Insert logs with variations of source_alias and raw source_ip
    entries = [
        # Log 1: source_ip = 127.0.0.1, source_alias = 'logshed' (lowercase historical)
        {
            "timestamp": (base_time + datetime.timedelta(minutes=1)).isoformat(),
            "received_at": (base_time + datetime.timedelta(minutes=1)).isoformat(),
            "source_ip": "127.0.0.1",
            "source_alias": "logshed",
            "app_name": "backend",
            "facility": 1,
            "severity": 6,
            "message": "Starting server",
            "raw": "Starting server",
        },
        # Log 2: source_ip = 127.0.0.1, source_alias = 'LogShed' (mixed case)
        {
            "timestamp": (base_time + datetime.timedelta(minutes=2)).isoformat(),
            "received_at": (base_time + datetime.timedelta(minutes=2)).isoformat(),
            "source_ip": "127.0.0.1",
            "source_alias": "LogShed",
            "app_name": "backend",
            "facility": 1,
            "severity": 6,
            "message": "Ready to receive connections",
            "raw": "Ready to receive connections",
        },
        # Log 3: source_ip = 172.22.2.11, source_alias = 'proxmox'
        {
            "timestamp": (base_time + datetime.timedelta(minutes=3)).isoformat(),
            "received_at": (base_time + datetime.timedelta(minutes=3)).isoformat(),
            "source_ip": "172.22.2.11",
            "source_alias": "proxmox",
            "app_name": "pvedaemon",
            "facility": 1,
            "severity": 5,
            "message": "VM status update",
            "raw": "VM status update",
        },
    ]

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
        # Configure host alias mapping 127.0.0.1 -> 'LogShed Server'
        conn.execute(
            "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, ?)",
            ("127.0.0.1", "LogShed Server", base_time.isoformat()),
        )
        conn.commit()

    # 1. Test preview count using alias 'LogShed Server': should match both 127.0.0.1 logs
    preview_res = await client.post(
        "/api/logs/delete/preview",
        json={"sources": ["LogShed Server"]},
    )
    assert preview_res.status_code == 200
    assert preview_res.json()["matched_count"] == 2

    # 2. Test querying /api/logs with source='LogShed Server'
    query_res = await client.get("/api/logs?source=LogShed+Server")
    assert query_res.status_code == 200
    assert query_res.json()["total"] == 2

    # 3. Delete by alias 'LogShed Server'
    del_res = await client.post(
        "/api/logs/delete",
        json={"sources": ["LogShed Server"]},
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 2

    # 4. Only proxmox log remains
    remaining_res = await client.get("/api/logs")
    assert remaining_res.status_code == 200
    remaining = remaining_res.json()["logs"]
    assert len(remaining) == 1
    assert remaining[0]["source_ip"] == "172.22.2.11"


@pytest.mark.asyncio
async def test_delete_all_logs_for_app(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    # Delete all logs for app nginx (should be 2 logs)
    del_res = await client.post(
        "/api/logs/delete",
        json={"apps": ["nginx"]},
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 2

    # Check remaining: no nginx logs
    check_res = await client.get("/api/logs")
    remaining = check_res.json()["logs"]
    assert len(remaining) == 3
    assert not any(log["app_name"] == "nginx" for log in remaining)


@pytest.mark.asyncio
async def test_delete_logs_by_time_range(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    # Delete logs from Sep 3 to Sep 5 (inclusive)
    del_res = await client.post(
        "/api/logs/delete",
        json={
            "from": "2026-09-03T00:00:00",
            "to": "2026-09-05T23:59:59",
        },
    )
    assert del_res.status_code == 200
    # Sep 3 (nginx), Sep 4 (sshd), Sep 5 (dockerd) -> 3 logs deleted
    assert del_res.json()["deleted_count"] == 3

    check_res = await client.get("/api/logs")
    remaining = check_res.json()["logs"]
    assert len(remaining) == 2
    # Sep 2 (nginx) and Sep 6 (kernel) remain
    apps = [log["app_name"] for log in remaining]
    assert "kernel" in apps
    assert "nginx" in apps


@pytest.mark.asyncio
async def test_delete_logs_combined_criteria(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    # Delete logs matching host pve1 AND app nginx
    del_res = await client.post(
        "/api/logs/delete",
        json={
            "sources": ["pve1"],
            "apps": ["nginx"],
        },
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 2

    # pve1 sshd should still be intact
    check_res = await client.get("/api/logs?source=pve1")
    remaining_pve1 = check_res.json()["logs"]
    assert len(remaining_pve1) == 1
    assert remaining_pve1[0]["app_name"] == "sshd"


@pytest.mark.asyncio
async def test_delete_by_ids_with_filters_deletes_only_what_the_preview_counted(client: AsyncClient, auth_cookie: dict):
    """Listed ids that do not match the other filters are kept, as the preview leaves them out of its count."""
    client.cookies = auth_cookie
    _seed_test_logs(get_db_path())
    every = (await client.get("/api/logs")).json()["logs"]
    nginx = [log["id"] for log in every if log["app_name"] == "nginx"]
    other = [log["id"] for log in every if log["app_name"] != "nginx"]
    request = {"log_ids": [nginx[0], other[0]], "apps": ["nginx"]}

    preview = await client.post("/api/logs/delete/preview", json=request)
    assert preview.json()["matched_count"] == 1

    deleted = await client.post("/api/logs/delete", json=request)
    assert deleted.status_code == 200
    assert deleted.json()["deleted_count"] == 1
    remaining = {log["id"] for log in (await client.get("/api/logs")).json()["logs"]}
    assert nginx[0] not in remaining
    assert other[0] in remaining


@pytest.mark.asyncio
@pytest.mark.parametrize("filters", [{"query": "Nginx"}, {"apps": ["nginx"], "pad_ids": 600}])
async def test_delete_by_ids_with_a_search_or_many_ids_keeps_the_others(client: AsyncClient, auth_cookie: dict, filters):
    """A full-text search narrows listed ids too, and more ids than one delete chunk go in one statement."""
    client.cookies = auth_cookie
    _seed_test_logs(get_db_path())
    index_pending_logs(get_db_path())
    every = (await client.get("/api/logs")).json()["logs"]
    nginx = [log["id"] for log in every if log["app_name"] == "nginx"]
    other = [log["id"] for log in every if log["app_name"] != "nginx"]
    filters = dict(filters)
    missing = list(range(10_000, 10_000 + filters.pop("pad_ids", 0)))
    request = {"log_ids": [nginx[0], other[0], *missing], **filters}

    assert (await client.post("/api/logs/delete/preview", json=request)).json()["matched_count"] == 1
    assert (await client.post("/api/logs/delete", json=request)).json()["deleted_count"] == 1
    remaining = {log["id"] for log in (await client.get("/api/logs")).json()["logs"]}
    assert nginx[0] not in remaining and other[0] in remaining


# ===================================================================
# 4. Preview Endpoint
# ===================================================================

@pytest.mark.asyncio
async def test_preview_delete_logs(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    preview_res = await client.post(
        "/api/logs/delete/preview",
        json={"apps": ["nginx"]},
    )
    assert preview_res.status_code == 200
    assert preview_res.json()["matched_count"] == 2

    # Verify no logs were actually deleted
    check_res = await client.get("/api/logs")
    assert len(check_res.json()["logs"]) == 5


async def _preview_log_pages(client: AsyncClient, body: dict, limit: int) -> list[list[dict]]:
    """Every page of the preview's matching logs, following its next position to the end."""
    pages: list[list[dict]] = []
    request = {**body, "limit": limit}
    while True:
        res = await client.post("/api/logs/delete/preview/logs", json=request)
        assert res.status_code == 200, res.text
        data = res.json()
        pages.append(data["logs"])
        if data["next_before_ts"] is None:
            assert data["next_before_id"] is None
            return pages
        request = {**request, "before_ts": data["next_before_ts"], "before_id": data["next_before_id"]}
        assert len(pages) < 20


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"severities": [6, 7]},
    {"severities": [2, 3]},
    {"sources": ["pve2"]},
    {"apps": ["nginx", "sshd"]},
    {"from": "2026-09-02T18:00:00", "to": "2026-09-04T18:00:00"},
    {"from": "2026-09-04T00:00:00"},
    {"query": "nginx"},
    {"sources": ["pve1"], "severities": [4, 6], "query": "password"},
    {"severity_max": 4},
    {"log_ids": [1, 3, 5]},
    {"log_ids": [1, 2, 3], "apps": ["nginx"]},
    # Not valid FTS5 syntax: every path falls back to the same plain-text match
    {"query": '"Nginx GET'},
    {"delete_all": True},
])
async def test_preview_logs_are_the_logs_the_count_and_the_delete_select(client: AsyncClient, auth_cookie: dict, body: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    pages = await _preview_log_pages(client, body, limit=2)
    previewed = [log["id"] for page in pages for log in page]
    count = (await client.post("/api/logs/delete/preview", json=body)).json()["matched_count"]
    assert count > 0
    assert len(previewed) == count == len(set(previewed))
    # Newest first, and no page is empty unless nothing matches
    stamps = [log["timestamp"] for page in pages for log in page]
    assert stamps == sorted(stamps, reverse=True)
    assert all(pages)
    # Message and the badge's fields, but not the raw line
    first = pages[0][0]
    assert first["message"] and first["severity"] is not None and first["raw"] is None

    before = {row["id"] for row in stored_logs(db_path)}
    res = await client.post("/api/logs/delete", json=body)
    assert res.status_code == 200
    removed = before - {row["id"] for row in stored_logs(db_path)}
    assert sorted(previewed) == sorted(removed)


@pytest.mark.asyncio
async def test_preview_logs_page_through_logs_with_the_same_time(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    ids = [_insert_log(db_path, "same moment")]
    # Three more logs at the first one's time, so only the id orders them
    rows = stored_logs(db_path)
    with open_db(db_path) as conn:
        for _ in range(3):
            ids.append(insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)"
                " VALUES (?, ?, '192.168.1.30', 'pve3', 'late', 1, 6, 'same moment', 'same moment')",
                (rows[0]["timestamp"], rows[0]["received_at"]),
            ).lastrowid)

    pages = await _preview_log_pages(client, {"apps": ["late"]}, limit=3)
    assert [[log["id"] for log in page] for page in pages] == [sorted(ids, reverse=True)[:3], [min(ids)]]

    # A page that ends exactly at the last match says there is nothing after it
    pages = await _preview_log_pages(client, {"apps": ["late"]}, limit=4)
    assert [len(page) for page in pages] == [4]


@pytest.mark.asyncio
async def test_preview_logs_default_to_50_and_delete_nothing(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    res = await client.post("/api/logs/delete/preview/logs", json={"apps": ["nginx"]})
    assert res.status_code == 200
    assert [log["app_name"] for log in res.json()["logs"]] == ["nginx", "nginx"]
    assert len(stored_logs(db_path)) == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("body, status_code", [
    ({}, 400),
    ({"delete_all": False}, 400),
    ({"apps": ["nginx"], "limit": 0}, 422),
    ({"apps": ["nginx"], "limit": 101}, 422),
    ({"apps": ["nginx"], "before_ts": "yesterday", "before_id": 3}, 422),
    ({"apps": ["nginx"], "before_ts": "2026-09-03T12:00:00"}, 422),
    ({"apps": ["nginx"], "before_id": 3}, 422),
    ({"from": "not a time"}, 422),
])
async def test_preview_logs_refuse_what_the_count_refuses(client: AsyncClient, auth_cookie: dict, body: dict, status_code: int):
    client.cookies = auth_cookie
    _seed_test_logs(get_db_path())
    res = await client.post("/api/logs/delete/preview/logs", json=body)
    assert res.status_code == status_code, res.text
    if status_code == 400:
        assert "must specify at least one filter criterion" in res.json()["detail"]


@pytest.mark.asyncio
async def test_preview_logs_need_a_session(client: AsyncClient):
    res = await client.post("/api/logs/delete/preview/logs", json={"delete_all": True})
    assert res.status_code == 401


# ===================================================================
# 5. Safety Validation & Guardrails
# ===================================================================

@pytest.mark.asyncio
async def test_empty_delete_request_rejected(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    # Empty request without delete_all flag must return 400
    del_res = await client.post(
        "/api/logs/delete",
        json={},
    )
    assert del_res.status_code == 400
    assert "must specify at least one filter criterion" in del_res.json()["detail"].lower()


@pytest.mark.asyncio
async def test_delete_all_with_explicit_flag(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    del_res = await client.post(
        "/api/logs/delete",
        json={"delete_all": True},
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 5

    check_res = await client.get("/api/logs")
    assert len(check_res.json()["logs"]) == 0


def _insert_log(db_path: Path, message: str) -> int:
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with open_db(db_path) as conn:
        return insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)"
            " VALUES (?, ?, '192.168.1.30', 'pve3', 'late', 1, 6, ?, ?)",
            (now, now, message, message),
        ).lastrowid


@pytest.mark.asyncio
async def test_delete_all_empties_the_search_index_and_new_logs_are_indexed(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)

    res = await client.post("/api/logs/delete", json={"delete_all": True})
    assert res.status_code == 200
    assert res.json()["deleted_count"] == 5
    assert count_logs(db_path) == 0
    assert fts_matches(db_path, "nginx") == 0

    # A log stored afterwards is indexed and found
    _insert_log(db_path, "zebra arrived after the delete")
    assert index_pending_logs(db_path) == 1
    found = (await client.get("/api/logs", params={"q": "zebra"})).json()["logs"]
    assert [log["message"] for log in found] == ["zebra arrived after the delete"]


def test_delete_all_keeps_logs_that_arrive_while_it_runs(monkeypatch):
    db_path = get_db_path()
    # Today's day file is deleted row by row, in batches, so a log can arrive between them
    _seed_test_logs(db_path, datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None))
    arrived: list[int] = []

    def _log_arrives_between_chunks() -> None:
        if not arrived:
            arrived.append(_insert_log(db_path, "zebra arrived during the delete"))

    monkeypatch.setattr(log_deletion, "wait_for_ingest_write", _log_arrives_between_chunks)
    result = log_deletion.execute_delete_logs(db_path, LogDeleteRequest(delete_all=True), batch_size=2)

    assert result["deleted_count"] == 5
    assert [r["id"] for r in stored_logs(db_path)] == arrived
    assert index_pending_logs(db_path) == 1
    assert fts_matches(db_path, "zebra") == 1


@pytest.mark.parametrize("criteria", [
    {"apps": ["noisy"]},
    {"sources": ["nas"]},
    {"severities": [6]},
    {"from": "2020-01-01T00:00:00Z"},
    {"query": "zebra"},
    # An operator with nothing after it is searched as a word
    {"query": "zebra AND"},
])
def test_a_filtered_delete_keeps_matching_logs_that_arrive_while_it_runs(monkeypatch, criteria: dict):
    db_path = get_db_path()
    now = datetime.datetime.now(datetime.timezone.utc)
    days = [now, now - datetime.timedelta(days=4)]

    def _store() -> None:
        # In today's file and in an old day's, where a batch that waited in the queue can still go
        store_logs(db_path, *(
            {"timestamp": d.isoformat(), "received_at": d.isoformat(), "source_ip": "10.0.0.5", "source_alias": "nas",
             "app_name": "noisy", "severity": 6, "message": "zebra and crossing"}
            for d in days
        ))

    for _ in range(3):
        _store()
    index_pending_logs(db_path)
    confirmed = {r["id"] for r in stored_logs(db_path)}
    request = LogDeleteRequest(**criteria)
    assert log_deletion.count_matching_logs(db_path, request) == len(confirmed)
    rounds: list[int] = []

    def _logs_arrive_between_batches() -> None:
        if len(rounds) < 3:
            rounds.append(1)
            _store()
            index_pending_logs(db_path)

    monkeypatch.setattr(log_deletion, "wait_for_ingest_write", _logs_arrive_between_batches)
    result = log_deletion.execute_delete_logs(db_path, request, batch_size=2)

    assert result["deleted_count"] == len(confirmed)
    left = {r["id"] for r in stored_logs(db_path)}
    assert len(left) == 6 and not left & confirmed
    assert log_deletion.count_matching_logs(db_path, request) == 6


def test_a_filtered_delete_takes_late_logs_a_sealed_file_does_not_list(monkeypatch):
    db_path = get_db_path()
    old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=4)).isoformat()
    row = {"timestamp": old, "received_at": old, "source_ip": "10.0.0.5", "source_alias": "nas", "app_name": "noisy",
           "severity": 6, "message": "zebra"}
    store_logs(db_path, row, row)
    index_pending_logs(db_path)
    with open_db(db_path) as conn:
        assert day_store.seal(conn, old[:10])
    # LogShed stops after storing a late log, before it marks the file as open again
    with monkeypatch.context() as patch:
        patch.setattr(day_store, "reopen_if_sealed", lambda *args: None)
        store_logs(db_path, row)
    result = log_deletion.execute_delete_logs(db_path, LogDeleteRequest(apps=["noisy"]))
    assert result["deleted_count"] == 3


@pytest.mark.asyncio
async def test_delete_all_pauses_the_indexer_while_it_runs(monkeypatch):
    db_path = get_db_path()
    _seed_test_logs(db_path)
    worker = FTSIndexWorker(db_path)
    paused_during: list[bool] = []
    real_delete = log_deletion.execute_delete_logs

    def _delete(*args, **kwargs):
        paused_during.append(worker.is_paused)
        return real_delete(*args, **kwargs)

    monkeypatch.setattr(log_deletion, "execute_delete_logs", _delete)
    try:
        await log_deletion.execute_delete_logs_async(db_path, LogDeleteRequest(delete_all=True))
        assert paused_during == [True]
        assert not worker.is_paused

        # A filtered delete leaves the indexer running
        await log_deletion.execute_delete_logs_async(db_path, LogDeleteRequest(delete_all=True, apps=["nginx"]))
        assert paused_during == [True, False]
    finally:
        set_fts_worker(None)


def test_filtered_delete_still_removes_its_rows_from_the_search_index():
    db_path = get_db_path()
    _seed_test_logs(db_path)
    result = log_deletion.execute_delete_logs(db_path, LogDeleteRequest(delete_all=True, apps=["nginx"]))
    assert result["deleted_count"] == 2
    assert fts_matches(db_path, "nginx") == 0


@pytest.mark.asyncio
async def test_delete_logs_with_complex_fts_query_fallback(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    """
    Verify preview and delete succeed with complex punctuation FTS query
    using escape_fts_tokens fallback symmetry.
    """
    db_path = get_db_path()
    _seed_test_logs(db_path)

    # Query with punctuation and unclosed quote/paren that triggers FTS syntax error
    complex_query = 'nginx: ("unclosed paren'

    # 1. Preview count handles fallback without error
    preview_res = await client.post(
        "/api/logs/delete/preview",
        json={"query": complex_query},
    )
    assert preview_res.status_code == 200
    assert preview_res.json()["matched_count"] == 0

    # 2. Deletion execution handles fallback symmetrically without error
    del_res = await client.post(
        "/api/logs/delete",
        json={"query": complex_query},
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 0



# ===================================================================
# Request size limits
# ===================================================================

@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["/api/logs/delete", "/api/logs/delete/preview", "/api/logs/delete/preview/logs"])
async def test_delete_request_lists_are_capped(client: AsyncClient, auth_cookie: dict, route: str):
    """Above the caps the request is refused with 422, not a misleading 'database busy' 503."""
    client.cookies = auth_cookie
    for body in (
        {"log_ids": list(range(1, 20_002))},
        {"log_ids": list(range(1, 40_000))},
        {"sources": [f"host-{i}" for i in range(501)]},
        {"apps": [f"app-{i}" for i in range(501)]},
    ):
        res = await client.post(route, json=body)
        assert res.status_code == 422, (route, list(body))


@pytest.mark.asyncio
async def test_delete_accepts_as_many_ids_as_the_console_holds(client: AsyncClient, auth_cookie: dict):
    client.cookies = auth_cookie
    db_path = get_db_path()
    _seed_test_logs(db_path)
    ids = [log["id"] for log in (await client.get("/api/logs")).json()["logs"]]

    many = ids + list(range(10_000_000, 10_000_000 + 20_000 - len(ids)))
    assert len(many) == 20_000
    preview = await client.post("/api/logs/delete/preview", json={"log_ids": many})
    assert preview.status_code == 200, preview.text
    assert preview.json()["matched_count"] == len(ids)

    res = await client.post("/api/logs/delete", json={"log_ids": many})
    assert res.status_code == 200, res.text
    assert res.json()["deleted_count"] == len(ids)

    res = await client.post("/api/logs/delete/preview", json={"sources": [f"host-{i}" for i in range(500)]})
    assert res.status_code == 200


@pytest.mark.asyncio
async def test_delete_logs_by_exact_severities(client: AsyncClient, auth_cookie: dict):
    """Exact severities filter deletes only those levels, leaving worse and better levels intact."""
    client.cookies = auth_cookie
    db_path = get_db_path()
    # Seed mixed severities on pve1 (3=Error, 6=Info, 4=Warning) and pve2 (6=Info, 2=Critical)
    _seed_test_logs(db_path)

    # Preview Info (6) logs from pve1 only: 1 matching row (Error 3 on pve1 is not matched)
    preview = await client.post(
        "/api/logs/delete/preview",
        json={"sources": ["pve1"], "severities": [6]},
    )
    assert preview.status_code == 200
    assert preview.json()["matched_count"] == 1

    # Delete Info (6) logs from pve1
    del_res = await client.post(
        "/api/logs/delete",
        json={"sources": ["pve1"], "severities": [6]},
    )
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 1

    # Error on pve1 and Info on pve2 remain
    remaining = (await client.get("/api/logs")).json()["logs"]
    assert len(remaining) == 4
    assert any(r["source_alias"] == "pve1" and r["severity"] == 3 for r in remaining)
    assert any(r["source_alias"] == "pve2" and r["severity"] == 6 for r in remaining)

    # Multi-severity delete: Warning (4) and Info (6) across all hosts -> 2 rows
    multi_res = await client.post(
        "/api/logs/delete",
        json={"severities": [4, 6]},
    )
    assert multi_res.status_code == 200
    assert multi_res.json()["deleted_count"] == 2

    remaining_after = (await client.get("/api/logs")).json()["logs"]
    assert sorted(r["severity"] for r in remaining_after) == [2, 3]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_severities", [[-1], [8], [0, 9]])
async def test_delete_rejects_out_of_range_severities(
    client: AsyncClient, auth_cookie: dict, bad_severities: list[int]
):
    client.cookies = auth_cookie
    res = await client.post("/api/logs/delete/preview", json={"severities": bad_severities})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_delete_by_exact_severities_across_sealed_day_file(client: AsyncClient, auth_cookie: dict):
    """Exact severities filter works on sealed day files (skipping catalogue whole-file shortcut) and combined with severity_max."""
    from app.core import day_files
    from app.services import day_store, log_store
    from app.services.fts_indexer import index_pending_logs

    client.cookies = auth_cookie
    db_path = get_db_path()
    conn = get_connection(db_path)
    try:
        # Insert 3 logs into a past UTC day file (2026-09-01), index and seal it
        past_day = "2026-09-01"
        log_store.insert_rows(
            conn,
            [
                {
                    "timestamp": f"{past_day}T10:00:00+00:00",
                    "received_at": f"{past_day}T10:00:00+00:00",
                    "source_ip": "10.0.0.5",
                    "source_alias": "opnsense",
                    "app_name": "filterlog",
                    "facility": 1,
                    "severity": 6,
                    "message": "info packet",
                    "raw": "info packet",
                },
                {
                    "timestamp": f"{past_day}T10:01:00+00:00",
                    "received_at": f"{past_day}T10:01:00+00:00",
                    "source_ip": "10.0.0.5",
                    "source_alias": "opnsense",
                    "app_name": "filterlog",
                    "facility": 1,
                    "severity": 3,
                    "message": "error packet",
                    "raw": "error packet",
                },
                {
                    "timestamp": f"{past_day}T10:02:00+00:00",
                    "received_at": f"{past_day}T10:02:00+00:00",
                    "source_ip": "10.0.0.5",
                    "source_alias": "opnsense",
                    "app_name": "filterlog",
                    "facility": 1,
                    "severity": 7,
                    "message": "debug packet",
                    "raw": "debug packet",
                },
            ],
        )
        index_pending_logs(db_path)
        sealed = day_store.seal_finished_days(conn, now_us=day_files.day_start_us("2026-09-03"))
        assert past_day in sealed
    finally:
        conn.close()

    # Empty severities list with no other criteria is rejected (400)
    empty_res = await client.post("/api/logs/delete/preview", json={"severities": []})
    assert empty_res.status_code == 400

    # Preview only Info (6) on the sealed day file must count 1, not all 3 from the catalogue
    preview = await client.post("/api/logs/delete/preview", json={"severities": [6]})
    assert preview.status_code == 200
    assert preview.json()["matched_count"] == 1

    # Combining severities=[3, 6] with severity_max=4 narrows to Error (3) only
    combined = await client.post("/api/logs/delete/preview", json={"severities": [3, 6], "severity_max": 4})
    assert combined.status_code == 200
    assert combined.json()["matched_count"] == 1

    # Delete Info (6) from the sealed day file; Error (3) and Debug (7) stay
    del_res = await client.post("/api/logs/delete", json={"severities": [6]})
    assert del_res.status_code == 200
    assert del_res.json()["deleted_count"] == 1
    remaining = (await client.get("/api/logs")).json()["logs"]
    assert sorted(r["severity"] for r in remaining) == [3, 7]


def test_delete_all_removes_every_old_open_day_file(monkeypatch):
    """Deleting a day file drops every open connection, so the others are counted before it."""
    db_path = get_db_path()
    _seed_test_logs(db_path)  # five logs on several days of September, none sealed
    assert len({r["timestamp"][:10] for r in stored_logs(db_path)}) >= 2
    result = log_deletion.execute_delete_logs(db_path, LogDeleteRequest(delete_all=True))
    assert result["deleted_count"] == 5
    assert count_logs(db_path) == 0


def test_a_filtered_delete_across_the_indexed_boundary_keeps_the_index_exact(db_path=None):
    db_path = get_db_path()
    _seed_test_logs(db_path)
    index_pending_logs(db_path, batch_size=2)  # a pass of two rows leaves the rest unindexed
    _insert_log(db_path, "zebra unindexed tail")
    result = log_deletion.execute_delete_logs(db_path, LogDeleteRequest(apps=["nginx"]), index_pending=False)
    assert result["deleted_count"] == 2
    index_pending_logs(db_path)
    assert fts_matches(db_path, "nginx") == 0
    assert fts_matches(db_path, "zebra") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["/api/logs/delete", "/api/logs/delete/preview", "/api/logs/delete/preview/logs"])
@pytest.mark.parametrize("unknown", ["exclude_sources", "app"])
async def test_a_delete_refuses_criteria_it_does_not_know(client, auth_cookie, route, unknown):
    """Ignoring one would select, and delete, more logs than were asked for."""
    client.cookies.update(auth_cookie)
    db_path = get_db_path()
    row = {
        "timestamp": "2026-07-23T10:00:00+00:00", "source_ip": "10.0.0.1", "app_name": "nginx",
        "facility": 1, "severity": 6, "message": "m", "raw": "m",
    }
    store_logs(db_path, {**row, "source_alias": "nas"}, {**row, "source_alias": "pve"})

    res = await client.post(route, json={"apps": ["nginx"], unknown: ["nas"]})

    assert res.status_code == 422
    assert unknown in res.text
    assert (await client.post("/api/logs/delete/preview", json={"apps": ["nginx"]})).json()["matched_count"] == 2
