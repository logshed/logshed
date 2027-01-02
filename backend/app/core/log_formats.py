"""
Message formats that applications write inside a log line, shared by the syslog and Docker collectors.

Collectors store the message without what LogShed already shows in its own columns: a leading
timestamp, an explicit level word (read into the severity) and pure noise around it (process and
thread ids). Logger and component names such as [homeassistant.components.mqtt] stay, so they can be
searched. The Console's tidying (cleanLogMessageForDisplay in frontend/src/utils/formatters.ts) runs
the same steps on stored rows; backend/tests/fixtures/message_formats.json holds the cases both
sides check.

A level word is read only after a leading timestamp (or in NestJS's own header), and a preamble is
peeled only when such a level word anchors it: a line without a timestamp keeps its text ("ERROR:
Backup failed", "Error on Supervisor API"), and bracketed text after a timestamp without a level
(Technitium's [172.22.2.3:35704] [admin]) is payload and stays.

These run for every received line, so each step first checks a character before trying a regex.
"""

import re
from typing import Optional

from app.core.pipeline import clean_log_text
from app.core.utils import BRACKETED_LEVELS, SEVERITY_NAME_MAP

# Valkey / Redis server line: <pid>:<role> <day> <mon> <year> <time> <level_char> <msg>
RE_VALKEY = re.compile(
    r"^(\d+:[a-zA-Z])\s+(\d{1,2})\s+([A-Z][a-z]{2})\s+(\d{4})\s+(\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s+([#*.-])\s+(.*)",
    re.DOTALL,
)
VALKEY_SEVERITY = {"#": 4, "*": 5, ".": 7, "-": 7}
# Application-prefixed pipe (Maintainerr): [app] | DD/MM/YYYY HH:MM:SS [LEVEL] ...
RE_APP_PIPE = re.compile(r"^\[([^\]]+)\]\s*\|\s*(\d{2}/\d{2}/\d{4})\s+(\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s+(.*)", re.DOTALL)
RE_BRACKETED_LEVEL = re.compile(r"^\[([a-zA-Z]+)\]\s*(.*)", re.DOTALL)
# Logfmt: time="2026-10-03T14:56:31Z" level=info msg="..."
RE_LOGFMT = re.compile(r"""^(?:time|ts)=["']?([^"'\s]+)["']?\s+(.*)""", re.DOTALL)
RE_LOGFMT_LEVEL = re.compile(r"""\b(?:level|lvl|severity)=["']?([a-zA-Z]+)["']?""")
# One logfmt token: key=value (value double-quoted with backslash escapes, single-quoted or bare),
# or a word that is not key=value. Tokens follow one another, so quoted values hide their insides.
# Whitespace is spelled out (not \s) so Python and the frontend's JavaScript split lines alike.
_LOGFMT_SPACE = " \t\n\r\f\v"
_RE_LOGFMT_TOKEN = re.compile(
    r"""[ \t\n\r\f\v]*(?:([A-Za-z_][A-Za-z0-9_.\-]*)=("[^"\\]*(?:\\.[^"\\]*)*"|'[^']*'|[^ \t\n\r\f\v]*)"""
    r"""|("[^"\\]*(?:\\.[^"\\]*)*"|[^ \t\n\r\f\v]+))""",
    re.DOTALL,
)
_RE_LOGFMT_ESCAPE = re.compile(r"""\\(["\\])""")
# Fields LogShed shows elsewhere (the row's time and severity), left out of the message
_LOGFMT_SHOWN_ELSEWHERE = frozenset({"time", "ts", "level", "lvl", "severity", "msg"})


def logfmt_message(text: str) -> Optional[str]:
    """
    The message for a logfmt line: the msg value first, then every other field as written,
    leaving out time, ts and level (shown in their own columns). None when there is no msg= field
    or nothing is left. Must match logfmtMessage in frontend/src/utils/formatters.ts (shared
    cases: backend/tests/fixtures/message_formats.json).
    """
    msg: Optional[str] = None
    rest: list[str] = []
    # Every character is either whitespace or starts a token, so findall reads the tokens in order.
    # Trailing whitespace goes first: findall would retry the run from each of its characters.
    for key, value, word in _RE_LOGFMT_TOKEN.findall(text.rstrip(_LOGFMT_SPACE)):
        if not key:
            rest.append(word)
        elif key == "msg" and msg is None:
            if len(value) >= 2 and value[0] == value[-1] == '"':
                msg = _RE_LOGFMT_ESCAPE.sub(r"\1", value[1:-1])
            elif len(value) >= 2 and value[0] == value[-1] == "'":
                msg = value[1:-1]
            else:
                msg = value
        elif key not in _LOGFMT_SHOWN_ELSEWHERE:
            rest.append(f"{key}={value}")
    if msg is None:
        return None
    return " ".join(part for part in (msg.strip(_LOGFMT_SPACE), " ".join(rest)) if part) or None

# Leading application timestamps:
# - Bracketed or unbracketed ISO / slash datetime:
#     [2026-12-02 13:15:54 UTC], 2026-09-12T05:03:48+01:00, [2026-09-12 08:47:00,011],
#     2026/09/12 07:43:00, 2026-09-12 08:50:39.344 BST, [2026-12-02 13:15:54 +0000]
# - Day-first slash datetime: 03/10/2026 16:00:33, [03/10/2026 16:00:33]
# - BSD syslog timestamp: Sep 12 06:35:02, [Sep 12 06:35:02]
# - Bracketed time of day only (Jellyfin's console): [11:13:48]
# - Any unbracketed one with a colon after it (Predbat): 2026-12-02 13:15:54.037549: Info: ...
# Real zone abbreviations are listed explicitly so uppercase message words (POST, HOST, TEST)
# are never consumed as a time zone, and spaced numeric offsets require a valid UTC offset
# (hours 00-14, minutes 00/30/45) so 4-digit signed codes like -1004 or +8080 stay intact.
_TS_ZONE = (
    r"(?:[ \t]+(?:(?:UTC|GMT|WET|CET|EET|MSK)(?:[+-]\d{1,2}(?::?\d{2})?)?|"
    r"WEST|CEST|EEST|BST|IST|IDT|WST|"
    r"EST|EDT|CST|CDT|MST|MDT|PST|PDT|AST|ADT|NST|NDT|AKST|AKDT|HST|HDT|"
    r"JST|KST|HKT|SGT|AEST|AEDT|ACST|ACDT|AWST|NZST|NZDT|SAST|"
    r"[+-](?:0\d|1[0-4]):?(?:00|30|45))"
    r"|[+-](?:0\d|1[0-4]):?[0-5]\d|Z)?"
)
_TS_BODY = (
    r"(?:"
    r"\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?" + _TS_ZONE +
    r"|\d{2}/\d{2}/\d{4}(?:T|[ \t]+)\d{2}:\d{2}:\d{2}(?:[.,]\d+)?" + _TS_ZONE +
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[ \t]+\d{1,2}[ \t]+\d{2}:\d{2}:\d{2}(?:[.,]\d+)?"
    r")"
)
_RE_BRACKETED_LEADING_TS = re.compile(
    r"^\[(?:" + _TS_BODY + r"|\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\](?:[ \t]+|(?=\[))"
)
_RE_UNBRACKETED_LEADING_TS = re.compile(r"^" + _TS_BODY + r"(?::?[ \t]+|(?=\[))")
_BSD_MONTH_PREFIXES = frozenset(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
)

# NestJS (Immich): [Nest] 42  - 11/09/2026, 12:00:00 PM     LOG [RouterExplorer] Mapped {/api, GET}
_RE_NEST = re.compile(
    r"^\[Nest\][ \t]+\d+[ \t]+-[ \t]+\d{1,2}/\d{1,2}/\d{4},?[ \t]+\d{1,2}:\d{2}:\d{2}(?:[ \t]*[AP]M)?[ \t]+"
    r"([A-Za-z]+)[ \t]+"
)

# Python logging headers after a timestamp:
# - Bazarr / thread-id format: "- root (150e17048b30) :  INFO (upgrade:39) - <msg>"
# - Standard dash-separated Python logging: "- my.logger - INFO - <msg>"
_RE_PYTHON_THREAD_LOG = re.compile(
    r"^-[ \t]+[A-Za-z0-9_.-]+[ \t]+\([A-Za-z0-9_.-]+\)[ \t]*:[ \t]*([A-Za-z]+)(?:[ \t]+\([^)]+\))?[ \t]+-[ \t]+"
)
_RE_PYTHON_DASH_LOG = re.compile(r"^-[ \t]+[A-Za-z0-9_.-]+[ \t]+-[ \t]+([A-Za-z]+)[ \t]+-[ \t]+")

# The head of a message before its level word, the level word, and the noise after it:
# - an optional process or thread id: Gunicorn [1], PostgreSQL [27], MariaDB's 0 (a bare number
#   only before a bracketed level, so "404 ERROR not found" keeps its number)
# - an optional component, kept: Vaultwarden [vaultwarden::api][INFO], Uptime Kuma [MONITOR] WARN:
# - the level: [INFO], [INF], [Note], or a bare word (checked below: upper case, or followed by ":")
_LEVEL_PATTERN = r"(?:\[[ \t]*([A-Za-z]+)[ \t]*\]|([A-Za-z]+)(?=:|[ \t]))[ \t]*(:?)[ \t]*"
_RE_LEVEL_HEAD = re.compile(r"(?:\[\d+\][ \t]*|\d+[ \t]+(?=\[))?" + _LEVEL_PATTERN)
_RE_COMPONENT_LEVEL_HEAD = re.compile(r"(\[(?!\d+\])[^\]\[]+\])[ \t]*" + _LEVEL_PATTERN)

# Noise right after the level: Home Assistant's thread (MainThread), Jellyfin's thread id [42],
# nginx's pid#tid:. A word in brackets is a thread only when a [logger] follows it, as in Home
# Assistant's lines, or when it reads as one (MainThread, SyncWorker_0, Thread-5), so
# "WARNING (sda) I/O error" keeps its device name. The look-ahead finds the word once, so a line
# repeating it many times does not take quadratic time
_RE_AFTER_LEVEL_NOISE = re.compile(
    r"(?:\([\w.-]+\)[ \t]+(?=\[)"
    r"|\((?:(?=[\w.-]*?(?:Thread|Worker))[\w.-]+|[\w.]+[_-]\d+)\)[ \t]+"
    r"|\[\d+\][ \t]*|\d+#\d+:[ \t]*)"
)
# Spring Boot (UniFi): INFO 1 --- [app] [main] o.s.b.TomcatWebServer      : Tomcat started
_RE_SPRING = re.compile(r"\d+[ \t]+---[ \t]+(?:\[[^\]]*\][ \t]*)+([\w.$-]+)[ \t]+:[ \t]+")


def _level_severity(m: re.Match, offset: int = 0) -> Optional[int]:
    """The severity of the level word a head pattern matched, or None when it is not a level."""
    bracketed, bare, colon = m.group(offset + 1, offset + 2, offset + 3)
    if bracketed is not None:
        return BRACKETED_LEVELS.get(bracketed.lower())
    sev = SEVERITY_NAME_MAP.get(bare.lower())
    # A bare word is a level when written in capitals (INFO, WARNING) or followed by a colon;
    # "Error on Supervisor API" is a sentence
    if sev is not None and not (bare.isupper() or colon):
        return None
    return sev


def _peel_level(text: str) -> Optional[tuple[str, int]]:
    """
    The message after a level word that follows a leading timestamp, with the noise around the
    level taken out, and the level's severity; None when text does not start with one.
    """
    c0 = text[0]
    if c0 == "-":
        m_py = _RE_PYTHON_THREAD_LOG.match(text) or _RE_PYTHON_DASH_LOG.match(text)
        if m_py:
            sev = SEVERITY_NAME_MAP.get(m_py.group(1).lower())
            body = text[m_py.end():]
            if sev is not None and body.strip():
                return body, sev
        return None
    if not (c0 == "[" or c0.isalnum()):
        return None
    component = None
    m = _RE_LEVEL_HEAD.match(text)
    sev = _level_severity(m) if m else None
    if sev is None and c0 == "[":
        m = _RE_COMPONENT_LEVEL_HEAD.match(text)
        if m:
            component = m.group(1)
            sev = _level_severity(m, 1)
    if sev is None:
        return None
    pos = m.end()
    spring = _RE_SPRING.match(text, pos)
    if spring:
        body = spring.group(1) + ": " + text[spring.end():]
    else:
        noise = _RE_AFTER_LEVEL_NOISE.match(text, pos)
        if noise:
            pos = noise.end()
        body = text[pos:]
    if not body.strip():
        return None
    return (component + " " + body if component else body), sev


def _leading_timestamp_end(text: str) -> int:
    """Where the message starts after a leading timestamp, or 0 when there is none."""
    c0 = text[0]
    if c0 == "[":
        m_ts = _RE_BRACKETED_LEADING_TS.match(text)
    elif c0.isdigit() or text[:3] in _BSD_MONTH_PREFIXES:
        m_ts = _RE_UNBRACKETED_LEADING_TS.match(text)
    else:
        return 0
    return m_ts.end() if m_ts else 0


def strip_message_header(text: str) -> tuple[str, Optional[int]]:
    """
    The message without a leading timestamp and an anchored level preamble, and the severity its
    level word gives (None when it has none). Returns text itself when nothing is stripped.
    """
    if not text:
        return text, None
    if text.startswith("[Nest]"):
        m_nest = _RE_NEST.match(text)
        if m_nest:
            sev = SEVERITY_NAME_MAP.get(m_nest.group(1).lower())
            body = text[m_nest.end():]
            if sev is not None and body.strip():
                return body, sev
    ts_end = _leading_timestamp_end(text)
    if ts_end:
        remainder = text[ts_end:]
        if not remainder.strip():
            return text, None
        peeled = _peel_level(remainder)
        return peeled if peeled else (remainder, None)
    return text, None


def parse_message_content(message: str, default_severity: int) -> tuple[str, int]:
    """
    The message to store from a container line and its severity: the payload of the formats
    below, with an explicit level read into the severity, while the raw line stays intact.
    Returns message itself when nothing is taken out of it.
    """
    if not message:
        return message, default_severity

    text = clean_log_text(message) if "\x1b" in message else message
    if not text:
        return message, default_severity

    c0 = text[0]

    # 1. Valkey / Redis server line (starts with a digit)
    if c0.isdigit():
        m_valkey = RE_VALKEY.match(text)
        if m_valkey:
            return m_valkey.group(7), VALKEY_SEVERITY.get(m_valkey.group(6), default_severity)

    # 2. Maintainerr pipe format
    if c0 == "[":
        m_app_pipe = RE_APP_PIPE.match(text)
        if m_app_pipe:
            rem = m_app_pipe.group(4)
            m_level = RE_BRACKETED_LEVEL.match(rem)
            if m_level and m_level.group(1).lower() in SEVERITY_NAME_MAP:
                return m_level.group(2), SEVERITY_NAME_MAP[m_level.group(1).lower()]
            return rem, default_severity

    # 3. Logfmt format: msg first, then the other fields, so search finds them too
    if "msg=" in text:
        logfmt = logfmt_message(text)
        if logfmt is not None:
            m_level = RE_LOGFMT_LEVEL.search(text)
            sev = default_severity
            if m_level and m_level.group(1).lower() in SEVERITY_NAME_MAP:
                sev = SEVERITY_NAME_MAP[m_level.group(1).lower()]
            return logfmt, sev

    # 4. Leading timestamp, then a preamble up to a level word, then the level word
    body, sev = strip_message_header(text)
    if body is text:
        return message, default_severity
    return body, default_severity if sev is None else sev
