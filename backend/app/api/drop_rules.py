"""
Drop rules management API endpoints.

Allows configuring, updating, testing, and toggling in-memory log drop rules
to discard repetitive syslog or container noise before persistence.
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
from app.models import (
    DropPresetResponse,
    DropRuleCreate,
    DropRuleExportBundle,
    DropRuleExportItem,
    DropRuleExportSingle,
    DropRuleImportResponse,
    DropRuleResponse,
    DropRulePreviewRequest,
    DropRuleTestRequest,
    DropRuleTestResponse,
    DropRuleUpdate,
    MessageResponse,
    PATTERN_TEMPLATE_MAX_LENGTH,
    RuleReorderRequest,
    RulePreviewResponse,
)
from app.services.drop_filter import CompiledDropRule, get_drop_filter
from app.services.drop_presets import get_drop_presets, get_drop_preset_by_id
from app.services.newer_patterns import add_newer_patterns
from app.services.rule_preview import PREVIEW_BUSY_DETAIL, PreviewBusy, TimeoutCounter, preview_response, run_preview
from app.core.regex_validator import check_regex_safety, compile_user_pattern, validate_regex_pattern
from app.core.utils import normalize_pattern_list, split_pattern_list

router = APIRouter(prefix="/drop-rules", tags=["Drop Rules"])

_DROP_EXPORT_COLUMNS = (
    "name, source_pattern, app_pattern, message_pattern, is_regex, is_enabled, severity_threshold, display_order, "
    "pattern_template"
)
_DROP_RULE_COLUMNS = (
    "id, name, source_pattern, app_pattern, message_pattern, is_regex, is_enabled, severity_threshold, dropped_count, "
    "display_order, created_at, pattern_template"
)


def _checked_template(template: Optional[str], is_regex: bool, message: str) -> Optional[str]:
    """
    The log pattern to keep with a rule, or None. Only a regular expression rule made from a
    pattern keeps one: with plain text the rule matches differently from what the pattern shows.
    """
    template = template.strip() if template else ""
    if not template:
        return None
    if not is_regex or not message or message == "*":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A log pattern (pattern_template) is kept only with a regular expression message pattern.",
        )
    return template


def imported_pattern_template(raw: Any, is_regex: bool, message: str) -> Optional[str]:
    """An imported rule's log pattern, left out (not an error) where a rule could not keep it."""
    if not isinstance(raw, str) or not is_regex or message == "*":
        return None
    raw = raw.strip()
    return raw if raw and len(raw) <= PATTERN_TEMPLATE_MAX_LENGTH else None


# Longest rule name the create and update payloads accept
_NAME_MAX_LENGTH = 100


def _list_name(pattern_list: Optional[str]) -> Optional[str]:
    """A pattern list as a rule name: the list itself, or its first entry and how many more when too long."""
    parts = split_pattern_list(pattern_list)
    if not parts:
        return None
    joined = ", ".join(parts)
    if len(joined) <= _NAME_MAX_LENGTH:
        return joined
    suffix = f" and {len(parts) - 1} more"
    return parts[0][: _NAME_MAX_LENGTH - len(suffix)] + suffix


def _default_drop_rule_name(app: Optional[str], source: Optional[str], message: Optional[str]) -> str:
    """The name shown for a drop rule saved without one: its apps, its hosts, or its message pattern."""
    return _list_name(app) or _list_name(source) or (f"Drop {message}" if message and message != "*" else "Drop Rule")


def _pattern_list_key(pattern_list: Optional[str]) -> tuple[str, ...]:
    """A pattern list compared ignoring letter case, spaces and order (for import de-duplication)."""
    return tuple(sorted(p.lower() for p in split_pattern_list(pattern_list)))


def _row_to_drop_export_item(r: Any) -> DropRuleExportItem:
    """Map a drop_rules row with the export columns to the portable export definition."""
    return DropRuleExportItem(
        name=r["name"],
        source_pattern=r["source_pattern"],
        app_pattern=r["app_pattern"],
        message_pattern=r["message_pattern"],
        is_regex=bool(r["is_regex"]),
        is_enabled=bool(r["is_enabled"]),
        severity_threshold=r["severity_threshold"],
        display_order=r["display_order"] if "display_order" in r.keys() else 0,
        pattern_template=r["pattern_template"],
    )


def _insert_drop_rule(conn: sqlite3.Connection, rule: dict[str, Any], created_at: str) -> tuple[int, int]:
    """Insert a drop rule after the existing ones; returns its id and display order. The caller commits."""
    display_order = next_display_order(conn, "drop_rules")
    cur = conn.execute(
        """
        INSERT INTO drop_rules (
            name, source_pattern, app_pattern, message_pattern, is_regex, is_enabled, severity_threshold, dropped_count,
            display_order, created_at, pattern_template
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
        """,
        (
            rule["name"],
            rule["source_pattern"],
            rule["app_pattern"],
            rule["message_pattern"],
            1 if rule["is_regex"] else 0,
            1 if rule["is_enabled"] else 0,
            rule["severity_threshold"],
            display_order,
            created_at,
            rule.get("pattern_template"),
        ),
    )
    return cur.lastrowid, display_order


def _new_drop_rule_response(rule: dict[str, Any], rule_id: int, display_order: int, created_at: str) -> DropRuleResponse:
    """The response for a drop rule just stored by _insert_drop_rule."""
    return DropRuleResponse(
        id=rule_id,
        **rule,
        dropped_count=0,
        display_order=display_order,
        created_at=created_at,
    )


@router.get("", response_model=list[DropRuleResponse])
async def list_drop_rules(user: dict = Depends(get_current_user)) -> list[DropRuleResponse]:
    """List all configured drop rules with accumulated dropped counts."""
    drop_filter = get_drop_filter()
    counts = drop_filter.get_all_pending_counts()

    def _query(conn):
        cur = conn.cursor()
        cur.execute(
            f"SELECT {_DROP_RULE_COLUMNS} FROM drop_rules ORDER BY display_order ASC, id ASC"
        )
        rows = cur.fetchall()
        results = []
        for r in rows:
            rule_id = r["id"]
            live_count = r["dropped_count"] + counts.get(rule_id, 0)
            rule_name = r["name"] or _default_drop_rule_name(r["app_pattern"], r["source_pattern"], r["message_pattern"])
            results.append(
                DropRuleResponse(
                    id=rule_id,
                    name=rule_name,
                    source_pattern=r["source_pattern"],
                    app_pattern=r["app_pattern"],
                    message_pattern=r["message_pattern"],
                    is_regex=bool(r["is_regex"]),
                    is_enabled=bool(r["is_enabled"]),
                    severity_threshold=r["severity_threshold"],
                    dropped_count=live_count,
                    display_order=r["display_order"] if "display_order" in r.keys() else 0,
                    created_at=str(r["created_at"]),
                    pattern_template=r["pattern_template"],
                )
            )
        add_newer_patterns(conn, results)
        return results

    return await run_db_query(_query)


@router.get("/export", response_model=DropRuleExportBundle)
async def export_drop_rules(user: dict = Depends(get_current_user)) -> Response:
    """Export all configured drop rules as a JSON bundle."""
    def _query(conn):
        rows = conn.execute(
            f"SELECT {_DROP_EXPORT_COLUMNS} FROM drop_rules ORDER BY display_order ASC, id ASC"
        ).fetchall()
        return [_row_to_drop_export_item(r) for r in rows]

    exported_rules = await run_db_query(_query)
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return export_response(DropRuleExportBundle(version="1", exported_at=now_iso, drop_rules=exported_rules))


@router.get("/{rule_id}/export", response_model=DropRuleExportSingle)
async def export_single_drop_rule(
    rule_id: int,
    user: dict = Depends(get_current_user),
) -> Response:
    """Export a single drop rule as a JSON object."""
    def _query(conn):
        row = conn.execute(f"SELECT {_DROP_EXPORT_COLUMNS} FROM drop_rules WHERE id = ?", (rule_id,)).fetchone()
        return _row_to_drop_export_item(row) if row else None

    item = await run_db_query(_query)
    if not item:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Drop rule {rule_id} not found.",
        )

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return export_response(DropRuleExportSingle(version="1", exported_at=now_iso, drop_rule=item))


@router.post("/import", response_model=DropRuleImportResponse)
async def import_drop_rules(
    payload: Any = Body(...),
    user: dict = Depends(get_current_user),
) -> DropRuleImportResponse:
    """
    Import drop rules from a bundle, single rule object, or raw dictionary.
    Deduplicates rules matching (source_pattern, app_pattern, message_pattern) case-insensitively,
    with the host and app lists compared in any order.
    """
    items = import_items(payload, "drop_rules", "drop_rule")
    if items is None:
        return DropRuleImportResponse(imported=0, skipped=0, errors=[INVALID_IMPORT_PAYLOAD])
    check_import_size(items)

    def _get_existing(conn):
        cur = conn.cursor()
        cur.execute("SELECT source_pattern, app_pattern, message_pattern FROM drop_rules")
        rows = cur.fetchall()
        return {
            (
                _pattern_list_key(r["source_pattern"]),
                _pattern_list_key(r["app_pattern"]),
                (r["message_pattern"] or "").lower(),
            )
            for r in rows
        }

    existing_keys = await run_db_query(_get_existing)

    skipped = 0
    errors: list[str] = []
    to_insert: list[dict[str, Any]] = []

    for idx, raw_item in enumerate(items):
        if not isinstance(raw_item, dict):
            errors.append(f"Item #{idx + 1} is not a valid JSON object.")
            continue

        src = raw_item.get("source_pattern")
        src = normalize_pattern_list(str(src)) if src is not None else None

        app = raw_item.get("app_pattern")
        app = normalize_pattern_list(str(app)) if app is not None else None

        msg = raw_item.get("message_pattern")
        msg = str(msg).strip() if msg is not None else "*"
        if not msg:
            msg = "*"

        name = (raw_item.get("name") or "").strip()
        label = f"Item #{idx + 1}"
        length_error = (
            too_long(label, "name", name, 100)
            or too_long(label, "source_pattern", src, 255)
            or too_long(label, "app_pattern", app, 255)
            or too_long(label, "message_pattern", msg, 1000)
        )
        if length_error:
            errors.append(length_error)
            continue

        is_regex = bool(raw_item.get("is_regex", False))
        is_enabled = bool(raw_item.get("is_enabled", True))

        sev = raw_item.get("severity_threshold")
        if sev is not None:
            try:
                sev = int(sev)
                if not (0 <= sev <= 7):
                    errors.append(f"Item #{idx + 1}: severity_threshold must be between 0 and 7.")
                    continue
            except (ValueError, TypeError):
                errors.append(f"Item #{idx + 1}: invalid severity_threshold value.")
                continue

        if not src and not app and (not msg or msg == "*") and sev is None:
            errors.append(f"Item #{idx + 1}: at least one filter criterion must be specified.")
            continue

        if is_regex and msg != "*":
            is_safe, err_str = check_regex_safety(msg)
            if not is_safe:
                errors.append(f"Item #{idx + 1}: regex safety check failed: {err_str}")
                continue

        dedup_key = (
            _pattern_list_key(src),
            _pattern_list_key(app),
            (msg or "").lower(),
        )

        if dedup_key in existing_keys:
            skipped += 1
            continue

        existing_keys.add(dedup_key)
        to_insert.append({
            "name": name or _default_drop_rule_name(app, src, msg),
            "source_pattern": src,
            "app_pattern": app,
            "message_pattern": msg,
            "is_regex": is_regex,
            "is_enabled": is_enabled,
            "severity_threshold": sev,
            "pattern_template": imported_pattern_template(raw_item.get("pattern_template"), is_regex, msg),
        })

    if to_insert:
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        def _insert_all(conn):
            for rule in to_insert:
                _insert_drop_rule(conn, rule, now_iso)
            conn.commit()

        await run_db_query(_insert_all)
        await asyncio.to_thread(get_drop_filter().reload_rules)

    return DropRuleImportResponse(
        imported=len(to_insert),
        skipped=skipped,
        errors=errors,
    )


@router.post("", response_model=DropRuleResponse, status_code=status.HTTP_201_CREATED)
async def create_drop_rule(
    payload: DropRuleCreate,
    user: dict = Depends(get_current_user),
) -> DropRuleResponse:
    """Create a new drop rule and refresh the in-memory drop filter cache."""
    source = normalize_pattern_list(payload.source_pattern)
    app = normalize_pattern_list(payload.app_pattern)
    msg = payload.message_pattern.strip() if payload.message_pattern else "*"
    name = payload.name.strip() if payload.name and payload.name.strip() else _default_drop_rule_name(app, source, msg)

    if not source and not app and (not msg or msg == "*") and payload.severity_threshold is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="At least one filter criterion (Host/IP, App/Container, Message Pattern, or Severity Threshold) must be specified.",
        )

    # Validate regex syntax and ReDoS safety if enabled
    if payload.is_regex and msg != "*":
        validate_regex_pattern(msg)
    template = _checked_template(payload.pattern_template, payload.is_regex, msg)

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    rule = {
        "name": name,
        "source_pattern": source,
        "app_pattern": app,
        "message_pattern": msg,
        "is_regex": payload.is_regex,
        "is_enabled": payload.is_enabled,
        "severity_threshold": payload.severity_threshold,
        "pattern_template": template,
    }

    def _insert(conn):
        rule_id, display_order = _insert_drop_rule(conn, rule, now_iso)
        conn.commit()
        response = _new_drop_rule_response(rule, rule_id, display_order, now_iso)
        add_newer_patterns(conn, [response])
        return response

    created = await run_db_query(_insert)
    await asyncio.to_thread(get_drop_filter().reload_rules)
    return created


@router.put("/reorder", response_model=list[DropRuleResponse])
async def reorder_drop_rules(
    payload: RuleReorderRequest,
    user: dict = Depends(get_current_user),
) -> list[DropRuleResponse]:
    """Atomically update the evaluation and display order of drop rules."""
    await reorder_rules("drop_rules", "drop rule", payload.rule_ids, get_drop_filter().reload_rules)
    return await list_drop_rules(user=user)


@router.put("/{rule_id}", response_model=DropRuleResponse)
async def update_drop_rule(
    rule_id: int,
    payload: DropRuleUpdate,
    user: dict = Depends(get_current_user),
) -> DropRuleResponse:
    """
    Update criteria or status for an existing drop rule.

    A field that is present in the payload as null or an empty string clears the stored
    value; a field that is absent keeps it.
    """
    fields = payload.model_fields_set

    def _clean(value: Optional[str]) -> Optional[str]:
        stripped = value.strip() if value is not None else ""
        return stripped or None

    def _update(conn):
        cur = conn.cursor()
        cur.execute(
            f"SELECT {_DROP_RULE_COLUMNS} FROM drop_rules WHERE id = ?",
            (rule_id,),
        )
        existing = cur.fetchone()
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Drop rule not found.")

        existing_source = existing["source_pattern"] if existing["source_pattern"] else None
        existing_app = existing["app_pattern"] if existing["app_pattern"] else None

        source_normalized = normalize_pattern_list(payload.source_pattern) if "source_pattern" in fields else existing_source
        app_normalized = normalize_pattern_list(payload.app_pattern) if "app_pattern" in fields else existing_app
        new_message = (
            payload.message_pattern
            if payload.message_pattern is not None
            else existing["message_pattern"]
        )
        new_is_regex = (
            payload.is_regex
            if payload.is_regex is not None
            else bool(existing["is_regex"])
        )
        new_is_enabled = (
            payload.is_enabled
            if payload.is_enabled is not None
            else bool(existing["is_enabled"])
        )
        new_severity_threshold = (
            payload.severity_threshold
            if "severity_threshold" in fields
            else existing["severity_threshold"]
        )
        if "name" in fields:
            new_name = _clean(payload.name) or _default_drop_rule_name(app_normalized, source_normalized, new_message)
        else:
            new_name = existing["name"] or "Drop Rule"

        if new_is_regex and new_message != "*":
            validate_regex_pattern(new_message)

        expression_changed = (
            (payload.message_pattern is not None and new_message != existing["message_pattern"])
            or (payload.is_regex is not None and new_is_regex != bool(existing["is_regex"]))
        )
        # The log pattern shows what the expression matches, so a new expression drops it (the rule
        # becomes a plain regular expression or text rule) unless its own pattern is sent with it
        if "pattern_template" in fields:
            new_template = _checked_template(payload.pattern_template, new_is_regex, new_message)
        else:
            new_template = None if expression_changed else existing["pattern_template"]
        criteria_changed = (
            source_normalized != existing_source
            or app_normalized != existing_app
            or expression_changed
            or ("severity_threshold" in fields and new_severity_threshold != existing["severity_threshold"])
        )
        should_reset = (payload.reset_counter is True) or criteria_changed

        cur.execute(
            """
            UPDATE drop_rules SET
                name = ?,
                source_pattern = ?,
                app_pattern = ?,
                message_pattern = ?,
                is_regex = ?,
                is_enabled = ?,
                severity_threshold = ?,
                pattern_template = ?
            WHERE id = ?
            """,
            (
                new_name,
                source_normalized,
                app_normalized,
                new_message,
                1 if new_is_regex else 0,
                1 if new_is_enabled else 0,
                new_severity_threshold,
                new_template,
                rule_id,
            ),
        )
        if should_reset:
            cur.execute("UPDATE drop_rules SET dropped_count = 0 WHERE id = ?", (rule_id,))
            live_count = 0
        else:
            live_count = existing["dropped_count"] + get_drop_filter().get_pending_count(rule_id)
        conn.commit()

        response = DropRuleResponse(
            id=rule_id,
            name=new_name,
            source_pattern=source_normalized,
            app_pattern=app_normalized,
            message_pattern=new_message,
            is_regex=new_is_regex,
            is_enabled=new_is_enabled,
            severity_threshold=new_severity_threshold,
            dropped_count=live_count,
            display_order=existing["display_order"] if "display_order" in existing.keys() else 0,
            created_at=str(existing["created_at"]),
            pattern_template=new_template,
        )
        add_newer_patterns(conn, [response])
        return response, should_reset

    result, counter_reset = await run_db_query(_update)
    if counter_reset:
        # Only clear the in-memory count once the stored reset has been committed
        get_drop_filter().reset_rule_count(rule_id)
    await asyncio.to_thread(get_drop_filter().reload_rules)
    return result


@router.delete("/{rule_id}", response_model=MessageResponse)
async def delete_drop_rule(
    rule_id: int,
    user: dict = Depends(get_current_user),
) -> MessageResponse:
    """Delete a drop rule and reload active rules cache."""
    def _delete(conn):
        cur = conn.cursor()
        cur.execute("SELECT id FROM drop_rules WHERE id = ?", (rule_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Drop rule not found.")
        cur.execute("DELETE FROM drop_rules WHERE id = ?", (rule_id,))
        conn.commit()

    await run_db_query(_delete)
    get_drop_filter().reset_rule_count(rule_id)
    await asyncio.to_thread(get_drop_filter().reload_rules)
    return MessageResponse(status="ok", detail=f"Rule {rule_id} deleted successfully.")


@router.post("/reset", response_model=MessageResponse)
async def reset_all_drop_rule_counters(user: dict = Depends(get_current_user)) -> MessageResponse:
    """Reset the dropped log counter of every drop rule."""
    def _reset(conn):
        count = conn.execute("UPDATE drop_rules SET dropped_count = 0").rowcount
        conn.commit()
        return count

    count = await run_db_query(_reset)
    # Only clear the in-memory counts once the stored reset has been committed
    get_drop_filter().reset_all_counts()
    return MessageResponse(status="ok", detail=f"Reset the counters of {count} drop {'rule' if count == 1 else 'rules'}.")


@router.post("/{rule_id}/reset", response_model=DropRuleResponse)
async def reset_drop_rule_counter(
    rule_id: int,
    user: dict = Depends(get_current_user),
) -> DropRuleResponse:
    """Reset the dropped log counter for a specific drop rule."""
    def _reset(conn):
        cur = conn.cursor()
        cur.execute(
            "SELECT id, name, source_pattern, app_pattern, message_pattern, is_regex, is_enabled, severity_threshold, display_order, "
            "created_at, pattern_template FROM drop_rules WHERE id = ?",
            (rule_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Drop rule not found.")
        cur.execute("UPDATE drop_rules SET dropped_count = 0 WHERE id = ?", (rule_id,))
        conn.commit()
        response = DropRuleResponse(
            id=row["id"],
            name=row["name"],
            source_pattern=row["source_pattern"],
            app_pattern=row["app_pattern"],
            message_pattern=row["message_pattern"],
            is_regex=bool(row["is_regex"]),
            is_enabled=bool(row["is_enabled"]),
            severity_threshold=row["severity_threshold"],
            dropped_count=0,
            display_order=row["display_order"] if "display_order" in row.keys() else 0,
            created_at=str(row["created_at"]),
            pattern_template=row["pattern_template"],
        )
        add_newer_patterns(conn, [response])
        return response

    result = await run_db_query(_reset)
    get_drop_filter().reset_rule_count(rule_id)
    return result


@router.post("/test", response_model=DropRuleTestResponse)
async def test_drop_rule(
    payload: DropRuleTestRequest,
    user: dict = Depends(get_current_user),
) -> DropRuleTestResponse:
    """
    Dry-run test of candidate drop rule criteria against sample log inputs.
    Does not modify database records or increment counters.
    """
    msg_pat = payload.message_pattern.strip() if payload.message_pattern else "*"
    compiled_re = None
    if payload.is_regex and msg_pat != "*":
        is_safe, err = check_regex_safety(msg_pat)
        if not is_safe:
            return DropRuleTestResponse(matched=False, error=err)
        compiled_re = compile_user_pattern(msg_pat, re.IGNORECASE)

    rule = CompiledDropRule(
        id=0,
        source_pattern=normalize_pattern_list(payload.source_pattern),
        app_pattern=normalize_pattern_list(payload.app_pattern),
        message_pattern=msg_pat,
        is_regex=payload.is_regex,
        is_enabled=True,
        severity_threshold=payload.severity_threshold,
        compiled_regex=compiled_re,
    )

    matched = rule.matches(
        source_alias=payload.sample_source,
        source_ip=payload.sample_source,
        app_name=payload.sample_app,
        message=payload.sample_message,
        severity=payload.sample_severity,
    )
    return DropRuleTestResponse(matched=matched, error=None)


@router.post("/preview", response_model=RulePreviewResponse)
async def preview_drop_rule(
    payload: DropRulePreviewRequest,
    user: dict = Depends(get_current_user),
) -> RulePreviewResponse:
    """
    How many stored logs of the last 24 hours the drop rule would have dropped, with the newest
    few, checked with the drop rule matcher and stopping at a row and time cap. Logs that drop
    rules already discarded were never stored, so they are not counted.
    """
    msg_pat = payload.message_pattern.strip() if payload.message_pattern else "*"
    compiled_re = None
    if payload.is_regex and msg_pat != "*":
        is_safe, err = check_regex_safety(msg_pat)
        if not is_safe:
            return RulePreviewResponse(error=err)
        compiled_re = compile_user_pattern(msg_pat, re.IGNORECASE)

    rule = CompiledDropRule(
        id=0,
        source_pattern=normalize_pattern_list(payload.source_pattern),
        app_pattern=normalize_pattern_list(payload.app_pattern),
        message_pattern=msg_pat,
        is_regex=payload.is_regex,
        is_enabled=True,
        severity_threshold=payload.severity_threshold,
        compiled_regex=compiled_re,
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


# ---------------------------------------------------------------------------
# Drop Rule Presets
# ---------------------------------------------------------------------------

@router.get("/presets", response_model=list[DropPresetResponse])
async def list_drop_presets(user: dict = Depends(get_current_user)) -> list[DropPresetResponse]:
    """Retrieve all available 1-click drop rule presets."""
    presets = get_drop_presets()
    return [DropPresetResponse(**p) for p in presets]


@router.post("/presets/{preset_id}/install", response_model=DropRuleResponse, status_code=status.HTTP_201_CREATED)
async def install_drop_preset(
    preset_id: str,
    user: dict = Depends(get_current_user),
) -> DropRuleResponse:
    """1-click install of a predefined drop rule preset into active drop rules."""
    preset = get_drop_preset_by_id(preset_id)
    if not preset:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Drop preset '{preset_id}' not found.",
        )

    msg = preset.get("message_pattern") or "*"
    if preset.get("is_regex") and msg != "*":
        validate_regex_pattern(msg)

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    rule = {
        "name": preset.get("name") or "Drop Rule",
        "source_pattern": preset.get("source_pattern"),
        "app_pattern": preset.get("app_pattern"),
        "message_pattern": msg,
        "is_regex": bool(preset.get("is_regex")),
        "is_enabled": True,
        "severity_threshold": preset.get("severity_threshold"),
    }

    def _insert(conn):
        rule_id, display_order = _insert_drop_rule(conn, rule, now_iso)
        conn.commit()
        return rule_id, display_order

    rule_id, display_order = await run_db_query(_insert)
    await asyncio.to_thread(get_drop_filter().reload_rules)
    return _new_drop_rule_response(rule, rule_id, display_order, now_iso)
