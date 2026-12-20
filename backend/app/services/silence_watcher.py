"""
Quiet-source alert rules (rule_type "silence"): a rule fires when its hosts (and apps) have sent no
log for its window. They are checked on a timer by SilenceWatcher, never per log, so they cost
nothing on the ingest path beyond the last-seen times it already keeps (source_activity.py).

What a rule watches is worked out from the configuration at every check:
- with no hosts and no apps: every host alias (one source per alias name, over all its addresses
  and client certificate names) and every enabled Docker host;
- hosts: the aliases and Docker hosts they match (by name, address or certificate name, wildcards
  allowed), and any address written out in full that no alias or Docker host has;
- apps (exact names): that app on each of those sources, or from any source when no host is named.

A source counts as quiet once both its last log and the rule's "watching since" time are more than
one window ago. Watching starts again, so that no source can look quiet by mistake:
- when LogShed starts (the saved last-seen times may be hours or days old);
- when the rule is created, edited or enabled; sources quiet longer than the window at that moment
  are "dormant": not alerted until they send a log again;
- when LogShed stops being able to see logs arrive (writes paused, inserts failing, the queue half
  full, not started or in recovery, or the clock jumped), at the end of that spell;
- for a source, when a maintenance window covering it ends.

Sources going quiet in one check are reported in one notification and one Incident History row per
rule; the recovery notice ("logs are arriving again") likewise, at most once per quiet spell and
only after a quiet notice. What was reported is saved in alert_silence_state, so a restart repeats
no notice.
"""

import asyncio
import datetime
import hashlib
import ipaddress
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Union

from app.core.day_files import KIND_DOCKER
from app.core.utils import compile_host_list, get_server_tzinfo, split_pattern_list, wildcard_text_key

logger = logging.getLogger(__name__)

US = 1_000_000


class Clock(Protocol):
    def wall_us(self) -> int: ...
    def monotonic(self) -> float: ...


class SystemClock:
    def wall_us(self) -> int:
        return int(time.time() * US)

    def monotonic(self) -> float:
        return time.monotonic()


@dataclass(frozen=True)
class WatchedSource:
    """One thing a quiet-source rule watches."""
    key: str
    name: str
    # "alias", "docker", "address", or "app" (an app from any source)
    kind: str
    addresses: tuple[str, ...] = ()
    # A host alias's client certificate names, whose logs from any address count too
    certificates: tuple[str, ...] = ()
    # The exact app name (lower case) when the rule names apps
    app: Optional[str] = None
    # False: an app from any source (a rule naming apps but no host)
    any_host: bool = False

    @property
    def label(self) -> str:
        if self.app is None:
            return self.name
        return self.app if self.any_host else f"{self.name} / {self.app}"


@dataclass(frozen=True)
class ConfiguredSources:
    # (alias name, its addresses, its certificate names)
    aliases: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = ()
    # (endpoint id, name, source_alias, address)
    docker_hosts: tuple[tuple[int, str, str, str], ...] = ()


def read_configured_sources(conn: sqlite3.Connection) -> ConfiguredSources:
    """The host aliases and enabled Docker hosts, as Settings -> Sources lists them."""
    from app.collectors.docker_collector import effective_source_ip
    from app.core.config import env_docker_disabled
    from app.services.docker_endpoints import load_docker_endpoints

    by_alias: dict[str, tuple[str, list[str], list[str]]] = {}
    try:
        rows = conn.execute(
            """
            SELECT ip, cert, alias FROM (
                SELECT a.ip AS ip, NULL AS cert, h.alias AS alias
                FROM syslog_host_addresses a JOIN syslog_hosts h ON h.id = a.host_id
                WHERE a.ip != 'docker'
                UNION ALL
                SELECT NULL, c.name, h.alias FROM syslog_host_certificates c JOIN syslog_hosts h ON h.id = c.host_id
            )
            -- hosts with addresses in address order, as before; certificate-only hosts last
            ORDER BY ip IS NULL, ip, cert
            """
        ).fetchall()
    except sqlite3.OperationalError:  # before schema 6
        rows = conn.execute("SELECT ip, NULL, alias FROM host_aliases WHERE ip != 'docker' ORDER BY ip").fetchall()
    for ip, cert, alias in rows:
        name = str(alias).strip()
        entry = by_alias.setdefault(name.lower(), (name, [], []))
        if ip is not None:
            entry[1].append(str(ip))
        else:
            entry[2].append(str(cert))
    docker_hosts = tuple(
        (int(r["id"]), str(r["name"] or ""), str(r["source_alias"] or ""),
         effective_source_ip(r["url"], r["source_alias"], r["id"]))
        for r in load_docker_endpoints(conn, enabled_only=True)
        if not (r["id"] == 1 and env_docker_disabled())
    )
    return ConfiguredSources(
        aliases=tuple((name, tuple(ips), tuple(certs)) for name, ips, certs in by_alias.values()),
        docker_hosts=docker_hosts,
    )


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def rule_apps(filter_app: Optional[str]) -> list[str]:
    """A quiet-source rule's apps: exact names, lower case, in order, without repeats."""
    seen: list[str] = []
    for part in (filter_app or "").split(","):
        app = part.strip().lower()
        if app and app not in seen:
            seen.append(app)
    return seen


def resolve_sources(filter_host: Optional[str], filter_app: Optional[str], config: ConfiguredSources) -> list[WatchedSource]:
    """The sources a quiet-source rule with these hosts and apps watches now."""
    hosts: list[WatchedSource] = []
    match = compile_host_list(filter_host)
    covered: set[str] = set()
    for name, ips, certs in config.aliases:
        covered.update(ips)
        # Every alias has an address or a certificate name, so the name is tried with each
        if match is None or any(match(wildcard_text_key(name), wildcard_text_key(other)) for other in (*ips, *certs)):
            hosts.append(WatchedSource(
                key=f"alias:{name.lower()}", name=name, kind="alias", addresses=ips, certificates=certs
            ))
    for endpoint_id, name, alias, address in config.docker_hosts:
        covered.add(address)
        names = [n for n in (name, alias) if n] or [None]
        if match is None or any(match(wildcard_text_key(n), wildcard_text_key(address)) for n in names):
            hosts.append(WatchedSource(
                # The address is in the key: an edited URL or alias moves the host's logs to another
                # address, which then starts as a new source rather than looking quiet at once
                key=f"docker:{endpoint_id}@{address}", name=name or alias or address, kind="docker", addresses=(address,)
            ))
    for entry in split_pattern_list(filter_host):
        if _is_address(entry) and entry not in covered:
            covered.add(entry)
            hosts.append(WatchedSource(key=f"address:{entry}", name=entry, kind="address", addresses=(entry,)))

    apps = rule_apps(filter_app)
    if not apps:
        return hosts
    if match is None:
        return [WatchedSource(key=f"app:{app}", name=app, kind="app", app=app, any_host=True) for app in apps]
    return [
        WatchedSource(
            key=f"{h.key}|app:{app}", name=h.name, kind=h.kind, addresses=h.addresses,
            certificates=h.certificates, app=app,
        )
        for h in hosts
        for app in apps
    ]


def _activity_keys(source: WatchedSource) -> tuple[str, ...]:
    """The keys source activity keeps the source's times under: its addresses and certificate keys."""
    from app.services.source_activity import certificate_key

    return source.addresses + tuple(certificate_key(c) for c in source.certificates)


def source_last_seen(source: WatchedSource, activity: Any, by_address: Optional[dict[str, int]] = None) -> Optional[int]:
    """
    When the source last sent a log (microseconds), as Settings -> Sources counts it; None when never.
    by_address is activity.by_address(exclude_kinds={KIND_DOCKER}), read once for many sources.
    """
    if source.app is not None:
        if source.any_host:
            return activity.app_last_seen(source.app)
        if source.kind == "docker":
            return activity.app_last_seen(source.app, source.addresses, kinds={KIND_DOCKER})
        return activity.app_last_seen(source.app, _activity_keys(source), exclude_kinds={KIND_DOCKER})
    if source.kind == "docker":
        return activity.last_seen(source.addresses[0], KIND_DOCKER)
    seen = by_address if by_address is not None else activity.by_address(exclude_kinds={KIND_DOCKER})
    times = [seen[a] for a in _activity_keys(source) if a in seen]
    return max(times) if times else None


def rule_fingerprint(rule: Any) -> str:
    """The settings that make a quiet-source rule watch something else, or report differently."""
    text = "\x1f".join(str(v) for v in (
        rule.name, rule.rule_type, rule.channel_id, rule.filter_host or "", rule.filter_app or "",
        rule.window_seconds, int(bool(rule.notify_recovery)),
    ))
    # Switching to History only counts as a change of target; rules that notify keep their old value
    if not rule.notify:
        text += "\x1fhistory-only"
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def format_duration(seconds: float) -> str:
    """A duration in words a notification can show: "45 s", "42 min", "3 h 5 min", "2 d 4 h"."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h" if hours else f"{days} d"


def format_server_time(us: int) -> str:
    """A time in the server's zone (TZ), as notifications show times."""
    moment = datetime.datetime.fromtimestamp(us / US, tz=datetime.timezone.utc).astimezone(get_server_tzinfo())
    return moment.strftime("%Y-%m-%d %H:%M %Z")


@dataclass
class QuietReport:
    source: WatchedSource
    last_seen_us: Optional[int]


@dataclass
class RecoveryReport:
    source: WatchedSource
    quiet_from_us: Optional[int]
    back_at_us: int


def silence_summary(rule: Any, reports: list[QuietReport], now_us: int) -> str:
    """The Incident History text for sources that went quiet."""
    lines = [f"No logs for {format_duration(rule.window_seconds)} or more from:"]
    for r in reports:
        if r.last_seen_us:
            lines.append(
                f"- **{r.source.label}**: last log {format_server_time(r.last_seen_us)} "
                f"({format_duration((now_us - r.last_seen_us) / US)} ago)"
            )
        else:
            lines.append(f"- **{r.source.label}**: no log since LogShed started watching it")
    return "\n".join(lines)


def recovery_summary(reports: list[RecoveryReport]) -> str:
    """The Incident History text for quiet sources sending logs again."""
    lines = ["Logs are arriving again from:"]
    for r in reports:
        if r.quiet_from_us:
            lines.append(
                f"- **{r.source.label}**: after {format_duration((r.back_at_us - r.quiet_from_us) / US)} without logs"
            )
        else:
            lines.append(f"- **{r.source.label}**")
    return "\n".join(lines)


def silence_notification(rule: Any, reports: list[QuietReport], now_us: int, history_id: Optional[int], app_url: str) -> tuple[str, str]:
    """Title and body of the notice that sources went quiet."""
    from app.core.redactor import redact
    from app.services.alert_incident import format_incident_link

    if len(reports) == 1:
        title = f"LogShed: {rule.name}: {reports[0].source.label} has sent no logs"
    else:
        title = f"LogShed: {rule.name}: {len(reports)} sources have sent no logs"
    body = [silence_summary(rule, reports, now_us)]
    link_line = format_incident_link(app_url, history_id)
    if link_line:
        body.append(link_line)
    return str(redact(title)), str(redact("\n".join(body)))


def recovery_notification(rule: Any, reports: list[RecoveryReport], history_id: Optional[int], app_url: str) -> tuple[str, str]:
    """Title and body of the notice that quiet sources are sending logs again."""
    from app.core.redactor import redact
    from app.services.alert_incident import format_incident_link

    if len(reports) == 1:
        title = f"LogShed: {rule.name}: {reports[0].source.label} is sending logs again"
    else:
        title = f"LogShed: {rule.name}: {len(reports)} sources are sending logs again"
    body = [recovery_summary(reports)]
    link_line = format_incident_link(app_url, history_id)
    if link_line:
        body.append(link_line)
    return str(redact(title)), str(redact("\n".join(body)))


# Logs waiting in the queue and none stored for this long: the writer is stuck, whatever its state
STALLED_WRITER_SECONDS = 60.0


def ingest_blind_reason() -> Optional[str]:
    """Why LogShed cannot see logs arrive just now (so no source may count as quiet), or None."""
    from app.core import lifecycle
    from app.core.pipeline import get_queue, get_queue_consumer

    if not lifecycle.is_ready():
        return "LogShed is not running normally (starting, upgrading or in recovery)"
    consumer = get_queue_consumer()
    if consumer is None:
        return "the log writer is not running"
    if consumer.is_paused:
        return "log writes are paused"
    if consumer.insert_failing:
        return "storing logs is failing"
    if consumer.stalled_seconds() > STALLED_WRITER_SECONDS:
        return "the log writer has stored nothing for a while with logs waiting"
    queue = get_queue()
    if queue.maxsize and queue.qsize() >= queue.maxsize // 2:
        return "the log queue is more than half full"
    return None


@dataclass
class _RuleWatch:
    fingerprint: str
    # When the rule started watching (microseconds)
    armed_us: int
    # Sources quiet longer than the window when it started: watched from their next log (key -> armed_us)
    dormant: dict[str, int] = field(default_factory=dict)
    # Sources reported quiet (key -> their last log when reported, 0 for none)
    quiet: dict[str, int] = field(default_factory=dict)
    # The last check that found the source in maintenance (key -> microseconds)
    maintenance: dict[str, int] = field(default_factory=dict)
    # The sources of the last check; None before the rule's first check in this process
    known: Optional[set[str]] = None


@dataclass
class _Changes:
    """Writes to alert_silence_state from one check."""
    reset_rules: dict[int, tuple[str, int]] = field(default_factory=dict)  # rule -> (fingerprint, armed_us)
    upserts: list[tuple[int, str, str, str, int]] = field(default_factory=list)
    deletes: list[tuple[int, str]] = field(default_factory=list)
    forget_rules: list[int] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.reset_rules or self.upserts or self.deletes or self.forget_rules)


class SilenceWatcher:
    """Checks the quiet-source rules every CHECK_INTERVAL seconds (one background task)."""

    CHECK_INTERVAL = 30.0
    # Wall time and monotonic time between two checks differing by more than this is a clock jump
    CLOCK_JUMP_SECONDS = 60.0
    # A check this long after the previous one (a stalled event loop, a paused VM) may run before
    # the logs that arrived meanwhile are stored: it counts as a spell LogShed could not see
    CHECK_GAP_SECONDS = 90.0

    def __init__(
        self,
        db_path: Union[str, Path],
        clock: Optional[Clock] = None,
        activity: Any = None,
        evaluator: Any = None,
        blind_reason: Optional[Callable[[], Optional[str]]] = None,
    ):
        self.db_path = Path(db_path)
        self.clock = clock or SystemClock()
        self._activity = activity
        self._evaluator = evaluator
        self._blind_reason = blind_reason or ingest_blind_reason
        self._started_us: Optional[int] = None
        self._blind_until_us = 0
        # When the clock last went back: last-seen times after it were taken before the change
        self._back_at_us: Optional[int] = None
        self._blind_note: Optional[str] = None
        self._last_tick: Optional[tuple[int, float]] = None
        self._watches: dict[int, _RuleWatch] = {}
        self._saved: Optional[dict[int, dict[str, tuple[str, str, int]]]] = None
        self._unsaved = _Changes()
        self._rules_seen = False
        self._quiet_now: list[tuple[WatchedSource, Optional[int], str]] = []
        self._stop_event = asyncio.Event()

    # The worker -------------------------------------------------------------------------------

    def start_watching(self) -> None:
        """Mark the moment LogShed could first receive logs: every source waits one window from here."""
        if self._started_us is None:
            self._started_us = self.clock.wall_us()

    async def run(self) -> None:
        self.start_watching()
        while not self._stop_event.is_set():
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error(f"Checking the quiet-source alert rules failed (tried again in {self.CHECK_INTERVAL:.0f}s): {exc}")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.CHECK_INTERVAL)
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        self._stop_event.set()

    def forget_rule(self, rule_id: int) -> None:
        """Start a rule afresh at the next check (it was enabled again, or edited)."""
        self._watches.pop(rule_id, None)
        if self._saved is not None:
            self._saved.pop(rule_id, None)

    def quiet_sources(self) -> list[tuple[WatchedSource, Optional[int], str]]:
        """(source, last seen in microseconds, rule name) for every source reported quiet and still quiet."""
        return list(self._quiet_now)

    def has_rules(self) -> bool:
        return self._rules_seen

    # One check --------------------------------------------------------------------------------

    def _get_activity(self):
        if self._activity is None:
            from app.services.source_activity import get_source_activity
            return get_source_activity()
        return self._activity

    def _get_evaluator(self):
        if self._evaluator is None:
            from app.services.alert_evaluator import get_alert_evaluator
            return get_alert_evaluator()
        return self._evaluator

    def _note_blind(self, now_us: int, reason: str) -> None:
        self._blind_until_us = now_us
        if self._blind_note != reason:
            logger.info(f"Quiet-source alert rules wait: {reason}. Each source is watched for one more window afterwards.")
            self._blind_note = reason

    async def check(self) -> None:
        """Check every enabled quiet-source rule once, and send what is due."""
        self.start_watching()
        now_us = self.clock.wall_us()
        mono = self.clock.monotonic()
        previous, self._last_tick = self._last_tick, (now_us, mono)
        if previous is not None:
            wall_step = (now_us - previous[0]) / US
            mono_step = mono - previous[1]
            if mono_step > self.CHECK_GAP_SECONDS:
                self._note_blind(now_us, f"no check ran for {format_duration(mono_step)}")
                return
            if abs(wall_step - mono_step) > self.CLOCK_JUMP_SECONDS:
                self._note_blind(now_us, f"the clock jumped by {format_duration(abs(wall_step - mono_step))}")
                if wall_step < mono_step:
                    self._back_at_us = now_us
                    await self._clock_went_back(now_us)
                return
        reason = self._blind_reason()
        if reason:
            self._note_blind(now_us, reason)
            return
        if self._blind_note is not None:
            logger.info("Quiet-source alert rules: logs are being received again.")
            self._blind_note = None

        rules = self._get_evaluator().silence_rules()
        activity = self._get_activity()
        self._rules_seen = bool(rules)
        if not rules:
            changes = _Changes(forget_rules=list(self._watches))
            self._watches.clear()
            self._quiet_now = []
            activity.set_watched((), ())
            await self._save(changes)
            return

        if self._saved is None:
            self._saved = await asyncio.to_thread(self._read_saved)
        config, maintenance_all = await asyncio.to_thread(self._read_config)

        apps: set[str] = set()
        addresses: set[str] = set()
        changes = _Changes()
        fired: list[tuple[Any, list[QuietReport]]] = []
        recovered: list[tuple[Any, list[RecoveryReport]]] = []
        quiet_now: list[tuple[WatchedSource, Optional[int], str]] = []
        live_ids = {rule.id for rule in rules}
        by_address = activity.by_address(exclude_kinds={KIND_DOCKER})

        for rule_id in [rid for rid in self._watches if rid not in live_ids]:
            # Disabled or deleted: nothing more is reported for it
            del self._watches[rule_id]
            changes.forget_rules.append(rule_id)

        for rule in rules:
            sources = resolve_sources(rule.filter_host, rule.filter_app, config)
            apps.update(s.app for s in sources if s.app)
            addresses.update(a for s in sources if s.kind == "address" for a in s.addresses)
            last_seen = {s.key: source_last_seen(s, activity, by_address) for s in sources}
            watch = self._watch_for(rule, sources, last_seen, now_us, changes)
            window_us = rule.window_seconds * US
            if watch.known is not None:
                # A source new to the rule (an alias added or renamed): treated as when the rule starts
                for source in sources:
                    last = self._effective(last_seen[source.key], now_us)
                    if source.key not in watch.known and source.key not in watch.quiet and source.key not in watch.dormant and (
                        last is None or now_us - last >= window_us
                    ):
                        watch.dormant[source.key] = now_us
                        changes.upserts.append((rule.id, source.key, watch.fingerprint, "dormant", now_us))
            watch.known = set(last_seen)
            floor = max(watch.armed_us, self._started_us or 0, self._blind_until_us)
            rule_fired: list[QuietReport] = []
            rule_recovered: list[RecoveryReport] = []
            for source in sources:
                last = self._effective(last_seen[source.key], now_us)
                if source.key in watch.dormant:
                    if last is not None and last >= watch.dormant[source.key]:
                        del watch.dormant[source.key]
                        changes.deletes.append((rule.id, source.key))
                    continue
                if source.key in watch.quiet:
                    reported = watch.quiet[source.key]
                    if last is not None and last > reported:
                        del watch.quiet[source.key]
                        changes.deletes.append((rule.id, source.key))
                        if rule.notify_recovery:
                            rule_recovered.append(RecoveryReport(source, reported or None, last))
                    else:
                        quiet_now.append((source, last, rule.name))
                    continue
                if maintenance_all or self._in_maintenance(source):
                    watch.maintenance[source.key] = now_us
                    continue
                since = max(last or 0, floor, watch.maintenance.get(source.key, 0))
                if now_us - since >= window_us:
                    watch.quiet[source.key] = last or 0
                    changes.upserts.append((rule.id, source.key, watch.fingerprint, "quiet", last or 0))
                    rule_fired.append(QuietReport(source, last))
                    quiet_now.append((source, last, rule.name))
            # Sources the rule no longer covers (renamed, removed) are dropped without a notice
            keys = set(last_seen)
            for gone in [k for k in (*watch.dormant, *watch.quiet) if k not in keys]:
                watch.dormant.pop(gone, None)
                watch.quiet.pop(gone, None)
                changes.deletes.append((rule.id, gone))
            for gone in [k for k in watch.maintenance if k not in keys]:
                del watch.maintenance[gone]
            if rule_fired:
                fired.append((rule, rule_fired))
            if rule_recovered:
                recovered.append((rule, rule_recovered))

        activity.set_watched(apps, addresses)
        self._quiet_now = quiet_now
        await self._save(changes)
        for rule, reports in fired:
            await self._dispatch(rule, "silence", reports, now_us, maintenance_all)
        for rule, reports in recovered:
            await self._dispatch(rule, "recovery", reports, now_us, maintenance_all)

    def _effective(self, last: Optional[int], now_us: int) -> Optional[int]:
        """
        A last-seen time after now was taken before the clock went back (during this run, or before
        a restart): it counts as just before that moment, so it neither keeps the source alive until
        the clock catches up nor reads as a new log.
        """
        if last is None or last <= now_us:
            return last
        return (self._back_at_us or self._started_us or now_us) - 1

    async def _clock_went_back(self, now_us: int) -> None:
        """
        Times saved before the clock went back lie in the future: a dormant or reported source would
        wait for the clock to catch up before its next log counted. They are moved back to now.
        """
        if self._started_us is not None:
            self._started_us = min(self._started_us, now_us)
        changes = _Changes()
        for rule_id, watch in self._watches.items():
            for state, times in (("dormant", watch.dormant), ("quiet", watch.quiet)):
                for key, since in times.items():
                    if since > now_us:
                        times[key] = now_us
                        changes.upserts.append((rule_id, key, watch.fingerprint, state, now_us))
            if watch.armed_us > now_us:
                watch.armed_us = now_us
            for key, since in watch.maintenance.items():
                watch.maintenance[key] = min(since, now_us)
        await self._save(changes)

    def _watch_for(
        self, rule: Any, sources: list[WatchedSource], last_seen: dict[str, Optional[int]], now_us: int, changes: _Changes
    ) -> _RuleWatch:
        """The rule's state: kept, read back from before a restart, or new (sources already quiet are dormant)."""
        fingerprint = rule_fingerprint(rule)
        watch = self._watches.get(rule.id)
        if watch is not None and watch.fingerprint == fingerprint:
            return watch
        saved = (self._saved or {}).pop(rule.id, None) if watch is None else None
        if saved and saved.get("", ("", "", 0))[0] == fingerprint:
            watch = _RuleWatch(fingerprint=fingerprint, armed_us=saved[""][2])
            start = self._started_us or now_us
            watch.armed_us = min(watch.armed_us, start)
            for key, (fp, state, since) in saved.items():
                if not key or fp != fingerprint:
                    continue
                # Saved before the clock went back: as if saved at start-up
                since = min(since, start)
                if state == "dormant":
                    watch.dormant[key] = since
                elif state == "quiet":
                    watch.quiet[key] = since
        else:
            watch = _RuleWatch(fingerprint=fingerprint, armed_us=now_us)
            changes.reset_rules[rule.id] = (fingerprint, now_us)
            window_us = rule.window_seconds * US
            for source in sources:
                last = self._effective(last_seen[source.key], now_us)
                if last is None or now_us - last >= window_us:
                    watch.dormant[source.key] = now_us
                    changes.upserts.append((rule.id, source.key, fingerprint, "dormant", now_us))
        self._watches[rule.id] = watch
        return watch

    @staticmethod
    def _in_maintenance(source: WatchedSource) -> bool:
        """Whether a running maintenance window with a target covers the source (in memory)."""
        from app.services.maintenance_service import has_targeted_maintenance, in_targeted_maintenance

        if not has_targeted_maintenance():
            return False
        app = source.app
        if source.any_host:
            return in_targeted_maintenance(None, None, app)
        return any(in_targeted_maintenance(source.name, address, app) for address in source.addresses) or (
            not source.addresses and in_targeted_maintenance(source.name, None, app)
        )

    # Database work (worker threads) -----------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        from app.api.deps import get_thread_connection
        return get_thread_connection(self.db_path)

    def _read_config(self) -> tuple[ConfiguredSources, bool]:
        from app.services.maintenance_service import get_maintenance_status

        conn = self._connect()
        return read_configured_sources(conn), get_maintenance_status(conn).silences_all_alerts

    def _read_saved(self) -> dict[int, dict[str, tuple[str, str, int]]]:
        saved: dict[int, dict[str, tuple[str, str, int]]] = {}
        for rule_id, key, fp, state, since in self._connect().execute(
            "SELECT rule_id, source_key, fingerprint, state, since_us FROM alert_silence_state"
        ).fetchall():
            saved.setdefault(int(rule_id), {})[str(key)] = (str(fp), str(state), int(since))
        return saved

    async def _save(self, changes: _Changes) -> None:
        """
        Write a check's changes, with any a failed write left over. A failure is logged and kept for
        the next check, so the notices of this one are still sent (memory holds what was reported).
        """
        pending, self._unsaved = self._unsaved, _Changes()
        merged = _Changes(
            reset_rules={**pending.reset_rules, **changes.reset_rules},
            upserts=pending.upserts + changes.upserts,
            deletes=pending.deletes + changes.deletes,
            forget_rules=pending.forget_rules + changes.forget_rules,
        )
        if not merged:
            return
        try:
            await asyncio.to_thread(self._write_changes, merged)
        except Exception as exc:
            self._unsaved = merged
            logger.warning(f"Could not save what the quiet-source alert rules reported (tried again next check): {exc}")

    def _write_changes(self, changes: _Changes) -> None:
        conn = self._connect()
        with conn:
            for rule_id in changes.forget_rules:
                conn.execute("DELETE FROM alert_silence_state WHERE rule_id = ?", (rule_id,))
            for rule_id, (fingerprint, armed_us) in changes.reset_rules.items():
                conn.execute("DELETE FROM alert_silence_state WHERE rule_id = ?", (rule_id,))
                conn.execute(
                    "INSERT OR IGNORE INTO alert_silence_state (rule_id, source_key, fingerprint, state, since_us)"
                    " SELECT ?, '', ?, 'armed', ? WHERE EXISTS (SELECT 1 FROM alert_rules WHERE id = ?)",
                    (rule_id, fingerprint, armed_us, rule_id),
                )
            conn.executemany("DELETE FROM alert_silence_state WHERE rule_id = ? AND source_key = ?", changes.deletes)
            conn.executemany(
                "INSERT INTO alert_silence_state (rule_id, source_key, fingerprint, state, since_us)"
                " SELECT ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM alert_rules WHERE id = ?)"
                " ON CONFLICT(rule_id, source_key) DO UPDATE SET"
                " fingerprint = excluded.fingerprint, state = excluded.state, since_us = excluded.since_us",
                [(*row, row[0]) for row in changes.upserts],
            )

    # Reporting --------------------------------------------------------------------------------

    async def _dispatch(self, rule: Any, event: str, reports: list, now_us: int, maintenance_all: bool) -> None:
        """Record the rule's history row and trigger state, then send the notice (outside maintenance)."""
        from app.core.config import get_cached_setting
        from app.services.notifier import get_notifier

        now_iso = datetime.datetime.fromtimestamp(now_us / US, tz=datetime.timezone.utc).isoformat()
        if event == "silence":
            summary = silence_summary(rule, reports, now_us)
        else:
            summary = recovery_summary(reports)
        try:
            history_id = await asyncio.to_thread(self._record, rule, event, len(reports), summary, now_iso)
        except Exception as exc:
            logger.error(f"Failed to record the quiet-source alert of rule {rule.id}: {exc}")
            history_id = None
        labels = ", ".join(r.source.label for r in reports)
        if event == "silence":
            logger.warning(f"Alert rule '{rule.name}': no logs for {format_duration(rule.window_seconds)} from {labels}")
        else:
            logger.info(f"Alert rule '{rule.name}': logs are arriving again from {labels}")
        if not rule.notify:
            return
        if maintenance_all:
            logger.info(f"Maintenance window for every source active: skipping notification dispatch for alert rule '{rule.name}'")
            return
        app_url = str(get_cached_setting("app_url", "")).strip().rstrip("/")
        if event == "silence":
            title, body = silence_notification(rule, reports, now_us, history_id, app_url)
        else:
            title, body = recovery_notification(rule, reports, history_id, app_url)
        try:
            await get_notifier().send_notification(title=title, body=body, channel_id=rule.channel_id)
        except Exception as exc:
            logger.error(f"Failed to dispatch alert notification for {rule.name}: {exc}")

    def _record(self, rule: Any, event: str, count: int, summary: str, now_iso: str) -> Optional[int]:
        conn = self._connect()
        with conn:
            cur = conn.execute(
                """
                INSERT INTO alert_history
                (rule_id, rule_name, channel_id, trigger_count, sample_log, sample_log_id, incident_summary,
                 ai_enrichment, ai_model, ai_audit_id, triggered_at, event)
                VALUES (?, ?, ?, ?, NULL, NULL, ?, 0, NULL, NULL, ?, ?)
                """,
                (rule.id, rule.name, rule.channel_id, count, summary, now_iso, event),
            )
            if event == "silence":
                conn.execute(
                    "UPDATE alert_rules SET last_triggered_at = ?, trigger_count = trigger_count + 1 WHERE id = ?",
                    (now_iso, rule.id),
                )
        return cur.lastrowid


_watcher: Optional[SilenceWatcher] = None


def get_silence_watcher() -> Optional[SilenceWatcher]:
    """The running watcher, or None before start-up."""
    return _watcher


def set_silence_watcher(watcher: Optional[SilenceWatcher]) -> None:
    global _watcher
    _watcher = watcher


def preview_sources(
    filter_host: Optional[str], filter_app: Optional[str], window_seconds: int, config: ConfiguredSources,
    activity: Any, now_us: Optional[int] = None,
) -> list[tuple[WatchedSource, Optional[int], Optional[bool]]]:
    """
    (source, last seen, quiet longer than the window now) for each source a rule would watch; None
    for an app not heard yet, whose time may simply not be kept yet.
    """
    now = now_us if now_us is not None else int(time.time() * US)
    by_address = activity.by_address(exclude_kinds={KIND_DOCKER})
    result = []
    for source in resolve_sources(filter_host, filter_app, config):
        last = source_last_seen(source, activity, by_address)
        if last is None:
            result.append((source, None, None if source.app else True))
        else:
            result.append((source, last, now - last >= window_seconds * US))
    return result
