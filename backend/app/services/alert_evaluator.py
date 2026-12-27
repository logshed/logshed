"""
Alert Engine Service for LogShed.

Provides in-memory sliding-window timestamp deques for threshold rules, match counts for
rate rules (rate_window.py), regex and keyword pattern matching, and cooldown flap dampening (suppress_until).
Integrates with QueueConsumer batch processing, redactor, AI diagnosis, and notifier.
"""

import asyncio
from collections import OrderedDict, deque
from contextlib import nullcontext
import datetime
import logging
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Callable, NamedTuple, Optional, Union

import regex

from app.core.pipeline import MAX_FUTURE_TIMESTAMP_SKEW_SECONDS, SKIP_ALERT_RULES_KEY
from app.core.redactor import drop_cut_end, redact
from app.core.regex_validator import (
    RuleTimeoutTracker,
    alert_pattern_looks_like_regex,
    compile_user_pattern,
    describe_rule_timeout_limit,
    user_pattern_search,
)
from app.core.rule_index import RuleIndex, entry_key, exact_match_key
from app.core.utils import compile_host_list, compile_wildcard, parse_iso_to_epoch, split_pattern_list, wildcard_text_key
from app.services.maintenance_service import has_targeted_maintenance, in_targeted_maintenance
from app.services.notifier import get_notifier
from app.services.alert_incident import (
    AiEnrichment,
    AlertFacts,
    ai_incident_summary,
    build_alert_prompt,
    collect_alert_facts,
    format_alert_notification,
    plain_incident_summary,
    HISTORY_SAMPLE_CHARS,
    RATE_MESSAGE_CHARS,
    entry_text,
    short_error_note,
)
from app.services.rate_window import RateSnapshot, RateWindow
from app.services.rule_auto_disable import AutoDisableQueue

logger = logging.getLogger(__name__)

# A threshold window keeps whole entries only for its newest matches: the alert dispatch reads the
# newest as the notification sample and at most this many as AI context; older ones keep the light record.
FULL_ENTRIES_KEPT = 50
VALID_GROUP_BY = frozenset({"host", "app", "host_app"})


def _bucket_key(group_by: str, entry: dict[str, Any]) -> tuple[str, Optional[str], Optional[str]]:
    """
    The grouping key and display host/app for a grouped threshold rule.
    Empty host or app still groups under an "unknown" bucket key, while leaving trigger_host /
    trigger_app as None so Inspect in Console never filters to a literal "unknown".
    """
    raw_host = str(entry.get("source_alias") or entry.get("source_ip") or "").strip()
    raw_app = str(entry.get("app_name") or "").strip()
    host_key = (raw_host or "unknown").lower()
    app_key = (raw_app or "unknown").lower()
    if group_by == "host":
        return f"host:{host_key}", raw_host or None, None
    if group_by == "app":
        return f"app:{app_key}", None, raw_app or None
    return f"host_app:{host_key}\x00{app_key}", raw_host or None, raw_app or None


def _bucket_source_ip(bucket_key: Optional[str], triggering_logs: list[dict[str, Any]]) -> Optional[str]:
    """
    The address of the newest log in a host bucket (grouped by host, or by host and app), stored so a
    retry still finds the bucket's logs after the host is renamed. None for other firings.
    """
    if not bucket_key or not bucket_key.startswith(("host:", "host_app:")) or not triggering_logs:
        return None
    return str(triggering_logs[-1].get("source_ip") or "").strip() or None


class _FiredEvent(NamedTuple):
    """A rule that fired in a batch, with what its dispatch needs."""

    rule: "CompiledAlertRule"
    logs: list[dict[str, Any]]
    rate: Optional[RateSnapshot] = None
    trigger_host: Optional[str] = None
    trigger_app: Optional[str] = None
    # A grouped threshold rule's bucket and the end of its cooldown (epoch seconds), to store
    bucket_key: Optional[str] = None
    bucket_until: Optional[float] = None
    # Recorded in History with no notification and no AI (a grouped rule past its firings per batch)
    history_only: bool = False


class _GroupedThresholdWindows:
    """Per-host/app sliding windows for one grouped threshold rule, bounded by LRU eviction."""

    __slots__ = ("group_by", "buckets")

    def __init__(self, group_by: str) -> None:
        self.group_by = group_by
        self.buckets: OrderedDict[str, deque[tuple[float, dict[str, Any]]]] = OrderedDict()


def _rate_payload(entry: dict[str, Any]) -> dict[str, Any]:
    """The light record a rate rule (and a threshold rule, past its newest matches) keeps of a match."""
    message = str(entry.get("message") or entry.get("raw") or "").strip()
    return {
        "id": entry.get("id"),
        "timestamp": entry.get("timestamp"),
        "app_name": entry.get("app_name"),
        "source_alias": entry.get("source_alias"),
        "source_ip": entry.get("source_ip"),
        "message": message[:RATE_MESSAGE_CHARS],
        # Read by entry_text: the message may end in half a secret
        "message_cut": len(message) > RATE_MESSAGE_CHARS,
    }


def _store_clamped_epochs(batch: list[dict[str, Any]], now_epoch: float) -> None:
    """
    Store each entry's time as epoch seconds in "_epoch_ts", clamped to between a day ago and the
    future skew the ingest paths allow.
    """
    min_epoch = now_epoch - 86400.0
    max_epoch = now_epoch + MAX_FUTURE_TIMESTAMP_SKEW_SECONDS
    for entry in batch:
        entry_epoch = parse_iso_to_epoch(entry.get("timestamp"), fallback=now_epoch)
        if entry_epoch < min_epoch:
            entry_epoch = min_epoch
        elif entry_epoch > max_epoch:
            entry_epoch = max_epoch
        entry["_epoch_ts"] = entry_epoch


def _add_threshold_match(
    window: deque, entry: dict[str, Any], window_cutoff: float, max_window_size: int, now_epoch: float
) -> bool:
    """
    Add one match to a threshold window in time order, after evicting what left the window.
    False when the match itself is older than the window (it is not added).
    """
    entry_epoch = entry.get("_epoch_ts", now_epoch)

    # Evict expired entries outside the sliding window
    while window and window[0][0] < window_cutoff:
        window.popleft()

    # Skip entries that fall outside the active sliding window
    if entry_epoch < window_cutoff:
        return False

    # Append entry preserving chronological order under timestamp jitter
    if not window or entry_epoch >= window[-1][0]:
        window.append((entry_epoch, entry))
    else:
        # Backwards linear search for insertion index to avoid full deque sorting
        idx = len(window)
        while idx > 0 and window[idx - 1][0] > entry_epoch:
            idx -= 1
        if len(window) - idx >= FULL_ENTRIES_KEPT:
            window.insert(idx, (entry_epoch, _rate_payload(entry)))
        else:
            window.insert(idx, (entry_epoch, entry))

    # The match that just left the newest FULL_ENTRIES_KEPT keeps only the light record
    if len(window) > FULL_ENTRIES_KEPT:
        older_epoch, older_entry = window[-FULL_ENTRIES_KEPT - 1]
        window[-FULL_ENTRIES_KEPT - 1] = (older_epoch, _rate_payload(older_entry))

    # Bound maximum deque size
    while len(window) > max_window_size:
        window.popleft()
    return True


class CompiledAlertRule:
    """Compiled alert rule representation with cached regex pattern."""

    def __init__(
        self,
        id: int,
        name: str,
        rule_type: str,
        channel_id: Optional[int],
        filter_app: Optional[str],
        filter_severity: Optional[int],
        match_pattern: Optional[str],
        threshold_count: int,
        window_seconds: int,
        cooldown_seconds: int,
        ai_enrichment: bool,
        is_enabled: bool,
        trigger_count: int = 0,
        last_triggered_at: Optional[str] = None,
        suppress_until: Optional[str] = None,
        display_order: int = 0,
        filter_host: Optional[str] = None,
        is_regex: Optional[bool] = None,
        notify_recovery: bool = True,
        group_by: Optional[str] = None,
        notify: bool = True,
    ):
        self.id = id
        self.name = name
        self.rule_type = rule_type
        self.channel_id = channel_id
        self.filter_app = filter_app
        self.filter_host = filter_host
        self.filter_severity = filter_severity
        self.match_pattern = match_pattern
        self.threshold_count = max(1, threshold_count)
        self.window_seconds = max(1, window_seconds)
        self.cooldown_seconds = max(0, cooldown_seconds)
        self.ai_enrichment = bool(ai_enrichment)
        self.is_enabled = bool(is_enabled)
        self.trigger_count = trigger_count
        self.last_triggered_at = last_triggered_at
        self.suppress_until = suppress_until
        self.display_order = display_order
        # Quiet-source rules only: also notify when logs arrive again
        self.notify_recovery = bool(notify_recovery)
        # Threshold rules only: count matches separately per host, per app, or per host and app
        self.group_by: Optional[str] = group_by if (rule_type == "threshold" and group_by in VALID_GROUP_BY) else None
        # Off: the rule only records to History, and sends no notification
        self.notify = bool(notify)
        self.suppress_until_epoch: Optional[float] = None
        self._recompute_suppress_epoch()

        # Pre-split comma-delimited filter_app into a tuple of stripped, lowercased strings
        if self.filter_app and self.filter_app.strip():
            self._filter_apps = tuple(
                p.strip().lower() for p in self.filter_app.split(",") if p.strip()
            )
        else:
            self._filter_apps = ()
        self._filter_app_matches = tuple(compile_wildcard(p) for p in self._filter_apps)
        # Hosts match by name or address, as drop rules' hosts do
        self._filter_hosts = tuple(p.lower() for p in split_pattern_list(filter_host))
        self._filter_host_match = compile_host_list(filter_host)

        self.compiled_regex: Optional[regex.Pattern] = None
        self._match_pattern_lower: Optional[str] = None
        # Whether the pattern is a regular expression (else case-insensitive plain text)
        self.is_regex: bool = False
        # Set once when the pattern fails validation or compilation; such a rule never matches
        self._invalid: bool = False
        # Set by AlertEvaluator so pattern timeouts count towards disabling the rule automatically
        self.on_pattern_timeout: Optional[Callable[[], None]] = None
        # Whom a pattern timeout is counted and logged against (None: neither, for a check of stored logs)
        self.timeout_label: Optional[str] = f"alert rule {self.id} ({self.name})"
        if self.match_pattern and self.match_pattern.strip() and self.match_pattern.strip() != "*":
            clean_pat = self.match_pattern.strip()
            self._match_pattern_lower = clean_pat.lower()
            # A rule stored without the choice reads its pattern as rules did before it had one
            self.is_regex = alert_pattern_looks_like_regex(clean_pat) if is_regex is None else bool(is_regex)
            if self.is_regex:
                try:
                    self.compiled_regex = compile_user_pattern(clean_pat, re.IGNORECASE)
                except Exception as exc:
                    self.compiled_regex = None
                    logger.warning(
                        "Alert rule %s pattern '%s' failed regex validation: %s",
                        self.id,
                        clean_pat,
                        exc,
                    )
                    self._invalid = True
        else:
            self.is_regex = bool(is_regex)

    def _recompute_suppress_epoch(self) -> None:
        """Parse suppress_until ISO string into a UTC epoch timestamp."""
        if not self.suppress_until:
            self.suppress_until_epoch = None
            return
        epoch = parse_iso_to_epoch(self.suppress_until, fallback=0.0)
        if epoch <= 0.0:
            self.suppress_until_epoch = None
            return
        now_epoch = datetime.datetime.now(datetime.timezone.utc).timestamp()
        if epoch <= now_epoch:
            self.suppress_until = None
            self.suppress_until_epoch = None
        else:
            self.suppress_until_epoch = epoch

    def matches(self, entry: dict[str, Any]) -> bool:
        """Check if an incoming log entry satisfies this rule's match criteria."""
        if not self.is_enabled:
            return False

        # 1. App filter check (supports pre-split comma-separated apps from multi-select)
        if self._filter_apps:
            app_name = entry.get("app_name")
            if not app_name:
                return False
            app_key = app_name.lower().strip()
            if not any(match(app_key) for match in self._filter_app_matches):
                return False

        # 2. Host filter check (the log's host name or its address)
        if self._filter_host_match is not None and not self._filter_host_match(
            wildcard_text_key(entry.get("source_alias")), wildcard_text_key(entry.get("source_ip"))
        ):
            return False

        # 3. Severity filter check (syslog 0-7, lower is more severe)
        if self.filter_severity is not None:
            sev = entry.get("severity")
            actual_sev = 6 if sev is None else sev
            if actual_sev > self.filter_severity:
                return False

        # 4. Message pattern check (a regular expression, or else case-insensitive plain text)
        if self._match_pattern_lower:
            if self._invalid:
                return False

            message = str(entry.get("message") or "")
            raw = str(entry.get("raw") or "")

            if not self.is_regex:
                pat_lower = self._match_pattern_lower
                if pat_lower not in message.lower() and (
                    # Scanning identical text again cannot change the result
                    not raw or raw == message or pat_lower not in raw.lower()
                ):
                    return False
            else:
                if self.compiled_regex is None:
                    return False
                label = self.timeout_label
                on_timeout = self.on_pattern_timeout
                if user_pattern_search(self.compiled_regex, message, rule_label=label, on_timeout=on_timeout):
                    return True
                # Searching identical text again cannot change the result
                if not raw or raw == message:
                    return False
                if not user_pattern_search(self.compiled_regex, raw, rule_label=label, on_timeout=on_timeout):
                    return False

        return True


def _exact_keys(patterns: tuple[str, ...]) -> Optional[tuple[str, ...]]:
    """The exact values a pattern list matches, or None when it is empty or any entry has a wildcard."""
    keys = tuple(exact_match_key(p) for p in patterns)
    return keys if keys and all(keys) else None


def _alert_rule_exact_keys(rule: CompiledAlertRule) -> Optional[tuple[str, tuple[str, ...]]]:
    """The exact apps (or else hosts) an alert rule is limited to, or None when it must see every entry."""
    apps = _exact_keys(rule._filter_apps)
    if apps:
        return ("app", apps)
    hosts = _exact_keys(rule._filter_hosts)
    if hosts:
        return ("host", hosts)
    return None


class AlertEvaluator:
    """
    In-memory evaluation engine for alert rules.
    Maintains sliding-window timestamp deques and evaluates logs in real time.
    """

    # Cap active host/app buckets per grouped threshold rule to bound memory under spoofed or noisy hosts
    MAX_GROUP_WINDOWS = 256
    # Firings per grouped threshold rule per batch that notify (and get AI); the rest of the batch's
    # firings are recorded in History only, so many hosts at once do not send a flood
    MAX_GROUP_NOTIFY_PER_BATCH = 10
    # Matches held per grouped threshold rule over all its buckets: the most one ungrouped rule can
    # hold (twice the largest threshold), so a high threshold times many hosts cannot fill the memory
    MAX_GROUP_RECORDS = 200_000

    def __init__(self, db_path: Optional[Union[str, Path]] = None):
        if db_path:
            self.db_path = Path(db_path)
        else:
            try:
                from app.core.config import get_db_path
                self.db_path = get_db_path()
            except Exception:
                self.db_path = None
        self._rules: list[CompiledAlertRule] = []
        # Enabled quiet-source rules: never matched against logs, checked on a timer (silence_watcher.py)
        self._silence_rules: list[CompiledAlertRule] = []
        # Enabled new-pattern rules: matched against the new patterns the pattern worker hands over
        self._new_pattern_rules: list[CompiledAlertRule] = []
        # Built from self._rules on first use after each change of the list
        self._index: Optional[RuleIndex[CompiledAlertRule]] = None
        # A deque of (epoch, entry) per threshold rule (whole entries only for the newest
        # FULL_ENTRIES_KEPT, light records before them), _GroupedThresholdWindows for grouped
        # threshold rules, and a RateWindow per rate rule
        self._windows: dict[int, Union[deque[tuple[float, dict[str, Any]]], RateWindow, _GroupedThresholdWindows]] = {}
        # Per-bucket cooldown expiry (epoch seconds) for grouped threshold rules: rule_id -> {bucket_key -> until}
        self._group_suppress: dict[int, dict[str, float]] = {}
        self._pending_tasks: set[asyncio.Task] = set()
        self._lock = threading.Lock()
        # Automatic disabling of rules whose pattern keeps timing out.
        # Lock order: self._lock, then the queue's own lock.
        self._timeout_tracker = RuleTimeoutTracker()
        self._auto_disables = AutoDisableQueue("alert_rules", "alert rule", logger, "with the next batch")
        if self.db_path:
            self.reload_rules()

    def reload_rules(self, conn: Optional[sqlite3.Connection] = None) -> None:
        """Reload active alert rules from SQLite and update compiled cache."""
        from app.core.config import get_db_path
        effective_db = self.db_path or get_db_path()
        if not effective_db and conn is None:
            return

        def _load(c: sqlite3.Connection):
            cur = c.cursor()
            cur.execute(
                """
                SELECT id, name, rule_type, channel_id, filter_app, filter_severity,
                       match_pattern, threshold_count, window_seconds, cooldown_seconds,
                       ai_enrichment, is_enabled, trigger_count, last_triggered_at, suppress_until,
                       display_order, filter_host, is_regex, notify_recovery, group_by, notify
                FROM alert_rules
                WHERE is_enabled = 1
                ORDER BY display_order ASC, id ASC
                """
            )
            return cur.fetchall()

        def _load_cooldowns(c: sqlite3.Connection) -> list[tuple[int, str, int]]:
            now_us = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1_000_000)
            try:
                return c.execute(
                    "SELECT rule_id, bucket_key, until_us FROM alert_group_cooldown WHERE until_us > ?", (now_us,)
                ).fetchall()
            except sqlite3.Error as exc:
                logger.warning(f"Could not read the stored per-host alert rule cooldowns: {exc}")
                return []

        if conn is not None:
            rows = _load(conn)
            cooldown_rows = _load_cooldowns(conn)
        elif effective_db:
            from app.api.deps import get_thread_connection
            c = get_thread_connection(effective_db)
            rows = _load(c)
            cooldown_rows = _load_cooldowns(c)
        else:
            rows = []
            cooldown_rows = []

        compiled: list[CompiledAlertRule] = []
        active_ids: set[int] = set()

        for r in rows:
            rule = CompiledAlertRule(
                id=r[0],
                name=r[1],
                rule_type=r[2],
                channel_id=r[3],
                filter_app=r[4],
                filter_severity=r[5],
                match_pattern=r[6],
                threshold_count=r[7],
                window_seconds=r[8],
                cooldown_seconds=r[9],
                ai_enrichment=bool(r[10]),
                is_enabled=bool(r[11]),
                trigger_count=r[12] or 0,
                last_triggered_at=r[13],
                suppress_until=r[14],
                display_order=r[15],
                filter_host=r[16],
                is_regex=r[17],
                notify_recovery=bool(r[18]),
                group_by=r[19] if len(r) > 19 else None,
                notify=bool(r[20]) if len(r) > 20 else True,
            )
            if rule.compiled_regex is not None:
                rule.on_pattern_timeout = self._make_timeout_callback(rule)
            compiled.append(rule)
            active_ids.add(rule.id)

        silence = [rule for rule in compiled if rule.rule_type == "silence"]
        new_pattern = [rule for rule in compiled if rule.rule_type == "new_pattern"]
        compiled = [rule for rule in compiled if rule.rule_type not in ("silence", "new_pattern")]
        with self._lock:
            compiled = self._auto_disables.without_pending(compiled)
            active_ids = {rule.id for rule in compiled}
            self._rules = compiled
            self._silence_rules = silence
            self._new_pattern_rules = new_pattern
            # Clean up windows and per-bucket cooldowns for rules that are no longer active
            stale_ids = [rid for rid in self._windows if rid not in active_ids]
            for rid in stale_ids:
                del self._windows[rid]
                self._group_suppress.pop(rid, None)

            for rule in compiled:
                self._window_for(rule)

            # Stored bucket cooldowns (a restart, or a firing this process has not seen), for the
            # rule's current grouping only; the later of the stored and in-memory end wins
            grouped = {rule.id: rule.group_by for rule in compiled if rule.group_by}
            for rule_id, key, until_us in cooldown_rows:
                group_by = grouped.get(rule_id)
                if group_by is None or not key.startswith(f"{group_by}:"):
                    continue
                suppress_map = self._group_suppress.setdefault(rule_id, {})
                until = until_us / 1_000_000
                if until > suppress_map.get(key, 0.0):
                    suppress_map[key] = until

    def clear_rule_cooldown(self, rule_id: int) -> None:
        """Clear any in-memory per-bucket cooldowns for a grouped threshold rule."""
        with self._lock:
            self._group_suppress.pop(rule_id, None)

    def silence_rules(self) -> list[CompiledAlertRule]:
        """The enabled quiet-source rules, as last loaded."""
        with self._lock:
            return list(self._silence_rules)

    def new_pattern_rules(self) -> list[CompiledAlertRule]:
        """The enabled new-pattern rules, as last loaded."""
        with self._lock:
            return list(self._new_pattern_rules)

    async def evaluate_new_patterns(self, pattern_ids: list[int]) -> None:
        """
        Match the new patterns of a mining pass (pattern_novelty) against the enabled new-pattern
        rules. A rule outside its cooldown that takes any of them fires once, listing them all.
        Patterns whose every host (or app) is the target of a running maintenance window count
        towards no rule, as their logs would not.
        """
        rules = self.new_pattern_rules()
        if not rules or not pattern_ids:
            return
        from app.api.deps import run_db_query
        from app.services.new_pattern_alerts import load_pattern_infos, rule_takes_pattern

        infos = await run_db_query(lambda c: load_pattern_infos(c, pattern_ids), custom_db_path=self.db_path)
        if infos and has_targeted_maintenance():
            infos = [
                info for info in infos
                if not all(
                    in_targeted_maintenance(name or None, address or None, info.app_name or None)
                    for name, address in (info.hosts or [("", "")])
                )
            ]
        if not infos:
            return
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        now_epoch = now_utc.timestamp()
        fired: list[tuple[CompiledAlertRule, list]] = []
        with self._lock:
            for rule in rules:
                if not rule.is_enabled or self._is_suppressed(rule, now_epoch):
                    continue
                taken = [info for info in infos if rule_takes_pattern(rule, info)]
                if taken:
                    self._mark_fired(rule, now_utc, now_utc.isoformat())
                    fired.append((rule, taken))
        for rule, taken in fired:
            task = asyncio.create_task(self._dispatch_new_patterns(rule, taken))
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)

    async def _dispatch_new_patterns(self, rule: CompiledAlertRule, infos: list) -> None:
        """
        A new-pattern rule fired: store its trigger state, ask the AI about the patterns if the rule
        wants it, record History (the patterns as its summary, the first template as its sample)
        and send the notification, outside maintenance.
        """
        from app.core.config import get_cached_setting
        from app.services.new_pattern_alerts import (
            build_new_pattern_prompt,
            new_pattern_notification,
            new_pattern_summary,
            pattern_prompt_lines,
        )

        await asyncio.to_thread(self._update_rule_trigger_state, rule)
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        summary = new_pattern_summary(infos)
        apps = {info.app_name for info in infos}
        hosts = {name for info in infos for name in info.host_names()}
        facts = AlertFacts(
            log_count=len(infos),
            sample_log=str(redact(infos[0].template)),
            host=next(iter(hosts)) if len(hosts) == 1 else None,
            app=next(iter(apps)) if len(apps) == 1 else None,
            trigger_host=next(iter(hosts)) if len(hosts) == 1 else None,
            trigger_app=next(iter(apps)) if len(apps) == 1 else None,
        )
        ai = AiEnrichment(incident_summary=summary)
        if rule.ai_enrichment:
            async def _prompt() -> tuple[str, str]:
                lines = await asyncio.to_thread(pattern_prompt_lines, infos)
                return lines, build_new_pattern_prompt(rule, lines)

            label = facts.host or "new patterns"
            ai = await self._ask_ai(
                rule, facts, _prompt, source=label, app=facts.app or "new patterns",
                audit_source=label, audit_app=facts.app or "new patterns",
            )
            # The diagnosis, or why there is none, after the patterns (AI switched off: the patterns alone)
            ai.incident_summary = (
                f"{summary}\n\n{ai.incident_summary}" if ai.enabled and ai.incident_summary else summary
            )
        history_id = await self._record_alert_history(rule, facts, ai, now_iso)
        logger.warning(f"Alert rule '{rule.name}': {len(infos)} new log pattern(s)")
        if not rule.notify:
            return
        if await asyncio.to_thread(self._is_maintenance_active):
            logger.info(
                f"Maintenance window for every source active: skipping notification dispatch for alert rule '{rule.name}'"
            )
            return
        app_url = str(get_cached_setting("app_url", "")).strip().rstrip("/")
        title, body = new_pattern_notification(
            rule, infos, ai.summary if ai.success else None, ai.error_note, history_id, app_url,
            ai_sent_text=ai.sent_text,
        )
        try:
            await get_notifier().send_notification(
                title=title, body=body, channel_id=rule.channel_id, ai_text=bool(ai.success and ai.summary)
            )
        except Exception as notify_err:
            logger.error(f"Failed to dispatch alert notification for {rule.name}: {notify_err}")

    def _window_for(
        self, rule: CompiledAlertRule
    ) -> Union[deque[tuple[float, dict[str, Any]]], RateWindow, _GroupedThresholdWindows]:
        """The rule's window, new when the rule is new or its type, grouping or rate window length changed."""
        window = self._windows.get(rule.id)
        if rule.rule_type == "rate":
            if not isinstance(window, RateWindow) or window.window_seconds != rule.window_seconds:
                window = self._windows[rule.id] = RateWindow(rule.window_seconds)
            self._group_suppress.pop(rule.id, None)
        elif rule.group_by:
            if not isinstance(window, _GroupedThresholdWindows) or window.group_by != rule.group_by:
                window = self._windows[rule.id] = _GroupedThresholdWindows(rule.group_by)
                self._group_suppress.pop(rule.id, None)
        else:
            if not isinstance(window, deque):
                window = self._windows[rule.id] = deque()
            self._group_suppress.pop(rule.id, None)
        return window

    def prune_expired_windows(self, now_epoch: float) -> None:
        """
        Iterate through all rule windows in self._windows and pop left entries
        where entry_epoch < (now_epoch - rule.window_seconds).
        """
        with self._lock:
            self._prune_expired_windows_locked(now_epoch)

    def _prune_expired_windows_locked(self, now_epoch: float) -> None:
        """Prune expired window entries and expired per-bucket cooldowns while holding self._lock."""
        rules_by_id = {rule.id: rule for rule in self._rules}
        for rule_id, window in self._windows.items():
            rule = rules_by_id.get(rule_id)
            if not rule:
                continue
            window_cutoff = now_epoch - rule.window_seconds
            if isinstance(window, RateWindow):
                window.prune(window_cutoff)
                continue
            if isinstance(window, _GroupedThresholdWindows):
                for key in list(window.buckets.keys()):
                    dq = window.buckets[key]
                    while dq and dq[0][0] < window_cutoff:
                        dq.popleft()
                    if not dq:
                        del window.buckets[key]
                suppress_map = self._group_suppress.get(rule_id)
                if suppress_map:
                    expired = [k for k, until in suppress_map.items() if until <= now_epoch]
                    for k in expired:
                        del suppress_map[k]
                    if not suppress_map:
                        del self._group_suppress[rule_id]
                continue
            while window and window[0][0] < window_cutoff:
                window.popleft()

    async def evaluate_batch(self, batch: list[dict[str, Any]]) -> None:
        """
        Evaluate an ingested batch of logs against active alert rules.
        Schedules background alert dispatch tasks when thresholds are reached.
        Internal LogShed logs marked with SKIP_ALERT_RULES_KEY (alerting, notification and AI logs)
        are never evaluated, so a rule cannot re-trigger itself through the logs its own actions write.

        The matching runs in a worker thread, so the event loop keeps reading syslog sockets and
        serving requests meanwhile. Entries must not change while it runs (the queue consumer
        broadcasts them before calling this); alert dispatch then starts on the event loop.
        """
        fired_events = await asyncio.to_thread(self._match_batch, batch)

        # Store automatic disables off the hot path
        if self._auto_disables.has_queued():
            store_task = asyncio.create_task(asyncio.to_thread(self._store_auto_disabled_rules))
            self._pending_tasks.add(store_task)
            store_task.add_done_callback(self._pending_tasks.discard)

        # Process fired alert events outside lock
        for event in fired_events:
            # Dispatch alert notification asynchronously in background with lifecycle tracking
            task = asyncio.create_task(
                self._dispatch_alert(
                    event.rule,
                    event.logs,
                    event.rate,
                    event.trigger_host,
                    event.trigger_app,
                    bucket_key=event.bucket_key,
                    bucket_until=event.bucket_until,
                    history_only=event.history_only,
                )
            )
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)

    def _match_batch(
        self, batch: list[dict[str, Any]]
    ) -> list[_FiredEvent]:
        """
        Blocking part of evaluate_batch: update the rule windows with the batch and return the
        rules that fired, in rule order, each with its triggering logs (for a rate rule, the
        newest matches), for a rate rule the counts its window held, and for a grouped threshold
        rule the host and/or app whose bucket reached the threshold.
        """
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        now_epoch = now_utc.timestamp()

        # Prune expired window entries for all rules
        self.prune_expired_windows(now_epoch)

        batch = [entry for entry in batch if not entry.get(SKIP_ALERT_RULES_KEY)]
        # Logs from the target of a maintenance window with a target count towards no rule
        if batch and has_targeted_maintenance():
            batch = [
                entry
                for entry in batch
                if not in_targeted_maintenance(entry.get("source_alias"), entry.get("source_ip"), entry.get("app_name"))
            ]
        if not batch:
            return []

        with self._lock:
            rules = list(self._rules)
            index = self._index
            if index is None or index.source is not self._rules:
                index = self._index = RuleIndex(self._rules, _alert_rule_exact_keys)

        if not rules:
            return []

        # Entries per rule with an exact app or host filter, in batch order; other rules see the whole batch
        entries_by_rule: dict[int, list[dict[str, Any]]] = {}
        for entry in batch:
            lookups = (
                ("app", entry_key(entry.get("app_name"))),
                ("host", entry_key(entry.get("source_alias"))),
                ("host", entry_key(entry.get("source_ip"))),
            )
            for candidate in index.keyed_candidates(lookups):
                entries_by_rule.setdefault(id(candidate), []).append(entry)

        now_iso = now_utc.isoformat()
        _store_clamped_epochs(batch, now_epoch)

        fired_events: list[_FiredEvent] = []

        with self._lock:
            for rule in rules:
                window = self._window_for(rule)
                # Compute window cutoff using now_epoch - rule.window_seconds
                window_cutoff = now_epoch - rule.window_seconds
                rule_entries = batch if index.is_always(rule) else entries_by_rule.get(id(rule), ())

                if isinstance(window, RateWindow):
                    snapshot = self._count_rate_matches(rule, window, rule_entries, window_cutoff, now_epoch)
                    if snapshot is not None:
                        self._mark_fired(rule, now_utc, now_iso)
                        fired_events.append(_FiredEvent(rule, snapshot.samples, snapshot))
                    continue

                if isinstance(window, _GroupedThresholdWindows):
                    grouped_fired = self._count_grouped_threshold_matches(
                        rule, window, rule_entries, window_cutoff, now_utc, now_epoch
                    )
                    cap = self.MAX_GROUP_NOTIFY_PER_BATCH
                    for n, (triggering_logs, trigger_host, trigger_app, key, until) in enumerate(grouped_fired):
                        self._mark_fired(rule, now_utc, now_iso)
                        fired_events.append(
                            _FiredEvent(rule, triggering_logs, None, trigger_host, trigger_app, key, until, n >= cap)
                        )
                    if len(grouped_fired) > cap:
                        logger.warning(
                            f"Alert rule '{rule.name}' fired for {len(grouped_fired)} hosts or apps in one batch: "
                            f"the first {cap} are handled as usual, the other {len(grouped_fired) - cap} are recorded "
                            "in History only, without notification or AI"
                        )
                    continue

                triggering_logs = self._count_threshold_matches(rule, window, rule_entries, window_cutoff, now_epoch)
                if triggering_logs is not None:
                    self._mark_fired(rule, now_utc, now_iso)
                    fired_events.append(_FiredEvent(rule, triggering_logs))

        return fired_events

    def _count_grouped_threshold_matches(
        self,
        rule: CompiledAlertRule,
        window: _GroupedThresholdWindows,
        rule_entries: Any,
        window_cutoff: float,
        now_utc: datetime.datetime,
        now_epoch: float,
    ) -> list[tuple[list[dict[str, Any]], Optional[str], Optional[str], str, Optional[float]]]:
        """
        Add a grouped threshold rule's matches in the batch to their host/app buckets. Each bucket
        has its own sliding window and cooldown; when the active bucket count reaches
        MAX_GROUP_WINDOWS, or the buckets hold more than MAX_GROUP_RECORDS matches in all, the
        least-recently-seen buckets are evicted.
        """
        needed = rule.threshold_count
        max_window_size = rule.threshold_count * 2
        fired: list[tuple[list[dict[str, Any]], Optional[str], Optional[str], str, Optional[float]]] = []
        fired_keys: set[str] = set()
        for entry in rule_entries:
            try:
                if not rule.matches(entry):
                    continue
                key, trigger_host, trigger_app = _bucket_key(window.group_by, entry)
                # At most one firing per bucket per batch, matching ungrouped threshold rules
                if key in fired_keys:
                    continue
                bucket = window.buckets.get(key)
                if bucket is None:
                    if len(window.buckets) >= self.MAX_GROUP_WINDOWS:
                        window.buckets.popitem(last=False)
                    bucket = window.buckets[key] = deque()
                else:
                    window.buckets.move_to_end(key)

                if not _add_threshold_match(bucket, entry, window_cutoff, max_window_size, now_epoch):
                    if not bucket:
                        window.buckets.pop(key, None)
                    continue

                if len(bucket) >= needed:
                    suppress_map = self._group_suppress.get(rule.id)
                    suppress_until = suppress_map.get(key) if suppress_map else None
                    if suppress_until and now_epoch < suppress_until:
                        while len(bucket) > needed:
                            bucket.popleft()
                    else:
                        triggering_logs = [item[1] for item in list(bucket)]
                        bucket.clear()
                        window.buckets.pop(key, None)
                        until: Optional[float] = None
                        if rule.cooldown_seconds > 0:
                            suppress_map = self._group_suppress.setdefault(rule.id, {})
                            until = (now_utc + datetime.timedelta(seconds=rule.cooldown_seconds)).timestamp()
                            suppress_map[key] = until
                            max_suppress = self.MAX_GROUP_WINDOWS * 2
                            if len(suppress_map) > max_suppress:
                                for k in [k for k, until in suppress_map.items() if until <= now_epoch]:
                                    del suppress_map[k]
                                while len(suppress_map) > max_suppress:
                                    suppress_map.pop(next(iter(suppress_map)))
                        fired_keys.add(key)
                        fired.append((triggering_logs, trigger_host, trigger_app, key, until))
            except Exception as e:
                logger.debug(f"Error evaluating rule {rule.id}: {e}")
                continue

        # Bound the matches held over all buckets (a high threshold times many hosts)
        total = sum(len(b) for b in window.buckets.values())
        while total > self.MAX_GROUP_RECORDS and len(window.buckets) > 1:
            _key, evicted = window.buckets.popitem(last=False)
            total -= len(evicted)
        return fired

    def _count_threshold_matches(
        self,
        rule: CompiledAlertRule,
        window: deque,
        rule_entries: Any,
        window_cutoff: float,
        now_epoch: float,
    ) -> Optional[list[dict[str, Any]]]:
        """
        Add a threshold rule's matches in the batch to its window. The triggering logs (and an
        empty window) when it reaches the threshold outside its cooldown, else None.
        """
        needed = rule.threshold_count
        max_window_size = rule.threshold_count * 2
        for entry in rule_entries:
            try:
                if not rule.matches(entry):
                    continue
                if not _add_threshold_match(window, entry, window_cutoff, max_window_size, now_epoch):
                    continue

                if len(window) >= needed:
                    if self._is_suppressed(rule, now_epoch):
                        # Cap window to needed during cooldown to avoid memory expansion
                        while len(window) > needed:
                            window.popleft()
                    else:
                        triggering_logs = [item[1] for item in list(window)]
                        window.clear()
                        return triggering_logs
            except Exception as e:
                logger.debug(f"Error evaluating rule {rule.id}: {e}")
                continue
        return None

    def _count_rate_matches(
        self,
        rule: CompiledAlertRule,
        window: RateWindow,
        entries: Any,
        window_cutoff: float,
        now_epoch: float,
    ) -> Optional[RateSnapshot]:
        """
        Count the rule's matches among entries; when the window reaches threshold_count logs/s
        outside the cooldown, return what it held and empty it. The rest of the batch is then
        not counted, as for threshold rules. During the cooldown the window keeps counting, so
        the rule fires again at the first match after it while the rate stays high.
        """
        needed = rule.threshold_count * rule.window_seconds
        for entry in entries:
            try:
                if not rule.matches(entry):
                    continue
                entry_epoch = entry.get("_epoch_ts", now_epoch)
                # Skip entries that fall outside the active sliding window
                if entry_epoch < window_cutoff:
                    continue
                window.add(entry_epoch, _rate_payload(entry))
                if window.total >= needed and not self._is_suppressed(rule, now_epoch):
                    snapshot = window.snapshot()
                    window.clear()
                    return snapshot
            except Exception as e:
                logger.debug(f"Error evaluating rule {rule.id}: {e}")
        return None

    @staticmethod
    def _is_suppressed(rule: CompiledAlertRule, now_epoch: float) -> bool:
        """True during the rule's cooldown (cached epoch)."""
        return bool(rule.suppress_until_epoch and now_epoch < rule.suppress_until_epoch)

    @staticmethod
    def _mark_fired(rule: CompiledAlertRule, now_utc: datetime.datetime, now_iso: str) -> None:
        """Count the trigger and start the cooldown in memory (stored by the dispatch)."""
        rule.trigger_count += 1
        rule.last_triggered_at = now_iso
        if rule.group_by:
            # Cooldown is tracked per host/app bucket in memory, not rule-wide
            rule.suppress_until = None
            rule.suppress_until_epoch = None
            return
        suppress_end = now_utc + datetime.timedelta(seconds=rule.cooldown_seconds)
        rule.suppress_until = suppress_end.isoformat()
        rule.suppress_until_epoch = suppress_end.timestamp()

    def _make_timeout_callback(self, rule: CompiledAlertRule) -> Callable[[], None]:
        """Return the callback a rule calls each time its pattern times out."""
        def _on_timeout() -> None:
            self._note_pattern_timeout(rule)
        return _on_timeout

    def _note_pattern_timeout(self, rule: CompiledAlertRule) -> None:
        """
        Count a pattern timeout for the rule. On reaching the limit (once per rule per process),
        switch the rule off in memory at once and queue the database write, which evaluate_batch
        schedules in a worker thread. Runs on the ingest path, so it never touches the database
        and never takes self._lock (evaluate_batch may already hold it).
        """
        if not self._timeout_tracker.record(rule.id):
            return
        rule.is_enabled = False
        self._auto_disables.add(rule.id)
        logger.error(
            "Alert rule %s (%s) disabled automatically: %s. Simplify the pattern, then enable the rule again.",
            rule.id,
            rule.name,
            describe_rule_timeout_limit(),
        )

    def _store_auto_disabled_rules(self) -> None:
        """Store is_enabled = 0 for automatically disabled rules, then reload the rule cache (worker thread)."""
        from app.core.config import get_db_path
        from app.api.deps import get_thread_connection
        effective_db = self.db_path or get_db_path()
        if not effective_db:
            return
        # A failed write is queued again for the next batch. The rule stays off in memory meanwhile;
        # if every attempt fails, the next start runs it again.
        if not self._auto_disables.store(lambda: nullcontext(get_thread_connection(effective_db))):
            return
        try:
            self.reload_rules()
        except Exception as exc:
            logger.warning(f"Failed to reload alert rules after automatic disables: {exc}")

    def _update_rule_trigger_state(
        self, rule: CompiledAlertRule, bucket_key: Optional[str] = None, bucket_until: Optional[float] = None
    ) -> None:
        """
        Store last_triggered_at and suppress_until, and add this firing to the stored trigger_count.
        For a grouped rule, also store the cooldown of the bucket that fired (and delete the rule's
        expired ones), so a restart keeps it.
        Adding instead of writing the count held in memory keeps a reset (Reset counters) from being
        undone by a firing whose rule was loaded before it.
        """
        from app.core.config import get_db_path
        from app.api.deps import get_thread_connection
        effective_db = self.db_path or get_db_path()
        if not effective_db:
            return

        try:
            conn = get_thread_connection(effective_db)
            with conn:
                conn.execute(
                    """
                    UPDATE alert_rules
                    SET last_triggered_at = ?, suppress_until = ?, trigger_count = trigger_count + 1
                    WHERE id = ?
                    """,
                    (rule.last_triggered_at, rule.suppress_until, rule.id),
                )
                if bucket_key is not None and bucket_until is not None:
                    now_us = int(datetime.datetime.now(datetime.timezone.utc).timestamp() * 1_000_000)
                    conn.execute(
                        "DELETE FROM alert_group_cooldown WHERE rule_id = ? AND until_us <= ?", (rule.id, now_us)
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO alert_group_cooldown (rule_id, bucket_key, until_us) VALUES (?, ?, ?)",
                        (rule.id, bucket_key, int(bucket_until * 1_000_000)),
                    )
        except Exception as exc:
            logger.warning(f"Failed to persist trigger state for rule {rule.id}: {exc}")

    def _is_maintenance_active(self) -> bool:
        """
        Whether a running maintenance window without a target (on-demand, API or scheduled) holds back
        every alert notification. A window with a target holds back nothing here: its target's logs
        never reach the rules (_match_batch).
        """
        from app.core.config import get_db_path
        effective_db = self.db_path or get_db_path()
        if not effective_db:
            return False

        try:
            from app.api.deps import get_thread_connection
            from app.services.maintenance_service import get_maintenance_status
            conn = get_thread_connection(effective_db)
            status = get_maintenance_status(conn)
            return status.silences_all_alerts
        except Exception as exc:
            logger.warning(f"Error checking maintenance window in alert evaluator: {exc}")
            return False

    async def _dispatch_alert(
        self,
        rule: CompiledAlertRule,
        triggering_logs: list[dict[str, Any]],
        rate: Optional[RateSnapshot] = None,
        trigger_host: Optional[str] = None,
        trigger_app: Optional[str] = None,
        *,
        bucket_key: Optional[str] = None,
        bucket_until: Optional[float] = None,
        history_only: bool = False,
    ) -> None:
        """
        Process alert firing: store the rule's trigger state (and a grouped rule's bucket cooldown), read the facts of the triggering
        logs, ask the AI for a diagnosis if the rule wants one, record the alert in history and,
        for a rule that notifies, outside maintenance, send the notification. A history_only
        firing gets no AI and no notification.
        """
        await asyncio.to_thread(self._update_rule_trigger_state, rule, bucket_key, bucket_until)
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        facts = collect_alert_facts(rule, triggering_logs, rate, trigger_host=trigger_host, trigger_app=trigger_app)
        if rule.ai_enrichment and triggering_logs and not history_only:
            ai = await self._enrich_with_ai(rule, triggering_logs, facts)
        else:
            ai = AiEnrichment(incident_summary=plain_incident_summary(rule, facts))

        # The notification links to this record, or to the history list when it was not saved
        history_id = await self._record_alert_history(
            rule, facts, ai, now_iso, bucket_key=bucket_key, source_ip=_bucket_source_ip(bucket_key, triggering_logs)
        )

        if not rule.notify or history_only:
            return

        if await asyncio.to_thread(self._is_maintenance_active):
            logger.info(
                f"Maintenance window for every source active: skipping notification dispatch for alert rule '{rule.name}'"
            )
            return

        from app.core.config import get_cached_setting
        app_url = str(get_cached_setting("app_url", "")).strip().rstrip("/")
        title, body = format_alert_notification(rule, facts, ai, history_id, app_url)

        notifier = get_notifier()
        try:
            await notifier.send_notification(
                title=title, body=body, channel_id=rule.channel_id, ai_text=bool(ai.success and ai.summary)
            )
        except Exception as notify_err:
            logger.error(f"Failed to dispatch alert notification for {rule.name}: {notify_err}")

    async def _enrich_with_ai(
        self, rule: CompiledAlertRule, triggering_logs: list[dict[str, Any]], facts: AlertFacts
    ) -> AiEnrichment:
        """Ask the configured AI provider for a diagnosis of the triggering logs."""

        async def _prompt() -> tuple[str, str]:
            redacted_text, timeline = await self._redacted_prompt_logs(triggering_logs)
            return redacted_text, build_alert_prompt(rule, facts, redacted_text, timeline)

        first = triggering_logs[0]
        return await self._ask_ai(
            rule, facts, _prompt,
            source=first.get("source_alias") or "alert",
            app=first.get("app_name") or "alert",
            audit_source=facts.host or first.get("source_alias") or first.get("source_ip") or "alert",
            audit_app=facts.app or first.get("app_name") or "alert",
        )

    async def _ask_ai(
        self,
        rule: CompiledAlertRule,
        facts: AlertFacts,
        build_prompt: Callable[[], Any],
        *,
        source: str,
        app: str,
        audit_source: str,
        audit_app: str,
    ) -> AiEnrichment:
        """
        Ask the configured AI provider for a diagnosis and record it in the AI audit log.
        build_prompt (awaited only when AI is on) gives the redacted text and the whole prompt.
        """
        ai = AiEnrichment()
        try:
            from app.api.deps import run_db_query
            from app.services.ai_service import read_ai_settings, resolve_ai_provider_settings

            ai_settings, _ = await run_db_query(read_ai_settings, custom_db_path=self.db_path)
            provider_settings = resolve_ai_provider_settings(ai_settings)
            ai.enabled = provider_settings["ai_enabled"]

            if not ai.enabled:
                logger.info(
                    f"AI enrichment skipped for alert rule '{rule.name}' because AI features are disabled."
                )
                ai.incident_summary = plain_incident_summary(rule, facts)
                return ai

            from app.services.ai_engine import DEFAULT_SYSTEM_PROMPT, execute_ai_analysis

            redacted_text, prompt = await build_prompt()
            # The AI System Instructions from Settings, as on-demand analysis uses; None means the default
            system_prompt = (ai_settings.get("ai_system_prompt") or "").strip() or None
            logger.info(
                f"Starting AI incident analysis for rule '{rule.name}' with model "
                f"'{provider_settings['model'] or 'default'}'"
            )

            ai_result = await execute_ai_analysis(
                provider=provider_settings["provider"],
                model=provider_settings["model"],
                api_key=provider_settings["api_key"],
                base_url=provider_settings["base_url"],
                source_alias=source,
                app_name=app,
                redacted_logs=redacted_text,
                log_count=facts.log_count,
                prompt_override=prompt,
                system_prompt=system_prompt,
                timeout=provider_settings["ai_timeout"],
            )
            ai.model = ai_result.model_used

            ai.summary = ai_result.summary
            ai.sent_text = f"{system_prompt or DEFAULT_SYSTEM_PROMPT}\n{ai_result.prompt_sent or prompt}"
            ai.incident_summary = ai_incident_summary(ai_result)
            ai.success = True
            ai.audit_id = await self._save_alert_audit(
                rule, audit_source, audit_app, facts, ai, ai_result, prompt, system_prompt
            )

        except Exception as ai_err:
            logger.warning(
                f"AI enrichment failed for alert rule '{rule.name}': {ai_err}"
            )
            ai.success = False
            ai.error_note = short_error_note(ai_err)
            ai.incident_summary = f"AI analysis failed: {ai.error_note}"
        return ai

    @staticmethod
    async def _redacted_prompt_logs(triggering_logs: list[dict[str, Any]]) -> tuple[str, Optional[str]]:
        """
        The newest whole entries as prompt lines, redacted and within the size limit of on-demand
        analysis (the oldest go first), so no line can close the prompt's code fence, and the
        prompt's Timeline Reference line. Each line cites UTC and the server's local time: an alert
        has no browser to name a zone, so the server zone (TZ) is used, as on-demand analysis does
        when the browser sends none.
        """
        from app.services.ai_engine import (
            escape_code_fences,
            format_prompt_log_line,
            timeline_reference_line,
            truncate_logs_to_budget,
        )
        from app.services.ai_service import offsets_in_force, resolve_prompt_zone

        entries = triggering_logs[-FULL_ENTRIES_KEPT:]  # Only the newest are whole entries
        zone, zone_name = resolve_prompt_zone(None, None)
        raw_lines = [
            format_prompt_log_line(
                timestamp=entry.get("timestamp"),
                source=entry.get("source_alias") or entry.get("source_ip"),
                app_name=entry.get("app_name"),
                message=entry_text(entry) if entry.get("message_cut") else entry.get("message", ""),
                severity=entry.get("severity"),
                raw=entry.get("raw"),
                tz_name=zone_name,
                tz=zone,
            )
            for entry in entries
        ]
        redacted_lines = await asyncio.to_thread(redact, raw_lines)
        redacted_text = "\n".join(redacted_lines) if isinstance(redacted_lines, list) else str(redacted_lines)
        timeline = timeline_reference_line(zone_name, offsets_in_force(entries, zone))
        return escape_code_fences(truncate_logs_to_budget(redacted_text)), timeline

    async def _save_alert_audit(
        self,
        rule: CompiledAlertRule,
        audit_source: str,
        audit_app: str,
        facts: AlertFacts,
        ai: AiEnrichment,
        ai_result: Any,
        prompt: str,
        system_prompt: Optional[str],
    ) -> Optional[int]:
        """Record the diagnosis in the AI audit log; None when that fails (the alert still goes out)."""
        from app.services.ai_service import save_diagnosis_audit

        try:
            return await save_diagnosis_audit(
                source_alias=audit_source,
                app_name=audit_app,
                log_count=facts.log_count,
                user_context=f"Alert Rule: {rule.name}",
                actual_model=ai.model,
                prompt_sent=ai_result.prompt_sent or prompt,
                raw_response=ai.incident_summary or ai_result.raw_response,
                tokens_in=ai_result.tokens_in or 0,
                tokens_out=ai_result.tokens_out or 0,
                tokens_thoughts=ai_result.tokens_thoughts or 0,
                tokens_used=ai_result.tokens_used or 0,
                system_prompt=system_prompt,
                trigger_source="alert",
                custom_db_path=self.db_path,
            )
        except Exception as audit_err:
            logger.warning(f"Failed to record AI audit log for alert rule '{rule.name}': {audit_err}")
            return None

    async def _record_alert_history(
        self,
        rule: CompiledAlertRule,
        facts: AlertFacts,
        ai: AiEnrichment,
        now_iso: str,
        *,
        bucket_key: Optional[str] = None,
        source_ip: Optional[str] = None,
    ) -> Optional[int]:
        """Insert the alert_history row; its id, or None when the insert failed."""

        def _execute_insert(conn: sqlite3.Connection) -> Optional[int]:
            cur = conn.execute(
                """
                INSERT INTO alert_history
                (rule_id, rule_name, channel_id, trigger_count, sample_log, sample_log_id, incident_summary, ai_enrichment, ai_model, ai_audit_id, triggered_at, trigger_host, trigger_app, trigger_bucket, trigger_source_ip)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule.id,
                    rule.name,
                    rule.channel_id,
                    facts.log_count,
                    drop_cut_end(facts.sample_log[:HISTORY_SAMPLE_CHARS], HISTORY_SAMPLE_CHARS),
                    facts.sample_log_id,
                    ai.incident_summary,
                    int(rule.ai_enrichment and ai.enabled),
                    ai.model,
                    ai.audit_id,
                    now_iso,
                    facts.trigger_host,
                    facts.trigger_app,
                    bucket_key,
                    source_ip,
                ),
            )
            return cur.lastrowid

        try:
            from app.api.deps import run_db_query
            return await run_db_query(_execute_insert, custom_db_path=self.db_path)
        except Exception as db_err:
            logger.error(f"Failed to record alert history for rule {rule.id}: {db_err}")
            return None

    async def stop(self) -> None:
        """Wait for any in-flight alert dispatch tasks to complete."""
        if self._pending_tasks:
            tasks = list(self._pending_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)


# Module-level singleton
_alert_evaluator: Optional[AlertEvaluator] = None
_evaluator_lock = threading.Lock()


def get_alert_evaluator() -> AlertEvaluator:
    """Return the global AlertEvaluator singleton instance."""
    global _alert_evaluator
    with _evaluator_lock:
        if _alert_evaluator is None:
            try:
                from app.core.config import get_db_path
                _alert_evaluator = AlertEvaluator(get_db_path())
            except Exception:
                _alert_evaluator = AlertEvaluator()
        elif not _alert_evaluator.db_path:
            try:
                from app.core.config import get_db_path
                _alert_evaluator.db_path = get_db_path()
            except Exception:
                pass
        return _alert_evaluator


def init_alert_evaluator(db_path: Union[str, Path]) -> AlertEvaluator:
    """Initialize or update the global AlertEvaluator singleton with database path."""
    global _alert_evaluator
    with _evaluator_lock:
        if _alert_evaluator is None:
            _alert_evaluator = AlertEvaluator(db_path)
        else:
            _alert_evaluator.db_path = Path(db_path)
            _alert_evaluator.reload_rules()
        return _alert_evaluator
