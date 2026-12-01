"""
Regex validation and bounded execution utilities for LogShed.

User-written patterns (alert rules, drop rules and their test and preview endpoints) are
compiled and matched with the `regex` package, whose `search(..., timeout=...)` aborts a
runaway match and raises `TimeoutError`. A rule whose pattern repeatedly times out is
disabled automatically (`RuleTimeoutTracker`).

LogShed's own internal patterns (parsers, redactor) stay on the standard `re` module.
"""

import logging
import math
import os
import re
import threading
import time
from collections import deque
from typing import Callable, Optional, Tuple, Union

import regex
from fastapi import HTTPException, status

logger = logging.getLogger(__name__)

# Candidate text longer than this is truncated before matching a user pattern
USER_REGEX_MAX_INPUT_CHARS = 16384

_DEFAULT_USER_REGEX_TIMEOUT_MS = 50.0
_TIMEOUT_WARNING_INTERVAL_SECONDS = 60.0
_MAX_TRACKED_TIMEOUT_LABELS = 1024

# Errors raised when a user pattern has invalid syntax
UserPatternError = regex.error


def read_user_regex_timeout() -> float:
    """
    Read the per-match timeout for user patterns, in seconds, from USER_REGEX_TIMEOUT_MS.
    Falls back to 50 ms when the variable is unset, not a number, or not positive.
    """
    raw = os.environ.get("USER_REGEX_TIMEOUT_MS")
    default = _DEFAULT_USER_REGEX_TIMEOUT_MS / 1000.0
    if raw is None or not raw.strip():
        return default
    try:
        value_ms = float(raw)
    except ValueError:
        logger.warning(
            "Ignoring USER_REGEX_TIMEOUT_MS=%r: not a number. Using %.0f ms.", raw, _DEFAULT_USER_REGEX_TIMEOUT_MS
        )
        return default
    if not math.isfinite(value_ms) or value_ms <= 0:
        logger.warning(
            "Ignoring USER_REGEX_TIMEOUT_MS=%r: must be a positive number. Using %.0f ms.",
            raw,
            _DEFAULT_USER_REGEX_TIMEOUT_MS,
        )
        return default
    return value_ms / 1000.0


# Per-match timeout (seconds) applied to every user pattern search
USER_REGEX_TIMEOUT: float = read_user_regex_timeout()

USER_REGEX_MAX_PATTERN_LENGTH = 1000


def _validate_pattern_length(pattern: str) -> None:
    """Raise ValueError when a user pattern exceeds the maximum allowed length."""
    if len(pattern) > USER_REGEX_MAX_PATTERN_LENGTH:
        raise ValueError(
            f"Regular expression pattern exceeds maximum length limit of {USER_REGEX_MAX_PATTERN_LENGTH} characters."
        )


def check_regex_safety(pattern: Optional[str]) -> Tuple[bool, Optional[str]]:
    """
    Check a user-supplied regular expression pattern for length and syntax validity.

    Returns:
        (is_valid, error_message)
    """
    if not pattern or not pattern.strip() or pattern.strip() == "*":
        return True, None

    trimmed = pattern.strip()

    try:
        _validate_pattern_length(trimmed)
    except ValueError as exc:
        return False, str(exc)

    try:
        regex.compile(trimmed, regex.VERSION0)
    except regex.error as exc:
        return False, f"Invalid regex syntax (Invalid regular expression): {exc}"

    return True, None


# Characters that made an alert pattern a regular expression before alert rules stored the choice
_ALERT_REGEX_METACHARS = frozenset("*+?[](){}^$|")


def alert_pattern_looks_like_regex(pattern: Optional[str]) -> bool:
    """
    Whether an alert rule pattern was a regular expression before rules stored the choice: it was
    when it held one of * + ? [ ] ( ) { } ^ $ | or a backslash, except that a pattern with only a
    backslash that is not a valid regular expression (such as C:\\Temp) matched as plain text.
    Rules stored before the choice, and rules created without it, are read this way.
    """
    clean = (pattern or "").strip()
    if not clean or clean == "*":
        return False
    if any(c in _ALERT_REGEX_METACHARS for c in clean):
        return True
    if "\\" not in clean:
        return False
    try:
        regex.compile(clean, regex.VERSION0)
    except regex.error:
        return False
    return True


def validate_regex_pattern(pattern: Optional[str]) -> None:
    """
    Validate a user-supplied regular expression pattern.
    Raises HTTPException(400) if it exceeds the length limit or has invalid syntax.
    """
    is_safe, error_msg = check_regex_safety(pattern)
    if not is_safe:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error_msg or "Invalid regular expression pattern.",
        )


_FLAG_MAP = (
    (re.IGNORECASE, regex.IGNORECASE),
    (re.MULTILINE, regex.MULTILINE),
    (re.DOTALL, regex.DOTALL),
    (re.VERBOSE, regex.VERBOSE),
    (re.ASCII, regex.ASCII),
)


def _to_regex_flags(flags: int) -> int:
    """Translate standard `re` flags into `regex` flags, in the re-compatible VERSION0 mode."""
    translated = regex.VERSION0
    for re_flag, regex_flag in _FLAG_MAP:
        if flags & re_flag:
            translated |= regex_flag
    return translated


def compile_user_pattern(pattern: str, flags: int = 0) -> "regex.Pattern":
    """
    Check the length limit and compile a user-written pattern with the `regex` engine.
    `flags` takes standard `re` flags (for example re.IGNORECASE).
    Raises ValueError if the pattern is too long, or UserPatternError if the syntax is invalid.
    """
    _validate_pattern_length(pattern)
    return regex.compile(pattern, _to_regex_flags(flags))


_timeout_lock = threading.Lock()
_timeout_counts: dict[str, int] = {}
_timeout_last_warned: dict[str, float] = {}


def _record_timeout(rule_label: str, timeout: float) -> None:
    """Count a timeout for the rule and log a WARNING at most once per rule per minute."""
    now = time.monotonic()
    with _timeout_lock:
        if rule_label not in _timeout_counts and len(_timeout_counts) >= _MAX_TRACKED_TIMEOUT_LABELS:
            oldest = next(iter(_timeout_counts))
            _timeout_counts.pop(oldest, None)
            _timeout_last_warned.pop(oldest, None)
        count = _timeout_counts.get(rule_label, 0) + 1
        _timeout_counts[rule_label] = count
        last_warned = _timeout_last_warned.get(rule_label)
        should_warn = last_warned is None or (now - last_warned) >= _TIMEOUT_WARNING_INTERVAL_SECONDS
        if should_warn:
            _timeout_last_warned[rule_label] = now
    if should_warn:
        logger.warning(
            "Regex for %s exceeded the %.0f ms match limit and was treated as no match "
            "(%d timeout(s) so far). Simplify the pattern if this keeps happening.",
            rule_label,
            timeout * 1000,
            count,
        )


def get_user_regex_timeout_counts() -> dict[str, int]:
    """Return a copy of the per-rule user regex timeout counters."""
    with _timeout_lock:
        return dict(_timeout_counts)


def reset_user_regex_timeout_stats() -> None:
    """Clear the per-rule timeout counters and warning timestamps."""
    with _timeout_lock:
        _timeout_counts.clear()
        _timeout_last_warned.clear()


# A rule whose pattern times out this many times within the window is disabled automatically
RULE_TIMEOUT_DISABLE_THRESHOLD = 20
RULE_TIMEOUT_DISABLE_WINDOW_SECONDS = 300.0


def describe_rule_timeout_limit() -> str:
    """Return the reason logged when a rule is disabled for timing out, such as '... 20 times in 5 minutes'."""
    window = RULE_TIMEOUT_DISABLE_WINDOW_SECONDS
    span = f"{window / 60:g} minutes" if window >= 60 else f"{window:g} seconds"
    return f"its pattern timed out {RULE_TIMEOUT_DISABLE_THRESHOLD} times in {span}"


class RuleTimeoutTracker:
    """
    Count pattern timeouts per rule in a sliding window. `record` returns True exactly once
    per rule for the life of the tracker (one per process), when the rule reaches the threshold.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._events: dict[int, deque[float]] = {}
        self._tripped: set[int] = set()

    def record(self, rule_id: int) -> bool:
        threshold = max(1, int(RULE_TIMEOUT_DISABLE_THRESHOLD))
        now = self._clock()
        cutoff = now - RULE_TIMEOUT_DISABLE_WINDOW_SECONDS
        with self._lock:
            if rule_id in self._tripped:
                return False
            events = self._events.setdefault(rule_id, deque())
            events.append(now)
            while events and (events[0] <= cutoff or len(events) > threshold):
                events.popleft()
            if len(events) < threshold:
                return False
            self._tripped.add(rule_id)
            self._events.pop(rule_id, None)
            return True

    def has_tripped(self, rule_id: int) -> bool:
        with self._lock:
            return rule_id in self._tripped


def user_pattern_search(
    compiled: "regex.Pattern",
    text: Optional[str],
    rule_label: Optional[str] = "user pattern",
    timeout: Optional[float] = None,
    on_timeout: Optional[Callable[[], None]] = None,
) -> bool:
    """
    Search `text` (truncated to 16,384 characters) with a compiled user pattern under a real
    per-match timeout. A timeout counts against `rule_label` and logs a rate-limited WARNING
    (neither when rule_label is None), calls `on_timeout` when given, and is treated as no match.
    """
    if text is None:
        return False
    effective_timeout = USER_REGEX_TIMEOUT if timeout is None else timeout
    candidate = text[:USER_REGEX_MAX_INPUT_CHARS]
    try:
        return compiled.search(candidate, timeout=effective_timeout) is not None
    except TimeoutError:
        if rule_label is not None:
            _record_timeout(rule_label, effective_timeout)
        if on_timeout is not None:
            on_timeout()
        return False


def safe_regex_search(
    pattern: Union["regex.Pattern", re.Pattern, str],
    string: str,
    timeout: Optional[float] = None,
    rule_label: str = "user pattern",
) -> bool:
    """
    Match a user pattern (string, `re` or `regex` pattern) against a candidate string under
    the user pattern timeout. String patterns are validated and compiled case-insensitively.
    Returns False for empty input, invalid patterns and timeouts.
    """
    if not string:
        return False

    try:
        if isinstance(pattern, str):
            compiled = compile_user_pattern(pattern, re.IGNORECASE)
        elif isinstance(pattern, re.Pattern):
            compiled = regex.compile(pattern.pattern, _to_regex_flags(pattern.flags))
        else:
            compiled = pattern
    except Exception as exc:
        logger.debug("Regular expression compilation or validation error: %s", exc)
        return False

    return user_pattern_search(compiled, string, rule_label=rule_label, timeout=timeout)
