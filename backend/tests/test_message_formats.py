"""The log line formats the collectors know, checked against the cases the Console's tidying also runs.

frontend/src/test/Formatters.test.ts reads the same file, so a format added for the collectors must
also be shown properly by the web interface.
"""
import json
import time
from pathlib import Path

import pytest

from app.collectors.docker_collector import _parse_docker_message_content
from app.collectors.syslog import parse_syslog_message
from app.core.pipeline import clean_log_text, detect_severity

CASES = json.loads((Path(__file__).parent / "fixtures" / "message_formats.json").read_text())["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_docker_collector_stores_the_shared_message(case):
    # The order the collector uses: pick the message out of the line, then strip escapes and controls
    message, severity = _parse_docker_message_content(case["line"], 6)
    assert clean_log_text(message) == case["stored"]
    if "severity" in case:
        assert severity == case["severity"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_docker_line_severity_from_its_level(case):
    # As the collector reads a line: the keyword check first, then the format's own level
    _message, severity = _parse_docker_message_content(case["line"], detect_severity(case["line"]))
    if "severity" in case:
        assert severity == case["severity"]


@pytest.mark.parametrize(
    "case",
    # Syslog reads Valkey, Maintainerr and logfmt lines only at the start of the packet, and keeps escapes
    [c for c in CASES if c["line"].isprintable() and not c["name"].startswith(("logfmt", "Maintainerr", "Valkey"))],
    ids=lambda c: c["name"],
)
def test_syslog_message_after_the_tag_is_stored_alike(case):
    # A container's line sent on by Docker's syslog log driver, at the default info level
    data = b"<30>Dec  3 11:13:48 nas app[1]: " + case["line"].encode()
    parsed = parse_syslog_message(data, "192.0.2.1")
    assert parsed["app_name"] == "app"
    assert parsed["message"] == case["stored"]
    if "severity" in case and case["severity"] < 6:
        assert parsed["severity"] == case["severity"]


def test_shared_cases_cover_every_format_the_collector_parses():
    names = " ".join(c["name"] for c in CASES)
    for fmt in (
        "logfmt", "Maintainerr", "Valkey", "ANSI", "timestamp", "Home Assistant", "Serilog", "NestJS",
        "Spring Boot", "Vaultwarden", "MariaDB", "Negative",
    ):
        assert fmt in names


@pytest.mark.parametrize(
    ("line", "severity"),
    [
        ("[WRN] [17] Invalid address", 4),
        ("[ERR] Startup failed", 3),
        ("[FTL] Unhandled exception", 2),
        ("[DBG] Cache hit", 7),
        ("[INF] Running startup tasks", 6),
        ("0 [Note] InnoDB: Buffer pool(s) load completed", 5),
        ("- root (150e17048b30) :  WARNING (upgrade:39) - Retrying", 4),
        # Serilog's and MariaDB's words count only in brackets
        ("Note: the backup ran", 6),
        ("inf loop detected in config", 6),
        # A spaced colon is Bazarr's level only with its " - " after it
        ("- my.logger :  ERROR - Disk full", 3),
        ("Log level : DEBUG", 6),
        ("Notify on : ERROR", 6),
    ],
)
def test_severity_keyword_check_reads_serilog_and_mariadb_levels(line, severity):
    assert detect_severity(line) == severity


def test_a_logfmt_line_with_long_trailing_whitespace_parses_in_linear_time():
    # The logfmt splitter once retried a trailing whitespace run from each of its positions, for
    # minutes on one 64 KiB datagram, on the event loop
    line = "time=2026-12-20T10:00:00Z msg=x" + " " * 64000
    start = time.perf_counter()
    parsed = parse_syslog_message(b"<14>" + line.encode(), "192.0.2.1")
    assert (time.perf_counter() - start) * 1000 < 500
    assert parsed["message"] == "x"
    start = time.perf_counter()
    assert _parse_docker_message_content(line + "\t" * 1000, 6)[0] == "x"
    assert (time.perf_counter() - start) * 1000 < 500
