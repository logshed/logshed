"""
Keep rules and views pointing at a host when its alias is renamed or deleted.

Stored logs are rewritten to a host's new alias, or back to its IP when a syslog host alias is
deleted (`_batch_update_log_aliases`, `_batch_update_docker_aliases`), and new logs carry that name
from the start. Drop rules, alert rules' host filters, active maintenance sessions and saved views
store the name they were given, so afterwards they would silently stop matching the host.
`follow_alias_rename` moves the ones that name the host by its exact old alias (letter case and
surrounding spaces ignored, as the matching does) to the new name; in a comma-separated host list,
only that entry changes.
Wildcard patterns are left alone, and so is everything when another host still has the old alias,
because the old name still matches that host.
"""

import asyncio
import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from fastapi import BackgroundTasks

from app.api.deps import run_db_query
from app.core.pipeline import wait_for_received_logs
from app.core.rule_index import exact_match_key
from app.core.utils import load_taken_host_names, normalize_pattern_list, split_pattern_list
from app.services import log_store
from app.services.alert_evaluator import get_alert_evaluator
from app.services.drop_filter import get_drop_filter
from app.services.severity_rules import get_severity_filter
from app.services.maintenance_service import refresh_maintenance_cache
from app.services.system_settings import put_setting

logger = logging.getLogger(__name__)


@dataclass
class AliasRenameResult:
    drop_rules: int = 0
    severity_rules: int = 0
    alert_rules: int = 0
    maintenance_sessions: int = 0
    maintenance_schedules: int = 0
    saved_views: int = 0


def follow_reported_names(
    conn: sqlite3.Connection,
    *,
    taken: Optional[str] = None,
    freed: Optional[str] = None,
    aliased_ips: Sequence[str] = (),
    unaliased_ips: Sequence[str] = (),
    skip_names: Sequence[str] = (),
) -> None:
    """
    Keep the host names syslog senders reported in step after a host alias or Docker host
    change: aliased_ips got a configured alias (their reported names are hidden), unaliased_ips
    lost theirs (they are shown again where no configured host uses them), a configured
    host now uses taken (other senders' rows showing it go back to their address), and freed is
    no longer used (unless another configured host still uses it, rows that reported it show it
    again). skip_names: hosts named by a client certificate, whose rows from unaliased_ips keep
    their name (log_store.show_reported_hosts). Runs as a background task: it can read every day file.
    """
    for ip in aliased_ips:
        log_store.hide_reported_hosts(conn, ip)
    if taken:
        # The aliased addresses' rows are hidden already, so keeping one of them out is enough
        log_store.withdraw_reported_name(conn, taken, keep_ip=aliased_ips[0] if aliased_ips else None)
    for ip in unaliased_ips:
        log_store.show_reported_hosts(conn, ip, skip_names=skip_names)
    if freed and (not taken or freed.lower() != taken.lower()) and freed.lower() not in load_taken_host_names(conn):
        log_store.restore_reported_name(conn, freed)


def alias_in_use(
    conn: sqlite3.Connection,
    alias: str,
    except_host_id: Optional[int] = None,
    except_endpoint_id: Optional[int] = None,
) -> bool:
    """True when a syslog host alias or Docker host alias other than the one named equals alias (any case)."""
    key = exact_match_key(alias)
    if key is None:
        return False
    syslog = conn.execute(
        "SELECT 1 FROM syslog_hosts WHERE lower(trim(alias)) = ? AND id IS NOT ? LIMIT 1",
        (key, except_host_id),
    ).fetchone()
    if syslog:
        return True
    docker = conn.execute(
        "SELECT 1 FROM docker_endpoints WHERE lower(trim(source_alias)) = ? AND id IS NOT ? LIMIT 1",
        (key, except_endpoint_id),
    ).fetchone()
    return docker is not None


def _rename_in_list(values: list[Any], old_key: str, new_alias: str) -> Optional[list[Any]]:
    """values with the old alias replaced and duplicates removed, or None when it was not there."""
    if not any(isinstance(v, str) and exact_match_key(v) == old_key for v in values):
        return None
    renamed: list[Any] = []
    for v in values:
        if isinstance(v, str) and exact_match_key(v) == old_key:
            v = new_alias
        if v not in renamed:
            renamed.append(v)
    return renamed


def _rename_in_pattern_list(pattern_list: str, old_key: str, new_alias: str) -> Optional[str]:
    """A rule's host list with the old alias replaced (duplicates removed, any case), or None when absent."""
    parts = split_pattern_list(pattern_list)
    if not any(exact_match_key(p) == old_key for p in parts):
        return None
    return normalize_pattern_list(", ".join(new_alias if exact_match_key(p) == old_key else p for p in parts))


def _rename_in_view(params: dict[str, Any], old_key: str, new_alias: str) -> bool:
    """Rename the host in a saved view's sources and exclude_sources lists and source field (comma separated). True when changed."""
    changed = False
    for key in ("sources", "exclude_sources"):
        listed = params.get(key)
        if isinstance(listed, list):
            renamed = _rename_in_list(listed, old_key, new_alias)
            if renamed is not None:
                params[key] = renamed
                changed = True
    source = params.get("source")
    if isinstance(source, str):
        renamed = _rename_in_list(source.split(","), old_key, new_alias)
        if renamed is not None:
            params["source"] = ",".join(renamed)
            changed = True
    return changed


def _rename_in_schedules(conn: sqlite3.Connection, old_key: str, new_alias: str) -> int:
    """
    Point maintenance schedules whose target host is exactly the old alias at the new one, in the
    stored JSON (inside the caller's transaction). Returns how many changed.
    """
    row = conn.execute("SELECT value FROM system_settings WHERE key = 'maintenance_schedules'").fetchone()
    try:
        schedules = json.loads(row[0]) if row and row[0] else []
    except (TypeError, ValueError):
        return 0
    if not isinstance(schedules, list):
        return 0
    changed = 0
    for sched in schedules:
        if isinstance(sched, dict) and isinstance(sched.get("target_host"), str) and exact_match_key(sched["target_host"]) == old_key:
            sched["target_host"] = new_alias
            changed += 1
    if changed:
        put_setting(conn, "maintenance_schedules", json.dumps(schedules))
    return changed


def _rename_in_source_patterns(conn: sqlite3.Connection, table: str, old_key: str, new_alias: str) -> int:
    """Point the source_pattern lists of a rule table that name old_alias exactly at new_alias; returns how many changed."""
    updates = []
    for rule_id, pattern_list in conn.execute(f"SELECT id, source_pattern FROM {table} WHERE source_pattern IS NOT NULL"):
        renamed = _rename_in_pattern_list(pattern_list, old_key, new_alias)
        if renamed is not None:
            updates.append((renamed, rule_id))
    conn.executemany(f"UPDATE {table} SET source_pattern = ? WHERE id = ?", updates)
    return len(updates)


def follow_alias_rename(conn: sqlite3.Connection, old_alias: str, new_alias: str) -> AliasRenameResult:
    """
    Point drop rules, severity rules, alert rules, active maintenance sessions, maintenance schedules and saved views that name old_alias exactly at
    new_alias, inside the caller's transaction (the caller commits, then calls
    reload_after_alias_rename). The caller checks first that no other host still has old_alias.
    """
    result = AliasRenameResult()
    old_key = exact_match_key(old_alias)
    new_alias = new_alias.strip()
    if old_key is None or not new_alias or old_alias.strip() == new_alias:
        return result

    result.drop_rules = _rename_in_source_patterns(conn, "drop_rules", old_key, new_alias)
    result.severity_rules = _rename_in_source_patterns(conn, "severity_rules", old_key, new_alias)

    alert_updates = []
    for rule_id, pattern_list in conn.execute(
        "SELECT id, filter_host FROM alert_rules WHERE filter_host IS NOT NULL"
    ):
        renamed = _rename_in_pattern_list(pattern_list, old_key, new_alias)
        if renamed is not None:
            alert_updates.append((renamed, rule_id))
    conn.executemany("UPDATE alert_rules SET filter_host = ? WHERE id = ?", alert_updates)
    result.alert_rules = len(alert_updates)

    session_ids = [
        r[0]
        for r in conn.execute(
            "SELECT id, target_host FROM maintenance_sessions WHERE is_active = 1 AND target_host IS NOT NULL"
        )
        if exact_match_key(r[1]) == old_key
    ]
    conn.executemany(
        "UPDATE maintenance_sessions SET target_host = ? WHERE id = ?", [(new_alias, i) for i in session_ids]
    )
    result.maintenance_sessions = len(session_ids)
    result.maintenance_schedules = _rename_in_schedules(conn, old_key, new_alias)

    view_updates = []
    for view_id, raw in conn.execute("SELECT id, query_params FROM saved_views"):
        try:
            params = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(params, dict) and _rename_in_view(params, old_key, new_alias):
            view_updates.append((json.dumps(params), view_id))
    conn.executemany("UPDATE saved_views SET query_params = ? WHERE id = ?", view_updates)
    result.saved_views = len(view_updates)
    # Patterns follow when the stored logs are relabelled (log_store.relabel_host mines their days again)
    return result


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


# Held for the wait and the rename: two quick changes to one host rename its logs in the order they
# were saved, so the last name saved is the one that stays
_rename_lock = asyncio.Lock()
# When the last wait for received logs began (monotonic)
_last_wait_started = float("-inf")


def schedule_stored_rename(background_tasks: BackgroundTasks, rename: Callable[[sqlite3.Connection], None]) -> None:
    """
    After the response, run rename on the stored logs, once the logs received until now are stored
    too: they carry the old name, and rename changes only the rows it finds. Call it once the
    alias caches are reloaded.
    """
    background_tasks.add_task(_rename_stored_logs, rename, time.monotonic())


async def _rename_stored_logs(rename: Callable[[sqlite3.Connection], None], scheduled_at: float) -> None:
    global _last_wait_started
    from app.main import get_assembler

    async with _rename_lock:
        # A wait begun since then covered the same logs (a configuration import schedules every
        # host before the first runs), so a busy database holds up an import once, not per host
        if _last_wait_started < scheduled_at:
            _last_wait_started = time.monotonic()
            if not await wait_for_received_logs(get_assembler()):
                logger.warning(
                    "Logs received before the last change to host names are not stored yet, so some may keep an earlier name"
                )
        await run_db_query(rename)


async def reload_after_alias_rename(result: Optional[AliasRenameResult]) -> None:
    """After the commit: apply the moved rules and sessions to the next log, and log what moved."""
    if result is None:
        return
    if result.drop_rules:
        await asyncio.to_thread(get_drop_filter().reload_rules)
    if result.severity_rules:
        await asyncio.to_thread(get_severity_filter().reload_rules)
    if result.alert_rules:
        await asyncio.to_thread(get_alert_evaluator().reload_rules)
    if result.maintenance_sessions or result.maintenance_schedules:
        await run_db_query(refresh_maintenance_cache)
    if (
        result.drop_rules or result.severity_rules or result.alert_rules or result.maintenance_sessions
        or result.maintenance_schedules or result.saved_views
    ):
        logger.info(
            "Host alias changed: %s, %s, %s, %s, %s and %s now use the new name",
            _plural(result.drop_rules, "drop rule"),
            _plural(result.severity_rules, "severity rule"),
            _plural(result.alert_rules, "alert rule"),
            _plural(result.maintenance_sessions, "maintenance session"),
            _plural(result.maintenance_schedules, "maintenance schedule"),
            _plural(result.saved_views, "saved view"),
        )
