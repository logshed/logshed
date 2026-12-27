"""
Log querying, streaming (SSE), and context API endpoints for LogShed.
"""

import asyncio
import datetime
import time
import logging
import re
import sqlite3
from dataclasses import dataclass
from typing import AsyncGenerator, Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from app.api.deps import get_current_user, is_session_revoked, run_db_query
from app.core.config import get_db_path
from app.core.sse import SSESubscriberLimitError, sse_manager
from app.models import (
    LogContextResponse,
    LogDeletePreviewLogsRequest,
    LogDeletePreviewLogsResponse,
    LogDeletePreviewResponse,
    LogDeleteRequest,
    LogDeleteResponse,
    LogExportRequest,
    LogFacetsResponse,
    LogHistogramBucket,
    LogHistogramResponse,
    LogListResponse,
)
from app.core.utils import AliasIndex, format_fts_query_with_reason, get_server_tzinfo
from app.services.log_facets import get_facets
from app.services.log_histogram import (
    HISTOGRAM_TIME_LIMIT_DETAIL,
    HISTOGRAM_TIME_LIMIT_SECONDS,
    build_histogram,
    build_pattern_histogram,
)
from app.services.log_deletion import count_matching_logs_async, execute_delete_logs_async, matching_logs_page
from app.services.log_export import check_export_ids, export_logs
from app.core.day_files import iso_to_us
from app.core.pattern_miner import constant_tokens
from app.services.pattern_membership import PatternMembership
from app.services import log_store
from app.services.severity_rules import add_sent_severity
from app.services.log_query import (
    InvalidTimeBound,
    LogFilter,
    check_ui_filter_value_counts,
    db_busy_exception,
    parse_app_names,
    row_to_log_entry,
    run_search_query,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/logs", tags=["Logs"])

# Keep-alive comment interval for idle live log streams.
SSE_PING_INTERVAL_SECONDS = 15
# How often an open live stream checks that its session has not been ended by a logout or password change
SSE_SESSION_CHECK_SECONDS = 5.0


@router.get("", response_model=LogListResponse)
async def list_logs(
    query: Optional[str] = Query(None, description="Full-text search query (FTS5)"),
    source: Optional[list[str]] = Query(None, description="Filter by source_alias or source_ip (multi-value supported)"),
    app_name: Optional[list[str]] = Query(None, description="Filter by application name (multi-value supported)"),
    exclude_source: Optional[list[str]] = Query(None, description="Leave out these hosts (source_alias or source_ip, multi-value supported)"),
    exclude_app: Optional[list[str]] = Query(None, description="Leave out these applications (multi-value supported)"),
    severity_max: Optional[int] = Query(None, ge=0, le=7, description="Max severity (0-7, lower is more severe)"),
    from_: Optional[str] = Query(None, alias="from", description="ISO datetime start filter or relative duration (e.g. '1h')"),
    to: Optional[str] = Query(None, description="ISO datetime end filter or relative duration"),
    pattern_id: Optional[int] = Query(None, ge=1, description="Filter logs matching a mined pattern"),
    before_ts: Optional[str] = Query(None, description="With pattern_id: return logs older than this position (the response's next_before_ts)"),
    before_id: Optional[int] = Query(None, description="With pattern_id: the id of the before_ts position (the response's next_before_id)"),
    limit: int = Query(100, ge=1, le=1000, description="Max logs to return"),
    offset: int = Query(0, ge=0, description="Pagination offset"),
    request: Request = None,  # type: ignore[assignment]
    user: dict = Depends(get_current_user),
) -> LogListResponse:
    """
    Query logs with full-text search, source/app filtering, severity range, and time bounds.
    Supports native SQLite FTS5 query syntax (e.g. column filters, AND/OR/NOT, wildcards)
    and automatic prefix matching for search-as-you-type. Time bounds accept ISO-8601
    strings with any offset or relative durations such as '1h', and are compared in UTC.
    """
    check_ui_filter_value_counts(source=source, app_name=app_name, exclude_source=exclude_source, exclude_app=exclude_app)
    try:
        log_filter = LogFilter.parse(
            query=query, sources=source, apps=app_name, severity_max=severity_max, from_=from_, to=to,
            exclude_sources=exclude_source, exclude_apps=exclude_app,
        )
    except InvalidTimeBound as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    # The total is capped, so a broad query does not count every row
    count_limit = max(1001, offset + limit + 1)
    _, pre_fallback_reason = format_fts_query_with_reason(log_filter.query) if log_filter.query else ("", None)
    runtime_fallback: list[str] = []

    before = (before_ts, before_id) if before_ts is not None and before_id is not None else None
    if before is not None:
        try:
            iso_to_us(before_ts)
        except ValueError:
            raise HTTPException(status_code=422, detail="before_ts must be an ISO 8601 time")

    def _query_db(conn):
        if pattern_id is not None:
            return _query_logs_by_pattern(conn, log_filter, pattern_id, limit, offset, before, runtime_fallback)
        total, rows = log_store.search(
            conn, log_filter, fetch=limit, offset=offset, count_limit=count_limit,
            on_fts_fallback=runtime_fallback.append,
        )
        return PatternPage(add_sent_severity([row_to_log_entry(r) for r in rows]), total, bool(total >= count_limit), None, None)

    try:
        page = await run_search_query(_query_db, request)
    except sqlite3.OperationalError as exc:
        raise db_busy_exception(exc, "listing logs")
    fallback_reason = pre_fallback_reason or (runtime_fallback[0] if runtime_fallback else None)
    return LogListResponse(
        logs=page.logs,
        total=page.total,
        limit=limit,
        offset=offset,
        total_capped=page.capped,
        query_fallback_reason=fallback_reason,
        next_before_ts=page.next_before[0] if page.next_before else None,
        next_before_id=page.next_before[1] if page.next_before else None,
        pattern_scanned=page.scanned,
    )


def _iso(epoch_s: int) -> str:
    return datetime.datetime.fromtimestamp(epoch_s, datetime.timezone.utc).isoformat()


@router.get("/histogram", response_model=LogHistogramResponse)
async def log_histogram(
    query: Optional[str] = Query(None, description="Full-text search query (FTS5)"),
    source: Optional[list[str]] = Query(None, description="Filter by source_alias or source_ip (multi-value supported)"),
    app_name: Optional[list[str]] = Query(None, description="Filter by application name (multi-value supported)"),
    exclude_source: Optional[list[str]] = Query(None, description="Leave out these hosts (source_alias or source_ip, multi-value supported)"),
    exclude_app: Optional[list[str]] = Query(None, description="Leave out these applications (multi-value supported)"),
    severity_max: Optional[int] = Query(None, ge=0, le=7, description="Max severity (0-7, lower is more severe)"),
    from_: Optional[str] = Query(None, alias="from", description="ISO datetime start or relative duration; none: the last hour"),
    to: Optional[str] = Query(None, description="ISO datetime end or relative duration; none: now"),
    pattern_id: Optional[int] = Query(None, ge=1, description="Count one mined pattern's logs (not with query)"),
    request: Request = None,  # type: ignore[assignment]
    user: dict = Depends(get_current_user),
) -> LogHistogramResponse:
    """
    Log counts per time bucket, by severity group (error and worse, warning, notice and info,
    debug), for the Console's volume histogram. Takes the same filters as GET /api/logs. About
    60 buckets on the server's clock; the first and last are cut to the range. With pattern_id,
    the counts come from the pattern miner's 15-minute (or hourly) counts of that pattern.
    """
    check_ui_filter_value_counts(source=source, app_name=app_name, exclude_source=exclude_source, exclude_app=exclude_app)
    if pattern_id is not None and query and query.strip():
        # The pattern counts cannot apply a text search (it would match templates, not lines)
        raise HTTPException(status_code=422, detail="A pattern chart cannot be combined with a text search.")
    try:
        log_filter = LogFilter.parse(
            query=query, sources=source, apps=app_name, severity_max=severity_max, from_=from_, to=to,
            exclude_sources=exclude_source, exclude_apps=exclude_app,
        )
    except InvalidTimeBound as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    tz = get_server_tzinfo()
    if pattern_id is not None:
        return await _pattern_histogram(log_filter, pattern_id, tz, request)

    try:
        result = await run_search_query(
            lambda conn: build_histogram(conn, log_filter, tz),
            request,
            time_limit=HISTOGRAM_TIME_LIMIT_SECONDS,
            limit_detail=HISTOGRAM_TIME_LIMIT_DETAIL,
            what="Volume chart count",
        )
    except sqlite3.OperationalError as exc:
        raise db_busy_exception(exc, "counting logs for the histogram")
    return LogHistogramResponse(
        range_from=_iso(result.range_from),
        range_to=_iso(result.range_to),
        bucket_seconds=result.bucket_seconds,
        buckets=[
            LogHistogramBucket(start=_iso(b.start), end=_iso(b.end), **b.counts) for b in result.buckets
        ],
    )


async def _pattern_histogram(
    log_filter: LogFilter, pattern_id: int, tz: datetime.tzinfo, request: Request
) -> LogHistogramResponse:
    """GET /api/logs/histogram for one pattern (build_pattern_histogram); the log count cache is not used."""

    def _build(conn: sqlite3.Connection):
        aliases = AliasIndex.load(conn)
        expanded = aliases.expand(list(log_filter.sources)) if log_filter.sources else None
        excluded = aliases.expand(list(log_filter.exclude_sources)) if log_filter.exclude_sources else None
        return build_pattern_histogram(
            conn, log_filter, pattern_id, tz, expanded_sources=expanded, expanded_excluded_sources=excluded
        )

    try:
        result, coverage = await run_search_query(
            _build,
            request,
            time_limit=HISTOGRAM_TIME_LIMIT_SECONDS,
            limit_detail=HISTOGRAM_TIME_LIMIT_DETAIL,
            what="Pattern volume chart count",
        )
    except sqlite3.OperationalError as exc:
        raise db_busy_exception(exc, "counting a pattern's logs for the histogram")
    return LogHistogramResponse(
        range_from=_iso(result.range_from),
        range_to=_iso(result.range_to),
        bucket_seconds=result.bucket_seconds,
        buckets=[
            LogHistogramBucket(start=_iso(b.start), end=_iso(b.end), **b.counts) for b in result.buckets
        ],
        min_bucket_seconds=coverage.min_bucket_seconds,
        counted_from=_iso(coverage.counted_from) if coverage.counted_from is not None else None,
        counted_to=_iso(coverage.counted_to) if coverage.counted_to is not None else None,
        uncounted_days=coverage.uncounted_days,
    )


# A pattern-filtered page reads stored logs newest first in chunks, and stops after this many
PATTERN_SCAN_CHUNK = 1000
PATTERN_SCAN_LIMIT = 20_000


@dataclass
class PatternPage:
    logs: list
    total: int
    capped: bool
    next_before: Optional[tuple[str, int]]
    scanned: Optional[int]


def _prefilter_words(membership: PatternMembership) -> list[str]:
    """
    Constant words of the template for a full-text pre-filter, quoted so words such as "not" are
    not read as operators. A JSON line's template comes from its decoded message field, while the
    index holds the raw JSON: only ASCII words that stand alone in the raw sample are used, since
    one written after an escape (\\t) or next to an escaped letter (\\u00e9) is indexed glued to it.
    With no sample (its log was deleted), the lines may be JSON: no words are used.
    """
    if not membership.sample_message:
        return []
    words = constant_tokens(membership.template, limit=16)
    sample = membership.sample_message
    if sample.lstrip().startswith("{"):
        words = [
            w for w in words
            if w.isascii() and re.search(r"(?<![A-Za-z0-9\\])" + re.escape(w) + r"(?![A-Za-z0-9])", sample)
        ]
    return words[:4]


def _query_logs_by_pattern(
    conn: sqlite3.Connection,
    log_filter: LogFilter,
    pattern_id: int,
    limit: int,
    offset: int,
    before: Optional[tuple[str, int]],
    runtime_fallback: list[str],
) -> PatternPage:
    """
    The stored logs that belong to a mined pattern (pattern_membership), newest first, from the
    before position (keyset paging) or offset. Narrowed by the template's constant words in the
    full-text index, and read in chunks up to PATTERN_SCAN_LIMIT logs a request.
    """
    membership = PatternMembership.load(conn, pattern_id)
    if (
        membership is None
        or (log_filter.apps and membership.app_name not in log_filter.apps)
        or membership.app_name in log_filter.exclude_apps
    ):
        return PatternPage([], 0, False, None, None)

    fts_query = log_filter.query
    if not fts_query and not membership.is_overflow:
        words = _prefilter_words(membership)
        if words:
            fts_query = " ".join(f'"{w}"' for w in words)
    narrowed = LogFilter(
        query=fts_query,
        sources=log_filter.sources,
        exclude_sources=log_filter.exclude_sources,
        apps=(membership.app_name,),
        severity_max=log_filter.severity_max,
        from_ts=log_filter.from_ts,
        to_ts=log_filter.to_ts,
    )

    target = offset + limit + 1
    matched: list = []
    scanned = 0
    exhausted = False
    position = before
    while scanned < PATTERN_SCAN_LIMIT and len(matched) < target:
        _count, batch = log_store.search(
            conn, narrowed, fetch=PATTERN_SCAN_CHUNK, count_limit=0, before=position,
            on_fts_fallback=runtime_fallback.append,
        )
        for row in batch:
            scanned += 1
            position = (str(row["timestamp"]), row["id"])
            if membership.contains(membership.app_name, row["message"] or ""):
                matched.append(row)
                if len(matched) >= target:
                    break
        if len(batch) < PATTERN_SCAN_CHUNK:
            exhausted = len(matched) < target
            break

    page = matched[offset : offset + limit]
    if len(matched) >= target:
        next_before: Optional[tuple[str, int]] = (str(page[-1]["timestamp"]), page[-1]["id"])
    elif not exhausted:
        # Stopped at the scan limit: the next page goes on from the last log read
        next_before = position
    else:
        next_before = None
    stopped_at_limit = next_before is not None and len(matched) < target
    return PatternPage(
        add_sent_severity([row_to_log_entry(r) for r in page]),
        len(matched),
        next_before is not None,
        next_before,
        scanned if stopped_at_limit else None,
    )


def live_stream_filter(
    alias_index: AliasIndex,
    severity_max: Optional[int],
    source: Optional[list[str]],
    app_name: Optional[list[str]],
    pattern: Optional[PatternMembership] = None,
    exclude_source: Optional[list[str]] = None,
    exclude_app: Optional[list[str]] = None,
) -> Optional[Callable[[dict], bool]]:
    """
    The live stream's filter for these query values, or None when they filter nothing. It selects
    what a history search with the same values selects (log_query.build_day_where), on the stream's
    events rather than stored rows, and runs in the broadcaster's worker thread.
    """
    parsed_sources = set(alias_index.expand(source))
    parsed_apps = set(parse_app_names(app_name))
    excluded_sources = set(alias_index.expand(exclude_source))
    excluded_apps = set(parse_app_names(exclude_app))

    def from_hosts(entry: dict, hosts: set[str]) -> bool:
        entry_alias = (entry.get("source_alias") or "").strip()
        entry_ip = (entry.get("source_ip") or "").strip()
        if alias_index.is_docker(entry_alias, entry_ip, entry.get("source_kind")):
            return entry_alias in hosts
        return entry_alias in hosts or entry_ip in hosts

    def accept(entry: dict) -> bool:
        if severity_max is not None and entry.get("severity", 6) > severity_max:
            return False
        if parsed_sources and not from_hosts(entry, parsed_sources):
            return False
        if excluded_sources and from_hosts(entry, excluded_sources):
            return False
        if parsed_apps and (entry.get("app_name") or "") not in parsed_apps:
            return False
        if excluded_apps and (entry.get("app_name") or "") in excluded_apps:
            return False
        if pattern is not None and not pattern.contains(entry.get("app_name") or "", entry.get("message") or ""):
            return False
        return True

    filtered = (
        severity_max is not None or bool(parsed_sources) or bool(parsed_apps) or pattern is not None
        or bool(excluded_sources) or bool(excluded_apps)
    )
    return accept if filtered else None


def _accept_nothing(_entry: dict) -> bool:
    return False


@router.get("/stream")
async def stream_logs(
    request: Request,
    severity_max: Optional[int] = Query(None, ge=0, le=7),
    source: Optional[list[str]] = Query(None, description="Filter by source_alias or source_ip (multi-value supported)"),
    app_name: Optional[list[str]] = Query(None, description="Filter by application name (multi-value supported)"),
    exclude_source: Optional[list[str]] = Query(None, description="Leave out these hosts (source_alias or source_ip, multi-value supported)"),
    exclude_app: Optional[list[str]] = Query(None, description="Leave out these applications (multi-value supported)"),
    pattern_id: Optional[int] = Query(None, ge=1, description="Filter live stream to a mined pattern"),
    max_events: Optional[int] = Query(None, description="Max events to stream before closing (useful for tests/bounded streams)"),
    user: dict = Depends(get_current_user),
):
    """
    Server-Sent Events (SSE) endpoint to stream real-time incoming logs to the browser.
    """
    check_ui_filter_value_counts(source=source, app_name=app_name, exclude_source=exclude_source, exclude_app=exclude_app)
    alias_index = await run_db_query(AliasIndex.load)
    accept: Optional[Callable[[dict], bool]]
    if pattern_id is not None:
        # The template follows the miner while the stream is open: a widened template, or a
        # new pattern that now takes some of its lines, is seen once its matcher is rebuilt
        membership = await run_db_query(lambda conn: PatternMembership.load(conn, pattern_id, live=True))
        if membership is None:
            # Unknown pattern_id: match nothing
            accept = _accept_nothing
        else:
            accept = live_stream_filter(
                alias_index, severity_max, source, app_name, pattern=membership,
                exclude_source=exclude_source, exclude_app=exclude_app,
            )
    else:
        accept = live_stream_filter(
            alias_index, severity_max, source, app_name, exclude_source=exclude_source, exclude_app=exclude_app
        )
    try:
        queue = await sse_manager.subscribe(accept=accept)
    except SSESubscriberLimitError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))

    async def event_generator() -> AsyncGenerator[str, None]:
        sent = 0
        session_checked_at = time.monotonic()
        try:
            while True:
                if max_events is not None and sent >= max_events:
                    break
                # A sign-out or password change elsewhere ends this stream too
                if time.monotonic() - session_checked_at >= SSE_SESSION_CHECK_SECONDS:
                    session_checked_at = time.monotonic()
                    if await is_session_revoked(user):
                        break

                try:
                    entry = await asyncio.wait_for(queue.get(), timeout=SSE_PING_INTERVAL_SECONDS)
                    # Every entry already queued goes out in one chunk: a send per event costs
                    # far more than the event itself when logs arrive by the thousand
                    entries = [entry]
                    while not queue.empty():
                        entries.append(queue.get_nowait())

                    events = []
                    # Entries this stream's queue dropped because the browser fell behind: the
                    # Console says so, as the rows it shows are then not every new log
                    if queue.skipped:
                        events.append(f'event: skipped\ndata: {{"count": {queue.skipped}}}\n\n')
                        queue.skipped = 0
                    for entry in entries:
                        if max_events is not None and sent >= max_events:
                            break
                        # Pre-encoded once per entry by the broadcaster, without private keys
                        events.append(f"event: log\ndata: {entry.data}\n\n")
                        sent += 1
                    if events:
                        yield "".join(events)
                except asyncio.TimeoutError:
                    # A disconnect while events flow surfaces as a failed send; while idle it
                    # is checked here, once per ping.
                    if await request.is_disconnected():
                        break
                    # An event, not a comment, so the page sees it and can tell a quiet stream
                    # from a dead one (an event without a data line would not reach the page)
                    yield "event: ping\ndata:\n\n"
                except (asyncio.CancelledError, GeneratorExit):
                    break
        finally:
            await sse_manager.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/facets", response_model=LogFacetsResponse)
async def get_log_facets(
    user: dict = Depends(get_current_user),
) -> LogFacetsResponse:
    """Distinct sources, apps and their mappings for the Console filters (get_facets)."""
    return await get_facets()


@router.get("/{id}/context", response_model=LogContextResponse)
async def get_log_context(
    id: int,
    lines: int = Query(10, ge=1, le=100, description="Total surrounding lines, split evenly before and after (at least 1 on each side)"),
    same_app: bool = Query(False, description="Restrict surrounding logs to the same application name"),
    user: dict = Depends(get_current_user),
) -> LogContextResponse:
    """
    Fetch surrounding context lines symmetrically before and after target log.
    `lines` is the total window: lines // 2 (at least 1) are returned on each side, so the
    UI asking for 10 shows 5 before and 5 after.
    Defaults to all host activity (same source_alias, or same source_ip for logs without an
    alias). If same_app=True, restricts to the same app_name.
    """
    def _fetch_context(conn):
        half = max(1, lines // 2)
        found = log_store.context(conn, id, before=half, after=half, same_app=same_app)
        if found is None:
            return None, []
        target_row, before_rows, after_rows = found
        return target_row, add_sent_severity([row_to_log_entry(r) for r in (*before_rows, target_row, *after_rows)])

    target_row, logs = await run_db_query(_fetch_context)
    if not target_row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Log entry {id} not found.",
        )

    return LogContextResponse(target_id=id, logs=logs)


@router.delete("/{id}", response_model=LogDeleteResponse)
async def delete_single_log(
    id: int,
    user: dict = Depends(get_current_user),
) -> LogDeleteResponse:
    """
    Delete a single log entry by its primary key ID.
    """
    db_path = get_db_path()
    req = LogDeleteRequest(log_ids=[id])
    try:
        result = await execute_delete_logs_async(db_path, req)
    except sqlite3.OperationalError as exc:
        raise db_busy_exception(exc, "deleting a log entry")
    if result["deleted_count"] == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Log entry {id} not found.",
        )
    return LogDeleteResponse(**result)


@router.post("/delete", response_model=LogDeleteResponse)
async def delete_logs_batch(
    request: LogDeleteRequest,
    user: dict = Depends(get_current_user),
) -> LogDeleteResponse:
    """
    Delete logs matching criteria or specific IDs.
    Guards against unconstrained requests unless delete_all=True.
    A locked database (for example during VACUUM) returns 503 so the client can retry.
    """
    db_path = get_db_path()
    try:
        result = await execute_delete_logs_async(db_path, request)
        return LogDeleteResponse(**result)
    except InvalidTimeBound as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except sqlite3.OperationalError as exc:
        raise db_busy_exception(exc, "deleting logs")


@router.post("/delete/preview", response_model=LogDeletePreviewResponse)
async def preview_delete_logs(
    request: LogDeleteRequest,
    user: dict = Depends(get_current_user),
) -> LogDeletePreviewResponse:
    """
    Calculate count of logs matching deletion criteria without deleting them.
    """
    db_path = get_db_path()
    try:
        matched = await count_matching_logs_async(db_path, request)
        return LogDeletePreviewResponse(matched_count=matched)
    except InvalidTimeBound as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except sqlite3.OperationalError as exc:
        raise db_busy_exception(exc, "counting logs to delete")


@router.post("/delete/preview/logs", response_model=LogDeletePreviewLogsResponse)
async def preview_delete_logs_rows(
    request: LogDeletePreviewLogsRequest,
    http_request: Request,
    user: dict = Depends(get_current_user),
) -> LogDeletePreviewLogsResponse:
    """
    One page of the logs matching deletion criteria, newest first, without deleting them: the
    rows the delete would remove, read with the same filter as its count. Pass the response's
    next_before_ts and next_before_id to get the next page.
    """
    before = None
    if (request.before_ts is None) != (request.before_id is None):
        raise HTTPException(status_code=422, detail="before_ts and before_id go together")
    if request.before_ts is not None and request.before_id is not None:
        try:
            iso_to_us(request.before_ts)
        except ValueError:
            raise HTTPException(status_code=422, detail="before_ts must be an ISO 8601 time")
        before = (request.before_ts, request.before_id)
    try:
        logs, next_before = await run_search_query(
            lambda conn: matching_logs_page(conn, request, request.limit, before), http_request,
        )
    except InvalidTimeBound as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except sqlite3.OperationalError as exc:
        raise db_busy_exception(exc, "listing logs to delete")
    return LogDeletePreviewLogsResponse(
        logs=logs,
        next_before_ts=next_before[0] if next_before else None,
        next_before_id=next_before[1] if next_before else None,
    )


@router.post("/export")
async def export_logs_route(
    body: LogExportRequest,
    request: Request,
    user: dict = Depends(get_current_user),
) -> StreamingResponse:
    """
    Download the logs of the Console's search (or its ticked rows) as CSV or NDJSON, newest
    first, at most 100,000. X-LogShed-Export-Rows says how many follow, and
    X-LogShed-Export-Capped whether the search matched more.
    """
    has_filters = bool(
        body.query or body.sources or body.apps or body.severity_max is not None or body.from_ or body.to
        or body.exclude_sources or body.exclude_apps
    )
    check_export_ids(body.log_ids, has_filters)
    check_ui_filter_value_counts(
        source=body.sources, app_name=body.apps, exclude_source=body.exclude_sources, exclude_app=body.exclude_apps
    )
    try:
        log_filter = LogFilter.parse(
            query=body.query,
            sources=body.sources,
            apps=body.apps,
            severity_max=body.severity_max,
            from_=body.from_,
            to=body.to,
            log_ids=body.log_ids,
            exclude_sources=body.exclude_sources,
            exclude_apps=body.exclude_apps,
        )
    except InvalidTimeBound as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return await export_logs(log_filter, body.format, body.mask_secrets, request)
