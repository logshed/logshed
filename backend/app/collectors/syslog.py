"""
Syslog collector module for LogShed.
Supports UDP and TCP on port 1514, parsing RFC 3164 and RFC 5424.
"""

import asyncio
import datetime
import errno
import ipaddress
import logging
import re
import socket
import sqlite3
import sys
import threading
import time
import weakref
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional

from app.collectors.syslog_tls import (
    CERT_RELOAD_INTERVAL,
    TLS_HANDSHAKE_TIMEOUT,
    TLS_START_RETRY_INTERVAL,
    TLS_STILL_OFF_AFTER,
    SyslogTLSFiles,
    SyslogTLSState,
    certificate_name,
)
from app.core.config import get_syslog_udp_receive_buffer_bytes
from app.core.day_files import CERTIFICATE_ALIAS_KEY, CERTIFICATE_NAME_KEY, KIND_SYSLOG, REPORTED_HIDDEN_KEY
from app.core.log_formats import (
    RE_APP_PIPE,
    RE_BRACKETED_LEVEL,
    RE_LOGFMT,
    RE_LOGFMT_LEVEL,
    logfmt_message,
    RE_VALKEY,
    VALKEY_SEVERITY,
    strip_message_header,
)
from app.core.migrations import get_connection
from app.core.rate_limiter import ip_bucket_key
from app.core.sockets import IPV4_ANY, IPV6_ANY, ipv6_unavailable, make_ipv6_only_socket  # noqa: F401
from app.core.pipeline import (
    INGEST_ROOM,
    INGEST_ROOM_WAIT,
    MAX_FUTURE_TIMESTAMP_SKEW_SECONDS,
    MAX_MESSAGE_BYTES,
    MAX_NAME_CHARS,
    KeyedMultilineAssembler,
    detect_severity,
    _RE_PYTHON_EXCEPTION,
    get_queue,
    increment_dropped_count,
    ingest_room,
    wait_for_ingest_room,
)
from app.core.utils import SEVERITY_NAME_MAP, load_taken_host_names

logger = logging.getLogger(__name__)

# Appended to a syslog message cut down to MAX_MESSAGE_BYTES characters.
TRUNCATION_MARKER = " [truncated]"

# The TLS accept loop: pause after a failed accept (asyncio's own servers wait 1 s on EMFILE),
# and warn at most once a minute while it keeps failing.
TLS_ACCEPT_RETRY_DELAY = 1.0
TLS_ACCEPT_WARNING_INTERVAL = 60.0

_MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

# Patterns of the syslog parser, compiled once
_RE_PRI = re.compile(r"^<(\d{1,3})>")
# Patterns that end in (.*) take the rest of the text with re.DOTALL, so a datagram
# with several lines keeps all of them in the message, as RFC 5424 messages do.
_RE_TAG_PID_COLON = re.compile(r"^([^:\s\[]+?)(?:\[\d+\])?:\s*(.*)", re.DOTALL)
_RE_TAG_PID_SPACE = re.compile(r"^([^:\s\[]+)\[\d+\]\s+(.*)", re.DOTALL)
_RE_BRACKETED_TAG = re.compile(r"^\[([^\]]+)\]:?\s*(.*)", re.DOTALL)
_RE_TAG_SPACE = re.compile(r"^([^:\s]+)\s+(.*)", re.DOTALL)
_RE_BARE_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_RE_TIME_OF_DAY = re.compile(r"\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?")
_RE_RFC3164_TIMESTAMP = re.compile(r"^([A-Z][a-z]{2})\s+(\d+)\s+(\d{2}):(\d{2}):(\d{2})\s+")
_ISO_TIMESTAMP = r"(\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:\s+(?:UTC|GMT|CET|EET|WET|MSK|[A-Z]{1,2}[SD]T)(?:[+-]\d{1,4})?|Z|[+-]\d{2}:?\d{2})?)"
_RE_BRACKETED_ISO_TIMESTAMP = re.compile(r"^\[" + _ISO_TIMESTAMP + r"\]\s*")
_RE_ISO_TIMESTAMP = re.compile(r"^" + _ISO_TIMESTAMP + r"\s+")
_RE_HOST_APP_ENVELOPE = re.compile(r"^\[([^\]]+)\]\s+\[([^\]]+)\]\s*(.*)", re.DOTALL)
_RE_BRACKETED_HOST = re.compile(r"^\[([^\]]+)\]\s*(.*)", re.DOTALL)
# (?<!\s): tried once per run of spaces, not once per space, so a long run does not take quadratic time
_RE_UTC_SUFFIX = re.compile(r"(?<!\s)\s+(?:UTC|GMT)\b", flags=re.IGNORECASE)
_RE_ZONE_ABBREVIATION = re.compile(r"(?<!\s)\s+[A-Z]{2,5}(?=$|[+-])")
# Matched at an offset with .match(buffer, pos), so no "^" anchor
_RE_OCTET_COUNTED_FRAME = re.compile(rb"(\d+) <\d+>")
# The start of one that a closed connection cut off, perhaps inside its priority
_RE_CUT_COUNTED_FRAME = re.compile(rb"(\d{1,20}) <\d*(?:>|$)")
_RE_PRIORITY = re.compile(rb"<\d{1,3}>")

def _correct_future_timestamp(dt_utc: datetime.datetime, now: datetime.datetime) -> datetime.datetime:
    """
    A timestamp more than MAX_FUTURE_TIMESTAMP_SKEW_SECONDS ahead of now is pulled back by whole
    hours (a sender reporting the wrong time zone). If it is still too far ahead, now is used.
    """
    diff_seconds = (dt_utc - now).total_seconds()
    if diff_seconds > MAX_FUTURE_TIMESTAMP_SKEW_SECONDS:
        offset_hours = round(diff_seconds / 3600)
        if offset_hours > 0:
            dt_utc -= datetime.timedelta(hours=offset_hours)
        if (dt_utc - now).total_seconds() > MAX_FUTURE_TIMESTAMP_SKEW_SECONDS:
            dt_utc = now
    return dt_utc


def _resolve_naive(dt: datetime.datetime, now: datetime.datetime, local_tz: datetime.tzinfo) -> datetime.datetime:
    """
    A timestamp without an offset, in UTC. Senders write either their local time or UTC, so
    the reading nearer the received time wins (local time on a tie).
    """
    as_local = dt.replace(tzinfo=local_tz).astimezone(datetime.timezone.utc)
    as_utc = dt.replace(tzinfo=datetime.timezone.utc)
    if abs((as_utc - now).total_seconds()) < abs((as_local - now).total_seconds()):
        return as_utc
    return as_local


def _naive_datetime(year: int, month: int, day: int, time_str: str) -> datetime.datetime:
    """A datetime from a date and HH:MM:SS with an optional fraction after "." or ","."""
    time_parts = time_str.replace(",", ".").split(":")
    sec_parts = time_parts[2].split(".")
    microsecond = int(float("0." + sec_parts[1]) * 1_000_000) if len(sec_parts) > 1 else 0
    return datetime.datetime(
        year, month, day, int(time_parts[0]), int(time_parts[1]), int(sec_parts[0]), microsecond
    )


def _parse_valkey_datetime(
    day_str: str,
    mon_str: str,
    year_str: str,
    time_str: str,
    now: datetime.datetime,
    local_tz: datetime.tzinfo,
) -> str:
    """Parse Valkey/Redis style datetime (e.g. 02 Oct 2026 11:47:57.745) to UTC ISO format."""
    try:
        dt = _naive_datetime(int(year_str), _MONTH_MAP.get(mon_str.lower(), 1), int(day_str), time_str)
        return _resolve_naive(dt, now, local_tz).isoformat()
    except Exception:
        return f"{year_str}-{mon_str}-{day_str}T{time_str}"

def _parse_dmy_or_datetime(
    dmy_str: str,
    time_str: str,
    now: datetime.datetime,
    local_tz: datetime.tzinfo,
) -> str:
    """Parse day-first slash date (DD/MM/YYYY HH:MM:SS) to UTC ISO format."""
    try:
        parts = dmy_str.split("/")
        dt = _naive_datetime(int(parts[2]), int(parts[1]), int(parts[0]), time_str)
        return _resolve_naive(dt, now, local_tz).isoformat()
    except Exception:
        return f"{dmy_str}T{time_str}"

def _parse_iso_or_datetime(
    ts_str: str,
    now: datetime.datetime,
    local_tz: datetime.tzinfo,
) -> str:
    """Parse an ISO 8601, RFC 3339, or standard datetime string to UTC ISO format."""
    ts_clean = ts_str.strip().replace("Z", "+00:00").replace("/", "-")
    ts_clean = _RE_UTC_SUFFIX.sub("+00:00", ts_clean)
    # Strip any remaining timezone abbreviations like BST, EST, PDT
    ts_clean = _RE_ZONE_ABBREVIATION.sub("", ts_clean)
    if "," in ts_clean:
        ts_clean = ts_clean.replace(",", ".")
    if " " in ts_clean and "T" not in ts_clean:
        ts_clean = ts_clean.replace(" ", "T", 1)
    try:
        dt = datetime.datetime.fromisoformat(ts_clean)
        dt_utc = _resolve_naive(dt, now, local_tz) if dt.tzinfo is None else dt.astimezone(datetime.timezone.utc)
        return _correct_future_timestamp(dt_utc, now).isoformat()
    except Exception:
        return ts_str


def _is_valid_hostname(token: str) -> bool:
    """Whether the token after a timestamp is a hostname rather than the app tag or the message."""
    return (
        bool(token)
        and token != "-"
        and "[" not in token
        and "]" not in token
        and token.lower() not in SEVERITY_NAME_MAP
        and not (token.endswith(":") and not token.endswith("::"))
    )


def _parse_hostname_and_msg(result: dict[str, Any], content: str) -> None:
    """Read an optional HOSTNAME (or "-") before the syslog MSG part, then the app and the message."""
    parts = content.split(" ", 1)
    if len(parts) == 2 and _is_valid_hostname(parts[0]):
        result["hostname"] = parts[0]
        _parse_msg_into_app_and_content(result, parts[1])
    elif len(parts) == 2 and parts[0] == "-":
        _parse_msg_into_app_and_content(result, parts[1])
    else:
        _parse_msg_into_app_and_content(result, content)


def _parse_msg_into_app_and_content(result: dict[str, Any], msg_part: str) -> None:
    """Split a syslog MSG part into the app (tag) and the message text, setting both on result."""
    # 1. TAG[PID]: CONTENT or TAG: CONTENT
    m = _RE_TAG_PID_COLON.match(msg_part)
    if m:
        result["app_name"] = m.group(1)
        result["message"] = m.group(2)
        return
    # 2. TAG[PID] CONTENT (PID without colon)
    m = _RE_TAG_PID_SPACE.match(msg_part)
    if m:
        result["app_name"] = m.group(1)
        result["message"] = m.group(2)
        return
    # 3. [TAG]: CONTENT or [TAG] CONTENT (bracketed process tag, e.g. [kernel])
    m = _RE_BRACKETED_TAG.match(msg_part)
    if m:
        if m.group(1).lower() not in SEVERITY_NAME_MAP:
            result["app_name"] = m.group(1)
            result["message"] = m.group(2)
            return
    # 4. TAG CONTENT (space-separated, no colon)
    m = _RE_TAG_SPACE.match(msg_part)
    if m:
        if m.group(1).lower() not in SEVERITY_NAME_MAP:
            result["app_name"] = m.group(1)
            result["message"] = m.group(2)
            return
    # 5. Fallback: single word or unparsed
    result["message"] = msg_part


# The local time zone for timestamps that carry no offset, read again at most once a second (it is a
# fixed UTC offset, so a clock change applies within a second) or when time.tzset() changes the zone.
_local_tz_cache: Optional[tuple[float, tuple[str, str], datetime.tzinfo]] = None


def _current_local_tz() -> datetime.tzinfo:
    global _local_tz_cache
    now = time.monotonic()
    cached = _local_tz_cache
    if cached is not None and now < cached[0] and cached[1] == time.tzname:
        return cached[2]
    local_tz = datetime.datetime.now().astimezone().tzinfo or datetime.timezone.utc
    _local_tz_cache = (now + 1.0, time.tzname, local_tz)
    return local_tz


def _rfc3164_datetime(
    year: int, mon_str: str, day_str: str, hour_str: str, minute_str: str, second_str: str
) -> datetime.datetime:
    """
    The naive datetime of an RFC 3164 timestamp (Mmm dd HH:MM:SS) in the given year, as
    strptime("%Y %b %d %H:%M:%S") reads it. Raises ValueError for an unknown month or an
    impossible date or time.
    """
    month = _MONTH_MAP.get(mon_str.lower())
    if month is None or len(day_str) > 2:
        raise ValueError(f"not an RFC 3164 timestamp: {mon_str} {day_str}")
    return datetime.datetime(year, month, int(day_str), int(hour_str), int(minute_str), int(second_str))


def _split_structured_data(remainder: str) -> str:
    """The MSG after RFC 5424 STRUCTURED-DATA: "-" or one or more [sdid ...] blocks (bracket-aware)."""
    if remainder.startswith("-"):
        # NILVALUE structured data
        return remainder[1:].lstrip(" ")
    if not remainder.startswith("["):
        # Malformed SD - treat entire remainder as message
        return remainder
    sd_end = 0
    i = 0
    while i < len(remainder) and remainder[i] == "[":
        # Find matching closing bracket (not escaped)
        j = i + 1
        found_close = False
        while j < len(remainder):
            if remainder[j] == "]":
                sd_end = j + 1
                found_close = True
                break
            if remainder[j] == "\\" and j + 1 < len(remainder):
                j += 1  # skip escaped char
            j += 1
        if not found_close:
            break
        i = sd_end
        # skip optional space between SD elements
        if i < len(remainder) and remainder[i] == " " and i + 1 < len(remainder) and remainder[i + 1] == "[":
            i += 1
    return remainder if sd_end == 0 else remainder[sd_end:].lstrip(" ")


# Each format parser reads the text after PRI. When the text is in its format it fills result and
# returns (the text the severity keyword check reads when the message gives no severity, whether
# the format gave an explicit severity); otherwise it returns None and the next parser is tried.
_FormatOutcome = Optional[tuple[str, bool]]


def _parse_rfc5424(result: dict[str, Any], content: str, now: datetime.datetime, local_tz: datetime.tzinfo) -> _FormatOutcome:
    # Version MUST be exactly '1' followed by a space, followed by a valid timestamp or '-'.
    # This prevents misidentifying Valkey/Redis messages like '1:M ...' or other numbers.
    if not content.startswith("1 "):
        return None
    content = content[2:]  # skip "1 "
    # TIMESTAMP SP HOSTNAME SP APP-NAME SP PROCID SP MSGID SP STRUCTURED-DATA [SP MSG]
    header_parts = content.split(" ", 5)
    # Some senders write a space where RFC 3339 has "T" ("2026-11-29 14:07:38"): read the date
    # and time as one timestamp, or the time would become the host and every field shift by one
    if (
        len(header_parts) == 6
        and _RE_BARE_DATE.fullmatch(header_parts[0])
        and _RE_TIME_OF_DAY.fullmatch(header_parts[1])
    ):
        date_str, time_str, rest = content.split(" ", 2)
        header_parts = [f"{date_str}T{time_str}", *rest.split(" ", 4)]
    if len(header_parts) < 6:
        # Not enough fields for valid 5424 - treat as unparsed
        return content, False
    timestamp, hostname, app_name, _procid, _msgid = header_parts[:5]
    msg = _split_structured_data(header_parts[5])

    if timestamp != "-":
        try:
            dt = datetime.datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt_utc = _resolve_naive(dt, now, local_tz)
            else:
                dt_utc = dt.astimezone(datetime.timezone.utc)
            result["timestamp"] = _correct_future_timestamp(dt_utc, now).isoformat()
        except Exception:
            result["timestamp"] = timestamp
    if hostname != "-":
        result["hostname"] = hostname
    if app_name != "-":
        result["app_name"] = app_name
    result["message"] = msg
    return content, False


def _parse_rfc3164(result: dict[str, Any], content: str, now: datetime.datetime, local_tz: datetime.tzinfo) -> _FormatOutcome:
    # Mmm dd HH:MM:SS or Mmm  d HH:MM:SS
    ts_match = _RE_RFC3164_TIMESTAMP.match(content)
    if not ts_match:
        return None
    content = content[ts_match.end():]
    try:
        # Add current year since RFC 3164 doesn't include it
        dt = _rfc3164_datetime(now.year, *ts_match.groups())
        parsed_month = dt.month
        # Year boundary heuristic: if parsed month is ahead of current month,
        # the message likely came from the previous year.
        # Conversely, if receiver is in December and sender in positive timezone emitted January,
        # the message belongs to the next year.
        if parsed_month > now.month:
            dt = dt.replace(year=now.year - 1)
        elif now.month == 12 and parsed_month == 1:
            dt = dt.replace(year=now.year + 1)

        # RFC 3164 timestamps lack timezone information and are emitted either in
        # the sender's local time or in UTC.
        dt_utc = _correct_future_timestamp(_resolve_naive(dt, now, local_tz), now)

        # Preserve microsecond arrival precision for proper sub-second ordering
        result["timestamp"] = dt_utc.replace(microsecond=now.microsecond).isoformat()
    except ValueError:
        pass

    # RFC 3164 Section 4.1.2 / 4.1.3: The HOSTNAME field is optional.
    _parse_hostname_and_msg(result, content)
    return content, False


def _parse_bracketed_iso(result: dict[str, Any], content: str, now: datetime.datetime, local_tz: datetime.tzinfo) -> _FormatOutcome:
    # Bracketed timestamp envelope: [TIMESTAMP] [HOST] [APP] MSG or [TIMESTAMP] MSG
    m_bracket = _RE_BRACKETED_ISO_TIMESTAMP.match(content)
    if not m_bracket:
        return None
    result["timestamp"] = _parse_iso_or_datetime(m_bracket.group(1), now, local_tz)
    rem = content[m_bracket.end():]
    m_env = _RE_HOST_APP_ENVELOPE.match(rem)
    if m_env:
        result["hostname"] = m_env.group(1)
        result["app_name"] = m_env.group(2)
        result["message"] = m_env.group(3)
    else:
        m_host = _RE_BRACKETED_HOST.match(rem)
        if m_host and m_host.group(1).lower() not in SEVERITY_NAME_MAP:
            result["hostname"] = m_host.group(1)
            _parse_msg_into_app_and_content(result, m_host.group(2))
        else:
            _parse_msg_into_app_and_content(result, rem)
    return content, False


def _parse_iso(result: dict[str, Any], content: str, now: datetime.datetime, local_tz: datetime.tzinfo) -> _FormatOutcome:
    # Unbracketed ISO 8601 / RFC 3339 / standard datetime: TIMESTAMP HOSTNAME TAG: MSG
    m_iso = _RE_ISO_TIMESTAMP.match(content)
    if not m_iso:
        return None
    result["timestamp"] = _parse_iso_or_datetime(m_iso.group(1), now, local_tz)
    _parse_hostname_and_msg(result, content[m_iso.end():])
    return content, False


def _parse_valkey(result: dict[str, Any], content: str, now: datetime.datetime, local_tz: datetime.tzinfo) -> _FormatOutcome:
    # Valkey / Redis server format: <pid>:<role> <day> <mon> <year> <time> <level_char> <msg>
    m_valkey = RE_VALKEY.match(content)
    if not m_valkey:
        return None
    result["timestamp"] = _parse_valkey_datetime(
        m_valkey.group(2), m_valkey.group(3), m_valkey.group(4), m_valkey.group(5), now, local_tz
    )
    result["severity"] = VALKEY_SEVERITY.get(m_valkey.group(6), 6)
    result["message"] = m_valkey.group(7)
    return content, True


def _parse_app_pipe(result: dict[str, Any], content: str, now: datetime.datetime, local_tz: datetime.tzinfo) -> _FormatOutcome:
    # Application-prefixed pipe format: [maintainerr] | 03/10/2026 16:00:33 [INFO] ...
    m_app_pipe = RE_APP_PIPE.match(content)
    if not m_app_pipe:
        return None
    result["app_name"] = m_app_pipe.group(1)
    result["timestamp"] = _parse_dmy_or_datetime(m_app_pipe.group(2), m_app_pipe.group(3), now, local_tz)
    rem = m_app_pipe.group(4)
    m_level = RE_BRACKETED_LEVEL.match(rem)
    if m_level and m_level.group(1).lower() in SEVERITY_NAME_MAP:
        result["severity"] = SEVERITY_NAME_MAP[m_level.group(1).lower()]
        result["message"] = m_level.group(2)
        return content, True
    result["message"] = rem
    return content, False


def _parse_logfmt(result: dict[str, Any], content: str, now: datetime.datetime, local_tz: datetime.tzinfo) -> _FormatOutcome:
    # Logfmt format: time="2026-10-03T14:56:31Z" level=info msg="..."
    m_logfmt = RE_LOGFMT.match(content)
    if not m_logfmt:
        return None
    result["timestamp"] = _parse_iso_or_datetime(m_logfmt.group(1), now, local_tz)
    rem = m_logfmt.group(2)
    explicit_severity = False
    m_level = RE_LOGFMT_LEVEL.search(rem)
    if m_level and m_level.group(1).lower() in SEVERITY_NAME_MAP:
        result["severity"] = SEVERITY_NAME_MAP[m_level.group(1).lower()]
        explicit_severity = True
    message = logfmt_message(rem)
    result["message"] = rem if message is None else message
    return content, explicit_severity


# Tried in this order; the first that recognises the text wins
_FORMAT_PARSERS = (
    _parse_rfc5424,
    _parse_rfc3164,
    _parse_bracketed_iso,
    _parse_iso,
    _parse_valkey,
    _parse_app_pipe,
    _parse_logfmt,
)


# These read an application's format from the start of the text, so the message they give is the payload
_APP_FORMAT_PARSERS = frozenset((_parse_valkey, _parse_app_pipe, _parse_logfmt))


def parse_syslog_message(
    data: bytes,
    source_ip: str,
    now: datetime.datetime | None = None,
    local_tz: datetime.tzinfo | None = None,
) -> dict[str, Any]:
    """
    Parse a raw syslog message (bytes) into a structured dict.
    """
    raw_str = data.decode("utf-8", errors="replace").strip("\r\n")
    # Cap the stored text before parsing. The parsed message is a slice of raw_str, or for a
    # bare logfmt line its tokens with some left out, so it inherits the cap (and the marker,
    # which stays last, when the tail was cut off).
    if len(raw_str) > MAX_MESSAGE_BYTES:
        raw_str = raw_str[: MAX_MESSAGE_BYTES - len(TRUNCATION_MARKER)] + TRUNCATION_MARKER
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    else:
        now = now.astimezone(datetime.timezone.utc)

    if local_tz is None:
        local_tz = _current_local_tz()

    now_iso = now.isoformat()
    result = {
        "timestamp": now_iso,
        "received_at": now_iso,
        "source_ip": source_ip,
        "source_alias": source_ip,
        "source_kind": KIND_SYSLOG,
        "app_name": "unknown",
        "facility": 1,
        "severity": 6,
        "message": raw_str,
        "raw": raw_str
    }

    content = raw_str
    has_pri = False
    pri_match = _RE_PRI.match(content)
    if pri_match:
        has_pri = True
        pri = int(pri_match.group(1))
        result["facility"] = pri // 8
        result["severity"] = pri % 8
        content = content[pri_match.end():]

    for format_parser in _FORMAT_PARSERS:
        outcome = format_parser(result, content, now, local_tz)
        if outcome is not None:
            content, explicit_severity = outcome
            break
    else:
        # Fallback: unparsed message without recognized timestamp
        format_parser = None
        result["message"] = content
        explicit_severity = False

    # The message keeps its text, and raw the whole name
    for field in ("hostname", "app_name"):
        if len(result.get(field, "")) > MAX_NAME_CHARS:
            result[field] = result[field][:MAX_NAME_CHARS]

    # The application's own timestamp and level inside the message, as the Docker collector strips them
    message = result["message"]
    header_sev = None
    if format_parser not in _APP_FORMAT_PARSERS:
        result["message"], header_sev = strip_message_header(message)

    # Content-based severity fallback inspection:
    # If PRI was missing or has a generic default/notice priority (>= 5),
    # inspect message content for explicit severity keywords (e.g. error, warn, panic)
    if (not has_pri and not explicit_severity) or result["severity"] >= 5:
        if header_sev is not None:
            content_sev = header_sev
        else:
            content_sev = detect_severity(message if not content.startswith(('time=', 'ts=')) else content)
        if not has_pri and not explicit_severity:
            result["severity"] = content_sev
        elif content_sev < result["severity"]:
            result["severity"] = content_sev

    return result


_active_caches: weakref.WeakSet["AliasCache"] = weakref.WeakSet()

def reload_active_alias_caches() -> None:
    """Reload all active in-memory alias caches immediately."""
    for cache in list(_active_caches):
        cache.load_aliases()


class AliasCache:
    """
    Preloaded in-memory alias cache. Bulk-loads all host_aliases from the database
    on startup, then refreshes every refresh_interval seconds via a background task.
    Lookups are zero-cost dict reads - no DB I/O per message.
    """

    def __init__(self, db_path: str | Path, refresh_interval: float = 60.0, preload: bool = True):
        self._db_path = Path(db_path)
        self._refresh_interval = refresh_interval
        self._aliases: dict[str, str] = {}
        # Client certificate names, lowercased, mapped to the alias of the host they name
        self._certificate_aliases: dict[str, str] = {}
        # Every name a configured host uses, lowercased (load_taken_host_names): a reported
        # HOSTNAME equal to one is never shown
        self._taken_names: frozenset[str] = frozenset()
        self._lock = threading.Lock()
        self._refresh_task: asyncio.Task | None = None
        if preload:
            self.load_aliases()
        _active_caches.add(self)

    def resolve(self, source_ip: str) -> str:
        """Look up source_ip in the preloaded alias map. O(1) dict lookup."""
        with self._lock:
            return self._aliases.get(source_ip, source_ip)

    def resolve_certificate(self, name: str) -> Optional[str]:
        """The alias of the host a client certificate name names (letter case ignored), or None."""
        with self._lock:
            return self._certificate_aliases.get(name.lower())

    def is_taken(self, name: str) -> bool:
        """True when a configured host already uses name (letter case ignored), see _taken_names."""
        with self._lock:
            return name.lower() in self._taken_names

    def load_aliases(self) -> None:
        """Synchronous: bulk-load all aliases from host_aliases, and the Docker host aliases."""
        new_aliases: dict[str, str] = {}
        new_certificates: dict[str, str] = {}
        new_taken: frozenset[str] = frozenset()
        try:
            conn = get_connection(self._db_path)
            try:
                cursor = conn.cursor()
                cursor.execute("SELECT ip, alias FROM host_aliases")
                for row in cursor.fetchall():
                    new_aliases[row[0]] = row[1]
                new_taken = load_taken_host_names(conn)
                cursor.execute(
                    "SELECT c.name, h.alias FROM syslog_host_certificates c JOIN syslog_hosts h ON h.id = c.host_id"
                )
                for name, alias in cursor.fetchall():
                    new_certificates[name.lower()] = alias
            finally:
                conn.close()
        except sqlite3.OperationalError:
            # Table might not exist yet during early startup
            pass
        except Exception as e:
            logger.error(f"Error loading alias cache: {e}")
            return  # Keep existing cache on error

        with self._lock:
            self._aliases = new_aliases
            self._certificate_aliases = new_certificates
            self._taken_names = new_taken

    async def start(self) -> None:
        """Start the periodic refresh background task. Safe to call again while running."""
        _active_caches.add(self)
        # Initial synchronous load
        await asyncio.to_thread(self.load_aliases)
        if self._refresh_task is None or self._refresh_task.done():
            self._refresh_task = asyncio.create_task(self._refresh_loop())

    async def stop(self) -> None:
        """Stop the periodic refresh task."""
        _active_caches.discard(self)

        if self._refresh_task:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except (asyncio.CancelledError, Exception):
                pass
            self._refresh_task = None

    async def _refresh_loop(self) -> None:
        """Background loop that reloads aliases every refresh_interval seconds."""
        while True:
            try:
                await asyncio.sleep(self._refresh_interval)
                await asyncio.to_thread(self.load_aliases)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error refreshing alias cache: {e}")


# Linux stores (and getsockopt reports) double the SO_RCVBUF value requested, keeping half for overhead.
_KERNEL_DOUBLES_RCVBUF = sys.platform.startswith("linux")


def configure_udp_receive_buffer(sock: Any, requested: int, quiet: bool = False) -> Optional[int]:
    """
    Ask for a `requested`-byte receive buffer on the UDP syslog socket (0 leaves the OS default),
    then log the size the kernel granted, with a hint when net.core.rmem_max capped it. `quiet`
    skips the log lines, for a second socket whose grant the first one's lines already report.
    Never raises; returns the granted size in the same units as `requested` (on Linux, half of
    what getsockopt reports), or None if it is unknown.
    """
    if sock is None:
        return None
    if requested > 0:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, requested)
        except (OSError, OverflowError, ValueError) as e:
            if not quiet:
                logger.warning(
                    f"Could not set the Syslog UDP receive buffer to {requested} bytes "
                    f"(SYSLOG_UDP_RECEIVE_BUFFER_BYTES): {e}"
                )
    try:
        granted = int(sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF))
    except (OSError, TypeError, ValueError) as e:
        if not quiet:
            logger.warning(f"Could not read the Syslog UDP receive buffer size: {e}")
        return None

    # Compare and report in the units the user set, not the doubled figure Linux reports
    size = granted // 2 if _KERNEL_DOUBLES_RCVBUF else granted

    if quiet:
        return size
    if requested <= 0:
        logger.info(f"Syslog UDP receive buffer: {size} bytes (OS default)")
        return size

    if size < requested:
        logger.warning(
            f"Syslog UDP receive buffer is {size} bytes, less than the {requested} bytes requested "
            f"(SYSLOG_UDP_RECEIVE_BUFFER_BYTES), because the kernel limit net.core.rmem_max is lower. "
            f"UDP syslog messages can be lost during bursts. To allow the full size, run "
            f"'sysctl -w net.core.rmem_max={requested}' on the host (put the setting in a file in "
            f"/etc/sysctl.d/ to keep it after a reboot), or set SYSLOG_UDP_RECEIVE_BUFFER_BYTES={size} "
            f"to use the current limit without this warning."
        )
    else:
        logger.info(f"Syslog UDP receive buffer: {size} bytes")
    return size


# Kernel UDP counters for this network namespace (Linux only): IPv4 in snmp, IPv6 in snmp6.
PROC_NET_SNMP_PATH = "/proc/net/snmp"
PROC_NET_SNMP6_PATH = "/proc/net/snmp6"

# RcvbufErrors (IPv4 and IPv6) when the syslog listener first started in this process; None until then.
_udp_receive_errors_baseline: Optional[int] = None


def read_udp_snmp_counters(path: str | Path | None = None) -> Optional[dict[str, int]]:
    """
    The `Udp:` counters from /proc/net/snmp (a header line, then a value line), by name.
    None when the file is missing or unreadable (such as on a system other than Linux) or malformed.
    """
    try:
        text = Path(path or PROC_NET_SNMP_PATH).read_text()
    except (OSError, ValueError):
        return None
    udp_lines = [line.split()[1:] for line in text.splitlines() if line.startswith("Udp:")]
    if len(udp_lines) < 2 or len(udp_lines[0]) != len(udp_lines[1]):
        return None
    try:
        return {name: int(value) for name, value in zip(udp_lines[0], udp_lines[1])}
    except ValueError:
        return None


def read_udp6_receive_buffer_errors(path: str | Path | None = None) -> Optional[int]:
    """
    Udp6RcvbufErrors from /proc/net/snmp6 (one `name value` pair per line), or None when the file
    or the counter is missing or unreadable (such as with IPv6 turned off in the kernel).
    """
    try:
        text = Path(path or PROC_NET_SNMP6_PATH).read_text()
    except (OSError, ValueError):
        return None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "Udp6RcvbufErrors":
            try:
                return int(parts[1])
            except ValueError:
                return None
    return None


def read_udp_receive_buffer_errors(
    path: str | Path | None = None, path6: str | Path | None = None
) -> Optional[int]:
    """
    UDP datagrams the kernel dropped because a socket receive buffer was full (RcvbufErrors), over
    IPv4 and IPv6 together, or None when the IPv4 counter is unknown. A missing IPv6 counter counts
    as 0, since a kernel without IPv6 has none.
    """
    counters = read_udp_snmp_counters(path)
    if counters is None:
        return None
    ipv4 = counters.get("RcvbufErrors")
    if ipv4 is None:
        return None
    return ipv4 + (read_udp6_receive_buffer_errors(path6) or 0)


def record_udp_receive_errors_baseline() -> None:
    """Remember the kernel counter when the syslog listener first starts; later restarts keep it."""
    global _udp_receive_errors_baseline
    if _udp_receive_errors_baseline is None:
        _udp_receive_errors_baseline = read_udp_receive_buffer_errors()


def get_udp_receive_errors() -> Optional[int]:
    """
    UDP datagrams dropped by the kernel because a receive buffer was full since the syslog
    listener started, or None when unknown (listener not started in this process, or the
    counter cannot be read). Counts every UDP socket in the network namespace, IPv4 and IPv6.
    """
    baseline = _udp_receive_errors_baseline
    if baseline is None:
        return None
    current = read_udp_receive_buffer_errors()
    if current is None:
        return None
    return max(0, current - baseline)


# How long stop() waits for the parse worker to finish the queued messages before cancelling it.
WORKER_DRAIN_TIMEOUT = 2.0
# The parse queue shared by the UDP listener and every TCP connection: at most this many frames
# or bytes. UDP datagrams beyond either limit are dropped and counted as lost.
PARSE_QUEUE_MAX_ITEMS = 10000
PARSE_QUEUE_MAX_BYTES = 16 * 1024 * 1024
# A TCP connection that adds to a queue holding this much stops reading (the sender waits), so
# TCP never takes the room UDP needs. Paused connections read again below the resume marks.
TCP_PAUSE_ITEMS = 2000
TCP_PAUSE_BYTES = 4 * 1024 * 1024
TCP_RESUME_ITEMS = 500
TCP_RESUME_BYTES = 1024 * 1024
# Frames parsed before the worker lets other tasks run (the ingest consumer, the API, the listeners),
# and the longest a slice runs: when the insert thread holds the interpreter, 500 frames can take
# tens of milliseconds, and every web request waits that long
PARSE_SLICE = 500
PARSE_SLICE_SECONDS = 0.005
# A full parse queue logs its first dropped datagram, then at most one line per this many seconds
# with the count since: a line per datagram would add a log storm of LogShed's own to the flood
UDP_DROP_WARNING_INTERVAL = 10.0


class SyslogParseQueue:
    """
    The frames received by the syslog listeners, waiting to be parsed, and the one worker that
    parses them. Parsing never waits, so more workers would add no concurrency.

    UDP cannot be paused, so a datagram that does not fit is dropped and counted as lost. A TCP
    frame always goes in; once the queue passes the TCP pause marks, the connection that added it
    stops reading until the worker has brought the queue down to the resume marks.
    """

    def __init__(
        self,
        assembler: KeyedMultilineAssembler,
        alias_cache: "AliasCache",
        max_items: int = PARSE_QUEUE_MAX_ITEMS,
        max_bytes: int = PARSE_QUEUE_MAX_BYTES,
    ):
        self.assembler = assembler
        self.alias_cache = alias_cache
        self.max_items = max_items
        self.max_bytes = max_bytes
        # (frame, source address, client certificate name or None)
        self._items: deque[tuple[bytes, str, Optional[str]]] = deque()
        self._bytes = 0
        # Paused TCP connections in the order they paused (a dict keeps that order)
        self._paused: dict["SyslogTCPProtocol", None] = {}
        self._worker: Optional[asyncio.Task] = None
        self._wakeup: Optional[asyncio.Future] = None
        self._closing = False
        self._close_task: Optional[asyncio.Task] = None
        # Datagrams dropped since the last warning, and when that warning was logged (None before the first)
        self._unlogged_drops = 0
        self._drop_warned_at: Optional[float] = None
        # Set when the ingest queue stayed full for INGEST_ROOM_WAIT: entries are lost until it has room again
        self._ingest_overflowing = False

    def qsize(self) -> int:
        return len(self._items)

    @property
    def queued_bytes(self) -> int:
        return self._bytes

    @property
    def paused_connections(self) -> int:
        return len(self._paused)

    def put_udp(self, data: bytes, source_ip: str) -> bool:
        """Queue a datagram, or drop and count it when the queue is full. Returns True if queued."""
        if len(self._items) >= self.max_items or self._bytes + len(data) > self.max_bytes:
            increment_dropped_count(1)
            self._unlogged_drops += 1
            # The first drop, or the first after a quiet interval, starts a new run of lines
            quiet = self._unlogged_drops == 1 and (
                self._drop_warned_at is None or time.monotonic() - self._drop_warned_at >= UDP_DROP_WARNING_INTERVAL
            )
            self._log_udp_drops(first=quiet)
            return False
        if self._unlogged_drops:
            self._log_udp_drops(first=False)
        self._put(data, source_ip, None)
        return True

    def _log_udp_drops(self, first: bool) -> None:
        """Log the datagrams dropped since the last line, at most once per UDP_DROP_WARNING_INTERVAL."""
        now = time.monotonic()
        if not first and now - self._drop_warned_at < UDP_DROP_WARNING_INTERVAL:
            return
        if first:
            logger.warning(
                f"Syslog parse queue full ({len(self._items)} messages, {self._bytes} bytes). UDP packet dropped; "
                f"further drops are counted in one line every {UDP_DROP_WARNING_INTERVAL:g} s."
            )
        else:
            count = self._unlogged_drops
            packets = "UDP packet" if count == 1 else "UDP packets"
            logger.warning(
                f"Syslog parse queue full: {count:,} more {packets} dropped in the last {now - self._drop_warned_at:.0f} s "
                f"({len(self._items)} messages, {self._bytes} bytes queued now)."
            )
        self._unlogged_drops = 0
        self._drop_warned_at = now

    def put_tcp(self, frame: bytes, source_ip: str, cert_name: Optional[str] = None) -> bool:
        """
        Queue a TCP frame, with the name in its connection's verified client certificate (TLS
        with a client CA only). It always fits; returns True once the queue has reached the TCP
        pause marks, so the connection stops framing and pauses.
        """
        self._put(frame, source_ip, cert_name)
        return len(self._items) >= TCP_PAUSE_ITEMS or self._bytes >= TCP_PAUSE_BYTES

    def _put(self, data: bytes, source_ip: str, cert_name: Optional[str]) -> None:
        self._items.append((data, source_ip, cert_name))
        self._bytes += len(data)
        wakeup = self._wakeup
        if wakeup is not None:
            self._wakeup = None
            if not wakeup.done():
                wakeup.set_result(None)
        elif self._worker is None and not self._closing:
            self._worker = asyncio.get_running_loop().create_task(self._run())

    def pause(self, proto: "SyslogTCPProtocol") -> None:
        """Pause a TCP connection until the queue is below the resume marks."""
        if proto not in self._paused:
            self._paused[proto] = None
            proto.pause_reading()

    def forget(self, proto: "SyslogTCPProtocol") -> None:
        """A closed connection is never resumed."""
        self._paused.pop(proto, None)

    def _resume_paused(self) -> None:
        """
        Below the resume marks, resume paused connections in the order they paused. Each first
        queues the rest of its last read, so once the queue is back at the pause marks the others
        stay paused and go first next time: every busy sender gets its turn, whatever order the
        sockets are read in.
        """
        if len(self._items) >= TCP_RESUME_ITEMS or self._bytes >= TCP_RESUME_BYTES:
            return
        paused = self._paused
        while paused:
            proto = next(iter(paused))
            del paused[proto]
            try:
                proto.resume_reading()
            except Exception as e:
                # One connection's bytes must not end the worker, which parses every sender's messages
                logger.error(f"Error resuming the syslog TCP connection from {proto.peername}: {e}. Closing it.")
                proto.abort()
            if len(self._items) >= TCP_PAUSE_ITEMS or self._bytes >= TCP_PAUSE_BYTES:
                break

    async def _wait_for_ingest_room(self) -> None:
        """
        On a full ingest queue, wait up to INGEST_ROOM_WAIT for room (TCP senders are paused
        meanwhile). If none comes, entries that do not fit are lost, and the worker waits again
        only once the ingest queue is below half full, so a long stall blocks senders once.
        """
        if ingest_room(INGEST_ROOM):
            if self._ingest_overflowing and ingest_room(get_queue().maxsize // 2):
                self._ingest_overflowing = False
            return
        if self._ingest_overflowing or self._closing:
            return
        if not await wait_for_ingest_room(INGEST_ROOM, INGEST_ROOM_WAIT):
            self._ingest_overflowing = True
            logger.warning(
                f"Ingest queue stayed full for {INGEST_ROOM_WAIT:g}s; syslog messages are lost until it has room again."
            )

    async def _run(self) -> None:
        """Parse until closed. Nothing replaces the worker, so an error is logged and it goes on."""
        while True:
            try:
                await self._parse_until_closed()
                return
            except Exception as e:
                logger.error(f"Error in syslog parse worker: {e}")
                await asyncio.sleep(0)

    async def _parse_until_closed(self) -> None:
        items = self._items
        loop = asyncio.get_running_loop()
        while True:
            if not items:
                if self._closing:
                    break
                self._wakeup = loop.create_future()
                await self._wakeup
                continue
            slice_end = time.perf_counter() + PARSE_SLICE_SECONDS
            for _ in range(PARSE_SLICE):
                if not items:
                    break
                data, source_ip, cert_name = items.popleft()
                self._bytes -= len(data)
                await self._wait_for_ingest_room()
                try:
                    await dispatch_syslog_message(data, source_ip, self.alias_cache, self.assembler, cert_name)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.error(f"Error in syslog parse worker: {e}")
                if time.perf_counter() >= slice_end:
                    break
            if self._paused:
                self._resume_paused()
            # Let the ingest consumer, the API and the listeners run between slices
            await asyncio.sleep(0)

    async def close(self) -> None:
        """
        Let the worker parse every frame already queued, then end it; after WORKER_DRAIN_TIMEOUT
        seconds it is cancelled and the rest discarded. The queue can be used again afterwards.
        Calls made while a close is running wait for that one.
        """
        if self._close_task is None:
            self._close_task = asyncio.get_running_loop().create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self) -> None:
        self._closing = True
        self._paused.clear()
        worker, self._worker = self._worker, None
        try:
            if worker is not None:
                wakeup, self._wakeup = self._wakeup, None
                if wakeup is not None and not wakeup.done():
                    wakeup.set_result(None)
                try:
                    await asyncio.wait_for(worker, timeout=WORKER_DRAIN_TIMEOUT)
                except asyncio.TimeoutError:
                    logger.warning(
                        f"Syslog parse worker did not finish within {WORKER_DRAIN_TIMEOUT}s; "
                        f"discarding {len(self._items)} queued messages."
                    )
                except Exception as e:
                    logger.error(f"Syslog parse worker failed while draining: {e}")
        finally:
            self._items.clear()
            self._bytes = 0
            self._wakeup = None
            self._closing = False
            self._ingest_overflowing = False
            self._close_task = None


def _is_ip_address(name: str) -> bool:
    """Whether name is an IPv4 or IPv6 address (most HOSTNAMEs fail the first check, cheaply)."""
    if not (name[0].isdigit() or ":" in name):
        return False
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def name_syslog_host(
    parsed: dict[str, Any], source_ip: str, alias_cache: "AliasCache", cert_name: Optional[str] = None
) -> None:
    """
    Set the host name of a parsed message, and keep the HOSTNAME its device sent as
    reported_host. An address with an alias is named by it, and the reported name is kept
    hidden (REPORTED_HIDDEN_KEY), to be shown again if the alias is deleted. An address with no
    alias is shown by the reported name (marked as self-reported) unless a configured host
    already uses that name, so a device cannot pose as another host; otherwise by its address.

    cert_name is the name in the connection's verified client certificate (mutual TLS only). A
    host alias naming that certificate wins over one naming the address. With neither, the
    certificate name takes the reported HOSTNAME's place, under the same rules. Either way it is
    kept as CERTIFICATE_NAME_KEY, for the certificate name's Last seen, and a certificate alias
    naming another host than the address does sets CERTIFICATE_ALIAS_KEY, so the address's Last
    seen leaves the entry out. In-memory lookups only.
    """
    if cert_name:
        parsed[CERTIFICATE_NAME_KEY] = cert_name
    source_alias = alias_cache.resolve_certificate(cert_name) if cert_name else None
    if source_alias is not None:
        if alias_cache.resolve(source_ip) != source_alias:
            parsed[CERTIFICATE_ALIAS_KEY] = True
    else:
        source_alias = alias_cache.resolve(source_ip)
        if (
            cert_name and source_alias == source_ip
            and not alias_cache.is_taken(cert_name) and not _is_ip_address(cert_name)
        ):
            parsed["reported_host"] = cert_name
            parsed["source_alias"] = cert_name
            return
    hostname = parsed.get("hostname")
    if hostname and hostname not in ("-", "unknown") and hostname != source_ip:
        parsed["reported_host"] = hostname
        if source_alias != source_ip:
            parsed[REPORTED_HIDDEN_KEY] = True
        # Another address is taken too: host filters by an alias also match its address
        elif not alias_cache.is_taken(hostname) and not _is_ip_address(hostname):
            source_alias = hostname
    parsed["source_alias"] = source_alias


def _stream_source(source_ip: str, cert_name: Optional[str]) -> str:
    """
    The source part of a multiline stream key: the address, and the certificate name of a mutual
    TLS sender, so two senders behind one address (NAT, a relay) never join each other's entries.
    An IPv6 address goes in brackets and the name's ':' and '%' are escaped, so the key's first
    ':' always ends the source part (2001:db8::1 never matches a key of 2001:db8::1:5).
    """
    source = f"[{source_ip}]" if ":" in source_ip else source_ip
    if not cert_name:
        return source
    return f"{source} {cert_name.lower().replace('%', '%25').replace(':', '%3A')}"


async def dispatch_syslog_message(
    data: bytes,
    source_ip: str,
    alias_cache: AliasCache,
    assembler: KeyedMultilineAssembler,
    cert_name: Optional[str] = None,
) -> None:
    """
    Shared dispatch logic for UDP and TCP syslog messages:
    parsing, alias lookup, continuation/multiline stream key resolution,
    and assembler feeding. cert_name: see name_syslog_host.
    """
    try:
        parsed = parse_syslog_message(data, source_ip)
        name_syslog_host(parsed, source_ip, alias_cache, cert_name)
        stream_key = f"{_stream_source(source_ip, cert_name)}:{parsed['app_name']}"

        if (
            parsed.get("app_name") in ("unknown", "-", "")
            or not parsed.get("app_name")
            or _RE_PYTHON_EXCEPTION.match(parsed.get("app_name", ""))
        ):
            active_key = assembler.get_active_stream_key_for_source(_stream_source(source_ip, cert_name))
            if active_key:
                check_text = parsed.get("message", "")
                raw_text = parsed.get("raw", "")
                message_continues = assembler.continues_stream(active_key, check_text)
                if message_continues or assembler.continues_stream(active_key, raw_text):
                    stream_key = active_key
                    if not message_continues:
                        parsed["message"] = raw_text
                    parent = assembler.get_stream_parent_entry(active_key)
                    if parent:
                        parsed["app_name"] = parent.get("app_name", parsed["app_name"])
                        if "hostname" in parent:
                            parsed["hostname"] = parent["hostname"]
                        if "source_alias" in parent:
                            parsed["source_alias"] = parent["source_alias"]
                        parsed.pop("reported_host", None)
                        parsed.pop(REPORTED_HIDDEN_KEY, None)
                        for key in ("reported_host", REPORTED_HIDDEN_KEY):
                            if key in parent:
                                parsed[key] = parent[key]

        await assembler.feed(stream_key, parsed)
    except Exception as e:
        logger.error(f"Error processing syslog message: {e}")


class SyslogUDPProtocol(asyncio.DatagramProtocol):
    def __init__(
        self,
        assembler: KeyedMultilineAssembler,
        alias_cache: AliasCache,
        max_queue_size: int = PARSE_QUEUE_MAX_ITEMS,
        on_lost: Optional[Callable[["SyslogUDPProtocol", Optional[Exception]], None]] = None,
        parse_queue: Optional[SyslogParseQueue] = None,
    ):
        self.assembler = assembler
        self.alias_cache = alias_cache
        self.transport = None
        # The server passes its shared queue; a protocol made on its own keeps one of its own
        self._owns_queue = parse_queue is None
        self.queue = parse_queue or SyslogParseQueue(assembler, alias_cache, max_items=max_queue_size)
        self.on_lost = on_lost
        self._stopping = False

    def connection_made(self, transport):
        self.transport = transport
        logger.debug(f"Syslog UDP socket open on {transport.get_extra_info('sockname')}")

    def connection_lost(self, exc):
        if self.on_lost:
            self.on_lost(self, exc)

    def datagram_received(self, data: bytes, addr: tuple[str, int]):
        if self._stopping:
            return
        self.queue.put_udp(data, addr[0])

    async def process_message(self, data: bytes, source_ip: str):
        await dispatch_syslog_message(data, source_ip, self.alias_cache, self.assembler)

    async def stop(self) -> None:
        """Stop receiving; a queue of its own is drained (the server drains the shared one)."""
        self._stopping = True
        if self.transport is not None:
            self.transport.close()
        if self._owns_queue:
            await self.queue.close()


MAX_TCP_BUFFER = 65536  # 64 KB limit to prevent unbounded memory growth / OOM DoS
# Far more digits than MAX_TCP_BUFFER has, so a sender that pads its lengths with zeros still works
MAX_FRAME_LENGTH_DIGITS = 20
MAX_TCP_CONNECTIONS = 250
MAX_TCP_CONNECTIONS_PER_IP = 20
TCP_INACTIVITY_TIMEOUT = 0.0


class SyslogTCPProtocol(asyncio.Protocol):
    def __init__(
        self,
        assembler: KeyedMultilineAssembler,
        alias_cache: AliasCache,
        on_close=None,
        inactivity_timeout: float = TCP_INACTIVITY_TIMEOUT,
        reject_on_connect: bool = False,
        admit: Optional[Callable[["SyslogTCPProtocol"], bool]] = None,
        parse_queue: Optional[SyslogParseQueue] = None,
    ):
        self.assembler = assembler
        self.alias_cache = alias_cache
        self.buffer = b""
        # Set by the first message that starts with a priority: from then on a NUL ends a message
        # too, as Python's SysLogHandler sends it. Before that it does not, so binary data (a TLS
        # hello sent to the plain port) is not cut into dozens of junk messages at its NULs
        self._nul_ends = False
        self.peername = None
        self._source_ip = "unknown"
        # The name in the verified client certificate of a mutual-TLS connection, else None
        self.cert_name: Optional[str] = None
        self.transport = None
        # The server passes its shared queue; a protocol made on its own keeps one of its own
        self._owns_queue = parse_queue is None
        self.queue = parse_queue or SyslogParseQueue(assembler, alias_cache)
        # Set while the parse queue is too full for this connection to read more
        self.paused = False
        self.on_close = on_close
        self.inactivity_timeout = inactivity_timeout
        self.reject_on_connect = reject_on_connect
        # Called once the peer address is known; returning False refuses the connection.
        self.admit = admit
        self._inactivity_handle: Optional[asyncio.TimerHandle] = None
        self._stopping = False
        # Set by connection_lost on a normal disconnect when the queue is its own: finishes the frames already queued.
        self.drain_task: Optional[asyncio.Task] = None

    @property
    def peer_ip(self) -> Optional[str]:
        return self.peername[0] if self.peername else None

    def _reset_inactivity_timer(self) -> None:
        if self._inactivity_handle:
            self._inactivity_handle.cancel()
            self._inactivity_handle = None
        if self.inactivity_timeout and self.inactivity_timeout > 0:
            try:
                loop = asyncio.get_running_loop()
                self._inactivity_handle = loop.call_later(
                    self.inactivity_timeout,
                    self._handle_inactivity_timeout,
                )
            except RuntimeError:
                pass

    def _handle_inactivity_timeout(self) -> None:
        logger.warning(
            f"Syslog TCP connection from {self.peername} timed out after {self.inactivity_timeout}s of inactivity. Closing."
        )
        if self.transport and not self.transport.is_closing():
            self.transport.close()

    def pause_reading(self) -> None:
        """Stop reading while the parse queue is full; the idle timeout waits too, as the silence is ours."""
        self.paused = True
        if self._inactivity_handle:
            self._inactivity_handle.cancel()
            self._inactivity_handle = None
        if self.transport is not None and not self.transport.is_closing():
            self.transport.pause_reading()

    def resume_reading(self) -> None:
        self.paused = False
        if self.transport is None or self.transport.is_closing():
            return
        # Frame the rest of the last read first; that can fill the queue and pause again
        if self.buffer:
            self._frame(self.buffer)
            # Framing can also close the connection (an overlong frame)
            if self.paused or self.transport.is_closing():
                return
        self.transport.resume_reading()
        self._reset_inactivity_timer()

    def abort(self) -> None:
        """Close at once and forget the unframed bytes, after an error in this connection."""
        self.buffer = b""
        if self.transport is not None:
            self.transport.abort()

    def connection_made(self, transport):
        self.transport = transport
        self.peername = transport.get_extra_info('peername')
        if self.peername:
            self._source_ip = self.peername[0]
        # Only a TLS listener with a client CA asks for (and verifies) a client certificate
        self.cert_name = certificate_name(transport.get_extra_info('peercert'))
        sock = transport.get_extra_info('socket')
        if sock is not None:
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            except Exception:
                pass
        if self.reject_on_connect:
            logger.warning(
                f"Syslog TCP connection limit reached. Rejecting connection from {self.peername}."
            )
            transport.close()
            return
        if self.admit is not None and not self.admit(self):
            transport.close()
            return
        self._reset_inactivity_timer()
        logger.debug(f"Syslog TCP connection from {self.peername}")

    def data_received(self, data: bytes):
        if self._stopping:
            return
        if not self.paused:
            self._reset_inactivity_timer()
        self._frame(self.buffer + data if self.buffer else data)

    def _frame(self, buffer: bytes, until_full: bool = True) -> None:
        """
        Queue every complete frame in buffer and keep the rest in self.buffer. With until_full,
        framing stops once the parse queue reaches the TCP pause marks: the connection pauses and
        the rest of the read waits in self.buffer, as bytes, until it resumes.
        """
        put = self.queue.put_tcp
        source_ip = self._source_ip
        cert_name = self.cert_name
        full = False
        # Frames are read by offset and the buffer is cut once at the end, so a chunk holding
        # many frames costs linear time instead of a copy of the rest per frame
        size = len(buffer)
        pos = 0
        # The next newline, looked up again only once framing has passed it, so a chunk of many
        # NUL-ended messages is not searched to its end for each of them
        newline = buffer.find(b"\n")
        while pos < size:
            # Skip carriage returns, newlines and NULs between frames
            if buffer[pos] in (13, 10, 0):
                pos += 1
                continue

            # RFC 6587 octet counting: <MSG-LEN> SP <MSG> (verifying priority header prefix)
            match = _RE_OCTET_COUNTED_FRAME.match(buffer, pos)
            if match:
                digits = match.group(1)
                header_len = len(digits) + 1
                # int() raises on thousands of digits, so a length that long is refused unread
                msg_len = int(digits) if len(digits) <= MAX_FRAME_LENGTH_DIGITS else None

                if msg_len is None or msg_len > MAX_TCP_BUFFER:
                    shown = f"of {len(digits)} digits" if msg_len is None else str(msg_len)
                    logger.warning(
                        f"Syslog TCP octet-counted frame length {shown} exceeds limit {MAX_TCP_BUFFER} from {self.peername}. Closing connection."
                    )
                    buffer, pos, size = b"", 0, 0
                    if self.transport:
                        self.transport.close()
                    break

                frame_end = pos + header_len + msg_len
                if size < frame_end:
                    # Incomplete frame; wait for subsequent chunks
                    break

                frame = buffer[pos + header_len:frame_end]
                pos = frame_end
                if frame and put(frame, source_ip, cert_name) and until_full:
                    full = True
                    break
            else:
                # Non-transparent framing: a newline ends the message, or a NUL (see _nul_ends)
                if 0 <= newline < pos:
                    newline = buffer.find(b"\n", pos)
                end = newline
                if not self._nul_ends and _RE_PRIORITY.match(buffer, pos):
                    self._nul_ends = True
                if self._nul_ends:
                    nul = buffer.find(b"\0", pos, newline if newline >= 0 else size)
                    if nul >= 0:
                        end = nul
                if end < 0:
                    # No end found and does not match octet framing; wait for more data
                    break
                line = buffer[pos:end].rstrip(b"\r")
                pos = end + 1
                if line and put(line, source_ip, cert_name) and until_full:
                    full = True
                    break

        self.buffer = buffer[pos:] if pos else buffer
        if full:
            # The rest may hold whole frames, so the unframed size limit does not apply yet
            self.queue.pause(self)
            return
        if len(self.buffer) > MAX_TCP_BUFFER:
            logger.warning(
                f"Syslog TCP buffer exceeded {MAX_TCP_BUFFER} bytes without frame boundary from {self.peername}. Closing connection."
            )
            self.buffer = b""
            if self.transport:
                self.transport.close()

    def _queue_rest(self) -> None:
        """
        On close: queue the whole frames still waiting in the buffer of a paused connection, then a
        last message sent without a newline. A length-counted frame that the close cut off is
        dropped with a warning, and binary data (NULs and no priority) without one.
        """
        if not self.buffer:
            return
        self._frame(self.buffer, until_full=False)
        rest, self.buffer = self.buffer.rstrip(b"\r"), b""
        if not rest:
            return
        cut = _RE_CUT_COUNTED_FRAME.match(rest)
        if cut:
            logger.warning(
                f"Syslog TCP connection from {self.peername} closed in the middle of a message: "
                f"received {len(rest) - len(cut.group(1)) - 1} of {cut.group(1).decode()} bytes. The message is dropped."
            )
        elif b"\0" in rest:
            logger.debug(f"Dropped {len(rest)} bytes of binary data left by {self.peername}")
        else:
            self.queue.put_tcp(rest, self._source_ip, self.cert_name)

    async def process_message(self, data: bytes, source_ip: str):
        await dispatch_syslog_message(data, source_ip, self.alias_cache, self.assembler, self.cert_name)

    def connection_lost(self, exc):
        if self._inactivity_handle:
            self._inactivity_handle.cancel()
            self._inactivity_handle = None
        logger.debug(f"Syslog TCP connection lost from {self.peername}")
        self._queue_rest()
        self.queue.forget(self)
        if not self._stopping:
            # A normal disconnect (during stop() the queue is drained there instead). Frames
            # already read stay queued and are parsed; a queue of its own is drained in a
            # background task, bounded by WORKER_DRAIN_TIMEOUT, so this callback does not block.
            self._stopping = True
            if self._owns_queue:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    pass
                else:
                    self.drain_task = loop.create_task(self.queue.close())
        if self.on_close:
            self.on_close(self)

    async def stop(self) -> None:
        """Close the connection; a queue of its own is drained (the server drains the shared one)."""
        self._stopping = True
        if self._inactivity_handle:
            self._inactivity_handle.cancel()
            self._inactivity_handle = None
        self._queue_rest()
        if self.transport is not None:
            self.transport.close()
        self.queue.forget(self)
        if self._owns_queue:
            await self.queue.close()



class SyslogServer:
    MAX_TCP_CONNECTIONS = MAX_TCP_CONNECTIONS

    def __init__(
        self,
        assembler: KeyedMultilineAssembler,
        db_path: str | Path,
        host: Optional[str] = None,
        port: int = 1514,
        max_tcp_connections: int = MAX_TCP_CONNECTIONS,
        tcp_inactivity_timeout: float = TCP_INACTIVITY_TIMEOUT,
        max_tcp_connections_per_ip: int = MAX_TCP_CONNECTIONS_PER_IP,
        tls_port: Optional[int] = None,
        tls_files: Optional[SyslogTLSFiles] = None,
    ):
        self.assembler = assembler
        self.db_path = db_path
        self.host = host
        self.port = port
        self.max_tcp_connections = max_tcp_connections
        self.tcp_inactivity_timeout = tcp_inactivity_timeout
        self.max_tcp_connections_per_ip = max(1, max_tcp_connections_per_ip)
        # One UDP endpoint and one TCP server per bound address: IPv4 first, then IPv6 when the
        # container has it. A host given to the constructor binds that one address only.
        self.udp_endpoints: list[tuple[asyncio.DatagramTransport, SyslogUDPProtocol]] = []
        self.tcp_servers: list[asyncio.Server] = []
        self.tcp_protocols: set[SyslogTCPProtocol] = set()
        # The TLS listener (RFC 5425): on only when certificate files are given. Its connections
        # share the TCP connection caps and the parse queue with the plain listener.
        self.tls_port = tls_port
        self.tls_state: Optional[SyslogTLSState] = SyslogTLSState(tls_files) if tls_files and tls_port is not None else None
        # The TLS listening sockets, their accept loops and the handshakes in progress
        self.tls_sockets: list[socket.socket] = []
        self._tls_tasks: set[asyncio.Task] = set()
        self._tls_accept_warned_at = float("-inf")
        self._tls_reload_task: Optional[asyncio.Task] = None
        self.alias_cache = AliasCache(db_path, preload=False)
        # One parse queue and worker for the UDP listener and every TCP connection
        self.parse_queue = SyslogParseQueue(assembler, self.alias_cache)
        # Set once by stop(); a stopped server never binds again.
        self._stopped = False
        # Resolved by stop() (normal end) or failed by an unexpected listener loss.
        self._run_future: Optional[asyncio.Future] = None

    @property
    def active_tcp_connections(self) -> int:
        return len(self.tcp_protocols)

    @property
    def udp_transport(self) -> Optional[asyncio.DatagramTransport]:
        """The first (IPv4) UDP transport, or None when not listening."""
        return self.udp_endpoints[0][0] if self.udp_endpoints else None

    @property
    def udp_protocol(self) -> Optional[SyslogUDPProtocol]:
        return self.udp_endpoints[0][1] if self.udp_endpoints else None

    @property
    def tcp_server(self) -> Optional[asyncio.Server]:
        """The first (IPv4) TCP server, or None when not listening."""
        return self.tcp_servers[0] if self.tcp_servers else None

    def update_limits(
        self,
        max_connections: Optional[int] = None,
        inactivity_timeout: Optional[float] = None,
        max_per_ip: Optional[int] = None,
    ) -> None:
        """
        Dynamically update the concurrent TCP connection limits (in total and from one source IP)
        and the client inactivity timeout. Live connections update their timers immediately; new
        connection ceilings apply to subsequent inbound sockets.
        """
        changed = False
        if max_connections is not None:
            new_max = max(1, max_connections)
            if new_max != self.max_tcp_connections:
                self.max_tcp_connections = new_max
                changed = True

        if max_per_ip is not None:
            new_per_ip = max(1, max_per_ip)
            if new_per_ip != self.max_tcp_connections_per_ip:
                self.max_tcp_connections_per_ip = new_per_ip
                changed = True

        if inactivity_timeout is not None:
            new_timeout = max(0.0, inactivity_timeout)
            if new_timeout != self.tcp_inactivity_timeout:
                self.tcp_inactivity_timeout = new_timeout
                for proto in list(self.tcp_protocols):
                    proto.inactivity_timeout = self.tcp_inactivity_timeout
                    proto._reset_inactivity_timer()
                changed = True

        if changed:
            logger.info(
                f"SyslogServer limits updated: max_tcp_connections={self.max_tcp_connections}, "
                f"max_tcp_connections_per_ip={self.max_tcp_connections_per_ip}, "
                f"tcp_inactivity_timeout={self.tcp_inactivity_timeout}s"
            )

    def _remove_tcp_protocol(self, proto: SyslogTCPProtocol) -> None:
        self.tcp_protocols.discard(proto)

    @property
    def tls_listening(self) -> bool:
        return bool(self.tls_sockets)

    def tls_snapshot(self) -> Optional[dict]:
        """The TLS listener's state for the health endpoint, or None when syslog over TLS is not configured."""
        if self.tls_state is None:
            return None
        return self.tls_state.snapshot(self.tls_bound_port)

    @property
    def tls_bound_port(self) -> Optional[int]:
        """The port the TLS listener is bound to, or None while it is off."""
        try:
            return self.tls_sockets[0].getsockname()[1] if self.tls_sockets else None
        except OSError:
            return None

    def _create_tcp_protocol(self) -> SyslogTCPProtocol:
        if len(self.tcp_protocols) >= self.max_tcp_connections:
            logger.warning(
                f"Syslog TCP connection limit reached ({self.max_tcp_connections}). Rejecting new connection."
            )
            return SyslogTCPProtocol(
                self.assembler,
                self.alias_cache,
                on_close=self._remove_tcp_protocol,
                reject_on_connect=True,
                parse_queue=self.parse_queue,
            )

        proto = SyslogTCPProtocol(
            self.assembler,
            self.alias_cache,
            on_close=self._remove_tcp_protocol,
            inactivity_timeout=self.tcp_inactivity_timeout,
            admit=self._admit_tcp_connection,
            parse_queue=self.parse_queue,
        )
        self.tcp_protocols.add(proto)
        return proto

    def _admit_tcp_connection(self, proto: SyslogTCPProtocol) -> bool:
        """Accept-time check once the peer address is known: refuse while stopping or over the per-IP cap."""
        if self._stopped:
            self.tcp_protocols.discard(proto)
            return False
        ip = proto.peer_ip
        if ip is None:
            return True
        others = [p.peer_ip for p in self.tcp_protocols if p is not proto and p.peer_ip is not None]
        if sum(1 for other in others if other == ip) >= self.max_tcp_connections_per_ip:
            self.tcp_protocols.discard(proto)
            logger.warning(
                f"Syslog TCP per-IP connection limit reached ({self.max_tcp_connections_per_ip}) "
                f"for {ip}. Rejecting new connection."
            )
            return False
        # An IPv6 sender can rotate addresses within its /64, so the /64 as a whole gets half the slots
        bucket = ip_bucket_key(ip)
        if bucket != ip:
            max_per_bucket = max(1, self.max_tcp_connections // 2)
            if sum(1 for other in others if ip_bucket_key(other) == bucket) >= max_per_bucket:
                self.tcp_protocols.discard(proto)
                logger.warning(
                    f"Syslog TCP per-/64 connection limit reached ({max_per_bucket}) "
                    f"for {ip} ({bucket}). Rejecting new connection."
                )
                return False
        return True

    def _on_udp_lost(self, proto: SyslogUDPProtocol, exc: Optional[Exception]) -> None:
        """A UDP listener closed by anything other than stop() fails the running start()."""
        if self._stopped or not any(proto is p for _, p in self.udp_endpoints):
            return
        fut = self._run_future
        if fut is not None and not fut.done():
            fut.set_exception(OSError(f"Syslog UDP listener closed unexpectedly: {exc}"))

    async def _close_listeners(self) -> None:
        """Close every listener and TCP connection, then drain the parse queue. Idempotent."""
        # Detach everything first, so a concurrent caller finds nothing left to close.
        tcp_servers, self.tcp_servers = self.tcp_servers, []
        tls_sockets, self.tls_sockets = self.tls_sockets, []
        tls_tasks = list(self._tls_tasks)
        self._tls_tasks.clear()
        if self._tls_reload_task is not None:
            tls_tasks.append(self._tls_reload_task)
            self._tls_reload_task = None
        for task in tls_tasks:
            task.cancel()
        for sock in tls_sockets:
            sock.close()
        if tls_tasks:
            await asyncio.gather(*tls_tasks, return_exceptions=True)
        udp_endpoints, self.udp_endpoints = self.udp_endpoints, []
        protocols = list(self.tcp_protocols)
        self.tcp_protocols.clear()

        for tcp_server in tcp_servers:
            tcp_server.close()  # stop accepting new connections
        for udp_transport, _ in udp_endpoints:
            udp_transport.close()

        closes: list[Any] = [proto.stop() for proto in protocols]
        closes.extend(udp_protocol.stop() for _, udp_protocol in udp_endpoints)
        if closes:
            await asyncio.gather(*closes, return_exceptions=True)
        # Bounded by WORKER_DRAIN_TIMEOUT
        await self.parse_queue.close()

        for tcp_server in tcp_servers:
            # Every client transport is closed above, so this returns once they detach.
            try:
                await asyncio.wait_for(tcp_server.wait_closed(), timeout=WORKER_DRAIN_TIMEOUT)
            except asyncio.TimeoutError:
                logger.warning("Syslog TCP server did not close all client connections in time.")

    async def _bind_udp(self, host: Optional[str], port: int, sock: Optional[socket.socket] = None) -> None:
        loop = asyncio.get_running_loop()
        udp_protocol = SyslogUDPProtocol(
            self.assembler, self.alias_cache, on_lost=self._on_udp_lost,
            parse_queue=self.parse_queue,
        )
        if sock is not None:
            try:
                transport, _ = await loop.create_datagram_endpoint(lambda: udp_protocol, sock=sock)
            except BaseException:
                sock.close()
                raise
        else:
            transport, _ = await loop.create_datagram_endpoint(lambda: udp_protocol, local_addr=(host, port))
        # Both sockets get the same buffer; the IPv4 one's lines report it, once per start
        quiet = bool(self.udp_endpoints)
        self.udp_endpoints.append((transport, udp_protocol))
        configure_udp_receive_buffer(
            transport.get_extra_info("socket"), get_syslog_udp_receive_buffer_bytes(), quiet=quiet
        )

    async def _bind_tcp(self, host: Optional[str], port: int, sock: Optional[socket.socket] = None) -> None:
        loop = asyncio.get_running_loop()
        if sock is not None:
            try:
                server = await loop.create_server(self._create_tcp_protocol, sock=sock)
            except BaseException:
                sock.close()
                raise
        else:
            server = await loop.create_server(self._create_tcp_protocol, host, port)
        self.tcp_servers.append(server)

    # Syslog over TLS. Connections are accepted here, not by create_server(ssl=...), so the
    # connection caps see each one, with its address, before any TLS work, and so a failed
    # handshake cannot hold a slot: with create_server(ssl=...) asyncio makes the protocol before
    # the handshake and tells it nothing when the handshake fails. Upgrading a plain connection
    # with loop.start_tls does not work either: under uvloop the first bytes (the ClientHello)
    # reach the plain protocol before it can stop reading. connect_accepted_socket wraps the
    # socket before anything is read and raises when the handshake fails or times out, so the
    # slot is freed here in every case.

    def _start_tls_accept(self, sock: socket.socket) -> None:
        sock.listen(100)
        sock.setblocking(False)
        self.tls_sockets.append(sock)
        self._track_tls_task(asyncio.get_running_loop().create_task(self._accept_tls(sock)))

    def _track_tls_task(self, task: asyncio.Task) -> None:
        self._tls_tasks.add(task)
        task.add_done_callback(self._tls_tasks.discard)

    async def _accept_tls(self, sock: socket.socket) -> None:
        loop = asyncio.get_running_loop()
        while True:
            try:
                conn, addr = await loop.sock_accept(sock)
            except asyncio.CancelledError:
                raise
            except ConnectionAbortedError:
                continue  # reset by the sender before accept, as asyncio's own servers ignore it
            except Exception as e:
                if sock.fileno() == -1:  # closed by stop()
                    return
                # Out of file descriptors, or something unexpected: keep the listener, warn once a minute
                now = time.monotonic()
                if now - self._tls_accept_warned_at >= TLS_ACCEPT_WARNING_INTERVAL:
                    self._tls_accept_warned_at = now
                    logger.warning(f"Syslog TLS listener could not accept a connection: {e!r}")
                await asyncio.sleep(TLS_ACCEPT_RETRY_DELAY)
                continue
            proto = self._create_tcp_protocol()
            proto.peername = addr
            proto._source_ip = addr[0]
            # _create_tcp_protocol and _admit_tcp_connection log a refusal
            if proto.reject_on_connect or not self._admit_tcp_connection(proto):
                conn.close()
                continue
            # Admitted now: connection_made after the handshake must not count it a second time
            proto.admit = None
            self._track_tls_task(loop.create_task(self._tls_handshake(conn, proto)))

    async def _tls_handshake(self, conn: socket.socket, proto: SyslogTCPProtocol) -> None:
        state = self.tls_state
        ctx = state.context if state is not None else None
        if ctx is None:
            self._remove_tcp_protocol(proto)
            conn.close()
            return
        try:
            await asyncio.get_running_loop().connect_accepted_socket(
                lambda: proto, conn, ssl=ctx, ssl_handshake_timeout=TLS_HANDSHAKE_TIMEOUT
            )
        except asyncio.CancelledError:
            self._remove_tcp_protocol(proto)
            conn.close()
            raise
        except Exception as exc:
            # The connection is closed and the protocol was never told: free its slot here
            self._remove_tcp_protocol(proto)
            conn.close()
            state.log_handshake_failure(proto.peer_ip, exc)

    async def _start_tls_listener(self) -> None:
        """
        Start the TLS listener, or, when its files cannot be loaded or its port bound, log why and
        keep trying every TLS_START_RETRY_INTERVAL seconds (a certificate sidecar may still be
        writing the files). Plain syslog runs on either way. stop() cancels the retries.
        """
        state = self.tls_state
        if state is None or self.tls_port is None or self._stopped:
            return
        error = await self._try_start_tls(state)
        if error is None:
            self._tls_reload_task = asyncio.get_running_loop().create_task(self._reload_tls_loop(state))
            return
        logger.error(f"{error} LogShed tries again every {TLS_START_RETRY_INTERVAL:.0f} seconds.")
        self._tls_reload_task = asyncio.get_running_loop().create_task(self._retry_tls_start(state, error))

    async def _retry_tls_start(self, state: SyslogTLSState, last_error: str) -> None:
        """
        Try to start the TLS listener again until it starts, then watch its files for renewals. Once
        it has been off for TLS_STILL_OFF_AFTER seconds, log that once (the alert preset's line).
        """
        loop = asyncio.get_running_loop()
        off_since = loop.time()
        still_off_logged = False
        while not self._stopped:
            await asyncio.sleep(TLS_START_RETRY_INTERVAL)
            if self._stopped:
                return
            error = await self._try_start_tls(state)
            if error is None:
                await self._reload_tls_loop(state)
                return
            if error != last_error:  # a new reason is worth a line; the same one every 30 s is not
                logger.error(f"{error} LogShed tries again every {TLS_START_RETRY_INTERVAL:.0f} seconds.")
                last_error = error
            if not still_off_logged and loop.time() - off_since >= TLS_STILL_OFF_AFTER:
                minutes = round(TLS_STILL_OFF_AFTER / 60)
                logger.error(error.replace("Syslog over TLS is off", f"Syslog over TLS is still off after {minutes} minutes", 1))
                still_off_logged = True

    async def _try_start_tls(self, state: SyslogTLSState) -> Optional[str]:
        """
        Load the certificate files and bind the TLS listener on IPv4 and, when the container has
        it, IPv6. Returns None once it listens, or why it could not.
        """
        try:
            await asyncio.to_thread(state.load)
        except Exception as e:
            return (
                f"Syslog over TLS is off: the certificate or key could not be loaded ({e}). "
                f"Check SYSLOG_TLS_CERT_FILE, SYSLOG_TLS_KEY_FILE and SYSLOG_TLS_CLIENT_CA_FILE."
            )
        if self._stopped:
            return None
        host = self.host or IPV4_ANY
        try:
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind((host, self.tls_port))
            except BaseException:
                sock.close()
                raise
        except OSError as e:
            state.record_error("listen", f"could not listen on {host}:{self.tls_port}: {e}")
            return f"Syslog over TLS is off: could not listen on {host}:{self.tls_port}: {e}."
        self._start_tls_accept(sock)
        port = sock.getsockname()[1]
        addresses = f"{host}:{port}"
        if self.host is None and not self._stopped:
            try:
                sock6 = make_ipv6_only_socket(socket.SOCK_STREAM, port)
            except OSError as e:
                if not ipv6_unavailable(e):
                    logger.warning(f"Syslog over TLS is listening on IPv4 only: [::]:{port} failed: {e}")
            else:
                self._start_tls_accept(sock6)
                addresses += f" and [{IPV6_ANY}]:{port}"
        client_note = (
            "client certificates required" if state.files.client_ca_file else "any client may send"
        )
        logger.info(f"Started Syslog TLS server on {addresses} ({client_note})")
        return None

    async def _reload_tls_loop(self, state: SyslogTLSState) -> None:
        """
        Pick up renewed certificate files without a restart, checked off the event loop, and log the
        daily expiry warning (checked right after the start and after each check of the files).
        """
        while True:
            state.warn_if_expiring()
            await asyncio.sleep(CERT_RELOAD_INTERVAL)
            try:
                await asyncio.to_thread(state.reload_if_changed)
            except Exception as e:
                logger.error(f"Could not check the syslog TLS certificate files: {e}")

    async def _bind_ipv6(self, udp_port: int, tcp_port: int) -> bool:
        """
        Bind the IPv6 UDP and TCP listeners beside the IPv4 ones. Returns False, after one warning,
        when the container has no IPv6 or the port is taken on IPv6 alone (syslog then runs on
        IPv4, as before IPv6 was added); any other failure raises.
        """
        udp_sock = None
        try:
            udp_sock = make_ipv6_only_socket(socket.SOCK_DGRAM, udp_port)
            tcp_sock = make_ipv6_only_socket(socket.SOCK_STREAM, tcp_port)
        except OSError as e:
            if udp_sock is not None:
                udp_sock.close()
            if ipv6_unavailable(e):
                logger.warning(
                    f"Syslog is listening on IPv4 only: IPv6 is not available in this container ({e}). "
                    f"To receive syslog over IPv6, give the container's network IPv6."
                )
                return False
            if e.errno == errno.EADDRINUSE:
                logger.warning(
                    f"Syslog is listening on IPv4 only: port {self.port} is already in use on IPv6 ({e}). "
                    f"Stop whatever holds [::]:{self.port}, then restart LogShed to receive syslog over IPv6."
                )
                return False
            logger.error(f"Failed to start Syslog server on [::]:{self.port}: {e}")
            raise
        try:
            await self._bind_udp(None, udp_port, sock=udp_sock)
        except BaseException:
            tcp_sock.close()
            raise
        await self._bind_tcp(None, tcp_port, sock=tcp_sock)
        return True

    async def start(self) -> None:
        """
        Start the alias cache refresh, bind the UDP and TCP listeners, then run until stop().

        With no host given, both listeners bind every IPv4 address and, when the container has
        IPv6, every IPv6 address on separate IPv6-only sockets, so IPv4 senders keep arriving as
        plain IPv4 addresses. A bind failure (such as the port being in use) raises after closing
        whatever was bound, so the worker supervisor retries with backoff; a container without
        IPv6 runs on IPv4 only. An unexpected loss of a UDP listener also raises. A normal return
        means stop() was called.
        """
        if self._stopped:
            return
        loop = asyncio.get_running_loop()

        # Pre-load aliases before starting listeners (no-op restart while already running)
        await self.alias_cache.start()
        if self._stopped:  # stop() ran during the alias load
            await self.alias_cache.stop()
            return

        host = self.host or IPV4_ANY
        self._run_future = loop.create_future()
        try:
            try:
                await self._bind_udp(host, self.port)
            except Exception as e:
                logger.error(f"Failed to start Syslog UDP server on {host}:{self.port}: {e}")
                raise
            record_udp_receive_errors_baseline()
            try:
                await self._bind_tcp(host, self.port)
            except Exception as e:
                logger.error(f"Failed to start Syslog TCP server on {host}:{self.port}: {e}")
                raise

            addresses = f"{host}:{self.port}"
            if self.host is None and not self._stopped:  # stop() may have run during the TCP bind
                # Port 0 (tests) lets the OS choose: IPv6 takes the ports IPv4 got.
                udp_port = self.udp_transport.get_extra_info("sockname")[1]
                tcp_port = self.tcp_server.sockets[0].getsockname()[1]
                if await self._bind_ipv6(udp_port, tcp_port):
                    addresses += f" and [{IPV6_ANY}]:{self.port}"
            logger.info(f"Started Syslog UDP and TCP servers on {addresses}")
            await self._start_tls_listener()

            if not self._stopped:  # stop() may have run while a bind was in progress
                await self._run_future
        finally:
            self._run_future = None
            await self._close_listeners()

    async def stop(self) -> None:
        """Stop for good: end start(), close listeners and connections after draining, stop alias refresh."""
        self._stopped = True
        fut = self._run_future
        if fut is not None and not fut.done():
            fut.set_result(None)

        await self._close_listeners()
        await self.alias_cache.stop()

        logger.info("Syslog servers stopped")
