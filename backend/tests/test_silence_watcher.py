"""
Quiet-source alert rules, checked by SilenceWatcher on an injected clock (no real waiting): when a
source counts as quiet, when watching starts again (start-up, a new or edited rule, a spell in
which LogShed could not see logs arrive, a clock jump, the end of a maintenance window), one notice
per quiet spell and per check, recovery notices, and what a restart keeps.
"""

import asyncio
import datetime
import sqlite3
from pathlib import Path

import pytest

from app.core.day_files import CERTIFICATE_NAME_KEY, KIND_DOCKER, KIND_SYSLOG
from app.core.migrations import run_migrations
from app.services import maintenance_service
from app.services.alert_evaluator import AlertEvaluator
from app.services.notifier import NotifierService
from app.services.silence_watcher import (
    ConfiguredSources,
    SilenceWatcher,
    format_duration,
    preview_sources,
    read_configured_sources,
    resolve_sources,
)
from app.services.source_activity import SourceActivity
from tests.wait_helpers import wait_until

US = 1_000_000
T0 = 1_780_000_000 * US  # 2026-05-28 20:26:40 UTC
NAS = "192.168.1.20"
ROUTER_A = "192.168.1.1"
ROUTER_B = "192.168.1.2"
WINDOW = 600


class FakeClock:
    def __init__(self, wall_us: int = T0):
        self.wall = wall_us
        self.mono = 1000.0

    def wall_us(self) -> int:
        return self.wall

    def monotonic(self) -> float:
        return self.mono

    def advance(self, seconds: float, wall_only: bool = False) -> None:
        self.wall += int(seconds * US)
        if not wall_only:
            self.mono += seconds


class Env:
    def __init__(self, tmp_path: Path, monkeypatch):
        self.db = tmp_path / "logs.db"
        monkeypatch.setenv("ENABLE_DOCKER", "false")
        monkeypatch.setenv("TZ", "UTC")
        run_migrations(self.db)
        for ip, alias in ((NAS, "nas"), (ROUTER_A, "router"), (ROUTER_B, "router")):
            self.sql("INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, '2026-01-01T00:00:00Z')", ip, alias)
        self.clock = FakeClock()
        self.activity = SourceActivity()
        self.evaluator = AlertEvaluator(self.db)
        self.blind: list[str] = []
        self.sent: list[dict] = []
        self.watcher = self.new_watcher()

        async def fake_send(_notifier, title, body, channel_id=None, **kwargs):
            self.sent.append({"title": title, "body": body})
            return True

        monkeypatch.setattr(NotifierService, "send_notification", fake_send)
        maintenance_service.update_cached_maintenance_sessions([])

    def new_watcher(self) -> SilenceWatcher:
        watcher = SilenceWatcher(
            self.db, clock=self.clock, activity=self.activity, evaluator=self.evaluator,
            blind_reason=lambda: self.blind[-1] if self.blind else None,
        )
        watcher.start_watching()
        return watcher

    def add_rule(self, name: str = "Quiet", hosts: str | None = None, apps: str | None = None,
                 window: int = WINDOW, recovery: bool = True, enabled: bool = True, notify: bool = True) -> int:
        self.sql(
            "INSERT INTO alert_rules (name, rule_type, filter_host, filter_app, window_seconds, cooldown_seconds, "
            "is_enabled, notify_recovery, notify, created_at) VALUES (?, 'silence', ?, ?, ?, 300, ?, ?, ?, '2026-01-01T00:00:00Z')",
            name, hosts, apps, window, int(enabled), int(recovery), int(notify),
        )
        self.evaluator.reload_rules()
        return self.sql("SELECT max(id) FROM alert_rules")[0][0]

    def sql(self, statement: str, *params) -> list[tuple]:
        conn = sqlite3.connect(self.db)
        try:
            rows = conn.execute(statement, params).fetchall()
            conn.commit()
            return rows
        finally:
            conn.close()

    def hear(self, address: str, kind: int = KIND_SYSLOG, app: str | None = None) -> None:
        self.activity.note([{"source_ip": address, "source_kind": kind, "app_name": app}], now_us=self.clock.wall)

    async def check(self, seconds: float = 0) -> list[dict]:
        """
        Advance the clock by seconds, checking every CHECK_INTERVAL on the way as the worker does
        (a longer gap counts as a stall), and return the notices sent.
        """
        before = len(self.sent)
        while True:
            step = min(seconds, SilenceWatcher.CHECK_INTERVAL)
            self.clock.advance(step)
            seconds -= step
            await self.watcher.check()
            if seconds <= 0:
                return self.sent[before:]

    def history(self) -> list[tuple]:
        return self.sql("SELECT rule_name, event, trigger_count, sample_log, incident_summary FROM alert_history ORDER BY id")

    def state(self, rule_id: int) -> dict[str, str]:
        return dict(self.sql("SELECT source_key, state FROM alert_silence_state WHERE rule_id = ?", rule_id))


@pytest.fixture
def env(tmp_path, monkeypatch) -> Env:
    return Env(tmp_path, monkeypatch)


async def _start(env: Env, **rule) -> int:
    """Hear every alias, add a rule and run its first check (it starts watching)."""
    for ip in (NAS, ROUTER_A):
        env.hear(ip)
    rule_id = env.add_rule(**rule)
    assert await env.check() == []
    return rule_id


@pytest.mark.asyncio
async def test_fires_once_after_the_window_and_not_before(env):
    await _start(env, hosts="nas")
    assert await env.check(WINDOW - 1) == []
    sent = await env.check(2)
    assert [n["title"] for n in sent] == ["LogShed: Quiet: nas has sent no logs"]
    assert "last log 2026-05-28 20:26 UTC (10 min ago)" in sent[0]["body"]
    assert await env.check(30) == [] and await env.check(WINDOW * 3) == []
    [(name, event, count, sample, summary)] = env.history()
    assert (name, event, count, sample) == ("Quiet", "silence", 1, None)
    assert summary.startswith("No logs for 10 min or more from:")
    assert env.sql("SELECT trigger_count, last_triggered_at IS NOT NULL FROM alert_rules") == [(1, 1)]


@pytest.mark.asyncio
async def test_a_log_restarts_the_window(env):
    await _start(env, hosts="nas")
    await env.check(WINDOW - 60)
    env.hear(NAS)
    assert await env.check(120) == []
    assert await env.check(WINDOW - 121) == []
    assert len(await env.check(2)) == 1


@pytest.mark.asyncio
async def test_sources_quiet_in_one_check_share_one_notice(env):
    await _start(env)
    sent = await env.check(WINDOW + 1)
    assert [n["title"] for n in sent] == ["LogShed: Quiet: 2 sources have sent no logs"]
    assert "**nas**" in sent[0]["body"] and "**router**" in sent[0]["body"]
    assert [row[1:3] for row in env.history()] == [("silence", 2)]


@pytest.mark.asyncio
async def test_an_alias_is_alive_while_any_of_its_addresses_sends(env):
    await _start(env, hosts="router")
    await env.check(WINDOW / 2)
    env.hear(ROUTER_B)
    assert await env.check(WINDOW / 2 + 1) == []


@pytest.mark.asyncio
async def test_recovery_notice_once_after_a_quiet_notice(env):
    await _start(env, hosts="nas")
    await env.check(WINDOW + 1)
    await env.check(3600)
    env.hear(NAS)
    sent = await env.check(30)
    assert [n["title"] for n in sent] == ["LogShed: Quiet: nas is sending logs again"]
    assert "after 1 h 10 min without logs" in sent[0]["body"]
    env.hear(NAS)
    assert await env.check(30) == []
    assert [row[1] for row in env.history()] == ["silence", "recovery"]
    assert env.state(1) == {"": "armed"}


@pytest.mark.asyncio
async def test_no_recovery_notice_when_the_rule_asks_for_none(env):
    await _start(env, hosts="nas", recovery=False)
    await env.check(WINDOW + 1)
    env.hear(NAS)
    assert await env.check(30) == []
    # Watching goes on: it can be reported quiet again
    assert len(await env.check(WINDOW + 1)) == 1


@pytest.mark.asyncio
async def test_a_history_only_rule_records_quiet_and_recovery_and_sends_nothing(env):
    await _start(env, hosts="nas", notify=False)
    assert await env.check(WINDOW + 1) == []
    env.hear(NAS)
    assert await env.check(30) == []
    assert [row[1] for row in env.history()] == ["silence", "recovery"]


@pytest.mark.asyncio
async def test_a_history_only_rule_without_recovery_records_only_the_quiet_spell(env):
    await _start(env, hosts="nas", recovery=False, notify=False)
    await env.check(WINDOW + 1)
    env.hear(NAS)
    await env.check(30)
    assert [row[1] for row in env.history()] == ["silence"]


def test_switching_to_history_only_changes_the_fingerprint_and_notifying_rules_keep_theirs():
    from types import SimpleNamespace
    from app.services.silence_watcher import rule_fingerprint
    base = dict(name="Quiet", rule_type="silence", channel_id=None, filter_host="nas", filter_app=None,
                window_seconds=WINDOW, notify_recovery=True)
    notifying = rule_fingerprint(SimpleNamespace(**base, notify=True))
    # The value rules stored before notify existed
    import hashlib
    old = hashlib.sha256("\x1f".join(["Quiet", "silence", "None", "nas", "", str(WINDOW), "1"]).encode()).hexdigest()[:16]
    assert notifying == old
    assert rule_fingerprint(SimpleNamespace(**base, notify=False)) != notifying


@pytest.mark.asyncio
async def test_sources_already_quiet_when_a_rule_starts_wait_for_their_next_log(env):
    env.activity.note([{"source_ip": NAS, "source_kind": KIND_SYSLOG}], now_us=T0 - 2 * 86400 * US)
    env.hear(ROUTER_A)
    rule_id = env.add_rule()
    await env.check()
    assert env.state(rule_id) == {"": "armed", "alias:nas": "dormant"}
    sent = await env.check(WINDOW + 1)
    assert [n["title"] for n in sent] == ["LogShed: Quiet: router has sent no logs"]
    assert await env.check(86400) == []
    # Back from retirement: watched from now on
    env.hear(NAS)
    assert await env.check(30) == []
    assert "alias:nas" not in env.state(rule_id)
    assert [n["title"] for n in await env.check(WINDOW + 1)] == ["LogShed: Quiet: nas has sent no logs"]


@pytest.mark.asyncio
async def test_after_a_restart_every_source_waits_one_window(env):
    rule_id = await _start(env, hosts="nas")
    # LogShed is down for two hours; the saved last-seen time is read back at start-up
    env.clock.advance(7200)
    env.watcher = env.new_watcher()
    assert await env.check() == []
    assert await env.check(WINDOW - 1) == []
    assert [n["title"] for n in await env.check(2)] == ["LogShed: Quiet: nas has sent no logs"]
    assert env.state(rule_id)["alias:nas"] == "quiet"


@pytest.mark.asyncio
async def test_a_source_back_within_the_window_after_a_restart_is_not_reported(env):
    await _start(env, hosts="nas")
    env.clock.advance(7200)
    env.watcher = env.new_watcher()
    await env.check()
    await env.check(WINDOW - 60)
    env.hear(NAS)
    assert await env.check(120) == []


@pytest.mark.asyncio
async def test_a_restart_repeats_no_notice_and_keeps_the_recovery(env):
    await _start(env, hosts="nas")
    await env.check(WINDOW + 1)
    env.clock.advance(600)
    env.watcher = env.new_watcher()
    assert await env.check() == [] and await env.check(WINDOW * 3) == []
    env.hear(NAS)
    assert [n["title"] for n in await env.check(30)] == ["LogShed: Quiet: nas is sending logs again"]


@pytest.mark.asyncio
async def test_a_restart_keeps_dormant_sources_dormant(env):
    env.activity.note([{"source_ip": NAS, "source_kind": KIND_SYSLOG}], now_us=T0 - 86400 * US)
    env.add_rule(hosts="nas")
    await env.check()
    env.watcher = env.new_watcher()
    assert await env.check(WINDOW * 5) == []


@pytest.mark.asyncio
async def test_editing_a_rule_starts_it_afresh(env):
    rule_id = await _start(env, hosts="nas")
    await env.check(WINDOW + 1)
    env.sql("UPDATE alert_rules SET window_seconds = 300 WHERE id = ?", rule_id)
    env.evaluator.reload_rules()
    # The still quiet source is now quiet longer than the new window: dormant, and no recovery notice later
    assert await env.check(30) == []
    assert env.state(rule_id) == {"": "armed", "alias:nas": "dormant"}
    env.hear(NAS)
    assert await env.check(30) == []


@pytest.mark.asyncio
async def test_a_counter_change_is_not_an_edit(env):
    rule_id = await _start(env, hosts="nas")
    await env.check(WINDOW + 1)
    env.sql("UPDATE alert_rules SET trigger_count = 0, display_order = 5 WHERE id = ?", rule_id)
    env.evaluator.reload_rules()
    env.hear(NAS)
    assert [n["title"] for n in await env.check(30)] == ["LogShed: Quiet: nas is sending logs again"]


@pytest.mark.asyncio
async def test_disabling_or_deleting_a_rule_forgets_its_state(env):
    first = await _start(env, hosts="nas", name="One")
    second = env.add_rule(hosts="nas", name="Two")
    await env.check()
    await env.check(WINDOW + 1)
    assert env.state(first) and env.state(second)
    env.sql("UPDATE alert_rules SET is_enabled = 0 WHERE id = ?", first)
    env.sql("DELETE FROM alert_rules WHERE id = ?", second)
    env.evaluator.reload_rules()
    await env.check(30)
    assert env.sql("SELECT count(*) FROM alert_silence_state") == [(0,)]


@pytest.mark.asyncio
async def test_no_rules_cost_nothing_and_notify_nothing(env):
    env.hear(NAS)
    assert await env.check(WINDOW * 10) == []
    assert env.sql("SELECT count(*) FROM alert_silence_state") == [(0,)]


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["log writes are paused", "storing logs is failing", "the log queue is more than half full",
                                    "LogShed is not running normally (starting, upgrading or in recovery)"])
async def test_nothing_is_quiet_while_logshed_cannot_see_logs_arrive(env, reason):
    await _start(env)
    await env.check(WINDOW / 2)
    env.blind.append(reason)
    # A long VACUUM, say: the window passes for every source while nothing is stored
    assert await env.check(WINDOW) == [] and await env.check(WINDOW) == []
    env.blind.clear()
    # Then every source is watched for one more window; logs buffered meanwhile are stored now
    assert await env.check(30) == []
    env.hear(NAS)
    assert await env.check(WINDOW - 31) == []
    assert [n["title"] for n in await env.check(2)] == ["LogShed: Quiet: router has sent no logs"]


@pytest.mark.asyncio
@pytest.mark.parametrize("jump", [7200, -7200])
async def test_a_clock_jump_starts_every_window_again(env, jump):
    await _start(env)
    await env.check(WINDOW / 2)
    env.clock.advance(jump, wall_only=True)
    assert await env.check(30) == []
    assert await env.check(WINDOW - 1) == []
    assert len(await env.check(30)) == 1


@pytest.mark.asyncio
async def test_a_maintenance_window_for_everything_holds_the_alert_until_one_window_after_its_end(env):
    await _start(env, hosts="nas")
    started = datetime.datetime.fromtimestamp(env.clock.wall / US, tz=datetime.timezone.utc)
    ends = started + datetime.timedelta(seconds=WINDOW * 2)
    env.sql(
        "INSERT INTO system_settings (key, value, updated_at, is_encrypted) VALUES ('maintenance_until', ?, '', 0)",
        ends.isoformat(),
    )
    _freeze_maintenance_clock(env)
    assert await env.check(WINDOW + 1) == [] and await env.check(WINDOW - 30) == []
    # Ended (the status reads the real time, so the row is cleared)
    env.sql("DELETE FROM system_settings WHERE key = 'maintenance_until'")
    assert await env.check(WINDOW - 30) == []
    assert len(await env.check(60)) == 1


def _freeze_maintenance_clock(env: Env) -> None:
    """get_maintenance_status compares with the real time: put the test clock's times in the future."""
    # The fake clock starts at a fixed instant in 2026: maintenance_until is compared with now
    # (datetime.now), so it is written relative to the real time instead
    real_now = datetime.datetime.now(datetime.timezone.utc)
    env.sql("UPDATE system_settings SET value = ? WHERE key = 'maintenance_until'",
            (real_now + datetime.timedelta(hours=1)).isoformat())


@pytest.mark.asyncio
async def test_a_maintenance_window_on_one_host_holds_only_that_host(env):
    await _start(env)
    far = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)).isoformat()
    maintenance_service.update_cached_maintenance_sessions(
        [{"session_id": "s1", "target_host": "nas", "target_app": None, "expires_at": far}]
    )
    try:
        sent = await env.check(WINDOW + 1)
        assert [n["title"] for n in sent] == ["LogShed: Quiet: router has sent no logs"]
        maintenance_service.update_cached_maintenance_sessions([])
        assert await env.check(WINDOW - 1) == []
        assert [n["title"] for n in await env.check(2)] == ["LogShed: Quiet: nas has sent no logs"]
    finally:
        maintenance_service.update_cached_maintenance_sessions([])


@pytest.mark.asyncio
async def test_recovery_during_maintenance_is_recorded_but_not_sent(env):
    await _start(env, hosts="nas")
    await env.check(WINDOW + 1)
    far = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)).isoformat()
    env.sql("INSERT INTO system_settings (key, value, updated_at, is_encrypted) VALUES ('maintenance_until', ?, '', 0)", far)
    env.hear(NAS)
    assert await env.check(30) == []
    assert [row[1] for row in env.history()] == ["silence", "recovery"]


@pytest.mark.asyncio
async def test_a_renamed_alias_is_neither_quiet_nor_recovered_by_mistake(env):
    rule_id = await _start(env)
    await env.check(WINDOW + 1)
    assert set(env.state(rule_id)) == {"", "alias:nas", "alias:router"}
    env.sql("UPDATE host_aliases SET alias = 'gateway' WHERE alias = 'router'")
    # The old name's report is dropped without a notice; the new name, quiet for long, waits for its next log
    assert await env.check(30) == []
    assert env.state(rule_id) == {"": "armed", "alias:nas": "quiet", "alias:gateway": "dormant"}
    assert await env.check(WINDOW * 2) == []
    env.hear(ROUTER_A)
    assert await env.check(30) == []
    assert [n["title"] for n in await env.check(WINDOW + 1)] == ["LogShed: Quiet: gateway has sent no logs"]


@pytest.mark.asyncio
async def test_an_address_without_an_alias_is_watched_and_never_forgotten(env):
    env.hear("10.0.0.9")
    env.add_rule(hosts="10.0.0.9")
    await env.check()
    assert "10.0.0.9" in env.activity._watched_addresses
    assert [n["title"] for n in await env.check(WINDOW + 1)] == ["LogShed: Quiet: 10.0.0.9 has sent no logs"]


@pytest.mark.asyncio
async def test_a_docker_host_counts_only_its_container_logs(env):
    env.sql(
        "INSERT INTO docker_endpoints (id, name, url, source_alias, enabled, created_at, updated_at) "
        "VALUES (2, 'Media box', 'tcp://192.168.1.30:2375', 'media', 1, '', '')"
    )
    env.hear("192.168.1.30", KIND_DOCKER)
    env.add_rule(hosts="media")
    await env.check()
    env.hear("192.168.1.30", KIND_SYSLOG)
    assert [n["title"] for n in await env.check(WINDOW + 1)] == ["LogShed: Quiet: Media box has sent no logs"]


@pytest.mark.asyncio
async def test_an_app_is_watched_from_its_first_log_then_by_name(env):
    env.add_rule(apps="Plex")
    await env.check()
    assert env.activity._watched_apps == {"plex"}
    # No time is kept for an app before a rule names it: watched from its next log
    assert await env.check(WINDOW + 1) == []
    env.hear(NAS, app="plex")
    assert await env.check(30) == []
    sent = await env.check(WINDOW + 1)
    assert [n["title"] for n in sent] == ["LogShed: Quiet: plex has sent no logs"]
    env.hear(ROUTER_A, app="PLEX")
    assert [n["title"] for n in await env.check(30)] == ["LogShed: Quiet: plex is sending logs again"]


@pytest.mark.asyncio
async def test_an_app_on_named_hosts_is_one_source_per_host(env):
    env.add_rule(hosts="nas, router", apps="plex")
    await env.check()
    env.hear(NAS, app="plex")
    env.hear(ROUTER_A, app="plex")
    await env.check(30)
    env.hear(NAS, app="plex")
    env.hear(NAS, app="other")
    assert [n["title"] for n in await env.check(WINDOW - 1)] == ["LogShed: Quiet: router / plex has sent no logs"]


@pytest.mark.asyncio
async def test_the_worker_survives_a_failing_check_and_stops(env, monkeypatch):
    calls = []

    async def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")

    monkeypatch.setattr(env.watcher, "check", flaky)
    monkeypatch.setattr(SilenceWatcher, "CHECK_INTERVAL", 0.01)
    task = asyncio.create_task(env.watcher.run())
    await wait_until(lambda: len(calls) >= 3)
    await env.watcher.stop()
    await asyncio.wait_for(task, timeout=5)


def test_resolve_sources_by_name_wildcard_and_address():
    config = ConfiguredSources(
        aliases=(("nas", (NAS,), ()), ("router", (ROUTER_A, ROUTER_B), ())),
        docker_hosts=((2, "Media box", "media", "192.168.1.30"),),
    )
    assert [s.key for s in resolve_sources(None, None, config)] == ["alias:nas", "alias:router", "docker:2@192.168.1.30"]
    assert [s.key for s in resolve_sources("rout*", None, config)] == ["alias:router"]
    assert [s.key for s in resolve_sources("192.168.1.2", None, config)] == ["alias:router"]
    assert [s.key for s in resolve_sources("media, 10.0.0.9, ghost", None, config)] == ["docker:2@192.168.1.30", "address:10.0.0.9"]
    assert [s.key for s in resolve_sources(None, "plex, Plex", config)] == ["app:plex"]


def test_preview_lists_last_seen_and_already_quiet():
    activity = SourceActivity()
    activity.note([{"source_ip": NAS, "source_kind": KIND_SYSLOG}], now_us=T0)
    config = ConfiguredSources(aliases=(("nas", (NAS,), ()), ("router", (ROUTER_A,), ())))
    rows = preview_sources(None, None, WINDOW, config, activity, now_us=T0 + 60 * US)
    assert [(s.name, last, quiet) for s, last, quiet in rows] == [("nas", T0, False), ("router", None, True)]
    rows = preview_sources(None, "plex", WINDOW, config, activity, now_us=T0)
    assert [(s.label, quiet) for s, _last, quiet in rows] == [("plex", None)]


@pytest.mark.parametrize("seconds,text", [(45, "45 s"), (600, "10 min"), (3600, "1 h"), (11100, "3 h 5 min"),
                                          (86400 * 2 + 3600 * 4, "2 d 4 h")])
def test_format_duration(seconds, text):
    assert format_duration(seconds) == text


@pytest.mark.asyncio
async def test_ingest_blind_reason_names_each_state(monkeypatch):
    from app.core import lifecycle
    from app.core import pipeline as pipeline_mod
    from app.services.silence_watcher import ingest_blind_reason

    class Consumer:
        is_paused = False
        insert_failing = False
        stalled = 0.0

        def stalled_seconds(self):
            return self.stalled

    consumer = Consumer()
    monkeypatch.setattr(pipeline_mod, "_log_queue", asyncio.Queue(maxsize=10))
    monkeypatch.setattr(pipeline_mod, "get_queue_consumer", lambda: consumer)
    lifecycle.reset()
    assert ingest_blind_reason() is None
    consumer.is_paused = True
    assert ingest_blind_reason() == "log writes are paused"
    consumer.is_paused, consumer.insert_failing = False, True
    assert ingest_blind_reason() == "storing logs is failing"
    consumer.insert_failing, consumer.stalled = False, 61.0
    assert "stored nothing for a while" in ingest_blind_reason()
    consumer.stalled = 0.0
    for n in range(5):
        pipeline_mod._log_queue.put_nowait(n)
    assert ingest_blind_reason() == "the log queue is more than half full"
    monkeypatch.setattr(pipeline_mod, "get_queue_consumer", lambda: None)
    assert ingest_blind_reason() == "the log writer is not running"
    monkeypatch.setattr(lifecycle, "is_ready", lambda: False)
    assert "not running normally" in ingest_blind_reason()


def test_a_log_dropped_by_a_full_queue_still_counts_as_heard(monkeypatch):
    from app.core import pipeline as pipeline_mod
    from app.services import source_activity

    activity = SourceActivity()
    monkeypatch.setattr(source_activity, "_activity", activity)
    monkeypatch.setattr(pipeline_mod, "get_source_activity", lambda: activity)
    queue: asyncio.Queue = asyncio.Queue(maxsize=1)
    queue.put_nowait({})
    monkeypatch.setattr(pipeline_mod, "_log_queue", queue)
    assert pipeline_mod.enqueue_entry({"source_ip": NAS, "source_kind": KIND_SYSLOG}) is False
    assert activity.last_seen(NAS, KIND_SYSLOG) is not None


@pytest.mark.asyncio
async def test_the_writer_reports_a_failing_insert_until_one_works(tmp_path, monkeypatch):
    from app.core.pipeline import QueueConsumer

    run_migrations(tmp_path / "logs.db")
    consumer = QueueConsumer(tmp_path / "logs.db")
    monkeypatch.setattr(QueueConsumer, "RETRY_BACKOFF", 0.001)
    seen = []
    calls = {"n": 0}

    def flaky_insert(batch):
        calls["n"] += 1
        seen.append(consumer.insert_failing)
        if calls["n"] < 3:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(consumer, "_insert_batch", flaky_insert)
    consumer._running = True
    inserted, _stored = await consumer._insert_with_retries([{"message": "x"}])
    assert inserted and seen == [False, True, True] and consumer.insert_failing is False
    consumer._close_conn()


@pytest.mark.asyncio
async def test_a_failed_save_still_sends_the_notice_and_is_retried(env, monkeypatch):
    rule_id = await _start(env, hosts="nas")
    real_write = env.watcher._write_changes
    calls = {"n": 0}

    def flaky(changes):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        real_write(changes)

    monkeypatch.setattr(env.watcher, "_write_changes", flaky)
    assert [n["title"] for n in await env.check(WINDOW + 1)] == ["LogShed: Quiet: nas has sent no logs"]
    assert calls["n"] >= 2
    assert env.state(rule_id)["alias:nas"] == "quiet"


@pytest.mark.asyncio
async def test_a_docker_host_moved_to_another_address_is_not_quiet_at_once(env):
    env.sql(
        "INSERT INTO docker_endpoints (id, name, url, source_alias, enabled, created_at, updated_at) "
        "VALUES (2, 'Media box', 'tcp://192.168.1.30:2375', 'media', 1, '', '')"
    )

    def all_send(docker_ip):
        env.hear(docker_ip, KIND_DOCKER)
        for ip in (NAS, ROUTER_A):
            env.hear(ip)

    all_send("192.168.1.30")
    env.add_rule()
    await env.check()
    # Watching for longer than a window, every source sending
    for _ in range(int(WINDOW * 2 / 30)):
        all_send("192.168.1.30")
        assert await env.check(30) == []
    env.sql("UPDATE docker_endpoints SET url = 'tcp://192.168.1.31:2375' WHERE id = 2")
    # Its logs now carry the new address, from which nothing has come yet: watched from its first log
    all_send("192.168.1.30")
    assert await env.check(30) == []
    all_send("192.168.1.31")
    assert await env.check(30) == []


@pytest.mark.asyncio
async def test_a_long_gap_between_checks_is_a_stall_not_quiet(env):
    await _start(env)
    env.clock.advance(WINDOW * 2)
    # The checks stopped (an event loop stall): logs that arrived meanwhile may not be stored yet
    assert await env.check(0) == []
    assert await env.check(WINDOW - 30) == []
    assert len(await env.check(60)) == 1


def _certify(env: Env, name: str, alias: str) -> None:
    """Give the host called alias (made when there is none) the client certificate name."""
    env.sql(
        "INSERT INTO syslog_hosts (alias, created_at) SELECT ?, '2026-01-01T00:00:00Z' WHERE NOT EXISTS "
        "(SELECT 1 FROM syslog_hosts WHERE lower(alias) = lower(?))", alias, alias,
    )
    env.sql(
        "INSERT INTO syslog_host_certificates (name, host_id, created_at)"
        " VALUES (?, (SELECT id FROM syslog_hosts WHERE lower(alias) = lower(?)), '2026-01-01T00:00:00Z')",
        name, alias,
    )


def _hear_certificate(env: Env, name: str, address: str = "198.51.100.9", app: str | None = None) -> None:
    env.activity.note(
        [{"source_ip": address, "source_kind": KIND_SYSLOG, "app_name": app, CERTIFICATE_NAME_KEY: name}],
        now_us=env.clock.wall,
    )


@pytest.mark.asyncio
async def test_a_host_named_by_certificate_only_goes_quiet_and_recovers_from_any_address(env):
    _certify(env, "vps.example", "vps")
    _hear_certificate(env, "VPS.example")
    env.add_rule(hosts="vps")
    assert await env.check() == []
    await env.check(WINDOW / 2)
    # A log over its certificate from another address keeps it alive
    _hear_certificate(env, "vps.example", address="203.0.113.50")
    assert await env.check(WINDOW / 2 + 1) == []
    assert [n["title"] for n in await env.check(WINDOW)] == ["LogShed: Quiet: vps has sent no logs"]
    _hear_certificate(env, "vps.example")
    assert [n["title"] for n in await env.check(30)] == ["LogShed: Quiet: vps is sending logs again"]


@pytest.mark.asyncio
async def test_every_host_rule_watches_a_certificate_only_host(env):
    _certify(env, "vps.example", "vps")
    _hear_certificate(env, "vps.example")
    await _start(env)
    sent = await env.check(WINDOW + 1)
    assert "**vps**" in sent[0]["body"]


def test_resolve_sources_matches_a_host_by_certificate_name_and_counts_its_apps():
    config = ConfiguredSources(aliases=(("nas", (NAS,), ()), ("vps", (), ("vps.example",))))
    [vps] = resolve_sources("*.example", None, config)
    assert (vps.key, vps.addresses, vps.certificates) == ("alias:vps", (), ("vps.example",))
    activity = SourceActivity()
    activity.set_watched(("sshd",), ())
    activity.note([{"source_ip": "198.51.100.9", "source_kind": KIND_SYSLOG, "app_name": "sshd",
                    CERTIFICATE_NAME_KEY: "vps.example"}], now_us=T0)
    [vps_sshd] = resolve_sources("vps", "sshd", config)
    assert vps_sshd.certificates == ("vps.example",)
    [(_source, last, quiet)] = preview_sources("vps", "sshd", WINDOW, config, activity, now_us=T0 + 1)
    assert (last, quiet) == (T0, False)


def test_configured_hosts_keep_address_order_with_certificate_only_hosts_last(env):
    _certify(env, "nas.example", "nas")
    _certify(env, "vps.example", "vps")
    conn = sqlite3.connect(env.db)
    try:
        config = read_configured_sources(conn)
    finally:
        conn.close()
    assert [(name, ips, certs) for name, ips, certs in config.aliases] == [
        ("router", (ROUTER_A, ROUTER_B), ()),
        ("nas", (NAS,), ("nas.example",)),
        ("vps", (), ("vps.example",)),
    ]


def test_configured_docker_hosts_follow_the_environment_on_the_local_host(env, monkeypatch):
    def docker_hosts():
        conn = sqlite3.connect(env.db)
        try:
            return read_configured_sources(conn).docker_hosts
        finally:
            conn.close()

    # Seeded off by ENABLE_DOCKER=false; ENABLE_DOCKER=true turns it on, at DOCKER_HOST's address
    monkeypatch.setenv("ENABLE_DOCKER", "true")
    monkeypatch.setenv("DOCKER_HOST", "tcp://socket-proxy:2375")
    assert [(i, ip) for i, _name, _alias, ip in docker_hosts()] == [(1, "socket-proxy")]
    monkeypatch.setenv("DOCKER_HOST", "none")
    assert docker_hosts() == ()
