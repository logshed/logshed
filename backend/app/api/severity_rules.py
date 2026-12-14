"""
Severity rules API: list, create, update, delete, reorder, counters, preview, match, export and import.

A severity rule changes the severity of matching lines before they are stored; the
engine is services/severity_rules.py. The routes follow the drop rules router.
"""

import asyncio
import datetime
import re
import sqlite3
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Response, status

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
from app.core.regex_validator import check_regex_safety, compile_user_pattern, validate_regex_pattern
from app.core.utils import normalize_pattern_list, split_pattern_list
from app.models import (
    DropRuleImportResponse,
    MessageResponse,
    RulePreviewResponse,
    RuleReorderRequest,
    SeverityRuleCreate,
    SeverityRuleExportBundle,
    SeverityRuleExportItem,
    SeverityRuleExportSingle,
    SeverityRuleMatchRequest,
    SeverityRuleMatchResponse,
    SeverityRulePreviewRequest,
    SeverityRuleResponse,
    SeverityRuleUpdate,
)
from app.services.rule_preview import PREVIEW_BUSY_DETAIL, PreviewBusy, TimeoutCounter, preview_response, run_preview
from app.services.severity_rules import CompiledSeverityRule, criteria_key, get_severity_filter

router = APIRouter(prefix="/severity-rules", tags=["Severity Rules"])

_COLUMNS = (
    "id, name, source_pattern, app_pattern, message_pattern, is_regex, sent_severity, new_severity, "
    "is_enabled, changed_count, display_order, created_at"
)
_EXPORT_COLUMNS = (
    "name, source_pattern, app_pattern, message_pattern, is_regex, sent_severity, new_severity, is_enabled, display_order"
)

# Longest rule name the create and update payloads accept
_NAME_MAX_LENGTH = 100

_SEVERITY_NAMES = ("Emergency", "Alert", "Critical", "Error", "Warning", "Notice", "Info", "Debug")


def _default_name(app: Optional[str], source: Optional[str], new_severity: int) -> str:
    """The name of a rule saved without one: its apps (or else hosts) and the new severity."""
    target = ", ".join(split_pattern_list(app)) or ", ".join(split_pattern_list(source))
    suffix = f" as {_SEVERITY_NAMES[new_severity]}"
    if not target:
        return f"Store{suffix}"
    if len(target) + len(suffix) > _NAME_MAX_LENGTH:
        target = target[: _NAME_MAX_LENGTH - len(suffix) - 3] + "..."
    return target + suffix


def _check_criteria(
    source: Optional[str], app: Optional[str], message: str, sent: Optional[int], new: int
) -> Optional[str]:
    """Why the rule cannot be saved, or None: it must name something, and must change the severity it matches."""
    if not source and not app and message == "*" and sent is None:
        return "A severity rule needs at least one of Host/IP, App/Container, Message Pattern or Sent As."
    if sent is not None and sent == new:
        return "Sent As and the new severity are the same, so the rule would change nothing."
    return None


def _row_to_response(r: Any, pending: int = 0) -> SeverityRuleResponse:
    return SeverityRuleResponse(
        id=r["id"],
        name=r["name"],
        source_pattern=r["source_pattern"],
        app_pattern=r["app_pattern"],
        message_pattern=r["message_pattern"],
        is_regex=bool(r["is_regex"]),
        sent_severity=r["sent_severity"],
        new_severity=r["new_severity"],
        is_enabled=bool(r["is_enabled"]),
        changed_count=r["changed_count"] + pending,
        display_order=r["display_order"],
        created_at=str(r["created_at"]),
    )


def _row_to_export_item(r: Any) -> SeverityRuleExportItem:
    return SeverityRuleExportItem(
        name=r["name"],
        source_pattern=r["source_pattern"],
        app_pattern=r["app_pattern"],
        message_pattern=r["message_pattern"],
        is_regex=bool(r["is_regex"]),
        sent_severity=r["sent_severity"],
        new_severity=r["new_severity"],
        is_enabled=bool(r["is_enabled"]),
        display_order=r["display_order"],
    )


def insert_severity_rule(conn: sqlite3.Connection, rule: dict[str, Any], created_at: str) -> int:
    """Insert a severity rule after the existing ones and return its id. The caller commits."""
    cur = conn.execute(
        "INSERT INTO severity_rules (name, source_pattern, app_pattern, message_pattern, is_regex, sent_severity, "
        "new_severity, is_enabled, display_order, changed_count, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
        (
            rule["name"],
            rule["source_pattern"],
            rule["app_pattern"],
            rule["message_pattern"],
            1 if rule["is_regex"] else 0,
            rule["sent_severity"],
            rule["new_severity"],
            1 if rule["is_enabled"] else 0,
            next_display_order(conn, "severity_rules"),
            created_at,
        ),
    )
    return cur.lastrowid


def _fetch(conn: sqlite3.Connection, rule_id: int) -> Any:
    row = conn.execute(f"SELECT {_COLUMNS} FROM severity_rules WHERE id = ?", (rule_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Severity rule not found.")
    return row


async def _reload() -> None:
    await asyncio.to_thread(get_severity_filter().reload_rules)


@router.get("", response_model=list[SeverityRuleResponse])
async def list_severity_rules(user: dict = Depends(get_current_user)) -> list[SeverityRuleResponse]:
    """List the severity rules in evaluation order, with how many lines each has changed."""
    counts = get_severity_filter().get_all_pending_counts()

    def _query(conn):
        rows = conn.execute(f"SELECT {_COLUMNS} FROM severity_rules ORDER BY display_order ASC, id ASC").fetchall()
        return [_row_to_response(r, counts.get(r["id"], 0)) for r in rows]

    return await run_db_query(_query)


@router.get("/export", response_model=SeverityRuleExportBundle)
async def export_severity_rules(user: dict = Depends(get_current_user)) -> Response:
    """Export every severity rule as a JSON bundle."""
    def _query(conn):
        rows = conn.execute(f"SELECT {_EXPORT_COLUMNS} FROM severity_rules ORDER BY display_order ASC, id ASC").fetchall()
        return [_row_to_export_item(r) for r in rows]

    items = await run_db_query(_query)
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return export_response(SeverityRuleExportBundle(exported_at=now_iso, severity_rules=items))


@router.get("/{rule_id}/export", response_model=SeverityRuleExportSingle)
async def export_single_severity_rule(rule_id: int, user: dict = Depends(get_current_user)) -> Response:
    """Export one severity rule as a JSON object."""
    def _query(conn):
        row = conn.execute(f"SELECT {_EXPORT_COLUMNS} FROM severity_rules WHERE id = ?", (rule_id,)).fetchone()
        return _row_to_export_item(row) if row else None

    item = await run_db_query(_query)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Severity rule {rule_id} not found.")
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return export_response(SeverityRuleExportSingle(exported_at=now_iso, severity_rule=item))


def _severity_value(raw_item: dict, key: str, label: str, required: bool) -> tuple[Optional[int], Optional[str]]:
    """An import item's severity field as 0 to 7 (or None), or the error for it."""
    value = raw_item.get(key)
    if value is None:
        return None, (f"{label}: {key} is required." if required else None)
    if isinstance(value, bool):
        return None, f"{label}: invalid {key} value."
    try:
        number = int(value)
    except (ValueError, TypeError):
        return None, f"{label}: invalid {key} value."
    if not 0 <= number <= 7:
        return None, f"{label}: {key} must be between 0 and 7."
    return number, None


def parse_import_item(raw_item: Any, label: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """One imported severity rule, checked as creating it would be, or the error for it."""
    if not isinstance(raw_item, dict):
        return None, f"{label} is not a valid JSON object."
    src = raw_item.get("source_pattern")
    src = normalize_pattern_list(str(src)) if src is not None else None
    app = raw_item.get("app_pattern")
    app = normalize_pattern_list(str(app)) if app is not None else None
    msg = raw_item.get("message_pattern")
    msg = (str(msg).strip() if msg is not None else "") or "*"
    name = str(raw_item.get("name") or "").strip()
    error = (
        too_long(label, "name", name, _NAME_MAX_LENGTH)
        or too_long(label, "source_pattern", src, 255)
        or too_long(label, "app_pattern", app, 255)
        or too_long(label, "message_pattern", msg, 1000)
    )
    if error:
        return None, error
    sent, error = _severity_value(raw_item, "sent_severity", label, required=False)
    if error:
        return None, error
    new, error = _severity_value(raw_item, "new_severity", label, required=True)
    if error:
        return None, error
    error = _check_criteria(src, app, msg, sent, new)
    if error:
        return None, f"{label}: {error}"
    is_regex = bool(raw_item.get("is_regex", False))
    if is_regex and msg != "*":
        is_safe, err_str = check_regex_safety(msg)
        if not is_safe:
            return None, f"{label}: regex safety check failed: {err_str}"
    return {
        "name": name or _default_name(app, src, new),
        "source_pattern": src,
        "app_pattern": app,
        "message_pattern": msg,
        "is_regex": is_regex,
        "sent_severity": sent,
        "new_severity": new,
        "is_enabled": bool(raw_item.get("is_enabled", True)),
    }, None


def existing_criteria_keys(conn: sqlite3.Connection) -> set[tuple]:
    """The criteria keys of the stored severity rules (for import de-duplication)."""
    rows = conn.execute("SELECT source_pattern, app_pattern, message_pattern, sent_severity FROM severity_rules").fetchall()
    return {criteria_key(r[0], r[1], r[2], r[3]) for r in rows}


def rulecriteria_key(rule: dict[str, Any]) -> tuple:
    return criteria_key(rule["source_pattern"], rule["app_pattern"], rule["message_pattern"], rule["sent_severity"])


@router.post("/import", response_model=DropRuleImportResponse)
async def import_severity_rules(payload: Any = Body(...), user: dict = Depends(get_current_user)) -> DropRuleImportResponse:
    """
    Import severity rules from a bundle, a single-rule export, one rule object or a list of them.
    A rule with the same hosts, apps, text and sent severity as a stored one is skipped.
    """
    items = import_items(payload, "severity_rules", "severity_rule")
    if items is None:
        return DropRuleImportResponse(imported=0, skipped=0, errors=[INVALID_IMPORT_PAYLOAD])
    check_import_size(items)

    existing = await run_db_query(existing_criteria_keys)
    skipped = 0
    errors: list[str] = []
    to_insert: list[dict[str, Any]] = []
    for idx, raw_item in enumerate(items):
        rule, error = parse_import_item(raw_item, f"Item #{idx + 1}")
        if error:
            errors.append(error)
            continue
        key = rulecriteria_key(rule)
        if key in existing:
            skipped += 1
            continue
        existing.add(key)
        to_insert.append(rule)

    if to_insert:
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        def _insert_all(conn):
            for rule in to_insert:
                insert_severity_rule(conn, rule, now_iso)
            conn.commit()

        await run_db_query(_insert_all)
        await _reload()
    return DropRuleImportResponse(imported=len(to_insert), skipped=skipped, errors=errors)


@router.post("", response_model=SeverityRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_severity_rule(payload: SeverityRuleCreate, user: dict = Depends(get_current_user)) -> SeverityRuleResponse:
    """Create a severity rule after the existing ones and apply it to new lines at once."""
    source = normalize_pattern_list(payload.source_pattern)
    app = normalize_pattern_list(payload.app_pattern)
    msg = (payload.message_pattern or "").strip() or "*"
    error = _check_criteria(source, app, msg, payload.sent_severity, payload.new_severity)
    if error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error)
    if payload.is_regex and msg != "*":
        validate_regex_pattern(msg)
    name = (payload.name or "").strip() or _default_name(app, source, payload.new_severity)
    rule = {
        "name": name,
        "source_pattern": source,
        "app_pattern": app,
        "message_pattern": msg,
        "is_regex": payload.is_regex,
        "sent_severity": payload.sent_severity,
        "new_severity": payload.new_severity,
        "is_enabled": payload.is_enabled,
    }
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    def _insert(conn):
        rule_id = insert_severity_rule(conn, rule, now_iso)
        conn.commit()
        return _row_to_response(_fetch(conn, rule_id))

    result = await run_db_query(_insert)
    await _reload()
    return result


@router.put("/reorder", response_model=list[SeverityRuleResponse])
async def reorder_severity_rules(payload: RuleReorderRequest, user: dict = Depends(get_current_user)) -> list[SeverityRuleResponse]:
    """Store a new evaluation order for every severity rule (the first match decides)."""
    await reorder_rules("severity_rules", "severity rule", payload.rule_ids, get_severity_filter().reload_rules)
    return await list_severity_rules(user=user)


@router.put("/{rule_id}", response_model=SeverityRuleResponse)
async def update_severity_rule(
    rule_id: int, payload: SeverityRuleUpdate, user: dict = Depends(get_current_user)
) -> SeverityRuleResponse:
    """
    Update a severity rule. A field present as null or empty clears it; an absent field is kept.
    Changing what the rule matches or the new severity resets its counter.
    """
    fields = payload.model_fields_set
    pending = get_severity_filter().get_pending_count(rule_id)

    def _update(conn):
        existing = _fetch(conn, rule_id)
        source = normalize_pattern_list(payload.source_pattern) if "source_pattern" in fields else existing["source_pattern"]
        app = normalize_pattern_list(payload.app_pattern) if "app_pattern" in fields else existing["app_pattern"]
        msg = (
            ((payload.message_pattern or "").strip() or "*")
            if "message_pattern" in fields
            else existing["message_pattern"]
        )
        is_regex = payload.is_regex if payload.is_regex is not None else bool(existing["is_regex"])
        is_enabled = payload.is_enabled if payload.is_enabled is not None else bool(existing["is_enabled"])
        sent = payload.sent_severity if "sent_severity" in fields else existing["sent_severity"]
        new = payload.new_severity if payload.new_severity is not None else existing["new_severity"]
        if "name" in fields:
            name = (payload.name or "").strip() or _default_name(app, source, new)
        else:
            name = existing["name"]

        error = _check_criteria(source, app, msg, sent, new)
        if error:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error)
        if is_regex and msg != "*":
            validate_regex_pattern(msg)

        changed = (
            source != existing["source_pattern"]
            or app != existing["app_pattern"]
            or msg != existing["message_pattern"]
            or is_regex != bool(existing["is_regex"])
            or sent != existing["sent_severity"]
            or new != existing["new_severity"]
        )
        reset = payload.reset_counter is True or changed
        conn.execute(
            "UPDATE severity_rules SET name = ?, source_pattern = ?, app_pattern = ?, message_pattern = ?, is_regex = ?, "
            "sent_severity = ?, new_severity = ?, is_enabled = ?" + (", changed_count = 0" if reset else "") + " WHERE id = ?",
            (name, source, app, msg, 1 if is_regex else 0, sent, new, 1 if is_enabled else 0, rule_id),
        )
        conn.commit()
        return _row_to_response(_fetch(conn, rule_id), 0 if reset else pending), reset

    result, reset = await run_db_query(_update)
    if reset:
        # Only clear the in-memory count once the stored reset has been committed
        get_severity_filter().reset_rule_count(rule_id)
    await _reload()
    return result


@router.delete("/{rule_id}", response_model=MessageResponse)
async def delete_severity_rule(rule_id: int, user: dict = Depends(get_current_user)) -> MessageResponse:
    """Delete a severity rule. Lines it changed keep their stored severity."""
    def _delete(conn):
        _fetch(conn, rule_id)
        conn.execute("DELETE FROM severity_rules WHERE id = ?", (rule_id,))
        conn.commit()

    await run_db_query(_delete)
    get_severity_filter().reset_rule_count(rule_id)
    await _reload()
    return MessageResponse(status="ok", detail=f"Rule {rule_id} deleted successfully.")


@router.post("/reset", response_model=MessageResponse)
async def reset_all_severity_rule_counters(user: dict = Depends(get_current_user)) -> MessageResponse:
    """Reset the changed-lines counter of every severity rule."""
    def _reset(conn):
        count = conn.execute("UPDATE severity_rules SET changed_count = 0").rowcount
        conn.commit()
        return count

    count = await run_db_query(_reset)
    get_severity_filter().reset_all_counts()
    return MessageResponse(status="ok", detail=f"Reset the counters of {count} severity {'rule' if count == 1 else 'rules'}.")


@router.post("/{rule_id}/reset", response_model=SeverityRuleResponse)
async def reset_severity_rule_counter(rule_id: int, user: dict = Depends(get_current_user)) -> SeverityRuleResponse:
    """Reset one severity rule's changed-lines counter."""
    def _reset(conn):
        _fetch(conn, rule_id)
        conn.execute("UPDATE severity_rules SET changed_count = 0 WHERE id = ?", (rule_id,))
        conn.commit()
        return _row_to_response(_fetch(conn, rule_id))

    result = await run_db_query(_reset)
    get_severity_filter().reset_rule_count(rule_id)
    return result


@router.post("/match", response_model=SeverityRuleMatchResponse)
async def match_severity_rule(
    payload: SeverityRuleMatchRequest, user: dict = Depends(get_current_user)
) -> SeverityRuleMatchResponse:
    """
    The enabled severity rule that changes a stored line's sent severity into its stored one, so the
    log drawer can offer to modify it. Day files keep the sent severity but not the rule, so the
    current rules are matched again, as for the line's sent_severity.
    """
    rule = get_severity_filter().rule_that_changed(
        payload.source_alias,
        payload.source_ip,
        payload.app_name,
        payload.message,
        payload.sent_severity,
        payload.severity,
    )
    if rule is None:
        return SeverityRuleMatchResponse()
    return SeverityRuleMatchResponse(rule_id=rule.id, rule_name=rule.name)


@router.post("/preview", response_model=RulePreviewResponse)
async def preview_severity_rule(
    payload: SeverityRulePreviewRequest, user: dict = Depends(get_current_user)
) -> RulePreviewResponse:
    """
    How many stored logs of the last 24 hours the rule would have matched, with the newest few. Stored
    logs carry their stored severity, so "Sent as" is checked against that (lines another rule changed
    already are compared with their new severity).
    """
    msg = (payload.message_pattern or "").strip() or "*"
    compiled_re = None
    if payload.is_regex and msg != "*":
        is_safe, err = check_regex_safety(msg)
        if not is_safe:
            return RulePreviewResponse(error=err)
        compiled_re = compile_user_pattern(msg, re.IGNORECASE)

    rule = CompiledSeverityRule(
        id=0,
        source_pattern=normalize_pattern_list(payload.source_pattern),
        app_pattern=normalize_pattern_list(payload.app_pattern),
        message_pattern=msg,
        is_regex=payload.is_regex,
        is_enabled=True,
        compiled_regex=compiled_re,
        sent_severity=payload.sent_severity,
    )
    # Timeouts are counted here, not logged or held against any saved rule
    timeouts = TimeoutCounter()
    rule.timeout_label = None
    rule.on_pattern_timeout = timeouts.hit

    def _matches(entry: dict[str, Any]) -> bool:
        return rule.matches(
            entry.get("source_alias"),
            entry.get("source_ip"),
            entry.get("app_name"),
            entry.get("message") or "",
            severity=entry.get("severity"),
        )

    try:
        result = await run_db_query(lambda conn: run_preview(conn, timeouts.wrap(_matches)))
    except PreviewBusy:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=PREVIEW_BUSY_DETAIL) from None
    result.pattern_timeouts = timeouts.logs
    return preview_response(result)
