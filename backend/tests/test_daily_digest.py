"""
Tests for DailyDigest analytical rollup, notification dispatch,
historical storage in alert_history, DailyDigestWorker background scheduler, and API endpoints.
"""

import asyncio
import datetime
from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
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
from app.services.daily_digest import (
    DailyDigestWorker,
    compute_daily_digest_rollup,
    digest_headline,
    format_digest_body,
    notification_summary,
    run_daily_digest,
)
from app.services.drop_filter import init_drop_filter
from app.services.notifier import encrypt_channel_url
from tests.db_helpers import open_db, insert_logs_sql
from tests.wait_helpers import wait_until


@pytest.fixture(autouse=True)
def reset_test_env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    pipeline_mod._dropped_by_filter_total = 0
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()

    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)

    run_migrations(db_file)
    get_or_create_master_key(key_file)
    init_drop_filter(db_file)

    yield

    pipeline_mod._log_queue = None
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()


@pytest.fixture
def auth_headers():
    token = create_session_token(user_id=1)
    return {
        "Cookie": f"{SESSION_COOKIE_NAME}={token}",
        "x-requested-with": "XMLHttpRequest",
    }


def _create_channel(db_file: Path, name: str, url: str = "gotify://example.com/token", is_enabled: bool = True) -> int:
    enc_url = encrypt_channel_url(url)
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with open_db(db_file) as conn:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO notification_channels (name, url, is_enabled, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (name, enc_url, 1 if is_enabled else 0, now_iso, now_iso),
        )
        return cur.lastrowid


def _set_setting(db_file: Path, key: str, value: str):
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with open_db(db_file) as conn:
        conn.execute(
            "INSERT INTO system_settings (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, value, now_iso),
        )


def _seed_logs(db_file: Path):
    """Seed logs across last 24h and older than 24h."""
    now = datetime.datetime.now(datetime.timezone.utc)
    recent_ts = now - datetime.timedelta(hours=2)
    # Stored as ingest stores them (ISO, UTC): a space-separated time sorts before an ISO cutoff on the same date
    recent_str = recent_ts.isoformat()

    old_ts = now - datetime.timedelta(hours=30)
    old_str = old_ts.isoformat()

    with open_db(db_file) as conn:
        # Logs within 24h:
        # Service 1: nginx (5 logs, 2 errors from host-a)
        for i in range(3):
            insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 6, 1, '10.0.0.1', 'host-a', 'nginx', ?, ?)",
                (recent_str, recent_str, f"nginx info log {i}", f"nginx info log {i}"),
            )
        for i in range(2):
            insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 3, 1, '10.0.0.1', 'host-a', 'nginx', ?, ?)",
                (recent_str, recent_str, f"nginx error log {i}", f"nginx error log {i}"),
            )

        # Service 2: backend (3 logs, all errors from docker container web-app)
        for i in range(3):
            insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 2, 1, '127.0.0.1', 'docker', 'web-app', ?, ?)",
                (recent_str, recent_str, f"web-app critical error {i}", f"web-app critical error {i}"),
            )

        # Service 3: postgres (2 logs, 1 error from host-db)
        insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 6, 1, '10.0.0.2', 'host-db', 'postgres', 'query ok', 'query ok')",
            (recent_str, recent_str),
        )
        insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 3, 1, '10.0.0.2', 'host-db', 'postgres', 'syntax error in query', 'syntax error in query')",
            (recent_str, recent_str),
        )

        # Service 4: redis (1 log, info)
        insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 6, 1, '10.0.0.3', 'host-cache', 'redis', 'connected', 'connected')",
            (recent_str, recent_str),
        )

        # Old log (>24h ago, must not be counted in 24h rollup)
        insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 1, 1, '10.0.0.9', 'old-host', 'old-service', 'ancient error', 'ancient error')",
            (old_str, old_str),
        )


def test_compute_daily_digest_rollup_empty(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    with open_db(db_file) as conn:
        rollup = compute_daily_digest_rollup(conn, window_hours=24, db_path=db_file)

    assert (rollup["total_logs"], rollup["total_errors"], rollup["sources"]) == (0, 0, 0)
    assert (rollup["sources_before"], rollup["stopped_sources"], rollup["started_sources"]) == (None, [], [])
    assert (rollup["new_error_patterns"], rollup["new_patterns"]) == (0, [])
    assert rollup["alerts_fired"] == []
    assert rollup["maintenance"] == []
    assert isinstance(rollup["storage_delta_str"], str)


def test_compute_daily_digest_rollup_with_data(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _seed_logs(db_file)

    with open_db(db_file) as conn:
        rollup = compute_daily_digest_rollup(conn, window_hours=24, db_path=db_file)

    # Total recent logs = 5 (nginx) + 3 (web-app) + 2 (postgres) + 1 (redis) = 11 (old log excluded)
    assert rollup["total_logs"] == 11
    # Total errors (severity <= 3): 2 (host-a) + 3 (web-app) + 1 (host-db) = 6
    assert rollup["total_errors"] == 6
    # host-a, host-db, host-cache and the Docker app web-app; old-host logged before the window
    assert rollup["sources"] == 4
    # old-host logged 30 hours ago, and nothing is older than 48 hours: the day before may be only
    # partly covered (a new install), so there is no comparison
    assert (rollup["sources_before"], rollup["stopped_sources"], rollup["started_sources"]) == (None, [], [])


def test_compute_daily_digest_rollup_counts_each_docker_app_as_a_source(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    recent_str = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).isoformat()
    with open_db(db_file) as conn:
        # Docker logs with a custom source_alias (docker-unraid) and source_ip 'docker': one source per app
        for app in ("seer", "radarr", "radarr"):
            insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 3, 1, 'docker', 'docker-unraid', ?, 'x', 'x')",
                (recent_str, recent_str, app),
            )
        rollup = compute_daily_digest_rollup(conn, window_hours=24, db_path=db_file)
    assert rollup["sources"] == 2


def _history(conn, rule_id, rule_name, hours_ago: float, event=None, maintenance_session_id=None):
    at = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago)).isoformat()
    conn.execute(
        "INSERT INTO alert_history (rule_id, rule_name, trigger_count, triggered_at, event, maintenance_session_id)"
        " VALUES (?, ?, 1, ?, ?, ?)",
        (rule_id, rule_name, at, event, maintenance_session_id),
    )


def test_compute_daily_digest_rollup_lists_alerts_fired_by_rule(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    with open_db(db_file) as conn:
        # History rows only: the rules themselves are not needed
        conn.execute("PRAGMA foreign_keys = OFF")
        _history(conn, 1, "Disk failing", 1)
        _history(conn, 1, "Disk failing", 3)
        _history(conn, 1, "Disk failing", 30)  # before the window
        _history(conn, 2, "Quiet NAS", 5, event="silence")
        _history(conn, 2, "Quiet NAS", 4, event="recovery")  # logs arriving again is not an alert
        _history(conn, None, "Daily Digest", 2)
        _history(conn, None, "Maintenance Window", 2, maintenance_session_id=7)
        _history(conn, None, "On-Demand Analysis", 2)
        # A rule deleted since keeps its firings (rule_id is set to NULL on delete), as the metrics count them
        _history(conn, None, "Old backup check", 6)
        conn.commit()
        rollup = compute_daily_digest_rollup(conn, window_hours=24, db_path=db_file)
    assert rollup["alerts_fired"] == [
        {"rule": "Disk failing", "count": 2},
        {"rule": "Old backup check", "count": 1},
        {"rule": "Quiet NAS", "count": 1},
    ]


def test_compute_daily_digest_rollup_lists_maintenance_windows_that_ran(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    now = datetime.datetime.now(datetime.timezone.utc)

    def at(hours: float) -> str:
        return (now + datetime.timedelta(hours=hours)).isoformat()

    with open_db(db_file) as conn:
        rows = [
            # session_id, label, reason, host, app, handling, dropped, created, expires, ended, active
            ("a", "Nightly backup", None, "nas", None, "drop", 120, at(-6), at(-5), at(-5.5), 0),
            ("b", None, "Upgrade", None, "plex", "silence_alerts", 0, at(-1), at(2), None, 1),
            ("c", None, "Old", None, None, "silence_alerts", 0, at(-40), at(-30), at(-30), 0),
        ]
        for sid, label, reason, host, app, handling, dropped, created, expires, ended, active in rows:
            conn.execute(
                "INSERT INTO maintenance_sessions (session_id, initiated_by, reason, log_handling, target_app, target_host, "
                "created_at, expires_at, is_active, ended_at, dropped_count, trigger_label) VALUES (?, 'admin', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sid, reason, handling, app, host, created, expires, active, ended, dropped, label),
            )
        conn.commit()
        rollup = compute_daily_digest_rollup(conn, window_hours=24, db_path=db_file)
    shown = [(m["name"], m["host"], m["app"], m["active"], m["dropped"]) for m in rollup["maintenance"]]
    assert shown == [("Nightly backup", "nas", None, False, 120), ("Upgrade", None, "plex", True, None)]


def test_compute_daily_digest_rollup_takes_the_new_error_patterns(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    found = (3, [("sshd", "Failed password for <*> from <*>", "2026-12-14T06:00:00Z", 3)])
    with patch("app.services.pattern_novelty.new_error_patterns", return_value=found) as novelty:
        with open_db(db_file) as conn:
            rollup = compute_daily_digest_rollup(conn, window_hours=24, db_path=db_file)
    assert novelty.call_args.kwargs["limit"] == 3
    assert (rollup["new_error_patterns"], rollup["new_patterns"]) == found


def _rollup(**fields) -> dict:
    base = {
        "since_iso": "2026-09-30T08:18:32.480Z", "total_logs": 5000, "total_errors": 12, "sources": 14,
        "sources_before": None, "stopped_sources": [], "started_sources": [],
        "new_error_patterns": 0, "new_patterns": [], "alerts_fired": [], "maintenance": [], "storage_delta_str": "+1.2 MB",
    }
    return {**base, **fields}


def test_format_digest_body_all_clear():
    body = format_digest_body(_rollup(), [], app_url="http://localhost:8000")
    assert body.split("\n\n") == [
        "14 sources logged, no new error patterns.",
        "[Link to LogShed (Last 24h, Error+)](http://localhost:8000/?time=2026-09-30T08%3A18%3A32.480Z&severity=3)",
        "Last 24h: 5,000 logs, 12 errors or worse, storage +1.2 MB.",
    ]
    # Known errors still arrive on an all-clear day: the line says no new error patterns, and the last
    # line counts them, one or none in the singular form
    one = format_digest_body(_rollup(sources=1, total_logs=1, total_errors=1), [])
    assert one == "1 source logged, no new error patterns.\n\nLast 24h: 1 log, 1 error or worse, storage +1.2 MB."
    assert format_digest_body(_rollup(total_errors=0), []).endswith("\n\nLast 24h: 5,000 logs, 0 errors or worse, storage +1.2 MB.")
    # No logs at all is news, not an all-clear
    assert format_digest_body(_rollup(sources=0, total_logs=0), []).startswith("No logs received in the last 24 hours.")


def test_compute_daily_digest_rollup_compares_with_the_day_before(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    now = datetime.datetime.now(datetime.timezone.utc)

    def log(hours_ago: float, alias: str, app: str, ip: str = "10.0.0.5"):
        at = (now - datetime.timedelta(hours=hours_ago)).isoformat()
        insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 6, 1, ?, ?, ?, 'x', 'x')",
            (at, at, ip, alias, app),
        )

    with open_db(db_file) as conn:
        # In both windows: nas (as NAS the day before, one source), and the Docker app plex
        log(2, "nas", "smbd")
        log(30, "NAS", "smbd")
        log(3, "docker", "plex", ip="docker")
        log(40, "docker", "Plex", ip="docker")
        # Only since: a host and a Docker app
        log(1, "camera", "motion")
        log(5, "docker", "Immich", ip="docker")
        # Only the day before: two hosts and a Docker app; older than 48 hours: not counted
        log(25, "printer", "cups")
        log(47, "router", "dnsmasq")
        log(26, "docker", "sonarr", ip="docker")
        log(50, "old-host", "cron")
        rollup = compute_daily_digest_rollup(conn, window_hours=24, db_path=db_file)
    assert (rollup["sources"], rollup["sources_before"]) == (4, 5)
    assert rollup["stopped_sources"] == ["printer", "router", "sonarr"]
    assert rollup["started_sources"] == ["camera", "Immich"]
    assert digest_headline(rollup, []) == "4 sources logged (1 fewer than the day before), no new error patterns."


@pytest.mark.parametrize("hours_ago", [None, 30, 47.5])
def test_compute_daily_digest_rollup_compares_only_with_a_whole_day_before(tmp_path: Path, hours_ago):
    """A first day, or a second day whose day before is only partly stored, gives no comparison."""
    db_file = tmp_path / "logs.db"
    now = datetime.datetime.now(datetime.timezone.utc)
    with open_db(db_file) as conn:
        for ago, alias in ((1, "nas"), (hours_ago, "router")):
            if ago is None:
                continue
            at = (now - datetime.timedelta(hours=ago)).isoformat()
            insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 6, 1, '10.0.0.5', ?, 'app', 'x', 'x')",
                (at, at, alias),
            )
        rollup = compute_daily_digest_rollup(conn, window_hours=24, db_path=db_file)
    assert (rollup["sources"], rollup["sources_before"]) == (1, None)
    assert (rollup["stopped_sources"], rollup["started_sources"]) == ([], [])
    assert digest_headline(rollup, []) == "1 source logged, no new error patterns."


def test_digest_headline_says_how_the_sources_changed():
    assert digest_headline(_rollup(sources=28, sources_before=33), []) == (
        "28 sources logged (5 fewer than the day before), no new error patterns."
    )
    assert digest_headline(_rollup(sources=33, sources_before=31), []) == (
        "33 sources logged (2 more than the day before), no new error patterns."
    )
    # The same count, or no logs the day before (a new install): no comparison
    assert digest_headline(_rollup(sources=28, sources_before=28), []) == "28 sources logged, no new error patterns."
    assert digest_headline(_rollup(sources=28, sources_before=None), []) == "28 sources logged, no new error patterns."
    assert digest_headline(_rollup(sources=1, sources_before=2), []) == (
        "1 source logged (1 fewer than the day before), no new error patterns."
    )
    assert digest_headline(_rollup(sources=1_204, sources_before=1), []) == (
        "1,204 sources logged (1,203 more than the day before), no new error patterns."
    )
    # A digest with something to look at still gives counts only
    assert digest_headline(_rollup(sources=28, sources_before=33, new_error_patterns=2), []) == "2 new error patterns."


def test_format_digest_body_names_the_sources_that_stopped_and_started_logging():
    rollup = _rollup(
        sources=10, sources_before=14,
        stopped_sources=["nas", "printer", "router", "sonarr", "ups"], started_sources=["camera"],
    )
    parts = format_digest_body(rollup, [], app_url="http://localhost:8000").split("\n\n")
    assert parts[0] == "10 sources logged (4 fewer than the day before), no new error patterns."
    # After the link, so a cut message keeps the link
    assert parts[1].startswith("[Link to LogShed")
    assert parts[2] == "### Stopped logging since the day before (5)\n- nas\n- printer\n- router\n- and 2 more"
    assert parts[3] == "### Started logging since the day before (1)\n- camera"
    assert parts[4].startswith("Last 24h:")
    # One more overall can be many stopped and more started
    parts = format_digest_body(_rollup(
        sources=15, sources_before=14, stopped_sources=["nas"], started_sources=["a", "b"],
    ), []).split("\n\n")
    assert parts[0] == "15 sources logged (1 more than the day before), no new error patterns."
    assert parts[1:3] == [
        "### Stopped logging since the day before (1)\n- nas",
        "### Started logging since the day before (2)\n- a\n- b",
    ]
    # Nothing changed: no section
    assert "logging since" not in format_digest_body(_rollup(sources_before=14), [])
    # With something to look at, the quiet-source rules say which sources went quiet
    body = format_digest_body(_rollup(stopped_sources=["nas"], started_sources=["a"], new_error_patterns=1), [])
    assert "logging since" not in body


def test_format_digest_body_lists_what_needs_attention():
    quiet = [
        SimpleNamespace(name="nas", app="backup", last_seen="2026-12-13T04:10:00+00:00"),
        SimpleNamespace(name="printer", app=None, last_seen=None),
    ]
    rollup = _rollup(
        new_error_patterns=7,
        new_patterns=[
            ("sshd", "Failed password for <*> from <*>", "2026-12-14T06:00:00Z", 3),
            ("app", "login with AKIAIOSFODNN7EXAMPLE `x` failed", "2026-12-14T05:00:00Z", 2),
        ],
        alerts_fired=[{"rule": "Disk failing", "count": 3}, {"rule": "UPS on battery", "count": 1}],
        maintenance=[
            {"name": "Nightly backup", "host": "nas", "app": None, "started_at": "2026-12-14T02:00:00+00:00",
             "ends_at": "2026-12-14T02:45:00+00:00", "active": False, "dropped": 1234},
            {"name": "Upgrade", "host": None, "app": "plex", "started_at": "2026-12-14T07:00:00+00:00",
             "ends_at": "2026-12-14T09:00:00+00:00", "active": True, "dropped": None},
        ],
    )
    body = format_digest_body(rollup, quiet)
    assert "\u2014" not in body
    assert "sources logged" not in body
    summary, *sections = body.split("\n\n")
    assert summary == "2 quiet sources, 7 new error patterns, 4 alerts fired."
    assert [s.split("\n")[0] for s in sections[:4]] == [
        "### Quiet sources (2)", "### New error patterns (7)", "### Alerts fired (4)", "### Maintenance windows (2)",
    ]
    assert re.fullmatch(r"- \*\*nas\*\* \(backup\): last log 2026-12-1\d \d\d:\d0 \S+", sections[0].split("\n")[1])
    assert sections[0].split("\n")[2] == "- **printer**: no logs seen yet"
    assert sections[1].split("\n")[1] == "- **sshd** (Error): `Failed password for <*> from <*>`"
    # Templates are log text: redacted, and a backtick cannot end the code span
    assert "AKIAIOSFODNN7EXAMPLE" not in body and "`x`" not in body
    assert sections[1].split("\n")[-1] == "- and 5 more (Console > Patterns, sorted by Newest first)"
    # A long template is cut at a word break, so the message stays short enough to arrive whole
    long_template = "omfwd: [wrkr <*> we had a generic or IO error with the remote server. The actual error message"
    line = format_digest_body(_rollup(new_error_patterns=1, new_patterns=[("rsyslogd", long_template, "", 3)]), []).split("\n\n")[1].split("\n")[1]
    assert line == "- **rsyslogd** (Error): `omfwd: [wrkr <*> we had a generic or IO error with the...`"
    assert sections[2].split("\n")[1:] == ["- **Disk failing**: 3 times", "- **UPS on battery**: once"]
    assert re.fullmatch(r"- \*\*Nightly backup\*\* on nas: \S+ \d\d:\d\d \S+ to \d\d:\d\d, 1,234 logs dropped", sections[3].split("\n")[1])
    assert re.fullmatch(r"- \*\*Upgrade\*\* on plex: \S+ \d\d:\d\d \S+ still running", sections[3].split("\n")[2])
    assert sections[4] == "Last 24h: 5,000 logs, 12 errors or worse, storage +1.2 MB."


def test_format_digest_body_stays_within_pushover_on_a_busy_day():
    """
    Every section lists at most three rows plus a count, and the links come straight after the summary
    line, so a service that cuts a long message (Pushover: 1,024 characters) still delivers them whole.
    """
    from apprise import NotifyFormat
    from apprise.conversion import convert_between

    quiet = [
        SimpleNamespace(name=f"docker-host-{i:02d}.home.example", app=f"container-name-{i:02d}", last_seen="2026-12-13T04:10:00+00:00")
        for i in range(12)
    ]
    long_template = "omfwd: [wrkr <*> we had a generic or IO error with the remote server <*> <*> again"
    rollup = _rollup(
        new_error_patterns=40,
        new_patterns=[(f"application-{i}", long_template, "", 3) for i in range(3)],
        alerts_fired=[{"rule": f"A fairly long alert rule name number {i}", "count": 100 + i} for i in range(9)],
        maintenance=[
            {"name": f"Scheduled maintenance window {i}", "host": "storage-server.home.example", "app": "backup-agent",
             "started_at": "2026-12-14T02:00:00+00:00", "ends_at": "2026-12-14T02:45:00+00:00", "active": False,
             "dropped": 123456}
            for i in range(6)
        ],
    )
    body = format_digest_body(rollup, quiet, app_url="https://logshed.home.example", for_notification=True)
    summary, link, patterns_link, *sections = body.split("\n\n")
    assert [line.split(":")[0] for line in summary.split("  \n")] == [
        "12 quiet sources", "40 new error patterns", "936 alerts fired", "12 errors or worse in 5,000 logs",
    ]
    assert link.startswith("[Link to LogShed (Last 24h, Error+)](https://logshed.home.example/?time=")
    assert patterns_link.startswith("[Link to Patterns (Last 24h, Error+, newest first)](https://logshed.home.example/?view=patterns&")
    assert [len(s.split("\n")) for s in sections[:4]] == [5, 5, 5, 5]  # heading, three rows, "and N more"
    assert sections[0].split("\n")[-1] == "- and 9 more"
    assert sections[2].split("\n")[-1] == "- and 6 more rules"
    assert sections[3].split("\n")[-1] == "- and 3 more"
    assert sections[4] == "Last 24h: 5,000 logs, 12 errors or worse, storage +1.2 MB."
    # What Pushover keeps: the first 1,024 characters of the HTML Apprise makes from the Markdown
    kept = convert_between(NotifyFormat.MARKDOWN, NotifyFormat.HTML, body)[:1024]
    assert all(line in kept for line in summary.split("  \n"))
    # The app that went quiet is named, however long its host's name is
    assert summary.startswith("12 quiet sources: container-name-00 on docker-..., container-name-01 on")
    assert "Link to LogShed (Last 24h, Error+)</a>" in kept
    assert "Link to Patterns (Last 24h, Error+, newest first)</a>" in kept


def test_the_notification_opens_with_the_names_a_lock_screen_shows():
    """The first lines name what needs a look; the History body keeps the one line of counts, and the rest is the same."""
    rollup = _rollup(
        new_error_patterns=5,
        new_patterns=[("sshd", "a", "", 3), (None, "b", "", 3), ("sshd", "c", "", 2)],
        alerts_fired=[{"rule": "Disk failing", "count": 2}, {"rule": "UPS on battery", "count": 1}],
    )
    quiet = [SimpleNamespace(name="nas", app="backup", last_seen=None), SimpleNamespace(name="printer", app=None, last_seen=None)]
    summary, *rest = format_digest_body(rollup, quiet, for_notification=True).split("\n\n")
    assert summary.split("  \n") == [
        "2 quiet sources: backup on nas, printer",
        "5 new error patterns: sshd, (no app) and 2 more",
        "3 alerts fired: Disk failing (2), UPS on battery",
        "12 errors or worse in 5,000 logs",
    ]
    history_summary, *history_rest = format_digest_body(rollup, quiet).split("\n\n")
    assert history_summary == "2 quiet sources, 5 new error patterns, 3 alerts fired."
    assert rest == history_rest


def test_notification_summary_edge_cases():
    # All clear: the same first line as History, then the errors and logs
    assert notification_summary(_rollup(total_logs=1, total_errors=1), []) == (
        "14 sources logged, no new error patterns.  \n1 error or worse in 1 log"
    )
    # No logs at all: said first, with the quiet sources when a rule names them
    silent = _rollup(sources=0, total_logs=0, total_errors=0)
    assert notification_summary(silent, []) == "No logs received in the last 24 hours."
    nas = SimpleNamespace(name="nas", app=None, last_seen=None)
    assert notification_summary(silent, [nas]) == "No logs received in the last 24 hours.  \n1 quiet source: nas"
    # A rule that names an app and no host: the source is the app, named once
    sshd = SimpleNamespace(name="sshd", app="sshd", last_seen=None)
    assert notification_summary(_rollup(), [sshd]).startswith("1 quiet source: sshd  \n")
    # Two apps whose names are the same up to the cut are still two
    twins = [("a" * 30 + end, "t", "", 3) for end in "xy"]
    assert notification_summary(_rollup(new_error_patterns=2, new_patterns=twins), []).count("a" * 28 + "...") == 2
    # More rules than fit
    rules = [{"rule": name, "count": 1} for name in "abcd"]
    assert "4 alerts fired: a, b, c and 1 more rule  \n" in notification_summary(_rollup(alerts_fired=rules), [])
    # A name from a received line stays on its line, is cut when long and cannot add a link
    odd = [("x\n\n[t](http://evil.example)", "a", "", 3), ("n" * 60, "b", "", 3)]
    first = notification_summary(_rollup(new_error_patterns=2, new_patterns=odd), []).split("  \n")[0]
    assert "[t](" not in first.replace("\\[", "")
    assert first.endswith(", " + "n" * 28 + "...")


def test_the_notification_summary_keeps_its_lines_in_pushover():
    from apprise import NotifyFormat
    from apprise.conversion import convert_between

    from app.services.notifier import _clean_pushover_message

    rollup = _rollup(new_error_patterns=1, new_patterns=[("sshd", "a", "", 3)])
    html = convert_between(NotifyFormat.MARKDOWN, NotifyFormat.HTML, format_digest_body(rollup, [], for_notification=True))
    assert _clean_pushover_message(html).split("\n")[:2] == ["1 new error pattern: sshd", "12 errors or worse in 5,000 logs"]


def test_the_digest_links_to_the_new_error_patterns_it_reports():
    """A second link, after the one to the logs, opens Patterns on the same window; without new patterns there is one link."""
    new = _rollup(new_error_patterns=2, new_patterns=[("sshd", "Failed password for <*>", "2026-12-14T06:00:00Z", 3)])
    _summary, logs_link, patterns_link, first_list, *_ = format_digest_body(new, [], app_url="http://localhost:8000/").split("\n\n")
    assert logs_link == "[Link to LogShed (Last 24h, Error+)](http://localhost:8000/?time=2026-09-30T08%3A18%3A32.480Z&severity=3)"
    assert patterns_link == (
        "[Link to Patterns (Last 24h, Error+, newest first)]"
        "(http://localhost:8000/?view=patterns&psort=first_seen%3Adesc&severity=3&time=2026-09-30T08%3A18%3A32.480Z)"
    )
    assert first_list.startswith("### New error patterns (2)")
    assert "Link to Patterns" not in format_digest_body(_rollup(alerts_fired=[{"rule": "a", "count": 1}]), [], app_url="http://localhost:8000")
    # Without a Public Instance URL (and in the copy kept in History, which is made without one) there are no links
    assert "](" not in format_digest_body(new, [])


def test_digest_headline_counts_what_needs_attention():
    assert digest_headline(_rollup(), []) == "14 sources logged, no new error patterns."
    rollup = _rollup(new_error_patterns=1, alerts_fired=[{"rule": "a", "count": 2}, {"rule": "b", "count": 1}])
    assert digest_headline(rollup, [SimpleNamespace(name="nas")]) == "1 quiet source, 1 new error pattern, 3 alerts fired."
    assert digest_headline(_rollup(new_error_patterns=2), []) == "2 new error patterns."


@pytest.mark.asyncio
async def test_run_daily_digest_dispatches_and_records_history(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _seed_logs(db_file)

    channel_id = _create_channel(db_file, "Admin Webhook", is_enabled=True)
    _set_setting(db_file, "daily_digest_enabled", "1")
    _set_setting(db_file, "daily_digest_channel_id", str(channel_id))
    _set_setting(db_file, "app_url", "http://localhost:8000")

    mock_notifier = MagicMock()
    mock_notifier.send_notification = AsyncMock(return_value=True)

    with patch("app.services.daily_digest.get_notifier", return_value=mock_notifier):
        res = await run_daily_digest(db_file, force=False)

    assert res["status"] == "ok"
    assert res["total_logs"] == 11
    assert res["error_count"] == 6
    assert res["channel_id"] == channel_id
    assert res["notification_sent"] is True

    # Verify notification body includes the link to LogShed
    sent_body = mock_notifier.send_notification.call_args[1]["body"]
    assert "[Link to LogShed (Last 24h, Error+)](http://localhost:8000/" in sent_body
    # Nothing quiet, new or fired: the all-clear line with the errors and logs, the link, then the totals
    assert sent_body.startswith("4 sources logged, no new error patterns.  \n6 errors or worse in 11 logs\n\n[Link to LogShed")
    assert re.search(r"\n\nLast 24h: 11 logs, 6 errors or worse, storage [^\n]+$", sent_body)
    assert (res["sources"], res["quiet_sources"], res["new_error_patterns"], res["alerts_fired"]) == (4, 0, 0, 0)

    # Verify alert_history table contains the digest WITHOUT the link to LogShed
    with open_db(db_file) as conn:
        row = conn.execute(
            "SELECT rule_name, trigger_count, channel_id, incident_summary, sample_log FROM alert_history WHERE id = ?",
            (res["history_id"],),
        ).fetchone()
        assert row is not None
        assert row[0] == "Daily Digest"
        assert row[1] == 11
        assert row[2] == channel_id
        assert "[Link to LogShed" not in row[3]
        assert row[4] == "4 sources logged, no new error patterns."

        # Verify daily_digest_last_run was updated in system_settings
        last_run = conn.execute("SELECT value FROM system_settings WHERE key = 'daily_digest_last_run'").fetchone()
        assert last_run is not None
        assert last_run[0] == res["triggered_at"]


@pytest.mark.asyncio
async def test_run_daily_digest_lists_the_quiet_sources(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _seed_logs(db_file)
    quiet = [SimpleNamespace(name="nas", app=None, last_seen="2026-12-13T04:10:00+00:00")]
    mock_notifier = MagicMock()
    mock_notifier.send_notification = AsyncMock(return_value=True)
    with patch("app.services.daily_digest.get_notifier", return_value=mock_notifier), \
            patch("app.services.system_metrics.quiet_sources_now", return_value=quiet):
        res = await run_daily_digest(db_file, force=True)
    body = mock_notifier.send_notification.call_args[1]["body"]
    assert body.startswith("1 quiet source: nas  \n6 errors or worse in 11 logs\n\n### Quiet sources (1)\n- **nas**: last log ")
    assert "sources logged" not in body
    assert res["quiet_sources"] == 1
    with open_db(db_file) as conn:
        preview = conn.execute("SELECT sample_log FROM alert_history WHERE id = ?", (res["history_id"],)).fetchone()[0]
    assert preview == "1 quiet source."


@pytest.mark.asyncio
async def test_run_daily_digest_sends_log_derived_names_with_no_link(tmp_path: Path):
    """A source name a received line set shows as written in the notification; History keeps it plain."""
    db_file = tmp_path / "logs.db"
    _seed_logs(db_file)
    quiet = [SimpleNamespace(name="[nas](https://evil.example/n)", app=None, last_seen=None)]
    mock_notifier = MagicMock()
    mock_notifier.send_notification = AsyncMock(return_value=True)
    with patch("app.services.daily_digest.get_notifier", return_value=mock_notifier), \
            patch("app.services.system_metrics.quiet_sources_now", return_value=quiet):
        res = await run_daily_digest(db_file, force=True)
    body = mock_notifier.send_notification.call_args[1]["body"]
    assert r"- **\[nas\](https://evil.example/n)**" in body
    with open_db(db_file) as conn:
        summary = conn.execute("SELECT incident_summary FROM alert_history WHERE id = ?", (res["history_id"],)).fetchone()[0]
    assert "- **[nas](https://evil.example/n)**" in summary


@pytest.mark.asyncio
async def test_run_daily_digest_skipped_when_disabled(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _create_channel(db_file, "Active Channel", is_enabled=True)
    _set_setting(db_file, "daily_digest_enabled", "0")

    res = await run_daily_digest(db_file, force=False)
    assert res["status"] == "skipped"
    assert res["reason"] == "daily_digest_disabled"


@pytest.mark.asyncio
async def test_run_daily_digest_without_channels_records_history(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _seed_logs(db_file)
    _set_setting(db_file, "daily_digest_enabled", "1")

    res = await run_daily_digest(db_file, force=False)

    assert res["status"] == "ok"
    assert res["total_logs"] == 11
    assert res["error_count"] == 6
    assert res["channel_id"] is None
    assert res["notification_sent"] is False

    with open_db(db_file) as conn:
        row = conn.execute(
            "SELECT rule_name, trigger_count, channel_id FROM alert_history WHERE id = ?",
            (res["history_id"],),
        ).fetchone()
        assert row is not None
        assert row[0] == "Daily Digest"
        assert row[1] == 11
        assert row[2] is None


@pytest.mark.asyncio
async def test_daily_digest_worker_trigger(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _create_channel(db_file, "Active Channel", is_enabled=True)
    _set_setting(db_file, "daily_digest_enabled", "1")

    worker = DailyDigestWorker(db_file)

    run_mock = AsyncMock(return_value={"status": "ok"})
    with patch("app.services.daily_digest.run_daily_digest", side_effect=run_mock):
        # Trigger worker immediately
        worker.trigger()

        # Start worker and run for one cycle
        task = asyncio.create_task(worker.run())
        await wait_until(lambda: run_mock.called)
        await worker.stop()
        await task


@pytest.mark.asyncio
async def test_daily_digest_api_endpoints(tmp_path: Path, auth_headers: dict):
    db_file = tmp_path / "logs.db"
    channel_id = _create_channel(db_file, "Digest Slack", is_enabled=True)

    app = create_app()

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        # 1. Update daily digest settings via POST /api/settings
        update_res = await client.post(
            "/api/settings",
            json={
                "daily_digest_enabled": True,
                "daily_digest_channel_id": channel_id,
                "daily_digest_schedule_time": "14:30",
            },
            headers=auth_headers,
        )
        assert update_res.status_code == 200

        # Invalid schedule time format
        invalid_res = await client.post(
            "/api/settings",
            json={"daily_digest_schedule_time": "invalid-time"},
            headers=auth_headers,
        )
        assert invalid_res.status_code == 422

        # 2. Verify settings in GET /api/settings
        get_res = await client.get("/api/settings", headers=auth_headers)
        assert get_res.status_code == 200
        settings_data = get_res.json()
        assert settings_data["daily_digest_enabled"] is True
        assert settings_data["daily_digest_channel_id"] == channel_id
        assert settings_data["daily_digest_schedule_time"] == "14:30"

        # 3. Trigger manual digest via POST /api/notifications/digest/send
        mock_notifier = MagicMock()
        mock_notifier.send_notification = AsyncMock(return_value=True)

        with patch("app.services.daily_digest.get_notifier", return_value=mock_notifier):
            send_res = await client.post("/api/notifications/digest/send", headers=auth_headers)

        assert send_res.status_code == 200
        digest_data = send_res.json()
        assert digest_data["status"] == "ok"
        assert digest_data["total_logs"] == 0
        assert digest_data["channel_id"] == channel_id
        assert digest_data["notification_sent"] is True
        assert "triggered_at" in digest_data


@pytest.mark.asyncio
async def test_daily_digest_worker_scheduled_trigger(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _create_channel(db_file, "Active Channel", is_enabled=True)
    _set_setting(db_file, "daily_digest_enabled", "1")
    _set_setting(db_file, "daily_digest_schedule_time", "08:00")
    # Last run yesterday
    yesterday_iso = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).isoformat()
    _set_setting(db_file, "daily_digest_last_run", yesterday_iso)

    worker = DailyDigestWorker(db_file)
    run_mock = AsyncMock(return_value={"status": "ok"})

    # Mock time so that local time is 08:30 (after 08:00)
    fake_now = datetime.datetime.now().astimezone().replace(hour=8, minute=30, second=0)

    with patch("datetime.datetime") as mock_dt, patch("app.services.daily_digest.run_daily_digest", side_effect=run_mock):
        mock_dt.now.return_value = fake_now
        mock_dt.fromisoformat = datetime.datetime.fromisoformat
        mock_dt.side_effect = lambda *args, **kw: datetime.datetime(*args, **kw)

        # Worker check
        task = asyncio.create_task(worker.run())
        await wait_until(lambda: run_mock.called)
        await worker.stop()
        await task


def _local_now(day_offset: int, hour: int, minute: int, second: int = 0) -> datetime.datetime:
    """An aware datetime in the container time zone, `day_offset` days from today."""
    base = datetime.datetime.now().astimezone() + datetime.timedelta(days=day_offset)
    return base.replace(hour=hour, minute=minute, second=second, microsecond=0)


def _should_run_at(db_file: Path, fake_now: datetime.datetime) -> bool:
    """Evaluate the worker schedule check with the container clock fixed at `fake_now`."""

    class FrozenDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return fake_now

    worker = DailyDigestWorker(db_file)
    with patch("datetime.datetime", FrozenDatetime):
        return worker._should_run_scheduled()


def _arm_digest(db_file: Path, armed_at: datetime.datetime, schedule_time: str = "09:00"):
    _set_setting(db_file, "daily_digest_enabled", "1")
    _set_setting(db_file, "daily_digest_schedule_time", schedule_time)
    _set_setting(db_file, "daily_digest_armed_at", armed_at.astimezone(datetime.timezone.utc).isoformat())


def test_scheduled_digest_waits_for_next_occurrence_after_arming(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _arm_digest(db_file, _local_now(0, 14, 0))

    # Armed at 14:00 for a 09:00 schedule: 14:00:30 today must not send.
    assert _should_run_at(db_file, _local_now(0, 14, 0, 30)) is False
    assert _should_run_at(db_file, _local_now(0, 23, 59)) is False
    # The first digest is tomorrow at the schedule time.
    assert _should_run_at(db_file, _local_now(1, 8, 59)) is False
    assert _should_run_at(db_file, _local_now(1, 9, 0)) is True


def test_scheduled_digest_catches_up_after_downtime(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _arm_digest(db_file, _local_now(-1, 14, 0))
    _set_setting(db_file, "daily_digest_last_run", _local_now(-1, 9, 0).isoformat())

    # The container was down at 09:00 today and starts again at 11:00.
    assert _should_run_at(db_file, _local_now(0, 11, 0)) is True


def test_scheduled_digest_without_armed_at_keeps_sending(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _set_setting(db_file, "daily_digest_enabled", "1")
    _set_setting(db_file, "daily_digest_schedule_time", "09:00")

    # An install upgraded from 1.2.x has no daily_digest_armed_at and no last run.
    assert _should_run_at(db_file, _local_now(0, 14, 0)) is True


def test_scheduled_digest_ignores_unparsable_armed_at(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _set_setting(db_file, "daily_digest_enabled", "1")
    _set_setting(db_file, "daily_digest_armed_at", "not-a-date")

    assert _should_run_at(db_file, _local_now(0, 14, 0)) is True


def test_scheduled_digest_schedule_moved_earlier_than_now_waits_until_tomorrow(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    # Armed at 14:00 when the schedule was moved from 18:00 to 09:00; nothing has run today.
    _arm_digest(db_file, _local_now(0, 14, 0), schedule_time="09:00")

    assert _should_run_at(db_file, _local_now(0, 14, 1)) is False
    assert _should_run_at(db_file, _local_now(1, 9, 0)) is True


def test_scheduled_digest_schedule_moved_later_today_runs_at_new_time(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    # Armed at 10:00 when the schedule was moved from 09:00 to 12:00; nothing has run today.
    _arm_digest(db_file, _local_now(0, 10, 0), schedule_time="12:00")

    assert _should_run_at(db_file, _local_now(0, 11, 59)) is False
    assert _should_run_at(db_file, _local_now(0, 12, 0)) is True


def test_scheduled_digest_schedule_moved_later_after_todays_run_sends_nothing_more(tmp_path: Path):
    db_file = tmp_path / "logs.db"
    _arm_digest(db_file, _local_now(0, 10, 0), schedule_time="12:00")
    _set_setting(db_file, "daily_digest_last_run", _local_now(0, 9, 0).isoformat())

    assert _should_run_at(db_file, _local_now(0, 12, 30)) is False


def _read_setting(db_file: Path, key: str):
    with open_db(db_file) as conn:
        row = conn.execute("SELECT value, is_encrypted FROM system_settings WHERE key = ?", (key,)).fetchone()
    return None if row is None else (row[0], row[1])


@pytest.mark.asyncio
async def test_settings_update_arms_digest_only_when_schedule_changes(tmp_path: Path, auth_headers: dict):
    db_file = tmp_path / "logs.db"
    app = create_app()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        async def save(**fields):
            res = await client.post("/api/settings", json=fields, headers=auth_headers)
            assert res.status_code == 200

        # A save that leaves the digest off does not arm it.
        await save(daily_digest_enabled=False, daily_digest_schedule_time="09:00")
        assert _read_setting(db_file, "daily_digest_armed_at") is None

        # Off to on arms it.
        await save(daily_digest_enabled=True, daily_digest_schedule_time="09:00")
        first = _read_setting(db_file, "daily_digest_armed_at")
        assert first is not None and first[1] == 0
        assert datetime.datetime.fromisoformat(first[0]).tzinfo is not None

        # A save that repeats the stored values keeps the marker.
        await save(daily_digest_enabled=True, daily_digest_channel_id=None, daily_digest_schedule_time=" 09:00 ")
        assert _read_setting(db_file, "daily_digest_armed_at") == first

        # A changed schedule time arms it again.
        await save(daily_digest_enabled=True, daily_digest_schedule_time="14:30")
        changed = _read_setting(db_file, "daily_digest_armed_at")
        assert changed != first
        assert datetime.datetime.fromisoformat(changed[0]) > datetime.datetime.fromisoformat(first[0])

        # Turning the digest off leaves the marker alone.
        await save(daily_digest_enabled=False, daily_digest_schedule_time="14:30")
        assert _read_setting(db_file, "daily_digest_armed_at") == changed

        # Turning it on again arms it again.
        await save(daily_digest_enabled=True, daily_digest_schedule_time="14:30")
        rearmed = _read_setting(db_file, "daily_digest_armed_at")
        assert datetime.datetime.fromisoformat(rearmed[0]) > datetime.datetime.fromisoformat(changed[0])


@pytest.mark.asyncio
async def test_manual_digest_send_does_not_arm_digest(tmp_path: Path, auth_headers: dict):
    db_file = tmp_path / "logs.db"
    _set_setting(db_file, "daily_digest_enabled", "1")
    app = create_app()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
        res = await client.post("/api/notifications/digest/send", headers=auth_headers)
        assert res.status_code == 200

    assert _read_setting(db_file, "daily_digest_armed_at") is None
    assert _read_setting(db_file, "daily_digest_last_run") is not None


def test_the_storage_change_counts_the_day_files_as_the_snapshots_do(tmp_path: Path):
    """
    The storage snapshots add the day files to logs.db's size, so the digest's current size must
    too: from logs.db alone, every digest on an install with day files reported the change as about
    minus the whole log store (-21.7 GB on the 50M-row load test).
    """
    from app.services.storage_metrics import record_metrics

    db_file = tmp_path / "logs.db"
    now = datetime.datetime.now(datetime.timezone.utc)
    with open_db(db_file) as conn:
        for i in range(2000):
            stamp = (now - datetime.timedelta(seconds=i)).isoformat()
            insert_logs_sql(conn, "INSERT INTO logs (timestamp, received_at, severity, facility, source_ip, source_alias, app_name, message, raw) VALUES (?, ?, 6, 1, '10.0.0.1', 'nas', 'kernel', ?, ?)",
                (stamp, stamp, f"line {i} " + "x" * 200, f"line {i}"))
    snapshot = record_metrics(db_file)
    assert snapshot["day_files_size_bytes"] > 400_000
    with open_db(db_file) as conn:
        rollup = compute_daily_digest_rollup(conn, window_hours=24, db_path=db_file)

    assert rollup["current_db_bytes"] >= snapshot["day_files_size_bytes"]
    # Nothing was written in between beyond the snapshot row itself
    assert abs(rollup["delta_bytes"]) < snapshot["day_files_size_bytes"] / 10, rollup["delta_bytes"]
