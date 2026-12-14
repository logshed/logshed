"""
The figures behind the Storage page's Insights tab: logs per day by severity, each day file's
size, the top hosts and apps per day, errors and warnings per host per day, the busy hours of the
week and what the drop rules dropped per day.

Read from the catalogue's hourly counts (a sealed day file's never change, so each is read once
and kept, already folded into local days) and from the open day files, worked out when asked and
kept for a few minutes. Days and hours are the server's time zone (TZ): each hourly count goes to
the local day and hour its start falls in, which is exact for zones whole hours from UTC (in a
zone a half hour off, a count goes to the hour its UTC hour starts in). Drop counts are kept per
UTC day, and day files are UTC days.
"""

import datetime
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

from app.core.migrations import get_connection
from app.core.utils import get_server_timezone_name, get_server_tzinfo
from app.services import log_store
from app.services.log_query import NO_APP_NAME

logger = logging.getLogger(__name__)

TOP_N = 5
# Severities 0 (emergency) to 3 (error) count as errors, 4 as warnings
ERROR_MAX_SEVERITY = 3
WARNING_SEVERITY = 4
# How long a working-out is reused (the open day files are counted again after it)
MAX_AGE = 300.0


@dataclass
class _Folded:
    """One day file's counts folded into local days, hosts and apps."""

    by_severity: dict[str, list[int]] = field(default_factory=dict)  # local day -> 8 counts
    hosts: dict[tuple[str, str], int] = field(default_factory=dict)  # (local day, host)
    apps: dict[tuple[str, str], int] = field(default_factory=dict)  # (local day, app)
    problems: dict[tuple[str, str], list[int]] = field(default_factory=dict)  # (local day, host) -> [errors, warnings]
    week: list[int] = field(default_factory=lambda: [0] * 168)  # Monday 00:00 first


@dataclass
class Series:
    """The top names over the period and, per day, each one's count and the rest's."""

    names: list[str]
    days: list[tuple[str, list[int], int]]  # (day, a count per name, other)


@dataclass
class HostProblems:
    names: list[str]
    days: list[tuple[str, list[int], list[int]]]  # (day, errors per name, warnings per name)


@dataclass
class DropRuleName:
    id: int
    name: str


@dataclass
class Drops:
    rules: list[DropRuleName]
    days: list[tuple[str, list[int], int]]  # (UTC day, a count per rule, other rules)


@dataclass
class DayFile:
    day: str  # UTC
    state: str
    logs: int
    size_bytes: int


@dataclass
class Insights:
    as_of: str
    timezone: Optional[str]
    days: list[tuple[str, list[int]]]  # (local day, counts by severity 0 to 7), oldest first
    day_files: list[DayFile]
    hosts: Series
    apps: Series
    host_problems: HostProblems
    busy_hours: list[list[int]]  # 7 days (Monday first) x 24 hours
    drops: Drops
    earlier_logs: int = 0  # logs whose own time is before the first day shown (a clock not yet set)
    took_ms: int = 0


class _LocalHours:
    """Local day, weekday and hour of UTC hour starts, remembered (a period has a few hundred)."""

    def __init__(self, tz: datetime.tzinfo):
        self._tz = tz
        self._seen: dict[int, tuple[str, int]] = {}

    def __call__(self, hour_s: int) -> tuple[str, int]:
        found = self._seen.get(hour_s)
        if found is None:
            local = datetime.datetime.fromtimestamp(hour_s, tz=self._tz)
            found = self._seen[hour_s] = (local.date().isoformat(), local.weekday() * 24 + local.hour)
        return found


def _fold(rows: list[log_store.HourlyCount], local: _LocalHours) -> _Folded:
    out = _Folded()
    for hour_s, host, app, severity, count in rows:
        day, week_hour = local(hour_s)
        host = host or "unknown"
        # As the app filters name them (an untagged syslog line is stored as "unknown", not here)
        app = app or NO_APP_NAME
        sev = min(max(int(severity), 0), 7)
        out.by_severity.setdefault(day, [0] * 8)[sev] += count
        out.hosts[(day, host)] = out.hosts.get((day, host), 0) + count
        out.apps[(day, app)] = out.apps.get((day, app), 0) + count
        if sev <= WARNING_SEVERITY:
            pair = out.problems.setdefault((day, host), [0, 0])
            pair[0 if sev <= ERROR_MAX_SEVERITY else 1] += count
        out.week[week_hour] += count
    return out


def _top(totals: dict[str, int]) -> list[str]:
    ranked = sorted(((n, c) for n, c in totals.items() if c > 0), key=lambda kv: (-kv[1], kv[0].lower()))
    return [n for n, _ in ranked[:TOP_N]]


def _series(per_day: dict[tuple[str, str], int], days: list[str]) -> Series:
    totals: dict[str, int] = {}
    for (_, name), count in per_day.items():
        totals[name] = totals.get(name, 0) + count
    names = _top(totals)
    by_day: dict[str, dict[str, int]] = {}
    for (day, name), count in per_day.items():
        by_day.setdefault(day, {})[name] = count
    rows = []
    for day in days:
        counts = by_day.get(day, {})
        top = [counts.get(n, 0) for n in names]
        rows.append((day, top, sum(counts.values()) - sum(top)))
    return Series(names, rows)


def _host_problems(per_day: dict[tuple[str, str], list[int]], days: list[str]) -> HostProblems:
    totals: dict[str, int] = {}
    for (_, host), (errors, warnings) in per_day.items():
        totals[host] = totals.get(host, 0) + errors + warnings
    names = _top(totals)
    rows = []
    for day in days:
        rows.append((
            day,
            [per_day.get((day, n), [0, 0])[0] for n in names],
            [per_day.get((day, n), [0, 0])[1] for n in names],
        ))
    return HostProblems(names, rows)


def _day_range(first: str, last: str) -> list[str]:
    start = datetime.date.fromisoformat(first)
    end = datetime.date.fromisoformat(last)
    return [(start + datetime.timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]


def _drops(conn: sqlite3.Connection, last_day: str) -> Drops:
    """Each rule's drops per UTC day, from the first day with any (the prune keeps the retention period)."""
    rows = conn.execute(
        "SELECT d.day, d.rule_id, r.name, d.count FROM drop_rule_daily_counts d "
        "JOIN drop_rules r ON r.id = d.rule_id WHERE d.day <= ?",
        (last_day,),
    ).fetchall()
    if not rows:
        return Drops([], [])
    totals: dict[int, int] = {}
    names: dict[int, str] = {}
    per_day: dict[str, dict[int, int]] = {}
    for day, rule_id, name, count in rows:
        totals[rule_id] = totals.get(rule_id, 0) + count
        names[rule_id] = name or f"Rule {rule_id}"
        per_day.setdefault(day, {})[rule_id] = count
    top = sorted((r for r in totals if totals[r] > 0), key=lambda r: (-totals[r], r))[:TOP_N]
    days = []
    for day in _day_range(min(per_day), last_day):
        counts = per_day.get(day, {})
        shown = [counts.get(r, 0) for r in top]
        days.append((day, shown, sum(counts.values()) - sum(shown)))
    return Drops([DropRuleName(r, names[r]) for r in top], days)


class _Store:
    """The folded counts of sealed day files and the latest working-out, shared by requests."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.sealed: dict[str, tuple[tuple, _Folded]] = {}
        self.latest: Optional[tuple[tuple, float, Insights]] = None


_store = _Store()


def forget() -> None:
    """Drop everything kept (tests)."""
    global _store
    _store = _Store()


def work_out(
    db_path: Union[str, Path],
    tz: Optional[datetime.tzinfo] = None,
    now: Optional[float] = None,
    max_age: float = MAX_AGE,
) -> Insights:
    """The insights over every stored day, reusing a working-out less than max_age seconds old."""
    tz = tz or get_server_tzinfo()
    now = time.time() if now is None else now
    store = _store
    with store.lock:
        conn = get_connection(Path(db_path))
        try:
            counted = log_store.counted_days(conn)
            key = (tuple((d.day, d.stamp) for d in counted), str(tz))
            if store.latest and store.latest[0] == key and now - store.latest[1] < max_age:
                return store.latest[2]
            started = time.monotonic()
            found = _work_out(conn, counted, tz, now, store)
            found.took_ms = int((time.monotonic() - started) * 1000)
            store.latest = (key, now, found)
        finally:
            conn.close()
    if found.took_ms > 2000:
        logger.info(f"Working out the storage insights took {found.took_ms} ms.")
    return found


def _work_out(
    conn: sqlite3.Connection, counted: list[log_store.CountedDay], tz: datetime.tzinfo, now: float, store: _Store
) -> Insights:
    local = _LocalHours(tz)
    folded: list[_Folded] = []
    kept: dict[str, tuple[tuple, _Folded]] = {}
    for day in counted:
        # Folded into local days, so a kept day is only good for the zone it was folded in
        stamp = (day.stamp, str(tz))
        cached = store.sealed.get(day.day)
        if day.sealed and cached and cached[0] == stamp:
            part = cached[1]
        else:
            part = _fold(log_store.hourly_counts(conn, day), local)
        if day.sealed:
            kept[day.day] = (stamp, part)
        folded.append(part)
    # Only the files still stored stay remembered
    store.sealed = kept

    by_severity: dict[str, list[int]] = {}
    hosts: dict[tuple[str, str], int] = {}
    apps: dict[tuple[str, str], int] = {}
    problems: dict[tuple[str, str], list[int]] = {}
    week = [0] * 168
    for part in folded:
        for day, counts in part.by_severity.items():
            into = by_severity.setdefault(day, [0] * 8)
            for i, c in enumerate(counts):
                into[i] += c
        for k, c in part.hosts.items():
            hosts[k] = hosts.get(k, 0) + c
        for k, c in part.apps.items():
            apps[k] = apps.get(k, 0) + c
        for k, (e, w) in part.problems.items():
            pair = problems.setdefault(k, [0, 0])
            pair[0] += e
            pair[1] += w
        for i, c in enumerate(part.week):
            week[i] += c

    today = datetime.datetime.fromtimestamp(now, tz=tz).date().isoformat()
    # The days shown start the local day before the oldest stored day file's (a log's own time can be
    # a little earlier than when it was received). A log dated earlier still (a device sending 1970
    # before its clock is set) is counted apart, or one such log would stretch every chart over decades.
    earlier = 0
    if counted:
        oldest = datetime.datetime.fromisoformat(min(d.day for d in counted)).replace(tzinfo=datetime.timezone.utc)
        first_shown = (oldest.astimezone(tz).date() - datetime.timedelta(days=1)).isoformat()
        earlier = sum(sum(c) for d, c in by_severity.items() if d < first_shown)
        by_severity = {d: c for d, c in by_severity.items() if d >= first_shown}
        hosts = {k: c for k, c in hosts.items() if k[0] >= first_shown}
        apps = {k: c for k, c in apps.items() if k[0] >= first_shown}
        problems = {k: v for k, v in problems.items() if k[0] >= first_shown}
    # A log's own time can be later than now (a sender's clock ahead): its day is shown too
    days = _day_range(min(by_severity), max(max(by_severity), today)) if by_severity else []

    day_files = [
        DayFile(f.day, f.state, f.row_count or 0, f.size_bytes or 0)
        for f in reversed(log_store.files(conn))
    ]
    drops = _drops(conn, datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).date().isoformat())

    return Insights(
        as_of=datetime.datetime.fromtimestamp(now, tz=datetime.timezone.utc).isoformat(),
        timezone=get_server_timezone_name(),
        days=[(d, by_severity.get(d, [0] * 8)) for d in days],
        day_files=day_files,
        hosts=_series(hosts, days),
        apps=_series(apps, days),
        host_problems=_host_problems(problems, days),
        busy_hours=[week[d * 24:(d + 1) * 24] for d in range(7)],
        drops=drops,
        earlier_logs=earlier,
    )
