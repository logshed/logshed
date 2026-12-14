"""
Severity rules: change the severity a line was sent with before it is stored.

A sender can mark a harmless line as an error (an `ERR` tag on a status line, every stderr line
as a warning). A severity rule names the host, app and text of such lines and the severity they
should have. The rules run on the ingest path before the drop rules (`pipeline.should_discard`),
so drop thresholds, alerts, storage and the live stream all see the new severity. The first
enabled rule in display order that matches decides.

The filter is the drop rule filter with another table: same matching (host and app lists,
plain, wildcard or regex text through `regex_validator`), the same rule index and the same
automatic disable of a rule whose regex keeps timing out.
"""

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Union

import regex

from app.core.config import get_db_path
from app.core.utils import split_pattern_list, wildcard_text_key
from app.models import LogEntry
from app.services.drop_filter import CompiledDropRule, DropFilter

logger = logging.getLogger(__name__)


@dataclass
class CompiledSeverityRule(CompiledDropRule):
    """A severity rule: the drop rule criteria, an optional severity sent, and the new severity."""
    name: str = ""
    sent_severity: Optional[int] = None
    new_severity: int = 6
    # The drop rules' threshold has no place here: sent_severity is an exact match
    severity_threshold: Optional[int] = field(default=None, init=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        self.timeout_label = f"severity rule {self.id}"

    def _matches_keys(
        self,
        alias_key: Optional[str],
        ip_key: Optional[str],
        app_key: Optional[str],
        message: str,
        message_lower: Optional[str],
        severity: Optional[int],
    ) -> bool:
        if self.sent_severity is not None and severity != self.sent_severity:
            return False
        return super()._matches_keys(alias_key, ip_key, app_key, message, message_lower, None)


class SeverityFilter(DropFilter):
    """In-memory severity rule cache, applied to each complete entry before the drop rules."""
    TABLE = "severity_rules"
    COUNT_COLUMN = "changed_count"
    LABEL = "severity rule"
    DAILY_TABLE = None
    SELECT_COLUMNS = (
        "id, source_pattern, app_pattern, message_pattern, is_regex, is_enabled, "
        "name, sent_severity, new_severity, display_order"
    )

    def _compile_row(self, r: tuple, compiled_re: Optional[regex.Pattern]) -> CompiledSeverityRule:
        return CompiledSeverityRule(
            id=r[0],
            source_pattern=r[1],
            app_pattern=r[2],
            message_pattern=r[3],
            is_regex=bool(r[4]),
            is_enabled=bool(r[5]),
            name=r[6] or "",
            sent_severity=r[7],
            new_severity=r[8],
            compiled_regex=compiled_re,
            display_order=r[9],
        )

    def apply(self, entry: dict[str, Any]) -> Optional[int]:
        """
        Give the entry the severity of the first matching rule. When that changes it, the entry also
        gets `sent_severity` (the live stream shows it; the store does not keep it) and the rule's
        counter goes up. Returns the id of the rule that changed the severity, or None.
        """
        # Most installs have no severity rules: one attribute read, no lock (the list is replaced, never changed)
        if not self._rules:
            return None
        severity = entry.get("severity")
        if not isinstance(severity, int):
            return None
        rule = self._first_match(
            entry.get("source_alias"),
            entry.get("source_ip"),
            entry.get("app_name"),
            entry.get("message", ""),
            severity,
        )
        if rule is None or rule.new_severity == severity:
            return None
        entry["severity"] = rule.new_severity
        entry["sent_severity"] = severity
        self._count(rule.id)
        return rule.id

    def rule_that_changed(
        self,
        source_alias: Optional[str],
        source_ip: Optional[str],
        app_name: Optional[str],
        message: str,
        sent_severity: int,
        stored_severity: int,
    ) -> Optional[CompiledSeverityRule]:
        """
        The enabled rule that gives a line sent with sent_severity its stored severity (the first
        match, as at ingest), or None when no current rule does.
        """
        if sent_severity == stored_severity:
            return None
        rule = self._first_match(source_alias, source_ip, app_name, message or "", sent_severity)
        return rule if isinstance(rule, CompiledSeverityRule) and rule.new_severity == stored_severity else None

    def has_candidates(self, source_alias: Optional[str], source_ip: Optional[str], app_name: Optional[str]) -> bool:
        """True when an enabled rule names this host and app (or none); the text and severity are not checked."""
        alias_key = wildcard_text_key(source_alias)
        ip_key = wildcard_text_key(source_ip)
        app_key = wildcard_text_key(app_name)
        for rule in self._candidates(alias_key, ip_key, app_key):
            if rule._source_match is not None and not rule._source_match(alias_key, ip_key):
                continue
            if rule._app_match is not None and (app_key is None or not rule._app_match(app_key)):
                continue
            return True
        return False


def _pattern_list_key(pattern_list: Optional[str]) -> tuple[str, ...]:
    """A pattern list compared ignoring letter case, spaces and order."""
    return tuple(sorted(p.lower() for p in split_pattern_list(pattern_list)))


def criteria_key(source: Optional[str], app: Optional[str], message: Optional[str], sent: Optional[int]) -> tuple:
    """
    What makes two rules the same rule on import (the Rules tab's and the Settings file's): hosts,
    apps, text and the severity sent. Names are no key, as the default name repeats.
    """
    return (_pattern_list_key(source), _pattern_list_key(app), (message or "*").strip().lower(), sent)


def sender_severity(raw: Optional[str], source_kind: Optional[str], source_ip: Optional[str]) -> Optional[int]:
    """
    The severity the sender gave a stored line, read again from its raw text: the syslog PRI (or the
    level the parser found), or for Docker the level word the collector reads. None when it cannot be
    known: logs from HTTP ingest and LogShed itself, a raw text of several lines (the assembler can
    raise a merged traceback's severity), or no raw text.
    """
    if not raw or "\n" in raw:
        return None
    if source_kind == "syslog":
        from app.collectors.syslog import parse_syslog_message
        try:
            return parse_syslog_message(raw.encode("utf-8", errors="replace"), source_ip or "")["severity"]
        except Exception:
            return None
    if source_kind == "docker":
        from app.core.log_formats import parse_message_content
        from app.core.pipeline import detect_severity
        return parse_message_content(raw, detect_severity(raw))[1]
    return None


def add_sent_severity(entries: list[LogEntry]) -> list[LogEntry]:
    """
    Set `sent_severity` on stored logs whose severity a severity rule changed, so the log drawer can
    show "Sent as". Only logs from a host and app that an enabled rule names are read again, and the
    label is set only when a rule matches the line with its re-read severity and gives the stored one:
    a row whose severity the parser of its day read differently (an older release, say) shows none.
    A rule deleted or disabled since leaves none. Returns the same list.
    """
    severity_filter = get_severity_filter()
    for entry in entries:
        if entry.sent_severity is not None:
            continue
        sent = rewritten_from(
            severity_filter, entry.source_alias, entry.source_ip, entry.app_name, entry.message,
            lambda e=entry: e.raw, entry.source_kind, entry.severity,
        )
        if sent is not None:
            entry.sent_severity = sent
    return entries


def rewritten_from(
    severity_filter: "SeverityFilter",
    source_alias: Optional[str],
    source_ip: Optional[str],
    app_name: Optional[str],
    message: Optional[str],
    raw: Callable[[], Optional[str]],
    source_kind: Optional[str],
    stored_severity: int,
) -> Optional[int]:
    """
    The severity a stored line was sent with when an enabled severity rule gave it its stored one,
    else None (see add_sent_severity). raw is called only for a host and app a rule names.
    """
    if not severity_filter.has_candidates(source_alias, source_ip, app_name):
        return None
    sent = sender_severity(raw(), source_kind, source_ip)
    if sent is None or sent == stored_severity:
        return None
    rule = severity_filter._first_match(source_alias, source_ip, app_name, message or "", sent)
    return sent if rule is not None and rule.new_severity == stored_severity else None


# Module-level singleton instance
_severity_filter: Optional[SeverityFilter] = None
_filter_lock = threading.Lock()


def get_severity_filter() -> SeverityFilter:
    """Return the global SeverityFilter, created on first use with get_db_path()."""
    global _severity_filter
    current = _severity_filter
    if current is not None:
        return current
    with _filter_lock:
        if _severity_filter is None:
            _severity_filter = SeverityFilter(get_db_path())
        return _severity_filter


def init_severity_filter(db_path: Union[str, Path]) -> SeverityFilter:
    """Initialise or repoint the global SeverityFilter at a database, keeping its pending counts."""
    global _severity_filter
    with _filter_lock:
        if _severity_filter is not None:
            _severity_filter.db_path = Path(db_path)
            _severity_filter.reload_rules()
            return _severity_filter
        _severity_filter = SeverityFilter(db_path)
        return _severity_filter
