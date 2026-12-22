"""
Log counts per time bucket for the Console's volume histogram.

The range is the Console's own (its From and To; with no From, from the oldest stored log, as the
Console's All Time lists everything kept), cut into about 60 buckets on the server's clock. Ranges over 12 hours use whole hours or more, so a sealed
day's counts come from the catalogue instead of its file (log_store.histogram).
"""

import bisect
import datetime
import math
import sqlite3
from dataclasses import dataclass
from typing import Optional

from app.services import log_store
from app.services.log_query import LogFilter

# The window shown when the Console has no start time (All Time)
DEFAULT_WINDOW = datetime.timedelta(hours=1)  # with no From and nothing stored before the end
# About this many bars at most; the bucket is the smallest step that keeps within it
MAX_BUCKETS = 60
# Bucket sizes in seconds. Every size under a day divides 30 minutes or a day, so buckets line up
# with the server clock's hours and midnights in every zone (offsets are whole quarter hours,
# and clock changes move by 30 or 60 minutes).
BUCKET_SECONDS = (
    1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800,
    3600, 7200, 10800, 21600, 43200, 86400, 2 * 86400, 7 * 86400,
    14 * 86400, 30 * 86400, 91 * 86400, 365 * 86400,
)
HOUR = 3600
DAY = 86400
# Ranges longer than this are cut to the stored logs' times (clamp_to_stored)
CLAMP_SPAN = 366 * 86400
# Above this span, buckets are whole hours or more, which the catalogue can count
CATALOGUE_SPAN = 12 * HOUR

SEVERITY_GROUPS = ("error", "warning", "info", "debug")

# The chart is a side view: a count that takes longer than this stops (HTTP 504), and the chart
# asks for a shorter range instead of holding a database thread while the list searches. Counts
# of parts that cannot change are remembered (log_store.histogram), so a later count can finish.
HISTOGRAM_TIME_LIMIT_SECONDS = 10.0
HISTOGRAM_TIME_LIMIT_DETAIL = "Too many logs to count quickly: pick a shorter time range."


def severity_group(severity: int) -> str:
    """The histogram's group for a syslog severity: emergency to error, warning, notice and info, debug."""
    if severity <= 3:
        return "error"
    if severity == 4:
        return "warning"
    if severity <= 6:
        return "info"
    return "debug"


@dataclass(frozen=True)
class Bucket:
    # UTC epoch seconds; the first and last bucket are cut to the range
    start: int
    end: int
    counts: dict[str, int]


@dataclass(frozen=True)
class Histogram:
    range_from: int
    range_to: int
    bucket_seconds: int
    buckets: list[Bucket]


def choose_bucket(span_s: float) -> int:
    """The smallest bucket size that gives at most MAX_BUCKETS buckets (whole hours above 12 hours)."""
    for size in BUCKET_SECONDS:
        if size < HOUR and span_s > CATALOGUE_SPAN:
            continue
        if span_s / size <= MAX_BUCKETS:
            return size
    return BUCKET_SECONDS[-1]


def bucket_edges(range_from: int, range_to: int, size: int, tz: datetime.tzinfo) -> list[int]:
    """
    Bucket edges (UTC epoch seconds) from the edge at or before range_from to the first edge after
    range_to. Buckets under a day are all the same length, placed so they start at even times of
    the server clock (the hour, or a multiple of the size since midnight) at range_from; across a
    clock change, buckets of 2 hours or more then start an hour off. Day buckets start at the
    server's midnight and last a calendar day (23 or 25 hours on a clock change).
    """
    start = datetime.datetime.fromtimestamp(range_from, tz)
    if size < DAY:
        offset = int(start.utcoffset().total_seconds()) if start.utcoffset() else 0
        # An edge e satisfies (e + offset) % size == 0: a multiple of the size on the zone's clock
        first = range_from - (range_from + offset) % size
        edges = list(range(first, range_to + 1, size))
        if edges[-1] <= range_to:
            edges.append(edges[-1] + size)
        return edges

    days = size // DAY
    wall = start.replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
    edges = []
    while True:
        edge = _wall_to_epoch(wall, tz)
        edges.append(edge)
        if edge > range_to:
            return edges
        wall += datetime.timedelta(days=days)


def _wall_to_epoch(wall: datetime.datetime, tz: datetime.tzinfo) -> int:
    """The moment the zone's clock shows wall (its first time, if shown twice; just after a skipped time)."""
    return int(wall.replace(tzinfo=tz, fold=0).timestamp())


def histogram_range(
    log_filter: LogFilter, now: datetime.datetime, oldest_stored: Optional[int] = None
) -> tuple[int, int]:
    """
    The time range (UTC epoch seconds) the histogram shows for a filter: its From and To, with
    now for a missing To, and for a missing From the oldest stored log's time (oldest_stored),
    or the hour before the end when nothing is stored before it.
    """
    # Rounded up: a To inside a second (a zoomed bar ends a millisecond before the next) keeps
    # that second's bucket whole
    end = math.ceil(_epoch_exact(log_filter.to_ts)) if log_filter.to_ts else int(now.timestamp())
    if log_filter.from_ts:
        start = _epoch(log_filter.from_ts)
    elif oldest_stored is not None and oldest_stored < end:
        start = oldest_stored
    else:
        start = end - int(DEFAULT_WINDOW.total_seconds())
    return start, max(end, start + 1)


def clamp_to_stored(conn: sqlite3.Connection, range_from: int, range_to: int, now_s: int) -> tuple[int, int]:
    """
    A range over a year cut to the stored logs' own times (the oldest log's, and the later of now
    and the newest log's), so a year typed by mistake into From or To (the Console applies each
    edit) does not ask for thousands of buckets; nothing outside that span is stored. Shorter
    ranges are kept as they are; a long range with no stored log, or still over a year, keeps
    its last year.
    """
    if range_to - range_from <= CLAMP_SPAN:
        return range_from, range_to
    oldest_us, newest_us = log_store.stored_time_span(conn)
    if oldest_us is not None and newest_us is not None:
        oldest, latest = oldest_us // 1_000_000, max(now_s, -(-newest_us // 1_000_000))
        start, end = max(range_from, oldest), min(range_to, latest)
        if end - start > 0 and end - start <= CLAMP_SPAN:
            return start, end
    # No stored log in the range (or more than a year of them): its last year
    return max(range_from, range_to - CLAMP_SPAN), range_to


def _epoch_exact(stored_iso: str) -> float:
    return datetime.datetime.fromisoformat(stored_iso).timestamp()


def _epoch(stored_iso: str) -> int:
    return int(datetime.datetime.fromisoformat(stored_iso).timestamp())


def build_histogram(
    conn: sqlite3.Connection,
    log_filter: LogFilter,
    tz: datetime.tzinfo,
    now: Optional[datetime.datetime] = None,
) -> Histogram:
    """Counts by severity group in each bucket of the filter's range (see the module docstring)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    oldest_us = None if log_filter.from_ts else log_store.stored_time_span(conn)[0]
    oldest = oldest_us // 1_000_000 if oldest_us is not None else None
    range_from, range_to = clamp_to_stored(conn, *histogram_range(log_filter, now, oldest), int(now.timestamp()))
    size = choose_bucket(range_to - range_from)
    edges = bucket_edges(range_from, range_to, size, tz)
    # The range's own bounds apply as well as the buckets'
    bounded = LogFilter(
        query=log_filter.query,
        sources=log_filter.sources,
        apps=log_filter.apps,
        exclude_sources=log_filter.exclude_sources,
        exclude_apps=log_filter.exclude_apps,
        severity_max=log_filter.severity_max,
        from_ts=log_filter.from_ts or datetime.datetime.fromtimestamp(range_from, datetime.timezone.utc).isoformat(),
        to_ts=log_filter.to_ts,
    )
    by_severity = log_store.histogram(conn, bounded, edges)
    buckets = []
    for i, counts in enumerate(by_severity):
        grouped = dict.fromkeys(SEVERITY_GROUPS, 0)
        for severity, cnt in counts.items():
            grouped[severity_group(severity)] += cnt
        buckets.append(
            Bucket(start=max(edges[i], range_from), end=min(edges[i + 1], range_to), counts=grouped)
        )
    # Edges come from range_from's bucket to the one holding range_to. When range_to is an edge,
    # the last bucket has no width: the logs stamped exactly at range_to (the filter's end is
    # inclusive) go into the bucket before it
    while len(buckets) > 1 and buckets[-1].start >= buckets[-1].end:
        empty = buckets.pop()
        for group, cnt in empty.counts.items():
            buckets[-1].counts[group] += cnt
    return Histogram(range_from=range_from, range_to=range_to, bucket_seconds=size, buckets=buckets)


# A pattern chart's smallest bars: the miner's 15-minute slots, or whole hours once any day in the
# range is folded into hours (pattern_worker.HOURLY_AFTER_DAYS)
PATTERN_MIN_BUCKET = 900
PATTERN_MIN_BUCKET_HOURLY = HOUR


@dataclass(frozen=True)
class PatternCoverage:
    """What the pattern miner has counted, for a pattern chart's notes and shading."""
    min_bucket_seconds: int
    # UTC epoch seconds: the start of the oldest mined day, and the newest mined log's time
    counted_from: Optional[int]
    counted_to: Optional[int]
    # Day files (YYYY-MM-DD, UTC) emptied for mining again and not started yet
    uncounted_days: list[str]


def _day_start(day: str) -> int:
    return int(datetime.datetime.fromisoformat(day).replace(tzinfo=datetime.timezone.utc).timestamp())


def build_pattern_histogram(
    conn: sqlite3.Connection,
    log_filter: LogFilter,
    pattern_id: int,
    tz: datetime.tzinfo,
    expanded_sources: Optional[list[str]] = None,
    expanded_excluded_sources: Optional[list[str]] = None,
    now: Optional[datetime.datetime] = None,
) -> tuple[Histogram, PatternCoverage]:
    """
    Counts by severity group of one mined pattern in each bucket of the filter's range, from
    log_pattern_buckets rather than the logs (the filter's text query is not applied: it matches
    templates, not lines). Bars are at least 15 minutes, and at least an hour when any day of the
    range is folded into hours. With no From, the range starts at the later of the oldest stored
    log and the oldest mined day. A pattern that is not there, or not of the filter's apps, gives
    empty buckets.
    """
    from app.services.pattern_filters import build_bucket_filters
    from app.services.pattern_worker import REMINE_KEY, SLOT_SECONDS, day_number, days_to_reset

    now = now or datetime.datetime.now(datetime.timezone.utc)
    state = conn.execute("SELECT day, last_mined_id, hourly FROM pattern_miner_state").fetchall()
    mined_days = sorted(str(r[0]) for r in state)
    hourly_days = {day_number(str(r[0])) for r in state if int(r[2])}
    counted_from = _day_start(mined_days[0]) if mined_days else None
    newest = conn.execute("SELECT MAX(last_seen) FROM log_patterns").fetchone()[0]
    counted_to = _epoch(str(newest).replace("Z", "+00:00")) if newest else None
    remining = conn.execute("SELECT 1 FROM pattern_miner_info WHERE key = ?", (REMINE_KEY,)).fetchone() is not None
    # Days still to be reset hold the counts from before a rename or delete
    waiting = set(days_to_reset(conn)) if remining else set()
    uncounted = sorted(str(r[0]) for r in state if remining and (int(r[1]) == 0 or str(r[0]) in waiting))

    oldest = None
    if not log_filter.from_ts:
        oldest_us = log_store.stored_time_span(conn)[0]
        oldest = oldest_us // 1_000_000 if oldest_us is not None else None
        if oldest is not None and counted_from is not None:
            oldest = max(oldest, counted_from)
    range_from, range_to = clamp_to_stored(conn, *histogram_range(log_filter, now, oldest), int(now.timestamp()))
    first_day = datetime.datetime.fromtimestamp(range_from, datetime.timezone.utc).date()
    last_day = datetime.datetime.fromtimestamp(range_to, datetime.timezone.utc).date()
    span_days = range(day_number(first_day.isoformat()), day_number(last_day.isoformat()) + 1)
    min_size = PATTERN_MIN_BUCKET_HOURLY if any(d in hourly_days for d in span_days) else PATTERN_MIN_BUCKET
    size = max(choose_bucket(range_to - range_from), min_size)
    edges = bucket_edges(range_from, range_to, size, tz)

    bounded = LogFilter(
        sources=log_filter.sources,
        apps=log_filter.apps,
        exclude_sources=log_filter.exclude_sources,
        exclude_apps=log_filter.exclude_apps,
        severity_max=log_filter.severity_max,
        from_ts=log_filter.from_ts or datetime.datetime.fromtimestamp(range_from, datetime.timezone.utc).isoformat(),
        to_ts=log_filter.to_ts,
    )
    clauses, params = build_bucket_filters(
        bounded, expanded_sources=expanded_sources, hourly_days=sorted(hourly_days),
        expanded_excluded_sources=expanded_excluded_sources,
    )
    where = " AND ".join(["b.pattern_id = ?", *clauses])
    rows = conn.execute(
        f"""
        SELECT b.slot, b.severity, SUM(b.count) FROM log_pattern_buckets b
        JOIN log_patterns p ON p.id = b.pattern_id
        WHERE {where} GROUP BY b.slot, b.severity
        """,
        [pattern_id, *params],
    ).fetchall()
    counts = [dict.fromkeys(SEVERITY_GROUPS, 0) for _ in range(len(edges) - 1)]
    for slot, severity, cnt in rows:
        # A slot counts in the bucket its start falls in (a folded hour's slot is the hour's first)
        i = bisect.bisect_right(edges, int(slot) * SLOT_SECONDS) - 1
        i = min(max(i, 0), len(counts) - 1)
        counts[i][severity_group(int(severity))] += int(cnt)
    buckets = [
        Bucket(start=max(edges[i], range_from), end=min(edges[i + 1], range_to), counts=c)
        for i, c in enumerate(counts)
    ]
    while len(buckets) > 1 and buckets[-1].start >= buckets[-1].end:
        empty = buckets.pop()
        for group, cnt in empty.counts.items():
            buckets[-1].counts[group] += cnt
    histogram = Histogram(range_from=range_from, range_to=range_to, bucket_seconds=size, buckets=buckets)
    return histogram, PatternCoverage(min_size, counted_from, counted_to, uncounted)
