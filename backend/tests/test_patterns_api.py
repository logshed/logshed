"""Tests for background pattern mining, pruning, relabeling, and /api/patterns."""

import datetime
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.logs import live_stream_filter
from app.core.migrations import run_migrations
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.core.utils import AliasIndex
from app.main import create_app
from app.services import log_store
from app.services.fts_indexer import index_pending_logs
from app.services.pattern_worker import mine_pending_logs
from tests.db_helpers import open_db, store_logs


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    reset_crypto_cache()
    db_file = tmp_path / "logs.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    run_migrations(db_file)
    get_or_create_master_key(tmp_path / ".secret_key")
    return db_file


@pytest_asyncio.fixture
async def client(env):
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://test",
        headers={"X-Requested-With": "XMLHttpRequest"},
        cookies={SESSION_COOKIE_NAME: create_session_token(user_id=1)},
    ) as ac:
        yield ac


def _insert_logs(db_path: Path, entries: list[dict]) -> None:
    store_logs(db_path, *entries)


def _now_iso(hours_ago: int = 0, days_ago: int = 0) -> str:
    dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days_ago, hours=hours_ago)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


@pytest.mark.asyncio
async def test_mine_pending_logs_and_list_patterns_api(env: Path, client: AsyncClient):
    t1 = _now_iso(hours_ago=2)
    t2 = _now_iso(hours_ago=1)
    t_old = _now_iso(days_ago=10)

    _insert_logs(
        env,
        [
            {"timestamp": t1, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "nginx", "severity": 6, "message": "GET /items/101 status=200"},
            {"timestamp": t2, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "nginx", "severity": 6, "message": "GET /items/202 status=200"},
            {"timestamp": t2, "source_ip": "10.0.0.2", "source_alias": "pve", "app_name": "nginx", "severity": 3, "message": "Upstream timeout after 30s"},
            {"timestamp": t2, "source_ip": "10.0.0.2", "source_alias": "pve", "app_name": "sshd", "severity": 4, "message": "Failed password for user=alice from 192.168.1.9"},
            # Older than 7-day backfill window: should not be backfilled
            {"timestamp": t_old, "source_ip": "10.0.0.3", "source_alias": "oldhost", "app_name": "cron", "severity": 6, "message": "Old archive cron job 123"},
        ],
    )
    index_pending_logs(env)
    mined = mine_pending_logs(env, backfill_days=7)
    assert mined == 4

    # Running again mines 0 (cursor persisted)
    assert mine_pending_logs(env, backfill_days=7) == 0

    res = await client.get("/api/patterns")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 3
    assert data["total_logs"] == 4
    assert len(data["patterns"]) == 3

    # Sorted by count desc: nginx GET pattern first with count=2
    top = data["patterns"][0]
    assert top["app_name"] == "nginx"
    assert top["count"] == 2
    assert top["total_count"] == 2
    assert top["hosts"] == ["nas"]
    assert len(top["sparkline"]) == 24
    assert sum(top["sparkline"]) == 2

    # Filter by severity_max=3 (errors only)
    err_res = await client.get("/api/patterns", params={"severity_max": 3})
    assert err_res.status_code == 200
    err_data = err_res.json()
    assert err_data["total"] == 1
    assert err_data["patterns"][0]["min_severity"] == 3
    assert "timeout" in err_data["patterns"][0]["template"].lower()

    # Filter by host and search query
    host_res = await client.get("/api/patterns", params={"source": ["pve"], "query": "password"})
    assert host_res.status_code == 200
    assert host_res.json()["total"] == 1
    assert host_res.json()["patterns"][0]["app_name"] == "sshd"

    # Single pattern detail endpoint
    pid = top["id"]
    det = await client.get(f"/api/patterns/{pid}")
    assert det.status_code == 200
    assert det.json()["id"] == pid
    assert det.json()["template"] == top["template"]

    # Clicking a pattern filters /api/logs by pattern_id
    logs_res = await client.get("/api/logs", params={"pattern_id": pid})
    assert logs_res.status_code == 200
    logs_data = logs_res.json()
    assert logs_data["total"] == 2
    assert all(row["app_name"] == "nginx" and "GET /items/" in row["message"] for row in logs_data["logs"])


def test_patterns_prune_relabel_and_delete_everything(env: Path):
    t_old = _now_iso(days_ago=3)
    t_now = _now_iso(hours_ago=1)
    _insert_logs(
        env,
        [
            {"timestamp": t_old, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "backup", "severity": 6, "message": "Snapshot 1 complete"},
            {"timestamp": t_now, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "nginx", "severity": 6, "message": "Request 42 ok"},
        ],
    )
    assert mine_pending_logs(env, backfill_days=7) == 2

    # Relabel host nas -> nas-main
    with open_db(env) as conn:
        log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
        hosts = [r[0] for r in conn.execute("SELECT DISTINCT source_alias FROM log_pattern_buckets").fetchall()]
        assert hosts == ["nas-main"]

    # Prune logs older than 2 days: backup pattern should disappear, nginx stays
    cutoff = _now_iso(days_ago=2)
    with open_db(env) as conn:
        log_store.prune(conn, cutoff, lambda: None)
        apps = [r[0] for r in conn.execute("SELECT app_name FROM log_patterns").fetchall()]
        assert apps == ["nginx"]

    # Delete everything clears all pattern tables
    with open_db(env) as conn:
        log_store.delete_everything(conn, 1000, lambda: None)
        assert conn.execute("SELECT COUNT(*) FROM log_patterns").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM log_pattern_buckets").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM pattern_miner_state").fetchone()[0] == 0


def test_live_stream_filter_with_pattern(env: Path):
    with open_db(env) as conn:
        idx = AliasIndex.load(conn)
    accept = live_stream_filter(
        idx,
        severity_max=None,
        source=None,
        app_name=None,
        pattern=("nginx", "GET <*> status=<*>", False, ()),
    )
    assert accept is not None
    assert accept({"app_name": "nginx", "message": "GET /foo/1 status=200", "severity": 6}) is True
    assert accept({"app_name": "nginx", "message": "POST /foo/1 status=200", "severity": 6}) is False
    assert accept({"app_name": "other", "message": "GET /foo/1 status=200", "severity": 6}) is False
