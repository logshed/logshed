"""
API endpoints for mined log patterns.

Queries the pre-aggregated log_patterns and log_pattern_buckets tables in logs.db
so the Console Patterns view returns filtered counts, first/last seen, hosts,
and sparklines in milliseconds. Buckets are 15 minutes long, or an hour on days
at least two days old, so a time range is counted by whole buckets.
"""

import datetime
import sqlite3
import time
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from app.api.deps import (
    get_current_user,
    run_db_query,
)
from app.core.day_files import iso_to_us
from app.core.utils import AliasIndex
from app.models import NewerPattern
from app.services.log_query import (
    InvalidTimeBound,
    LogFilter,
    check_ui_filter_value_counts,
    db_busy_exception,
    run_search_query,
)
from app.services.newer_patterns import find_newer_pattern
from app.services.pattern_filters import build_bucket_filters
from app.services.pattern_worker import SLOT_SECONDS, day_number, slot_of

router = APIRouter(prefix="/patterns", tags=["patterns"])

SPARKLINE_BUCKETS = 24


class PatternSummary(BaseModel):
    id: int
    app_name: str
    template: str
    sample_message: str
    is_overflow: bool
    count: int
    total_count: int
    first_seen: str
    last_seen: str
    min_severity: int
    host_count: int
    hosts: list[str]
    sparkline: list[int]
    # The severities a severity rule changed some of the pattern's logs at min_severity from, in
    # the filter's range (the badge's rewrite marker); empty when none was changed
    rewritten_from: list[int] = []
    # The pattern its new logs count in, when LogShed now stores their lines without the level
    newer_pattern: Optional[NewerPattern] = None


class PatternListResponse(BaseModel):
    patterns: list[PatternSummary]
    total: int
    total_logs: int
    limit: int
    offset: int
    sparkline_buckets: int
    sparkline_start: Optional[str] = None
    sparkline_end: Optional[str] = None


class PatternDetailResponse(BaseModel):
    id: int
    app_name: str
    template: str
    sample_message: str
    is_overflow: bool
    first_seen: str
    last_seen: str
    min_severity: int
    total_count: int
    # Logs counted in the last 24 hours by their own time, in whole 15-minute blocks: the figure a
    # drop rule's "Check last 24h" is compared with
    last_24h_count: int = 0


def _hour_epoch(ts_iso: str) -> int:
    """Unix seconds of the start of the UTC hour of an ISO time."""
    seconds = iso_to_us(ts_iso) // 1_000_000
    return seconds - seconds % 3600


def _epoch_to_hour_iso(epoch_s: int) -> str:
    dt = datetime.datetime.fromtimestamp(epoch_s, tz=datetime.timezone.utc).replace(
        minute=0, second=0, microsecond=0
    )
    return dt.strftime("%Y-%m-%dT%H:00:00Z")


_SORT_SQL = {
    "count": "cnt",
    "last_seen": "p.last_seen",
    "first_seen": "p.first_seen",
    "severity": "min_sev",
}


@router.get("", response_model=PatternListResponse)
async def list_patterns(
    query: Optional[str] = Query(None, description="Search bar text read against patterns: words and phrases match the template or app, app: host: msg: filters, NOT, OR"),
    source: Optional[list[str]] = Query(None, description="Filter by host name (multi-value supported)"),
    app_name: Optional[list[str]] = Query(None, description="Filter by application name (multi-value supported)"),
    exclude_source: Optional[list[str]] = Query(None, description="Leave out these hosts (source_alias or source_ip, multi-value supported)"),
    exclude_app: Optional[list[str]] = Query(None, description="Leave out these applications (multi-value supported)"),
    severity_max: Optional[int] = Query(None, ge=0, le=7, description="Max severity (0-7, lower is more severe)"),
    from_: Optional[str] = Query(None, alias="from", description="ISO datetime start filter or relative duration"),
    to: Optional[str] = Query(None, description="ISO datetime end filter or relative duration"),
    sort: Literal["count", "last_seen", "first_seen", "severity"] = Query("count"),
    order: Literal["asc", "desc"] = Query("desc"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    request: Request = None,  # type: ignore[assignment]
    user: dict = Depends(get_current_user),
) -> PatternListResponse:
    """List mined log patterns matching the active Console filters, with counts, hosts, and sparklines."""
    check_ui_filter_value_counts(source=source, app_name=app_name, exclude_source=exclude_source, exclude_app=exclude_app)
    try:
        log_filter = LogFilter.parse(
            query=query, sources=source, apps=app_name, severity_max=severity_max, from_=from_, to=to,
            exclude_sources=exclude_source, exclude_apps=exclude_app,
        )
    except InvalidTimeBound as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    sort_col = _SORT_SQL[sort]
    sort_dir = "ASC" if order == "asc" else "DESC"
    # Overflow patterns always sort after normal patterns
    order_sql = f"ORDER BY p.is_overflow ASC, {sort_col} {sort_dir}, cnt DESC, p.id ASC"

    def _query_db(conn: sqlite3.Connection) -> PatternListResponse:
        expanded_sources: Optional[list[str]] = None
        expanded_excluded: Optional[list[str]] = None
        if log_filter.sources:
            expanded_sources = AliasIndex.load(conn).expand(list(log_filter.sources))
        if log_filter.exclude_sources:
            expanded_excluded = AliasIndex.load(conn).expand(list(log_filter.exclude_sources))
        hourly_days = [
            day_number(str(r[0])) for r in conn.execute("SELECT day FROM pattern_miner_state WHERE hourly = 1")
        ]
        where_clauses, params = build_bucket_filters(
            log_filter, expanded_sources=expanded_sources, hourly_days=hourly_days,
            expanded_excluded_sources=expanded_excluded,
        )
        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        summary_row = conn.execute(
            f"""
            SELECT COUNT(DISTINCT p.id), COALESCE(SUM(b.count), 0), MIN(b.slot), MAX(b.slot)
            FROM log_pattern_buckets b
            JOIN log_patterns p ON p.id = b.pattern_id
            {where_sql}
            """,
            params,
        ).fetchone()
        total = int(summary_row[0] or 0)
        total_logs = int(summary_row[1] or 0)
        min_slot: Optional[int] = summary_row[2]
        max_slot: Optional[int] = summary_row[3]

        if total == 0:
            return PatternListResponse(
                patterns=[],
                total=0,
                total_logs=0,
                limit=limit,
                offset=offset,
                sparkline_buckets=SPARKLINE_BUCKETS,
            )

        rows = conn.execute(
            f"""
            SELECT
                p.id,
                p.app_name,
                p.template,
                p.sample_message,
                p.is_overflow,
                SUM(b.count) AS cnt,
                p.total_count,
                p.first_seen,
                p.last_seen,
                MIN(b.severity) AS min_sev,
                COUNT(DISTINCT s.name) AS host_cnt
            FROM log_pattern_buckets b
            JOIN log_patterns p ON p.id = b.pattern_id
            JOIN pattern_sources s ON s.id = b.source_id
            {where_sql}
            GROUP BY p.id
            {order_sql}
            LIMIT ? OFFSET ?
            """,
            [*params, limit, offset],
        ).fetchall()

        if not rows:
            return PatternListResponse(
                patterns=[],
                total=total,
                total_logs=total_logs,
                limit=limit,
                offset=offset,
                sparkline_buckets=SPARKLINE_BUCKETS,
            )

        page_ids = [int(r[0]) for r in rows]
        id_placeholders = ",".join("?" * len(page_ids))
        page_where = f"b.pattern_id IN ({id_placeholders})"
        if where_clauses:
            page_where = f"{page_where} AND {' AND '.join(where_clauses)}"
        page_params = [*page_ids, *params]

        # Top hosts per pattern in the active filter
        host_rows = conn.execute(
            f"""
            SELECT b.pattern_id, s.name, SUM(b.count) AS c
            FROM log_pattern_buckets b
            JOIN log_patterns p ON p.id = b.pattern_id
            JOIN pattern_sources s ON s.id = b.source_id
            WHERE {page_where}
            GROUP BY b.pattern_id, s.name
            ORDER BY b.pattern_id ASC, c DESC, s.name ASC
            """,
            page_params,
        ).fetchall()
        hosts_by_pid: dict[int, list[str]] = {}
        for pid, host, _c in host_rows:
            lst = hosts_by_pid.setdefault(int(pid), [])
            if len(lst) < 5 and host:
                lst.append(str(host))

        # Sparkline bounds: use requested from/to when set, else span at least 24 hours ending at now
        now_hour_epoch = int(
            datetime.datetime.now(datetime.timezone.utc)
            .replace(minute=0, second=0, microsecond=0)
            .timestamp()
        )
        max_hour = None if max_slot is None else (max_slot * SLOT_SECONDS) - (max_slot * SLOT_SECONDS) % 3600
        min_hour = None if min_slot is None else (min_slot * SLOT_SECONDS) - (min_slot * SLOT_SECONDS) % 3600
        end_epoch = _hour_epoch(log_filter.to_ts) if log_filter.to_ts else max(
            now_hour_epoch, max_hour if max_hour is not None else now_hour_epoch
        )
        if log_filter.from_ts:
            start_epoch = _hour_epoch(log_filter.from_ts)
        else:
            observed_start = min_hour if min_hour is not None else end_epoch - 23 * 3600
            start_epoch = min(observed_start, end_epoch - 23 * 3600)
        if end_epoch < start_epoch:
            end_epoch = start_epoch
        # Ensure at least 24 hourly slots so a single-hour window maps to the right edge rather than bucket 0
        if end_epoch - start_epoch < 23 * 3600:
            start_epoch = end_epoch - 23 * 3600
        span_seconds = (end_epoch - start_epoch) + 3600
        bucket_width = span_seconds / SPARKLINE_BUCKETS

        spark_rows = conn.execute(
            f"""
            SELECT b.pattern_id, b.slot, SUM(b.count)
            FROM log_pattern_buckets b
            JOIN log_patterns p ON p.id = b.pattern_id
            WHERE {page_where}
            GROUP BY b.pattern_id, b.slot
            """,
            page_params,
        ).fetchall()
        sparks: dict[int, list[int]] = {pid: [0] * SPARKLINE_BUCKETS for pid in page_ids}
        for pid, slot, cnt in spark_rows:
            arr = sparks.get(int(pid))
            if arr is None:
                continue
            ep = int(slot) * SLOT_SECONDS
            idx = int((ep - start_epoch) / bucket_width)
            if idx < 0:
                idx = 0
            elif idx >= SPARKLINE_BUCKETS:
                idx = SPARKLINE_BUCKETS - 1
            arr[idx] += int(cnt)

        # Rewrite bits of the buckets at each pattern's worst severity in the range
        min_sev_by_pid = {int(r[0]): int(r[9]) for r in rows}
        rewritten: dict[int, int] = {}
        for pid, sev, mask in conn.execute(
            f"""
            SELECT b.pattern_id, b.severity, b.rewritten_mask
            FROM log_pattern_buckets b
            JOIN log_patterns p ON p.id = b.pattern_id
            WHERE {page_where} AND b.rewritten_mask != 0
            """,
            page_params,
        ).fetchall():
            if min_sev_by_pid.get(int(pid)) == int(sev):
                rewritten[int(pid)] = rewritten.get(int(pid), 0) | int(mask)

        patterns = [
            PatternSummary(
                id=int(r[0]),
                app_name=str(r[1] or ""),
                template=str(r[2] or ""),
                sample_message=str(r[3] or ""),
                is_overflow=bool(r[4]),
                count=int(r[5]),
                total_count=int(r[6]),
                first_seen=str(r[7]),
                last_seen=str(r[8]),
                min_severity=int(r[9]),
                host_count=int(r[10]),
                hosts=hosts_by_pid.get(int(r[0]), []),
                sparkline=sparks.get(int(r[0]), [0] * SPARKLINE_BUCKETS),
                rewritten_from=[bit for bit in range(8) if rewritten.get(int(r[0]), 0) & (1 << bit)],
                newer_pattern=None if r[4] else find_newer_pattern(
                    conn, str(r[1] or ""), str(r[2] or ""), str(r[3] or ""), str(r[8])
                ),
            )
            for r in rows
        ]
        return PatternListResponse(
            patterns=patterns,
            total=total,
            total_logs=total_logs,
            limit=limit,
            offset=offset,
            sparkline_buckets=SPARKLINE_BUCKETS,
            sparkline_start=_epoch_to_hour_iso(start_epoch),
            sparkline_end=_epoch_to_hour_iso(end_epoch),
        )

    try:
        return await run_search_query(_query_db, request)
    except sqlite3.OperationalError as exc:
        raise db_busy_exception(exc, "listing patterns")


@router.get("/{pattern_id}", response_model=PatternDetailResponse)
async def get_pattern(
    pattern_id: int,
    user: dict = Depends(get_current_user),
) -> PatternDetailResponse:
    """Fetch metadata for a single mined pattern (used for the active Pattern filter chip)."""
    def _fetch(conn: sqlite3.Connection) -> Optional[PatternDetailResponse]:
        row = conn.execute(
            """
            SELECT id, app_name, template, sample_message, is_overflow,
                   first_seen, last_seen, min_severity, total_count
            FROM log_patterns
            WHERE id = ?
            """,
            (pattern_id,),
        ).fetchone()
        if not row:
            return None
        since = slot_of(time.time_ns() // 1000 - 24 * 3600 * 1_000_000)
        recent = conn.execute(
            "SELECT COALESCE(SUM(count), 0) FROM log_pattern_buckets WHERE pattern_id = ? AND slot >= ?",
            (pattern_id, since),
        ).fetchone()[0]
        return PatternDetailResponse(
            id=int(row[0]),
            app_name=str(row[1] or ""),
            template=str(row[2] or ""),
            sample_message=str(row[3] or ""),
            is_overflow=bool(row[4]),
            first_seen=str(row[5]),
            last_seen=str(row[6]),
            min_severity=int(row[7]),
            total_count=int(row[8]),
            last_24h_count=int(recent),
        )

    try:
        detail = await run_db_query(_fetch)
    except sqlite3.OperationalError as exc:
        raise db_busy_exception(exc, "reading pattern")
    if detail is None:
        raise HTTPException(status_code=404, detail="Pattern not found")
    return detail
