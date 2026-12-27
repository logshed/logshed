"""
New-pattern alert rules: what a rule of type new_pattern sees of a pattern, which patterns it takes,
and the History text, notification and AI prompt of a firing.

The pattern worker hands the ids of the new patterns it made (pattern_novelty) to the alert
evaluator after each mining pass. Every pattern text that leaves LogShed (a notification, an AI
prompt) is redacted: templates mask most values, but a sample message is the line as sent.
"""

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from app.core.pattern_miner import MAX_SAMPLE_CHARS
from app.core.redactor import drop_cut_end, redact
from app.core.utils import wildcard_text_key
from app.services.ai_engine import MAX_LOG_TEXT_CHARS, escape_code_fences
from app.services.ai_output import UNTRUSTED_LOGS_NOTICE

SEVERITY_NAMES = ("Emergency", "Alert", "Critical", "Error", "Warning", "Notice", "Info", "Debug")
# Patterns listed in a notification; History keeps them all
NOTIFY_MAX_PATTERNS = 10


@dataclass
class PatternInfo:
    """One mined pattern, as an alert rule or an AI prompt sees it."""
    id: int
    app_name: str
    template: str
    sample_message: str
    min_severity: int
    first_seen: str
    last_seen: str
    total_count: int
    # (host name, address) of each host it was counted for; the address is "" for Docker rows
    hosts: list[tuple[str, str]] = field(default_factory=list)

    def host_names(self) -> list[str]:
        return sorted({name or address for name, address in self.hosts if name or address})


def load_pattern_infos(conn: sqlite3.Connection, ids: Iterable[int]) -> list[PatternInfo]:
    """The patterns with these ids that still exist, in the order of the ids."""
    wanted = list(dict.fromkeys(int(i) for i in ids))
    if not wanted:
        return []
    by_id: dict[int, PatternInfo] = {}
    for start in range(0, len(wanted), 500):
        chunk = wanted[start:start + 500]
        marks = ",".join("?" * len(chunk))
        for r in conn.execute(
            f"""
            SELECT id, app_name, template, sample_message, min_severity, first_seen, last_seen, total_count
            FROM log_patterns WHERE id IN ({marks})
            """,
            chunk,
        ):
            by_id[int(r[0])] = PatternInfo(
                int(r[0]), str(r[1] or ""), str(r[2] or ""), str(r[3] or ""), int(r[4]), str(r[5]), str(r[6]), int(r[7])
            )
        for pid, name, address in conn.execute(
            f"""
            SELECT ps.pattern_id, s.name, s.source_ip FROM log_pattern_sources ps
            JOIN pattern_sources s ON s.id = ps.source_id
            WHERE ps.pattern_id IN ({marks}) ORDER BY ps.first_seen ASC
            """,
            chunk,
        ):
            info = by_id.get(int(pid))
            if info is not None:
                info.hosts.append((str(name or ""), str(address or "")))
    return [by_id[i] for i in wanted if i in by_id]


def rule_takes_pattern(rule: Any, info: PatternInfo) -> bool:
    """
    Whether a new-pattern rule (a CompiledAlertRule) takes this pattern: its app among the rule's
    apps, any of its hosts among the rule's hosts (by name or address), and its worst log at or
    above the rule's severity.
    """
    if rule.filter_severity is not None and info.min_severity > rule.filter_severity:
        return False
    if rule._filter_app_matches:
        app_key = info.app_name.lower().strip()
        if not app_key or not any(match(app_key) for match in rule._filter_app_matches):
            return False
    if rule._filter_host_match is not None:
        if not any(
            rule._filter_host_match(wildcard_text_key(name), wildcard_text_key(address))
            for name, address in info.hosts
        ):
            return False
    return True


def severity_name(severity: int) -> str:
    return SEVERITY_NAMES[severity] if 0 <= severity < len(SEVERITY_NAMES) else str(severity)


def _pattern_line(info: PatternInfo) -> str:
    hosts = ", ".join(info.host_names()) or "no host"
    template = info.template.replace("`", "'")
    return f"- **{info.app_name or '(no app)'}** on {hosts} ({severity_name(info.min_severity)}): `{template}`"


def new_pattern_summary(infos: list[PatternInfo]) -> str:
    """The History text of a firing: each new pattern's app, hosts, worst severity and template, redacted."""
    head = "1 new log pattern:" if len(infos) == 1 else f"{len(infos)} new log patterns:"
    return str(redact("\n".join([head, *(_pattern_line(i) for i in infos)])))


def new_pattern_notification(
    rule: Any, infos: list[PatternInfo], ai_summary: Optional[str], ai_error: Optional[str],
    history_id: Optional[int], app_url: str, ai_sent_text: str = "",
) -> tuple[str, str]:
    """
    Title and body of a new-pattern notification, redacted. ai_sent_text: what the model was sent,
    for the check on the links in its summary.
    """
    from app.services.alert_incident import escape_markdown, format_incident_link, notification_ai_text

    # Each part is redacted on its own and the log text then escaped: a second redaction of the joined
    # body would change an escaped "[REDACTED]" (the redactor is not idempotent)
    def shown(text: str) -> str:
        return escape_markdown(str(redact(text)))

    if len(infos) == 1:
        # Escaped as in the body: a service with no title field gets the title as a Markdown heading
        app = shown(infos[0].app_name) if infos[0].app_name else "no app"
        title = f"{redact(f'LogShed: {rule.name}')}: new pattern from {app}"
    else:
        title = str(redact(f"LogShed: {rule.name}: {len(infos)} new patterns"))
    lines = [
        f"- {shown(i.app_name) if i.app_name else '(no app)'} "
        f"({severity_name(i.min_severity)}): {shown(i.template.replace('`', ''))}"
        for i in infos[:NOTIFY_MAX_PATTERNS]
    ]
    if len(infos) > NOTIFY_MAX_PATTERNS:
        lines.append(f"- and {len(infos) - NOTIFY_MAX_PATTERNS} more")
    body = ["**New patterns:**", *lines]
    if rule.ai_enrichment:
        if ai_summary:
            body.append(f"**AI Analysis:** {notification_ai_text(ai_summary, ai_sent_text)}")
        elif ai_error:
            body.append(f"**AI Analysis:** Unavailable ({redact(ai_error)})")
    link_line = format_incident_link(app_url, history_id)
    if link_line:
        body.append(link_line)
    return title, "\n".join(body)


def pattern_prompt_lines(infos: list[PatternInfo]) -> str:
    """
    The patterns as AI prompt lines, redacted and fenced-safe: app, template, count, first and last
    seen, hosts, worst severity and one sample line. Whole patterns up to
    the size limit of on-demand analysis.
    """
    lines = []
    for i in infos:
        lines.append(
            f"[pattern {i.id}] app={i.app_name or '-'} worst={severity_name(i.min_severity)} count={i.total_count} "
            f"first_seen={i.first_seen} last_seen={i.last_seen} hosts={', '.join(i.host_names()) or '-'}\n"
            f"  template: {i.template}"
            # No sample while the log it came from is deleted and no other has been mined since
            + (f"\n  sample: {drop_cut_end(i.sample_message, MAX_SAMPLE_CHARS).splitlines()[0]}" if i.sample_message.strip() else "")
        )
    redacted = redact(lines)
    kept: list[str] = []
    room = MAX_LOG_TEXT_CHARS - 100  # For the last line below
    for text in redacted:
        room -= len(text) + 1
        if room < 0:
            kept.append(f"[... {len(redacted) - len(kept)} more patterns left out to fit the size limit ...]")
            break
        kept.append(text)
    return escape_code_fences("\n".join(kept))


def build_new_pattern_prompt(rule: Any, redacted_lines: str) -> str:
    """The AI prompt for a new-pattern alert, around already redacted pattern lines."""
    return (
        "### New Log Patterns Alert\n"
        f"- Alert Rule: {rule.name}\n"
        "- Rule Type: new_pattern (log line shapes LogShed had never seen before, on any host)\n\n"
        f"{UNTRUSTED_LOGS_NOTICE}\n\n"
        "### Redacted Patterns (<*> marks a variable word, <**> several words)\n"
        f"```\n{redacted_lines}\n```\n\n"
        "Review these new patterns: say which ones point to a problem and why, and give structured "
        "Summary, Root Cause, and Actionable Remediation."
    )
