"""Tests for new patterns: the baseline, each app's warm-up, the 24 hours, re-mined days and hosts."""

import datetime
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.day_files import KIND_SYSLOG
from app.core.migrations import run_migrations
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.main import create_app
from app.services.pattern_novelty import new_error_patterns, new_pattern_ids
from app.services.pattern_worker import BASELINE_KEY, mine_pending_logs
from app.services.system_metrics import _new_error_patterns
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


def _ago(**kwargs) -> str:
    dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(**kwargs)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _row(message: str, ts: str, host: str = "nas", ip: str = "10.0.0.1", app: str = "nginx", severity: int = 6) -> dict:
    return {
        "timestamp": ts, "source_ip": ip, "source_alias": host, "app_name": app,
        "severity": severity, "message": message, "source_kind": KIND_SYSLOG,
    }


def _age_baseline(db: Path, days: float = 3) -> None:
    """Move the baseline and every app's warm-up start into the past, as if mined days ago."""
    past = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).isoformat(timespec="seconds")
    with open_db(db) as conn:
        conn.execute("UPDATE pattern_miner_info SET value = ? WHERE key = ?", (past, BASELINE_KEY))
        conn.execute("UPDATE pattern_apps SET first_created_at = ?", (past,))
        conn.execute("UPDATE log_patterns SET created_at = ?", (past,))
        conn.commit()


def _ids(db: Path) -> dict[str, int]:
    with open_db(db) as conn:
        return {str(r[1]): int(r[0]) for r in conn.execute("SELECT id, template FROM log_patterns")}


def _new(db: Path) -> set[str]:
    with open_db(db) as conn:
        ids = _ids(db)
        found = new_pattern_ids(conn, ids.values())
    return {t for t, i in ids.items() if i in found}


@pytest.fixture
def mined(env: Path) -> Path:
    """nginx mined once (its baseline), then aged three days."""
    store_logs(env, _row("GET /index.html 200", _ago(hours=2)), _row("Upstream timed out", _ago(hours=2)))
    mine_pending_logs(env)
    _age_baseline(env)
    return env


def test_patterns_mined_before_the_baseline_are_never_new(env: Path):
    store_logs(env, _row("GET /index.html 200", _ago(hours=2)))
    mine_pending_logs(env)
    with open_db(env) as conn:
        conn.execute("UPDATE pattern_apps SET first_created_at = '2000-01-01T00:00:00+00:00'")
        conn.commit()
    # Made before (or with) the baseline, and its app long warmed up: still not new
    assert _new(env) == set()


def test_a_new_shape_after_the_baseline_is_new(mined: Path):
    store_logs(mined, _row("Disk quota exceeded for volume", _ago(minutes=5)))
    mine_pending_logs(mined)
    assert _new(mined) == {"Disk quota exceeded for volume"}


def test_an_apps_first_day_of_patterns_is_its_warm_up(mined: Path):
    store_logs(mined, _row("Ready to accept connections", _ago(minutes=5), app="redis"))
    mine_pending_logs(mined)
    assert _new(mined) == set()
    with open_db(mined) as conn:
        first = conn.execute("SELECT first_created_at FROM pattern_apps WHERE app_name = 'redis'").fetchone()[0]
        conn.execute("UPDATE pattern_apps SET first_created_at = '2000-01-01T00:00:00+00:00' WHERE app_name = 'redis'")
        conn.commit()
    assert first
    # Once the app's first pattern is a day old, its later patterns count; this one was made then too
    store_logs(mined, _row("Background saving started", _ago(minutes=4), app="redis"))
    mine_pending_logs(mined)
    assert "Background saving started" in _new(mined)


def test_a_pattern_whose_first_log_is_older_than_a_day_is_not_new(mined: Path):
    # Mined after the baseline (a day mined again after a delete or rename), but its logs are old
    store_logs(mined, _row("Certificate renewed for site", _ago(days=2)))
    mine_pending_logs(mined)
    assert _new(mined) == set()


def test_a_known_pattern_from_another_host_is_not_new(mined: Path):
    store_logs(mined, _row("Upstream timed out", _ago(minutes=5), host="edge", ip="10.0.0.9"))
    mine_pending_logs(mined)
    assert _new(mined) == set()


def test_novelty_ends_after_a_day(mined: Path):
    store_logs(mined, _row("Disk quota exceeded for volume", _ago(minutes=5)))
    mine_pending_logs(mined)
    later = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=25)
    with open_db(mined) as conn:
        assert new_pattern_ids(conn, _ids(mined).values(), now=later) == set()


def test_prune_keeps_the_apps_warm_up_start(mined: Path):
    with open_db(mined) as conn:
        before = conn.execute("SELECT first_created_at FROM pattern_apps WHERE app_name = 'nginx'").fetchone()[0]
        conn.execute("DELETE FROM log_patterns")
        conn.commit()
    # An app whose patterns all expired is not warmed up again when it comes back
    store_logs(mined, _row("Disk quota exceeded for volume", _ago(minutes=5)))
    mine_pending_logs(mined)
    with open_db(mined) as conn:
        assert conn.execute("SELECT first_created_at FROM pattern_apps WHERE app_name = 'nginx'").fetchone()[0] == before
    assert _new(mined) == {"Disk quota exceeded for volume"}


@pytest.mark.asyncio
async def test_api_lists_only_new_patterns_and_flags_them(mined: Path, client):
    store_logs(mined, _row("Disk quota exceeded for volume", _ago(minutes=5)))
    mine_pending_logs(mined)
    res = await client.get("/api/patterns")
    flags = {p["template"]: p["is_new"] for p in res.json()["patterns"]}
    assert len(flags) == 3 and flags["Disk quota exceeded for volume"] is True and sum(flags.values()) == 1
    res = await client.get("/api/patterns", params={"new_only": "true"})
    body = res.json()
    assert [p["template"] for p in body["patterns"]] == ["Disk quota exceeded for volume"]
    assert body["total"] == 1 and body["total_logs"] == 1


def test_new_error_patterns_count_errors_only_and_are_redacted(mined: Path):
    store_logs(
        mined,
        _row("Login failed password=hunter2", _ago(minutes=5), severity=3),
        _row("Cache warmed", _ago(minutes=5), severity=6),
    )
    mine_pending_logs(mined)
    with open_db(mined) as conn:
        count, rows = new_error_patterns(conn)
        metrics = _new_error_patterns(conn)
    assert count == 1 and len(rows) == 1
    assert metrics is not None and metrics.count == 1
    assert metrics.patterns[0].app_name == "nginx" and metrics.patterns[0].min_severity == 3
    assert "hunter2" not in metrics.patterns[0].template
