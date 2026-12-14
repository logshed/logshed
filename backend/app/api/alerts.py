"""
Alert rules, security presets, and incident firing history API endpoints.

Provides full CRUD operations for alert rules, 1-click security canary presets,
dry-run pattern testing, and historical alert log auditing.
"""

import asyncio
import datetime
import logging
import sqlite3
from typing import Any, Optional
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status

from app.api.deps import get_current_user, run_db_query
from app.api.rule_transfer import (
    INVALID_IMPORT_PAYLOAD,
    check_import_size,
    export_response,
    import_items,
    next_display_order,
    reorder_rules,
    too_long,
)
from app.models import (
    AlertHistoryItem,
    AlertHistoryListResponse,
    AlertHistoryRetryRequest,
    AlertHistoryRetryResponse,
    AlertPresetInstallRequest,
    AlertPresetResponse,
    AlertRuleCreate,
    AlertRuleExportBundle,
    AlertRuleExportItem,
    AlertRuleExportSingle,
    AlertRuleImportResponse,
    AlertRuleResponse,
    AlertRuleUpdate,
    AlertPreviewRequest,
    AlertTestRequest,
    AlertTestResponse,
    MAX_ALERT_WINDOW_SECONDS,
    MaintenanceSchedulesUpdateRequest,
    MaintenanceSessionExtendRequest,
    MaintenanceWindowRequest,
    MaintenanceWindowResponse,
    MessageResponse,
    RulePreviewResponse,
    RuleReorderRequest,
    SilencePreviewRequest,
    SilencePreviewResponse,
    SilencePreviewSource,
    alert_window_error,
    silence_app_error,
)
from app.services import alert_history
from app.services.alert_evaluator import CompiledAlertRule, get_alert_evaluator
from app.services.alert_presets import extract_ip_from_message, get_alert_presets, get_alert_preset_by_id
from app.services.maintenance_service import MaintenanceSessionLimitError
from app.services.pattern_novelty import ERROR_SEVERITY_MAX
from app.services.rule_preview import (
    PREVIEW_BUSY_DETAIL,
    PreviewBusy,
    TimeoutCounter,
    is_alert_exempt,
    preview_response,
    run_preview,
)
from app.core.regex_validator import alert_pattern_looks_like_regex, check_regex_safety, validate_regex_pattern
from app.core.utils import normalize_pattern_list, parse_iso_to_epoch, parse_iso_to_utc_datetime
from app.services.system_settings import put_setting

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/alerts", tags=["Alerts"])


# The columns _row_to_alert_rule_response reads, in its order
_ALERT_RULE_COLUMNS = """
    id, name, rule_type, channel_id, filter_app, filter_severity,
    match_pattern, threshold_count, window_seconds, cooldown_seconds,
    ai_enrichment, is_enabled, trigger_count, last_triggered_at,
    suppress_until, display_order, created_at, filter_host, is_regex, notify_recovery, group_by, notify
"""

_VALID_GROUP_BY = frozenset({"host", "app", "host_app"})


def _normalize_group_by(rule_type: str, group_by: Optional[str]) -> Optional[str]:
    """Only threshold rules support per-host/app counting."""
    if rule_type != "threshold":
        return None
    return group_by if group_by in _VALID_GROUP_BY else None


async def _fetch_alert_rule_row(rule_id: int) -> Any:
    """The row of one alert rule with _ALERT_RULE_COLUMNS, or 404."""
    def _fetch(conn):
        return conn.execute(f"SELECT {_ALERT_RULE_COLUMNS} FROM alert_rules WHERE id = ?", (rule_id,)).fetchone()

    row = await run_db_query(_fetch)
    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert rule {rule_id} not found.",
        )
    return row


def _row_to_alert_rule_response(r: Any) -> AlertRuleResponse:
    """Map a raw database row tuple from alert_rules (_ALERT_RULE_COLUMNS) into an AlertRuleResponse."""
    filter_host = r[17] if len(r) > 17 else None
    is_regex = bool(r[18]) if len(r) > 18 else alert_pattern_looks_like_regex(r[6])
    if len(r) > 16:
        display_order = r[15]
        created_at = str(r[16])
    else:
        display_order = 0
        created_at = str(r[15])

    return AlertRuleResponse(
        id=r[0],
        name=r[1],
        rule_type=r[2],
        channel_id=r[3],
        filter_app=r[4],
        filter_host=filter_host,
        filter_severity=r[5],
        match_pattern=r[6],
        is_regex=is_regex,
        threshold_count=r[7] or 1,
        window_seconds=r[8] or 60,
        cooldown_seconds=r[9] or 300,
        ai_enrichment=bool(r[10]),
        is_enabled=bool(r[11]),
        trigger_count=r[12] or 0,
        last_triggered_at=str(r[13]) if r[13] else None,
        suppress_until=str(r[14]) if r[14] else None,
        display_order=display_order,
        created_at=created_at,
        notify_recovery=bool(r[19]) if len(r) > 19 else True,
        group_by=_normalize_group_by(r[2], r[20]) if len(r) > 20 else None,
        notify=bool(r[21]) if len(r) > 21 else True,
    )


def _rule_type_fields(rule: dict[str, Any]) -> dict[str, Any]:
    """
    A quiet-source rule matches no log, so it keeps no pattern, severity, count or AI analysis, and
    its apps are a plain list of exact names. A new-pattern rule matches patterns, not log text: it
    keeps no message pattern or count, and with no severity it takes errors and worse.
    """
    if rule["rule_type"] == "new_pattern":
        severity = rule.get("filter_severity")
        return {
            **rule,
            "filter_severity": ERROR_SEVERITY_MAX if severity is None else severity,
            "match_pattern": None,
            "is_regex": False,
            "threshold_count": 1,
        }
    if rule["rule_type"] != "silence":
        return rule
    apps = ", ".join(part.strip() for part in (rule.get("filter_app") or "").split(",") if part.strip())
    return {
        **rule,
        "filter_app": apps or None,
        "filter_severity": None,
        "match_pattern": None,
        "is_regex": False,
        "threshold_count": 1,
        "ai_enrichment": False,
    }


def _notify_fields(rule: dict[str, Any]) -> dict[str, Any]:
    """A rule that only records to History has no target channel."""
    return rule if rule.get("notify", True) else {**rule, "channel_id": None}


def _check_rule_limits(rule_type: str, window_seconds: int, filter_app: Optional[str]) -> None:
    """Refuse a window or app list the rule type cannot have (422)."""
    error = alert_window_error(rule_type, window_seconds) or silence_app_error(rule_type, filter_app)
    if error:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=error)


def _delete_silence_state(conn: sqlite3.Connection, rule_id: int) -> None:
    """Delete what a quiet-source rule has reported (the caller commits); see _restart_silence_watch."""
    conn.execute("DELETE FROM alert_silence_state WHERE rule_id = ?", (rule_id,))


def _restart_silence_watch(rule_id: int) -> None:
    """The watcher forgets the rule, which starts afresh at the next check. On the event loop, as the watcher runs there."""
    from app.services.silence_watcher import get_silence_watcher

    watcher = get_silence_watcher()
    if watcher is not None:
        watcher.forget_rule(rule_id)


# ---------------------------------------------------------------------------
# Global Maintenance Window Endpoints
# ---------------------------------------------------------------------------

@router.get("/maintenance", response_model=MaintenanceWindowResponse)
async def get_maintenance_window(
    user: dict = Depends(get_current_user),
) -> MaintenanceWindowResponse:
    """Retrieve current maintenance window status including on-demand and recurring schedules."""
    from app.services.maintenance_service import get_maintenance_status
    return await run_db_query(get_maintenance_status)


@router.post("/maintenance", response_model=MaintenanceWindowResponse)
async def set_maintenance_window(
    payload: MaintenanceWindowRequest,
    user: dict = Depends(get_current_user),
) -> MaintenanceWindowResponse:
    """
    Start a maintenance session from the web UI, or end every session.
    Pass { "until": "<ISO 8601 datetime>" } to start one, with optional target_app and
    target_host (a session with a target holds back only its target's alerts), or
    { "until": null } to terminate all active on-demand and API maintenance sessions.
    `log_handling` is accepted for compatibility and always applied as `silence_alerts`.
    """
    now_dt = datetime.datetime.now(datetime.timezone.utc)
    now_iso = now_dt.isoformat()

    if payload.until is None or not payload.until.strip():
        def _clear(conn):
            from app.services.maintenance_service import disable_maintenance_sessions
            disable_maintenance_sessions(conn, session_id=None)
            put_setting(conn, "maintenance_until", "", now=now_iso)
            conn.commit()

        await run_db_query(_clear)
    else:
        dt = parse_iso_to_utc_datetime(payload.until)
        if dt is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid ISO 8601 datetime format for maintenance_until: {payload.until}",
            )
        # A past (or nearly past) end would start a window the sweep closes at once, leaving an empty audit row
        if dt <= now_dt + datetime.timedelta(seconds=30):
            raise HTTPException(
                status_code=422,
                detail="End time must be in the future",
            )

        def _save(conn):
            from app.services.maintenance_service import create_maintenance_session
            create_maintenance_session(
                conn,
                expires_at=dt,
                reason="Web Console",
                log_handling=payload.log_handling,
                target_app=payload.target_app,
                target_host=payload.target_host,
                initiated_by="web_ui",
                trigger_label="UI",
            )
            conn.commit()

        try:
            await run_db_query(_save)
        except MaintenanceSessionLimitError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    from app.services.maintenance_service import get_maintenance_status
    return await run_db_query(get_maintenance_status)


@router.delete("/maintenance/sessions/{session_id}", response_model=MaintenanceWindowResponse)
async def disable_single_maintenance_session(
    session_id: str,
    user: dict = Depends(get_current_user),
) -> MaintenanceWindowResponse:
    """Terminate an active maintenance session by session ID (404 if unknown or already ended)."""
    from app.services.maintenance_service import disable_maintenance_sessions, get_maintenance_status

    def _disable(conn):
        terminated, _remaining = disable_maintenance_sessions(conn, session_id=session_id)
        return terminated

    # Raise after the query so the expired-session sweep inside disable_maintenance_sessions still commits
    if not session_id.strip() or await run_db_query(_disable) == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No active maintenance session with ID {session_id}.",
        )
    return await run_db_query(get_maintenance_status)


@router.post("/maintenance/sessions/{session_id}/extend", response_model=MaintenanceWindowResponse)
async def extend_single_maintenance_session(
    session_id: str,
    payload: Optional[MaintenanceSessionExtendRequest] = None,
    user: dict = Depends(get_current_user),
) -> MaintenanceWindowResponse:
    """Move the end of one active maintenance session later (60 minutes by default; 404 if unknown or ended)."""
    from app.services.maintenance_service import extend_maintenance_session, get_maintenance_status

    minutes = payload.minutes if payload else 60
    new_end = await run_db_query(lambda conn: extend_maintenance_session(conn, session_id.strip(), minutes))
    if new_end is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No active maintenance session with ID {session_id}.",
        )
    return await run_db_query(get_maintenance_status)


@router.post("/maintenance/schedules", response_model=MaintenanceWindowResponse)
async def update_maintenance_schedules(
    payload: MaintenanceSchedulesUpdateRequest,
    user: dict = Depends(get_current_user),
) -> MaintenanceWindowResponse:
    """Save recurring maintenance schedules (daily, weekly, monthly)."""
    from app.services.maintenance_service import get_maintenance_status, refresh_maintenance_cache, save_schedules

    def _save_all(conn):
        save_schedules(conn, payload.schedules)
        # A schedule's mode and targets apply to the next log, not after the next sweep
        refresh_maintenance_cache(conn)

    await run_db_query(_save_all)
    return await run_db_query(get_maintenance_status)


# ---------------------------------------------------------------------------
# Alert Rules CRUD
# ---------------------------------------------------------------------------

@router.get("/rules", response_model=list[AlertRuleResponse])
async def list_alert_rules(user: dict = Depends(get_current_user)) -> list[AlertRuleResponse]:
    """List all configured alert rules."""
    def _query(conn):
        cur = conn.cursor()
        cur.execute(f"SELECT {_ALERT_RULE_COLUMNS} FROM alert_rules ORDER BY display_order ASC, id ASC")
        rows = cur.fetchall()
        return [_row_to_alert_rule_response(r) for r in rows]

    return await run_db_query(_query)


_ALERT_EXPORT_COLUMNS = """
    name, rule_type, filter_app, filter_severity, match_pattern,
    threshold_count, window_seconds, cooldown_seconds, ai_enrichment, is_enabled,
    display_order, filter_host, is_regex, notify_recovery, group_by, notify
"""


def _row_to_alert_export_item(r: Any) -> AlertRuleExportItem:
    """Map an alert_rules row with the export columns to the portable export definition."""
    rule_type = r["rule_type"] or "threshold"
    return AlertRuleExportItem(
        name=r["name"],
        rule_type=rule_type,
        filter_app=r["filter_app"],
        filter_host=r["filter_host"],
        filter_severity=r["filter_severity"],
        match_pattern=r["match_pattern"],
        is_regex=bool(r["is_regex"]),
        threshold_count=r["threshold_count"] or 1,
        window_seconds=r["window_seconds"] or 60,
        cooldown_seconds=r["cooldown_seconds"] or 300,
        ai_enrichment=bool(r["ai_enrichment"]),
        is_enabled=bool(r["is_enabled"]),
        notify_recovery=bool(r["notify_recovery"]),
        group_by=_normalize_group_by(rule_type, r["group_by"]) if "group_by" in r.keys() else None,
        notify=bool(r["notify"]) if "notify" in r.keys() else True,
        display_order=r["display_order"] if "display_order" in r.keys() else 0,
    )


def _require_notification_channel(conn: sqlite3.Connection, channel_id: int) -> None:
    """Refuse a rule that names a notification channel that does not exist (400)."""
    if not conn.execute("SELECT id FROM notification_channels WHERE id = ?", (channel_id,)).fetchone():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Notification channel {channel_id} does not exist.",
        )


def _insert_alert_rule(conn: sqlite3.Connection, rule: dict[str, Any], created_at: str) -> tuple[int, int]:
    """Insert an alert rule after the existing ones; returns its id and display order. The caller commits."""
    display_order = next_display_order(conn, "alert_rules")
    cur = conn.execute(
        """
        INSERT INTO alert_rules
        (name, rule_type, channel_id, filter_app, filter_host, filter_severity, match_pattern, is_regex,
         threshold_count, window_seconds, cooldown_seconds, ai_enrichment,
         is_enabled, trigger_count, display_order, created_at, notify_recovery, group_by, notify)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
        """,
        (
            rule["name"],
            rule["rule_type"],
            rule["channel_id"],
            rule["filter_app"],
            rule.get("filter_host"),
            rule["filter_severity"],
            rule["match_pattern"],
            int(rule["is_regex"]),
            rule["threshold_count"],
            rule["window_seconds"],
            rule["cooldown_seconds"],
            int(rule["ai_enrichment"]),
            int(rule["is_enabled"]),
            display_order,
            created_at,
            int(rule.get("notify_recovery", True)),
            _normalize_group_by(rule["rule_type"], rule.get("group_by")),
            int(rule.get("notify", True)),
        ),
    )
    return cur.lastrowid, display_order


def _new_alert_rule_response(rule: dict[str, Any], rule_id: int, display_order: int, created_at: str) -> AlertRuleResponse:
    """The response for an alert rule just stored by _insert_alert_rule."""
    return AlertRuleResponse(
        id=rule_id,
        **rule,
        trigger_count=0,
        display_order=display_order,
        last_triggered_at=None,
        suppress_until=None,
        created_at=created_at,
    )


@router.get("/export", response_model=AlertRuleExportBundle, include_in_schema=False)
@router.get("/rules/export", response_model=AlertRuleExportBundle)
async def export_alert_rules(user: dict = Depends(get_current_user)) -> Response:
    """Export all configured alert rules as a JSON bundle."""
    def _query(conn):
        rows = conn.execute(
            f"SELECT {_ALERT_EXPORT_COLUMNS} FROM alert_rules ORDER BY display_order ASC, id ASC"
        ).fetchall()
        return [_row_to_alert_export_item(r) for r in rows]

    exported_rules = await run_db_query(_query)
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return export_response(AlertRuleExportBundle(version="1", exported_at=now_iso, alert_rules=exported_rules))


@router.get("/{rule_id}/export", response_model=AlertRuleExportSingle, include_in_schema=False)
@router.get("/rules/{rule_id}/export", response_model=AlertRuleExportSingle)
async def export_single_alert_rule(
    rule_id: int,
    user: dict = Depends(get_current_user),
) -> Response:
    """Export a single alert rule as a JSON object."""
    def _query(conn):
        row = conn.execute(f"SELECT {_ALERT_EXPORT_COLUMNS} FROM alert_rules WHERE id = ?", (rule_id,)).fetchone()
        return _row_to_alert_export_item(row) if row else None

    item = await run_db_query(_query)
    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert rule {rule_id} not found.",
        )

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return export_response(AlertRuleExportSingle(version="1", exported_at=now_iso, alert_rule=item))


@router.post("/import", response_model=AlertRuleImportResponse, include_in_schema=False)
@router.post("/rules/import", response_model=AlertRuleImportResponse)
async def import_alert_rules(
    payload: Any = Body(...),
    user: dict = Depends(get_current_user),
) -> AlertRuleImportResponse:
    """
    Import alert rules from a bundle, single rule object, or raw dictionary.
    Deduplicates rules with matching names case-insensitively.
    """
    items = import_items(payload, "alert_rules", "alert_rule")
    if items is None:
        return AlertRuleImportResponse(imported=0, skipped=0, errors=[INVALID_IMPORT_PAYLOAD])
    check_import_size(items)

    def _get_existing(conn):
        cur = conn.cursor()
        cur.execute("SELECT name FROM alert_rules")
        rows = cur.fetchall()
        return {r["name"].strip().lower() for r in rows if r["name"]}

    existing_names = await run_db_query(_get_existing)

    skipped = 0
    errors: list[str] = []
    to_insert: list[dict[str, Any]] = []

    for idx, raw_item in enumerate(items):
        if not isinstance(raw_item, dict):
            errors.append(f"Item #{idx + 1} is not a valid JSON object.")
            continue

        raw_name = raw_item.get("name")
        if not raw_name or not str(raw_name).strip():
            errors.append(f"Item #{idx + 1}: rule name is required.")
            continue

        name = str(raw_name).strip()
        name_error = too_long(f"Item #{idx + 1}", "name", name, 100)
        if name_error:
            errors.append(name_error)
            continue
        rule_type = str(raw_item.get("rule_type", "threshold")).strip().lower()
        if rule_type not in ("threshold", "pattern", "rate", "silence", "new_pattern"):
            # Not turned into another type: a rule from a newer LogShed would then alert on other logs
            errors.append(f"Rule '{name}': unknown rule type '{rule_type[:40]}'.")
            continue

        filter_app = raw_item.get("filter_app")
        filter_app = str(filter_app).strip() if filter_app is not None else None
        if filter_app == "":
            filter_app = None

        # Files from LogShed 1.3.x have no host filter: such rules see every host
        filter_host = raw_item.get("filter_host")
        filter_host = normalize_pattern_list(str(filter_host)) if filter_host is not None else None

        filter_severity = raw_item.get("filter_severity")
        if filter_severity is not None:
            try:
                filter_severity = int(filter_severity)
                if not (0 <= filter_severity <= 7):
                    errors.append(f"Rule '{name}': filter_severity must be between 0 and 7.")
                    continue
            except (ValueError, TypeError):
                errors.append(f"Rule '{name}': invalid filter_severity value.")
                continue

        match_pattern = raw_item.get("match_pattern")
        match_pattern = str(match_pattern).strip() if match_pattern is not None else None
        if match_pattern == "":
            match_pattern = None

        length_error = (
            too_long(f"Rule '{name}'", "filter_app", filter_app, 100)
            or too_long(f"Rule '{name}'", "filter_host", filter_host, 255)
            or too_long(f"Rule '{name}'", "match_pattern", match_pattern, 1000)
        )
        if length_error:
            errors.append(length_error)
            continue

        # Files from LogShed 1.3.x have no choice: their patterns are read as 1.3.x read them
        raw_is_regex = raw_item.get("is_regex")
        is_regex = alert_pattern_looks_like_regex(match_pattern) if raw_is_regex is None else bool(raw_is_regex)

        if match_pattern and is_regex:
            is_safe, err_str = check_regex_safety(match_pattern)
            if not is_safe:
                errors.append(f"Rule '{name}': regex safety check failed: {err_str}")
                continue

        threshold_count = raw_item.get("threshold_count", 1)
        try:
            threshold_count = max(1, min(100000, int(threshold_count)))
        except (ValueError, TypeError):
            threshold_count = 1

        window_seconds = raw_item.get("window_seconds", 60)
        try:
            window_seconds = int(window_seconds)
        except (ValueError, TypeError):
            window_seconds = 60
        if rule_type == "silence":
            # Not moved into range: a quiet-source rule's window is what it alerts on
            limit_error = alert_window_error(rule_type, window_seconds) or silence_app_error(rule_type, filter_app)
            if limit_error:
                errors.append(f"Rule '{name}': {limit_error}")
                continue
        else:
            window_seconds = max(1, min(MAX_ALERT_WINDOW_SECONDS, window_seconds))

        cooldown_seconds = raw_item.get("cooldown_seconds", 300)
        try:
            cooldown_seconds = max(5, min(86400, int(cooldown_seconds)))
        except (ValueError, TypeError):
            cooldown_seconds = 300

        ai_enrichment = bool(raw_item.get("ai_enrichment", False))
        is_enabled = bool(raw_item.get("is_enabled", True))
        notify_recovery = bool(raw_item.get("notify_recovery", True))
        group_by = _normalize_group_by(rule_type, raw_item.get("group_by"))
        # An export from before 1.5.0 has no notify: its rules notify, as they did
        notify = bool(raw_item.get("notify", True))

        if name.lower() in existing_names:
            skipped += 1
            continue

        existing_names.add(name.lower())
        to_insert.append(_rule_type_fields({
            "name": name,
            "rule_type": rule_type,
            "channel_id": None,
            "filter_app": filter_app,
            "filter_host": filter_host,
            "filter_severity": filter_severity,
            "match_pattern": match_pattern,
            "is_regex": is_regex,
            "threshold_count": threshold_count,
            "window_seconds": window_seconds,
            "cooldown_seconds": cooldown_seconds,
            "ai_enrichment": ai_enrichment,
            "is_enabled": is_enabled,
            "notify_recovery": notify_recovery,
            "group_by": group_by,
            "notify": notify,
        }))

    if to_insert:
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        def _insert_all(conn):
            for rule in to_insert:
                _insert_alert_rule(conn, rule, now_iso)
            conn.commit()

        await run_db_query(_insert_all)
        await asyncio.to_thread(get_alert_evaluator().reload_rules)

    return AlertRuleImportResponse(
        imported=len(to_insert),
        skipped=skipped,
        errors=errors,
    )


@router.post("/rules", response_model=AlertRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_alert_rule(
    rule_in: AlertRuleCreate,
    user: dict = Depends(get_current_user),
) -> AlertRuleResponse:
    """Create a new alert rule and update the evaluation engine."""
    match_pattern = rule_in.match_pattern.strip() if rule_in.match_pattern else None
    # A client that leaves the choice out gets the pattern read as before 1.4.0
    is_regex = alert_pattern_looks_like_regex(match_pattern) if rule_in.is_regex is None else rule_in.is_regex
    if match_pattern and is_regex:
        validate_regex_pattern(match_pattern)

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    rule = _notify_fields(_rule_type_fields({
        "name": rule_in.name.strip(),
        "rule_type": rule_in.rule_type.strip(),
        "channel_id": rule_in.channel_id,
        "filter_app": rule_in.filter_app.strip() if rule_in.filter_app else None,
        "filter_host": normalize_pattern_list(rule_in.filter_host),
        "filter_severity": rule_in.filter_severity,
        "match_pattern": match_pattern,
        "is_regex": is_regex,
        "threshold_count": rule_in.threshold_count,
        "window_seconds": rule_in.window_seconds,
        "cooldown_seconds": rule_in.cooldown_seconds,
        "ai_enrichment": rule_in.ai_enrichment,
        "is_enabled": rule_in.is_enabled,
        "notify_recovery": rule_in.notify_recovery,
        "group_by": _normalize_group_by(rule_in.rule_type.strip(), rule_in.group_by),
        "notify": rule_in.notify,
    }))

    def _insert(conn):
        if rule["channel_id"] is not None:
            _require_notification_channel(conn, rule["channel_id"])
        rule_id, display_order = _insert_alert_rule(conn, rule, now_iso)
        conn.commit()
        return rule_id, display_order

    rule_id, display_order = await run_db_query(_insert)
    await asyncio.to_thread(get_alert_evaluator().reload_rules)
    return _new_alert_rule_response(rule, rule_id, display_order, now_iso)


@router.put("/rules/reorder", response_model=list[AlertRuleResponse])
async def reorder_alert_rules(
    payload: RuleReorderRequest,
    user: dict = Depends(get_current_user),
) -> list[AlertRuleResponse]:
    """Atomically update the evaluation and display order of alert rules."""
    await reorder_rules("alert_rules", "alert rule", payload.rule_ids, get_alert_evaluator().reload_rules)
    return await list_alert_rules(user=user)


@router.put("/rules/{rule_id}", response_model=AlertRuleResponse)
async def update_alert_rule(
    rule_id: int,
    rule_in: AlertRuleUpdate,
    user: dict = Depends(get_current_user),
) -> AlertRuleResponse:
    """Update fields on an existing alert rule."""
    row = await _fetch_alert_rule_row(rule_id)

    fields = rule_in.model_fields_set
    new_name = rule_in.name.strip() if "name" in fields and rule_in.name is not None else row[1]
    new_type = rule_in.rule_type.strip() if "rule_type" in fields and rule_in.rule_type is not None else row[2]
    new_channel = rule_in.channel_id if "channel_id" in fields else row[3]
    new_app = (rule_in.filter_app.strip() if rule_in.filter_app else None) if "filter_app" in fields else row[4]
    new_host = normalize_pattern_list(rule_in.filter_host) if "filter_host" in fields else row[17]
    new_sev = rule_in.filter_severity if "filter_severity" in fields else row[5]
    new_pat = (rule_in.match_pattern.strip() if rule_in.match_pattern else None) if "match_pattern" in fields else row[6]
    if "is_regex" in fields and rule_in.is_regex is not None:
        new_is_regex = rule_in.is_regex
    elif "match_pattern" in fields:
        # A new pattern sent without the choice is read as before 1.4.0, as on create
        new_is_regex = alert_pattern_looks_like_regex(new_pat)
    else:
        new_is_regex = bool(row[18])
    # A plain text pattern is never run as a regular expression, so only a regex is checked
    if ("match_pattern" in fields or "is_regex" in fields) and new_pat and new_is_regex:
        validate_regex_pattern(new_pat)
    new_thresh = rule_in.threshold_count if "threshold_count" in fields and rule_in.threshold_count is not None else row[7]
    new_win = rule_in.window_seconds if "window_seconds" in fields and rule_in.window_seconds is not None else row[8]
    new_cool = rule_in.cooldown_seconds if "cooldown_seconds" in fields and rule_in.cooldown_seconds is not None else row[9]
    new_ai = rule_in.ai_enrichment if "ai_enrichment" in fields and rule_in.ai_enrichment is not None else bool(row[10])
    new_enabled = rule_in.is_enabled if "is_enabled" in fields and rule_in.is_enabled is not None else bool(row[11])
    new_recovery = (
        rule_in.notify_recovery if "notify_recovery" in fields and rule_in.notify_recovery is not None else bool(row[19])
    )
    new_notify = rule_in.notify if "notify" in fields and rule_in.notify is not None else bool(row[21])
    # While a rule only records to History, a channel sent with it is ignored
    if not new_notify:
        new_channel = None
    existing_group_by = row[20] if len(row) > 20 else None
    new_group_by = _normalize_group_by(
        new_type, rule_in.group_by if "group_by" in fields else existing_group_by
    )
    # Checked only when the type, window or apps change: a rule stored before these limits (a custom
    # preset with a longer window) can still be renamed, enabled or disabled
    if (new_type, new_win, new_app) != (row[2], row[8], row[4]):
        _check_rule_limits(new_type, new_win, new_app)
    if new_type in ("silence", "new_pattern"):
        normalized = _rule_type_fields({
            "rule_type": new_type, "filter_app": new_app, "filter_severity": new_sev, "match_pattern": new_pat,
            "is_regex": new_is_regex, "threshold_count": new_thresh, "ai_enrichment": new_ai,
        })
        new_app, new_sev, new_pat = normalized["filter_app"], normalized["filter_severity"], normalized["match_pattern"]
        new_is_regex, new_thresh, new_ai = normalized["is_regex"], normalized["threshold_count"], normalized["ai_enrichment"]
    # A quiet-source rule watches afresh after any change to what it watches or reports, or being enabled
    silence_changed = "silence" in (row[2], new_type) and (
        (new_name, new_type, new_channel, new_app, new_host, new_win, new_recovery, new_enabled, new_notify)
        != (row[1], row[2], row[3], row[4], row[17], row[8], bool(row[19]), bool(row[11]), bool(row[21]))
    )

    # A grouped rule's per-bucket cooldowns end with a reset, a new cooldown or a new grouping
    clear_bucket_cooldowns = bool(
        rule_in.reset_cooldown or ("cooldown_seconds" in fields and new_cool != row[9]) or new_group_by != existing_group_by
    )

    # Recompute or expire suppress_until when cooldown_seconds is modified or reset requested
    if rule_in.reset_cooldown:
        suppress_until = None
    elif "cooldown_seconds" in fields and new_cool != row[9]:
        if row[13]:
            last_epoch = parse_iso_to_epoch(row[13], fallback=0.0)
            if last_epoch > 0.0:
                new_suppress_epoch = last_epoch + new_cool
                now_epoch = datetime.datetime.now(datetime.timezone.utc).timestamp()
                suppress_until = (
                    None
                    if new_suppress_epoch <= now_epoch
                    else datetime.datetime.fromtimestamp(new_suppress_epoch, tz=datetime.timezone.utc).isoformat()
                )
            else:
                suppress_until = None
        else:
            suppress_until = None
    elif row[14]:
        old_suppress_epoch = parse_iso_to_epoch(row[14], fallback=0.0)
        now_epoch = datetime.datetime.now(datetime.timezone.utc).timestamp()
        suppress_until = None if (old_suppress_epoch <= now_epoch or old_suppress_epoch <= 0.0) else row[14]
    else:
        suppress_until = None

    def _update(conn):
        cur = conn.cursor()
        if new_channel is not None and new_channel != row[3]:
            _require_notification_channel(conn, new_channel)

        cur.execute(
            """
            UPDATE alert_rules
            SET name = ?, rule_type = ?, channel_id = ?, filter_app = ?, filter_host = ?,
                filter_severity = ?, match_pattern = ?, is_regex = ?, threshold_count = ?,
                window_seconds = ?, cooldown_seconds = ?, ai_enrichment = ?,
                is_enabled = ?, suppress_until = ?, notify_recovery = ?, group_by = ?, notify = ?
            WHERE id = ?
            """,
            (
                new_name,
                new_type,
                new_channel,
                new_app,
                new_host,
                new_sev,
                new_pat,
                int(new_is_regex),
                new_thresh,
                new_win,
                new_cool,
                int(new_ai),
                int(new_enabled),
                suppress_until,
                int(new_recovery),
                new_group_by,
                int(new_notify),
                rule_id,
            ),
        )
        if cur.rowcount == 0:
            # The rule was deleted between the initial read and this update
            return None
        if silence_changed:
            _delete_silence_state(conn, rule_id)
        if clear_bucket_cooldowns:
            conn.execute("DELETE FROM alert_group_cooldown WHERE rule_id = ?", (rule_id,))
        cur.execute(f"SELECT {_ALERT_RULE_COLUMNS} FROM alert_rules WHERE id = ?", (rule_id,))
        updated_row = cur.fetchone()
        conn.commit()
        return updated_row

    updated_row = await run_db_query(_update)
    if updated_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert rule {rule_id} not found.",
        )
    if silence_changed:
        _restart_silence_watch(rule_id)
    evaluator = get_alert_evaluator()
    if clear_bucket_cooldowns:
        evaluator.clear_rule_cooldown(rule_id)
    await asyncio.to_thread(evaluator.reload_rules)

    return _row_to_alert_rule_response(updated_row)


@router.post("/rules/reset", response_model=MessageResponse)
async def reset_all_alert_rule_counters(user: dict = Depends(get_current_user)) -> MessageResponse:
    """Reset the trigger count of every alert rule. Last triggered stays."""
    def _reset(conn):
        count = conn.execute("UPDATE alert_rules SET trigger_count = 0").rowcount
        conn.commit()
        return count

    # No reload of the evaluator: each firing adds 1 to the stored count, and a reload could drop a
    # cooldown that a firing has started in memory but not yet stored
    count = await run_db_query(_reset)
    return MessageResponse(status="ok", detail=f"Reset the counters of {count} alert {'rule' if count == 1 else 'rules'}.")


@router.post("/rules/{rule_id}/reset", response_model=AlertRuleResponse)
async def reset_alert_rule_counter(rule_id: int, user: dict = Depends(get_current_user)) -> AlertRuleResponse:
    """Reset one alert rule's trigger count. Last triggered stays."""
    def _reset(conn):
        updated = conn.execute("UPDATE alert_rules SET trigger_count = 0 WHERE id = ?", (rule_id,)).rowcount
        conn.commit()
        return updated

    if await run_db_query(_reset) == 0:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Alert rule {rule_id} not found.")
    return _row_to_alert_rule_response(await _fetch_alert_rule_row(rule_id))


@router.delete("/rules/{rule_id}", response_model=MessageResponse)
async def delete_alert_rule(
    rule_id: int,
    user: dict = Depends(get_current_user),
) -> MessageResponse:
    """Delete an alert rule and remove it from active evaluation."""
    def _delete(conn):
        cur = conn.cursor()
        cur.execute("DELETE FROM alert_rules WHERE id = ?", (rule_id,))
        count = cur.rowcount
        conn.commit()
        return count

    deleted = await run_db_query(_delete)
    if deleted == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert rule {rule_id} not found.",
        )

    await asyncio.to_thread(get_alert_evaluator().reload_rules)

    return MessageResponse(
        status="ok",
        detail=f"Alert rule {rule_id} deleted successfully.",
    )


# ---------------------------------------------------------------------------
# Test Dry-Run Pattern Endpoint
# ---------------------------------------------------------------------------

@router.post("/test", response_model=AlertTestResponse)
async def test_alert_pattern(
    payload: AlertTestRequest,
    user: dict = Depends(get_current_user),
) -> AlertTestResponse:
    """
    Test pattern matching and IP extraction against a sample log payload.
    """
    try:
        # Check the pattern first, so a pattern that saving would refuse never builds a rule
        # (building one logs a warning meant for stored rules)
        regex_error = None
        test_pattern = (payload.match_pattern or "").strip()
        is_regex = alert_pattern_looks_like_regex(test_pattern) if payload.is_regex is None else payload.is_regex
        if is_regex and test_pattern and test_pattern != "*":
            is_safe, err = check_regex_safety(test_pattern)
            if not is_safe:
                regex_error = err

        sample_host = (payload.sample_host or "").strip() or None
        sample_entry = {
            "app_name": payload.sample_app or "",
            # The sample host stands for the log's host name and its address alike
            "source_alias": sample_host,
            "source_ip": sample_host,
            "severity": payload.sample_severity if payload.sample_severity is not None else 6,
            "message": payload.sample_message,
            "raw": payload.sample_message,
        }

        matched = False
        if not regex_error:
            temp_rule = CompiledAlertRule(
                id=0,
                name="test",
                rule_type=payload.rule_type,
                channel_id=None,
                filter_app=payload.filter_app,
                filter_host=payload.filter_host,
                filter_severity=payload.filter_severity,
                match_pattern=payload.match_pattern,
                is_regex=is_regex,
                threshold_count=1,
                window_seconds=60,
                cooldown_seconds=0,
                ai_enrichment=False,
                is_enabled=True,
            )
            matched = temp_rule.matches(sample_entry)
        extracted_ip = extract_ip_from_message(payload.sample_message)

        return AlertTestResponse(
            matched=matched,
            extracted_ip=extracted_ip,
            error=regex_error,
        )
    except Exception:
        # Regex problems are reported above via regex_error; anything reaching here is unexpected
        logger.exception("Alert pattern dry-run failed")
        return AlertTestResponse(
            matched=False,
            extracted_ip=None,
            error="Pattern test failed unexpectedly. See server logs for details.",
        )


@router.post("/preview", response_model=RulePreviewResponse)
async def preview_alert_rule(
    payload: AlertPreviewRequest,
    user: dict = Depends(get_current_user),
) -> RulePreviewResponse:
    """
    How many stored logs of the last 24 hours the rule would have matched, with the newest few,
    checked with the rule's own matcher (not the Console search) and stopping at a row and time
    cap. Maintenance windows, cooldowns and the threshold are not applied.
    """
    pattern = (payload.match_pattern or "").strip()
    is_regex = alert_pattern_looks_like_regex(pattern) if payload.is_regex is None else payload.is_regex
    if is_regex and pattern and pattern != "*":
        is_safe, err = check_regex_safety(pattern)
        if not is_safe:
            return RulePreviewResponse(error=err)

    rule = CompiledAlertRule(
        id=0,
        name="last 24 hours check",
        rule_type="pattern",
        channel_id=None,
        filter_app=payload.filter_app,
        filter_host=payload.filter_host,
        filter_severity=payload.filter_severity,
        match_pattern=payload.match_pattern,
        is_regex=is_regex,
        threshold_count=1,
        window_seconds=60,
        cooldown_seconds=0,
        ai_enrichment=False,
        is_enabled=True,
    )
    # Timeouts are counted here, not logged or held against any saved rule
    timeouts = TimeoutCounter()
    rule.timeout_label = None
    rule.on_pattern_timeout = timeouts.hit
    try:
        result = await run_db_query(
            lambda conn: run_preview(
                conn, timeouts.wrap(rule.matches), severity_max=payload.filter_severity, skip=is_alert_exempt
            )
        )
    except PreviewBusy:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=PREVIEW_BUSY_DETAIL) from None
    result.pattern_timeouts = timeouts.logs
    return preview_response(result)


# ---------------------------------------------------------------------------
# Alert Presets
# ---------------------------------------------------------------------------

@router.post("/silence/sources", response_model=SilencePreviewResponse)
async def preview_silence_sources(
    payload: SilencePreviewRequest,
    user: dict = Depends(get_current_user),
) -> SilencePreviewResponse:
    """The sources a quiet-source rule with these hosts and apps would watch, and when each last sent a log."""
    from app.services.silence_watcher import preview_sources, read_configured_sources
    from app.services.source_activity import get_source_activity, us_to_iso

    _check_rule_limits("silence", payload.window_seconds, payload.filter_app)
    config = await run_db_query(read_configured_sources)
    activity = get_source_activity()
    rows = preview_sources(normalize_pattern_list(payload.filter_host), payload.filter_app, payload.window_seconds, config, activity)
    return SilencePreviewResponse(sources=[
        SilencePreviewSource(
            name=source.name, kind=source.kind, app=source.app, last_seen=us_to_iso(last), quiet=quiet,
        )
        for source, last, quiet in rows
    ])


def _preset_is_regex(preset: dict[str, Any]) -> bool:
    """A preset's own is_regex, or else what its pattern looks like (presets written before the choice)."""
    if preset.get("is_regex") is not None:
        return bool(preset["is_regex"])
    return alert_pattern_looks_like_regex(preset.get("match_pattern"))


@router.get("/presets", response_model=list[AlertPresetResponse])
async def list_alert_presets(user: dict = Depends(get_current_user)) -> list[AlertPresetResponse]:
    """Retrieve all available 1-click alert presets."""
    presets = get_alert_presets()
    return [
        AlertPresetResponse(
            **{
                **p,
                "is_regex": _preset_is_regex(p),
                "group_by": _normalize_group_by(p.get("rule_type", "threshold"), p.get("group_by")),
            }
        )
        for p in presets
    ]


@router.post("/presets/{preset_id}/install", response_model=AlertRuleResponse, status_code=status.HTTP_201_CREATED)
async def install_preset(
    preset_id: str,
    payload: Optional[AlertPresetInstallRequest] = None,
    user: dict = Depends(get_current_user),
) -> AlertRuleResponse:
    """
    1-click install of an alert preset into active alert rules.
    """
    preset = get_alert_preset_by_id(preset_id)
    if not preset:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert preset '{preset_id}' not found.",
        )

    # Custom presets in the data directory are user-written, so they get the same checks as a new rule
    is_regex = _preset_is_regex(preset)
    if preset.get("match_pattern") and is_regex:
        validate_regex_pattern(preset["match_pattern"])

    notify = payload.notify if payload else True
    channel_id = payload.channel_id if payload and notify else None
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    # Custom presets are user-written JSON: a quiet-source preset gets the limits of a new rule; the
    # other types install as they did before these limits
    if preset["rule_type"] == "silence":
        try:
            window = int(preset["window_seconds"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="The preset's window is not a number.")
        _check_rule_limits("silence", window, preset.get("filter_app"))
        preset = {**preset, "window_seconds": window}
    rule = _rule_type_fields({
        "name": preset["name"],
        "rule_type": preset["rule_type"],
        "channel_id": channel_id,
        "filter_app": preset.get("filter_app"),
        # Custom presets are user-written JSON: the host filter may be any value
        "filter_host": normalize_pattern_list(str(preset["filter_host"])) if preset.get("filter_host") is not None else None,
        "filter_severity": preset.get("filter_severity"),
        "match_pattern": preset.get("match_pattern"),
        "is_regex": is_regex,
        "threshold_count": preset["threshold_count"],
        "window_seconds": preset["window_seconds"],
        "cooldown_seconds": preset["cooldown_seconds"],
        "ai_enrichment": preset["ai_enrichment"],
        "is_enabled": True,
        "notify_recovery": bool(preset.get("notify_recovery", True)),
        "group_by": _normalize_group_by(preset["rule_type"], preset.get("group_by")),
        "notify": notify,
    })

    def _insert(conn):
        if channel_id is not None:
            _require_notification_channel(conn, channel_id)
        rule_id, display_order = _insert_alert_rule(conn, rule, now_iso)
        conn.commit()
        return rule_id, display_order

    rule_id, display_order = await run_db_query(_insert)
    await asyncio.to_thread(get_alert_evaluator().reload_rules)
    return _new_alert_rule_response(rule, rule_id, display_order, now_iso)



# ---------------------------------------------------------------------------
# Alert History Endpoints
# ---------------------------------------------------------------------------

@router.get("/history", response_model=AlertHistoryListResponse)
async def list_alert_history(
    limit: int = Query(50, ge=1, le=200, description="Items per page"),
    offset: int = Query(0, ge=0, description="Offset start"),
    rule_id: Optional[int] = Query(None, description="Optional rule ID filter"),
    user: dict = Depends(get_current_user),
) -> AlertHistoryListResponse:
    """Retrieve historical alert, AI analysis and maintenance window events with pagination."""
    return await alert_history.list_alert_history(limit, offset, rule_id)


@router.get("/history/{history_id}", response_model=AlertHistoryItem)
async def get_alert_history_item(
    history_id: int,
    user: dict = Depends(get_current_user),
) -> AlertHistoryItem:
    """Retrieve one history record, for notification links that open a specific incident."""
    item = await alert_history.get_alert_history_item(history_id)
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert history record {history_id} not found.",
        )
    return item


@router.post("/history/{history_id}/retry-ai", response_model=AlertHistoryRetryResponse)
async def retry_alert_history_ai(
    history_id: int,
    request: Request,
    payload: Optional[AlertHistoryRetryRequest] = Body(default=None),
    user: dict = Depends(get_current_user),
) -> AlertHistoryRetryResponse:
    """Retry a failed AI analysis for an alert history entry, updating the entry in place."""
    from app.api.ai import _ai_failure, _check_ai_rate_limit

    _check_ai_rate_limit(request, user)
    try:
        return await alert_history.retry_alert_history_ai(
            history_id,
            provider_override=payload.provider if payload else None,
            model_override=payload.model if payload else None,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise _ai_failure(exc, "AI analysis retry")


@router.delete("/history/{history_id}", response_model=MessageResponse)
async def delete_alert_history_item(
    history_id: int,
    user: dict = Depends(get_current_user),
) -> MessageResponse:
    """Delete a single alert firing history record and associated AI audit log if present."""
    def _delete(conn):
        cur = conn.cursor()
        cur.execute("SELECT ai_audit_id FROM alert_history WHERE id = ?", (history_id,))
        row = cur.fetchone()
        if not row:
            return 0
        ai_audit_id = row["ai_audit_id"] if isinstance(row, sqlite3.Row) else row[0]
        cur.execute("DELETE FROM alert_history WHERE id = ?", (history_id,))
        count = cur.rowcount
        if ai_audit_id:
            cur.execute("DELETE FROM ai_audit_log WHERE id = ?", (ai_audit_id,))
        conn.commit()
        return count

    deleted = await run_db_query(_delete)
    if deleted == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alert history record {history_id} not found.",
        )

    return MessageResponse(
        status="ok",
        detail=f"Alert history record {history_id} deleted successfully.",
    )


@router.delete("/history", response_model=MessageResponse)
async def clear_alert_history(user: dict = Depends(get_current_user)) -> MessageResponse:
    """
    Clear historical alert firing records and AI audit logs.
    Rows of maintenance windows that are still running are kept, so the window can record its
    end and drop count when it closes.
    """
    def _clear(conn):
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        cur = conn.cursor()
        cur.execute(
            """
            DELETE FROM alert_history
            WHERE maintenance_session_id IS NULL
               OR maintenance_session_id NOT IN (
                   SELECT session_id FROM maintenance_sessions
                   WHERE is_active = 1 AND expires_at > ?
               )
            """,
            (now_iso,),
        )
        count = cur.rowcount
        cur.execute("DELETE FROM ai_audit_log")
        conn.commit()
        return count

    deleted = await run_db_query(_clear)
    return MessageResponse(
        status="ok",
        detail=f"Cleared {deleted} alert history record(s).",
    )
