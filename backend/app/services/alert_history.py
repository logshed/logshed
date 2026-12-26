"""
Alert history records (alert firings, quiet-source notices and their recoveries, maintenance windows,
daily digests and on-demand analyses) for the web UI, REST v1 and MCP. REST and MCP pass each item through redact_alert_item.
"""

import datetime
import logging
import sqlite3
import time
from typing import Any, Callable, Optional

from fastapi import HTTPException, status

from app.api.deps import run_db_query
from app.core.redactor import drop_cut_end, redact
from app.core.utils import parse_iso_to_utc_datetime
from app.models import AlertHistoryItem, AlertHistoryListResponse, AlertHistoryRetryResponse
from app.services.alert_incident import HISTORY_SAMPLE_CHARS, RATE_MESSAGE_CHARS

logger = logging.getLogger(__name__)

# Same bounds as rule preview when scanning stored logs for an alert window
RETRY_ROW_CAP = 200_000
RETRY_TIME_CAP_SECONDS = 5.0
RETRY_PAGE_SIZE = 2_000
RETRY_WINDOW_SLACK_SECONDS = 10

_FAILED_AI_PREFIXES = ("AI analysis failed:", "AI enrichment failed:")
_retrying_ids: set[int] = set()

HISTORY_SELECT = """
    SELECT h.id, h.rule_id, h.rule_name, h.channel_id, h.trigger_count,
           h.sample_log, h.sample_log_id, h.incident_summary, h.ai_enrichment, h.ai_model,
           h.ai_audit_id, h.triggered_at, h.event, h.trigger_host, h.trigger_app,
           a.tokens_in, a.tokens_out, a.tokens_thoughts, a.tokens_used,
           a.prompt_sent, a.system_prompt, a.response_text,
           COALESCE(a.source_alias, h.trigger_host) AS source_alias,
           COALESCE(a.app_name, h.trigger_app) AS app_name,
           a.user_context,
           h.maintenance_session_id,
           m.log_handling AS m_log_handling, m.created_at AS m_created_at,
           m.ended_at AS m_ended_at, m.end_reason AS m_end_reason,
           m.trigger_label AS m_trigger_label, m.target_app AS m_target_app,
           m.target_host AS m_target_host, m.dropped_count AS m_dropped_count
    FROM alert_history h
    LEFT JOIN ai_audit_log a ON h.ai_audit_id = a.id
    LEFT JOIN maintenance_sessions m ON h.maintenance_session_id = m.session_id
"""


def history_item_from_row(r: sqlite3.Row) -> AlertHistoryItem:
    """Build an API history item from a row of `HISTORY_SELECT`."""
    p_sent = r["prompt_sent"]
    if p_sent and not p_sent.startswith("### System Metadata") and not p_sent.startswith("### Redacted Log Stream") and not p_sent.startswith("### Security"):
        from app.services.ai_engine import build_analysis_prompt
        p_sent = build_analysis_prompt(
            source_alias=r["source_alias"] or "unknown",
            app_name=r["app_name"] or "unknown",
            redacted_logs=p_sent,
            log_count=r["trigger_count"] or 1,
            user_context=r["user_context"],
        )

    return AlertHistoryItem(
        id=r["id"],
        rule_id=r["rule_id"],
        rule_name=r["rule_name"],
        channel_id=r["channel_id"],
        trigger_count=r["trigger_count"] or 1,
        sample_log=r["sample_log"],
        sample_log_id=r["sample_log_id"],
        incident_summary=r["incident_summary"],
        ai_enrichment=bool(r["ai_enrichment"]),
        ai_model=r["ai_model"],
        ai_audit_id=r["ai_audit_id"],
        triggered_at=str(r["triggered_at"]),
        tokens_in=r["tokens_in"],
        tokens_out=r["tokens_out"],
        tokens_thoughts=r["tokens_thoughts"],
        tokens_used=r["tokens_used"],
        prompt_sent=p_sent,
        system_prompt=r["system_prompt"],
        response_text=r["response_text"],
        source_alias=r["source_alias"],
        app_name=r["app_name"],
        trigger_host=r["trigger_host"],
        trigger_app=r["trigger_app"],
        user_context=r["user_context"],
        maintenance_session_id=r["maintenance_session_id"],
        maintenance_type=r["m_log_handling"],
        maintenance_started_at=r["m_created_at"],
        maintenance_ended_at=r["m_ended_at"],
        maintenance_end_reason=r["m_end_reason"],
        maintenance_trigger=r["m_trigger_label"],
        maintenance_target_app=r["m_target_app"],
        maintenance_target_host=r["m_target_host"],
        maintenance_dropped_count=(r["m_dropped_count"] or 0) if r["maintenance_session_id"] else None,
        event=r["event"],
    )


async def list_alert_history(limit: int, offset: int = 0, rule_id: Optional[int] = None) -> AlertHistoryListResponse:
    """A page of history records, newest first, optionally of one alert rule."""
    def _query(conn):
        from app.services.maintenance_service import sweep_maintenance_sessions_if_needed
        # Write only when there are overdue sessions, so history reads stay read-only
        sweep_maintenance_sessions_if_needed(conn)
        cur = conn.cursor()
        where_sql = "WHERE h.rule_id = ?" if rule_id is not None else ""
        count_where = "WHERE rule_id = ?" if rule_id is not None else ""
        params = [rule_id] if rule_id is not None else []

        cur.execute(f"SELECT COUNT(*) FROM alert_history {count_where}", params)
        total = cur.fetchone()[0]

        cur.execute(
            f"{HISTORY_SELECT} {where_sql} ORDER BY h.triggered_at DESC, h.id DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        )
        items = [history_item_from_row(r) for r in cur.fetchall()]
        return items, total

    items, total = await run_db_query(_query)
    return AlertHistoryListResponse(items=items, total=total, limit=limit, offset=offset)


async def get_alert_history_item(history_id: int) -> Optional[AlertHistoryItem]:
    """One history record, or None when it does not exist."""
    def _query(conn):
        from app.services.maintenance_service import sweep_maintenance_sessions_if_needed
        sweep_maintenance_sessions_if_needed(conn)
        row = conn.execute(f"{HISTORY_SELECT} WHERE h.id = ?", (history_id,)).fetchone()
        return history_item_from_row(row) if row else None

    return await run_db_query(_query)


_ALERT_TEXT_FIELDS = (
    "sample_log",
    "incident_summary",
    "prompt_sent",
    "system_prompt",
    "response_text",
    "user_context",
)


def redact_alert_item(item: AlertHistoryItem) -> AlertHistoryItem:
    """Return a copy of an alert history item with free-text fields passed through the redactor."""
    # Samples stored before 2.0.0 may end in half a secret: cut at 200 characters (rate rules) or 1,000
    if item.sample_log and len(item.sample_log) in (RATE_MESSAGE_CHARS, HISTORY_SAMPLE_CHARS):
        item = item.model_copy(update={"sample_log": drop_cut_end(item.sample_log, len(item.sample_log))})
    updates = {
        name: redact(getattr(item, name))
        for name in _ALERT_TEXT_FIELDS
        if getattr(item, name)
    }
    return item.model_copy(update=updates)


def _is_on_demand_history(item: AlertHistoryItem) -> bool:
    """True for an on-demand Console AI diagnosis record (mirrors IncidentHistoryDetail.tsx)."""
    if item.rule_name == "Daily Digest" or item.rule_id is not None:
        return False
    return item.rule_name == "On-Demand Analysis" or bool(item.ai_audit_id and not item.sample_log)


def is_failed_ai_history(item: AlertHistoryItem) -> bool:
    """True for a rule-alert history entry whose AI enrichment failed."""
    if item.event is not None or item.maintenance_session_id is not None:
        return False
    if item.rule_name == "Daily Digest" or _is_on_demand_history(item):
        return False
    if not item.ai_enrichment:
        return False
    summary = (item.incident_summary or "").strip()
    return not summary or summary.startswith(_FAILED_AI_PREFIXES)


def _load_rule_for_retry(conn: sqlite3.Connection, rule_id: int) -> Optional[Any]:
    """Load an alert rule by id as a CompiledAlertRule enabled for matching even if disabled since."""
    from app.services.alert_evaluator import CompiledAlertRule

    row = conn.execute(
        """
        SELECT id, name, rule_type, channel_id, filter_app, filter_severity,
               match_pattern, threshold_count, window_seconds, cooldown_seconds,
               ai_enrichment, is_enabled, trigger_count, last_triggered_at, suppress_until,
               display_order, filter_host, is_regex, notify_recovery, group_by, notify
        FROM alert_rules
        WHERE id = ?
        """,
        (rule_id,),
    ).fetchone()
    if not row:
        return None
    return CompiledAlertRule(
        id=row[0],
        name=row[1],
        rule_type=row[2],
        channel_id=row[3],
        filter_app=row[4],
        filter_severity=row[5],
        match_pattern=row[6],
        threshold_count=row[7],
        window_seconds=row[8],
        cooldown_seconds=row[9],
        ai_enrichment=bool(row[10]),
        # Enabled for matching so a past firing of a now-disabled rule can still be retried
        is_enabled=True,
        trigger_count=row[12] or 0,
        last_triggered_at=row[13],
        suppress_until=row[14],
        display_order=row[15],
        filter_host=row[16],
        is_regex=row[17],
        notify_recovery=bool(row[18]),
        group_by=row[19],
        notify=bool(row[20]),
    )


# What _trigger_scope says of a log: outside the firing's bucket, in it, or only from its address
OUT_OF_SCOPE, IN_SCOPE, SAME_ADDRESS = 0, 1, 2


def _trigger_scope(
    trigger_host: Optional[str],
    trigger_app: Optional[str],
    trigger_bucket: Optional[str] = None,
    trigger_source_ip: Optional[str] = None,
) -> Callable[[dict[str, Any]], int]:
    """
    A test for the logs of the bucket a grouped threshold firing came from.
    With the stored bucket key (from v6), a log is IN_SCOPE when it falls in the same bucket, which
    keeps the unknown bucket to logs with no host (or no app). In a host bucket, a log from the stored
    address under another name is SAME_ADDRESS: the caller uses those only when nothing is in the
    bucket (the host was renamed since), because hosts that report their own names can share one
    address. Rows from before v6 (or with a bucket key this release cannot read) match on the
    stored host and app names, where empty means any.
    """
    from app.services.alert_evaluator import VALID_GROUP_BY, _bucket_key

    bucket = trigger_bucket or ""
    group_by = bucket.split(":", 1)[0]
    if group_by in VALID_GROUP_BY and (group_by != "host_app" or "\x00" in bucket):
        address = (trigger_source_ip or "").strip() if group_by != "app" else ""
        app_key = "app:" + bucket.split("\x00", 1)[1] if group_by == "host_app" else None

        def in_bucket(entry: dict[str, Any]) -> int:
            if _bucket_key(group_by, entry)[0] == bucket:
                return IN_SCOPE
            if not address or str(entry.get("source_ip") or "").strip() != address:
                return OUT_OF_SCOPE
            if app_key is not None and _bucket_key("app", entry)[0] != app_key:
                return OUT_OF_SCOPE
            return SAME_ADDRESS

        return in_bucket

    host = trigger_host.strip().lower() if trigger_host else None
    app = trigger_app.strip().lower() if trigger_app else None

    def named(entry: dict[str, Any]) -> int:
        if host and str(entry.get("source_alias") or entry.get("source_ip") or "").strip().lower() != host:
            return OUT_OF_SCOPE
        if app and str(entry.get("app_name") or "").strip().lower() != app:
            return OUT_OF_SCOPE
        return IN_SCOPE

    return named


def rebuild_alert_logs(
    conn: sqlite3.Connection,
    rule: Any,
    triggered_at: str,
    *,
    trigger_host: Optional[str] = None,
    trigger_app: Optional[str] = None,
    trigger_bucket: Optional[str] = None,
    trigger_source_ip: Optional[str] = None,
    row_cap: int = RETRY_ROW_CAP,
    time_cap: float = RETRY_TIME_CAP_SECONDS,
) -> tuple[list[dict[str, Any]], int]:
    """
    Rebuild the matching logs of an alert firing from the log store around triggered_at.
    Returns (chronological list of up to FULL_ENTRIES_KEPT newest matches, total matches found).
    """
    from app.services import log_store
    from app.services.alert_evaluator import FULL_ENTRIES_KEPT
    from app.services.log_query import LogFilter, to_utc_bound
    from app.services.rule_preview import is_alert_exempt

    triggered_dt = parse_iso_to_utc_datetime(triggered_at)
    if triggered_dt is None:
        return [], 0

    window_s = max(1, int(rule.window_seconds or 60))
    from_ts = to_utc_bound(
        (triggered_dt - datetime.timedelta(seconds=window_s + RETRY_WINDOW_SLACK_SECONDS)).isoformat()
    )
    to_ts = to_utc_bound(
        (triggered_dt + datetime.timedelta(seconds=RETRY_WINDOW_SLACK_SECONDS)).isoformat()
    )
    log_filter = LogFilter(severity_max=rule.filter_severity, from_ts=from_ts, to_ts=to_ts)
    in_scope = _trigger_scope(trigger_host, trigger_app, trigger_bucket, trigger_source_ip)

    # Newest first while walking: [IN_SCOPE matches, SAME_ADDRESS matches], each with its count
    kept: dict[int, list[dict[str, Any]]] = {IN_SCOPE: [], SAME_ADDRESS: []}
    counts = {IN_SCOPE: 0, SAME_ADDRESS: 0}
    checked = 0
    deadline = time.monotonic() + time_cap

    def result() -> tuple[list[dict[str, Any]], int]:
        scope = IN_SCOPE if counts[IN_SCOPE] or not counts[SAME_ADDRESS] else SAME_ADDRESS
        return list(reversed(kept[scope])), counts[scope]

    for page in log_store.walk_newest(conn, log_filter, RETRY_PAGE_SIZE):
        for row in page:
            if checked >= row_cap or time.monotonic() >= deadline:
                return result()
            entry = dict(row)
            if is_alert_exempt(entry):
                continue
            checked += 1
            if not rule.matches(entry):
                continue
            scope = in_scope(entry)
            if scope == OUT_OF_SCOPE:
                continue
            counts[scope] += 1
            if len(kept[scope]) < FULL_ENTRIES_KEPT:
                kept[scope].append(entry)

    return result()


async def retry_alert_history_ai(
    history_id: int,
    *,
    provider_override: Optional[str] = None,
    model_override: Optional[str] = None,
) -> AlertHistoryRetryResponse:
    """
    Rebuild the triggering logs for a failed AI alert history entry, run the configured (or overridden)
    AI provider and model, and update the history entry in place with the diagnosis (or the latest failure note).
    """
    if history_id in _retrying_ids:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An AI analysis retry for this incident is already in progress.",
        )

    _retrying_ids.add(history_id)
    try:
        item = await get_alert_history_item(history_id)
        if item is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Alert history record {history_id} not found.",
            )
        if not is_failed_ai_history(item):
            detail = (
                "This alert already has an AI analysis."
                if item.ai_enrichment and item.rule_id is not None and item.event is None
                else "Only failed AI alert analyses can be retried."
            )
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)

        from app.core.ai_providers import get_ai_provider, provider_needs_api_key
        from app.services.ai_engine import execute_ai_analysis
        from app.services.ai_service import read_ai_settings, resolve_ai_provider_settings, save_diagnosis_audit
        from app.services.alert_evaluator import AlertEvaluator
        from app.services.alert_incident import (
            ai_incident_summary,
            build_alert_prompt,
            collect_alert_facts,
            short_error_note,
        )

        if provider_override is not None and get_ai_provider(provider_override) is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported AI provider: {provider_override}",
            )

        ai_settings, _ = await run_db_query(read_ai_settings)
        provider_settings = resolve_ai_provider_settings(
            ai_settings,
            provider_override=provider_override,
            model_override=model_override,
        )
        if not provider_settings["ai_enabled"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="AI provider is disabled in settings. Enable AI in Settings to retry this analysis.",
            )
        if provider_needs_api_key(provider_settings["provider"]) and not provider_settings["has_ai_api_key"]:
            provider_entry = get_ai_provider(provider_settings["provider"])
            provider_label = provider_entry.label if provider_entry else provider_settings["provider"]
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"No API key configured for {provider_label}. Configure an API key in Settings or choose another provider.",
            )

        if item.rule_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The alert rule that fired this incident no longer exists, so its logs cannot be rebuilt.",
            )

        def _load_and_rebuild(conn: sqlite3.Connection):
            rule = _load_rule_for_retry(conn, item.rule_id)  # type: ignore[arg-type]
            if rule is None:
                return None, [], 0
            if rule.rule_type in ("silence", "new_pattern"):
                return rule, [], 0
            bucket_row = conn.execute(
                "SELECT trigger_bucket, trigger_source_ip FROM alert_history WHERE id = ?", (history_id,)
            ).fetchone()
            matched, count = rebuild_alert_logs(
                conn,
                rule,
                item.triggered_at,
                trigger_host=item.trigger_host,
                trigger_app=item.trigger_app,
                trigger_bucket=bucket_row[0] if bucket_row else None,
                trigger_source_ip=bucket_row[1] if bucket_row else None,
            )
            return rule, matched, count

        rule, matched_logs, found_count = await run_db_query(_load_and_rebuild)
        if rule is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The alert rule that fired this incident no longer exists, so its logs cannot be rebuilt.",
            )
        if rule.rule_type == "silence":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Quiet-source alerts do not use AI analysis.",
            )
        if rule.rule_type == "new_pattern":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="AI analysis cannot be run again for a new-pattern alert.",
            )
        if found_count == 0 or not matched_logs:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No matching logs from this alert remain in storage (they may have been removed by retention).",
            )

        facts = collect_alert_facts(
            rule,
            matched_logs,
            trigger_host=item.trigger_host,
            trigger_app=item.trigger_app,
        )
        facts.log_count = found_count
        facts.measured_rate = round(found_count / max(1.0, float(rule.window_seconds)), 1)

        redacted_text, timeline = await AlertEvaluator._redacted_prompt_logs(matched_logs)
        prompt = build_alert_prompt(rule, facts, redacted_text, timeline)
        system_prompt = (ai_settings.get("ai_system_prompt") or "").strip() or None

        try:
            ai_result = await execute_ai_analysis(
                provider=provider_settings["provider"],
                model=provider_settings["model"],
                api_key=provider_settings["api_key"],
                base_url=provider_settings["base_url"],
                source_alias=facts.host or matched_logs[0].get("source_alias") or "alert",
                app_name=facts.app or matched_logs[0].get("app_name") or "alert",
                redacted_logs=redacted_text,
                log_count=facts.log_count,
                prompt_override=prompt,
                system_prompt=system_prompt,
                timeout=provider_settings["ai_timeout"],
            )
        except Exception as ai_err:
            error_note = str(redact(short_error_note(ai_err)))
            failed_summary = f"AI analysis failed: {error_note}"

            def _store_failure(conn: sqlite3.Connection) -> None:
                conn.execute(
                    "UPDATE alert_history SET incident_summary = ? WHERE id = ?",
                    (failed_summary, history_id),
                )
                conn.commit()

            try:
                await run_db_query(_store_failure)
            except Exception as db_err:
                logger.warning(f"Failed to update failed retry note for history {history_id}: {db_err}")
            raise

        summary_text = ai_incident_summary(ai_result)
        first = matched_logs[0]
        audit_id = await save_diagnosis_audit(
            source_alias=facts.host or first.get("source_alias") or first.get("source_ip") or "alert",
            app_name=facts.app or first.get("app_name") or "alert",
            log_count=facts.log_count,
            user_context=f"Alert Rule: {rule.name}",
            actual_model=ai_result.model_used,
            prompt_sent=ai_result.prompt_sent or prompt,
            raw_response=summary_text or ai_result.raw_response,
            tokens_in=ai_result.tokens_in or 0,
            tokens_out=ai_result.tokens_out or 0,
            tokens_thoughts=ai_result.tokens_thoughts or 0,
            tokens_used=ai_result.tokens_used or 0,
            system_prompt=system_prompt,
            trigger_source="alert",
        )

        def _update_history(conn: sqlite3.Connection) -> bool:
            cur = conn.cursor()
            row = cur.execute("SELECT ai_audit_id FROM alert_history WHERE id = ?", (history_id,)).fetchone()
            if not row:
                cur.execute("DELETE FROM ai_audit_log WHERE id = ?", (audit_id,))
                conn.commit()
                return False
            old_audit_id = row[0]
            cur.execute(
                """
                UPDATE alert_history
                SET incident_summary = ?, ai_model = ?, ai_audit_id = ?
                WHERE id = ?
                """,
                (summary_text, ai_result.model_used, audit_id, history_id),
            )
            if old_audit_id and old_audit_id != audit_id:
                cur.execute("DELETE FROM ai_audit_log WHERE id = ?", (old_audit_id,))
            conn.commit()
            return True

        updated_ok = await run_db_query(_update_history)
        if not updated_ok:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Alert history record {history_id} not found.",
            )

        updated_item = await get_alert_history_item(history_id)
        if updated_item is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Alert history record {history_id} not found.",
            )
        return AlertHistoryRetryResponse(
            item=updated_item,
            logs_found=found_count,
            logs_expected=item.trigger_count,
        )
    finally:
        _retrying_ids.discard(history_id)
