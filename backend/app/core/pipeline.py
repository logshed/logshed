"""
Core log ingestion pipeline components for LogShed.
Provides the shared queue, multiline assembly, and SQLite batch consumer.
"""

import asyncio
import datetime
import functools
import logging
import re
import sqlite3
import threading
import time
import traceback
from typing import Any, Optional, Union
from pathlib import Path
from collections import deque

from app.core.day_files import KIND_INTERNAL
from app.core.utils import BRACKETED_LEVELS, SEVERITY_NAME_MAP
from app.services import log_store
from app.services.source_activity import get_source_activity


logger = logging.getLogger(__name__)


# Key set on internal log entries that alert rules must not evaluate. The entries are still stored.
SKIP_ALERT_RULES_KEY = "_skip_alert_rules"

# Longest message or raw text (in characters) stored for a single log entry from any source.
MAX_MESSAGE_BYTES = 65536

# Longest host or app name (in characters) taken from a syslog message or an HTTP ingest entry.
# Names are kept in memory and in tables of their own, so a longer one costs more than its log.
MAX_NAME_CHARS = 255

# How far ahead of the received time a log timestamp may be. Later timestamps are replaced with
# the received time. Shared by HTTP ingest, the syslog parser and the QueueConsumer clamp.
MAX_FUTURE_TIMESTAMP_SKEW_SECONDS = 300


class InternalLogHandler(logging.Handler):
    """
    Python logging handler that captures internal application logs
    and feeds them directly into the LogShed ingestion pipeline.
    Ignores noisy HTTP access logs, SSE broadcast tasks, and ingestion pipeline internals
    to prevent self-referential loops, and marks alerting and AI logs so alert rules skip them.
    """
    IGNORED_LOGGERS = {
        # Never reach this handler (it is attached to the "app" logger only); kept as a guard
        # in case it is ever attached higher up, as they would flood the log table.
        "uvicorn.access",
        "httpcore",
        "httpx",
        "asyncio",
        # The handler feeds the pipeline and every stored log is broadcast over SSE,
        # so logging from either would feed back into itself.
        "app.core.pipeline",
        "app.core.sse",
        # Runs at startup before the handler is attached; also keeps schema upgrades out of the log table.
        "app.core.migrations",
    }

    # Stored, but skipped by alert rules: a rule matching these logs could fire alerts,
    # notifications or AI enrichment that log again and re-trigger the same rule.
    ALERT_EXEMPT_LOGGERS = {
        "app.services.alert_evaluator",
        "app.services.silence_watcher",
        "app.services.notifier",
        "app.services.ai_engine",
        "app.services.ai_service",
    }

    def __init__(
        self,
        level: Optional[Union[int, str]] = None,
        alias_cache: Optional[Any] = None,
    ):
        super().__init__()
        self._thread_local = threading.local()
        self._is_disabled = False
        self.alias_cache = alias_cache
        # The event loop that owns the queue; records from any other thread are handed to it.
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self.bind_running_loop()
        if level is not None:
            self.set_internal_level(level)
        else:
            from app.core.config import get_internal_log_level
            configured_level = get_internal_log_level()
            if configured_level is None:
                self._is_disabled = True
            else:
                self.setLevel(configured_level)

    def bind_running_loop(self) -> None:
        """Remember the calling thread's running event loop, if it has one, as the queue's loop."""
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            pass

    def set_alias_cache(self, alias_cache: Optional[Any]) -> None:
        """Dynamically attach or update the shared AliasCache."""
        self.alias_cache = alias_cache

    def set_internal_level(self, level: Optional[Union[int, str]]) -> None:
        """
        Dynamically update the internal log handler filter level.
        Accepts integer logging levels, string level names ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'),
        or 'DISABLED' / 'OFF' / 'NONE' / None to disable internal log emission.
        """
        if level is None:
            self._is_disabled = True
            return

        from app.core.config import parse_internal_log_level
        parsed = parse_internal_log_level(level)
        if parsed is None:
            self._is_disabled = True
        else:
            self._is_disabled = False
            self.setLevel(parsed)

    @property
    def is_disabled(self) -> bool:
        """True if internal log emission is disabled."""
        return self._is_disabled

    @staticmethod
    def _matches_logger(name: str, loggers: set[str]) -> bool:
        """True if name is one of the loggers or a child of one."""
        return name in loggers or any(name.startswith(f"{parent}.") for parent in loggers)

    def _is_alert_exempt(self, name: str) -> bool:
        """True if records from this logger must be stored without alert rule evaluation."""
        return self._matches_logger(name, self.ALERT_EXEMPT_LOGGERS)

    def emit(self, record: logging.LogRecord) -> None:
        if self._is_disabled:
            return

        if self._matches_logger(record.name, self.IGNORED_LOGGERS):
            return

        # Check handler level filter (in case emit() is called directly or via custom handler dispatch)
        if self.level and record.levelno < self.level:
            return

        # Re-entrancy guard to prevent recursive logging loops on the same thread
        if getattr(self._thread_local, "in_emit", False):
            return
        self._thread_local.in_emit = True
        try:
            # Map Python log levels to RFC 5424 severity (0-7)
            if record.levelno >= logging.CRITICAL:
                severity = 2
            elif record.levelno >= logging.ERROR:
                severity = 3
            elif record.levelno >= logging.WARNING:
                severity = 4
            elif record.levelno >= logging.INFO:
                severity = 6
            else:
                severity = 7

            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + "".join(traceback.format_exception(*record.exc_info))

            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            app_subname = record.name.split(".")[-1] if "." in record.name else record.name

            source_ip = "127.0.0.1"
            source_alias = "logshed"
            if self.alias_cache is not None:
                resolved_ip = self.alias_cache.resolve(source_ip)
                resolved_name = self.alias_cache.resolve("logshed")
                if resolved_ip != source_ip:
                    source_alias = resolved_ip
                elif resolved_name != "logshed":
                    source_alias = resolved_name
            else:
                try:
                    from app.collectors.syslog import _active_caches
                    for cache in list(_active_caches):
                        resolved_ip = cache.resolve(source_ip)
                        resolved_name = cache.resolve("logshed")
                        if resolved_ip != source_ip:
                            source_alias = resolved_ip
                            break
                        elif resolved_name != "logshed":
                            source_alias = resolved_name
                            break
                except Exception:
                    pass

            log_entry = {
                "timestamp": now_iso,
                "received_at": now_iso,
                "source_ip": source_ip,
                "source_alias": source_alias,
                "source_kind": KIND_INTERNAL,
                "app_name": app_subname,
                "facility": 1,
                "severity": severity,
                "message": msg,
                "raw": f"[{now_iso}] [{record.name}] [{record.levelname}] {msg}",
            }
            if self._is_alert_exempt(record.name):
                log_entry[SKIP_ALERT_RULES_KEY] = True

            if should_discard(log_entry):
                return

            # enqueue_entry counts a full queue as a drop; anything else is logged at debug level
            # (this module's logger is in IGNORED_LOGGERS, so it cannot loop back here).
            def _enqueue(entry: dict) -> None:
                try:
                    enqueue_entry(entry)
                except Exception as e:
                    logger.debug("Internal log entry could not be queued: %s", e)

            # asyncio.Queue is not thread-safe: from a worker thread (asyncio.to_thread has no
            # running loop) the record goes through the queue's loop. Direct only on that loop's
            # own thread, or when no loop is known (tests, CLI).
            try:
                loop = self._loop
                if loop is None or loop.is_closed():
                    _enqueue(log_entry)
                else:
                    try:
                        running = asyncio.get_running_loop()
                    except RuntimeError:
                        running = None
                    if running is loop:
                        _enqueue(log_entry)
                    else:
                        loop.call_soon_threadsafe(_enqueue, log_entry)
            except Exception as e:
                logger.debug("Internal log entry could not be scheduled: %s", e)
        finally:
            self._thread_local.in_emit = False

# Module-level shared state
_log_queue: Optional[asyncio.Queue] = None
_dropped_logs_total: int = 0
_dropped_logs_lock = threading.Lock()
_dropped_by_filter_total: int = 0
_dropped_by_filter_lock = threading.Lock()
# Received logs the database refused (a row or, at shutdown, a whole batch): not in dropped_logs
_store_failed_total: int = 0
_store_failed_lock = threading.Lock()
_QUEUE_MAXSIZE = 10000
# When the ingest queue is full, a producer that can wait does so this long before its entries are lost
INGEST_ROOM_WAIT = 2.0
# Free places the syslog parse worker waits for: one message can complete up to two entries
INGEST_ROOM = 2

# Clear while the QueueConsumer stores a batch (waiting for the write lock or holding it). Long
# deletes and prunes commit in chunks and wait on it between chunks: without that, their next
# chunk usually takes the lock again before the consumer's busy handler retries, the consumer
# waits for seconds, and the queue fills until logs are lost.
_ingest_write_idle = threading.Event()
_ingest_write_idle.set()
# Longest wait for one consumer write, so a stuck writer cannot stall a delete
INGEST_TURN_TIMEOUT = 1.0


def wait_for_ingest_write() -> None:
    """Between two chunks of a long write: let a waiting ingest batch store first."""
    _ingest_write_idle.wait(INGEST_TURN_TIMEOUT)


def _replace_entry_surrogates(entry: dict) -> None:
    """Put U+FFFD in place of lone surrogates in an entry's text, so SQLite can store it."""
    for key, value in entry.items():
        if isinstance(value, str):
            entry[key] = replace_surrogates(value)


def _takes_ingest_turn(fn):
    """Mark the ingest write as pending while the decorated method runs (in a worker thread)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        _ingest_write_idle.clear()
        try:
            return fn(*args, **kwargs)
        finally:
            _ingest_write_idle.set()
    return wrapper


class _IngestQueue(asyncio.Queue):
    """The shared ingest queue. A producer that can wait waits on it for free room (see wait_for_ingest_room)."""

    def _init(self, maxsize: int) -> None:
        super()._init(maxsize)
        # (future, free places it waits for), resolved when the consumer takes enough entries
        self._room_waiters: list[tuple[asyncio.Future, int]] = []

    def _get(self):
        item = super()._get()
        if self._room_waiters:
            free = self.maxsize - self.qsize()
            for fut, room in self._room_waiters:
                if free >= room and not fut.done():
                    fut.set_result(None)
        return item


def get_queue() -> asyncio.Queue:
    """Returns the singleton log queue, creating it if needed."""
    global _log_queue
    if _log_queue is None:
        _log_queue = _IngestQueue(maxsize=_QUEUE_MAXSIZE)
    return _log_queue


def ingest_room(room: int) -> bool:
    """True when the ingest queue has at least `room` free places (always, for an unbounded queue)."""
    queue = get_queue()
    return queue.maxsize <= 0 or queue.maxsize - queue.qsize() >= room


async def wait_for_ingest_room(room: int, timeout: float) -> bool:
    """
    Wait up to `timeout` seconds until the ingest queue has `room` free places. Wakes as soon as
    the consumer takes enough entries. Returns False if the time ran out first.
    """
    if ingest_room(room):
        return True
    queue = get_queue()
    loop = asyncio.get_running_loop()
    if not isinstance(queue, _IngestQueue):
        # A plain queue put in place by a test: check again every few milliseconds
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            await asyncio.sleep(0.005)
            if ingest_room(room):
                return True
        return False
    deadline = loop.time() + timeout
    while True:
        waiter = (loop.create_future(), room)
        queue._room_waiters.append(waiter)
        try:
            await asyncio.wait_for(waiter[0], deadline - loop.time())
        except asyncio.TimeoutError:
            return ingest_room(room)
        finally:
            queue._room_waiters.remove(waiter)
        # Another producer may have taken the room between the wake-up and now
        if ingest_room(room):
            return True

def increment_dropped_count(amount: int = 1) -> None:
    """Thread-safe increment of the dropped logs counter."""
    global _dropped_logs_total
    with _dropped_logs_lock:
        _dropped_logs_total += amount

def get_dropped_count() -> int:
    """Returns the total number of logs dropped due to queue overflow."""
    with _dropped_logs_lock:
        return _dropped_logs_total

def increment_store_failed_count(amount: int) -> None:
    """Thread-safe increment of the count of received logs that could not be stored."""
    global _store_failed_total
    with _store_failed_lock:
        _store_failed_total += amount

def get_store_failed_count() -> int:
    """Returns the total number of received logs that could not be stored."""
    with _store_failed_lock:
        return _store_failed_total

def increment_dropped_by_filter_count(amount: int = 1) -> None:
    """Thread-safe increment of the filtered drop counter."""
    global _dropped_by_filter_total
    with _dropped_by_filter_lock:
        _dropped_by_filter_total += amount

def get_dropped_by_filter_count() -> int:
    """Returns the total number of logs discarded by drop rules."""
    with _dropped_by_filter_lock:
        return _dropped_by_filter_total


def should_discard(entry: dict) -> bool:
    """
    Apply the severity rules, then the drop rules, to a complete log entry. A severity rule changes
    entry["severity"] in place first, so drop thresholds, alerts and storage all see the new value.
    Returns True (and counts the drop) when the entry must not be stored.
    """
    from app.services.drop_filter import get_drop_filter
    from app.services.severity_rules import get_severity_filter
    get_severity_filter().apply(entry)
    if get_drop_filter().should_drop(
        entry.get("source_alias"),
        entry.get("source_ip"),
        entry.get("app_name"),
        entry.get("message", ""),
        severity=entry.get("severity"),
    ) is not None:
        increment_dropped_by_filter_count(1)
        # The source still sent it: "last seen" answers whether a device is sending
        get_source_activity().note((entry,))
        return True

    return False


def enqueue_entry(entry: dict) -> bool:
    """Put an entry on the shared queue without waiting. A full queue counts as a drop; returns False then."""
    try:
        get_queue().put_nowait(entry)
    except asyncio.QueueFull:
        increment_dropped_count(1)
        # The source still sent it, so it is not quiet (quiet-source alert rules read this)
        get_source_activity().note((entry,))
        return False
    return True


def filter_and_enqueue(entry: dict) -> bool:
    """
    Single path from a complete log entry to the shared queue: drop rules, then a non-blocking
    enqueue. Returns True if the entry was queued.
    """
    if should_discard(entry):
        return False
    return enqueue_entry(entry)


class IngestionRateTracker:
    """
    Thread-safe throughput counter calculating instantaneous ingestion rate
    (logs per second) over a rolling window (default 5.0 seconds).
    """
    def __init__(self, window_seconds: float = 5.0):
        self._window = window_seconds
        self._samples: deque[tuple[float, int]] = deque()
        self._lock = threading.Lock()

    def record(self, count: int = 1) -> None:
        """Record ingested log count at current monotonic timestamp."""
        now = time.monotonic()
        with self._lock:
            self._samples.append((now, count))
            self._prune(now)

    def get_rate(self) -> float:
        """Calculate logs per second over the rolling window."""
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            total = sum(c for _, c in self._samples)
            return round(total / self._window, 2)

    def _prune(self, now: float) -> None:
        cutoff = now - self._window
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    def reset(self) -> None:
        """Clear all recorded samples."""
        with self._lock:
            self._samples.clear()


_rate_tracker = IngestionRateTracker(window_seconds=5.0)


def record_ingest(count: int = 1) -> None:
    """Thread-safe recording of ingested logs."""
    _rate_tracker.record(count)


def get_ingest_rate() -> float:
    """Returns the instantaneous ingestion rate (logs/sec) over the rolling 5-second window."""
    return _rate_tracker.get_rate()


def reset_ingest_rate() -> None:
    """Resets the ingestion rate tracker (useful for tests)."""
    _rate_tracker.reset()


# A title or link sequence (\x1b]) is read up to the next escape at most, as terminals do, so a line
# of many unfinished ones does not take quadratic time
_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b\n]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_log_text(text: str) -> str:
    """Strip ANSI color/formatting codes and non-printable control characters."""
    # Most lines hold neither: an escape (\x1b) and the stripped controls are all non-printable
    if not text or text.isprintable():
        return text
    if "\x1b" in text:
        text = _ANSI_ESCAPE_RE.sub("", text)
    return _CONTROL_CHARS_RE.sub("", text)


_SURROGATES_RE = re.compile("[\ud800-\udfff]")


def replace_surrogates(text: str) -> str:
    """
    Replace lone surrogates with U+FFFD. JSON escapes such as "\\ud800" decode to them, and SQLite
    refuses to store a string that holds one.
    """
    if not text:
        return text
    return _SURROGATES_RE.sub("\ufffd", text)


_RE_KV = re.compile(r"""\b(?:level|lvl|severity)\s*=\s*["']?([a-zA-Z]+)["']?""")
_RE_JSON = re.compile(r"""["'](?:level|severity)["']\s*:\s*["']([a-zA-Z]+)["']""")
_RE_BRACKET = re.compile(r"""\[\s*([a-zA-Z]+)\s*\]""")
_RE_COLON = re.compile(r"""(?:^|[\s\]])([a-zA-Z]+):(?:\s|$)""")
# A level after a spaced colon, as Bazarr writes it: "root (150e17048b30) :  INFO (upgrade:39) - ...".
# The " - " after it is needed, so "Log level : DEBUG" or "Notify on : ERROR" is no level
_RE_SPACED_COLON = re.compile(r"""\s:\s+([A-Z]+)\s+(?:\([^)]*\)\s+)?-\s""")
_RE_AFTER_TS = re.compile(
    r"""^(?:[0-9T:.,Z+-]{8,}|\w{3}\s+\d+\s+[0-9:]{8})(?:\s+[0-9:.,Z+-]+)?(?:\s+(?:UTC|GMT|CET|EET|WET|MSK|[A-Z]{1,2}[SD]T))?\s+\[?([a-zA-Z]+)\]?\b"""
)


# detect_severity reads the first _SEVERITY_HEADER_CHARS of the cleaned line. A longer line is
# cleaned only up to _SEVERITY_CLEAN_CHARS when that gives the same start.
_SEVERITY_HEADER_CHARS = 200
_SEVERITY_CLEAN_CHARS = 1024


def detect_severity(raw_line: str) -> int:
    """
    Detect log severity from line content, falling back to RFC Info (severity 6).
    Inspects common log formats (logfmt, JSON, brackets, prefix: colon, timestamps)
    without misinterpreting informational messages emitted on Docker stderr.
    """
    clean = None
    # An escape sequence can run past the cut, so only a head without one cleans like the whole line,
    # and only when enough text is left that the end of the line cannot change the start
    if len(raw_line) > _SEVERITY_CLEAN_CHARS and "\x1b" not in raw_line[:_SEVERITY_CLEAN_CHARS]:
        clean = clean_log_text(raw_line[:_SEVERITY_CLEAN_CHARS]).strip()
        if len(clean) <= _SEVERITY_HEADER_CHARS:
            clean = None
    if clean is None:
        clean = clean_log_text(raw_line).strip()
    if not clean:
        return 6

    if clean.startswith("Traceback (most recent call last):") or clean.startswith("Exception:"):
        return 3
    if clean.startswith("panic:"):
        return 2

    header = clean[:_SEVERITY_HEADER_CHARS]

    # Each pattern needs its literal text in the header, so the others are skipped
    has_key = "level" in header or "lvl" in header or "severity" in header
    has_colon = ":" in header
    for regex, applies, levels in (
        (_RE_KV, has_key, SEVERITY_NAME_MAP),
        (_RE_JSON, has_key, SEVERITY_NAME_MAP),
        (_RE_BRACKET, "[" in header, BRACKETED_LEVELS),
        (_RE_COLON, has_colon, SEVERITY_NAME_MAP),
        (_RE_SPACED_COLON, has_colon and " : " in header, SEVERITY_NAME_MAP),
        (_RE_AFTER_TS, True, SEVERITY_NAME_MAP),
    ):
        if not applies:
            continue
        for m in regex.finditer(header):
            lvl = m.group(1).lower()
            if lvl in levels:
                return levels[lvl]

    return 6


# The text after the colon starts at a non-space, so a long run of spaces is read once
_RE_PYTHON_EXCEPTION = re.compile(
    r"^(?:[a-zA-Z_]\w*\.)*[a-zA-Z_]\w*(?:Error|Exception|Warning|Interrupt|Exit|Fault|Notice|Iteration)(?::\s*(?:\S.*)?)?$"
)
_CHAINED_EXCEPTION_PHRASES = (
    "during handling of the above exception",
    "the above exception was the direct cause",
    "exception group traceback",
)


_RE_TRACEBACK_EXCEPTION_LINE = re.compile(r"^([a-zA-Z_][a-zA-Z0-9_.]*):(?:\s|$)")


def _traceback_markers(text: str) -> tuple[bool, bool]:
    """
    What _continues_entry needs to know about the text buffered so far: whether it mentions
    "traceback", and whether it holds a Python traceback header or frame (`File "`).
    """
    lower = text.lower()
    return "traceback" in lower, "traceback (most recent call last):" in lower or 'file "' in lower


def _is_continuation(line: str, buffered_text: Optional[str] = None) -> bool:
    """
    Checks if a line is a continuation line for multi-line logs.
    """
    saw_traceback, saw_python_traceback = _traceback_markers(buffered_text) if buffered_text else (False, False)
    return _continues_entry(line, saw_traceback, saw_python_traceback)


def _continues_entry(line: str, saw_traceback: bool, saw_python_traceback: bool) -> bool:
    """_is_continuation with the buffered text already reduced to its _traceback_markers."""
    if not line:
        return saw_traceback

    if line[0] in (' ', '\t'):
        return True
        
    lower_line = line.lower().strip()
    if lower_line.startswith("caused by:"):
        return True
    if lower_line.startswith("traceback"):
        return True
    if line.startswith("at "):
        return True
    if line.startswith("..."):
        return True
    if lower_line.startswith("goroutine "):
        return True
    if lower_line.startswith("stack backtrace:"):
        return True
    if any(phrase in lower_line for phrase in _CHAINED_EXCEPTION_PHRASES):
        return True

    stripped = line.strip()
    if _RE_PYTHON_EXCEPTION.match(stripped):
        return True

    if saw_python_traceback:
        m = _RE_TRACEBACK_EXCEPTION_LINE.match(stripped)
        if m and m.group(1).lower() not in SEVERITY_NAME_MAP:
            return True

    return False

MAX_STREAM_LINES = 500
MAX_STREAM_BYTES = 256 * 1024
MAX_TOTAL_STREAMS = 2000
MAX_STREAM_LIFETIME = 5.0  # 5.0 seconds hard timeout


def _stream_head(stream_key: str) -> str:
    """
    A stream key's source part: up to its first ':' outside a leading [IPv6 address].
    '[2001:db8::1]:app' -> '[2001:db8::1]', '[2001:db8::1] b.example:app' -> '[2001:db8::1] b.example'.
    """
    start = stream_key.find("]") + 1 if stream_key.startswith("[") else 0
    end = stream_key.find(":", start)
    return stream_key if end < 0 else stream_key[:end]


class KeyedMultilineAssembler:
    """
    Buffers continuation lines keyed by stream_key, flushing assembled
    multi-line entries into the shared queue.
    """
    MAX_STREAM_LINES = MAX_STREAM_LINES
    MAX_STREAM_BYTES = MAX_STREAM_BYTES
    MAX_TOTAL_STREAMS = MAX_TOTAL_STREAMS
    MAX_STREAM_LIFETIME = MAX_STREAM_LIFETIME

    def __init__(
        self,
        flush_timeout: float = 0.150,
        max_stream_lines: int = MAX_STREAM_LINES,
        max_stream_bytes: int = MAX_STREAM_BYTES,
        max_total_streams: int = MAX_TOTAL_STREAMS,
        max_stream_lifetime: float = MAX_STREAM_LIFETIME,
        max_entry_chars: int = MAX_MESSAGE_BYTES,
    ):
        # Maps stream_key to a list of entry dicts buffered so far
        self._buffers: dict[str, list[dict]] = {}
        # Maps stream_key to its flush timer handle
        self._timers: dict[str, asyncio.TimerHandle] = {}
        # Maps stream_key to buffer creation monotonic timestamp
        self._stream_start_times: dict[str, float] = {}
        # Maps stream_key to cumulative byte size
        self._stream_bytes: dict[str, int] = {}
        # Maps stream_key to the merged [message, raw] length in characters, joining newlines included
        self._stream_chars: dict[str, list[int]] = {}
        # Maps stream_key to the _traceback_markers of its buffered messages, kept up to date line by line
        self._stream_markers: dict[str, tuple[bool, bool]] = {}
        # Maps stream_key to the loop time its flush timer is due; a later line moves it forward
        self._flush_deadlines: dict[str, float] = {}
        # Maps the part of each buffered stream key before its first ':' (a syslog stream's source IP)
        # to those keys, in the order their buffers started
        self._keys_by_head: dict[str, dict[str, None]] = {}
        # Finished entries that found the ingest queue full, oldest first, with the loop time each is
        # given up at; one task sends them as soon as there is room
        self._held: deque[tuple[float, dict]] = deque()
        self._held_task: Optional[asyncio.Task] = None
        # Entries ever held, and held entries sent or given up on, for wait_for_open_streams
        self._held_in = 0
        self._held_out = 0
        self._flush_timeout = flush_timeout
        self.max_entry_chars = max_entry_chars
        self.max_stream_lines = max_stream_lines
        self.max_stream_bytes = max_stream_bytes
        self.max_total_streams = max_total_streams
        self.max_stream_lifetime = max_stream_lifetime

    def get_buffered_text(self, stream_key: str) -> str:
        """Returns concatenated messages in the current buffer for stream_key."""
        buffered = self._buffers.get(stream_key)
        if not buffered:
            return ""
        return "\n".join(e.get("message", "") for e in buffered)

    def _buffered_markers(self, stream_key: str) -> tuple[bool, bool]:
        markers = self._stream_markers.get(stream_key)
        if markers is not None:
            return markers
        if self._buffers.get(stream_key):
            # A buffer filled without feed()
            return _traceback_markers(self.get_buffered_text(stream_key))
        return False, False

    def continues_stream(self, stream_key: str, line: str) -> bool:
        """True when line continues the entry buffered for stream_key (as _is_continuation with its text)."""
        return _continues_entry(line, *self._buffered_markers(stream_key))

    def get_stream_parent_entry(self, stream_key: str) -> Optional[dict]:
        """Returns the first (parent) entry for the active stream, if present."""
        buffered = self._buffers.get(stream_key)
        if buffered:
            return buffered[0]
        return None

    def get_active_stream_key_for_source(self, source_ip: str) -> Optional[str]:
        """
        Check if there is an active (unflushed) multiline buffer originating from source_ip.
        Prefers active named application streams over ':unknown' streams.
        """
        # source_ip holds no ':' (the syslog collector brackets an IPv6 address), so the keys
        # under its head are exactly this source's streams
        keys = self._keys_by_head.get(source_ip, ())
        named_candidates = [
            k for k in keys
            if not k.endswith(":unknown") and self._buffers.get(k)
        ]
        if named_candidates:
            if len(named_candidates) == 1:
                return named_candidates[0]
            return max(
                named_candidates,
                key=lambda k: self._buffers[k][-1].get("received_at", "")
            )

        unknown_key = f"{source_ip}:unknown"
        if self._buffers.get(unknown_key):
            return unknown_key

        return None

    async def feed(self, stream_key: str, entry: dict) -> None:
        """
        Feed a parsed log entry. Entry dict has keys:
        timestamp, received_at, source_ip, source_alias, app_name,
        facility, severity, message, raw
        """
        message = entry.get('message', '')
        is_cont = self.continues_stream(stream_key, message)

        # If it's NOT a continuation, but we have buffered content for this stream,
        # we should flush the existing buffer before starting a new one.
        if not is_cont and self._buffers.get(stream_key):
            self._flush_stream_internal(stream_key)

        # A standalone blank line (not continuing a multiline buffer) is ignored
        if not is_cont and not message.strip():
            return

        now = time.monotonic()

        # If stream buffer exists, check maximum lifetime
        if stream_key in self._buffers:
            start_time = self._stream_start_times.get(stream_key, now)
            if now - start_time >= self.max_stream_lifetime:
                self._flush_stream_internal(stream_key)

        # A continuation that would push the merged message or raw past max_entry_chars ends the
        # current entry and starts the next one on the same stream key, so later continuation
        # lines keep following it. The next part keeps the most severe level seen so far.
        msg_chars = len(message)
        raw_chars = len(entry.get("raw") or "")
        merged_chars = self._stream_chars.get(stream_key)
        if self._buffers.get(stream_key) and merged_chars is not None and (
            merged_chars[0] + 1 + msg_chars > self.max_entry_chars
            or merged_chars[1] + 1 + raw_chars > self.max_entry_chars
        ):
            carried_severity = min(e.get("severity", 7) for e in self._buffers[stream_key])
            self._flush_stream_internal(stream_key)
            entry = {**entry, "severity": min(entry.get("severity", 7), carried_severity)}

        # If stream buffer is not active, enforce stream capacity and initialize
        if stream_key not in self._buffers:
            while len(self._buffers) >= self.max_total_streams:
                if self._stream_start_times:
                    oldest_key = min(self._stream_start_times, key=self._stream_start_times.get)
                elif self._buffers:
                    oldest_key = next(iter(self._buffers))
                else:
                    break
                self._flush_stream_internal(oldest_key)
            self._buffers[stream_key] = []
            self._keys_by_head.setdefault(_stream_head(stream_key), {})[stream_key] = None
            self._stream_start_times[stream_key] = now
            self._stream_bytes[stream_key] = 0

        # Merged length grows by the line plus its joining newline (none before the first line)
        chars = self._stream_chars.setdefault(stream_key, [-1, -1])
        chars[0] += 1 + msg_chars
        chars[1] += 1 + raw_chars

        # Calculate entry bytes (an ASCII string has one byte per character)
        msg_bytes = len(message) if message.isascii() else len(message.encode("utf-8"))
        raw_str = entry.get("raw") or ""
        raw_bytes = len(raw_str) if raw_str.isascii() else len(raw_str.encode("utf-8"))
        entry_bytes = max(msg_bytes, raw_bytes)

        # Keep the markers of the buffered text current instead of joining it again for each line
        markers = self._buffered_markers(stream_key)
        if message and not all(markers):
            line_markers = _traceback_markers(message)
            markers = (markers[0] or line_markers[0], markers[1] or line_markers[1])
        self._stream_markers[stream_key] = markers

        # Add to buffer
        self._buffers[stream_key].append(entry)
        self._stream_bytes[stream_key] = self._stream_bytes.get(stream_key, 0) + entry_bytes

        # Check line count and byte length limits
        if (
            len(self._buffers[stream_key]) >= self.max_stream_lines
            or self._stream_bytes[stream_key] >= self.max_stream_bytes
        ):
            self._flush_stream_internal(stream_key)
            return

        # Move the flush deadline
        elapsed = now - self._stream_start_times.get(stream_key, now)
        remaining_lifetime = self.max_stream_lifetime - elapsed
        timeout = min(self._flush_timeout, max(0.0, remaining_lifetime))

        if timeout <= 0.0:
            self._flush_stream_internal(stream_key)
            return

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        self._flush_deadlines[stream_key] = deadline
        # Deadlines only move later, so a running timer is kept and waits out the rest when it fires
        timer = self._timers.get(stream_key)
        if timer is None or timer.when() > deadline:
            if timer is not None:
                timer.cancel()
            self._timers[stream_key] = loop.call_at(deadline, self._on_flush_timer, stream_key)

    def _on_flush_timer(self, stream_key: str) -> None:
        """Flush a stream once its latest deadline has passed, or wait again until it does."""
        deadline = self._flush_deadlines.get(stream_key)
        if deadline is None:
            # Flushed since the timer was set, and nothing buffered after
            self._timers.pop(stream_key, None)
            return
        loop = asyncio.get_running_loop()
        # A deadline less than a millisecond away counts as reached, so the timer is not set again for it
        if deadline - loop.time() > 0.001:
            self._timers[stream_key] = loop.call_at(deadline, self._on_flush_timer, stream_key)
            return
        self._timers.pop(stream_key, None)
        self._flush_stream_internal(stream_key, by_timer=True)

    def flush_stream(self, stream_key: str) -> None:
        """Immediately flush the buffered multiline entry for stream_key into the shared queue."""
        self._flush_stream_internal(stream_key)

    def _flush_stream_internal(self, stream_key: str, by_timer: bool = False) -> None:
        """
        Internal flush logic.
        Takes buffered lines, merges them, and puts to the shared queue. A flush by the timer
        waits for room when that queue is full (see _send).
        The stream's flush timer keeps running: a stream that starts a new entry before it fires
        reuses it (one timer per flush timeout rather than one per single-line message), and
        otherwise it finds nothing buffered and ends.
        """
        self._stream_start_times.pop(stream_key, None)
        self._stream_bytes.pop(stream_key, None)
        self._stream_chars.pop(stream_key, None)
        self._stream_markers.pop(stream_key, None)
        self._flush_deadlines.pop(stream_key, None)
        head = _stream_head(stream_key)
        head_keys = self._keys_by_head.get(head)
        if head_keys is not None:
            head_keys.pop(stream_key, None)
            if not head_keys:
                del self._keys_by_head[head]

        buffered = self._buffers.pop(stream_key, None)
        if not buffered:
            return

        # Merge buffered entries
        first_entry = buffered[0]
        if len(buffered) == 1:
            merged_entry = first_entry
        else:
            merged_message = "\n".join(e.get('message', '') for e in buffered)
            merged_raw = "\n".join(e.get('raw', '') for e in buffered)
            # Minimum severity is the most severe
            min_severity = min((e.get('severity', 7) for e in buffered))

            merged_entry = first_entry.copy()
            merged_entry['message'] = merged_message
            merged_entry['raw'] = merged_raw
            merged_entry['severity'] = min_severity

        if not merged_entry.get("message", "").strip():
            return

        if not should_discard(merged_entry):
            self._send(merged_entry, by_timer)

    def _send(self, entry: dict, by_timer: bool) -> None:
        """
        Put a finished entry on the shared queue. Nothing waits for room before a flush timer
        fires, so on a full queue its entry is held for up to INGEST_ROOM_WAIT, and it leaves
        INGEST_ROOM places for the syslog parse worker, which may have just waited for them.
        While entries are held, later ones queue behind them, so each stream keeps its order.
        With the most entries held, the oldest take those places too, before this one is lost.
        """
        leave = INGEST_ROOM if by_timer and len(self._held) < self.max_total_streams else 0
        # Held entries sent first may take the room this one had
        may_hold = by_timer or bool(self._held)
        if self._held:
            self._send_held(leave)
        if may_hold and not ingest_room(leave + 1) and len(self._held) < self.max_total_streams:
            loop = asyncio.get_running_loop()
            self._held.append((loop.time() + INGEST_ROOM_WAIT, entry))
            self._held_in += 1
            if self._held_task is None:
                self._held_task = loop.create_task(self._send_held_when_room())
            return
        enqueue_entry(entry)

    def _send_held(self, leave: int) -> None:
        """Send held entries, oldest first, while the shared queue keeps `leave` free places."""
        while self._held and ingest_room(leave + 1):
            self._held_out += 1
            enqueue_entry(self._held.popleft()[1])

    async def _send_held_when_room(self) -> None:
        """Send the held entries as room comes. One held for INGEST_ROOM_WAIT is lost and counted."""
        loop = asyncio.get_running_loop()
        try:
            while self._held:
                if await wait_for_ingest_room(INGEST_ROOM + 1, self._held[0][0] - loop.time()):
                    self._send_held(INGEST_ROOM)
                    continue
                while self._held and self._held[0][0] <= loop.time():
                    self._held_out += 1
                    enqueue_entry(self._held.popleft()[1])
        finally:
            if self._held_task is asyncio.current_task():
                self._held_task = None

    async def wait_for_open_streams(self, timeout: float) -> bool:
        """
        Wait up to timeout seconds until every entry now buffered has gone to the shared queue.
        Entries started later are not waited for. False when the time ran out first.
        """
        waiting = dict(self._stream_start_times)
        deadline = time.monotonic() + timeout
        while waiting := {k: t for k, t in waiting.items() if self._stream_start_times.get(k) == t}:
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.01)
        held = self._held_in
        while self._held_out < held:
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.01)
        return True

    async def flush_all(self) -> None:
        """Flush all streams without waiting for room. Called on shutdown."""
        if self._held_task is not None:
            self._held_task.cancel()
            self._held_task = None
        while self._held:
            self._held_out += 1
            enqueue_entry(self._held.popleft()[1])
        keys = list(self._buffers.keys())
        for k in keys:
            self._flush_stream_internal(k)
        for timer in self._timers.values():
            timer.cancel()
        self._timers.clear()

_QUEUE_SENTINEL = object()

_active_queue_consumer: Optional["QueueConsumer"] = None

def get_queue_consumer() -> Optional["QueueConsumer"]:
    """Returns the currently active QueueConsumer instance, if registered."""
    return _active_queue_consumer

def set_queue_consumer(consumer: Optional["QueueConsumer"]) -> None:
    """Sets the active QueueConsumer instance."""
    global _active_queue_consumer
    _active_queue_consumer = consumer


# The most log entries the consumer stores in one transaction
MAX_BATCH_SIZE = 5000


class QueueConsumer:
    """
    Background task that drains the shared queue and batch-inserts into SQLite.
    """
    # Seconds to wait before retrying a failed batch insert, doubling up to the maximum; during
    # shutdown the wait starts shorter so the drain finishes quickly
    RETRY_BACKOFF = 0.5
    RETRY_BACKOFF_MAX = 10.0
    SHUTDOWN_RETRY_BACKOFF = 0.05
    SHUTDOWN_RETRY_BACKOFF_MAX = 1.0

    def __init__(
        self,
        db_path: str | Path,
        debounce_seconds: float = 0.05,
        fts_indexer: Optional[Any] = None,
        alert_evaluator: Optional[Any] = None,
    ):
        self._db_path = Path(db_path)
        self._debounce_seconds = debounce_seconds
        self._fts_indexer = fts_indexer
        self._alert_evaluator = alert_evaluator
        self._started = False
        self._running = False
        self._stopping = False
        self._drain_done = asyncio.Event()
        self._drain_lock = asyncio.Lock()
        self._conn: Optional[sqlite3.Connection] = None
        # Held while the connection is opened, used for a batch or closed, so a close from another
        # thread (stop, pause_writes) waits for an insert still running on it. Re-entrant: an insert
        # that fails closes the connection while holding it.
        self._conn_lock = threading.RLock()
        self._paused = False
        # True while a batch insert is being retried, so stored logs (and last-seen times) lag
        self._insert_failing = False
        # Entries taken off the queue and stored (or given up on) so far, for wait_until_stored
        self._finished_entries = 0
        # When a batch was last stored (monotonic), for stalled_seconds
        self._last_stored = time.monotonic()
        self._resume_event = asyncio.Event()
        self._resume_event.set()
        self._write_lock = asyncio.Lock()
        set_queue_consumer(self)

    @property
    def is_paused(self) -> bool:
        """Returns True if database write execution is currently paused."""
        return self._paused

    def stalled_seconds(self) -> float:
        """How long logs have waited in the queue with no batch stored (0 while the queue is empty)."""
        if get_queue().qsize() == 0:
            self._last_stored = time.monotonic()
            return 0.0
        return time.monotonic() - self._last_stored

    @property
    def insert_failing(self) -> bool:
        """True while a batch insert is being retried after a busy or locked database."""
        return self._insert_failing

    async def wait_until_stored(self, timeout: float) -> bool:
        """
        Wait up to timeout seconds until every entry now queued, or in the batch being written, is
        stored. Entries queued later are not waited for. False when the time ran out first.
        """
        if not self._running:
            return True
        # The queue is first in, first out, so these are done once as many more entries are
        target = self._finished_entries + get_queue()._unfinished_tasks
        deadline = time.monotonic() + timeout
        while self._finished_entries < target and self._running:
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.01)
        return True

    async def pause_writes(self) -> None:
        """
        Temporarily pause QueueConsumer writes to SQLite.
        Waits for any in-flight batch write to complete, closes the persistent SQLite connection,
        and leaves incoming logs to buffer in _log_queue without dropping them.
        """
        self._paused = True
        self._resume_event.clear()
        async with self._write_lock:
            await asyncio.to_thread(self._close_conn)

    def resume_writes(self) -> None:
        """
        Resume QueueConsumer writes to SQLite.
        Immediately signals the consumer to wake up and drain all buffered logs from _log_queue.
        """
        self._paused = False
        self._resume_event.set()

    def _get_connection(self) -> sqlite3.Connection:
        """Returns or opens a persistent connection configured with WAL and performance PRAGMAs."""
        with self._conn_lock:
            if self._conn is None:
                conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute("PRAGMA busy_timeout=5000;")
                conn.execute("PRAGMA foreign_keys=ON;")
                conn.execute("PRAGMA secure_delete=ON;")
                self._conn = conn
            return self._conn

    def _close_conn(self) -> None:
        """Cleanly close the persistent SQLite connection."""
        with self._conn_lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    async def run(self) -> None:
        """Main loop: drain queue with debounce-based batching (up to MAX_BATCH_SIZE records or debounce window)."""
        self._started = True
        self._running = True
        self._drain_done.clear()
        queue = get_queue()

        # Open persistent connection on consumer start
        await asyncio.to_thread(self._get_connection)

        try:
            while self._running and not self._stopping:
                if self._paused:
                    await self._resume_event.wait()
                    if not self._running or self._stopping:
                        break

                async with self._write_lock:
                    if self._paused:
                        continue

                    # Wait for the first item
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=0.2)
                    except asyncio.TimeoutError:
                        continue
                    except asyncio.CancelledError:
                        break

                    if item is _QUEUE_SENTINEL:
                        queue.task_done()
                        break

                    batch = await self._fill_batch(queue, item)
                    success = await self._flush_batch(batch, queue)
                    if not success and (not self._running or self._stopping):
                        break
        finally:
            self._running = False
            try:
                async with self._drain_lock:
                    await self._drain_queue(queue)
            finally:
                self._drain_done.set()

    async def _fill_batch(self, queue: asyncio.Queue, first_item: dict) -> list[dict]:
        """
        A batch that starts with first_item: whatever the queue holds now, then what arrives within
        the debounce window, up to MAX_BATCH_SIZE. The stop sentinel ends the batch and the consumer.
        """
        batch = [first_item]
        batch_start = time.monotonic()
        while len(batch) < MAX_BATCH_SIZE and self._running and not self._stopping and not self._paused:
            # First try immediate drain of available items
            try:
                next_item = queue.get_nowait()
            except asyncio.QueueEmpty:
                # If queue is empty, wait for next item up to remaining debounce window
                remaining = self._debounce_seconds - (time.monotonic() - batch_start)
                if remaining <= 0:
                    break
                try:
                    next_item = await asyncio.wait_for(queue.get(), timeout=remaining)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    break
            if next_item is _QUEUE_SENTINEL:
                queue.task_done()
                self._running = False
                break
            batch.append(next_item)
        return batch

    async def _flush_batch(self, batch: list[dict], queue: asyncio.Queue) -> bool:
        """Insert a batch with retry backoff, then broadcast it to SSE and evaluate alert rules on it."""
        if not batch:
            return True
        inserted, stored_batch = await self._insert_with_retries(batch)
        if inserted:
            record_ingest(len(stored_batch))
            get_source_activity().note(stored_batch)
            # Broadcast to SSE subscribers on the event loop thread
            from app.core.sse import sse_manager
            await sse_manager.broadcast_batch(stored_batch)

            # Evaluate alert rules on ingested batch
            if self._alert_evaluator is not None:
                try:
                    await self._alert_evaluator.evaluate_batch(stored_batch)
                except Exception as e:
                    logger.warning(f"Error evaluating alert rules on batch: {e}")

        # Mark as done, a failed batch too, so the queue is not stuck
        for _ in batch:
            queue.task_done()
        self._finished_entries += len(batch)
        return inserted

    async def _insert_with_retries(self, batch: list[dict]) -> tuple[bool, list[dict]]:
        """
        Store a batch, retrying a busy or locked database with backoff (a few quick tries during
        shutdown). Returns whether it was stored and the entries that reached the database.
        """
        inserted = False
        # The entries that reached the database (all of them, unless some could not be stored)
        stored_batch = batch
        backoff = self.SHUTDOWN_RETRY_BACKOFF if (not self._running or self._stopping) else self.RETRY_BACKOFF
        shutdown_retries = 0
        max_shutdown_retries = 5

        while True:
            try:
                try:
                    await asyncio.to_thread(self._insert_batch, batch)
                except (asyncio.CancelledError, sqlite3.OperationalError):
                    raise
                except Exception as batch_error:
                    # Not a busy or locked database, so the same rows would fail again on every
                    # retry and stop all later logs: store them one by one instead, repairing or
                    # skipping the ones that cannot be stored
                    stored_batch, skipped = await asyncio.to_thread(self._insert_rows_separately, batch)
                    if skipped:
                        self._log_skipped_rows(skipped, batch_error)
                inserted = True
                break
            except asyncio.CancelledError:
                # If cancelled during flush, attempt a shielded insert so in-flight logs are preserved
                await asyncio.shield(asyncio.to_thread(self._insert_batch, batch))
                inserted = True
                break
            except Exception as e:
                if not self._running or self._stopping:
                    if shutdown_retries == 0:
                        # Shutdown may begin mid-retry; drop the steady-state backoff for a fast drain
                        backoff = self.SHUTDOWN_RETRY_BACKOFF
                    shutdown_retries += 1
                    if shutdown_retries >= max_shutdown_retries:
                        increment_store_failed_count(len(batch))
                        logger.error(
                            f"Shutdown drain failed to insert batch of {len(batch)} logs after {max_shutdown_retries} attempts: {e}."
                        )
                        break
                    logger.warning(
                        f"Retry {shutdown_retries}/{max_shutdown_retries} during shutdown for batch of {len(batch)} logs: {e}. Retrying in {backoff:.2f}s..."
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2.0, self.SHUTDOWN_RETRY_BACKOFF_MAX)
                else:
                    self._insert_failing = True
                    logger.warning(
                        f"Error inserting batch of {len(batch)} logs: {e}. Retrying in {backoff:.1f}s..."
                    )
                    try:
                        await asyncio.sleep(backoff)
                    except asyncio.CancelledError:
                        await asyncio.shield(asyncio.to_thread(self._insert_batch, batch))
                        inserted = True
                        break
                    backoff = min(backoff * 2.0, self.RETRY_BACKOFF_MAX)
        if inserted:
            self._insert_failing = False
            self._last_stored = time.monotonic()
        return inserted, stored_batch

    async def _drain_queue(self, queue: asyncio.Queue) -> None:
        """Drain all remaining items in queue in batches of up to MAX_BATCH_SIZE and commit to SQLite."""
        while not queue.empty():
            batch = []
            while len(batch) < MAX_BATCH_SIZE:
                try:
                    item = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if item is _QUEUE_SENTINEL:
                    queue.task_done()
                    continue
                batch.append(item)
            if batch:
                success = await self._flush_batch(batch, queue)
                if not success:
                    # If flush failed after all retries, clean up remaining queue items
                    while not queue.empty():
                        try:
                            queue.get_nowait()
                            queue.task_done()
                        except asyncio.QueueEmpty:
                            break
                    break

    async def stop(self) -> None:
        """
        Signal graceful shutdown, drain all remaining items in _log_queue,
        commit them to SQLite in final batch(es), and exit only once the queue is empty.
        """
        logger.info("QueueConsumer stopping: draining pending logs...")
        self._stopping = True
        self._resume_event.set()
        if _active_queue_consumer is self:
            set_queue_consumer(None)
        queue = get_queue()

        try:
            queue.put_nowait(_QUEUE_SENTINEL)
        except asyncio.QueueFull:
            pass

        # Yield control briefly so any scheduled consumer.run() task can start/react
        await asyncio.sleep(0)

        if self._started:
            try:
                await asyncio.shield(self._drain_done.wait())
            except asyncio.CancelledError:
                await self._drain_done.wait()
                raise
        else:
            async with self._drain_lock:
                await self._drain_queue(queue)

        if not queue.empty():
            async with self._drain_lock:
                await self._drain_queue(queue)

        await asyncio.to_thread(self._close_conn)
        logger.info("QueueConsumer stopped: all pending logs drained and committed.")

    @_takes_ingest_turn
    def _insert_batch(self, batch: list[dict]) -> None:
        """Synchronous: store the batch through the log store, which gives each entry its id."""
        if not batch:
            return

        with self._conn_lock:
            conn = self._get_connection()
            try:
                self._normalize_timestamps(batch)
                log_store.insert_rows(conn, batch)

                conn.commit()
            except Exception as e:
                try:
                    conn.rollback()
                except Exception:
                    self._close_conn()
                raise e
        self._notify_fts_indexer()

    @_takes_ingest_turn
    def _insert_rows_separately(self, batch: list[dict]) -> tuple[list[dict], list[tuple[dict, Exception]]]:
        """
        Synchronous: store a batch that failed as a whole one row at a time, each in its own
        savepoint (log_store.insert_rows_one_by_one). A row with lone surrogates is stored with
        U+FFFD in their place; a row that still fails is skipped. A busy or locked database
        (OperationalError) is raised, and the normal retry stores each row once.
        Returns the stored entries and the skipped entries with their errors.
        """
        with self._conn_lock:
            conn = self._get_connection()
            self._normalize_timestamps(batch)
            try:
                stored, skipped = log_store.insert_rows_one_by_one(conn, batch, _replace_entry_surrogates)
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    self._close_conn()
                raise
        if stored:
            self._notify_fts_indexer()
        return stored, skipped

    @staticmethod
    def _log_skipped_rows(skipped: list[tuple[dict, Exception]], batch_error: Exception) -> None:
        first_entry, first_error = skipped[0]
        source = first_entry.get("source_alias") or first_entry.get("source_ip") or "unknown host"
        app = first_entry.get("app_name") or "unknown app"
        count = len(skipped)
        increment_store_failed_count(count)
        logger.error(
            f"{count} log{'s' if count != 1 else ''} could not be stored and {'were' if count != 1 else 'was'} "
            f"dropped ({first_error}); the first came from {source}, app {app}. The rest of the batch was stored. "
            f"Batch error: {batch_error}"
        )

    def _notify_fts_indexer(self) -> None:
        if self._fts_indexer is not None:
            try:
                self._fts_indexer.notify_new_logs()
            except Exception as e:
                logger.warning(f"Failed to notify FTS indexer: {e}")
        from app.services.pattern_worker import notify_pattern_worker

        notify_pattern_worker()

    @staticmethod
    def _normalize_timestamps(batch: list[dict]) -> None:
        """Store each timestamp as canonical UTC, at most MAX_FUTURE_TIMESTAMP_SKEW_SECONDS after received_at."""
        utc = datetime.timezone.utc
        local_tz = None
        for entry in batch:
            # Defensive clamp & UTC normalization: ensure timestamp is in canonical UTC
            # and no entry is saved more than MAX_FUTURE_TIMESTAMP_SKEW_SECONDS after received_at
            try:
                ts_val = entry.get("timestamp")
                rec_val = entry.get("received_at")
                if ts_val:
                    # Fast-path: if both timestamp and received_at are canonical UTC ISO strings and not in the future
                    if (
                        isinstance(ts_val, str)
                        and ts_val.endswith("+00:00")
                        and isinstance(rec_val, str)
                        and rec_val.endswith("+00:00")
                        and ts_val <= rec_val
                    ):
                        pass
                    else:
                        clean_ts = ts_val[:-1] + "+00:00" if isinstance(ts_val, str) and ts_val.endswith("Z") else str(ts_val)
                        dt_ts = datetime.datetime.fromisoformat(clean_ts)
                        if dt_ts.tzinfo is None:
                            if local_tz is None:
                                local_tz = datetime.datetime.now().astimezone().tzinfo or utc
                            dt_ts = dt_ts.replace(tzinfo=local_tz).astimezone(utc)
                        else:
                            dt_ts = dt_ts.astimezone(utc)

                        if rec_val:
                            clean_rec = rec_val[:-1] + "+00:00" if isinstance(rec_val, str) and rec_val.endswith("Z") else str(rec_val)
                            dt_rec = datetime.datetime.fromisoformat(clean_rec)
                            if dt_rec.tzinfo is None:
                                dt_rec = dt_rec.replace(tzinfo=utc)
                            else:
                                dt_rec = dt_rec.astimezone(utc)

                            if (dt_ts - dt_rec).total_seconds() > MAX_FUTURE_TIMESTAMP_SKEW_SECONDS:
                                dt_ts = dt_rec

                        entry["timestamp"] = dt_ts.isoformat()
            except Exception:
                if entry.get("received_at"):
                    entry["timestamp"] = entry["received_at"]


# The longest a rename waits for the logs received before it: an open multi-line entry is held for
# up to MAX_STREAM_LIFETIME, then queued and stored
RECEIVED_LOGS_TIMEOUT = 10.0


async def wait_for_received_logs(
    assembler: Optional[KeyedMultilineAssembler], timeout: Optional[float] = None
) -> bool:
    """
    Wait until the logs already named (buffered as multi-line entries, queued or being written) are
    stored, so a rename of stored logs that starts now misses none of them. False when the time ran
    out first (the database is busy, or writes are paused).
    """
    deadline = time.monotonic() + (RECEIVED_LOGS_TIMEOUT if timeout is None else timeout)
    buffered = assembler is None or await assembler.wait_for_open_streams(deadline - time.monotonic())
    consumer = get_queue_consumer()
    stored = consumer is None or await consumer.wait_until_stored(deadline - time.monotonic())
    return buffered and stored
