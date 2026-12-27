"""
Recovery mode after a failed upgrade (core/lifecycle.py): what went wrong, and the two ways on.
Also the screen for logs from before 1.4.0 (legacy_router): keep or delete them.

Retry runs the upgrade again, reusing the backup the failed run made when the database is still
at its schema. Migrate without a backup is for a disk with no room for one. Both answer at once;
the web UI then follows /api/health until LogShed is ready or back in recovery.
"""

import asyncio
import shutil
import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_current_user
from app.core import backup as db_backup
from app.core import lifecycle, migrations
from app.core.config import get_db_path
from app.core.utils import get_server_timezone_name
from app.models import LegacyLogsResponse, MessageResponse, RecoveryResponse
from app.services import legacy_logs

router = APIRouter(prefix="/system/recovery", tags=["System & Maintenance"])


def _recovery_details(db_path: Path) -> RecoveryResponse:
    marker = lifecycle.recovery_marker()
    if not marker:
        return RecoveryResponse(status=lifecycle.status())
    folder = db_backup.backups_dir(db_path)
    name = marker.get("backup_filename")
    response = RecoveryResponse(
        status=lifecycle.RECOVERY,
        app_version=marker.get("app_version"),
        stage=marker.get("stage"),
        from_schema=marker.get("from_schema"),
        target_schema=marker.get("target_schema"),
        current_schema=marker.get("current_schema"),
        from_release=migrations.schema_release_text(marker.get("from_schema")),
        target_release=marker.get("app_version"),
        current_release=migrations.schema_release_text(marker.get("current_schema")),
        failed_at=marker.get("failed_at"),
        error=marker.get("error"),
        backup_filename=name,
        backup_available=bool(name) and db_backup.find_backup(folder, name) is not None,
        server_timezone=get_server_timezone_name(),
    )
    try:
        usage = shutil.disk_usage(folder if folder.exists() else db_path.parent)
        response.disk_free_bytes = usage.free
        response.disk_total_bytes = usage.total
        response.backup_floor_bytes = db_backup.free_space_floor(usage.total)
        response.database_size_bytes = db_path.stat().st_size
        current = lifecycle.read_user_version(db_path)
        pending = migrations.pending_steps(current)
        if pending:
            method, extra = migrations.backup_plan(db_path, pending)
            response.backup_needed_bytes = db_backup.backup_space_needed(db_path, method) + extra
    except (OSError, sqlite3.Error):
        pass
    return response


@router.get("", response_model=RecoveryResponse)
async def recovery_details(user: dict = Depends(get_current_user)) -> RecoveryResponse:
    """The failed upgrade: stage, error, schemas, the backup it made, and the disk figures."""
    return await asyncio.to_thread(_recovery_details, get_db_path())


async def _retry(skip_backup: bool) -> MessageResponse:
    if not await lifecycle.request_retry(skip_backup):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="LogShed is not in recovery mode.")
    return MessageResponse(status="upgrading")


@router.post("/retry", response_model=MessageResponse)
async def retry_upgrade(user: dict = Depends(get_current_user)) -> MessageResponse:
    """Run the upgrade again, backing up first unless the failed run's backup can be reused."""
    return await _retry(skip_backup=False)


@router.post("/skip-backup", response_model=MessageResponse)
async def upgrade_without_backup(user: dict = Depends(get_current_user)) -> MessageResponse:
    """Run the upgrade again without a backup (when the disk has no room for one)."""
    return await _retry(skip_backup=True)


# --- Logs from before 1.4.0 (lifecycle.LEGACY_LOGS, services/legacy_logs.py) ---

legacy_router = APIRouter(prefix="/system/legacy-logs", tags=["System & Maintenance"])


def _legacy_details(db_path: Path) -> LegacyLogsResponse:
    snap = lifecycle.snapshot()
    if snap["status"] != lifecycle.LEGACY_LOGS:
        return LegacyLogsResponse(status=snap["status"])
    response = LegacyLogsResponse(
        status=lifecycle.LEGACY_LOGS,
        stage=snap.get("stage"),
        error=lifecycle.legacy_error() or None,
        server_timezone=get_server_timezone_name(),
    )
    # The figures read the table, which a running conversion is copying: only while choosing
    if snap.get("stage") == legacy_logs.STAGE_CHOOSE:
        found = legacy_logs.figures(db_path)
        if found is not None:
            response.count = found.count
            response.oldest = found.oldest
            response.newest = found.newest
            response.converted = found.converted
            response.keep_needed_bytes = found.keep_needed_bytes
            response.delete_needed_bytes = found.delete_needed_bytes
            response.free_bytes = found.free_bytes
    return response


@legacy_router.get("", response_model=LegacyLogsResponse)
async def legacy_logs_details(user: dict = Depends(get_current_user)) -> LegacyLogsResponse:
    """The logs from before 1.4.0 LogShed waits about: how many, their dates, and the space Keep and Delete need."""
    return await asyncio.to_thread(_legacy_details, get_db_path())


def _refuse_without_space(needed: int, free: int) -> None:
    if free < needed:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Needs about {db_backup.format_bytes(needed)} free; {db_backup.format_bytes(free)} is free.",
        )


@legacy_router.post("/convert", response_model=MessageResponse)
async def keep_legacy_logs(user: dict = Depends(get_current_user)) -> MessageResponse:
    """Keep them: copy them into the daily log files, then shrink the database; LogShed starts when it is done."""
    figures = await asyncio.to_thread(legacy_logs.figures, get_db_path())
    if figures is not None:
        _refuse_without_space(figures.keep_needed_bytes, figures.free_bytes)
    if not await lifecycle.request_legacy("keep"):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="LogShed is not waiting for this choice.")
    return MessageResponse(status="converting")


@legacy_router.post("/delete", response_model=MessageResponse)
async def delete_legacy_logs(user: dict = Depends(get_current_user)) -> MessageResponse:
    """Delete them for good, then shrink the database; LogShed starts when it is done."""
    # Asked only while it waits: the figures read the table a running choice works on
    if lifecycle.snapshot().get("stage") == legacy_logs.STAGE_CHOOSE:
        figures = await asyncio.to_thread(legacy_logs.figures, get_db_path())
        if figures is not None:
            _refuse_without_space(figures.delete_needed_bytes, figures.free_bytes)
    if not await lifecycle.request_legacy("delete"):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="LogShed is not waiting for this choice.")
    return MessageResponse(status="deleting")
