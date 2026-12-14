"""
SQL filters on log_pattern_buckets (alias b) joined with log_patterns (alias p): the Console's time
range, hosts, apps, severity and search text, read against patterns. Shared by the Patterns list
and the pattern volume chart.
"""

import re
from typing import Optional

from app.core.day_files import iso_to_us
from app.services.log_query import LogFilter
from app.services.pattern_worker import SLOTS_PER_HOUR, slot_of


def build_bucket_filters(
    log_filter: LogFilter,
    expanded_sources: Optional[list[str]] = None,
    hourly_days: Optional[list[int]] = None,
    expanded_excluded_sources: Optional[list[str]] = None,
) -> tuple[list[str], list[object]]:
    """
    Build WHERE clauses and params for log_pattern_buckets (alias b) joined with log_patterns (alias p).
    hourly_days: the days (days since 1970) whose buckets are whole hours, where a from time inside
    an hour takes that hour's bucket.
    """
    clauses: list[str] = []
    params: list[object] = []

    if log_filter.from_ts:
        from_slot = slot_of(iso_to_us(log_filter.from_ts))
        hour_start = from_slot - from_slot % SLOTS_PER_HOUR
        if hour_start != from_slot and hourly_days:
            clauses.append(f"(b.slot >= ? OR (b.slot >= ? AND b.day IN ({','.join('?' * len(hourly_days))})))")
            params.extend([from_slot, hour_start, *hourly_days])
        else:
            clauses.append("b.slot >= ?")
            params.append(from_slot)
    if log_filter.to_ts:
        clauses.append("b.slot <= ?")
        params.append(slot_of(iso_to_us(log_filter.to_ts)))
    if log_filter.sources:
        # A host name, or the address of syslog and ingest rows, as the Logs search matches
        names = expanded_sources if expanded_sources is not None else list(log_filter.sources)
        clauses.append(
            f"b.source_id IN (SELECT id FROM pattern_sources WHERE name IN ({','.join('?' * len(names))})"
            f" OR source_ip IN ({','.join('?' * len(log_filter.sources))}))"
        )
        params.extend([*names, *log_filter.sources])
    if log_filter.apps:
        placeholders = ",".join("?" * len(log_filter.apps))
        clauses.append(f"p.app_name IN ({placeholders})")
        params.extend(log_filter.apps)
    if log_filter.exclude_sources:
        names = expanded_excluded_sources if expanded_excluded_sources is not None else list(log_filter.exclude_sources)
        clauses.append(
            f"b.source_id NOT IN (SELECT id FROM pattern_sources WHERE name IN ({','.join('?' * len(names))})"
            f" OR source_ip IN ({','.join('?' * len(log_filter.exclude_sources))}))"
        )
        params.extend([*names, *log_filter.exclude_sources])
    if log_filter.exclude_apps:
        placeholders = ",".join("?" * len(log_filter.exclude_apps))
        clauses.append(f"p.app_name NOT IN ({placeholders})")
        params.extend(log_filter.exclude_apps)
    if log_filter.severity_max is not None:
        clauses.append("b.severity <= ?")
        params.append(log_filter.severity_max)
    if log_filter.query:
        search_clauses, search_params = search_query_clauses(log_filter.query)
        clauses.extend(search_clauses)
        params.extend(search_params)

    return clauses, params


# The search bar's column filters, by the part of a pattern they match (as in the Logs search)
_SEARCH_COLUMNS = {
    "app": "app", "app_name": "app",
    "host": "host", "source": "host", "source_alias": "host",
    "msg": "text", "message": "text",
}
_SEARCH_TOKEN = re.compile(r'"[^"]*"?|\'[^\']*\'?|[A-Za-z_]+:(?:"[^"]*"?|[^\s()]*)|[()]|[^\s()]+')


def _like(value: str) -> str:
    """A LIKE pattern for value anywhere in the text, its own % and _ taken literally (ESCAPE '\\')."""
    escaped = value.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _term_clause(column: str, value: str) -> tuple[str, list[object]]:
    like = _like(value)
    if column == "app":
        return "LOWER(p.app_name) LIKE ? ESCAPE '\\'", [like]
    if column == "host":
        return (
            # An address is matched whole, as the Logs search does: 10.0.0.1 is not part of 10.0.0.10
            "b.source_id IN (SELECT id FROM pattern_sources WHERE LOWER(name) LIKE ? ESCAPE '\\'"
            " OR source_ip = ?)",
            [like, value],
        )
    if column == "text":
        return "LOWER(p.template) LIKE ? ESCAPE '\\'", [like]
    return "(LOWER(p.template) LIKE ? ESCAPE '\\' OR LOWER(p.app_name) LIKE ? ESCAPE '\\')", [like, like]


def search_query_clauses(query: str) -> tuple[list[str], list[object]]:
    """
    WHERE clauses for the shared search bar's text, read against patterns rather than log lines.
    A word or "phrase" matches the template text (or the app name), app: host: and msg: (and their
    long forms) match the app, a host name or address seen with the pattern, or the template;
    NOT before a term leaves its matches out, and OR joins the terms either side. A trailing * and
    brackets are dropped: every term is already matched anywhere in the text. Variable parts
    (numbers, addresses) are masked in templates, so a value there finds nothing.
    """
    groups: list[list[tuple[str, list[object]]]] = []
    negate = join_next = False
    for token in _SEARCH_TOKEN.findall(query):
        upper = token.upper()
        if token in ("(", ")") or upper in ("AND", "NEAR"):
            continue
        if upper == "NOT":
            negate = True
            continue
        if upper == "OR":
            join_next = bool(groups)
            continue
        column = ""
        if ":" in token and not token.startswith(('"', "'")):
            name, value = token.split(":", 1)
            column = _SEARCH_COLUMNS.get(name.lower(), "")
            if column:
                token = value
        value = token.strip("\"'").rstrip("*").strip()
        if not value:
            negate = join_next = False
            continue
        clause, clause_params = _term_clause(column, value)
        if negate:
            clause = f"NOT ({clause})"
        if join_next:
            groups[-1].append((clause, clause_params))
        else:
            groups.append([(clause, clause_params)])
        negate = join_next = False
    clauses: list[str] = []
    params: list[object] = []
    for group in groups:
        clauses.append("(" + " OR ".join(c for c, _ in group) + ")" if len(group) > 1 else group[0][0])
        for _, clause_params in group:
            params.extend(clause_params)
    return clauses, params
