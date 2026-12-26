"""Tests for new-pattern alert rules: which new patterns a rule takes, one firing per pass, and what it sends."""

import datetime
import sqlite3
from pathlib import Path

import pytest

from app.core.day_files import KIND_SYSLOG
from app.core.migrations import run_migrations
from app.core.security import get_or_create_master_key, reset_crypto_cache
from app.services.ai_engine import AiAnalysisResult
from app.services.alert_evaluator import AlertEvaluator
from app.services.pattern_novelty import new_pattern_ids
from app.services.pattern_worker import BASELINE_KEY, PatternWorker, mine_pending_logs
from tests.db_helpers import open_db, store_logs


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    reset_crypto_cache()
    db_file = tmp_path / "logs.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.setenv("APP_URL", "https://logshed.lan/")
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    from app.core.config import invalidate_settings_cache
    invalidate_settings_cache()
    run_migrations(db_file)
    get_or_create_master_key(tmp_path / ".secret_key")
    return db_file


@pytest.fixture
def sent(monkeypatch) -> list[dict]:
    sent: list[dict] = []

    async def fake_send(self, title, body, channel_id=None, **kwargs):
        sent.append({"title": title, "body": body})
        return True

    from app.services.notifier import NotifierService
    monkeypatch.setattr(NotifierService, "send_notification", fake_send)
    return sent


def _ago(**kwargs) -> str:
    dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(**kwargs)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _row(message: str, host: str = "nas", ip: str = "10.0.0.1", app: str = "nginx", severity: int = 3) -> dict:
    return {
        "timestamp": _ago(minutes=5), "source_ip": ip, "source_alias": host, "app_name": app,
        "severity": severity, "message": message, "source_kind": KIND_SYSLOG,
    }


def _add_rule(db: Path, **fields) -> None:
    rule = {
        "name": "New errors", "rule_type": "new_pattern", "filter_severity": 3, "filter_host": None,
        "filter_app": None, "cooldown_seconds": 300, "ai_enrichment": 0, "notify": 1,
        **fields,
    }
    with open_db(db) as conn:
        conn.execute(
            "INSERT INTO alert_rules (name, rule_type, filter_severity, filter_host, filter_app, threshold_count, "
            "window_seconds, cooldown_seconds, ai_enrichment, is_enabled, notify, created_at) "
            "VALUES (?, ?, ?, ?, ?, 1, 60, ?, ?, 1, ?, '2026-12-01T00:00:00+00:00')",
            (rule["name"], rule["rule_type"], rule["filter_severity"], rule["filter_host"], rule["filter_app"],
             rule["cooldown_seconds"], rule["ai_enrichment"], rule["notify"]),
        )
        conn.commit()


@pytest.fixture
def mined(env: Path) -> Path:
    """nginx and redis mined once (the baseline), then aged three days, so later shapes are new."""
    store_logs(env, _row("GET /index.html 200", severity=6), _row("Ready to accept connections", app="redis", severity=6))
    mine_pending_logs(env)
    past = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=3)).isoformat(timespec="seconds")
    with open_db(env) as conn:
        conn.execute("UPDATE pattern_miner_info SET value = ? WHERE key = ?", (past, BASELINE_KEY))
        conn.execute("UPDATE pattern_apps SET first_created_at = ?", (past,))
        conn.execute("UPDATE log_patterns SET created_at = ?", (past,))
        conn.commit()
    return env


async def _fire(db: Path, *rows: dict) -> AlertEvaluator:
    """Store and mine the rows, then hand their new patterns to a fresh evaluator and wait for it."""
    before = set()
    with open_db(db) as conn:
        before = {int(r[0]) for r in conn.execute("SELECT id FROM log_patterns")}
    store_logs(db, *rows)
    mine_pending_logs(db)
    with open_db(db) as conn:
        made = [int(r[0]) for r in conn.execute("SELECT id FROM log_patterns") if int(r[0]) not in before]
        ids = sorted(new_pattern_ids(conn, made))
    evaluator = AlertEvaluator(db)
    await evaluator.evaluate_new_patterns(ids)
    await evaluator.stop()
    return evaluator


def _history(db: Path) -> list[tuple]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT rule_name, trigger_count, sample_log, incident_summary, trigger_host, trigger_app FROM alert_history"
        ).fetchall()
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_one_firing_lists_every_new_error_pattern_redacted(mined: Path, sent):
    _add_rule(mined)
    await _fire(
        mined,
        _row("Login failed for admin password=hunter2"),
        _row("Upstream timed out"),
        _row("Cache warmed", severity=6),
    )
    rows = _history(mined)
    assert len(rows) == 1
    name, count, sample, summary, host, app = rows[0]
    assert (name, count, host, app) == ("New errors", 2, "nas", "nginx")
    assert "Upstream timed out" in summary and "Cache warmed" not in summary
    assert "hunter2" not in summary and "hunter2" not in sample
    assert len(sent) == 1
    assert sent[0]["title"] == "LogShed: New errors: 2 new patterns"
    assert "Upstream timed out" in sent[0]["body"] and "hunter2" not in sent[0]["body"]
    assert "[View in LogShed](https://logshed.lan/operations/history?id=" in sent[0]["body"]
    assert "**Link:**" not in sent[0]["body"]


@pytest.mark.asyncio
async def test_rule_takes_only_its_hosts_apps_and_severity(mined: Path, sent):
    _add_rule(mined, name="Edge only", filter_host="edge")
    _add_rule(mined, name="Redis only", filter_app="redis")
    _add_rule(mined, name="Warnings too", filter_severity=4)
    await _fire(
        mined,
        _row("Disk is failing", host="edge", ip="10.0.0.9", severity=3),
        _row("Slow query logged", app="redis", severity=4),
    )
    got = {r[0]: r[1] for r in _history(mined)}
    assert got == {"Edge only": 1, "Warnings too": 2}


@pytest.mark.asyncio
async def test_known_patterns_and_cooldown_do_not_fire(mined: Path, sent):
    _add_rule(mined)
    # Known to nginx already: not new from another host either
    await _fire(mined, _row("GET /index.html 200", host="edge", ip="10.0.0.9", severity=3))
    assert _history(mined) == []
    evaluator = await _fire(mined, _row("Upstream timed out"))
    assert len(_history(mined)) == 1
    # The same evaluator within the cooldown: another new pattern is not reported
    store_logs(mined, _row("Certificate expired"))
    mine_pending_logs(mined)
    with open_db(mined) as conn:
        pid = conn.execute("SELECT id FROM log_patterns WHERE template = 'Certificate expired'").fetchone()[0]
    await evaluator.evaluate_new_patterns([pid])
    await evaluator.stop()
    assert len(_history(mined)) == 1


@pytest.mark.asyncio
async def test_history_only_rule_and_full_maintenance_send_nothing(mined: Path, sent, monkeypatch):
    _add_rule(mined, name="Quiet record", notify=0)
    _add_rule(mined, name="Notifies")
    monkeypatch.setattr(AlertEvaluator, "_is_maintenance_active", lambda self: True)
    await _fire(mined, _row("Upstream timed out"))
    assert sorted(r[0] for r in _history(mined)) == ["Notifies", "Quiet record"]
    assert sent == []


@pytest.mark.asyncio
async def test_ai_reads_the_patterns_redacted(mined: Path, sent, monkeypatch):
    _add_rule(mined, ai_enrichment=1)
    with open_db(mined) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES ('ai_enabled', '1', datetime('now'), 0)"
        )
        conn.commit()
    from app.core.config import invalidate_settings_cache
    invalidate_settings_cache()
    prompts: list[str] = []

    async def fake_ai(**kwargs):
        prompts.append(kwargs["prompt_override"])
        return AiAnalysisResult(
            summary="Logins are failing. See https://nas.lan/a_b/c and https://evil.example/x.", root_cause="Bad password.", remediation="Check the client.",
            raw_response="raw", prompt_sent="sent https://nas.lan/a_b/c", tokens_in=1, tokens_out=2, tokens_thoughts=0,
            tokens_used=3, model_used="model-x",
        )

    monkeypatch.setattr("app.services.ai_engine.execute_ai_analysis", fake_ai)
    await _fire(mined, _row("Login failed for admin password=hunter2"))
    assert len(prompts) == 1
    assert "New Log Patterns Alert" in prompts[0] and "Login failed for admin" in prompts[0]
    assert "hunter2" not in prompts[0]
    summary = _history(mined)[0][3]
    assert summary.startswith("1 new log pattern:") and "Logins are failing." in summary
    # A link stays when it is in what the model was sent
    assert "**AI Analysis:** Logins are failing. See https://nas.lan/a_b/c and evil[.]example/x." in sent[0]["body"]


@pytest.mark.asyncio
async def test_worker_hands_over_only_patterns_made_after_the_baseline(env: Path):
    handed: list[list[int]] = []

    async def on_new(ids: list[int]) -> None:
        handed.append(ids)

    worker = PatternWorker(env, on_new_patterns=on_new)
    try:
        # The backfill (no baseline yet): nothing is new
        store_logs(env, _row("GET /index.html 200"))
        assert worker._mine_once_sync() == 1
        await worker._hand_over_new_patterns()
        assert worker._mine_once_sync() == 0
        await worker._hand_over_new_patterns()
        assert handed == []
        with open_db(env) as conn:
            conn.execute("UPDATE pattern_apps SET first_created_at = '2000-01-01T00:00:00+00:00'")
            conn.execute("UPDATE pattern_miner_info SET value = '2000-01-01T00:00:00+00:00' WHERE key = ?", (BASELINE_KEY,))
            conn.commit()
        store_logs(env, _row("Upstream timed out"))
        assert worker._mine_once_sync() == 1
        await worker._hand_over_new_patterns()
        with open_db(env) as conn:
            pid = conn.execute("SELECT id FROM log_patterns WHERE template = 'Upstream timed out'").fetchone()[0]
        assert handed == [[pid]]
    finally:
        await worker.stop()
