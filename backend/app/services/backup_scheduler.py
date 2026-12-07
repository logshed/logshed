"""
Scheduled database backups: settings, due-time evaluation and background worker.

Off by default. Runs daily or weekly at a configured local server time (TZ), writing a
settings-and-history-only archive by default (METHOD_WITHOUT_LOGS, small and fast) or a full
archive including day files when the user opts in (METHOD_VACUUM_INTO, day_files=True). Uses
the shared operation guard so it never overlaps a manual backup, prune or compaction, checks
the free-space floor before writing, and keeps the last N scheduled backups.
"""

import asyncio
import datetime
import logging
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Literal, Optional, Union

from app.api.deps import run_db_query
from app.core import backup as db_backup
from app.core.config import parse_bool
from app.core.utils import get_server_tzinfo
from app.models import BackupScheduleResponse, BackupScheduleUpdateRequest
from app.services.operation_guard import OperationInProgressError, run_exclusive
from app.services.system_settings import put_settings

# Share the "backup" logger suffix with api/backups.py and core/backup.py
logger = logging.getLogger("app.backup")

DEFAULT_FREQUENCY: Literal["daily", "weekly"] = "weekly"
DEFAULT_DAY_OF_WEEK = 0  # Sunday
DEFAULT_SCHEDULE_TIME = "03:00"
DEFAULT_KEEP_COUNT = 4
MIN_KEEP_COUNT = 1
MAX_KEEP_COUNT = 30

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")

SCHEDULE_CONFIG_KEYS: tuple[str, ...] = (
    "backup_schedule_enabled",
    "backup_schedule_frequency",
    "backup_schedule_day_of_week",
    "backup_schedule_time",
    "backup_schedule_keep_count",
    "backup_schedule_include_logs",
)

SCHEDULE_STATE_KEYS: tuple[str, ...] = (
    "backup_schedule_armed_at",
    "backup_schedule_last_run",
    "backup_schedule_last_status",
    "backup_schedule_last_error",
    "backup_schedule_last_filename",
)

ALL_SCHEDULE_KEYS: tuple[str, ...] = SCHEDULE_CONFIG_KEYS + SCHEDULE_STATE_KEYS


def _read_schedule_rows(conn: sqlite3.Connection) -> dict[str, str]:
    placeholders = ",".join("?" * len(ALL_SCHEDULE_KEYS))
    rows = conn.execute(
        f"SELECT key, value FROM system_settings WHERE key IN ({placeholders})",
        ALL_SCHEDULE_KEYS,
    ).fetchall()
    return {r[0]: r[1] for r in rows}


def _parse_frequency(raw: Optional[str]) -> Literal["daily", "weekly"]:
    val = (raw or "").strip().lower()
    return "daily" if val == "daily" else "weekly"


def _parse_day_of_week(raw: Optional[str]) -> int:
    try:
        val = int((raw or "").strip())
        if 0 <= val <= 6:
            return val
    except ValueError:
        pass
    return DEFAULT_DAY_OF_WEEK


def _parse_keep_count(raw: Optional[str]) -> int:
    try:
        val = int((raw or "").strip())
        return max(MIN_KEEP_COUNT, min(MAX_KEEP_COUNT, val))
    except ValueError:
        return DEFAULT_KEEP_COUNT


def parse_schedule_time(raw: Optional[str]) -> tuple[int, int]:
    """Parse HH:MM (24-hour); falls back to 03:00 if missing or invalid."""
    text = (raw or "").strip()
    m = _TIME_RE.match(text)
    if not m:
        return 3, 0
    return int(m.group(1)), int(m.group(2))


def _normalize_schedule_time(raw: Optional[str]) -> str:
    h, m = parse_schedule_time(raw)
    return f"{h:02d}:{m:02d}"


def schedule_from_rows(rows: dict[str, str]) -> BackupScheduleResponse:
    """Build a BackupScheduleResponse from stored system_settings rows."""
    raw_status = (rows.get("backup_schedule_last_status") or "").strip().lower()
    last_status: Optional[Literal["ok", "failed"]] = (
        "ok" if raw_status == "ok" else "failed" if raw_status == "failed" else None
    )
    last_run = (rows.get("backup_schedule_last_run") or "").strip() or None
    last_error = (rows.get("backup_schedule_last_error") or "").strip() or None
    last_filename = (rows.get("backup_schedule_last_filename") or "").strip() or None
    return BackupScheduleResponse(
        enabled=parse_bool(rows.get("backup_schedule_enabled"), False),
        frequency=_parse_frequency(rows.get("backup_schedule_frequency")),
        day_of_week=_parse_day_of_week(rows.get("backup_schedule_day_of_week")),
        schedule_time=_normalize_schedule_time(rows.get("backup_schedule_time")),
        keep_count=_parse_keep_count(rows.get("backup_schedule_keep_count")),
        include_logs=parse_bool(rows.get("backup_schedule_include_logs"), False),
        last_run=last_run,
        last_status=last_status,
        last_error=last_error,
        last_filename=last_filename,
    )


def read_backup_schedule(conn: sqlite3.Connection) -> BackupScheduleResponse:
    """Read the current backup schedule configuration and last run outcome."""
    return schedule_from_rows(_read_schedule_rows(conn))


def save_backup_schedule(
    conn: sqlite3.Connection,
    req: BackupScheduleUpdateRequest,
    now_iso: Optional[str] = None,
) -> BackupScheduleResponse:
    """
    Save the scheduled backup configuration. Enabling the schedule or changing its cadence/time
    sets backup_schedule_armed_at so it waits for the next scheduled slot instead of running at once.
    """
    now_iso = now_iso or datetime.datetime.now(datetime.timezone.utc).isoformat()
    prev = read_backup_schedule(conn)
    clean_time = _normalize_schedule_time(req.schedule_time)

    updates: dict[str, str] = {
        "backup_schedule_enabled": "true" if req.enabled else "false",
        "backup_schedule_frequency": req.frequency,
        "backup_schedule_day_of_week": str(req.day_of_week),
        "backup_schedule_time": clean_time,
        "backup_schedule_keep_count": str(req.keep_count),
        "backup_schedule_include_logs": "true" if req.include_logs else "false",
    }

    schedule_changed = (
        (req.enabled and not prev.enabled)
        or req.frequency != prev.frequency
        or (req.frequency == "weekly" and req.day_of_week != prev.day_of_week)
        or clean_time != prev.schedule_time
    )
    if req.enabled and schedule_changed:
        updates["backup_schedule_armed_at"] = now_iso

    put_settings(conn, [(k, v, False) for k, v in updates.items()], now=now_iso)
    conn.commit()
    return read_backup_schedule(conn)


def _latest_slot(
    now_local: datetime.datetime,
    frequency: Literal["daily", "weekly"],
    day_of_week: int,
    hour: int,
    minute: int,
) -> Optional[datetime.datetime]:
    """
    The most recent scheduled slot at or before `now_local` in `now_local`'s timezone.
    For daily schedules before today's time, returns None (today's slot has not arrived yet;
    a missed backup from yesterday does not fire today before today's scheduled time).
    For weekly schedules, returns the most recent matching weekday at HH:MM (which may be earlier
    this week if LogShed was offline during that slot).
    """
    tz = now_local.tzinfo
    if frequency == "daily":
        today_slot = datetime.datetime(now_local.year, now_local.month, now_local.day, hour, minute, tzinfo=tz)
        if now_local < today_slot:
            return None
        return today_slot

    # Sunday = 0 .. Saturday = 6 (Python weekday(): Monday = 0 .. Sunday = 6)
    now_dow = (now_local.weekday() + 1) % 7
    days_since = (now_dow - day_of_week) % 7
    slot_date = now_local.date() - datetime.timedelta(days=days_since)
    slot_dt = datetime.datetime(slot_date.year, slot_date.month, slot_date.day, hour, minute, tzinfo=tz)
    if now_local < slot_dt:
        prev_date = slot_date - datetime.timedelta(days=7)
        slot_dt = datetime.datetime(prev_date.year, prev_date.month, prev_date.day, hour, minute, tzinfo=tz)
    return slot_dt


def _parse_iso_in_tz(raw: Optional[str], tz: Optional[datetime.tzinfo]) -> Optional[datetime.datetime]:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(tz) if tz is not None else dt


def is_backup_due(rows: dict[str, str], now_local: Optional[datetime.datetime] = None) -> bool:
    """
    True when scheduled backups are enabled, the latest scheduled slot has arrived, the schedule
    was armed at or before that slot, and no scheduled run has happened since that slot.
    """
    if not parse_bool(rows.get("backup_schedule_enabled"), False):
        return False

    tz = now_local.tzinfo if now_local is not None else get_server_tzinfo()
    now_local = now_local if now_local is not None else datetime.datetime.now(tz)

    frequency = _parse_frequency(rows.get("backup_schedule_frequency"))
    day_of_week = _parse_day_of_week(rows.get("backup_schedule_day_of_week"))
    hour, minute = parse_schedule_time(rows.get("backup_schedule_time"))

    slot_dt = _latest_slot(now_local, frequency, day_of_week, hour, minute)
    if slot_dt is None:
        return False

    armed_dt = _parse_iso_in_tz(rows.get("backup_schedule_armed_at"), tz)
    if armed_dt is not None and slot_dt < armed_dt:
        return False

    last_run_dt = _parse_iso_in_tz(rows.get("backup_schedule_last_run"), tz)
    if last_run_dt is not None and last_run_dt >= slot_dt:
        return False

    return True


async def run_scheduled_backup(
    db_path: Union[str, Path],
    cancel: Optional[threading.Event] = None,
) -> dict[str, Any]:
    """
    Run one scheduled backup under the shared operation guard, record the outcome in
    system_settings, then prune older scheduled archives beyond keep_count (a failed prune is
    logged and tried again after the next backup). Any failure of the backup itself is recorded,
    so the schedule waits for its next time instead of running again at once. Returns a status dict.
    """
    effective_db = Path(db_path)

    def _read_config_and_schema(conn: sqlite3.Connection) -> tuple[BackupScheduleResponse, int]:
        sched = read_backup_schedule(conn)
        schema = int(conn.execute("PRAGMA user_version;").fetchone()[0])
        return sched, schema

    sched, schema = await run_db_query(_read_config_and_schema, custom_db_path=effective_db)
    if not sched.enabled:
        return {"status": "skipped"}

    include_logs = sched.include_logs
    keep_count = sched.keep_count
    kind = db_backup.scheduled_kind(without_logs=not include_logs)
    method = db_backup.METHOD_VACUUM_INTO if include_logs else db_backup.METHOD_WITHOUT_LOGS

    async def _work() -> dict[str, Any]:
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        try:
            result = await asyncio.to_thread(
                db_backup.create_backup,
                effective_db,
                kind=kind,
                schema_version=schema,
                method=method,
                cancel=cancel,
                day_files=include_logs,
            )
        except db_backup.BackupCancelled:
            logger.info("Scheduled database backup stopped because LogShed is shutting down.")
            return {"status": "cancelled"}
        except Exception as exc:
            if isinstance(exc, (db_backup.BackupError, OSError, sqlite3.Error)):
                logger.warning(f"Scheduled database backup failed: {exc}")
            else:
                logger.exception("Scheduled database backup failed unexpectedly")
            err_text = str(exc) or type(exc).__name__

            def _record_fail(conn: sqlite3.Connection) -> None:
                put_settings(
                    conn,
                    [
                        ("backup_schedule_last_run", now_iso, False),
                        ("backup_schedule_last_status", "failed", False),
                        ("backup_schedule_last_error", err_text, False),
                    ],
                    now=now_iso,
                )
                conn.commit()

            await run_db_query(_record_fail, custom_db_path=effective_db)
            return {"status": "failed", "error": err_text}

        def _record_ok(conn: sqlite3.Connection) -> None:
            put_settings(
                conn,
                [
                    ("backup_schedule_last_run", now_iso, False),
                    ("backup_schedule_last_status", "ok", False),
                    ("backup_schedule_last_error", "", False),
                    ("backup_schedule_last_filename", result.path.name, False),
                ],
                now=now_iso,
            )
            conn.commit()

        await run_db_query(_record_ok, custom_db_path=effective_db)

        try:
            pruned = await asyncio.to_thread(
                db_backup.prune_scheduled_backups,
                db_backup.backups_dir(effective_db),
                keep_count,
            )
        except Exception as exc:
            logger.warning(f"Could not delete older scheduled backups (tried again after the next one): {exc}")
            pruned = 0
        return {
            "status": "ok",
            "filename": result.path.name,
            "size_bytes": result.size_bytes,
            "pruned": pruned,
        }

    try:
        return await run_exclusive("backup", _work)
    except OperationInProgressError as exc:
        logger.info(f"Scheduled database backup deferred: {exc.active or 'another operation'} is running.")
        return {"status": "busy"}


class BackupScheduleWorker:
    """
    Background worker that checks whether a scheduled database backup is due and runs it.
    Off by default until enabled in Storage > Database Backups.
    """

    CHECK_INTERVAL = 30.0
    ERROR_BACKOFF = 5.0
    ERROR_BACKOFF_MAX = 3600.0
    # After a run that raised (its outcome, or the schedule read before it, failed, so the backup
    # may still look due), how long before the next try unless a schedule change wakes the worker, so a database that cannot be written does not mean a backup every few seconds
    FAILED_RUN_HOLD = 3600.0

    def __init__(self, db_path: Union[str, Path]):
        self._db_path = Path(db_path)
        self._running = False
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._cancel = threading.Event()
        self._active_task: Optional[asyncio.Task] = None
        self._hold_until = 0.0

    def wake(self) -> None:
        """Wake the worker to re-check the schedule (e.g. after settings change), ending any hold."""
        self._hold_until = 0.0
        self._wake_event.set()

    def _should_run(self) -> bool:
        if time.monotonic() < self._hold_until:
            return False
        try:
            conn = sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True, timeout=5.0)
        except Exception:
            try:
                conn = sqlite3.connect(self._db_path, timeout=5.0)
            except Exception:
                return False
        try:
            rows = _read_schedule_rows(conn)
            return is_backup_due(rows)
        except Exception as exc:
            logger.warning(f"Error checking backup schedule: {exc}")
            return False
        finally:
            conn.close()

    async def run(self) -> None:
        """Main loop: check every CHECK_INTERVAL seconds whether a scheduled backup is due."""
        self._running = True
        self._cancel.clear()
        logger.info("BackupScheduleWorker started.")
        backoff = self.ERROR_BACKOFF

        while self._running:
            try:
                if await asyncio.to_thread(self._should_run):
                    self._active_task = asyncio.create_task(
                        run_scheduled_backup(self._db_path, cancel=self._cancel)
                    )
                    try:
                        await self._active_task
                    finally:
                        self._active_task = None
                    backoff = self.ERROR_BACKOFF
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"BackupScheduleWorker error, backing off for {backoff}s: {exc}")
                self._hold_until = time.monotonic() + self.FAILED_RUN_HOLD
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                    break
                except asyncio.TimeoutError:
                    backoff = min(backoff * 2.0, self.ERROR_BACKOFF_MAX)
                    continue

            if not self._running:
                break

            self._wake_event.clear()
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=self.CHECK_INTERVAL)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

    async def stop(self, timeout: float = 10.0) -> None:
        """Stop the worker and cancel any in-flight scheduled backup cleanly."""
        self._running = False
        self._cancel.set()
        self._stop_event.set()
        self._wake_event.set()
        task = self._active_task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            except Exception:
                pass
        logger.info("BackupScheduleWorker stopping.")
