"""
Finds the pattern that took over from an old one after LogShed changed how it stores a line.

Since 2.0.0 a container line that starts with its own timestamp is stored without that timestamp,
the level after it and the process ids. Logs stored before keep their old text, so their pattern
("[info] [Jobs]: Starting <*>") stays in the Patterns view while new logs count in another one
("[Jobs]: Starting <*>"), and a drop rule made from the old pattern matches nothing that arrives.

Nothing is stored about this: it is worked out when patterns or drop rules are read. The old
pattern's sample line goes through today's header stripping (core/log_formats.py), and the pattern
that the result fits, of the same app, is the newer one when its first log came after the old
pattern's last. An app that still writes both forms, or whose lines are still stored with the
level, has no such pattern.
"""

import json
import logging
import sqlite3
from typing import Iterable, Optional

from app.core.day_files import iso_to_us
from app.core.log_formats import strip_message_header
from app.core.pattern_miner import WILD_MULTI, template_fits, tokenize_message
from app.core.utils import compile_wildcard_list, split_pattern_list, wildcard_text_key
from app.models import DropRuleResponse, NewerPattern
from app.services.pattern_membership import matcher_for

logger = logging.getLogger(__name__)

# Most old logs were stored without their timestamp but with the level, which is only taken off after one
_TIMESTAMP = "2026-01-01T00:00:00Z "


def _stored_now(text: str) -> Optional[list[str]]:
    """The words of an old line as it is stored today, or None when it is stored as it was."""
    # As it is first: a few formats (Jellyfin's "[11:13:48] [INF] [42]", Nest's) kept their time too
    for line in (text, _TIMESTAMP + text):
        body, severity = strip_message_header(line)
        if severity is not None:
            return tokenize_message(body)
    return None


def _compare(template: str, line: str, words: list[str], newer: str) -> tuple[str, bool]:
    """
    The words an old template has before the newer one's, and whether the newer one also covers lines
    the old one did not. line is the old pattern's sample, and words that line as stored today; when
    more than its start changed (a Spring Boot line), the two cannot be compared: "" and False.
    """
    old_words = tokenize_message(line)
    extra = len(old_words) - len(words)
    old = template.split(" ")
    if extra <= 0 or old_words[extra:] != words or WILD_MULTI in old[:extra]:
        return "", False
    return " ".join(old[:extra]), not template_fits(old[extra:], newer.split(" "))


def find_newer_pattern(
    conn: sqlite3.Connection, app_name: str, template: str, sample_message: str, last_seen: Optional[str]
) -> Optional[NewerPattern]:
    """
    The pattern that new logs of an old pattern count in, or None when the old one is still current
    or no log has come since. Without a sample (its log was deleted) the template's own text stands
    in for it; last_seen is None when the old pattern itself is gone.
    """
    line = sample_message or template
    words = _stored_now(line)
    if not words:
        return None
    node = matcher_for(conn, app_name).miner.best_match(app_name, words)
    # The miner also puts a line in a pattern that is only similar; that one has not seen this line
    if node is None or not template_fits(node.tokens, words):
        return None
    row = conn.execute(
        "SELECT template, sample_message, first_seen FROM log_patterns WHERE id = ?", (node.pattern_id,)
    ).fetchone()
    if row is None or row[0] == template:
        return None
    if last_seen is not None and iso_to_us(str(row[2])) <= iso_to_us(last_seen):
        return None
    newer = str(row[0])
    removed, wider = _compare(template, line, words, newer)
    return NewerPattern(
        id=node.pattern_id, template=newer, sample_message=str(row[1] or ""), removed=removed, wider=wider
    )


def _widened_since(conn: sqlite3.Connection, app: str, template: str) -> Optional[tuple[str, str, str]]:
    """The template, sample and last log time of the pattern a rule's template has become part of."""
    words = template.split(" ")
    node = matcher_for(conn, app).miner.best_match(app, words)
    if node is None or not template_fits(node.tokens, words):
        return None
    row = conn.execute(
        "SELECT template, sample_message, last_seen FROM log_patterns WHERE id = ?", (node.pattern_id,)
    ).fetchone()
    return (str(row[0]), str(row[1] or ""), str(row[2])) if row else None


def _newer_for_rule(
    conn: sqlite3.Connection, rule: DropRuleResponse, exact: list[tuple[str, str, str]], apps: list[str]
) -> list[tuple[str, NewerPattern]]:
    """
    Each app of a rule whose pattern gets no new logs, with its newer pattern; empty when an app may
    still log the old form. exact: the app, sample and last log time of each stored pattern with the
    rule's template; apps: every app with patterns.
    """
    template = rule.pattern_template or ""
    app_matches = compile_wildcard_list(rule.app_pattern)

    def covered(app: str) -> bool:
        return app_matches is None or app_matches(wildcard_text_key(app) or "")

    old = [(app, template, sample, last_seen) for app, sample, last_seen in exact if covered(app)]
    if app_matches is not None:
        have = {row[0] for row in old}
        for app in apps:
            if app not in have and covered(app):
                widened = _widened_since(conn, app, template)
                if widened is not None:
                    old.append((app, *widened))
    found = []
    for app, old_template, sample, last_seen in old:
        newer = find_newer_pattern(conn, app, old_template, sample, last_seen)
        if newer is None:
            return []
        found.append((app, newer))
    if old or app_matches is None:
        # A rule that names no app, and whose old pattern is gone, has nowhere to look
        return found
    for app in apps:
        if covered(app):
            newer = find_newer_pattern(conn, app, template, "", None)
            if newer is not None:
                found.append((app, newer))
    return found


def _host_set(pattern_list: Optional[str]) -> frozenset[str]:
    return frozenset(p.lower() for p in split_pattern_list(pattern_list))


def _covering_rule(
    conn: sqlite3.Connection, rule: DropRuleResponse, found: list[tuple[str, NewerPattern]]
) -> Optional[int]:
    """
    An enabled rule that drops everything this one would after an update: made from the newer pattern,
    for every app of it, and with no host or severity limit that this rule does not have too.
    """
    template = found[0][1].template
    if any(newer.template != template for _, newer in found):
        return None
    for other_id, apps, hosts, severity in conn.execute(
        "SELECT id, app_pattern, source_pattern, severity_threshold FROM drop_rules "
        "WHERE pattern_template = ? AND is_enabled = 1 AND id != ? ORDER BY display_order ASC, id ASC",
        (template, rule.id),
    ).fetchall():
        if _host_set(hosts) and _host_set(hosts) != _host_set(rule.source_pattern):
            continue
        if severity is not None and severity != rule.severity_threshold:
            continue
        app_matches = compile_wildcard_list(apps)
        if app_matches is None or all(app_matches(wildcard_text_key(app) or "") for app, _ in found):
            return int(other_id)
    return None


def _add(conn: sqlite3.Connection, rules: Iterable[DropRuleResponse]) -> None:
    suspects = [r for r in rules if r.pattern_template and r.dropped_count == 0]
    if not suspects:
        return
    # One pass over the patterns for all the rules: they have no index by template
    stored: dict[str, list[tuple[str, str, str]]] = {str(r.pattern_template): [] for r in suspects}
    for template, app, sample, last_seen in conn.execute(
        "SELECT template, app_name, sample_message, last_seen FROM log_patterns "
        "WHERE is_overflow = 0 AND template IN (SELECT value FROM json_each(?)) ORDER BY id ASC",
        (json.dumps(list(stored)),),
    ).fetchall():
        stored[str(template)].append((str(app), str(sample or ""), str(last_seen)))
    apps = [str(r[0]) for r in conn.execute("SELECT DISTINCT app_name FROM log_patterns ORDER BY app_name")]
    for rule in suspects:
        found = _newer_for_rule(conn, rule, stored[str(rule.pattern_template)], apps)
        if found:
            rule.newer_pattern = found[0][1]
            rule.newer_pattern_rule_id = _covering_rule(conn, rule, found)


def add_newer_patterns(conn: sqlite3.Connection, rules: Iterable[DropRuleResponse]) -> None:
    """
    Fill in newer_pattern, and the enabled rule that already covers it, on the rules that can match
    no new log. A rule that has dropped a log works, whatever its pattern looks like. An error here
    only loses the notice: the rules themselves are read, or already saved.
    """
    try:
        _add(conn, rules)
    except Exception as exc:
        logger.warning("Could not check drop rules for newer patterns: %s", exc)
