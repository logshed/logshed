"""
The system metrics of REST v1 (``GET /api/v1/system/metrics``, read by the Home Assistant integration)
and MCP (``get_system_metrics``): log rates, error counts and top offenders, alert and maintenance
state, storage figures, when each configured source last sent a log, the sources quiet-source alert
rules report quiet, and the newest backup.
"""

import asyncio
import datetime
import logging
import sqlite3
import threading
import time
from typing import Any, Optional

from app.api.deps import run_db_query
from app.collectors.docker_collector import effective_source_ip
from app.core.backup import backups_dir, list_backups
from app.core.config import get_db_path
from app.core.day_files import KIND_DOCKER
from app.core.redactor import redact
from app.core.pipeline import (
    get_dropped_by_filter_count,
    get_dropped_count,
    get_ingest_rate,
    get_queue,
)
from app.models import (
    LastBackup,
    NewErrorPatterns,
    NewPatternBrief,
    QuietSource,
    SeverityCounts24h,
    SourceLastSeen,
    SystemAlertState,
    SystemMaintenanceMetrics,
    SyslogTLSStatus,
    SystemMetricsResponse,
    TopErrorBreakdown,
    TopErrorEntity,
)
from app.services import log_store
from app.services.docker_endpoints import load_docker_endpoints
from app.services.pattern_novelty import new_error_patterns
from app.services.source_activity import certificate_key, get_source_activity, us_to_iso
from app.services.maintenance_service import get_maintenance_status
from app.services.storage_metrics import get_cached_storage_metrics
from app.version import APP_VERSION

logger = logging.getLogger(__name__)

# Telemetry error stats in-memory cache (12-second TTL)
_cached_error_stats: Optional[dict[str, Any]] = None
_cached_error_stats_time: float = 0.0
_error_cache_lock = threading.Lock()
_METRICS_CACHE_TTL: float = 12.0

_error_refresh_task: Optional["asyncio.Future[dict[str, Any]]"] = None

# Alert state counts only alert rule firings: maintenance windows, daily digests and on-demand
# analyses also live in alert_history but are not alerts (digest and on-demand rows have no rule_id)
# A quiet-source rule's recovery row ("logs are arriving again") is not a firing either
_ALERT_FIRING_FILTER = (
    "maintenance_session_id IS NULL "
    "AND NOT (rule_id IS NULL AND rule_name IN ('Daily Digest', 'On-Demand Analysis')) "
    "AND (event IS NULL OR event != 'recovery')"
)


def _fetch_error_aggregates(conn) -> dict[str, Any]:
    """Compute the rolling error counts and top offenders in as few passes as possible."""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    since_24h = (now_utc - datetime.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
    since_1h = (now_utc - datetime.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    figures = log_store.error_figures(conn, since_1h, since_24h)
    counts = figures.severity_counts
    top_apps = [TopErrorEntity(name=r["app_name"], count=r["cnt"]) for r in figures.top_apps]
    top_hosts = [TopErrorEntity(name=r["host_val"] or "unknown", count=r["cnt"]) for r in figures.top_hosts]

    return {
        "count_24h": counts["count_24h"],
        "count_1h": counts["count_1h"],
        "severity_counts_24h": SeverityCounts24h(
            emergency=counts["count_emergency"],
            alert=counts["count_alert"],
            critical=counts["count_critical"],
            error=counts["count_error"],
            warning=counts["count_warning"],
        ),
        "top_apps": top_apps,
        "top_hosts": top_hosts,
    }


async def _refresh_error_stats() -> dict[str, Any]:
    global _cached_error_stats, _cached_error_stats_time
    fetched = await run_db_query(_fetch_error_aggregates)
    with _error_cache_lock:
        _cached_error_stats = fetched
        _cached_error_stats_time = time.monotonic()
    return fetched


async def _get_error_stats() -> dict[str, Any]:
    """
    Return cached error aggregates, refreshing when stale. Concurrent callers that find the
    cache stale share a single in-flight refresh instead of each running the aggregate queries.
    """
    global _error_refresh_task
    with _error_cache_lock:
        cached = _cached_error_stats
        fresh = cached is not None and (time.monotonic() - _cached_error_stats_time) <= _METRICS_CACHE_TTL
    if fresh:
        return cached  # type: ignore[return-value]

    # Event-loop code runs atomically between awaits, so the in-flight handle needs no extra lock
    task = _error_refresh_task
    if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
        task = asyncio.ensure_future(_refresh_error_stats())
        _error_refresh_task = task
    return await asyncio.shield(task)


async def get_system_metrics(include_log_text: bool) -> SystemMetricsResponse:
    """
    Retrieve comprehensive system metrics, throughput, error breakdown, and alert state.
    include_log_text is whether the caller may read logs (logs:read): without it the new error
    patterns, whose templates are log text, come as a count alone.
    Serves rolling error stats from an in-memory cache to maintain high polling performance.
    """
    from app.collectors.syslog import get_udp_receive_errors
    from app.core.loop_lag import get_loop_lag

    db_path = get_db_path()

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    since_15m = (now_utc - datetime.timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S")

    error_stats = await _get_error_stats()

    # Query system settings, alert state, and maintenance status
    def _fetch_system_info(conn):
        cur = conn.cursor()

        # Instance identity
        cur.execute("SELECT key, value FROM system_settings WHERE key IN ('instance_id', 'server_name')")
        settings_map = {r["key"]: r["value"] for r in cur.fetchall()}
        instance_id = settings_map.get("instance_id") or "00000000-0000-0000-0000-000000000000"
        server_name = settings_map.get("server_name") or "LogShed"

        # Alert state sliding 15-minute window
        cur.execute(
            f"SELECT COUNT(*) FROM alert_history WHERE triggered_at >= ? AND {_ALERT_FIRING_FILTER}",
            (since_15m,),
        )
        recent_count = cur.fetchone()[0]
        recent_active = recent_count > 0

        cur.execute(
            f"SELECT triggered_at, rule_name FROM alert_history WHERE {_ALERT_FIRING_FILTER} "
            "ORDER BY triggered_at DESC, id DESC LIMIT 1"
        )
        last_row = cur.fetchone()
        last_trig = last_row["triggered_at"] if last_row else None
        last_rule = last_row["rule_name"] if last_row else None

        # Maintenance status
        maint_status = get_maintenance_status(conn)

        aliases = _configured_aliases(cur)
        docker_hosts = [
            (effective_source_ip(r["url"], r["source_alias"], r["id"]), r["name"])
            for r in load_docker_endpoints(conn, enabled_only=True)
        ]

        return (
            instance_id, server_name, recent_active, recent_count, last_trig, last_rule, maint_status,
            aliases, docker_hosts, _new_error_patterns(conn, include_log_text),
        )

    (
        instance_id,
        server_name,
        alert_active,
        alert_count,
        alert_last_trig,
        alert_last_rule,
        maint_status,
        aliases,
        docker_hosts,
        new_patterns,
    ) = await run_db_query(_fetch_system_info)
    sources = _sources_last_seen(aliases, docker_hosts)
    last_backup = await asyncio.to_thread(_newest_backup, db_path)

    # Storage metrics
    storage_info = await asyncio.to_thread(get_cached_storage_metrics, db_path)
    db_size_bytes = storage_info["db_size_bytes"]
    db_size_mb = round(db_size_bytes / (1024 * 1024), 2)
    total_logs = storage_info["total_logs_count"]
    disk_free = storage_info["disk_free_bytes"]
    disk_total = storage_info["disk_total_bytes"]
    disk_used_percent = (
        round(((disk_total - disk_free) / disk_total) * 100, 1) if disk_total > 0 else 0.0
    )

    return SystemMetricsResponse(
        status="ok",
        version=APP_VERSION,
        instance_id=instance_id,
        server_name=server_name,
        ingest_rate=get_ingest_rate(),
        error_count_24h=error_stats["count_24h"],
        error_count_1h=error_stats["count_1h"],
        severity_counts_24h=error_stats["severity_counts_24h"],
        top_error_breakdown=TopErrorBreakdown(
            top_apps=error_stats["top_apps"],
            top_hosts=error_stats["top_hosts"],
        ),
        alert_state=SystemAlertState(
            active=alert_active,
            recent_firing_count=alert_count,
            last_triggered_at=alert_last_trig,
            last_rule_name=alert_last_rule,
        ),
        queue_depth=get_queue().qsize(),
        dropped_logs=get_dropped_count(),
        dropped_by_filter=get_dropped_by_filter_count(),
        db_size_bytes=db_size_bytes,
        db_size_mb=db_size_mb,
        total_logs_count=total_logs,
        disk_free_bytes=disk_free,
        disk_total_bytes=disk_total,
        disk_used_percent=disk_used_percent,
        maintenance=SystemMaintenanceMetrics(
            active=maint_status.active,
            until=maint_status.until,
            remaining_seconds=maint_status.remaining_seconds,
            active_sessions_count=maint_status.active_sessions_count,
            log_handling=maint_status.log_handling,
        ),
        udp_receive_errors=get_udp_receive_errors(),
        **get_loop_lag(),
        sources=sources,
        last_backup=last_backup,
        quiet_sources=quiet_sources_now(),
        new_error_patterns=new_patterns,
        syslog_tls=syslog_tls_status(),
    )


def _new_error_patterns(conn, include_log_text: bool) -> Optional[NewErrorPatterns]:
    """
    The new error patterns, templates redacted (they reach Home Assistant and MCP clients), or only
    their count for a caller that may not read logs.
    """
    try:
        count, rows = new_error_patterns(conn)
    except sqlite3.OperationalError as exc:
        # No pattern tables (a database restored from before them, until it is migrated)
        logger.debug(f"New error patterns unavailable: {exc}")
        return None
    return NewErrorPatterns(
        count=count,
        patterns=[
            NewPatternBrief(app_name=app, template=str(redact(template)), first_seen=first_seen, min_severity=sev)
            for app, template, first_seen, sev in (rows if include_log_text else ())
        ],
    )


def _configured_aliases(cur) -> list[tuple[Optional[str], Optional[str], str]]:
    """
    The host aliases' addresses and certificate names, oldest first, as (address, None, alias) and
    (None, certificate name, alias). "docker" is the alias of the first Docker host's containers,
    not an address, so it is left out.
    """
    try:
        rows = cur.execute(
            """
            SELECT a.ip AS ip, NULL AS cert, h.alias AS alias, a.created_at AS created_at
            FROM syslog_host_addresses a JOIN syslog_hosts h ON h.id = a.host_id WHERE a.ip != 'docker'
            UNION ALL
            SELECT NULL, c.name, h.alias, c.created_at
            FROM syslog_host_certificates c JOIN syslog_hosts h ON h.id = c.host_id
            ORDER BY created_at, ip, cert
            """
        ).fetchall()
    except sqlite3.OperationalError:  # before schema 6
        rows = cur.execute(
            "SELECT ip, NULL AS cert, alias FROM host_aliases WHERE ip != 'docker' ORDER BY created_at, ip"
        ).fetchall()
    return [(r["ip"], r["cert"], r["alias"]) for r in rows]


def _sources_last_seen(
    aliases: list[tuple[Optional[str], Optional[str], str]], docker_hosts: list[tuple[str, str]]
) -> list[SourceLastSeen]:
    """
    Each host alias and enabled Docker host with when it last sent a log, as Settings -> Sources
    shows them: an alias by the newest log of any kind but Docker from any of its addresses or
    certificate names (container logs from an address belong to the Docker host), given with its
    first address (aliases come oldest first; "" for a host named by certificate names only), a
    Docker host by its containers' newest log.
    """
    activity = get_source_activity()
    seen = activity.by_address(exclude_kinds={KIND_DOCKER})
    # One entry per host: a dual-stack host whose IPv4 address is idle is not silent
    hosts: dict[str, tuple[str, str, Optional[int]]] = {}
    for ip, cert, alias in aliases:
        key = alias.strip().lower()
        at = seen.get(ip) if ip is not None else seen.get(certificate_key(cert or ""))
        name, first, newest = hosts.get(key, (alias, "", None))
        if not first and ip is not None:
            first = ip
        hosts[key] = (name, first, newest if at is None or (newest is not None and newest >= at) else at)
    sources = [
        SourceLastSeen(name=name, kind="alias", address=ip, last_seen=us_to_iso(at))
        for name, ip, at in hosts.values()
    ]
    sources += [
        SourceLastSeen(
            name=name, kind="docker", address=address,
            last_seen=us_to_iso(activity.last_seen(address, KIND_DOCKER)),
        )
        for address, name in docker_hosts
    ]
    return sources


def _iso_or_none(value: Optional[datetime.datetime]) -> Optional[str]:
    return value.isoformat() if value is not None else None


def syslog_tls_status() -> Optional[SyslogTLSStatus]:
    """
    The syslog over TLS listener's state; None when its certificate variables are not set, or in a
    process that runs no syslog server (MCP over stdio).
    """
    from app.main import get_syslog_server

    server = get_syslog_server()
    snap = server.tls_snapshot() if server is not None else None
    if snap is None:
        return None
    return SyslogTLSStatus(
        port=snap["port"],
        not_after=_iso_or_none(snap["not_after"]),
        warn_from=_iso_or_none(snap["warn_from"]),
        error=snap["error"],
        error_stage=snap["error_stage"],
        error_at=_iso_or_none(snap["error_at"]),
    )


def quiet_sources_now() -> Optional[list[QuietSource]]:
    """
    The sources the enabled quiet-source rules have reported quiet and that are still quiet, one
    entry per source with every rule that reported it; None when no such rule is enabled, or in a
    process that does not run the watcher (MCP over stdio), which cannot know.
    """
    from app.services.alert_evaluator import get_alert_evaluator
    from app.services.silence_watcher import get_silence_watcher

    if not get_alert_evaluator().silence_rules():
        return None
    watcher = get_silence_watcher()
    if watcher is None:
        return None
    merged: dict[str, QuietSource] = {}
    for source, last, rule_name in watcher.quiet_sources():
        key = f"{source.kind}:{source.label.lower()}"
        item = merged.get(key)
        if item is None:
            item = merged[key] = QuietSource(
                name=source.name, kind=source.kind, app=source.app, last_seen=us_to_iso(last),
            )
        if rule_name not in item.rules:
            item.rules.append(rule_name)
    return sorted(merged.values(), key=lambda q: (q.name.lower(), q.app or ""))


def _newest_backup(db_path) -> Optional[LastBackup]:
    """When the newest backup archive was made and its size, or None when there is none or the folder cannot be read."""
    try:
        backups = list_backups(backups_dir(db_path))
    except OSError as exc:
        logger.warning(f"Could not list the backups folder for the metrics: {exc}")
        return None
    if not backups:
        return None
    newest = backups[0]
    return LastBackup(created_at=newest.created_at.isoformat(), size_bytes=newest.size_bytes)
