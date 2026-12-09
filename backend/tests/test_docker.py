"""
Tests for Docker collector, framing, container filtering, and socket fallback.
"""

import asyncio
import datetime
import json
import logging
import os
from pathlib import Path
from unittest.mock import patch
import socket
import time
import pytest
import httpx

from app.core.migrations import run_migrations
from app.collectors.syslog import AliasCache, reload_active_alias_caches
from app.core.pipeline import KeyedMultilineAssembler
from app.collectors.docker_collector import (
    MAX_TTY_BUFFER,
    DockerTailer,
    _batch_update_app_aliases,
    _build_client,
    _canonical_utc_timestamp,
    _demux_stream,
    _detect_severity,
    _event_since,
    _extract_docker_timestamp,
    _make_log_entry,
    _parse_docker_host,
    _parse_docker_message_content,
    _should_ignore_container,
    _started_at_since,
    _tail_container_logs,
    resolve_container_display_name,
)
from tests.db_helpers import open_db
from tests.wait_helpers import stays_true, wait_for_log, wait_until


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    p = tmp_path / "docker_test.db"
    run_migrations(p)
    return p


# ===================================================================
# 1. Docker Host Parsing
# ===================================================================

class TestDockerHostParsing:

    def test_unix_socket_default(self):
        """Default DOCKER_HOST should parse to unix socket."""
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DOCKER_HOST", None)
            base_url, uds_path = _parse_docker_host()
            assert uds_path == "/var/run/docker.sock"
            assert "localhost" in base_url

    def test_unix_socket_explicit(self):
        """Explicit unix:// DOCKER_HOST should parse correctly."""
        with patch.dict(os.environ, {"DOCKER_HOST": "unix:///var/run/docker.sock"}):
            base_url, uds_path = _parse_docker_host()
            assert uds_path == "/var/run/docker.sock"
            assert "localhost" in base_url

    def test_tcp_proxy(self):
        """tcp:// DOCKER_HOST should parse to HTTP endpoint with no UDS."""
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://proxy:2375"}):
            base_url, uds_path = _parse_docker_host()
            assert uds_path is None
            assert "proxy" in base_url
            assert "2375" in base_url

    def test_tcp_custom_port(self):
        """tcp:// with custom port should be preserved."""
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://192.168.1.100:2376"}):
            base_url, uds_path = _parse_docker_host()
            assert uds_path is None
            assert "192.168.1.100" in base_url
            assert "2376" in base_url

    def test_http_scheme(self):
        """http:// DOCKER_HOST should parse correctly."""
        with patch.dict(os.environ, {"DOCKER_HOST": "http://192.168.1.50:2375"}):
            base_url, uds_path = _parse_docker_host()
            assert uds_path is None
            assert base_url == "http://192.168.1.50:2375/v1.43"

    def test_https_scheme(self):
        """https:// DOCKER_HOST should parse correctly."""
        with patch.dict(os.environ, {"DOCKER_HOST": "https://docker.lan:2376"}):
            base_url, uds_path = _parse_docker_host()
            assert uds_path is None
            assert base_url == "https://docker.lan:2376/v1.43"

    def test_enable_docker_env_off_disables_local_host(self):
        """ENABLE_DOCKER=false turns off the DOCKER_HOST endpoint, as in 1.2.x."""
        with patch.dict(os.environ, {"ENABLE_DOCKER": "false", "DOCKER_HOST": "unix:///var/run/docker.sock"}):
            assert _parse_docker_host(enable_docker=True) == ("", None)

    def test_enable_docker_env_off_keeps_explicit_hosts(self):
        """ENABLE_DOCKER=false does not block another Docker host's URL or its connection test."""
        with patch.dict(os.environ, {"ENABLE_DOCKER": "false"}), \
                patch("app.core.config.get_cached_setting", return_value=False):
            assert _parse_docker_host(docker_host="tcp://10.0.0.5:2375")[0] == "http://10.0.0.5:2375/v1.43"
            assert _parse_docker_host(enable_docker=True, docker_host="tcp://10.0.0.5:2375")[0] == "http://10.0.0.5:2375/v1.43"


# ===================================================================
# 2. Docker Log Framing & Parsing
# ===================================================================

class TestDockerLogParsing:

    def test_make_log_entry_fields(self):
        """_make_log_entry should produce correct dict shape defaulting to 'docker'."""
        entry = _make_log_entry("my-app", "abc123def", "Server started")
        assert entry["source_alias"] == "docker"
        assert entry["app_name"] == "my-app"
        assert entry["source_ip"] == "docker"
        assert entry["message"] == "Server started"
        assert entry["severity"] == 6
        assert entry["facility"] == 1
        datetime.datetime.fromisoformat(entry["timestamp"])
        datetime.datetime.fromisoformat(entry["received_at"])

    def test_make_log_entry_source_alias_override(self):
        """_make_log_entry uses the configured Docker source alias."""
        entry = _make_log_entry("redis-cache", "xyz789", "Ready to accept connections", source_alias="pve-node1-docker")
        assert entry["source_alias"] == "pve-node1-docker"
        assert entry["app_name"] == "redis-cache"

    def test_make_log_entry_strips_ansi_and_control_chars(self):
        """_make_log_entry should strip ANSI escape sequences and non-printable control characters."""
        raw_msg = "2026-09-11T19:40:00.041Z [\x1b[32minfo\x1b[39m][Plex Scan]: Beginning scan \x1b[1;31merr\x1b[0m \x07"
        entry = _make_log_entry("seerr", "c123", raw_msg)
        assert entry["message"] == "2026-09-11T19:40:00.041Z [info][Plex Scan]: Beginning scan err "
        assert entry["raw"] == "2026-09-11T19:40:00.041Z [info][Plex Scan]: Beginning scan err "

    def test_make_log_entry_cleans_a_different_raw_on_its_own(self):
        """When the parsed message differs from the raw line, each is cleaned separately."""
        entry = _make_log_entry(
            "traefik", "c124", "Router \x1b[33mready\x1b[0m",
            raw='time="x" level=info msg="Router \x1b[33mready\x1b[0m"\x07',
        )
        assert entry["message"] == "Router ready"
        assert entry["raw"] == 'time="x" level=info msg="Router ready"'

    def test_docker_timestamps_take_the_stored_form(self):
        """Docker's timestamps leave the collector in the form the queue consumer would store."""
        from app.collectors.docker_collector import _canonical_utc_timestamp
        from app.core.pipeline import QueueConsumer

        received = "2030-01-01T00:00:00+00:00"
        for ts in [
            "2026-11-09T12:00:00.123456789Z",
            "2026-11-09T12:00:00.999999999Z",
            "2026-11-09T12:00:00.000000400Z",
            "2026-11-09T12:00:00.5Z",
            "2026-11-09T12:00:00Z",
            "2026-11-09T12:00:00.000000Z",
        ]:
            canonical = _canonical_utc_timestamp(ts)
            parsed = [{"timestamp": ts, "received_at": received}]
            QueueConsumer._normalize_timestamps(parsed)
            assert canonical == parsed[0]["timestamp"], ts
            stored = [{"timestamp": canonical, "received_at": received}]
            QueueConsumer._normalize_timestamps(stored)
            assert stored[0]["timestamp"] == canonical
        assert _canonical_utc_timestamp("2026-11-09T12:00:00.123+02:00") == "2026-11-09T12:00:00.123+02:00"
        entry = _make_log_entry("app", "c1", "hello", timestamp="2026-11-09T12:00:00.123456789Z")
        assert entry["timestamp"] == "2026-11-09T12:00:00.123456+00:00"

    def test_clean_log_text_keeps_printable_and_layout_characters(self):
        """Printable text (any script) comes back unchanged; tabs and newlines stay; controls and escapes go."""
        from app.core.pipeline import clean_log_text

        plain = "GET /api/v1/items 200 41ms caf\u00e9 \u65e5\u672c"
        assert clean_log_text(plain) is plain
        assert clean_log_text("a\tb\nc\r\n") == "a\tb\nc\r\n"
        assert clean_log_text("no\u00a0break") == "no\u00a0break"
        assert clean_log_text("bell\x07 and nul\x00") == "bell and nul"
        assert clean_log_text("\x1b[1;31merror\x1b[0m\tdone") == "error\tdone"
        assert clean_log_text("") == ""

    def test_should_ignore_container(self, monkeypatch):
        """Self-containers and explicitly excluded containers should be ignored."""
        # Default self-container names
        assert _should_ignore_container("abc123456789", "logshed") is True
        assert _should_ignore_container("abc123456789", "/log_shed") is True
        assert _should_ignore_container("abc123456789", "log-shed") is True

        # Non-self container
        assert _should_ignore_container("def987654321", "nginx") is False
        assert _should_ignore_container("def987654321", "/nextcloud") is False

        # Match container short ID against HOSTNAME env var
        monkeypatch.setenv("HOSTNAME", "abc123456789")
        assert _should_ignore_container("abc123456789def012345678", "custom-app-name") is True

        # Match the configured exclusion list
        excluded = "my-db,custom_redis"
        assert _should_ignore_container("111222333444", "my-db", exclude_containers=excluded) is True
        assert _should_ignore_container("111222333444", "/custom_redis", exclude_containers=excluded) is True
        assert _should_ignore_container("111222333444", "plex", exclude_containers=excluded) is False

        # Match resolved display_name against exclusion list
        assert _should_ignore_container("111222333444", "raw_service_1", display_name="my-db", exclude_containers=excluded) is True
        assert _should_ignore_container("111222333444", "logshed", display_name="some_service") is True
        assert _should_ignore_container("111222333444", "raw_service_2", display_name="logshed") is True
        assert _should_ignore_container("111222333444", "plex_raw", display_name="plex_alias", exclude_containers=excluded) is False


# ===================================================================
# 3. Graceful Docker Socket Fallback
# ===================================================================

def _fake_socket(monkeypatch, appears_on_check: int | None):
    """
    Make /var/run/docker.sock missing, or appear on the given os.path.exists check. Every other
    path keeps the real answer: pathlib's Path.exists goes through os.path.exists on Python 3.14,
    so answering True for everything would also fake the settings database.
    """
    real_exists = os.path.exists
    checks = 0

    def _exists(path):
        nonlocal checks
        if path == "/var/run/docker.sock":
            checks += 1
            return appears_on_check is not None and checks >= appears_on_check
        return real_exists(path)

    monkeypatch.setattr(os.path, "exists", _exists)


class TestDockerSocketFallback:
    """
    Each tailer keeps its alias cache on a temporary database and gets an explicit enable_docker, so
    the tests read neither /data nor the process-wide settings cache, and a found socket is
    answered by a fake Docker API, never the machine's own daemon.
    """

    @staticmethod
    def _tailer(tmp_path, **kwargs) -> DockerTailer:
        return DockerTailer(
            KeyedMultilineAssembler(),
            db_path=str(tmp_path / "logs.db"),
            enable_docker=True,
            **kwargs,
        )

    @pytest.mark.asyncio
    async def test_socket_not_found_fallback(self, monkeypatch, caplog, tmp_path):
        caplog.set_level(logging.INFO)
        monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
        _fake_socket(monkeypatch, appears_on_check=None)
        tailer = self._tailer(tmp_path, socket_poll_interval=0.01, socket_poll_max=0.02)

        task = asyncio.create_task(tailer.run())
        await wait_for_log(
            caplog,
            "Docker socket not found at /var/run/docker.sock. "
            "Docker container tailing disabled; operating in syslog-only mode.",
        )

        assert "Polling for socket before fallback" in caplog.text
        assert not task.done()

        await tailer.stop()
        await task
        assert task.done()

    @pytest.mark.asyncio
    async def test_socket_polling_attaches_when_socket_appears(self, monkeypatch, caplog, tmp_path):
        """If docker.sock is missing at first but appears during polling, DockerTailer connects."""
        caplog.set_level(logging.INFO)
        monkeypatch.setenv("DOCKER_HOST", "unix:///var/run/docker.sock")
        _fake_socket(monkeypatch, appears_on_check=2)
        tailer = self._tailer(tmp_path, socket_poll_interval=0.02, socket_poll_max=0.5)

        pings = []

        def _client(*args, **kwargs) -> httpx.AsyncClient:
            def handler(request: httpx.Request) -> httpx.Response:
                pings.append(request.url.path)
                return httpx.Response(200, text="OK")

            return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://docker")

        async def _mock_attach(client):
            pass

        async def _mock_watch(client):
            await tailer._cancel_event.wait()

        monkeypatch.setattr("app.collectors.docker_collector._build_client", _client)
        monkeypatch.setattr(tailer, "_attach_running_containers", _mock_attach)
        monkeypatch.setattr(tailer, "_watch_events", _mock_watch)

        task = asyncio.create_task(tailer.run())
        await wait_for_log(caplog, "Connected to Docker daemon at /var/run/docker.sock")

        assert "Docker socket found at /var/run/docker.sock" in caplog.text
        assert pings == ["/_ping"]
        await tailer.stop()
        await task

    @pytest.mark.asyncio
    async def test_docker_disabled_by_config(self, monkeypatch, caplog, tmp_path):
        """Setting DOCKER_HOST=none immediately operates in syslog-only mode without polling delay."""
        caplog.set_level(logging.INFO)
        monkeypatch.setenv("DOCKER_HOST", "none")
        tailer = self._tailer(tmp_path)

        task = asyncio.create_task(tailer.run())
        await wait_for_log(caplog, "Docker container tailing disabled by configuration; operating in syslog-only mode.")

        assert "Polling for socket" not in caplog.text
        await tailer.stop()
        await task
        assert task.done()

    @pytest.mark.asyncio
    async def test_remote_tcp_connection_failure_logging(self, monkeypatch, caplog, tmp_path):
        """Remote TCP connection failures should log descriptive error with target URL."""
        caplog.set_level(logging.WARNING)
        # Point to an unallocated port on localhost to trigger connection failure
        monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:59999")
        tailer = self._tailer(tmp_path)

        task = asyncio.create_task(tailer.run())
        await wait_for_log(caplog, "Docker connection error at http://127.0.0.1:59999")

        await tailer.stop()
        await task


# ===================================================================
# 4. Tailer Task Map Cleanup & Reconnection
# ===================================================================

class TestDockerTailerTaskCleanup:

    @pytest.mark.asyncio
    async def test_tailer_reconnects_on_transient_disconnect(self):
        """Container tailer task auto-reconnects on transient disconnect/EOF and stays in _tailers."""
        assembler = KeyedMultilineAssembler()
        tailer = DockerTailer(assembler)

        container_id = "test_container_123456"
        container_name = "test_app"

        class MockResponse:
            def raise_for_status(self):
                pass

            async def aiter_bytes(self):
                if False:
                    yield b""

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                return MockResponse()

        mock_client = MockClient()

        tailer._start_tailer(mock_client, container_id, container_name)
        assert container_id in tailer._tailers
        task, _ = tailer._tailers[container_id]

        # After EOF, the task does not die; it remains running and in _tailers
        await stays_true(lambda: not task.done() and container_id in tailer._tailers, 0.05)

        # It terminates permanently when container is stopped
        await tailer._stop_tailer(container_id)
        assert task.done()
        assert container_id not in tailer._tailers

        await tailer.stop()

    @pytest.mark.asyncio
    async def test_tailer_task_permanent_termination_on_die_and_shutdown(self):
        """Tailers only terminate permanently when _stop_tailer() or stop() is called."""
        assembler = KeyedMultilineAssembler()
        tailer = DockerTailer(assembler)

        container_id = "test_container_die"
        container_name = "test_die_app"

        class MockResponse:
            def raise_for_status(self):
                pass

            async def aiter_bytes(self):
                await asyncio.sleep(10)
                if False:
                    yield b""

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                return MockResponse()

        mock_client = MockClient()
        tailer._start_tailer(mock_client, container_id, container_name)
        assert container_id in tailer._tailers
        task, _ = tailer._tailers[container_id]
        assert not task.done()

        # Stop tailer (simulate container die event)
        await tailer._stop_tailer(container_id)
        assert task.done()
        assert container_id not in tailer._tailers

        await tailer.stop()


# ===================================================================
# 5. Log Stream Framing & Severity Mapping
# ===================================================================

class TestDockerLogStreamSeverityAndReconnect:

    @pytest.mark.asyncio
    async def test_multiplexed_stderr_and_stdout_severity(self):
        """Multiplexed stream frames parse severity from content, not falsely marking stderr as Error."""
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed

        # Frame 1: stdout with info (stream_type = 1)
        stdout_msg = b"System initialized successfully\n"
        stdout_frame = bytes([1, 0, 0, 0]) + len(stdout_msg).to_bytes(4, "big") + stdout_msg

        # Frame 2: stderr with explicit ERROR (stream_type = 2)
        stderr_err_msg = b"ERROR: database connection failure\n"
        stderr_err_frame = bytes([2, 0, 0, 0]) + len(stderr_err_msg).to_bytes(4, "big") + stderr_err_msg

        # Frame 3: stderr with normal INFO (stream_type = 2)
        stderr_info_msg = b"[INFO] [celery.app.trace] Task succeeded in 0.05s\n"
        stderr_info_frame = bytes([2, 0, 0, 0]) + len(stderr_info_msg).to_bytes(4, "big") + stderr_info_msg

        combined_payload = stdout_frame + stderr_err_frame + stderr_info_frame

        cancel_event = asyncio.Event()

        class MockResponse:
            def raise_for_status(self):
                pass

            async def aiter_bytes(self):
                yield combined_payload
                cancel_event.set()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                return MockResponse()

        mock_client = MockClient()
        await _tail_container_logs(
            mock_client,
            "cid123",
            "test_app",
            assembler,
            cancel_event,
        )

        assert len(entries) == 3
        # stdout without explicit level defaults to INFO
        assert entries[0]["message"] == "System initialized successfully"
        assert entries[0]["severity"] == 6  # RFC Info

        # stderr with ERROR gets Error
        assert entries[1]["message"] == "ERROR: database connection failure"
        assert entries[1]["severity"] == 3  # RFC Error

        # stderr with INFO stays INFO (does NOT become a false error)
        assert entries[2]["message"] == "[INFO] [celery.app.trace] Task succeeded in 0.05s"
        assert entries[2]["severity"] == 6  # RFC Info

    @pytest.mark.asyncio
    async def test_auto_reconnect_on_remote_protocol_error(self, monkeypatch):
        """Transient RemoteProtocolError triggers retry without terminating the stream task."""
        monkeypatch.setattr("app.collectors.docker_collector._CONTAINER_INITIAL_BACKOFF", 0.01)

        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed

        cancel_event = asyncio.Event()
        attempts = 0

        class MockResponse1:
            def raise_for_status(self):
                pass

            async def aiter_bytes(self):
                if False:
                    yield b""
                raise httpx.RemoteProtocolError("Connection reset by peer")

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        class MockResponse2:
            def raise_for_status(self):
                pass

            async def aiter_bytes(self):
                msg = b"Reconnected and alive\n"
                frame = bytes([1, 0, 0, 0]) + len(msg).to_bytes(4, "big") + msg
                yield frame
                cancel_event.set()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    return MockResponse1()
                return MockResponse2()

        mock_client = MockClient()
        await _tail_container_logs(
            mock_client,
            "cid123",
            "test_app",
            assembler,
            cancel_event,
        )

        assert attempts == 2
        assert len(entries) == 1
        assert entries[0]["message"] == "Reconnected and alive"
        assert entries[0]["severity"] == 6


# ===================================================================
# 6. Content-Aware Severity Detection
# ===================================================================

class TestDetectSeverity:

    def test_logfmt_severity(self):
        assert _detect_severity('time="2026-09-06T10:28:14Z" level=info msg="cache refreshed"') == 6
        assert _detect_severity('time="2026-09-06T10:28:14Z" level=error msg="failed to connect"') == 3
        assert _detect_severity('time="2026-09-06T10:28:14Z" level=warn msg="high memory"') == 4
        assert _detect_severity('level=warning msg="deprecated API"') == 4
        assert _detect_severity('lvl=debug msg="trace context"') == 7

    def test_bracketed_severity(self):
        assert _detect_severity("[2026-09-06 11:27:00,104] [INFO] [celery.app.trace] Task succeeded") == 6
        assert _detect_severity("[ERROR] database pool exhausted") == 3
        assert _detect_severity("[WARN] slow disk response") == 4
        assert _detect_severity("[DEBUG] user authenticated") == 7
        assert _detect_severity("[FATAL] out of memory") == 2

    def test_colon_prefix_severity(self):
        assert _detect_severity("INFO: 127.0.0.1:40676 - 'GET /api/healthz HTTP/1.1' 200 OK") == 6
        assert _detect_severity("ERROR: 127.0.0.1:40676 - 'GET /api/data HTTP/1.1' 500 Internal Server Error") == 3
        assert _detect_severity("WARNING: configuration file missing key, using default") == 4
        assert _detect_severity("LOG: checkpoint complete: wrote 25 buffers") == 6

    def test_timestamp_delimited_severity(self):
        assert _detect_severity("2026-09-06 10:20:04 INFO All scopes processed") == 6
        assert _detect_severity("2026-09-06 10:20:04 ERROR Sync failed for target host") == 3
        assert _detect_severity("2026-09-06 10:20:04 WARN Retry attempt 1") == 4

    def test_ansi_colored_severity(self):
        assert _detect_severity("2026-09-06T10:27:00.012Z \x1b[32minfo\x1b[39m|Jobs|: Starting scheduled job") == 6
        assert _detect_severity("2026-09-06T10:27:00.012Z \x1b[31merror\x1b[39m|Jobs|: Job failed") == 3

    def test_json_severity(self):
        assert _detect_severity('{"level": "info", "message": "server listening"}') == 6
        assert _detect_severity('{"level": "error", "message": "unhandled rejection"}') == 3

    def test_exceptions_and_panics(self):
        assert _detect_severity("Traceback (most recent call last):") == 3
        assert _detect_severity("Exception: failed to parse config") == 3
        assert _detect_severity("panic: runtime error: invalid memory address") == 2

    def test_fallback_unstructured_text(self):
        # Normal lines with no explicit log level default to RFC Info (6)
        assert _detect_severity("Server configuration was transferred successfully.") == 6
        assert _detect_severity("DHCP Server leased IP 172.22.2.161 to Wii") == 6
        assert _detect_severity("") == 6

    def test_long_lines_read_like_the_whole_cleaned_line(self, monkeypatch):
        """Cleaning only the head of a long line gives the severity that cleaning all of it gives."""
        import app.core.pipeline as pipeline_mod

        starts = ["", " " * 900, "\x00\x01" * 450, "\t\n" * 520, "x" * 210, "\x1b[31m" * 120, "\x1b]0;title" + "y" * 1100]
        levels = ["ERROR: disk full", "[WARN] slow", "level=debug", '"severity": "crit"', "plain text", "  "]
        ends = ["", " " * 2000, "z" * 2000, " \x1b\\ error: " + "w" * 1500, "\x07[ERROR] later"]
        lines = [start + level + end for start in starts for level in levels for end in ends]
        lines += ["a" * 1020 + "\x1b[1m" + "b" * 500, " " * 1023 + "error: at the cut " + "c" * 900]

        fast = [_detect_severity(line) for line in lines]
        monkeypatch.setattr(pipeline_mod, "_SEVERITY_CLEAN_CHARS", 10**9)
        full = [_detect_severity(line) for line in lines]
        assert fast == full
        assert {3, 4, 6, 7} <= set(full)


# ===================================================================
# 7. Accurate Resume on Docker Reconnect (Item 2)
# ===================================================================

class TestDockerTimestampAndAccurateResume:

    def test_extract_docker_timestamp_rfc3339_nanoseconds(self):
        """Extract RFC3339 nano timestamp and strip message cleanly."""
        raw = "2026-09-07T10:15:30.123456789Z Service started on port 8080"
        ts, msg = _extract_docker_timestamp(raw)
        assert ts == "2026-09-07T10:15:30.123456789Z"
        assert msg == "Service started on port 8080"

    def test_extract_docker_timestamp_offset_and_empty_msg(self):
        """Extract timestamp with timezone offset and handle empty message."""
        raw = "2026-09-07T10:15:30.500+02:00 "
        ts, msg = _extract_docker_timestamp(raw)
        assert ts == "2026-09-07T10:15:30.500+02:00"
        assert msg == ""

        # Timestamp only, no trailing space
        raw2 = "2026-09-07T10:15:30Z"
        ts2, msg2 = _extract_docker_timestamp(raw2)
        assert ts2 == "2026-09-07T10:15:30Z"
        assert msg2 == ""

    def test_extract_docker_timestamp_non_matching(self):
        """Lines without Docker timestamp prefix are returned intact with ts=None."""
        raw = "Ordinary log line without timestamp"
        ts, msg = _extract_docker_timestamp(raw)
        assert ts is None
        assert msg == "Ordinary log line without timestamp"

    def test_make_log_entry_custom_timestamp(self):
        """_make_log_entry should preserve provided timestamp."""
        ts = "2026-09-07T10:15:30.123456789Z"
        entry = _make_log_entry("nginx", "c123", "Worker process started", severity=6, timestamp=ts)
        assert entry["timestamp"] == _canonical_utc_timestamp(ts)
        assert entry["message"] == "Worker process started"
        assert entry["raw"] == "Worker process started"

    def test_make_log_entry_custom_raw(self):
        """_make_log_entry preserves custom raw string while storing parsed message."""
        raw_line = 'time="2026-10-03T15:56:31Z" level=info msg="Refreshed cache."'
        entry = _make_log_entry("paperless", "c123", "Refreshed cache.", severity=6, raw=raw_line)
        assert entry["message"] == "Refreshed cache."
        assert entry["raw"] == raw_line

    def test_parse_docker_message_content_logfmt(self):
        """_parse_docker_message_content extracts msg="..." and explicit level."""
        line = 'time="2026-10-03T15:56:31Z" level=info msg="Successfully refreshed custom fields cache with 0 fields."'
        msg, sev = _parse_docker_message_content(line, 6)
        assert msg == "Successfully refreshed custom fields cache with 0 fields."
        assert sev == 6

    def test_parse_docker_message_content_logfmt_edge_cases(self):
        """Logfmt keeps unknown words, empty msg falls back to the fields, and msg= inside a word is not logfmt."""
        assert _parse_docker_message_content('level=info msg="" port=8080', 6) == ("port=8080", 6)
        # Nothing left after msg: the line is kept whole, not stored empty
        assert _parse_docker_message_content("level=info msg=", 6)[0] == "level=info msg="
        assert _parse_docker_message_content('msg="unterminated quote x=1', 6) == ('"unterminated quote x=1', 6)
        assert _parse_docker_message_content("Started server msg=ok", 6) == ("ok Started server", 6)
        # A query string holding msg= is a plain line, not logfmt
        line = "GET /api?msg=hello 200"
        assert _parse_docker_message_content(line, 6)[0] == line

    def test_parse_docker_message_content_valkey(self):
        """_parse_docker_message_content extracts Valkey warning line."""
        line = "1:M 02 Oct 2026 11:47:57.745 # Warning: No config file specified, using the default config. In order to specify a config file use valkey-server /path/to/valkey.conf"
        msg, sev = _parse_docker_message_content(line, 6)
        assert msg == "Warning: No config file specified, using the default config. In order to specify a config file use valkey-server /path/to/valkey.conf"
        assert sev == 4

    def test_parse_docker_message_content_maintainerr(self):
        """_parse_docker_message_content extracts Maintainerr pipe line."""
        line = "[maintainerr] | 03/10/2026 16:00:33  [INFO] [RuleExecutorService] Execution of rules for 'Never Watched by Anyone' done."
        msg, sev = _parse_docker_message_content(line, 6)
        assert msg == "[RuleExecutorService] Execution of rules for 'Never Watched by Anyone' done."
        assert sev == 6

    @pytest.mark.parametrize(
        ("level_word", "expected_sev"),
        [("DEBUG", 7), ("INFO", 6), ("WARNING", 4), ("ERROR", 3), ("CRITICAL", 2)],
    )
    def test_parse_docker_message_content_bazarr_python_logging(self, level_word, expected_sev):
        """Bazarr/Python thread-id lines extract the body and explicit severity while keeping raw intact."""
        line = (
            f"2026-12-03 11:13:48,422 - root                             (150e17048b30) :  "
            f"{level_word} (upgrade:39) - BAZARR Finished searching for Subtitles to upgrade."
        )
        msg, sev = _parse_docker_message_content(line, 6)
        assert msg == "BAZARR Finished searching for Subtitles to upgrade."
        assert sev == expected_sev

    def test_parse_docker_message_content_python_dash_logging(self):
        """Standard dash-separated Python logging extracts the body and explicit severity."""
        line = "2026-12-03 11:13:48,422 - apscheduler.scheduler - ERROR - Job failed to start"
        msg, sev = _parse_docker_message_content(line, 6)
        assert msg == "Job failed to start"
        assert sev == 3
        # Non-level word in the same shape is not stripped
        other = "2026-12-03 11:13:48,422 - worker - SYNC - Finished"
        msg2, sev2 = _parse_docker_message_content(other, 6)
        assert msg2 == "- worker - SYNC - Finished"
        assert sev2 == 6

    @pytest.mark.parametrize(
        ("line", "expected"),
        [
            # Bracketed ISO / UTC / comma-millis / space-offset / slash dates
            ("[2026-12-02 13:15:54 UTC] Saved zone file for domain: example.lan", "Saved zone file for domain: example.lan"),
            ("[2026-12-02 13:15:54 UTC+01:00] Synced upstream", "Synced upstream"),
            ("[2026-12-02 13:15:54 +0000] [1] [INFO] Starting gunicorn", "[1] [INFO] Starting gunicorn"),
            ("[2026-09-12 08:47:00,011] [INFO] [celery.worker.strategy] Task received", "[INFO] [celery.worker.strategy] Task received"),
            ("[2026-09-12T05:03:48+01:00][info] No space after bracket", "[info] No space after bracket"),
            ("[03/10/2026 16:00:33] Cache warmed", "Cache warmed"),
            ("[Sep 12 06:35:02] Worker ready", "Worker ready"),
            # Unbracketed ISO / slash / named zone / DMY / BSD timestamps
            ("2026-09-12 06:35:02  INFO      All scopes processed", "INFO      All scopes processed"),
            ("2026-09-12T05:03:48+01:00 [MONITOR] WARN: Pending", "[MONITOR] WARN: Pending"),
            ("2026-09-11T19:40:00.041Z [info][Plex Scan]: Beginning to process", "[info][Plex Scan]: Beginning to process"),
            ("2026/09/12 07:43:00 [error] 2360609#2360609: open() failed", "[error] 2360609#2360609: open() failed"),
            ("2026-09-12 08:50:39.344 BST [27] LOG:  checkpoint starting: time", "[27] LOG:  checkpoint starting: time"),
            ("2026-12-02 13:15:54 IDT Starting", "Starting"),
            ("2026-12-02 13:15:54 CET+0100 Starting", "Starting"),
            ("2026-12-02 13:15:54 +0000 Starting worker", "Starting worker"),
            ("2026-12-02T13:15:54Z[INFO] Started", "[INFO] Started"),
            ("03/10/2026 16:00:33 [WARN] Retry scheduled", "[WARN] Retry scheduled"),
            ("03/10/2026  16:00:33 Cache warmed", "Cache warmed"),
            ("Sep 12 06:35:02 Worker started", "Worker started"),
            ("Sep  2 06:35:02 Worker started", "Worker started"),
            # ANSI-wrapped leading timestamp
            ("\x1b[90m[2026-12-02 13:15:54 UTC]\x1b[0m Saved zone file", "Saved zone file"),
            ("\x1b[32m2026-09-11T19:40:00.041Z\x1b[0m [\x1b[32minfo\x1b[39m] Started", "[info] Started"),
            # Words that look like 4-letter zone shapes (POST, HOST) and 4-digit signed codes stay intact
            ("2026-12-02 13:15:54 POST /api/v1/login 200", "POST /api/v1/login 200"),
            ("2026-12-02 13:15:54 HOST unreachable", "HOST unreachable"),
            ("2026-12-02 13:15:54 UTC_EVENT triggered", "UTC_EVENT triggered"),
            ("2026-12-02 13:15:54 -12345 error code", "-12345 error code"),
            ("2026-12-02 13:15:54 -1004 connection reset", "-1004 connection reset"),
            ("2026-12-02 13:15:54 -9999 error", "-9999 error"),
            ("2026-12-02 13:15:54 +8080 listening", "+8080 listening"),
        ],
    )
    def test_parse_docker_message_content_strips_leading_timestamp(self, line, expected):
        """Leading container timestamps are stripped from the stored message while keeping level words."""
        msg, sev = _parse_docker_message_content(line, 6)
        assert msg == expected
        assert sev == 6

    @pytest.mark.parametrize(
        "line",
        [
            # Timestamp alone (nothing left if stripped)
            "[2026-12-02 13:15:54 UTC]",
            "2026-12-02 13:15:54   ",
            # Timestamp attached to a filename or token without whitespace or '['
            "2026-12-02T13:15:54Z.tar.gz created",
            "[2026-12-02 13:15:54 UTC].ext created",
            # Indented continuation line (must keep leading whitespace for multiline assembly)
            "  2026-12-02 13:15:54 indented detail",
            # Plain messages without a leading timestamp
            "ERROR: Backup of VM 105 failed",
            "Saved zone file for domain: example.lan",
        ],
    )
    def test_parse_docker_message_content_keeps_non_prefix_lines(self, line):
        """Timestamp-only lines, attached tokens, indented lines and plain messages are left untouched."""
        msg, sev = _parse_docker_message_content(line, 6)
        assert msg == line
        assert sev == 6

    def test_process_line_strips_container_timestamp_from_message_and_keeps_raw(self):
        """A container's own timestamp is stripped from message while raw keeps the full container line."""
        from app.collectors.docker_collector import ContainerLogStream

        stream = ContainerLogStream(
            client=None,
            container_id="c123",
            container_name="dns-server",
            assembler=KeyedMultilineAssembler(),
            cancel_event=asyncio.Event(),
        )
        entry = stream._process_line(
            "2026-12-02T13:15:54.123456789Z [2026-12-02 13:15:54 UTC] Saved zone file for domain: example.lan"
        )
        assert entry is not None
        assert entry["timestamp"] == "2026-12-02T13:15:54.123456+00:00"
        assert entry["message"] == "Saved zone file for domain: example.lan"
        assert entry["raw"] == "[2026-12-02 13:15:54 UTC] Saved zone file for domain: example.lan"
        assert entry["severity"] == 6

        err_entry = stream._process_line(
            "2026-12-02T13:15:55.000000000Z 2026-12-02 13:15:55  ERROR  Sync failed"
        )
        assert err_entry is not None
        assert err_entry["message"] == "ERROR  Sync failed"
        assert err_entry["raw"] == "2026-12-02 13:15:55  ERROR  Sync failed"
        assert err_entry["severity"] == 3

    @pytest.mark.asyncio
    async def test_emit_multiline_merges_untimestamped_continuation_but_not_new_timestamped_lines(self):
        """Un-timestamped traceback lines attach to a timestamp-stripped parent, while new timestamped lines stay separate."""
        from app.collectors.docker_collector import ContainerLogStream

        entries = []
        assembler = KeyedMultilineAssembler(flush_timeout=10.0)
        stream = ContainerLogStream(
            client=None,
            container_id="c123",
            container_name="worker",
            assembler=assembler,
            cancel_event=asyncio.Event(),
        )
        with patch("app.core.pipeline.get_queue") as mock_get_q:
            class DummyQ:
                def put_nowait(self, item):
                    entries.append(item)

            mock_get_q.return_value = DummyQ()
            try:
                # 1. Timestamped parent followed by un-timestamped Python traceback -> merged into one entry
                await stream._emit("2026-12-02T13:15:54.100000000Z [2026-12-02 13:15:54 UTC] Request failed")
                await stream._emit("2026-12-02T13:15:54.101000000Z Traceback (most recent call last):")
                await stream._emit('2026-12-02T13:15:54.102000000Z   File "/app/main.py", line 10')
                await stream._emit("2026-12-02T13:15:54.103000000Z ValueError: bad input")

                # 2. Independent timestamped lines whose stripped bodies look like continuations must NOT merge
                await stream._emit("2026-12-02T13:15:54.110000000Z [2026-12-02 13:15:54 UTC] worker: shutting down")
                await stream._emit("2026-12-02T13:15:54.120000000Z [2026-12-02 13:15:54 UTC] TimeoutError: upstream timed out")
                await stream._emit("2026-12-02T13:15:54.130000000Z [2026-12-02 13:15:54 UTC] at 13:15 reload finished")
                await assembler.flush_all()
            finally:
                await assembler.flush_all()

        assert len(entries) == 4
        assert entries[0]["message"] == (
            "Request failed\n"
            "Traceback (most recent call last):\n"
            '  File "/app/main.py", line 10\n'
            "ValueError: bad input"
        )
        assert entries[0]["raw"].startswith("[2026-12-02 13:15:54 UTC] Request failed\nTraceback")
        assert entries[1]["message"] == "worker: shutting down"
        assert entries[1]["raw"] == "[2026-12-02 13:15:54 UTC] worker: shutting down"
        assert entries[2]["message"] == "TimeoutError: upstream timed out"
        assert entries[2]["raw"] == "[2026-12-02 13:15:54 UTC] TimeoutError: upstream timed out"
        assert entries[3]["message"] == "at 13:15 reload finished"
        assert entries[3]["raw"] == "[2026-12-02 13:15:54 UTC] at 13:15 reload finished"

    @pytest.mark.asyncio
    async def test_initial_attach_uses_tail_0_and_timestamps_true(self):
        """Initial attach queries /logs with timestamps=true and tail=0, without since."""
        assembler = KeyedMultilineAssembler()
        cancel_event = asyncio.Event()
        captured_params = []

        class MockResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                cancel_event.set()
                if False:
                    yield b""
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                captured_params.append(kwargs.get("params", {}))
                return MockResp()

        client = MockClient()
        await _tail_container_logs(
            client,
            "cid_init",
            "app_init",
            assembler,
            cancel_event,
        )

        assert len(captured_params) >= 1
        params = captured_params[0]
        assert params.get("timestamps") == "true"
        assert params.get("tail") == "0"
        assert "since" not in params

    @pytest.mark.asyncio
    async def test_reconnect_resumes_with_since_last_seen_timestamp(self, monkeypatch):
        """When reconnecting after disconnect, queries with since=<last_seen> instead of tail=0."""
        monkeypatch.setattr("app.collectors.docker_collector._CONTAINER_INITIAL_BACKOFF", 0.01)
        assembler = KeyedMultilineAssembler()
        entries = []
        captured_params = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()
        call_count = 0

        ts1 = "2026-09-07T10:15:30.100000000Z"
        msg1 = f"{ts1} First line before drop\n".encode("utf-8")
        frame1 = bytes([1, 0, 0, 0]) + len(msg1).to_bytes(4, "big") + msg1

        ts2 = "2026-09-07T10:15:32.200000000Z"
        msg2 = f"{ts2} Second line after resume\n".encode("utf-8")
        frame2 = bytes([1, 0, 0, 0]) + len(msg2).to_bytes(4, "big") + msg2

        class MockResp1:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield frame1
                # Transient network reset
                raise httpx.RemoteProtocolError("Connection reset")
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockResp2:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield frame2
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                nonlocal call_count
                call_count += 1
                captured_params.append(kwargs.get("params", {}).copy())
                if call_count == 1:
                    return MockResp1()
                return MockResp2()

        last_seen_map = {}
        client = MockClient()
        await _tail_container_logs(
            client,
            "cid_resume",
            "app_resume",
            assembler,
            cancel_event,
            container_last_seen=last_seen_map,
        )

        assert call_count == 2
        # First call: initial attach with tail=0
        assert captured_params[0]["tail"] == "0"
        assert "since" not in captured_params[0]

        # Second call: reconnected with since as Unix epoch seconds and NO tail=0
        dt1 = datetime.datetime.fromisoformat(ts1.replace("Z", "+00:00"))
        assert captured_params[1]["since"] == str(int(dt1.timestamp()))
        assert "tail" not in captured_params[1]
        assert captured_params[1]["timestamps"] == "true"

        # Both entries parsed, messages stripped cleanly
        assert len(entries) == 2
        assert entries[0]["message"] == "First line before drop"
        assert entries[0]["timestamp"] == _canonical_utc_timestamp(ts1)
        assert entries[1]["message"] == "Second line after resume"
        assert entries[1]["timestamp"] == _canonical_utc_timestamp(ts2)

        # Memory tracker updated
        assert last_seen_map["cid_resume"] == ts2

    @pytest.mark.asyncio
    async def test_reconnect_since_http_400_resets_and_falls_back_to_tail_0(self, monkeypatch):
        """If Docker daemon rejects since parameter with 400, falls back to tail=0 and clears timestamp."""
        monkeypatch.setattr("app.collectors.docker_collector._CONTAINER_INITIAL_BACKOFF", 0.01)
        assembler = KeyedMultilineAssembler()
        cancel_event = asyncio.Event()
        captured_params = []
        call_count = 0

        ts1 = "2026-09-07T10:15:32.200000000Z"
        msg1 = f"{ts1} Line after fallback\n".encode("utf-8")
        frame1 = bytes([1, 0, 0, 0]) + len(msg1).to_bytes(4, "big") + msg1

        class MockResp400:
            status_code = 400
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockResp200:
            status_code = 200
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield frame1
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                nonlocal call_count
                call_count += 1
                captured_params.append(kwargs.get("params", {}))
                if call_count == 1:
                    return MockResp400()
                return MockResp200()

        last_seen_map = {"cid_400": "2026-09-07T10:15:30.100000000Z"}
        client = MockClient()
        await _tail_container_logs(
            client,
            "cid_400",
            "app_400",
            assembler,
            cancel_event,
            container_last_seen=last_seen_map,
        )

        assert call_count == 2
        # First call: attempted since
        assert "since" in captured_params[0]
        # Second call: fell back to tail=0
        assert captured_params[1]["tail"] == "0"
        assert "since" not in captured_params[1]
        assert "cid_400" not in last_seen_map or last_seen_map["cid_400"] == ts1

    @pytest.mark.asyncio
    async def test_multiline_continuation_with_docker_timestamps(self):
        """Multi-line exceptions with Docker timestamps on each line assemble correctly."""
        assembler = KeyedMultilineAssembler()
        queued_entries = []

        with patch("app.core.pipeline.get_queue") as mock_get_q:
            class DummyQ:
                def put_nowait(self, item):
                    queued_entries.append(item)
            mock_get_q.return_value = DummyQ()

            ts1 = "2026-09-07T10:15:30.100000000Z"
            ts2 = "2026-09-07T10:15:30.101000000Z"
            line1 = f"{ts1} Exception: connection failure\n".encode("utf-8")
            line2 = f"{ts2}     at com.example.Db.connect(Db.java:10)\n".encode("utf-8")
            frame = bytes([2, 0, 0, 0]) + len(line1 + line2).to_bytes(4, "big") + line1 + line2

            cancel_event = asyncio.Event()

            class MockResp:
                def raise_for_status(self):
                    pass
                async def aiter_bytes(self):
                    yield frame
                    cancel_event.set()
                async def __aenter__(self):
                    return self
                async def __aexit__(self, *args):
                    pass

            class MockClient:
                async def get(self, url, **kwargs):
                    class InspectResp:
                        status_code = 200
                        def json(self):
                            return {"Config": {"Tty": False}}
                    return InspectResp()
                def stream(self, method, url, **kwargs):
                    return MockResp()

            await _tail_container_logs(
                MockClient(),
                "cid_trace",
                "app_trace",
                assembler,
                cancel_event,
            )

            # Flush the assembler
            await wait_until(lambda: len(queued_entries) == 1)
            assert len(queued_entries) == 1
            entry = queued_entries[0]
            assert "Exception: connection failure" in entry["message"]
            assert "    at com.example.Db.connect(Db.java:10)" in entry["message"]
            # Timestamp prefix should NOT be present in the message
            assert ts1 not in entry["message"]
            assert ts2 not in entry["message"]


class TestDockerNewContainerFirstLines:
    """A container started while LogShed runs is read from its start; ones already running open at the end."""

    CID = "c" * 64

    @staticmethod
    def _event(action: str, time_nano: int, with_nano: bool = True) -> str:
        event = {
            "Type": "container",
            "Action": action,
            "Actor": {"ID": TestDockerNewContainerFirstLines.CID, "Attributes": {"name": "web"}},
            "time": time_nano // 1_000_000_000,
        }
        if with_nano:
            event["timeNano"] = time_nano
        return json.dumps(event)

    async def _run_events(self, monkeypatch, event_lines, expected_log_requests):
        """
        Feed events through _watch_events and return the params of each /logs request.
        An item may be (line, n): the next event is held back until n /logs requests were opened.
        """
        monkeypatch.setenv("DOCKER_HEARTBEAT_INTERVAL", "0")
        tailer = DockerTailer(KeyedMultilineAssembler(), discovery_interval=0)
        captured = []
        all_opened = asyncio.Event()

        class MockEventsResp:
            def raise_for_status(self):
                pass
            async def aiter_lines(self):
                for item in event_lines:
                    line, wait_for = item if isinstance(item, tuple) else (item, 0)
                    yield line
                    while len(captured) < wait_for:
                        await asyncio.sleep(0)
                await all_opened.wait()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockLogsResp:
            status_code = 200
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                await asyncio.Event().wait()
                yield b""
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                if url == "/events":
                    return MockEventsResp()
                captured.append(kwargs.get("params", {}))
                if len(captured) >= expected_log_requests:
                    all_opened.set()
                return MockLogsResp()

        try:
            # The events stream ends once every expected tailer opened, which the supervisor treats as a reconnect
            with pytest.raises(httpx.RemoteProtocolError, match="Docker events stream ended"):
                await asyncio.wait_for(tailer._watch_events(MockClient()), timeout=5.0)
        finally:
            await tailer._cleanup_tailers()
        return tailer, captured

    def test_event_since_prefers_nanosecond_precision(self):
        """timeNano becomes seconds.nanoseconds with zero padding; time is the integer fallback."""
        assert _event_since({"time": 1790000000, "timeNano": 1790000000123456789}) == "1790000000.123456789"
        assert _event_since({"timeNano": 1790000000000000042}) == "1790000000.000000042"
        assert _event_since({"time": 1790000000}) == "1790000000"
        assert _event_since({}) is None
        assert _event_since({"time": 0, "timeNano": 0}) is None

    @pytest.mark.asyncio
    async def test_start_event_reads_logs_since_event_time_without_tail(self, monkeypatch):
        """A tailer started from a start event asks for logs since the event time, with no tail."""
        start_ns = 1790000000123456789
        tailer, captured = await self._run_events(monkeypatch, [self._event("start", start_ns)], 1)

        assert len(captured) == 1
        assert captured[0]["since"] == "1790000000.123456789"
        assert "tail" not in captured[0]
        assert captured[0]["timestamps"] == "true"
        assert captured[0]["follow"] == "true"

    @pytest.mark.asyncio
    async def test_start_event_without_time_nano_uses_integer_time(self, monkeypatch):
        """Older daemons that send only 'time' still give a since value."""
        start_ns = 1790000005000000000
        tailer, captured = await self._run_events(
            monkeypatch, [self._event("start", start_ns, with_nano=False)], 1
        )

        assert captured[0]["since"] == "1790000005"
        assert "tail" not in captured[0]

    @pytest.mark.asyncio
    async def test_restart_event_alone_reads_logs_since_event_time(self, monkeypatch):
        """A restart event with no earlier start event uses its own time, never tail=all."""
        restart_ns = 1790000010500000000
        tailer, captured = await self._run_events(monkeypatch, [self._event("restart", restart_ns)], 1)

        assert captured[0]["since"] == "1790000010.500000000"
        assert "tail" not in captured[0]

    @pytest.mark.asyncio
    async def test_restart_keeps_start_event_time_of_the_same_restart(self, monkeypatch):
        """Docker sends start just before restart; the new tailer keeps the earlier time so no line is skipped."""
        start_ns = 1790000020000000000
        restart_ns = 1790000020004000000
        tailer, captured = await self._run_events(
            monkeypatch,
            [(self._event("start", start_ns), 1), (self._event("restart", restart_ns), 2)],
            2,
        )

        assert [p["since"] for p in captured] == ["1790000020.000000000", "1790000020.000000000"]
        assert all("tail" not in p for p in captured)

    @pytest.mark.asyncio
    async def test_restart_right_after_start_keeps_start_event_time(self, monkeypatch):
        """If restart arrives before the start tailer opened its stream, the only request uses the start time."""
        tailer, captured = await self._run_events(
            monkeypatch,
            [self._event("start", 1790000025000000000), self._event("restart", 1790000025004000000)],
            1,
        )

        assert [p["since"] for p in captured] == ["1790000025.000000000"]
        assert "tail" not in captured[0]

    @pytest.mark.asyncio
    async def test_die_clears_remembered_start_time(self, monkeypatch):
        """After a die event a later restart event is not tied to the previous run's start time."""
        tailer, captured = await self._run_events(
            monkeypatch,
            [
                (self._event("start", 1790000030000000000), 1),
                (self._event("die", 1790000031000000000), 1),
                (self._event("restart", 1790000040000000000), 2),
            ],
            2,
        )

        assert [p["since"] for p in captured] == ["1790000030.000000000", "1790000040.000000000"]
        assert tailer._container_started_since == {self.CID: "1790000040.000000000"}

    @pytest.mark.asyncio
    async def test_initial_enumeration_still_uses_tail_0(self):
        """Containers already running when LogShed starts open at the end of the log, with no since."""
        tailer = DockerTailer(KeyedMultilineAssembler(), discovery_interval=0)
        captured = []
        opened = asyncio.Event()

        class MockLogsResp:
            status_code = 200
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                await asyncio.Event().wait()
                yield b""
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class Resp:
                    status_code = 200
                    def raise_for_status(self):
                        pass
                    def json(self):
                        if url == "/containers/json":
                            return [{"Id": "r" * 64, "Names": ["/running"], "Labels": {}}]
                        return {"Config": {"Tty": False}}
                return Resp()
            def stream(self, method, url, **kwargs):
                captured.append(kwargs.get("params", {}))
                opened.set()
                return MockLogsResp()

        try:
            await tailer._attach_running_containers(MockClient())
            await asyncio.wait_for(opened.wait(), timeout=5.0)
        finally:
            await tailer._cleanup_tailers()

        assert len(captured) == 1
        assert captured[0]["tail"] == "0"
        assert "since" not in captured[0]

    @pytest.mark.asyncio
    async def test_initial_since_is_kept_on_reconnect_until_a_line_is_seen(self, monkeypatch):
        """If the stream drops before any line, the retry still asks since the start time, not tail=0."""
        monkeypatch.setattr("app.collectors.docker_collector._CONTAINER_INITIAL_BACKOFF", 0.01)
        cancel_event = asyncio.Event()
        captured_params = []

        class MockResp:
            status_code = 200
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                if len(captured_params) >= 2:
                    cancel_event.set()
                if False:
                    yield b""
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                captured_params.append(kwargs.get("params", {}))
                return MockResp()

        await _tail_container_logs(
            MockClient(), "cid_early", "app_early", KeyedMultilineAssembler(), cancel_event,
            heartbeat_interval=0, initial_since="1790000050.250000000",
        )

        assert len(captured_params) >= 2
        for params in captured_params:
            assert params["since"] == "1790000050.250000000"
            assert "tail" not in params

    @pytest.mark.asyncio
    async def test_first_line_is_delivered_once_and_last_seen_wins_on_reconnect(self, monkeypatch):
        """The line written before the stream opened is queued once; a reconnect resumes from it, not initial_since."""
        monkeypatch.setattr("app.collectors.docker_collector._CONTAINER_INITIAL_BACKOFF", 0.01)
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()
        captured_params = []

        ts1 = "2026-09-07T10:15:30.100000000Z"
        msg1 = f"{ts1} hello from proxy test 1\n".encode("utf-8")
        frame1 = bytes([1, 0, 0, 0]) + len(msg1).to_bytes(4, "big") + msg1

        ts2 = "2026-09-07T10:15:32.200000000Z"
        msg2 = f"{ts2} hello from proxy test 2\n".encode("utf-8")
        frame2 = bytes([1, 0, 0, 0]) + len(msg2).to_bytes(4, "big") + msg2

        class MockResp1:
            status_code = 200
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield frame1
                raise httpx.RemoteProtocolError("Connection dropped")
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockResp2:
            status_code = 200
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                # Inclusive 'since' makes the daemon replay line 1 on the reconnect
                yield frame1
                yield frame2
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                captured_params.append(kwargs.get("params", {}))
                return MockResp1() if len(captured_params) == 1 else MockResp2()

        last_seen = {}
        last_msgs = {}
        await _tail_container_logs(
            MockClient(), "cid_once", "app_once", assembler, cancel_event,
            container_last_seen=last_seen, container_last_messages=last_msgs,
            heartbeat_interval=0, initial_since="1757240129.900000000",
        )

        assert captured_params[0]["since"] == "1757240129.900000000"
        assert "tail" not in captured_params[0]
        # Reconnect resumes from the last seen line (Unix seconds), not from initial_since
        assert captured_params[1]["since"] == str(int(datetime.datetime.fromisoformat("2026-09-07T10:15:30+00:00").timestamp()))
        assert [e["message"] for e in entries] == ["hello from proxy test 1", "hello from proxy test 2"]



# ===================================================================
# 8. Remote TCP Keepalive & Read Timeout / Liveness (Item 5)
# ===================================================================

class TestDockerTcpKeepaliveAndLiveness:

    def test_build_client_tcp_keepalive_socket_options(self):
        """_build_client configures SO_KEEPALIVE on remote TCP hosts without UDS."""
        client = _build_client("http://docker-proxy:2375/v1.43", uds_path=None)
        assert client._transport is not None
        socket_opts = getattr(client._transport._pool, "_socket_options", None)
        assert socket_opts is not None
        # Check that SOL_SOCKET SO_KEEPALIVE is present in socket_opts
        has_keepalive = any(
            opt[0] == socket.SOL_SOCKET and opt[1] == socket.SO_KEEPALIVE and opt[2] == 1
            for opt in socket_opts
        )
        assert has_keepalive is True

    def test_build_client_uds_does_not_set_tcp_options(self):
        """_build_client for Unix domain socket does not set TCP keepalives."""
        client = _build_client("http://localhost/v1.43", uds_path="/var/run/docker.sock")
        socket_opts = getattr(client._transport._pool, "_socket_options", None)
        assert socket_opts is None

    def test_build_client_read_timeout_and_env(self, monkeypatch):
        """_build_client respects explicit read_timeout and DOCKER_READ_TIMEOUT env var."""
        # Explicit read_timeout
        client1 = _build_client("http://proxy:2375/v1.43", uds_path=None, read_timeout=12.5)
        assert client1.timeout.read == 12.5

        # From env var
        monkeypatch.setenv("DOCKER_READ_TIMEOUT", "45.0")
        client2 = _build_client("http://proxy:2375/v1.43", uds_path=None)
        assert client2.timeout.read == 45.0

    @pytest.mark.asyncio
    async def test_heartbeat_detects_half_open_connection_and_reconnects(self, monkeypatch, caplog):
        """When no bytes arrive and Docker ping fails, heartbeat raises ReadTimeout and reconnects."""
        caplog.set_level(logging.WARNING)
        monkeypatch.setattr("app.collectors.docker_collector._CONTAINER_INITIAL_BACKOFF", 0.01)
        assembler = KeyedMultilineAssembler()
        cancel_event = asyncio.Event()
        attempts = 0

        class MockHungResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                # Hangs indefinitely simulating half-open TCP socket
                await asyncio.sleep(10)
                if False:
                    yield b""
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockNormalResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                msg = b"Recovered after dead connection\n"
                frame = bytes([1, 0, 0, 0]) + len(msg).to_bytes(4, "big") + msg
                yield frame
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                if url == "/_ping":
                    # Simulate proxy unreachable
                    raise httpx.ConnectError("Connection to docker-socket-proxy timed out")
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    return MockHungResp()
                return MockNormalResp()

        # Run with short heartbeat interval of 0.05s
        await _tail_container_logs(
            MockClient(),
            "cid_dead",
            "app_dead",
            assembler,
            cancel_event,
            heartbeat_interval=0.05,
        )

        assert attempts == 2
        assert "Docker keepalive heartbeat failed" in caplog.text

    @pytest.mark.asyncio
    async def test_heartbeat_idle_container_with_healthy_ping_remains_connected(self):
        """When container is quiet but ping succeeds, heartbeat does not disconnect."""
        assembler = KeyedMultilineAssembler()
        cancel_event = asyncio.Event()
        ping_count = 0

        class MockQuietResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                # Idle for 0.12s, then yields 1 log and completes
                await asyncio.sleep(0.12)
                msg = b"Log after silence\n"
                frame = bytes([1, 0, 0, 0]) + len(msg).to_bytes(4, "big") + msg
                yield frame
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                nonlocal ping_count
                if url == "/_ping":
                    ping_count += 1
                    class PingResp:
                        status_code = 200
                    return PingResp()
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                return MockQuietResp()

        # Heartbeat every 0.04s, so ~2 pings occur during 0.12s silence
        await _tail_container_logs(
            MockClient(),
            "cid_quiet",
            "app_quiet",
            assembler,
            cancel_event,
            heartbeat_interval=0.04,
        )

        assert ping_count >= 1
        assert cancel_event.is_set()


# ===================================================================
# 9. Multiplexed Stream Frame Resync (Item 13)
# ===================================================================

class TestDockerDemuxFrameResync:

    def test_demux_stream_valid_frames(self):
        """Parse sequential stdout and stderr frames cleanly."""
        msg1 = b"stdout message"
        frame1 = bytes([1, 0, 0, 0]) + len(msg1).to_bytes(4, "big") + msg1
        msg2 = b"stderr error details"
        frame2 = bytes([2, 0, 0, 0]) + len(msg2).to_bytes(4, "big") + msg2

        frames, remaining = _demux_stream(frame1 + frame2)
        assert len(frames) == 2
        assert frames[0] == (1, msg1)
        assert frames[1] == (2, msg2)
        assert remaining == b""

    def test_demux_stream_corrupted_stream_type_resyncs(self, caplog):
        """Corrupted stream type byte is skipped with warning, recovering valid frame."""
        caplog.set_level(logging.WARNING)
        valid_msg = b"recovered frame"
        valid_frame = bytes([1, 0, 0, 0]) + len(valid_msg).to_bytes(4, "big") + valid_msg

        corrupted_buffer = b"\x99\xff\xee" + valid_frame
        frames, remaining = _demux_stream(corrupted_buffer)

        assert len(frames) == 1
        assert frames[0] == (1, valid_msg)
        assert remaining == b""
        assert "skipped 3 bytes that were not a frame header (first byte 153)" in caplog.text

    def test_demux_stream_corrupted_padding_resyncs(self, caplog):
        """Invalid padding bytes (non-zero) are skipped to resync."""
        caplog.set_level(logging.WARNING)
        valid_msg = b"clean frame"
        valid_frame = bytes([2, 0, 0, 0]) + len(valid_msg).to_bytes(4, "big") + valid_msg

        # stream_type is 1, but padding is 0x05, 0x00, 0x00
        bad_header = b"\x01\x05\x00\x00\x00\x00\x00\x04test"
        corrupted_buffer = bad_header + valid_frame

        frames, remaining = _demux_stream(corrupted_buffer)
        assert len(frames) == 1
        assert frames[0] == (2, valid_msg)
        assert remaining == b""

    def test_demux_stream_invalid_huge_payload_resyncs(self, caplog):
        """Payload claims > 16MB; discarded to avoid OOM and resyncs to next frame."""
        caplog.set_level(logging.WARNING)
        valid_msg = b"normal frame"
        valid_frame = bytes([1, 0, 0, 0]) + len(valid_msg).to_bytes(4, "big") + valid_msg

        # Frame claiming 50 MB
        huge_header = bytes([1, 0, 0, 0]) + (50 * 1024 * 1024).to_bytes(4, "big")
        corrupted_buffer = huge_header + valid_frame

        frames, remaining = _demux_stream(corrupted_buffer)
        assert len(frames) == 1
        assert frames[0] == (1, valid_msg)
        assert remaining == b""
        assert "skipped 8 bytes that were not a frame header" in caplog.text

    def test_demux_stream_unframed_text_logs_one_warning(self, caplog):
        """64 KB of text read as a framed stream is skipped in one step, with one warning."""
        caplog.set_level(logging.WARNING, logger="app.collectors.docker_collector")
        text = (b"plain text from a TTY container, no frame headers here\n" * 1300)[:65536]

        start = time.perf_counter()
        frames, remaining = _demux_stream(text)
        elapsed = time.perf_counter() - start

        assert frames == []
        assert remaining == text[-3:]
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "skipped 65533 bytes" in warnings[0].getMessage()
        # The byte-by-byte scan took seconds here; a linear scan takes well under a millisecond
        assert elapsed < 0.5

    def test_demux_stream_resyncs_past_a_false_header_start(self, caplog):
        """Bytes that look like the start of a header but announce a corrupt size are skipped too."""
        caplog.set_level(logging.WARNING)
        valid_msg = b"after the noise"
        valid_frame = bytes([2, 0, 0, 0]) + len(valid_msg).to_bytes(4, "big") + valid_msg
        noise = b"xx" + bytes([1, 0, 0, 0]) + (99 * 1024 * 1024).to_bytes(4, "big") + b"yy"

        frames, remaining = _demux_stream(noise + valid_frame)
        assert frames == [(2, valid_msg)]
        assert remaining == b""
        assert caplog.text.count("skipped") == 1

    def test_demux_stream_keeps_a_header_split_across_chunks(self):
        """A resync that reaches the end of the chunk keeps the bytes that may begin the next header."""
        msg = b"split header"
        frame = bytes([1, 0, 0, 0]) + len(msg).to_bytes(4, "big") + msg
        frames1, rem1 = _demux_stream(b"garbage bytes" + frame[:2])
        assert frames1 == []
        frames2, rem2 = _demux_stream(rem1 + frame[2:])
        assert frames2 == [(1, msg)]
        assert rem2 == b""

    def test_demux_stream_partial_frame_buffering(self):
        """Partial frame header or payload is buffered until complete."""
        msg = b"buffered payload message"
        full_frame = bytes([1, 0, 0, 0]) + len(msg).to_bytes(4, "big") + msg

        # Feed first 4 bytes (partial header)
        frames1, rem1 = _demux_stream(full_frame[:4])
        assert len(frames1) == 0
        assert rem1 == full_frame[:4]

        # Feed remaining bytes
        frames2, rem2 = _demux_stream(rem1 + full_frame[4:])
        assert len(frames2) == 1
        assert frames2[0] == (1, msg)
        assert rem2 == b""

    @pytest.mark.asyncio
    async def test_corrupted_frame_does_not_mutate_is_tty(self):
        """Corrupt frame header in _tail_container_logs does not permanently mutate is_tty to True."""
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()

        # Corrupted byte followed by valid frame 1, then another valid frame 2
        msg1 = b"Frame 1 after corruption\n"
        frame1 = bytes([1, 0, 0, 0]) + len(msg1).to_bytes(4, "big") + msg1
        msg2 = b"Frame 2 multiplexed intact\n"
        frame2 = bytes([2, 0, 0, 0]) + len(msg2).to_bytes(4, "big") + msg2

        payload = b"\xde\xad\xbe\xef" + frame1 + frame2

        class MockResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield payload
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockResp()

        await _tail_container_logs(
            MockClient(),
            "cid_resync",
            "app_resync",
            assembler,
            cancel_event,
        )

        # Both frames should be successfully extracted despite corruption at byte 0
        assert len(entries) == 2
        assert entries[0]["message"] == "Frame 1 after corruption"
        assert entries[1]["message"] == "Frame 2 multiplexed intact"

    def test_demux_stream_multiple_corruptions_between_valid_frames(self):
        """Corrupted bytes between two valid frames are cleanly skipped."""
        msg1 = b"First valid"
        frame1 = bytes([1, 0, 0, 0]) + len(msg1).to_bytes(4, "big") + msg1
        msg2 = b"Second valid"
        frame2 = bytes([2, 0, 0, 0]) + len(msg2).to_bytes(4, "big") + msg2

        garbage = b"\x00\x03\x99\xff\xee\x12\x34\x56\x78\x9a"
        frames, remaining = _demux_stream(frame1 + garbage + frame2)

        assert len(frames) == 2
        assert frames[0] == (1, msg1)
        assert frames[1] == (2, msg2)
        assert remaining == b""

    def test_extract_docker_timestamp_subsecond_variations(self):
        """Handle 0, 3, 6, and 9 subsecond decimal variations."""
        for ts_in in [
            "2026-09-07T10:15:30Z",
            "2026-09-07T10:15:30.123Z",
            "2026-09-07T10:15:30.123456Z",
            "2026-09-07T10:15:30.123456789Z",
        ]:
            line = f"{ts_in} test payload"
            ts, msg = _extract_docker_timestamp(line)
            assert ts == ts_in
            assert msg == "test payload"

    @pytest.mark.asyncio
    async def test_tty_mode_with_timestamps_and_reconnect(self, monkeypatch):
        """TTY container mode extracts timestamps and accurately resumes with since."""
        monkeypatch.setattr("app.collectors.docker_collector._CONTAINER_INITIAL_BACKOFF", 0.01)
        assembler = KeyedMultilineAssembler()
        entries = []
        captured_params = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()
        attempts = 0

        ts1 = "2026-09-07T10:15:30.100Z"
        raw1 = f"{ts1} TTY First line\r\n".encode("utf-8")
        ts2 = "2026-09-07T10:15:32.200Z"
        raw2 = f"{ts2} TTY Second line\r\n".encode("utf-8")

        class MockTtyResp1:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield raw1
                raise httpx.RemoteProtocolError("TTY drop")
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockTtyResp2:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield raw2
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockTtyClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": True}}
                return InspectResp()

            def stream(self, method, url, **kwargs):
                nonlocal attempts
                attempts += 1
                captured_params.append(kwargs.get("params", {}).copy())
                if attempts == 1:
                    return MockTtyResp1()
                return MockTtyResp2()

        last_seen = {}
        await _tail_container_logs(
            MockTtyClient(),
            "cid_tty",
            "app_tty",
            assembler,
            cancel_event,
            container_last_seen=last_seen,
        )

        assert attempts == 2
        dt1 = datetime.datetime.fromisoformat(ts1.replace("Z", "+00:00"))
        assert captured_params[1]["since"] == str(int(dt1.timestamp()))
        assert "tail" not in captured_params[1]

        assert len(entries) == 2
        assert entries[0]["message"] == "TTY First line"
        assert entries[0]["timestamp"] == _canonical_utc_timestamp(ts1)
        assert entries[1]["message"] == "TTY Second line"
        assert entries[1]["timestamp"] == _canonical_utc_timestamp(ts2)

    @pytest.mark.asyncio
    async def test_heartbeat_disabled_when_zero_or_negative(self):
        """Setting heartbeat_interval <= 0 disables background heartbeat monitor without error."""
        assembler = KeyedMultilineAssembler()
        cancel_event = asyncio.Event()
        ping_called = False

        class MockResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                await asyncio.sleep(0.05)
                yield b"Plain message\n"
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                nonlocal ping_called
                if url == "/_ping":
                    ping_called = True
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": True}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockResp()

        await _tail_container_logs(
            MockClient(),
            "cid_nohb",
            "app_nohb",
            assembler,
            cancel_event,
            heartbeat_interval=0,
        )

        assert ping_called is False
        assert cancel_event.is_set()

    @pytest.mark.asyncio
    async def test_watch_events_heartbeat_failure_raises_read_timeout(self, monkeypatch):
        """_watch_events detects silent events stream stall via ping failure and raises ReadTimeout."""
        monkeypatch.setenv("DOCKER_HEARTBEAT_INTERVAL", "0.04")
        assembler = KeyedMultilineAssembler()
        tailer = DockerTailer(assembler)

        class MockHungEventsResp:
            def raise_for_status(self):
                pass
            async def aiter_lines(self):
                await asyncio.sleep(10)
                if False:
                    yield ""
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                if url == "/_ping":
                    raise httpx.ConnectError("Docker socket proxy hung")
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockHungEventsResp()

        with pytest.raises(httpx.ReadTimeout, match="Docker events keepalive heartbeat failed"):
            await tailer._watch_events(MockClient())

    @pytest.mark.asyncio
    async def test_supervisor_stop_gracefully_terminates_idle_events_stream(self):
        """When Docker tailer is stopped while waiting on quiet events, it terminates without hanging."""
        assembler = KeyedMultilineAssembler()
        tailer = DockerTailer(assembler)
        reading = asyncio.Event()

        class MockHungEventsResp:
            def raise_for_status(self):
                pass
            async def aiter_lines(self):
                reading.set()
                await asyncio.sleep(100)
                yield ""
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockHungEventsResp()

        watch_task = asyncio.create_task(tailer._watch_events(MockClient()))
        await asyncio.wait_for(reading.wait(), timeout=5)

        # Signal stop
        await tailer.stop()

        # Must exit within 1.0s without deadlocking
        await asyncio.wait_for(watch_task, timeout=1.0)
        assert watch_task.done()

    @pytest.mark.asyncio
    async def test_container_tailer_cancel_event_gracefully_terminates_idle_container(self):
        """When container tailer is cancelled while stream is idle, it exits immediately without hanging."""
        assembler = KeyedMultilineAssembler()
        cancel_event = asyncio.Event()
        reading = asyncio.Event()

        class MockIdleResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                reading.set()
                await asyncio.sleep(100)
                yield b""
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockIdleResp()

        tail_task = asyncio.create_task(
            _tail_container_logs(
                MockClient(),
                "cid_idle_stop",
                "app_idle_stop",
                assembler,
                cancel_event,
                heartbeat_interval=30.0,
            )
        )
        await asyncio.wait_for(reading.wait(), timeout=5)

        # Trigger cancellation
        cancel_event.set()

        # Must terminate promptly without waiting for socket read or heartbeat
        await asyncio.wait_for(tail_task, timeout=1.0)
        assert tail_task.done()

    @pytest.mark.asyncio
    async def test_reconnect_deduplicates_replayed_lines_with_identical_timestamp(self, monkeypatch):
        """Docker daemon's inclusive 'since' replays the last seen log line; verify it is deduplicated."""
        monkeypatch.setattr("app.collectors.docker_collector._CONTAINER_INITIAL_BACKOFF", 0.01)
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()
        attempts = 0

        ts1 = "2026-09-07T10:15:30.100000000Z"
        msg1 = f"{ts1} Line at boundary\n".encode("utf-8")
        frame1 = bytes([1, 0, 0, 0]) + len(msg1).to_bytes(4, "big") + msg1

        ts2 = "2026-09-07T10:15:32.200000000Z"
        msg2 = f"{ts2} New line after resume\n".encode("utf-8")
        frame2 = bytes([1, 0, 0, 0]) + len(msg2).to_bytes(4, "big") + msg2

        class MockResp1:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield frame1
                raise httpx.RemoteProtocolError("Connection dropped")
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockResp2:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                # Real Docker daemon replays frame1 because since is inclusive (>= ts1)
                yield frame1
                yield frame2
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    return MockResp1()
                return MockResp2()

        last_seen = {}
        last_msgs = {}
        await _tail_container_logs(
            MockClient(),
            "cid_dedup",
            "app_dedup",
            assembler,
            cancel_event,
            container_last_seen=last_seen,
            container_last_messages=last_msgs,
        )

        assert attempts == 2
        # Exactly 2 entries emitted: frame1 is NOT duplicated despite being replayed by Docker
        assert len(entries) == 2
        assert entries[0]["message"] == "Line at boundary"
        assert entries[0]["timestamp"] == _canonical_utc_timestamp(ts1)
        assert entries[1]["message"] == "New line after resume"
        assert entries[1]["timestamp"] == _canonical_utc_timestamp(ts2)

    @pytest.mark.asyncio
    async def test_empty_log_line_with_timestamp_preserved(self):
        """An empty log line emitted with a Docker timestamp is preserved as an entry with message=''."""
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()

        ts = "2026-09-07T10:15:30.123456789Z"
        msg = f"{ts}\n".encode("utf-8")
        frame = bytes([1, 0, 0, 0]) + len(msg).to_bytes(4, "big") + msg

        class MockResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield frame
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockResp()

        await _tail_container_logs(
            MockClient(),
            "cid_empty",
            "app_empty",
            assembler,
            cancel_event,
        )

        assert len(entries) == 1
        assert entries[0]["message"] == ""
        assert entries[0]["timestamp"] == _canonical_utc_timestamp(ts)
        assert entries[0]["severity"] == 6

    @pytest.mark.asyncio
    async def test_tty_trailing_buffer_without_newline_emitted_at_eof(self):
        """In TTY mode, trailing buffer without trailing newline is emitted when stream terminates."""
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()

        ts = "2026-09-07T10:15:30.500Z"
        raw = f"{ts} Final unbuffered status".encode("utf-8")

        class MockTtyResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                # Ends without trailing newline
                yield raw
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": True}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockTtyResp()

        task = asyncio.create_task(
            _tail_container_logs(
                MockClient(),
                "cid_tty_eof",
                "app_tty_eof",
                assembler,
                cancel_event,
                heartbeat_interval=0,
            )
        )
        await wait_until(lambda: len(entries) == 1)
        cancel_event.set()
        await task

        assert len(entries) == 1
        assert entries[0]["message"] == "Final unbuffered status"
        assert entries[0]["timestamp"] == _canonical_utc_timestamp(ts)

    @pytest.mark.asyncio
    async def test_multiplexed_stream_chunk_line_buffering(self):
        """In multiplexed mode, line buffer retains incomplete line fragments across frames and chunks."""
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()

        # Frame 1: stdout with incomplete first line fragment
        msg1 = b"Part 1 of line 1, "
        frame1 = bytes([1, 0, 0, 0]) + len(msg1).to_bytes(4, "big") + msg1

        # Frame 2: stdout with remainder of line 1, complete line 2, and partial line 3
        msg2 = b"part 2 completed\nLine 2 complete\nLine 3 starts"
        frame2 = bytes([1, 0, 0, 0]) + len(msg2).to_bytes(4, "big") + msg2

        # Frame 3: stderr with remainder of line 3
        msg3 = b" and finished\n"
        frame3 = bytes([2, 0, 0, 0]) + len(msg3).to_bytes(4, "big") + msg3

        class MockMultiplexedResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                # Yield frame1 first
                yield frame1
                # Yield frame2 in two chunks to test chunk-level and frame-level buffering
                mid = len(frame2) // 2
                yield frame2[:mid]
                yield frame2[mid:]
                # Yield frame3
                yield frame3
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockMultiplexedResp()

        task = asyncio.create_task(
            _tail_container_logs(
                MockClient(),
                "cid_mux_buf",
                "app_mux_buf",
                assembler,
                cancel_event,
                heartbeat_interval=0,
            )
        )
        await wait_until(lambda: len(entries) == 3)
        cancel_event.set()
        await task

        assert len(entries) == 3
        assert entries[0]["message"] == "Part 1 of line 1, part 2 completed"
        assert entries[1]["message"] == "Line 2 complete"
        assert entries[2]["message"] == "Line 3 starts and finished"

    @pytest.mark.asyncio
    async def test_multiplexed_trailing_buffer_without_newline_emitted_at_eof(self):
        """In multiplexed mode, trailing line fragment without newline is emitted when stream terminates."""
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()

        msg = b"Final multiplexed line without newline"
        frame = bytes([1, 0, 0, 0]) + len(msg).to_bytes(4, "big") + msg

        class MockMuxResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield frame
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockMuxResp()

        task = asyncio.create_task(
            _tail_container_logs(
                MockClient(),
                "cid_mux_eof",
                "app_mux_eof",
                assembler,
                cancel_event,
                heartbeat_interval=0,
            )
        )
        await wait_until(lambda: len(entries) == 1)
        cancel_event.set()
        await task

        assert len(entries) == 1
        assert entries[0]["message"] == "Final multiplexed line without newline"

    def test_max_tty_buffer_constant(self):
        assert MAX_TTY_BUFFER == 65536

    @pytest.mark.asyncio
    async def test_tty_buffer_cap_splits_without_newline(self, caplog):
        """When TTY buffer exceeds MAX_TTY_BUFFER without newline, it splits the first 64KB and logs warning."""
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()

        # Create 70,000 bytes with no newline
        raw_payload = b"X" * 70000

        class MockLargeTtyResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield raw_payload
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockLargeClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": True}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockLargeTtyResp()

        with caplog.at_level(logging.WARNING):
            task = asyncio.create_task(
                _tail_container_logs(
                    MockLargeClient(),
                    "cid_tty_large",
                    "app_tty_large",
                    assembler,
                    cancel_event,
                    heartbeat_interval=0,
                )
            )
            await wait_until(lambda: len(entries) == 2)
            cancel_event.set()
            await task

        # Should split into two entries: 65536 bytes chunk, then remainder of 4464 bytes
        assert len(entries) == 2
        assert len(entries[0]["message"]) == 65536
        assert len(entries[1]["message"]) == 70000 - 65536
        assert any("exceeded 65536 bytes without newline" in record.message for record in caplog.records)

    @pytest.mark.asyncio
    async def test_multiplexed_line_buffer_capped_without_newline(self, caplog):
        """About 1 MB of multiplexed frames with no newline comes out in chunks of at most 64 KB, and the pending line never exceeds the cap."""
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()

        frame_payload = b"Y" * 8192
        frame = bytes([1, 0, 0, 0]) + len(frame_payload).to_bytes(4, "big") + frame_payload
        frame_count = 128  # 1 MiB of payload in total
        pending_after_frame: list[int] = []

        class MockMuxResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                sent = 0
                for _ in range(frame_count):
                    yield frame
                    # The consumer has fully handled the previous frame when it asks for the next one.
                    sent += len(frame_payload)
                    emitted = sum(len(e["message"]) for e in entries)
                    pending_after_frame.append(sent - emitted)
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockMuxResp()

        with caplog.at_level(logging.WARNING):
            task = asyncio.create_task(
                _tail_container_logs(
                    MockClient(),
                    "cid_mux_large",
                    "app_mux_large",
                    assembler,
                    cancel_event,
                    heartbeat_interval=0,
                )
            )
            await wait_until(lambda: sum(len(e["message"]) for e in entries) == frame_count * len(frame_payload))
            cancel_event.set()
            await task

        assert len(pending_after_frame) == frame_count
        assert max(pending_after_frame) <= MAX_TTY_BUFFER
        assert entries
        assert all(len(e["message"]) <= MAX_TTY_BUFFER for e in entries)
        assert sum(len(e["message"]) for e in entries) == frame_count * len(frame_payload)
        assert any("exceeded 65536 bytes without newline" in record.message for record in caplog.records)

    def test_make_log_entry_caps_message_and_raw(self):
        """_make_log_entry caps message and raw at MAX_MESSAGE_BYTES characters."""
        from app.core import pipeline as pipeline_mod

        cap = pipeline_mod.MAX_MESSAGE_BYTES
        assert cap == 65536
        entry = _make_log_entry("big-app", "c1", "M" * (cap + 5000), raw="R" * (cap * 2))
        assert entry["message"] == "M" * cap
        assert entry["raw"] == "R" * cap

    def test_build_client_connection_pool_limits(self):
        """_build_client configures higher pool limits to avoid starvation across containers."""
        client_uds = _build_client("http://localhost/v1.43", "/var/run/docker.sock")
        assert client_uds._transport._pool._max_connections == 500
        assert client_uds._transport._pool._max_keepalive_connections == 100

        client_tcp = _build_client("http://proxy:2375/v1.43", None)
        assert client_tcp._transport._pool._max_connections == 500
        assert client_tcp._transport._pool._max_keepalive_connections == 100


# ===================================================================
# 11. Docker Host Alias Resolution & Lifecycle
# ===================================================================

class TestDockerHostAliases:

    def test_make_log_entry_resolves_alias_from_cache(self, db_path: Path):
        """_make_log_entry resolves source_alias to configured alias from AliasCache."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('docker', 'docker-unraid', ?)",
                (now,),
            )
            conn.commit()

        cache = AliasCache(db_path)
        entry = _make_log_entry("my-app", "c123", "Started container", alias_cache=cache)
        assert entry["source_ip"] == "docker"
        assert entry["source_alias"] == "docker-unraid"

    def test_make_log_entry_unmapped_defaults_to_docker(self, db_path: Path):
        """_make_log_entry defaults source_alias to 'docker' when no alias is configured."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('192.168.1.1', 'router', ?)",
                (now,),
            )
            conn.commit()

        cache = AliasCache(db_path)
        entry = _make_log_entry("my-app", "c123", "Started container", alias_cache=cache)
        assert entry["source_ip"] == "docker"
        assert entry["source_alias"] == "docker"

    def test_make_log_entry_env_override_with_cache_resolution(self, db_path: Path):
        """_make_log_entry resolves the configured Docker source alias with alias cache fallback."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()

        cache = AliasCache(db_path)
        # Without alias in DB, uses env override
        entry = _make_log_entry("nginx", "c1", "test 1", alias_cache=cache, source_alias="unraid-tower")
        assert entry["source_alias"] == "unraid-tower"

        # When 'docker' has an alias, it overrides the env default
        with open_db(db_path) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('docker', 'docker-primary', ?)",
                (now,),
            )
            conn.commit()
        cache.load_aliases()
        entry2 = _make_log_entry("nginx", "c1", "test 2", alias_cache=cache, source_alias="unraid-tower")
        assert entry2["source_alias"] == "docker-primary"

    def test_make_log_entry_custom_env_alias_precedence(self, db_path: Path):
        """When both the configured Docker source alias and 'docker' have aliases, the specific custom alias takes precedence."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('docker', 'generic-docker', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('unraid-tower', 'specific-unraid', ?)",
                (now,),
            )
            conn.commit()

        cache = AliasCache(db_path)
        entry = _make_log_entry("nginx", "c1", "test precedence", alias_cache=cache, source_alias="unraid-tower")
        assert entry["source_alias"] == "specific-unraid"

    def test_docker_tailer_initializes_with_alias_cache(self, db_path: Path):
        """DockerTailer initializes and preloads AliasCache from db_path."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('docker', 'docker-unraid', ?)",
                (now,),
            )
            conn.commit()

        assembler = KeyedMultilineAssembler()
        tailer = DockerTailer(assembler, db_path=db_path)
        assert tailer.alias_cache.resolve("docker") == "docker-unraid"

    @pytest.mark.asyncio
    async def test_docker_tailer_resolves_alias_on_container_log_ingestion(self, db_path: Path):
        """_tail_container_logs sets resolved source_alias on all assembled entries."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('docker', 'docker-unraid', ?)",
                (now,),
            )
            conn.commit()

        cache = AliasCache(db_path)
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        cancel_event = asyncio.Event()

        # Build mock multiplexed log frame
        ts = "2026-09-08T08:52:30.123456789Z"
        msg = f"{ts} Container application healthy\n".encode("utf-8")
        payload = b"\x01\x00\x00\x00" + len(msg).to_bytes(4, "big") + msg

        class MockResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield payload
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockResp()

        await _tail_container_logs(
            MockClient(), "cid1", "web-app",
            assembler, cancel_event,
            alias_cache=cache,
            heartbeat_interval=0,
        )

        assert len(entries) == 1
        assert entries[0]["source_ip"] == "docker"
        assert entries[0]["source_alias"] == "docker-unraid"
        assert entries[0]["app_name"] == "web-app"
        assert entries[0]["message"] == "Container application healthy"

    @pytest.mark.asyncio
    async def test_docker_tailer_runtime_alias_update_and_reload(self, db_path: Path):
        """When host alias is updated and caches reloaded, new logs adopt the new alias immediately."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        tailer = DockerTailer(assembler, db_path=db_path)

        # Initially no alias mapped for 'docker'
        assert tailer.alias_cache.resolve("docker") == "docker"

        stream_queue = asyncio.Queue()
        cancel_event = asyncio.Event()

        class MockStreamingResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                while not cancel_event.is_set():
                    try:
                        chunk = await asyncio.wait_for(stream_queue.get(), timeout=0.1)
                        yield chunk
                    except asyncio.TimeoutError:
                        continue
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockStreamingResp()

        tailer_task = asyncio.create_task(
            _tail_container_logs(
                MockClient(), "cid_stream", "app_stream",
                assembler, cancel_event,
                alias_cache=tailer.alias_cache,
                heartbeat_interval=0,
            )
        )

        def _make_frame(text: str) -> bytes:
            payload = text.encode("utf-8")
            return b"\x01\x00\x00\x00" + len(payload).to_bytes(4, "big") + payload

        # 1. Send first log line before alias update
        await stream_queue.put(_make_frame("2026-09-08T08:50:00.000000000Z Line 1 unaliased\n"))
        await wait_until(lambda: len(entries) == 1)
        assert len(entries) == 1
        assert entries[0]["source_alias"] == "docker"

        # 2. Update alias to 'docker-unraid' and trigger reload_active_alias_caches
        with open_db(db_path) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('docker', 'docker-unraid', ?)",
                (now,),
            )
            conn.commit()
        reload_active_alias_caches()

        # 3. Send second log line after alias update
        await stream_queue.put(_make_frame("2026-09-08T08:52:30.000000000Z Line 2 aliased to unraid\n"))
        await wait_until(lambda: len(entries) == 2)
        assert len(entries) == 2
        assert entries[1]["source_alias"] == "docker-unraid"

        # 4. Update alias again to 'unraid-main' and trigger reload
        with open_db(db_path) as conn:
            conn.execute(
                "UPDATE host_aliases SET alias = 'unraid-main' WHERE ip = 'docker'"
            )
            conn.commit()
        reload_active_alias_caches()

        # 5. Send third log line
        await stream_queue.put(_make_frame("2026-09-08T08:55:00.000000000Z Line 3 second alias\n"))
        await wait_until(lambda: len(entries) == 3)
        assert len(entries) == 3
        assert entries[2]["source_alias"] == "unraid-main"

        # Cleanup
        cancel_event.set()
        await tailer_task
        await tailer.stop()

    @pytest.mark.asyncio
    async def test_docker_tailer_runtime_alias_delete(self, db_path: Path):
        """Deleting an alias reverts incoming Docker logs back to 'docker'."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('docker', 'docker-unraid', ?)",
                (now,),
            )
            conn.commit()

        assembler = KeyedMultilineAssembler()
        entries = []

        async def capture_feed(key, entry):
            entries.append(entry)

        assembler.feed = capture_feed
        tailer = DockerTailer(assembler, db_path=db_path)
        assert tailer.alias_cache.resolve("docker") == "docker-unraid"

        stream_queue = asyncio.Queue()
        cancel_event = asyncio.Event()

        class MockResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                while not cancel_event.is_set():
                    try:
                        chunk = await asyncio.wait_for(stream_queue.get(), timeout=0.1)
                        yield chunk
                    except asyncio.TimeoutError:
                        continue
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockResp()

        tailer_task = asyncio.create_task(
            _tail_container_logs(
                MockClient(), "cid_del", "app_del",
                assembler, cancel_event,
                alias_cache=tailer.alias_cache,
                heartbeat_interval=0,
            )
        )

        def _make_frame(text: str) -> bytes:
            payload = text.encode("utf-8")
            return b"\x01\x00\x00\x00" + len(payload).to_bytes(4, "big") + payload

        # Line 1: aliased
        await stream_queue.put(_make_frame("2026-09-08T08:50:00.000000000Z Line 1 aliased\n"))
        await wait_until(lambda: len(entries) == 1)
        assert len(entries) == 1
        assert entries[0]["source_alias"] == "docker-unraid"

        # Delete alias and reload active caches
        with open_db(db_path) as conn:
            conn.execute("DELETE FROM host_aliases WHERE ip = 'docker'")
            conn.commit()
        reload_active_alias_caches()

        # Line 2: reverted to 'docker'
        await stream_queue.put(_make_frame("2026-09-08T08:51:00.000000000Z Line 2 unaliased\n"))
        await wait_until(lambda: len(entries) == 2)
        assert len(entries) == 2
        assert entries[1]["source_alias"] == "docker"

        cancel_event.set()
        await tailer_task
        await tailer.stop()

    @pytest.mark.asyncio
    async def test_docker_tailer_persists_across_restart(self, db_path: Path):
        """Simulates container restart: alias in host_aliases persists and applies to new DockerTailer."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_path) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('docker', 'docker-unraid', ?)",
                (now,),
            )
            conn.commit()

        assembler1 = KeyedMultilineAssembler()
        tailer1 = DockerTailer(assembler1, db_path=db_path)
        assert tailer1.alias_cache.resolve("docker") == "docker-unraid"
        await tailer1.stop()

        # Restart LogShed container: new DockerTailer instantiated from persisted db_path
        assembler2 = KeyedMultilineAssembler()
        tailer2 = DockerTailer(assembler2, db_path=db_path)
        assert tailer2.alias_cache.resolve("docker") == "docker-unraid"

        entries = []
        async def capture_feed(key, entry):
            entries.append(entry)
        assembler2.feed = capture_feed

        cancel_event = asyncio.Event()
        ts = "2026-09-08T09:00:00.000000000Z"
        msg = f"{ts} Post-restart log entry\n".encode("utf-8")
        payload = b"\x01\x00\x00\x00" + len(msg).to_bytes(4, "big") + msg

        class MockResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield payload
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            async def get(self, url, **kwargs):
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockResp()

        await _tail_container_logs(
            MockClient(), "cid_restart", "app_restart",
            assembler2, cancel_event,
            alias_cache=tailer2.alias_cache,
            heartbeat_interval=0,
        )

        assert len(entries) == 1
        assert entries[0]["source_ip"] == "docker"
        assert entries[0]["source_alias"] == "docker-unraid"
        assert entries[0]["message"] == "Post-restart log entry"

        await tailer2.stop()


class TestDockerContainerMemoryPruning:
    @pytest.mark.asyncio
    async def test_dockertailer_pruning_removes_exited_container_keys(self):
        """DockerTailer discovery purges exited container IDs from _container_last_seen and _container_last_messages."""
        from unittest.mock import AsyncMock, MagicMock

        assembler = KeyedMultilineAssembler()
        tailer = DockerTailer(assembler)

        # Seed tracking state with running and exited containers
        tailer._container_last_seen = {
            "running_container_1": "2026-09-30T12:00:00Z",
            "exited_container_2": "2026-09-30T11:59:00Z",
            "stopped_container_3": "2026-09-30T11:58:00Z",
        }
        tailer._container_last_messages = {
            "running_container_1": {"msg1", "msg2"},
            "exited_container_2": {"old_msg"},
            "stopped_container_3": {"dead_msg"},
        }

        # Mock client returning only running_container_1
        mock_containers = [
            {"Id": "running_container_1", "Names": ["/running_container_1"]},
        ]
        mock_client = AsyncMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = mock_containers
        mock_resp.raise_for_status.return_value = None
        mock_client.get.return_value = mock_resp

        discovered = await tailer._discover_containers(mock_client)
        assert len(discovered) == 1

        # Verify running container tracking state is retained
        assert "running_container_1" in tailer._container_last_seen
        assert "running_container_1" in tailer._container_last_messages

        # Verify exited containers are purged
        assert "exited_container_2" not in tailer._container_last_seen
        assert "stopped_container_3" not in tailer._container_last_seen
        assert "exited_container_2" not in tailer._container_last_messages
        assert "stopped_container_3" not in tailer._container_last_messages


class TestContainerDisplayResolution:
    """Tests for resolve_container_display_name hierarchy."""

    def test_resolve_logshed_alias_override(self):
        """logshed.alias label takes highest priority."""
        labels = {
            "logshed.alias": "Accounting Service",
            "com.docker.compose.service": "accounting",
            "com.docker.swarm.service.name": "swarm-acc",
        }
        res = resolve_container_display_name("c1234567890123", raw_name="my_acc_container", labels=labels)
        assert res == "Accounting Service"

    def test_resolve_logshed_name_override(self):
        """logshed.name label acts as explicit user override."""
        labels = {
            "logshed.name": "Billing Service",
            "com.docker.compose.service": "billing",
        }
        res = resolve_container_display_name("c1234567890123", raw_name="my_billing_container", labels=labels)
        assert res == "Billing Service"

    def test_resolve_compose_service_label(self):
        """com.docker.compose.service takes priority over swarm, raw container name, and id."""
        labels = {
            "com.docker.compose.service": "radarr",
            "com.docker.compose.project": "homelab",
            "com.docker.swarm.service.name": "swarm-radarr",
        }
        res = resolve_container_display_name("c1234567890123", raw_name="homelab_radarr_1", labels=labels)
        assert res == "radarr"

    def test_resolve_swarm_service_label(self):
        """com.docker.swarm.service.name takes priority over raw container name when no compose label."""
        labels = {
            "com.docker.swarm.service.name": "web-cluster-worker",
        }
        res = resolve_container_display_name("c1234567890123", raw_name="web-cluster-worker.1.xyz", labels=labels)
        assert res == "web-cluster-worker"

    def test_resolve_raw_container_name_fallback(self):
        """Fallback to raw container name when no labels are present."""
        res = resolve_container_display_name("c1234567890123", raw_name="/custom-unraid-app", labels={})
        assert res == "custom-unraid-app"

    def test_resolve_fallback_to_short_cid(self):
        """Fallback to 12-char container ID when no name or labels exist."""
        res = resolve_container_display_name("abcdef1234567890", raw_name="", labels={})
        assert res == "abcdef123456"

    def test_resolve_strip_slashes_and_whitespace(self):
        """Leading slashes and whitespace are cleanly stripped from resolved names."""
        labels = {"logshed.alias": "  /my-aliased-app  "}
        res = resolve_container_display_name("c123", raw_name="/raw", labels=labels)
        assert res == "my-aliased-app"


class TestBatchUpdateAppAliases:
    """Tests for _batch_update_app_aliases and DockerTailer app alias scheduling."""

    def test_batch_update_app_aliases_updates_existing_docker_logs(self, db_path: Path):
        """_batch_update_app_aliases retroactively modifies app_name for existing docker logs."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(db_path) as conn:
            cursor = conn.cursor()
            for i in range(5):
                cursor.execute(
                    """
                    INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                    VALUES (?, ?, 'docker', 'docker', 'homelab_radarr_1', 1, 6, ?, ?)
                    """,
                    (now, now, f"msg {i}", f"msg {i}"),
                )
            # Insert a non-docker log with the same app_name
            cursor.execute(
                """
                INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                VALUES (?, ?, '192.168.1.10', 'server', 'homelab_radarr_1', 1, 6, 'syslog msg', 'syslog msg')
                """,
                (now, now),
            )
            conn.commit()

            _batch_update_app_aliases(conn, "homelab_radarr_1", "radarr", batch_size=2)

            cursor.execute("SELECT app_name, source_ip FROM logs ORDER BY id ASC")
            rows = cursor.fetchall()

            # First 5 docker rows should be updated to 'radarr'
            for row in rows[:5]:
                assert row[0] == "radarr"
                assert row[1] == "docker"

            # The 6th non-docker row should retain 'homelab_radarr_1'
            assert rows[5][0] == "homelab_radarr_1"
            assert rows[5][1] == "192.168.1.10"

    @pytest.mark.asyncio
    async def test_schedule_app_alias_update_deduplication(self, db_path: Path):
        """DockerTailer._schedule_app_alias_update deduplicates calls for the same pair."""
        assembler = KeyedMultilineAssembler()
        tailer = DockerTailer(assembler, db_path=db_path)

        assert len(tailer._updated_app_aliases) == 0

        # No-op when raw_name == display_name
        tailer._schedule_app_alias_update("radarr", "radarr")
        assert len(tailer._updated_app_aliases) == 0

        # No-op when empty
        tailer._schedule_app_alias_update("", "radarr")
        assert len(tailer._updated_app_aliases) == 0

        # First dispatch schedules update and registers in deduplication set
        tailer._schedule_app_alias_update("homelab_radarr_1", "radarr")
        assert ("homelab_radarr_1", "radarr", "docker") in tailer._updated_app_aliases
        assert len(tailer._updated_app_aliases) == 1

        # Second dispatch for identical pair is ignored
        tailer._schedule_app_alias_update("homelab_radarr_1", "radarr")
        assert len(tailer._updated_app_aliases) == 1

        # Let the background update finish before stopping
        await asyncio.gather(*tailer._bg_tasks)
        await tailer.stop()

    @pytest.mark.asyncio
    async def test_docker_tailer_attaches_and_emits_with_resolved_display_name(self, db_path: Path):
        """_attach_running_containers resolves container labels and feeds entries with resolved display_name."""
        assembler = KeyedMultilineAssembler()
        tailer = DockerTailer(assembler, db_path=db_path)

        entries = []
        async def capture_feed(key, entry):
            entries.append(entry)
        assembler.feed = capture_feed

        cid = "c_compose_12345"
        raw_name = "/prod_web_1"
        compose_service = "web"

        mock_containers = [
            {
                "Id": cid,
                "Names": [raw_name],
                "Labels": {"com.docker.compose.service": compose_service},
            }
        ]

        cancel_event = asyncio.Event()
        ts = "2026-10-09T11:00:00.000000000Z"
        msg = f"{ts} Web request completed\n".encode("utf-8")
        payload = b"\x01\x00\x00\x00" + len(msg).to_bytes(4, "big") + msg

        class MockResp:
            def raise_for_status(self):
                pass
            async def aiter_bytes(self):
                yield payload
                cancel_event.set()
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass

        class MockClient:
            is_closed = False
            async def get(self, url, **kwargs):
                if "/containers/json" in url:
                    class ListResp:
                        status_code = 200
                        def json(self):
                            return mock_containers
                        def raise_for_status(self):
                            pass
                    return ListResp()
                class InspectResp:
                    status_code = 200
                    def json(self):
                        return {"Config": {"Tty": False}}
                return InspectResp()
            def stream(self, method, url, **kwargs):
                return MockResp()

        mock_client = MockClient()
        await tailer._attach_running_containers(mock_client)

        # Allow tailer to consume stream
        await wait_until(lambda: len(entries) >= 1)

        assert len(entries) >= 1
        assert entries[0]["app_name"] == "web"
        assert entries[0]["message"] == "Web request completed"

        # Check deduplication tracking set recorded the update
        assert ("prod_web_1", "web", tailer._effective_source_ip()) in tailer._updated_app_aliases

        await tailer.stop()






class TestAppAliasDedupBound:
    """The renamed-container dedup set is a bounded LRU."""

    @pytest.mark.asyncio
    async def test_dedup_set_stays_bounded_and_keeps_recent_entries(self, tmp_path: Path):
        db = tmp_path / "dedup.db"
        run_migrations(db)
        tailer = DockerTailer(KeyedMultilineAssembler(), db_path=db)

        async def _noop(*args, **kwargs):
            return None

        def _add(i: int) -> None:
            tailer._schedule_app_alias_update(f"stack_app{i}_1", f"app{i}", source_ip="docker")

        with patch("app.collectors.docker_collector.asyncio.to_thread", side_effect=_noop) as mock_to_thread:
            for i in range(2500):
                _add(i)
            assert len(tailer._updated_app_aliases) == 2000
            # Oldest entries were evicted, the newest are still deduplicated
            assert ("stack_app0_1", "app0", "docker") not in tailer._updated_app_aliases
            assert ("stack_app2499_1", "app2499", "docker") in tailer._updated_app_aliases
            calls_before = mock_to_thread.call_count
            _add(2499)
            assert mock_to_thread.call_count == calls_before

            # A re-seen entry is refreshed and survives further inserts
            _add(600)
            for i in range(2500, 3500):
                _add(i)
            assert ("stack_app600_1", "app600", "docker") in tailer._updated_app_aliases
            assert len(tailer._updated_app_aliases) == 2000
            await asyncio.sleep(0)

        await tailer.stop()


# ===================================================================
# Reconnecting after the events stream drops
# ===================================================================

class _FakeDockerDaemon:
    """A Docker API behind httpx.MockTransport, one numbered client per connection.

    Container A runs from the start. While the first events stream is open, once A is being tailed,
    container B starts (its start event is lost with the stream) and the stream then ends, cleanly
    or with an error. Later event streams stay open until the test ends.
    """

    B_STARTED_AT = "2026-11-04T17:00:05.123456789Z"

    def __init__(self, clean_end: bool):
        self.clean_end = clean_end
        self.connections = 0
        self.running = {"a" * 64: ("app-a", "2026-11-04T16:00:00.000000001Z")}
        self.log_requests: list[tuple[int, str, dict]] = []
        self.a_tailed = asyncio.Event()
        self.released = asyncio.Event()

    def client(self, *args, **kwargs) -> httpx.AsyncClient:
        self.connections += 1
        number = self.connections

        async def handler(request: httpx.Request) -> httpx.Response:
            return await self.handle(number, request)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://docker")

    async def _held_open(self):
        await self.released.wait()
        if False:
            yield b""

    async def _first_events(self):
        await self.a_tailed.wait()
        self.running["b" * 64] = ("app-b", self.B_STARTED_AT)
        if not self.clean_end:
            raise httpx.RemoteProtocolError("peer closed connection")
        if False:
            yield b""

    async def handle(self, number: int, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/_ping":
            return httpx.Response(200, text="OK")
        if path == "/containers/json":
            return httpx.Response(200, json=[{"Id": cid, "Names": [f"/{name}"], "Labels": {}} for cid, (name, _) in self.running.items()])
        if path == "/events":
            return httpx.Response(200, content=self._first_events() if number == 1 else self._held_open())
        cid = path.split("/")[2]
        if path.endswith("/json"):
            return httpx.Response(200, json={"Config": {"Tty": False}, "State": {"StartedAt": self.running[cid][1]}})
        if path.endswith("/logs"):
            self.log_requests.append((number, cid, dict(request.url.params)))
            if number == 1 and cid.startswith("a"):
                self.a_tailed.set()
            return httpx.Response(200, content=self._held_open())
        return httpx.Response(404)


class TestEventsStreamGap:

    async def _run_until_second_connection_tails(self, monkeypatch, daemon: _FakeDockerDaemon) -> None:
        monkeypatch.setattr("app.collectors.docker_collector._INITIAL_BACKOFF", 0.01)
        monkeypatch.setattr("app.collectors.docker_collector._build_client", daemon.client)
        monkeypatch.setenv("DOCKER_HEARTBEAT_INTERVAL", "0")
        tailer = DockerTailer(
            KeyedMultilineAssembler(), enable_docker=True, url="tcp://docker:2375", discovery_interval=0
        )
        tailer._schedule_app_alias_update = lambda *args, **kwargs: None
        task = asyncio.create_task(tailer.run())
        try:
            await wait_until(lambda: {cid[0] for n, cid, _ in daemon.log_requests if n == 2} == {"a", "b"})
        finally:
            daemon.released.set()
            await tailer.stop()
            await asyncio.wait_for(task, timeout=5)

    @pytest.mark.asyncio
    async def test_clean_end_of_the_events_stream_tails_the_containers_again_on_the_new_connection(self, monkeypatch):
        daemon = _FakeDockerDaemon(clean_end=True)
        # Before the fix the old tailers kept retrying on the closed client, so this timed out
        await self._run_until_second_connection_tails(monkeypatch, daemon)

        assert daemon.connections >= 2
        assert {cid[0] for n, cid, _ in daemon.log_requests if n == 2} == {"a", "b"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("clean_end", [False, True], ids=["stream error", "clean end of stream"])
    async def test_container_started_during_the_gap_is_read_from_its_start(self, monkeypatch, clean_end):
        daemon = _FakeDockerDaemon(clean_end)
        await self._run_until_second_connection_tails(monkeypatch, daemon)

        second = {cid[0]: params for n, cid, params in daemon.log_requests if n == 2}
        # B started while the stream was down: read from its own start time, not from the end of its log
        assert second["b"].get("since") == "1793811605.123456789"
        assert "tail" not in second["b"]
        # A was tailed before the drop and wrote nothing, so it opens at the end of its log as before
        assert second["a"].get("tail") == "0"
        assert "since" not in second["a"]

    @pytest.mark.asyncio
    async def test_unreachable_docker_at_start_up_does_not_read_running_containers_from_their_start(self, monkeypatch):
        """A failed first connection had no tailers; every container then looked new before the fix's guard."""
        daemon = _FakeDockerDaemon(clean_end=False)
        connects = 0

        def client(*args, **kwargs):
            nonlocal connects
            connects += 1
            if connects == 1:
                raise httpx.ConnectError("Docker is not up yet")
            return daemon.client()

        monkeypatch.setattr("app.collectors.docker_collector._INITIAL_BACKOFF", 0.01)
        monkeypatch.setattr("app.collectors.docker_collector._build_client", client)
        monkeypatch.setenv("DOCKER_HEARTBEAT_INTERVAL", "0")
        tailer = DockerTailer(
            KeyedMultilineAssembler(), enable_docker=True, url="tcp://docker:2375", discovery_interval=0
        )
        tailer._schedule_app_alias_update = lambda *args, **kwargs: None
        task = asyncio.create_task(tailer.run())
        try:
            await asyncio.wait_for(daemon.a_tailed.wait(), timeout=5)
        finally:
            daemon.released.set()
            await tailer.stop()
            await asyncio.wait_for(task, timeout=5)

        assert daemon.log_requests[0][2].get("tail") == "0"
        assert "since" not in daemon.log_requests[0][2]

    @pytest.mark.parametrize(
        "started_at, expected",
        [
            ("2026-11-04T17:00:05.123456789Z", "1793811605.123456789"),
            ("2026-11-04T17:00:05.5Z", "1793811605.500000000"),
            ("2026-11-04T17:00:05Z", "1793811605"),
            ("0001-01-01T00:00:00Z", None),
            ("2026-11-04T17:00:05+01:00", None),
            ("not a time", None),
            (None, None),
        ],
    )
    def test_started_at_since(self, started_at, expected):
        assert _started_at_since(started_at) == expected

    @pytest.mark.asyncio
    async def test_first_connection_opens_every_running_container_at_the_end_of_its_log(self, monkeypatch):
        daemon = _FakeDockerDaemon(clean_end=False)
        await self._run_until_second_connection_tails(monkeypatch, daemon)

        first = [params for n, _, params in daemon.log_requests if n == 1]
        assert first == [{"stdout": "true", "stderr": "true", "follow": "true", "timestamps": "true", "tail": "0"}]
