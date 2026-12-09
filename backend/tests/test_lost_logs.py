"""
The lost-logs line and the "LogShed's Own Failures" alert preset: the reporter writes one line when
received logs were lost, and each kind of line the preset matches reaches the log queue through
LogShed's own log handler from the logger that really writes it.
"""

import asyncio
import logging

import pytest

from app.core import pipeline as pipeline_mod
from app.core.pipeline import get_queue, increment_dropped_count, increment_store_failed_count
from app.main import configure_internal_log_handler
from app.services import lost_logs
from app.services.alert_evaluator import CompiledAlertRule
from app.services.alert_presets import get_alert_preset_by_id
from app.services.lost_logs import LostLogsReporter


@pytest.fixture(autouse=True)
def reset_counters_and_handler(monkeypatch):
    # The kernel's UDP counter of this machine is not part of these tests unless one sets it
    monkeypatch.setattr(lost_logs, "get_udp_receive_errors", lambda: None)
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    pipeline_mod._store_failed_total = 0
    yield
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    pipeline_mod._store_failed_total = 0
    configure_internal_log_handler("DISABLED")


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _preset_rule() -> CompiledAlertRule:
    preset = get_alert_preset_by_id("logshed_failures")
    return CompiledAlertRule(
        id=1, name=preset["name"], rule_type=preset["rule_type"], channel_id=None,
        filter_app=preset.get("filter_app"), filter_host=preset.get("filter_host"),
        filter_severity=preset.get("filter_severity"), match_pattern=preset["match_pattern"],
        threshold_count=preset["threshold_count"], window_seconds=preset["window_seconds"],
        cooldown_seconds=preset["cooldown_seconds"], ai_enrichment=False, is_enabled=True,
    )


class TestLostLogsReporter:
    def test_nothing_lost_writes_nothing(self):
        reporter = LostLogsReporter(clock=FakeClock())
        assert reporter.pending() is False
        assert reporter.check() is None

    def test_losses_before_the_reporter_started_are_not_reported(self):
        increment_dropped_count(7)
        reporter = LostLogsReporter(clock=FakeClock())
        assert reporter.check() is None

    def test_queue_drops_and_refused_rows_are_added_up_once(self):
        clock = FakeClock()
        reporter = LostLogsReporter(clock=clock)
        clock.now += 60
        assert reporter.check() is None
        increment_dropped_count(1_200)
        increment_store_failed_count(34)
        clock.now += 60
        assert reporter.pending() is True
        line = reporter.check()
        assert line == (
            "LogShed lost 1,234 logs in the last 1 minute: it could not keep up (a full queue or UDP receive buffer), or the database refused them."
        )
        assert reporter.pending() is False
        assert reporter.check() is None

    def test_udp_datagrams_the_kernel_dropped_are_counted(self, monkeypatch):
        clock = FakeClock()
        reporter = LostLogsReporter(clock=clock)
        monkeypatch.setattr(lost_logs, "get_udp_receive_errors", lambda: 428_022)
        clock.now += 60
        assert reporter.check().startswith("LogShed lost 428,022 logs in the last 1 minute: ")

    def test_one_log_and_several_minutes(self):
        clock = FakeClock()
        reporter = LostLogsReporter(clock=clock)
        increment_store_failed_count(1)
        clock.now += 180
        assert reporter.check() == (
            "LogShed lost 1 log in the last 3 minutes: it could not keep up (a full queue or UDP receive buffer), or the database refused them."
        )

    def test_waits_for_room_in_the_queue_and_keeps_the_count(self, monkeypatch):
        clock = FakeClock()
        reporter = LostLogsReporter(clock=clock)
        increment_dropped_count(5)
        monkeypatch.setattr(lost_logs, "ingest_room", lambda room: False)
        clock.now += 60
        assert reporter.check() is None
        increment_dropped_count(5)
        monkeypatch.setattr(lost_logs, "ingest_room", lambda room: True)
        clock.now += 60
        assert reporter.check() == (
            "LogShed lost 10 logs in the last 2 minutes: it could not keep up (a full queue or UDP receive buffer), or the database refused them."
        )

    def test_counters_reset_starts_again(self):
        increment_dropped_count(5)
        reporter = LostLogsReporter(clock=FakeClock())
        pipeline_mod._dropped_logs_total = 0
        assert reporter.check() is None
        increment_dropped_count(2)
        assert reporter.check().startswith("LogShed lost 2 logs ")

    @pytest.mark.asyncio
    async def test_run_writes_the_line_to_logshed_own_log(self, monkeypatch):
        monkeypatch.setattr(lost_logs, "CHECK_INTERVAL", 0.01)
        configure_internal_log_handler("WARNING")
        reporter = LostLogsReporter()
        increment_dropped_count(3)
        task = asyncio.create_task(reporter.run())
        try:
            entry = await asyncio.wait_for(get_queue().get(), timeout=5)
        finally:
            task.cancel()
        assert entry["message"].startswith("LogShed lost 3 logs in the last ")
        assert entry["app_name"] == "ingest"
        assert entry["severity"] == 4
        assert _preset_rule().matches(entry) is True


class TestPresetLinesReachTheRule:
    """Each kind of line the preset matches, written by its real logger, is queued and matches the installed rule."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("logger_name,line", [
        ("app.backup", "Scheduled database backup failed: [Errno 30] Read-only file system"),
        ("app.backup", "BackupScheduleWorker error, backing off for 60s: database is locked"),
        ("app.ingest", "LogShed lost 12 logs in the last 1 minute: it could not keep up (a full queue or UDP receive buffer), or the database refused them."),
        ("app.collectors.syslog", "Failed to start Syslog UDP server on 0.0.0.0:514: [Errno 98] Address in use"),
        ("app.services.retention", "PruneWorker error, backing off for 120s: database disk image is malformed"),
    ])
    async def test_line_is_queued_and_matches(self, logger_name: str, line: str):
        configure_internal_log_handler("WARNING")
        logging.getLogger(logger_name).warning(line)
        entry = await asyncio.wait_for(get_queue().get(), timeout=5)
        assert entry["message"] == line
        assert entry["source_ip"] == "127.0.0.1"
        assert _preset_rule().matches(entry) is True

    @pytest.mark.asyncio
    async def test_the_pipeline_own_lines_never_reach_the_queue(self):
        """Why the lost-logs line exists: the pipeline's logger is not stored, so its refused-rows line cannot alert."""
        configure_internal_log_handler("WARNING")
        logging.getLogger("app.core.pipeline").error("3 logs could not be stored and were dropped (x)")
        logging.getLogger("app.ingest").warning("marker")
        entry = await asyncio.wait_for(get_queue().get(), timeout=5)
        assert entry["message"] == "marker"
