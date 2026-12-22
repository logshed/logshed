"""Tests for the Console volume chart of one mined pattern (GET /api/logs/histogram?pattern_id=...) and the rewrite marks on patterns."""

import datetime
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.day_files import KIND_SYSLOG
from app.core.migrations import run_migrations
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.main import create_app
from app.services import log_store, pattern_worker
from app.services.pattern_worker import mine_pending_logs
from tests.db_helpers import open_db, store_logs

UTC = datetime.timezone.utc


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    reset_crypto_cache()
    db_file = tmp_path / "logs.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.setenv("TZ", "UTC")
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


def _z(dt: datetime.datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _row(message: str, at: datetime.datetime, host="nas", ip="10.0.0.1", app="nginx", severity=6) -> dict:
    return {
        "timestamp": _z(at), "source_ip": ip, "source_alias": host, "app_name": app,
        "severity": severity, "message": message, "source_kind": KIND_SYSLOG,
    }


# A fixed hour a little in the past, so every log is today or yesterday and within the backfill
BASE = (datetime.datetime.now(UTC) - datetime.timedelta(hours=8)).replace(minute=0, second=0, microsecond=0)


def _pid(db: Path, template: str) -> int:
    with open_db(db) as conn:
        return int(conn.execute("SELECT id FROM log_patterns WHERE template = ?", (template,)).fetchone()[0])


@pytest.fixture
def mined(env: Path) -> Path:
    store_logs(
        env,
        _row("Upstream timed out", BASE + datetime.timedelta(minutes=5)),
        _row("Upstream timed out", BASE + datetime.timedelta(minutes=20), severity=3),
        _row("Upstream timed out", BASE + datetime.timedelta(minutes=50), host="edge", ip="10.0.0.9"),
        _row("Upstream timed out", BASE + datetime.timedelta(hours=2, minutes=1)),
        _row("Something else entirely", BASE + datetime.timedelta(minutes=6)),
    )
    mine_pending_logs(env)
    return env


async def _chart(client, **params) -> dict:
    res = await client.get("/api/logs/histogram", params=params)
    assert res.status_code == 200, res.text
    return res.json()


def _totals(body: dict) -> list[int]:
    return [b["error"] + b["warning"] + b["info"] + b["debug"] for b in body["buckets"]]


@pytest.mark.asyncio
async def test_short_range_on_15_minute_days_gives_15_minute_bars(mined: Path, client):
    pid = _pid(mined, "Upstream timed out")
    body = await _chart(client, pattern_id=pid, **{"from": _z(BASE), "to": _z(BASE + datetime.timedelta(hours=3))})
    assert body["bucket_seconds"] == 900 and body["min_bucket_seconds"] == 900
    totals = _totals(body)
    assert sum(totals) == 4
    # 00:05 and 00:20 in the first two quarters, 00:50 in the fourth, 02:01 in the ninth
    assert totals[0] == 1 and totals[1] == 1 and totals[3] == 1 and totals[8] == 1
    assert body["buckets"][1]["error"] == 1


@pytest.mark.asyncio
async def test_hosts_by_name_and_address_apps_and_severity(mined: Path, client):
    pid = _pid(mined, "Upstream timed out")
    span = {"from": _z(BASE), "to": _z(BASE + datetime.timedelta(hours=3))}
    assert sum(_totals(await _chart(client, pattern_id=pid, source=["edge"], **span))) == 1
    assert sum(_totals(await _chart(client, pattern_id=pid, source=["10.0.0.9"], **span))) == 1
    assert sum(_totals(await _chart(client, pattern_id=pid, app_name=["redis"], **span))) == 0
    assert sum(_totals(await _chart(client, pattern_id=pid, severity_max=3, **span))) == 1


@pytest.mark.asyncio
async def test_unknown_pattern_gives_empty_bars_and_a_text_search_is_refused(mined: Path, client):
    span = {"from": _z(BASE), "to": _z(BASE + datetime.timedelta(hours=3))}
    assert sum(_totals(await _chart(client, pattern_id=999999, **span))) == 0
    res = await client.get("/api/logs/histogram", params={"pattern_id": 1, "query": "timed", **span})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_a_range_touching_an_hourly_day_gives_hour_bars(env: Path, client):
    day_start = (datetime.datetime.now(UTC) - datetime.timedelta(days=3)).replace(hour=0, minute=0, second=0, microsecond=0)
    store_logs(
        env,
        _row("Upstream timed out", day_start + datetime.timedelta(hours=22, minutes=40)),
        _row("Upstream timed out", day_start + datetime.timedelta(hours=22, minutes=50)),
    )
    mine_pending_logs(env)
    with open_db(env) as conn:
        pattern_worker._fold_day_to_hours(conn, day_start.date().isoformat())
        conn.commit()
    pid = _pid(env, "Upstream timed out")
    # A from inside the hour still takes the folded hour's bucket
    body = await _chart(
        client, pattern_id=pid,
        **{"from": _z(day_start + datetime.timedelta(hours=22, minutes=30)), "to": _z(day_start + datetime.timedelta(hours=26))},
    )
    assert body["bucket_seconds"] == 3600 and body["min_bucket_seconds"] == 3600
    assert _totals(body)[0] == 2


@pytest.mark.asyncio
async def test_coverage_counted_from_counted_to_and_days_reset_for_counting(mined: Path, client):
    pid = _pid(mined, "Upstream timed out")
    body = await _chart(client, pattern_id=pid, **{"from": _z(BASE), "to": _z(BASE + datetime.timedelta(hours=3))})
    with open_db(mined) as conn:
        oldest_day = conn.execute("SELECT MIN(day) FROM pattern_miner_state").fetchone()[0]
    assert body["counted_from"].startswith(f"{oldest_day}T00:00:00")
    assert body["counted_to"].startswith(_z(BASE + datetime.timedelta(hours=2, minutes=1))[:19])
    assert body["uncounted_days"] == []
    with open_db(mined) as conn:
        pattern_worker.remine_days(conn, [oldest_day])
    body = await _chart(client, pattern_id=pid, **{"from": _z(BASE), "to": _z(BASE + datetime.timedelta(hours=3))})
    assert body["uncounted_days"] == [oldest_day]


@pytest.mark.asyncio
async def test_a_day_still_to_be_reset_is_not_counted_yet(mined: Path, client, monkeypatch):
    pid = _pid(mined, "Upstream timed out")
    # The rename has listed its days and reset none
    monkeypatch.setattr(pattern_worker, "_reset_next_day", lambda _conn: False)
    with open_db(mined) as conn:
        oldest_day = conn.execute("SELECT MIN(day) FROM pattern_miner_state").fetchone()[0]
        pattern_worker.remine_days(conn, [oldest_day])
        assert conn.execute("SELECT last_mined_id FROM pattern_miner_state WHERE day = ?", (oldest_day,)).fetchone()[0] > 0
    body = await _chart(client, pattern_id=pid, **{"from": _z(BASE), "to": _z(BASE + datetime.timedelta(hours=3))})
    assert body["uncounted_days"] == [oldest_day]


@pytest.mark.asyncio
async def test_all_time_starts_at_the_oldest_mined_day(env: Path, client):
    old = datetime.datetime.now(UTC) - datetime.timedelta(days=9)
    store_logs(env, _row("Upstream timed out", old), _row("Upstream timed out", BASE))
    mine_pending_logs(env)
    pid = _pid(env, "Upstream timed out")
    with open_db(env) as conn:
        oldest_day = conn.execute("SELECT MIN(day) FROM pattern_miner_state").fetchone()[0]
    assert oldest_day > old.date().isoformat()
    body = await _chart(client, pattern_id=pid)
    assert body["range_from"].startswith(f"{oldest_day}T00:00:00")
    plain = await _chart(client)
    assert plain["range_from"] < body["range_from"] and plain["min_bucket_seconds"] is None


@pytest.mark.asyncio
async def test_a_pattern_chart_leaves_the_log_count_cache_alone(mined: Path, client, monkeypatch):
    def _no(*_a, **_k):
        raise AssertionError("the pattern chart counted logs")

    monkeypatch.setattr(log_store, "histogram", _no)
    pid = _pid(mined, "Upstream timed out")
    body = await _chart(client, pattern_id=pid, **{"from": _z(BASE), "to": _z(BASE + datetime.timedelta(hours=3))})
    assert sum(_totals(body)) == 4


def _rewrite_rule(db: Path) -> None:
    """A severity rule that stores nginx's errors as info."""
    with open_db(db) as conn:
        conn.execute(
            "INSERT INTO severity_rules (name, app_pattern, message_pattern, sent_severity, new_severity, created_at) "
            "VALUES ('quiet nginx', 'nginx', '*', 3, 6, '2026-12-01T00:00:00+00:00')"
        )
        conn.commit()


def _sent_as(row: dict, pri: int) -> dict:
    return {**row, "raw": f"<{pri}>Dec 14 10:00:00 nas nginx: {row['message']}"}


@pytest.fixture
def rewrites(env: Path, monkeypatch) -> Path:
    from app.services import severity_rules

    _rewrite_rule(env)
    monkeypatch.setattr(severity_rules, "get_severity_filter", lambda: severity_rules.SeverityFilter(env))
    at = BASE + datetime.timedelta(minutes=5)
    store_logs(
        env,
        # Sent as error (PRI 11), stored as info by the rule
        _sent_as(_row("Upstream timed out", at), 11),
        # Sent as info (PRI 14): not rewritten
        _sent_as(_row("Cache warmed", at), 14),
        # Mixed: one rewritten info log, and a warning nobody changed, the pattern's worst
        _sent_as(_row("Disk usage high", at), 11),
        _sent_as(_row("Disk usage high", at, severity=4), 12),
    )
    mine_pending_logs(env)
    return env


@pytest.mark.asyncio
async def test_patterns_name_the_severities_a_rule_changed_at_their_worst(rewrites: Path, client):
    res = await client.get("/api/patterns", params={"from": _z(BASE), "to": _z(BASE + datetime.timedelta(hours=1))})
    got = {p["template"]: (p["min_severity"], p["rewritten_from"]) for p in res.json()["patterns"]}
    assert got == {
        "Upstream timed out": (6, [3]),
        "Cache warmed": (6, []),
        "Disk usage high": (4, []),
    }


def test_folding_a_day_into_hours_keeps_the_rewrite_bits(rewrites: Path):
    with open_db(rewrites) as conn:
        conn.execute("UPDATE log_pattern_buckets SET slot = slot + 1 WHERE rewritten_mask != 0")
        conn.execute(
            "INSERT INTO log_pattern_buckets (pattern_id, day, slot, source_id, severity, count, rewritten_mask) "
            "SELECT pattern_id, day, slot + 1, source_id, severity, 1, 32 FROM log_pattern_buckets WHERE rewritten_mask != 0"
        )
        day = conn.execute("SELECT day FROM pattern_miner_state").fetchone()[0]
        pattern_worker._fold_day_to_hours(conn, day)
        conn.commit()
        masks = [r[0] for r in conn.execute("SELECT rewritten_mask FROM log_pattern_buckets WHERE rewritten_mask != 0")]
    # One folded bucket per pattern with a rewrite (Upstream timed out, and Disk usage high at info)
    assert masks == [8 | 32, 8 | 32]
