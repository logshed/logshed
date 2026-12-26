"""
System health, storage metrics, and retention maintenance API endpoints for LogShed.
"""

import asyncio
import datetime
import logging
from typing import Any, Mapping, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from app.api.deps import get_current_user, get_optional_user, run_db_query
from app.collectors.syslog import get_udp_receive_errors
from app.core import backup as db_backup
from app.core import lifecycle
from app.core.config import get_db_path, get_max_retention_days
from app.core.loop_lag import get_loop_lag
from app.core.migrations import schema_release_text
from app.core.pipeline import get_dropped_count, get_ingest_rate, get_queue

from app.models import (
    InsightDay,
    InsightDayFile,
    InsightDropRule,
    InsightDrops,
    InsightHostProblems,
    InsightProblemDay,
    InsightSeries,
    InsightSeriesDay,
    StorageInsightsResponse,
    SourceCount,
    TopSourcesResponse,
    HealthResponse,
    UpgradeStatus,
    PrunePreviewResponse,
    PruneResponse,
    StorageMetricItem,
    LogFileItem,
    StorageOverviewResponse,
    VacuumResponse,
    VersionResponse,
)
from app.services.operation_guard import (
    OperationInProgressError,
    cooldown_remaining_seconds,
    mark_operation_success,
    run_exclusive,
)
from app.services.retention import (
    InsufficientDiskSpaceError,
    compute_prune_preview,
    execute_prune_async,
    execute_vacuum,
    get_effective_retention_days,
)
from app.services import storage_insights
from app.services.storage_metrics import get_cached_storage_metrics
from app.services.system_metrics import syslog_tls_status
from app.services.top_sources import get_top_sources
from app.services.version_service import check_for_updates
from app.version import APP_VERSION

logger = logging.getLogger(__name__)

router = APIRouter(tags=["System & Maintenance"])


# exclude_unset: anonymous callers get only status, while authenticated callers get every field,
# including udp_receive_errors as null when it is unknown.
@router.get("/health", response_model=HealthResponse, response_model_exclude_unset=True)
async def health_check(request: Request, response: Response) -> HealthResponse:
    """
    Container healthcheck endpoint.
    Verifies SQLite connectivity, in-memory queue depth, dropped log counter, and ingest rate.
    Returns HTTP 503 when the database check fails so Docker container healthcheck detects unhealthy state.
    Unauthenticated callers receive minimal {"status": "ok"} or {"status": "degraded"}.
    Authenticated callers receive detailed queue and ingest metrics.
    While the database is upgraded or after a failed upgrade, everyone gets HTTP 200 with status
    "upgrading" or "migration_failed" and the stage, so a health check does not restart the
    container part way through a backup; and "legacy_logs" while LogShed waits for the logs from
    before 1.4.0 to be kept or deleted (stage choose, converting, deleting, shrinking or starting).
    """
    if not lifecycle.is_ready():
        snap = lifecycle.snapshot()
        upgrade = UpgradeStatus(
            stage=snap.get("stage") or "",
            done=snap.get("done"),
            total=snap.get("total"),
            from_schema=snap.get("from_schema") or 0,
            target_schema=snap.get("target_schema") or 0,
            from_release=schema_release_text(snap.get("from_schema") or 0),
            target_release=APP_VERSION,
            failed_at=snap.get("failed_at"),
        )
        state = {lifecycle.UPGRADING: "upgrading", lifecycle.LEGACY_LOGS: "legacy_logs"}.get(snap["status"], "migration_failed")
        return HealthResponse(status=state, upgrade=upgrade)

    def _ping_db(conn):
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        return cursor.fetchone()[0] == 1

    try:
        db_ok = await run_db_query(_ping_db)
        db_status = "ok" if db_ok else "error"
    except Exception:
        db_status = "error"

    overall_status = "ok" if db_status == "ok" else "degraded"
    if db_status != "ok":
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    user = await get_optional_user(request)
    if not user:
        return HealthResponse(status=overall_status)

    queue = get_queue()
    queue_depth = queue.qsize()
    dropped_count = get_dropped_count()
    ingest_rate = get_ingest_rate()

    return HealthResponse(
        status=overall_status,
        db=db_status,
        queue_depth=queue_depth,
        dropped_logs=dropped_count,
        ingest_rate=ingest_rate,
        udp_receive_errors=get_udp_receive_errors(),
        **get_loop_lag(),
        syslog_tls=syslog_tls_status(),
    )


def operation_conflict(active: Optional[str] = None) -> HTTPException:
    detail = {
        "backup": "A database backup is in progress; try again when it has finished.",
        "clean-day-files": "LogShed is removing the text of deleted logs from its files; try again in a minute.",
    }.get(active or "", "A prune or compaction operation is already in progress.")
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


def _enforce_cooldown(name: str, label: str) -> None:
    remaining = cooldown_remaining_seconds(name)
    if remaining > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"{label} cooldown active. Please wait {remaining} seconds before repeating.",
            headers={"Retry-After": str(remaining)},
        )


def metrics_to_item(metrics: Mapping[str, Any]) -> StorageMetricItem:
    """A storage metrics snapshot (a dict or a storage_metrics row) as the API item."""
    return StorageMetricItem(
        recorded_at=str(metrics["recorded_at"]),
        db_size_bytes=metrics["db_size_bytes"],
        disk_free_bytes=metrics["disk_free_bytes"],
        disk_total_bytes=metrics["disk_total_bytes"],
        total_logs_count=metrics["total_logs_count"],
    )


async def run_prune_operation(*, cooldown: bool = False) -> PruneResponse:
    """
    Prune by the saved retention, compact the FTS5 index, truncate the WAL and take a fresh
    storage metrics snapshot. 409 while another prune or compaction runs. With cooldown
    (the external API), 429 within 5 minutes of the last successful prune.
    """
    async def _work() -> dict:
        if cooldown:
            _enforce_cooldown("prune", "Prune operation")
        db_path = get_db_path()
        try:
            retention_days = await run_db_query(get_effective_retention_days)
            result = await execute_prune_async(db_path, retention_days=retention_days)
        except Exception:
            logger.exception("Retention prune failed")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Prune failed. See server logs for details.",
            )
        if cooldown:
            mark_operation_success("prune")
        return result

    try:
        result = await run_exclusive("prune", _work)
    except OperationInProgressError as e:
        raise operation_conflict(e.active)

    return PruneResponse(
        status="ok",
        deleted_logs=result["deleted_logs"],
        deleted_metrics=result["deleted_metrics"],
        deleted_history=result["deleted_history"],
        deleted_ai_audit=result["deleted_ai_audit"],
        metrics=metrics_to_item(result["metrics"]),
    )


async def run_vacuum_operation(*, cooldown: bool = False) -> VacuumResponse:
    """
    VACUUM the database (writes pause while incoming logs wait in memory). 400 when the disk
    is too full, 409 while another prune or compaction runs. With cooldown (the external API),
    429 within 5 minutes of the last successful compaction.
    """
    db_path = get_db_path()

    async def _work() -> dict:
        if cooldown:
            _enforce_cooldown("vacuum", "Database compaction")
        try:
            result = await execute_vacuum(db_path)
        except InsufficientDiskSpaceError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(e),
            )
        except Exception:
            logger.exception("Database compaction failed")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Database compaction failed. See server logs for details.",
            )
        if cooldown:
            mark_operation_success("vacuum")
        return result

    try:
        result = await run_exclusive("vacuum", _work)
    except OperationInProgressError as e:
        raise operation_conflict(e.active)

    return VacuumResponse(
        status="ok",
        previous_size_bytes=result["previous_size_bytes"],
        new_size_bytes=result["new_size_bytes"],
        reclaimed_bytes=result["reclaimed_bytes"],
        metrics=metrics_to_item(result["metrics"]),
    )


@router.get("/maintenance/prune/preview", response_model=PrunePreviewResponse)
async def preview_prune(
    retention_days: Optional[int] = Query(None, description="Retention in days to preview (default: saved value)"),
    user: dict = Depends(get_current_user),
) -> PrunePreviewResponse:
    """
    Read-only preview of what a prune would delete right now for the given retention:
    logs, alert history by kind, AI audit records, and old storage metrics.
    """
    max_days = get_max_retention_days()
    if retention_days is not None and not (1 <= retention_days <= max_days):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"retention_days must be between 1 and {max_days}.",
        )

    def _preview(conn) -> dict:
        days = retention_days if retention_days is not None else get_effective_retention_days(conn)
        return compute_prune_preview(conn, days)

    return PrunePreviewResponse(**await run_db_query(_preview))


@router.post("/maintenance/prune", response_model=PruneResponse)
async def trigger_prune(user: dict = Depends(get_current_user)) -> PruneResponse:
    """
    Triggers log and alert history retention pruning, FTS5 index compaction,
    WAL truncation, and takes a fresh storage metrics snapshot (used when lowering retention
    and choosing to delete expired data immediately).
    Returns 409 while another prune or compaction is running.
    """
    return await run_prune_operation()


def _log_file_item(item: dict, retention_days: int) -> LogFileItem:
    """A snapshot's day file as the API item, with the time retention deletes it from."""
    keep = datetime.timedelta(days=retention_days)
    expires: Optional[str] = None
    try:
        day_end = datetime.datetime.fromisoformat(item["day"]).replace(tzinfo=datetime.timezone.utc) + datetime.timedelta(days=1)
        expires = (day_end + keep).isoformat()
    except ValueError:
        expires = None
    return LogFileItem(
        day=item["day"], file_name=item["file_name"], state=item["state"], logs=item["logs"],
        size_bytes=item["size_bytes"], expires_at=expires,
    )


@router.get("/system/storage", response_model=StorageOverviewResponse)
async def get_storage_overview(user: dict = Depends(get_current_user)) -> StorageOverviewResponse:
    """
    Fetch current disk usage, DB footprint, log count, and up to 30 days of historical storage metrics.
    """
    db_path = get_db_path()
    current = await asyncio.to_thread(get_cached_storage_metrics, db_path)

    def _get_history(conn):
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT recorded_at, db_size_bytes, disk_free_bytes, disk_total_bytes, total_logs_count
            FROM storage_metrics
            WHERE recorded_at >= datetime('now', '-30 days')
            ORDER BY recorded_at ASC
            """
        )
        rows = cursor.fetchall()
        return [metrics_to_item(r) for r in rows]

    history = await run_db_query(_get_history)
    backups = await asyncio.to_thread(db_backup.list_backups, db_backup.backups_dir(db_path))
    retention_days = await run_db_query(get_effective_retention_days)

    return StorageOverviewResponse(
        db_size_bytes=current["db_size_bytes"],
        disk_free_bytes=current["disk_free_bytes"],
        disk_total_bytes=current["disk_total_bytes"],
        total_logs_count=current["total_logs_count"],
        main_db_size_bytes=current.get("main_db_size_bytes", current["db_size_bytes"]),
        day_files_size_bytes=current.get("day_files_size_bytes", 0),
        log_files=[_log_file_item(f, retention_days) for f in current.get("log_files", [])],
        retention_days=retention_days,
        backups_size_bytes=sum(b.size_bytes for b in backups),
        backups_count=len(backups),
        history=history,
    )


@router.get("/system/storage/top-sources", response_model=TopSourcesResponse)
async def get_top_sources_route(user: dict = Depends(get_current_user)) -> TopSourcesResponse:
    """The five hosts and five apps with the most logs in the last 24 hours, worked out every 5 minutes."""
    found = get_top_sources()
    if found is None:
        return TopSourcesResponse()
    return TopSourcesResponse(
        as_of=found.as_of,
        since=found.since,
        total=found.total,
        hosts=[SourceCount(name=n, count=c) for n, c in found.hosts],
        apps=[SourceCount(name=n, count=c) for n, c in found.apps],
    )


def _series(found: storage_insights.Series) -> InsightSeries:
    return InsightSeries(
        names=found.names,
        days=[InsightSeriesDay(day=d, counts=c, other=o) for d, c, o in found.days],
    )


@router.get("/system/storage/insights", response_model=StorageInsightsResponse)
async def get_storage_insights(user: dict = Depends(get_current_user)) -> StorageInsightsResponse:
    """
    The Storage page's Insights: logs per day by severity, day file sizes, the top hosts and apps
    per day, errors and warnings per host per day, busy hours and drops per drop rule per day.
    Worked out when asked and reused for up to 5 minutes.
    """
    found = await asyncio.to_thread(storage_insights.work_out, get_db_path())
    return StorageInsightsResponse(
        as_of=found.as_of,
        timezone=found.timezone,
        days=[InsightDay(day=d, by_severity=c) for d, c in found.days],
        day_files=[
            InsightDayFile(day=f.day, state=f.state, logs=f.logs, size_bytes=f.size_bytes) for f in found.day_files
        ],
        hosts=_series(found.hosts),
        apps=_series(found.apps),
        host_problems=InsightHostProblems(
            names=found.host_problems.names,
            days=[InsightProblemDay(day=d, errors=e, warnings=w) for d, e, w in found.host_problems.days],
        ),
        busy_hours=found.busy_hours,
        drops=InsightDrops(
            rules=[InsightDropRule(id=r.id, name=r.name) for r in found.drops.rules],
            days=[InsightSeriesDay(day=d, counts=c, other=o) for d, c, o in found.drops.days],
        ),
        earlier_logs=found.earlier_logs,
    )


@router.get("/system/version", response_model=VersionResponse)
async def get_version_info(
    refresh: bool = False,
    user: dict | None = Depends(get_optional_user),
) -> VersionResponse:
    """
    Returns current application version and checks GHCR for stable updates.
    Anonymous callers get an empty version and no update check, so the endpoint neither
    reveals the running version nor lets anyone trigger outbound registry requests.
    """
    if refresh and not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    if not user:
        return VersionResponse(current_version="", checked_at=None)
    info = await check_for_updates(force_refresh=refresh)
    return VersionResponse(**info)

