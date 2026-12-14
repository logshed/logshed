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
from app.services.log_query import NO_APP_NAME
from app.main import create_app
from app.services import log_store
from app.services.fts_indexer import index_pending_logs
from app.services.pattern_membership import PatternMembership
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
    # t1 and t2 are within the last 24 hours
    assert det.json()["last_24h_count"] == 2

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

    # Relabel host nas -> nas-main: the days are mined again under the new name
    with open_db(env) as conn:
        log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
    assert mine_pending_logs(env, backfill_days=7) == 2
    with open_db(env) as conn:
        hosts = [
            r[0] for r in conn.execute(
                "SELECT DISTINCT s.name FROM log_pattern_buckets b JOIN pattern_sources s ON s.id = b.source_id"
            ).fetchall()
        ]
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
    t1 = _now_iso(hours_ago=1)
    _insert_logs(env, [
        {"timestamp": t1, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "nginx", "severity": 6, "message": f"GET /foo/{i} status=200"}
        for i in range(2)
    ])
    mine_pending_logs(env)
    with open_db(env) as conn:
        idx = AliasIndex.load(conn)
        pid = conn.execute("SELECT id FROM log_patterns").fetchone()[0]
        membership = PatternMembership.load(conn, pid, live=True)
    accept = live_stream_filter(idx, severity_max=None, source=None, app_name=None, pattern=membership)
    assert accept is not None
    assert accept({"app_name": "nginx", "message": "GET /foo/1 status=200", "severity": 6}) is True
    assert accept({"app_name": "nginx", "message": "POST something else entirely here", "severity": 6}) is False
    assert accept({"app_name": "other", "message": "GET /foo/1 status=200", "severity": 6}) is False


@pytest.mark.asyncio
async def test_pattern_filter_handles_fts_operators_and_json_and_alias_expansion(env: Path, client: AsyncClient):
    t1 = _now_iso(hours_ago=1)
    with open_db(env) as conn:
        conn.execute(
            "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, ?)",
            ("10.0.0.50", "router", t1),
        )
        conn.commit()

    _insert_logs(
        env,
        [
            {"timestamp": t1, "source_ip": "10.0.0.50", "source_alias": "router", "app_name": "cfg", "severity": 4, "message": "Config key not set for item 1"},
            {"timestamp": t1, "source_ip": "10.0.0.50", "source_alias": "router", "app_name": "cfg", "severity": 4, "message": "Config key not set for item 2"},
            {"timestamp": t1, "source_ip": "10.0.0.50", "source_alias": "router", "app_name": "caddy", "severity": 6, "message": '{"level":"info","msg":"handled \\"ok\\" 42"}'},
        ],
    )
    index_pending_logs(env)
    assert mine_pending_logs(env, backfill_days=7) == 3

    # Filtering by raw IP expands to the aliased host 'router'
    res = await client.get("/api/patterns", params={"source": ["10.0.0.50"]})
    assert res.status_code == 200
    pats = res.json()["patterns"]
    assert len(pats) == 2

    cfg_pat = next(p for p in pats if p["app_name"] == "cfg")
    caddy_pat = next(p for p in pats if p["app_name"] == "caddy")

    # Word "not" in template must not break FTS5 pre-filter
    cfg_logs = await client.get("/api/logs", params={"pattern_id": cfg_pat["id"]})
    assert cfg_logs.status_code == 200
    assert cfg_logs.json()["total"] == 2

    # Leaving a host out by its address leaves out its alias's patterns too; leaving an app out, its own
    res = await client.get("/api/patterns", params={"exclude_source": ["10.0.0.50"]})
    assert res.json()["patterns"] == []
    res = await client.get("/api/patterns", params={"exclude_app": ["caddy"]})
    assert [p["app_name"] for p in res.json()["patterns"]] == ["cfg"]
    res = await client.get("/api/logs", params={"pattern_id": cfg_pat["id"], "exclude_app": "cfg"})
    assert res.json()["total"] == 0
    res = await client.get("/api/logs", params={"pattern_id": cfg_pat["id"], "exclude_source": "router"})
    assert res.json()["total"] == 0
    res = await client.get("/api/logs", params={"pattern_id": cfg_pat["id"], "exclude_app": "caddy"})
    assert res.json()["total"] == 2
    for left_out, charted in (({}, 2), ({"exclude_source": "10.0.0.50"}, 0), ({"exclude_app": "cfg"}, 0)):
        res = await client.get("/api/logs/histogram", params={"pattern_id": cfg_pat["id"], "from": "24h", **left_out})
        assert res.status_code == 200
        assert sum(sum(v for k, v in b.items() if k not in ("start", "end")) for b in res.json()["buckets"]) == charted

    # JSON message with escaped quotes must still match
    caddy_logs = await client.get("/api/logs", params={"pattern_id": caddy_pat["id"]})
    assert caddy_logs.status_code == 200
    assert caddy_logs.json()["total"] == 1


@pytest.mark.asyncio
async def test_logs_without_an_app_name_are_chosen_or_left_out_by_their_label(env: Path, client: AsyncClient):
    t1 = _now_iso(hours_ago=1)
    _insert_logs(
        env,
        [
            {"timestamp": t1, "source_ip": "10.0.0.9", "source_alias": "lab", "app_name": "", "severity": 6, "message": f"link eth{i} is up"}
            for i in range(2)
        ] + [{"timestamp": t1, "source_ip": "10.0.0.9", "source_alias": "lab", "app_name": "unknown", "severity": 6, "message": "health check ok"}],
    )
    index_pending_logs(env)
    mine_pending_logs(env, backfill_days=7)
    res = await client.get("/api/patterns", params={"app_name": NO_APP_NAME})
    pats = res.json()["patterns"]
    assert [p["app_name"] for p in pats] == [""]
    res = await client.get("/api/patterns", params={"exclude_app": NO_APP_NAME})
    assert [p["app_name"] for p in res.json()["patterns"]] == ["unknown"]
    res = await client.get("/api/logs", params={"pattern_id": pats[0]["id"], "app_name": NO_APP_NAME})
    assert res.json()["total"] == 2
    res = await client.get("/api/logs", params={"pattern_id": pats[0]["id"], "exclude_app": NO_APP_NAME})
    assert res.json()["total"] == 0


@pytest.mark.asyncio
async def test_pattern_worker_async_lifecycle_and_pause_resume(env: Path):
    import asyncio
    from app.services.pattern_worker import PatternWorker
    from tests.wait_helpers import wait_until

    worker = PatternWorker(env, batch_size=50, poll_interval=0.05)
    task = asyncio.create_task(worker.run())
    try:
        _insert_logs(
            env,
            [{"timestamp": _now_iso(hours_ago=1), "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "nginx", "severity": 6, "message": "Worker live test 1"}],
        )
        worker.notify_new_logs()

        def _mined():
            with open_db(env) as conn:
                return conn.execute("SELECT COUNT(*) FROM log_patterns").fetchone()[0] == 1

        await wait_until(_mined, timeout=3.0)

        await worker.pause_mining()
        assert worker._paused is True
        worker.resume_mining()
        assert worker._paused is False
    finally:
        await worker.stop()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def test_migration_v5_to_v6_creates_pattern_tables(tmp_path: Path):
    from app.core.migrations import get_connection, migrate_v1, migrate_v2, migrate_v3, migrate_v4, migrate_v5, run_migrations

    db_file = tmp_path / "upgrade.db"
    conn = get_connection(db_file)
    try:
        for fn, ver in [(migrate_v1, 1), (migrate_v2, 2), (migrate_v3, 3), (migrate_v4, 4), (migrate_v5, 5)]:
            with conn:
                fn(conn)
                conn.execute(f"PRAGMA user_version = {ver}")
    finally:
        conn.close()

    run_migrations.uncached(db_file)
    with open_db(db_file) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}
        assert {
            "log_patterns", "pattern_sources", "log_pattern_buckets", "log_pattern_sources",
            "pattern_miner_state", "pattern_miner_info",
        }.issubset(tables)
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()}
        assert {"idx_log_patterns_app", "idx_log_patterns_last_seen", "idx_log_pattern_buckets_slot"}.issubset(indexes)
        columns = {r[1] for r in conn.execute("PRAGMA table_info(log_patterns)")}
        assert "created_at" in columns
        bucket_sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'log_pattern_buckets'").fetchone()[0]
        assert "WITHOUT ROWID" in bucket_sql


@pytest.mark.asyncio
async def test_pattern_with_non_ascii_words_finds_its_logs(env: Path, client: AsyncClient):
    """The FTS pre-filter uses whole words, so a German template's rows come back."""
    t1 = _now_iso(hours_ago=1)
    _insert_logs(
        env,
        [
            {"timestamp": t1, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "steuerung", "severity": 3, "message": "Ausführung fehlgeschlagen für Gerät 7"},
            {"timestamp": t1, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "steuerung", "severity": 3, "message": "Ausführung fehlgeschlagen für Gerät 9"},
        ],
    )
    index_pending_logs(env)
    mine_pending_logs(env, backfill_days=7)
    pats = (await client.get("/api/patterns")).json()["patterns"]
    assert len(pats) == 1
    res = await client.get("/api/logs", params={"pattern_id": pats[0]["id"]})
    assert res.status_code == 200
    assert res.json()["total"] == 2


def _store_overflow_app(env: Path, templates: int, lines: int) -> int:
    """An app with `templates` stored patterns and an overflow pattern, and `lines` stored logs none of them match."""
    t1 = _now_iso(hours_ago=1)
    with open_db(env) as conn:
        conn.executemany(
            "INSERT INTO log_patterns (app_name, template, sample_message, is_overflow, first_seen, last_seen, min_severity, total_count, created_at)"
            " VALUES ('busy', ?, 'x', 0, ?, ?, 6, 1, ?)",
            [(f"event{chr(97 + i % 26)}{chr(97 + i // 26 % 26)} alpha beta gamma <*>", t1, t1, t1) for i in range(templates)],
        )
        overflow_id = conn.execute(
            "INSERT INTO log_patterns (app_name, template, sample_message, is_overflow, first_seen, last_seen, min_severity, total_count, created_at)"
            " VALUES ('busy', '<*>', 'x', 1, ?, ?, 6, 1, ?)",
            (t1, t1, t1),
        ).lastrowid
        conn.commit()
    _insert_logs(env, [
        {"timestamp": t1, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "busy", "severity": 6,
         "message": f"unrelated words here and {i}"}
        for i in range(lines)
    ])
    return overflow_id


@pytest.mark.asyncio
async def test_overflow_pattern_filter_bounded(env: Path, client: AsyncClient):
    """The overflow pattern tokenizes each line once and compares it with the templates it routes to."""
    import time

    overflow_id = _store_overflow_app(env, templates=500, lines=3000)
    started = time.monotonic()
    res = await client.get("/api/logs", params={"pattern_id": overflow_id, "limit": 500})
    rest_seconds = time.monotonic() - started
    assert res.status_code == 200
    assert len(res.json()["logs"]) == 500
    # The old code took 2.6 s for this page on the dev VM (each of 501 lines tokenized again
    # for each of the 500 templates); now under 0.1 s
    assert rest_seconds < 1.0

    with open_db(env) as conn:
        idx = AliasIndex.load(conn)
        membership = PatternMembership.load(conn, overflow_id, live=True)
    accept = live_stream_filter(idx, severity_max=None, source=None, app_name=None, pattern=membership)
    batch = [{"app_name": "busy", "message": f"unrelated words here and {i}", "severity": 6} for i in range(1000)]
    started = time.monotonic()
    assert all(accept(e) for e in batch)
    assert time.monotonic() - started < 1.0


@pytest.mark.asyncio
async def test_each_line_belongs_to_one_pattern(env: Path, client: AsyncClient):
    """A broad template does not also list the lines counted under a more specific one."""
    t1 = _now_iso(hours_ago=1)
    messages = [f"worker {i} started" for i in range(3)] + [f"worker {i} started cleanly after a long wait" for i in range(2)]
    _insert_logs(env, [
        {"timestamp": t1, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "svc", "severity": 6, "message": m}
        for m in messages
    ])
    index_pending_logs(env)
    mine_pending_logs(env)
    pats = (await client.get("/api/patterns")).json()["patterns"]
    listed: list[str] = []
    for p in pats:
        logs = (await client.get("/api/logs", params={"pattern_id": p["id"]})).json()["logs"]
        assert len(logs) == p["count"]
        listed += [row["message"] for row in logs]
    assert sorted(listed) == sorted(messages)


@pytest.mark.asyncio
async def test_pattern_paging_with_before(env: Path, client: AsyncClient):
    """Pages follow on from the cursor, with no repeats or gaps."""
    base = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=2)
    _insert_logs(env, [
        {"timestamp": (base + datetime.timedelta(seconds=i)).isoformat().replace("+00:00", "Z"), "source_ip": "10.0.0.1",
         "source_alias": "nas", "app_name": "svc", "severity": 6, "message": f"Request {i} ok"}
        for i in range(25)
    ])
    index_pending_logs(env)
    mine_pending_logs(env)
    pid = (await client.get("/api/patterns")).json()["patterns"][0]["id"]
    seen: list[int] = []
    params: dict = {"pattern_id": pid, "limit": 10}
    for _ in range(5):
        body = (await client.get("/api/logs", params=params)).json()
        seen += [row["id"] for row in body["logs"]]
        if body["next_before_id"] is None:
            break
        params = {**params, "before_ts": body["next_before_ts"], "before_id": body["next_before_id"]}
    assert len(seen) == 25 and len(set(seen)) == 25
    res = await client.get("/api/logs", params={"pattern_id": pid, "before_ts": "yesterday", "before_id": 1})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_pattern_scan_limit_says_how_far_it_read(env: Path, client: AsyncClient, monkeypatch):
    """A page that stops at the scan limit says how many logs it read and goes on from there."""
    from app.api import logs as logs_api

    monkeypatch.setattr(logs_api, "PATTERN_SCAN_CHUNK", 5)
    monkeypatch.setattr(logs_api, "PATTERN_SCAN_LIMIT", 10)
    overflow_id = _store_overflow_app(env, templates=3, lines=0)
    t1 = _now_iso(hours_ago=1)
    _insert_logs(env, [
        {"timestamp": t1, "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "busy", "severity": 6, "message": f"eventba alpha beta gamma {i}"}
        for i in range(12)
    ] + [{"timestamp": _now_iso(hours_ago=3), "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": "busy", "severity": 6, "message": "something else"}])
    body = (await client.get("/api/logs", params={"pattern_id": overflow_id})).json()
    assert body["logs"] == [] and body["pattern_scanned"] == 10 and body["next_before_id"] is not None
    body = (await client.get("/api/logs", params={
        "pattern_id": overflow_id, "before_ts": body["next_before_ts"], "before_id": body["next_before_id"],
    })).json()
    assert [row["message"] for row in body["logs"]] == ["something else"]
    assert body["next_before_id"] is None and body["pattern_scanned"] is None


@pytest.mark.asyncio
async def test_patterns_search_reads_the_search_bar_syntax(env: Path, client: AsyncClient):
    """Column filters, phrases, NOT, OR and a trailing * work on patterns; % and _ are literal."""
    ts = _now_iso(hours_ago=1)
    row = {"timestamp": ts, "source_ip": "10.0.0.1", "source_alias": "nas", "severity": 6}
    _insert_logs(
        env,
        [
            {**row, "app_name": "nginx", "message": "Upstream timeout after 30s"},
            {**row, "app_name": "sshd", "source_ip": "10.0.0.2", "source_alias": "pve", "message": "Failed password for user alice"},
            {**row, "app_name": "backup", "message": "Disk usage % reached"},
            {**row, "app_name": "backup", "message": "Copied file_list done"},
        ],
    )
    mine_pending_logs(env)

    async def apps(query: str) -> list[str]:
        res = await client.get("/api/patterns", params={"query": query})
        assert res.status_code == 200, res.text
        return sorted(p["app_name"] for p in res.json()["patterns"])

    assert await apps("app:sshd") == ["sshd"]
    assert await apps("host:pve") == ["sshd"]
    assert await apps("host:10.0.0.2") == ["sshd"]
    # An address is matched whole: 10.0.0.1 is not part of 10.0.0.10
    assert await apps("host:10.0.0.") == []
    assert await apps('"failed password"') == ["sshd"]
    assert await apps("timeo*") == ["nginx"]
    assert await apps("timeout OR password") == ["nginx", "sshd"]
    assert await apps("NOT app:backup") == ["nginx", "sshd"]
    assert await apps("(upstream) AND app:nginx") == ["nginx"]
    assert await apps("msg:usage") == ["backup"]
    assert await apps("%") == ["backup"]
    assert await apps("file_list") == ["backup"]
    assert await apps("d_ne") == []
