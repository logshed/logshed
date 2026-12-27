"""The log line formats the collectors know, checked against the cases the Console's tidying also runs.

frontend/src/test/Formatters.test.ts reads the same file, so a format added for the collectors must
also be shown properly by the web interface.
"""
import itertools
import json
import re
import time
from pathlib import Path

import pytest

from app.collectors.docker_collector import _parse_docker_message_content
from app.collectors.syslog import _RE_UTC_SUFFIX, _RE_ZONE_ABBREVIATION, parse_syslog_message
from app.core.log_formats import _RE_AFTER_LEVEL_NOISE, strip_message_header
from app.core.pipeline import _ANSI_ESCAPE_RE, _RE_PYTHON_EXCEPTION, _is_continuation, clean_log_text, detect_severity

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


def _parse_syslog(line):
    return parse_syslog_message(line.encode(), "192.0.2.1")


@pytest.mark.parametrize(
    "read, line",
    [
        (clean_log_text, "\x1b]" * 32_768),
        (clean_log_text, "\x1b]0;" + "x" * 65_000),
        (_is_continuation, "KeyError:" + " " * 65_000 + "x\ny"),
        (strip_message_header, "2026-12-26 10:00:00 INFO (" + "Thread" * 10_900),
        (strip_message_header, "2026-12-26 10:00:00 INFO (" + "Worker" * 10_900 + ") x"),
        (_parse_syslog, "2026-12-26 10:00:00" + " " * 65_000 + "CET h a: x"),
        (_parse_syslog, "[2026-12-26 10:00:00" + " " * 65_000 + "ZST] h a: x"),
    ],
    ids=["unfinished titles", "one unfinished title", "exception and spaces", "open thread name", "long thread name",
         "spaces before a zone", "spaces before an unknown zone"],
)
def test_a_crafted_64_kb_line_is_read_at_once(read, line):
    # A few milliseconds; a pattern that backtracks takes 6 to 40 seconds
    start = time.perf_counter()
    read(line)
    assert time.perf_counter() - start < 1.0


def _joined(pieces, most):
    for count in range(1, most + 1):
        yield from map("".join, itertools.product(pieces, repeat=count))


def test_the_exception_pattern_matches_what_its_plain_form_does():
    plain = re.compile(
        r"^(?:[a-zA-Z_]\w*\.)*[a-zA-Z_]\w*(?:Error|Exception|Warning|Interrupt|Exit|Fault|Notice|Iteration)(?::\s*.*)?$"
    )
    for text in _joined(["KeyError", "a.b", ":", " ", "\n", "x", "."], 6):
        assert bool(_RE_PYTHON_EXCEPTION.match(text)) == bool(plain.match(text)), repr(text)


def test_the_thread_pattern_matches_what_its_plain_form_does():
    plain = re.compile(
        r"(?:\([\w.-]+\)[ \t]+(?=\[)"
        r"|\((?:[\w.-]*(?:Thread|Worker)[\w.-]*|[\w.]+[_-]\d+)\)[ \t]+"
        r"|\[\d+\][ \t]*|\d+#\d+:[ \t]*)"
    )
    for text in _joined(["(", ")", "Thread", "Worker", "a", "-1", " ", "["], 6):
        new, old = _RE_AFTER_LEVEL_NOISE.match(text), plain.match(text)
        assert (new and new.group()) == (old and old.group()), repr(text)


def test_the_zone_patterns_replace_what_their_plain_forms_do():
    plain_utc = re.compile(r"\s+(?:UTC|GMT)\b", flags=re.IGNORECASE)
    plain_zone = re.compile(r"\s+[A-Z]{2,5}(?=$|[+-])")
    for text in _joined([" ", "\t", "UTC", "gmt", "CET", "+01", "10:00", "x"], 6):
        assert _RE_UTC_SUFFIX.sub("|", text) == plain_utc.sub("|", text), repr(text)
        assert _RE_ZONE_ABBREVIATION.sub("|", text) == plain_zone.sub("|", text), repr(text)


def test_terminal_titles_and_links_are_removed():
    assert clean_log_text("a\x1b]0;my title\x07b") == "ab"
    assert clean_log_text("\x1b]8;;https://example.com\x1b\\link\x1b]8;;\x1b\\ end") == "link end"
    # A title that never ends keeps its text, and the escape after it is read on its own
    assert clean_log_text("\x1b]0;title\x1b[31mred\x1b[0m") == "0;titlered"
    # Text without a second escape inside a title reads as the plain form does
    plain = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\].*?(?:\x07|\x1b\\)|[@-Z\\-_])")
    for text in _joined(["\x1b]", "\x1b[1m", "\x07", "0;t", "\n", "\\"], 5):
        if text.count("\x1b") == 1:
            assert _ANSI_ESCAPE_RE.sub("", text) == plain.sub("", text), repr(text)
