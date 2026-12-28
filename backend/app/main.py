"""
Main FastAPI application entry point for LogShed.
Configures lifespan events, CORS middleware, background ingestion workers, and API routes.
"""

import asyncio
import base64
import datetime
import hashlib
import html
import logging
import os
import re
import signal
import sqlite3
import sys
from contextlib import asynccontextmanager
from time import monotonic as _monotonic
from typing import Any, Optional, Union

from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api import (
    ai,
    alerts,
    aliases,
    auth,
    backups,
    config_transfer,
    docker_hosts,
    drop_rules,
    external_v1,
    logs,
    mcp,
    notifications,
    patterns,
    recovery,
    saved_views,
    settings,
    severity_rules,
    system,
    tokens,
)
from app.api.deps import get_current_user, get_optional_user, require_auth_or_token, run_db_query
from app.collectors.docker_collector import DockerTailer
from app.collectors.docker_pool import DockerCollectorPool
from app.collectors.syslog import SyslogServer
from app.collectors.syslog_tls import SyslogTLSFiles
from app.core.config import (
    env_bool,
    get_cors_origins,
    get_data_dir,
    get_db_path,
    get_syslog_port,
    get_syslog_tls_files,
    get_syslog_tls_port,
    get_syslog_max_tcp_connections,
    get_syslog_max_tcp_connections_per_ip,
    get_syslog_tcp_inactivity_timeout,
    get_cached_setting,
)
from app.core.loop_lag import get_loop_lag_monitor
from app.core import backup as db_backup
from app.core import data_filesystem, instance_lock, lifecycle
from app.core.migrations import (
    DatabaseNewerThanAppError,
    MigrationBackupError,
    MigrationCancelled,
    MigrationRun,
    release_label,
    run_migrations,
)
from app.core.pipeline import KeyedMultilineAssembler, QueueConsumer, InternalLogHandler
from app.core.security import get_or_create_master_key
from app.core.static_files import mount_frontend
from app.services.backup_scheduler import BackupScheduleWorker
from app.services.daily_digest import DailyDigestWorker
from app.services import legacy_logs
from app.services.fts_indexer import FTSIndexWorker
from app.services.pattern_worker import PatternWorker
from app.services.retention import PruneWorker
from app.services.storage_metrics import StorageMetricsWorker
from app.services.top_sources import TopSourcesWorker
from app.version import APP_VERSION

logger = logging.getLogger(__name__)

# Silence uvicorn HTTP request access logger to prevent self-logging feedback loops
logging.getLogger("uvicorn.access").setLevel(logging.WARNING)


class _ServerTimeFormatter(logging.Formatter):
    """Console lines with the time in the server's time zone (TZ), as the web UI shows times."""

    def formatTime(self, record: logging.LogRecord, datefmt: Optional[str] = None) -> str:
        from app.core.utils import get_server_tzinfo
        when = datetime.datetime.fromtimestamp(record.created, get_server_tzinfo())
        return when.strftime(datefmt or "%Y-%m-%d %H:%M:%S")


class _ConsoleHandler(logging.StreamHandler):
    """
    LogShed's own messages on stderr beside uvicorn's, which is what `docker logs` shows. Writes to
    sys.stderr as it is when each record arrives, as logging's last-resort handler does.
    """

    _logshed_console = True

    def __init__(self) -> None:
        super().__init__()
        self.setLevel(logging.INFO)
        self.setFormatter(_ServerTimeFormatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s"))

    @property
    def stream(self):
        return sys.stderr

    @stream.setter
    def stream(self, value) -> None:
        pass


def install_console_log_handler() -> logging.Handler:
    """
    Print INFO and above from logger 'app' to stderr. Added once however often this module is
    imported or the app is built. The root logger keeps no handler and 'app' keeps propagating,
    so nothing prints twice and pytest's caplog still sees every record.
    """
    app_logger = logging.getLogger("app")
    for handler in app_logger.handlers:
        if getattr(handler, "_logshed_console", False):
            return handler
    handler = _ConsoleHandler()
    app_logger.addHandler(handler)
    if app_logger.level == logging.NOTSET or app_logger.level > logging.INFO:
        app_logger.setLevel(logging.INFO)
    return handler


install_console_log_handler()

# Module-level worker references for lifespan management
_queue_consumer: Optional[QueueConsumer] = None
_fts_worker: Optional[FTSIndexWorker] = None
_pattern_worker: Optional[PatternWorker] = None
_metrics_worker: Optional[StorageMetricsWorker] = None
_top_sources_worker: Optional[TopSourcesWorker] = None
_prune_worker: Optional[PruneWorker] = None
_backup_schedule_worker: Optional[BackupScheduleWorker] = None
_daily_digest_worker: Optional[DailyDigestWorker] = None
_silence_watcher: Optional[Any] = None
_silence_task: Optional[asyncio.Task] = None
_syslog_server: Optional[SyslogServer] = None
_docker_tailer: Optional[DockerTailer] = None
_docker_pool: Optional[DockerCollectorPool] = None
_assembler: Optional[KeyedMultilineAssembler] = None
_internal_log_handler: Optional[InternalLogHandler] = None
_alert_evaluator: Optional[Any] = None
_background_tasks: list[asyncio.Task] = []


def get_daily_digest_worker() -> Optional[DailyDigestWorker]:
    """Returns the active DailyDigestWorker instance, or None if uninitialized."""
    return _daily_digest_worker


def get_backup_schedule_worker() -> Optional[BackupScheduleWorker]:
    """Returns the active BackupScheduleWorker instance, or None if uninitialized."""
    return _backup_schedule_worker


def get_internal_log_handler() -> Optional[InternalLogHandler]:
    """Returns the active InternalLogHandler instance, or None if uninitialized or disabled."""
    return _internal_log_handler


def get_syslog_server() -> Optional[SyslogServer]:
    """Returns the active SyslogServer instance, or None if uninitialized or failed."""
    return _syslog_server


def get_docker_pool() -> Optional[DockerCollectorPool]:
    """Returns the active DockerCollectorPool instance, or None if uninitialized."""
    return _docker_pool


def get_docker_tailer() -> Optional[DockerTailer]:
    """Returns the active primary DockerTailer instance (endpoint ID 1), or None if uninitialized or failed."""
    if _docker_pool:
        return _docker_pool.get_tailer(1)
    return _docker_tailer


def get_assembler() -> Optional[KeyedMultilineAssembler]:
    """Returns the active KeyedMultilineAssembler instance, or None if uninitialized."""
    return _assembler


def configure_internal_log_handler(
    level: Optional[Union[int, str]],
    alias_cache: Optional[Any] = None,
) -> Optional[InternalLogHandler]:
    """
    Dynamically configure or disable the active internal log handler on logger 'app'.
    Accepts integer logging levels, string level names ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'),
    or 'DISABLED' / 'OFF' / 'NONE' / None to disable internal logging.
    """
    global _internal_log_handler
    from app.core.config import parse_internal_log_level
    parsed = None if level is None else parse_internal_log_level(level)

    app_logger = logging.getLogger("app")
    if parsed is None:
        if _internal_log_handler is not None:
            _internal_log_handler.set_internal_level(None)
            try:
                app_logger.removeHandler(_internal_log_handler)
            except Exception:
                pass
            _internal_log_handler = None
        app_logger.setLevel(logging.INFO)
        return None

    if _internal_log_handler is None:
        _internal_log_handler = InternalLogHandler(level=parsed, alias_cache=alias_cache)
        if _internal_log_handler not in app_logger.handlers:
            app_logger.addHandler(_internal_log_handler)
    else:
        _internal_log_handler.set_internal_level(parsed)
        _internal_log_handler.bind_running_loop()
        if alias_cache is not None:
            _internal_log_handler.set_alias_cache(alias_cache)
        if _internal_log_handler not in app_logger.handlers:
            app_logger.addHandler(_internal_log_handler)

    # Logger 'app' passes INFO to the console whatever is stored, and DEBUG as well when DEBUG is
    # stored. Never raise it to WARNING or ERROR: that would hide LogShed's console messages.
    app_logger.setLevel(min(parsed, logging.INFO))

    return _internal_log_handler



_WORKER_INITIAL_BACKOFF_SECONDS = 1.0
_WORKER_HEALTHY_RUN_SECONDS = 60.0


async def _supervise_worker(coro_fn, name: str, *args, **kwargs) -> None:
    """
    Supervisor wrapper running a worker coroutine with exception isolation
    and exponential backoff restart without crashing the event loop (docs/spec/architecture/processes.md).
    The backoff starts again from its initial value when the worker ran for at least
    _WORKER_HEALTHY_RUN_SECONDS before failing, so an occasional crash after a long healthy
    run is retried quickly instead of waiting out the backoff of earlier crashes.
    """
    backoff = _WORKER_INITIAL_BACKOFF_SECONDS
    while True:
        started_at = _monotonic()
        try:
            await coro_fn(*args, **kwargs)
            break
        except asyncio.CancelledError:
            break
        except Exception as e:
            if _monotonic() - started_at >= _WORKER_HEALTHY_RUN_SECONDS:
                backoff = _WORKER_INITIAL_BACKOFF_SECONDS
            logger.error(f"Worker '{name}' crashed with error: {e}. Restarting in {backoff:.1f}s...")
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                break
            backoff = min(backoff * 2.0, 60.0)


async def _drop_filter_flush_worker() -> None:
    """
    Background worker that periodically flushes the in-memory drop and severity rule counts
    to SQLite every 30 seconds to minimize write contention.
    """
    from app.services.drop_filter import get_drop_filter
    from app.services.severity_rules import get_severity_filter

    while True:
        try:
            await asyncio.sleep(30)
            await asyncio.to_thread(get_drop_filter().flush_counts)
            await asyncio.to_thread(get_severity_filter().flush_counts)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.debug(f"Error flushing drop counts: {e}")
            await asyncio.sleep(10)


async def _source_activity_flush_worker() -> None:
    """
    Save when each source last sent a log once a minute, so it survives a restart, and read the
    host aliases' and Docker hosts' addresses again, which forgetting old sources keeps.
    """
    from app.services.source_activity import get_source_activity

    warned = False
    while True:
        try:
            await asyncio.sleep(60)
            activity = get_source_activity()
            await asyncio.to_thread(activity.refresh_configured)
            await asyncio.to_thread(activity.flush)
            warned = False
        except asyncio.CancelledError:
            break
        except Exception as e:
            # Once until a save works again: the times are kept in memory and retried each minute
            if not warned:
                logger.warning(f"Could not save when sources last sent a log (retried every minute): {e}")
                warned = True


async def _maintenance_sweep_worker(db_path) -> None:
    """
    Background worker that closes expired maintenance sessions, flushes per-session
    dropped-log counters, and keeps the in-memory session cache current (30s cadence).
    Runs once immediately so active targeted maintenance sessions survive a restart.
    """
    import sqlite3

    from app.core.migrations import get_connection
    from app.services.maintenance_service import refresh_maintenance_cache

    def _sweep() -> None:
        conn = get_connection(db_path)
        conn.row_factory = sqlite3.Row
        try:
            refresh_maintenance_cache(conn)
        finally:
            conn.close()

    while True:
        try:
            await asyncio.to_thread(_sweep)
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.debug(f"Error sweeping maintenance sessions: {e}")
            await asyncio.sleep(10)


def _check_day_files(conn) -> None:
    from app.services import day_store
    found = day_store.check_files(conn)
    for day in found.finished_deletes:
        logger.info(f"Finished deleting the log file of {day} (UTC), which a stop part way had left.")
    if found.unlisted:
        logger.warning(
            f"LogShed does not use these log files beside the database, because it has no record of them "
            f"(left by a restore, or copied in by hand): {', '.join(found.unlisted)}. "
            "Move or delete them when you no longer need them."
        )


async def _start_services(db_path) -> None:
    """Everything start-up does once the database is at the current schema: settings, workers and listeners."""
    global _queue_consumer, _fts_worker, _pattern_worker, _metrics_worker, _top_sources_worker, _prune_worker, _backup_schedule_worker, _daily_digest_worker, _syslog_server, _docker_tailer, _docker_pool, _assembler, _alert_evaluator, _background_tasks, _internal_log_handler, _silence_watcher, _silence_task
    await asyncio.to_thread(get_or_create_master_key)

    # Finish what a crash left of a day file's deletion, and name day files the catalogue does not list
    try:
        await run_db_query(_check_day_files, custom_db_path=Path(db_path))
    except Exception as e:
        logger.warning(f"Could not check the log files beside the database: {e}")

    from app.core.config import get_all_system_settings, refresh_settings_cache, warn_env_overrides, warn_retired_env_vars
    warn_retired_env_vars()
    # Name the variables that are invalid, or that override a different value saved in the web UI
    try:
        warn_env_overrides(await run_db_query(get_all_system_settings, custom_db_path=Path(db_path)))
    except Exception as e:
        logger.warning(f"Could not compare the environment with the saved settings: {e}")
    # The same for Primary Docker's fields that DOCKER_HOST, ENABLE_DOCKER and DOCKER_EXCLUDE_CONTAINERS set
    from app.core.config import warn_primary_docker_env
    from app.services.docker_endpoints import load_docker_endpoints
    try:
        primary = await run_db_query(
            lambda conn: load_docker_endpoints(conn, endpoint_id=1, stored=True), custom_db_path=Path(db_path)
        )
        warn_primary_docker_env(primary[0] if primary else None)
    except Exception as e:
        logger.warning(f"Could not compare the environment with Primary Docker's saved settings: {e}")

    # TLS_HYBRID_ONLY works through OpenSSL's configuration: say whether it took effect
    from app.core.tls_policy import log_hybrid_only_status
    await asyncio.to_thread(log_hybrid_only_status)

    # Load the settings cache in a thread, so the first requests do not read it on the event loop
    await refresh_settings_cache()

    # Pre-seed Docker endpoints from DOCKER_ADDITIONAL_HOSTS if present
    try:
        from app.core.config import get_docker_additional_hosts
        from app.core.security import encrypt_value
        add_hosts = get_docker_additional_hosts()
        if add_hosts:
            def _seed_docker_hosts(conn: sqlite3.Connection):
                cur = conn.cursor()
                now_seed_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
                for h in add_hosts:
                    cur.execute("SELECT id FROM docker_endpoints WHERE name = ?", (h["name"],))
                    if not cur.fetchone():
                        raw_k = h.get("client_key")
                        enc_k = encrypt_value(raw_k.strip()) if (raw_k and raw_k.strip()) else None
                        cur.execute(
                            """
                            INSERT INTO docker_endpoints (
                                name, url, source_alias, enabled, tls_enabled,
                                ca_cert, client_cert, client_key, exclude_containers,
                                created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                h["name"],
                                h["url"],
                                h["source_alias"],
                                h["enabled"],
                                h["tls_enabled"],
                                h.get("ca_cert"),
                                h.get("client_cert"),
                                enc_k,
                                h.get("exclude_containers", ""),
                                now_seed_iso,
                                now_seed_iso,
                            ),
                        )
                conn.commit()

            await run_db_query(_seed_docker_hosts, custom_db_path=Path(db_path))
    except Exception as e:
        logger.warning(f"Error pre-seeding additional Docker hosts: {e}")

    # Ensure user presets directories exist in DATA_DIR
    for preset_sub in ("alerts", "drops"):
        (Path(get_data_dir()) / "presets" / preset_sub).mkdir(parents=True, exist_ok=True)

    # Measure event loop lag (reported by /api/health and the navbar)
    _background_tasks.append(asyncio.create_task(_supervise_worker(get_loop_lag_monitor().run, "LoopLagMonitor")))

    # Initialize in-memory drop filter cache
    from app.services.drop_filter import init_drop_filter
    init_drop_filter(db_path)
    from app.services.severity_rules import init_severity_filter
    init_severity_filter(db_path)
    _background_tasks.append(asyncio.create_task(_supervise_worker(_drop_filter_flush_worker, "DropFilterWorker")))
    _background_tasks.append(asyncio.create_task(_supervise_worker(_maintenance_sweep_worker, "MaintenanceSweepWorker", db_path)))

    # When each source last sent a log (Settings -> Sources), read back from the last run
    from app.services.source_activity import init_source_activity
    await asyncio.to_thread(init_source_activity, db_path)
    _background_tasks.append(asyncio.create_task(_supervise_worker(_source_activity_flush_worker, "SourceActivityWorker")))

    # A line in LogShed's own log when received logs were lost (queue full, or refused by the database)
    from app.services.lost_logs import LostLogsReporter
    _background_tasks.append(asyncio.create_task(_supervise_worker(LostLogsReporter().run, "LostLogsReporter")))

    # Initialize in-memory alert evaluator
    from app.services.alert_evaluator import init_alert_evaluator
    _alert_evaluator = init_alert_evaluator(db_path)

    # 2. Shared KeyedMultilineAssembler for all collectors
    _assembler = KeyedMultilineAssembler()

    # 3. Start FTSIndexWorker, PatternWorker and QueueConsumer
    _fts_worker = FTSIndexWorker(db_path)
    _background_tasks.append(asyncio.create_task(_supervise_worker(_fts_worker.run, "FTSIndexWorker")))

    from app.services.alert_evaluator import get_alert_evaluator

    # The evaluator in use when the patterns are new (a restore may set up another)
    _pattern_worker = PatternWorker(
        db_path, on_new_patterns=lambda ids: get_alert_evaluator().evaluate_new_patterns(ids)
    )
    _background_tasks.append(asyncio.create_task(_supervise_worker(_pattern_worker.run, "PatternWorker")))

    _queue_consumer = QueueConsumer(db_path, fts_indexer=_fts_worker, alert_evaluator=_alert_evaluator)
    _background_tasks.append(asyncio.create_task(_supervise_worker(_queue_consumer.run, "QueueConsumer")))

    # 4. Start StorageMetricsWorker
    _metrics_worker = StorageMetricsWorker(db_path)
    _background_tasks.append(asyncio.create_task(_supervise_worker(_metrics_worker.run, "StorageMetricsWorker")))

    # Top hosts and apps of the last 24 hours (Storage page), every 5 minutes
    _top_sources_worker = TopSourcesWorker(db_path)
    _background_tasks.append(asyncio.create_task(_supervise_worker(_top_sources_worker.run, "TopSourcesWorker")))

    # 5. Start PruneWorker (runs automated daily retention pruning)
    _prune_worker = PruneWorker(db_path)
    _background_tasks.append(asyncio.create_task(_supervise_worker(_prune_worker.run, "PruneWorker")))

    # 5b. Start BackupScheduleWorker (runs optional scheduled database backups)
    _backup_schedule_worker = BackupScheduleWorker(db_path)
    _background_tasks.append(asyncio.create_task(_supervise_worker(_backup_schedule_worker.run, "BackupScheduleWorker")))

    # 6. Start DailyDigestWorker (runs 24-hour analytical rollup digest)
    _daily_digest_worker = DailyDigestWorker(db_path)
    _background_tasks.append(asyncio.create_task(_supervise_worker(_daily_digest_worker.run, "DailyDigestWorker")))

    # 7. Start Syslog Server (optional / non-fatal in dev/test)
    try:
        syslog_port = get_syslog_port()
        tls_files = get_syslog_tls_files()
        if tls_files is None and (os.environ.get("SYSLOG_TLS_CERT_FILE") or os.environ.get("SYSLOG_TLS_KEY_FILE")):
            logger.error("Syslog over TLS needs both SYSLOG_TLS_CERT_FILE and SYSLOG_TLS_KEY_FILE; it stays off.")
        _syslog_server = SyslogServer(
            assembler=_assembler,
            db_path=db_path,
            port=syslog_port,
            max_tcp_connections=get_syslog_max_tcp_connections(),
            tcp_inactivity_timeout=get_syslog_tcp_inactivity_timeout(),
            max_tcp_connections_per_ip=get_syslog_max_tcp_connections_per_ip(),
            tls_port=get_syslog_tls_port() if tls_files else None,
            tls_files=SyslogTLSFiles(*tls_files) if tls_files else None,
        )
        # start() runs until stop() and raises on a bind failure, so the supervisor retries it.
        _background_tasks.append(asyncio.create_task(_supervise_worker(_syslog_server.start, "SyslogServer")))
        logger.info(f"SyslogServer listener starting on port {syslog_port}.")
    except Exception as e:
        logger.warning(f"SyslogServer could not be started: {e}")

    # 8. Start Docker Collector Pool (optional / non-fatal if Docker socket is not present)
    try:
        shared_cache = _syslog_server.alias_cache if _syslog_server else None
        _docker_pool = DockerCollectorPool(assembler=_assembler, db_path=db_path, alias_cache=shared_cache)
        await _docker_pool.start()
        _docker_tailer = _docker_pool.get_tailer(1)
        logger.info("DockerCollectorPool set up and workers started.")
    except Exception as e:
        logger.warning(f"DockerCollectorPool could not be started: {e}")

    # 9. Quiet-source alert rules, checked on a timer once logs can arrive (watching starts now)
    from app.services.silence_watcher import SilenceWatcher, set_silence_watcher
    _silence_watcher = SilenceWatcher(db_path)
    _silence_watcher.start_watching()
    set_silence_watcher(_silence_watcher)
    _silence_task = asyncio.create_task(_supervise_worker(_silence_watcher.run, "SilenceWatcher"))
    _background_tasks.append(_silence_task)

    # 10. Attach internal log handler so application warnings and errors appear in LogShed
    shared_cache = _syslog_server.alias_cache if _syslog_server else None
    if shared_cache is None and _docker_tailer and hasattr(_docker_tailer, "alias_cache"):
        shared_cache = _docker_tailer.alias_cache
    if shared_cache is None:
        from app.collectors.syslog import AliasCache
        shared_cache = AliasCache(db_path)

    # The effective level (INTERNAL_LOG_LEVEL, else Settings > Application, else WARNING)
    active_level = get_cached_setting("internal_log_level", "WARNING")
    _internal_log_handler = configure_internal_log_handler(active_level, alias_cache=shared_cache)
    if _internal_log_handler is not None and not _internal_log_handler.is_disabled:
        logger.info(f"InternalLogHandler attached at level {logging.getLevelName(_internal_log_handler.level)}.")
    else:
        logger.info("InternalLogHandler disabled by configuration.")
    # Again now the stored log is attached, so the warning reaches the Console too (and the
    # alert rules that watch LogShed's own log; docker logs shows it twice), then every 24 hours
    await asyncio.to_thread(data_filesystem.check_data_folder, Path(db_path).parent)
    reminder = data_filesystem.DataFolderReminder(Path(db_path).parent)
    _background_tasks.append(asyncio.create_task(_supervise_worker(reminder.run, "DataFolderReminder")))


async def _stop_services(db_path) -> None:
    """Stop what _start_services started (anything not started is skipped)."""
    global _queue_consumer, _fts_worker, _pattern_worker, _metrics_worker, _top_sources_worker, _prune_worker, _backup_schedule_worker, _daily_digest_worker, _syslog_server, _docker_tailer, _docker_pool, _assembler, _alert_evaluator, _background_tasks, _internal_log_handler, _silence_watcher, _silence_task
    # Shutdown sequence
    logger.info("Shutting down background workers...")
    await backups.stop_backup_job()
    try:
        from app.api.mcp import stop_mcp_session_manager
        await stop_mcp_session_manager()
    except Exception as e:
        logger.warning(f"Error stopping MCP session manager: {e}")
    if _internal_log_handler is not None:
        try:
            logging.getLogger("app").removeHandler(_internal_log_handler)
        except Exception:
            pass
        _internal_log_handler = None
    if _docker_pool:
        try:
            await _docker_pool.stop()
        except Exception as e:
            logger.warning(f"Error stopping DockerCollectorPool: {e}")
    if _docker_tailer:
        if _docker_pool is None or _docker_tailer not in getattr(_docker_pool, "_tailers", {}).values():
            try:
                await _docker_tailer.stop()
            except Exception as e:
                logger.warning(f"Error stopping DockerTailer: {e}")
    if _syslog_server:
        try:
            await _syslog_server.stop()
        except Exception as e:
            logger.warning(f"Error stopping SyslogServer: {e}")
    if _assembler:
        try:
            await _assembler.flush_all()
        except Exception as e:
            logger.warning(f"Error flushing multiline assembler: {e}")
    if _queue_consumer:
        try:
            await _queue_consumer.stop()
        except Exception as e:
            logger.error(f"Error stopping QueueConsumer: {e}")
    if _fts_worker:
        try:
            await _fts_worker.stop()
        except Exception as e:
            logger.error(f"Error stopping FTSIndexWorker: {e}")
    if _pattern_worker:
        try:
            await _pattern_worker.stop()
        except Exception as e:
            logger.error(f"Error stopping PatternWorker: {e}")
    if _prune_worker:
        try:
            await _prune_worker.stop()
        except Exception as e:
            logger.warning(f"Error stopping PruneWorker: {e}")
    if _metrics_worker:
        try:
            await _metrics_worker.stop()
        except Exception as e:
            logger.warning(f"Error stopping StorageMetricsWorker: {e}")
    if _top_sources_worker:
        await _top_sources_worker.stop()
        _top_sources_worker = None
    if _alert_evaluator:
        try:
            await _alert_evaluator.stop()
        except Exception as e:
            logger.warning(f"Error stopping AlertEvaluator: {e}")
    if _daily_digest_worker:
        try:
            await _daily_digest_worker.stop()
        except Exception as e:
            logger.warning(f"Error stopping DailyDigestWorker: {e}")
    if _backup_schedule_worker:
        try:
            await _backup_schedule_worker.stop()
        except Exception as e:
            logger.warning(f"Error stopping BackupScheduleWorker: {e}")
    if _silence_watcher:
        # Let a check that is sending its notices finish before the notifier shuts down
        try:
            await _silence_watcher.stop()
            if _silence_task:
                await asyncio.wait_for(asyncio.shield(_silence_task), timeout=10.0)
        except Exception as e:
            logger.warning(f"Error stopping SilenceWatcher: {e}")

    try:
        from app.services.notifier import shutdown_notifier_executor
        shutdown_notifier_executor(wait=True)
    except Exception as e:
        logger.warning(f"Error shutting down notification executor: {e}")

    try:
        from app.api.auth import shutdown_argon2_executor
        shutdown_argon2_executor(wait=True)
    except Exception as e:
        logger.warning(f"Error shutting down password hashing executor: {e}")

    try:
        from app.services.drop_filter import get_drop_filter
        get_drop_filter().flush_counts()
    except Exception as e:
        logger.warning(f"Error flushing drop filter counts during shutdown: {e}")

    try:
        from app.services.severity_rules import get_severity_filter
        get_severity_filter().flush_counts()
    except Exception as e:
        logger.warning(f"Error flushing severity rule counts during shutdown: {e}")

    try:
        from app.services.source_activity import get_source_activity
        await asyncio.wait_for(asyncio.to_thread(get_source_activity().flush), timeout=10.0)
    except Exception as e:
        logger.warning(f"Error saving when sources last sent a log during shutdown: {e}")

    # Persist maintenance drop counts recorded since the last 30s sweep (the consumer is stopped,
    # so no new drops arrive). Bounded so a locked database cannot hang shutdown.
    try:
        from app.services.maintenance_service import refresh_maintenance_cache
        await asyncio.wait_for(
            run_db_query(refresh_maintenance_cache, custom_db_path=Path(db_path)),
            timeout=10.0,
        )
    except Exception as e:
        logger.warning(f"Error flushing maintenance drop counts during shutdown: {e}")

    for task in _background_tasks:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    _background_tasks.clear()

    _docker_pool = None
    _docker_tailer = None
    _syslog_server = None
    _queue_consumer = None
    _fts_worker = None
    _pattern_worker = None
    _prune_worker = None
    _backup_schedule_worker = None
    _metrics_worker = None
    _alert_evaluator = None
    _daily_digest_worker = None
    if _silence_watcher:
        from app.services.silence_watcher import set_silence_watcher
        set_silence_watcher(None)
    _silence_watcher = None
    _silence_task = None
    _assembler = None
    _internal_log_handler = None
    logger.info("Shutdown complete.")


# --- Start-up through the upgrade path (core/lifecycle.py) ---

# Every upgrade task started (at start-up and by each retry); shutdown waits for all of them
_upgrade_tasks: list[asyncio.Task] = []
# Bounded so a slow notification channel cannot hold recovery mode's start (the send carries on).
RECOVERY_NOTIFY_TIMEOUT = 30.0


def recovery_state_sentence(marker: dict) -> str:
    """Where the database is after a failed upgrade, and the way back from there."""
    current, start = marker.get("current_schema"), marker.get("from_schema")
    if current == start:
        return f"The database is unchanged, so the version you ran before ({release_label(current)}) can still run on it."
    return (
        f"The database now matches {release_label(current)}: the steps up to it finished, and the next one was rolled "
        "back. The version you ran before cannot run on it; to go back, restore the backup made before the upgrade."
    )


async def _notify_recovery(marker: dict) -> None:
    """Tell every enabled notification channel that the upgrade stopped (once, when the marker is first written)."""
    from app.services.notifier import get_notifier

    stage = "the backup before it" if marker.get("stage") == "backup" else "the database upgrade"
    title = "LogShed upgrade stopped"
    body = (
        f"LogShed {marker.get('app_version')} could not upgrade the database of {release_label(marker.get('from_schema'))}: "
        f"{stage} failed. {recovery_state_sentence(marker)} LogShed is not "
        "receiving or storing logs until you act: open LogShed to see the error and retry."
    )
    try:
        await asyncio.wait_for(get_notifier().send_notification(title, body), timeout=RECOVERY_NOTIFY_TIMEOUT)
    except Exception as e:
        logger.warning(f"Could not send the upgrade failure notification: {e}")


async def _enter_recovery(db_path, run: MigrationRun, error: BaseException) -> None:
    stage = "backup" if isinstance(error, MigrationBackupError) else "migration"
    backup_name = run.backup_path.name if run.backup_path else None
    marker = lifecycle.new_marker(stage, run.from_version, run.target_version, run.current_version, error, backup_name)
    try:
        await asyncio.to_thread(lifecycle.write_marker, db_path, marker)
    except OSError as e:
        logger.error(f"Could not write the failed upgrade marker: {e}")
    detail = str(error).rstrip()
    if not detail.endswith("."):
        detail += "."
    logger.error(
        f"The database upgrade from {release_label(run.from_version)} (schema {run.from_version}) to LogShed "
        f"{APP_VERSION} (schema {run.target_version}) stopped "
        f"({'backup' if stage == 'backup' else 'migration'} failed): {detail} LogShed is in recovery mode and is not "
        "receiving logs; open the web interface to retry, or go back to the version you ran before."
    )
    lifecycle.set_recovery(marker)
    await _notify_recovery(marker)


async def _upgrade_then_start(db_path, backup: Optional[bool], reused_backup: Optional[str]) -> None:
    """The upgrade path's background task: back up and migrate, then start the services, or enter recovery."""
    run = MigrationRun()
    try:
        await asyncio.to_thread(
            run_migrations, db_path, backup=backup, progress=lifecycle.report_progress, run=run,
            cancel=lifecycle.cancel_event(),
        )
    except (MigrationCancelled, db_backup.BackupCancelled):
        logger.warning(
            "LogShed is stopping part way through the database upgrade. Every finished step is kept, and "
            "the upgrade carries on at the next start."
        )
        return
    except Exception as e:
        if reused_backup and run.backup_path is None:
            run.backup_path = db_backup.backups_dir(db_path) / reused_backup
        await _enter_recovery(db_path, run, e)
        return
    try:
        stop_for_legacy = await asyncio.to_thread(legacy_logs.pending, db_path)
    except Exception:
        logger.exception("Checking for logs from before 1.4.0 after the database upgrade failed, so LogShed stops")
        os.kill(os.getpid(), signal.SIGTERM)
        return
    if stop_for_legacy:
        await _enter_legacy_logs(db_path)
        return
    lifecycle.set_starting()
    try:
        await _start_services(db_path)
    except Exception:
        # At a normal start this error stops LogShed; do the same here rather than run without ingestion
        logger.exception("Starting LogShed after the database upgrade failed, so LogShed stops")
        os.kill(os.getpid(), signal.SIGTERM)
        return
    lifecycle.set_ready()
    logger.info("The database upgrade is complete and LogShed is running.")


def _begin_upgrade(db_path, from_schema: int, backup: Optional[bool] = None, reused_backup: Optional[str] = None) -> None:
    lifecycle.set_upgrading(from_schema, _latest_schema())
    _upgrade_tasks.append(asyncio.create_task(_upgrade_then_start(db_path, backup, reused_backup)))


def _retry_choice(db_path, marker: dict, skip_backup: bool) -> tuple[int, Optional[bool], Optional[str]]:
    """
    How a retry from recovery runs: (current schema, backup argument, backup reused). Retry reuses
    the backup the failed run made when it is still there and the database is still at the schema
    it holds; otherwise it backs up again (if backups before upgrades are on). Removes the marker.
    """
    from_schema = lifecycle.read_user_version(Path(db_path))
    backup: Optional[bool] = False if skip_backup else None
    reused = None
    name = marker.get("backup_filename")
    if not skip_backup and name and from_schema == marker.get("from_schema"):
        if db_backup.find_backup(db_backup.backups_dir(db_path), name) is not None:
            backup, reused = False, name
            logger.info(f"Retrying the database upgrade with the backup made before the failed run ({name}).")
    if skip_backup:
        logger.warning("Retrying the database upgrade without a backup, as asked from the recovery page.")
    lifecycle.clear_marker(db_path)
    return from_schema, backup, reused


async def _retry_from_recovery(db_path, skip_backup: bool, marker: dict) -> None:
    """Recovery's Retry and Migrate without a backup."""
    from_schema, backup, reused = await asyncio.to_thread(_retry_choice, db_path, marker, skip_backup)
    _begin_upgrade(db_path, from_schema, backup=backup, reused_backup=reused)


async def _notify_legacy_logs(count: int) -> None:
    """Tell every enabled notification channel that LogShed waits at the legacy logs screen (once per start)."""
    from app.services.notifier import get_notifier

    title = "LogShed is waiting for a decision"
    body = (
        f"LogShed {APP_VERSION} found {count:,} logs from before LogShed 1.4.0 in its database. It cannot read them "
        "where they are, so it waits until you keep or delete them. LogShed is not receiving logs until then: "
        "open LogShed to choose."
    )
    try:
        await asyncio.wait_for(get_notifier().send_notification(title, body), timeout=RECOVERY_NOTIFY_TIMEOUT)
    except Exception as e:
        logger.warning(f"Could not send the notification about logs from before 1.4.0: {e}")


async def _enter_legacy_logs(db_path) -> None:
    """Stop at the screen that keeps or deletes the logs from before 1.4.0, and say so."""
    figures = await asyncio.to_thread(legacy_logs.figures, db_path)
    count = figures.count if figures else 0
    logger.warning(
        f"The database still holds {count:,} logs from before LogShed 1.4.0, which LogShed {APP_VERSION} cannot "
        "read where they are. LogShed is not receiving logs until you keep or delete them: open the web interface to choose."
    )
    lifecycle.set_legacy_logs()
    await _notify_legacy_logs(count)


async def _legacy_then_start(db_path, action: str) -> None:
    """Keep (convert) or delete the legacy logs, then start the services; back to the screen on a failure."""
    try:
        if action == "keep":
            await asyncio.to_thread(
                legacy_logs.convert, db_path, lifecycle.report_legacy_progress, lifecycle.cancel_event()
            )
        else:
            await asyncio.to_thread(legacy_logs.delete, db_path, lifecycle.report_legacy_progress)
    except legacy_logs.LegacyStopped:
        logger.warning(
            "LogShed is stopping part way through converting the logs from before 1.4.0. The logs converted so "
            "far are kept, and Keep them carries on from there."
        )
        return
    except Exception as e:
        what = "Converting" if action == "keep" else "Deleting"
        logger.exception(f"{what} the logs from before 1.4.0 failed; LogShed waits at the start-up screen again")
        lifecycle.set_legacy_logs(str(e) or type(e).__name__)
        return
    lifecycle.report_legacy_progress("starting", 0, 0)
    try:
        await _start_services(db_path)
    except Exception:
        logger.exception("Starting LogShed after the logs from before 1.4.0 were dealt with failed, so LogShed stops")
        os.kill(os.getpid(), signal.SIGTERM)
        return
    lifecycle.set_ready()
    logger.info("LogShed is running.")


async def _legacy_choice(db_path, action: str) -> None:
    """The screen's Keep them and Delete them (lifecycle.request_legacy)."""
    _upgrade_tasks.append(asyncio.create_task(_legacy_then_start(db_path, action)))


def _latest_schema() -> int:
    from app.core import migrations

    return migrations.MIGRATIONS[-1][0] if migrations.MIGRATIONS else 0


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifespan manager.
    Sets up database schema, master encryption keys, and starts background workers. An existing
    database with an upgrade pending (or a failed one) takes the upgrade path (core/lifecycle.py).
    """
    db_path = get_db_path()
    # Held while LogShed runs, so the restore command cannot replace the database under it
    try:
        lock_fd = await asyncio.to_thread(instance_lock.acquire, db_path, False)
    except instance_lock.InstanceLockBusy:
        logger.error(
            f"A database restore is running on {db_path.parent}, so LogShed does not start. "
            "Start it again when the restore has finished."
        )
        raise
    try:
        # A warning at every start, recovery included, while the database sits on a network share
        # or FUSE file system, where SQLite can corrupt it
        await asyncio.to_thread(data_filesystem.check_data_folder, db_path.parent)
        logger.info(f"Setting up LogShed database at {db_path}...")
        # Load the settings cache in a thread before anything reads it, so no request (even in
        # recovery mode) reads it on the event loop; _start_services loads it again after migrations
        from app.core.config import refresh_settings_cache
        await refresh_settings_cache()

        try:
            plan, version, marker = await asyncio.to_thread(lifecycle.start_up_plan, db_path, _latest_schema())
        except sqlite3.Error:
            # run_migrations reports an unreadable database as it always has
            plan, version, marker = lifecycle.PLAN_FAST, 0, None

        if plan == lifecycle.PLAN_FAST:
            try:
                await asyncio.to_thread(run_migrations, db_path)
            except (DatabaseNewerThanAppError, MigrationBackupError) as e:
                # Nothing has been written; start-up fails and the container exits with this message
                logger.error(str(e))
                raise
            if not await asyncio.to_thread(legacy_logs.pending, db_path):
                await _start_services(db_path)
                try:
                    yield
                finally:
                    await _stop_services(db_path)
                return

        # The upgrade path, and a database with logs from before 1.4.0: the web server answers
        # (status page, recovery or legacy logs screen) while this runs. Sign-in and notification
        # channel URLs need the key before anything else.
        await asyncio.to_thread(get_or_create_master_key)
        lifecycle.set_retry_handler(lambda skip_backup, marker: _retry_from_recovery(db_path, skip_backup, marker))
        lifecycle.set_legacy_handler(lambda action: _legacy_choice(db_path, action))
        if plan == lifecycle.PLAN_FAST:
            await _enter_legacy_logs(db_path)
        elif plan == lifecycle.PLAN_RECOVERY:
            logger.error(
                f"The last database upgrade from {release_label(marker.get('from_schema'))} (schema {marker.get('from_schema')}) "
                f"to LogShed {APP_VERSION} (schema {marker.get('target_schema')}) failed "
                f"({marker.get('error')}). LogShed starts in recovery mode and is not receiving logs; open the web interface "
                "to retry, or go back to the version you ran before."
            )
            lifecycle.set_recovery(marker)
        else:
            logger.info(
                f"The database needs an upgrade from {release_label(version)} (schema {version}) to LogShed {APP_VERSION} "
                f"(schema {_latest_schema()}). LogShed answers with a status "
                "page until it is done; do not restart the container."
            )
            _begin_upgrade(db_path, version)
        try:
            yield
        finally:
            lifecycle.cancel_event().set()
            tasks = list(_upgrade_tasks)
            _upgrade_tasks.clear()
            # A task stops at the backup's next chunk or before the next step, so this wait is short
            for task in tasks:
                try:
                    await task
                except BaseException:
                    pass
            lifecycle.set_retry_handler(None)
            lifecycle.set_legacy_handler(None)
            lifecycle.reset()
            await _stop_services(db_path)
    finally:
        instance_lock.release(lock_fd)


# Content-Security-Policy for the SPA and every other response. The built SPA loads only
# same-origin scripts, styles and data; inline style attributes (React style props) and data:
# images are the only relaxations.
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
)

_CSRF_METHODS = frozenset(("POST", "PUT", "DELETE", "PATCH"))


class CSRFMiddleware:
    """
    Refuses mutating /api requests without the X-Requested-With header, unless they carry a
    Bearer token or go to MCP. A plain ASGI middleware: Starlette's @app.middleware("http")
    wraps every request and response in extra tasks and streams.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            path = scope["path"]
            if (
                path.startswith("/api/")
                and scope["method"].upper() in _CSRF_METHODS
                # Health checks and log stream (GET) are exempted
                and not path.startswith("/api/health")
                and path != "/api/logs/stream"
            ):
                headers = Headers(scope=scope)
                # MCP routes authenticate by API token only (never the session cookie), so there is no
                # ambient credential for CSRF to abuse; clients may send a raw token or ?token= without Bearer.
                is_mcp_path = path == "/api/v1/mcp" or path.startswith("/api/v1/mcp/")
                if not (headers.get("authorization", "").lower().startswith("bearer ") or is_mcp_path):
                    if not headers.get("x-requested-with"):
                        response = JSONResponse(
                            status_code=403,
                            content={"detail": "Forbidden: missing required X-Requested-With header."},
                        )
                        await response(scope, receive, send)
                        return
        await self.app(scope, receive, send)


# Largest request body. JSON routes read the whole body into memory before they check anything,
# the sign-in included, so without a limit one request could fill the memory. The largest normal
# request, deleting 20,000 ticked logs, stays well below it.
MAX_BODY_BYTES = 1024 * 1024
# Imported files grow with the number of rules, hosts and channels
IMPORT_MAX_BODY_BYTES = 10 * 1024 * 1024
_IMPORT_PATHS = frozenset((
    "/api/config/import",
    "/api/config/import/preview",
    "/api/alerts/import",
    "/api/alerts/rules/import",
    "/api/drop-rules/import",
    "/api/severity-rules/import",
))


def _body_limit(path: str) -> Optional[int]:
    """Largest body for a path; None for log ingest and MCP, which check the token, then their own limit."""
    if path == "/api/v1/ingest" or path.startswith(("/mcp", "/api/v1/mcp")):
        return None
    return IMPORT_MAX_BODY_BYTES if path in _IMPORT_PATHS else MAX_BODY_BYTES


class BodyLimitMiddleware:
    """
    Refuses (413) a request body over the limit: by its Content-Length, or while it is read. An
    import needs the session first (401), as its route does: the route would check it only after
    reading and parsing the body, and parsing 10 MiB of JSON can take 250 MB and hold the event loop.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = _body_limit(scope["path"]) if scope["type"] == "http" else None
        if limit is None:
            await self.app(scope, receive, send)
            return
        if limit > MAX_BODY_BYTES:
            try:
                await get_current_user(Request(scope))
            except HTTPException as exc:
                await JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})(scope, receive, send)
                return
        detail = f"The request is larger than the limit of {limit // (1024 * 1024)} MiB."
        declared = Headers(scope=scope).get("content-length", "")
        # The server has checked the header; a body longer than it says is still counted below
        if declared.isdecimal() and (len(declared) > 20 or int(declared) > limit):
            await JSONResponse(status_code=413, content={"detail": detail})(scope, receive, send)
            return
        size = 0

        async def receive_limited() -> Message:
            nonlocal size
            message = await receive()
            if message["type"] == "http.request":
                size += len(message.get("body", b""))
                if size > limit:
                    # FastAPI passes an HTTPException raised while it reads the body on as the answer
                    raise HTTPException(status_code=413, detail=detail)
            return message

        await self.app(scope, receive_limited, send)


_RECOVERY_ROUTES = frozenset((
    ("GET", "/api/auth/status"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/system/recovery"),
    ("POST", "/api/system/recovery/retry"),
    ("POST", "/api/system/recovery/skip-backup"),
))
_LEGACY_LOGS_ROUTES = frozenset((
    ("GET", "/api/auth/status"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/system/legacy-logs"),
    ("POST", "/api/system/legacy-logs/convert"),
    ("POST", "/api/system/legacy-logs/delete"),
))
_RECOVERY_DOWNLOAD_RE = re.compile(r"^/api/system/backups/[^/]+/download$")


def _is_api_path(path: str) -> bool:
    return path == "/api" or path.startswith("/api/") or path == "/mcp" or path.startswith("/mcp/")


def _upgrade_progress_text(snap: dict) -> str:
    stage, done, total = snap.get("stage"), snap.get("done", 0), snap.get("total", 0)
    if stage == "backup":
        if total:
            return (
                f"Backing up the database: {db_backup.format_bytes(done)} of {db_backup.format_bytes(total)} "
                f"({done * 100 // total}%)"
            )
        return "Backing up the database"
    if stage == "migrate":
        text = f"Upgrading the database from {release_label(snap.get('from_schema'))} to LogShed {APP_VERSION}"
        return text + (f" (step {min(done + 1, total)} of {total})" if total else "")
    return "Starting LogShed"


# The SPA's theme script (frontend/public/theme-boot.js), which the status page loads too: it sets
# the light or dark theme this browser saved. LifecycleMiddleware serves it while upgrading.
_THEME_BOOT_PATH = "/theme-boot.js"


def upgrade_status_page(snap: dict) -> str:
    """
    The page browsers get while upgrading; it reloads itself. Its one script is the SPA's theme-boot.js
    (the CSP allows scripts from LogShed itself, not inline ones), so it shows the browser's saved theme.
    """
    progress = html.escape(_upgrade_progress_text(snap))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="3">
<title>LogShed is upgrading</title>
<script src="{_THEME_BOOT_PATH}"></script>
<style>
:root {{ color-scheme: dark; }}
body {{ margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
  background: #070a10; color: #e2e8f0; font: 14px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }}
main {{ max-width: 34rem; margin: 1rem; padding: 1.5rem; background: #0b0f19; border: 1px solid #1e293b; border-radius: 0.75rem; }}
h1 {{ margin: 0 0 0.75rem; font-size: 1.1rem; color: #f1f5f9; }}
p {{ margin: 0.5rem 0; }}
.progress {{ font-family: ui-monospace, monospace; color: #38bdf8; }}
.muted {{ color: #94a3b8; font-size: 0.85rem; }}
:root[data-theme="light"] {{ color-scheme: light; }}
[data-theme="light"] body {{ background: #f1f5f9; color: #1e293b; }}
[data-theme="light"] main {{ background: #ffffff; border-color: #cbd5e1; }}
[data-theme="light"] h1 {{ color: #0f172a; }}
[data-theme="light"] .progress {{ color: #0369a1; }}
[data-theme="light"] .muted {{ color: #475569; }}
</style>
</head>
<body>
<main>
<h1>LogShed is upgrading its database</h1>
<p class="progress">{progress}</p>
<p><strong>Do not restart or stop the container.</strong> LogShed starts by itself when the upgrade is done, and this page then opens it.</p>
<p class="muted">Logs sent in the meantime are not received. This page refreshes every few seconds.</p>
</main>
</body>
</html>
"""


class LifecycleMiddleware:
    """
    While the database is being upgraded, browsers get the status page (and the theme script it
    loads) and every API request except /api/health gets 503 with Retry-After. In recovery, the web UI and the routes its
    recovery screen needs (sign-in, the recovery actions, the backup download) work; the rest gets 503.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or lifecycle.is_ready():
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        method = scope["method"].upper()
        if path == "/api/health":
            await self.app(scope, receive, send)
            return
        state = lifecycle.status()
        headers = {"Retry-After": "5", "Cache-Control": "no-store"}
        if state == lifecycle.LEGACY_LOGS:
            if (not _is_api_path(path) and method in ("GET", "HEAD")) or (method, path) in _LEGACY_LOGS_ROUTES:
                await self.app(scope, receive, send)
                return
            response = JSONResponse(
                status_code=503,
                content={
                    "detail": "LogShed is waiting for a decision about the logs from before 1.4.0: open the web interface "
                    "to keep or delete them."
                },
                headers=headers,
            )
        elif state == lifecycle.RECOVERY:
            api = _is_api_path(path)
            allowed = (not api and method in ("GET", "HEAD")) or (method, path) in _RECOVERY_ROUTES or (
                method == "GET" and _RECOVERY_DOWNLOAD_RE.match(path)
            )
            if allowed:
                await self.app(scope, receive, send)
                return
            response = JSONResponse(
                status_code=503,
                content={"detail": "LogShed is in recovery mode after a failed upgrade: open the web interface to retry it."},
                headers=headers,
            )
        elif method in ("GET", "HEAD") and path == _THEME_BOOT_PATH:
            await self.app(scope, receive, send)
            return
        elif method in ("GET", "HEAD") and not _is_api_path(path):
            response = HTMLResponse(upgrade_status_page(lifecycle.snapshot()), status_code=503, headers=headers)
        else:
            response = JSONResponse(
                status_code=503,
                content={"detail": "LogShed is upgrading its database. Try again in a few seconds."},
                headers=headers,
            )
        await response(scope, receive, send)


class SecurityHeadersMiddleware:
    """Adds the security headers to every HTTP response, and no-store to API responses."""

    def __init__(self, app: ASGIApp, docs_paths: set[str], docs_policy: str) -> None:
        self.app = app
        self.docs_paths = docs_paths
        self.docs_policy = docs_policy

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope["path"]
        policy = self.docs_policy if path in self.docs_paths else _CONTENT_SECURITY_POLICY
        # API responses can hold secrets (new API tokens, settings) and must not be cached
        no_store = path == "/api" or path.startswith("/api/")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Frame-Options"] = "DENY"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
                headers["Content-Security-Policy"] = policy
                if no_store:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


# API docs (Swagger UI at /docs and /openapi.json) need the web login; /openapi.json also accepts
# any valid API token. The page loads Swagger UI from /docs-assets/ (copied there by the frontend
# build) and LogShed's own favicon, so nothing comes from a CDN or Google Fonts. /redoc (ReDoc,
# until 1.5.0) redirects to /docs.
_DOCS_ASSETS_URL = "/docs-assets"
_DOCS_FAVICON_URL = "/favicon.svg"
_DOCS_URL = "/docs"
_REDOC_URL = "/redoc"
_OPENAPI_URL = "/openapi.json"
# Inline <script> elements (no src attribute) in the generated docs HTML
_INLINE_SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE)


def _inline_script_hashes(page: str) -> list[str]:
    """CSP source expressions ('sha256-...') for every inline script in page."""
    return [
        "'sha256-" + base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii") + "'"
        for script in _INLINE_SCRIPT_RE.findall(page)
    ]


def _docs_content_security_policy(script_hashes: list[str]) -> str:
    """The strict app policy, plus the docs start-up script by hash."""
    script_src = " ".join(["'self'", *script_hashes])
    return (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        f"script-src {script_src}; connect-src 'self'; "
        "object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
    )


def _register_api_docs(app: FastAPI) -> tuple[set[str], str]:
    """Add the login-protected docs routes; return their paths and their Content-Security-Policy."""
    # Built once, so the hash in the policy always matches the page that is served
    swagger_html = get_swagger_ui_html(
        openapi_url=_OPENAPI_URL,
        title=f"{app.title} - Swagger UI",
        swagger_js_url=f"{_DOCS_ASSETS_URL}/swagger-ui-bundle.js",
        swagger_css_url=f"{_DOCS_ASSETS_URL}/swagger-ui.css",
        swagger_favicon_url=_DOCS_FAVICON_URL,
        oauth2_redirect_url=None,
        # The online validator badge would send the spec URL to validator.swagger.io
        swagger_ui_parameters={"validatorUrl": None},
    ).body.decode("utf-8")
    policy = _docs_content_security_policy(_inline_script_hashes(swagger_html))

    @app.get(_DOCS_URL, include_in_schema=False)
    async def swagger_ui_page(user: Optional[dict] = Depends(get_optional_user)):
        if not user:
            return RedirectResponse("/", status_code=302)
        return HTMLResponse(swagger_html)

    @app.get(_REDOC_URL, include_in_schema=False)
    async def redoc_page():
        # The ReDoc page was removed in 1.5.0; /docs covers the same API (and asks for the login)
        return RedirectResponse(_DOCS_URL, status_code=302)

    @app.get(_OPENAPI_URL, include_in_schema=False)
    async def openapi_document(_auth: dict = Depends(require_auth_or_token([]))):
        # Session cookie, or any valid API token (any scope) in Authorization: Bearer
        return JSONResponse(app.openapi(), headers={"Cache-Control": "no-store"})

    return {_DOCS_URL, _REDOC_URL, _OPENAPI_URL}, policy


# The frontend build's output (frontend/vite.config.ts); absent in a checkout without a build
STATIC_DIR = Path(__file__).resolve().parent / "static"


def _api_docs_enabled() -> bool:
    """ENABLE_API_DOCS (default true) serves /docs and /openapi.json (and the /redoc redirect)."""
    return env_bool("ENABLE_API_DOCS", True)


def create_app() -> FastAPI:
    """Factory creating and configuring the FastAPI application instance."""
    docs_enabled = _api_docs_enabled()
    app = FastAPI(
        title="LogShed",
        description="Unified syslog and Docker container log aggregator with on-demand AI analysis.",
        version=APP_VERSION,
        lifespan=lifespan,
        # FastAPI's own docs routes are public; _register_api_docs adds login-protected ones
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    docs_paths: set[str] = set()
    docs_policy = _CONTENT_SECURITY_POLICY
    if docs_enabled:
        docs_paths, docs_policy = _register_api_docs(app)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        # Format clean, human-readable error messages without dumping massive raw input payloads
        messages = []
        for err in exc.errors():
            msg = err.get("msg", "Validation error")
            loc = " -> ".join(str(part) for part in err.get("loc", []) if part != "body")
            messages.append(f"{loc}: {msg}" if loc else msg)
        clean_detail = "; ".join(messages) if messages else "Request validation failed."
        return JSONResponse(
            status_code=422,
            content={"detail": clean_detail},
        )

    # Full-text searches wake the FTS indexer from the shared query path
    # (app.services.log_query.execute_with_fts_fallback), which MCP calls also pass through.

    # The body limit is innermost: requests refused by the others are never read
    app.add_middleware(BodyLimitMiddleware)
    # CSRF protection for mutating endpoints (inside CORS and the security headers, outside the lifecycle check):
    # it still applies to the routes recovery mode lets through
    app.add_middleware(LifecycleMiddleware)
    app.add_middleware(CSRFMiddleware)

    # CORS Middleware allowing credentials for Vite frontend development
    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_cors_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["Content-Type", "X-Requested-With", "Authorization"],
    )

    # Security headers. Registered last so it is the outermost middleware and also covers
    # responses produced by the CSRF and CORS middleware (such as CSRF 403s).
    app.add_middleware(SecurityHeadersMiddleware, docs_paths=docs_paths, docs_policy=docs_policy)

    # Mount API routers
    api_router = APIRouter(prefix="/api")
    api_router.include_router(auth.router)
    api_router.include_router(logs.router)
    api_router.include_router(patterns.router)
    api_router.include_router(settings.router)
    api_router.include_router(aliases.router)
    api_router.include_router(drop_rules.router)
    api_router.include_router(severity_rules.router)
    api_router.include_router(saved_views.router)
    api_router.include_router(notifications.router)
    api_router.include_router(alerts.router)
    api_router.include_router(system.router)
    api_router.include_router(backups.router)
    api_router.include_router(recovery.router)
    api_router.include_router(recovery.legacy_router)
    api_router.include_router(ai.router)
    api_router.include_router(tokens.router)
    api_router.include_router(docker_hosts.router)
    api_router.include_router(config_transfer.router)

    app.include_router(api_router)

    # External API v1 endpoints (mounted before alias router so dedicated v1 routes take priority)
    app.include_router(external_v1.router, prefix="/api")

    # API v1 router: only the MCP transport lives here (external_v1 is mounted above).
    # Cookie-authenticated internal routers are intentionally NOT aliased under /api/v1.
    api_v1_router = APIRouter(prefix="/api/v1")
    api_v1_router.include_router(mcp.router)

    app.include_router(api_v1_router)

    # Direct Model Context Protocol root mount (Streamable HTTP /mcp per MCP specification)
    app.include_router(mcp.router)

    # The built SPA, with precompressed copies and caching headers (app.core.static_files)
    if STATIC_DIR.exists():
        mount_frontend(app, STATIC_DIR)

    return app


app = create_app()
