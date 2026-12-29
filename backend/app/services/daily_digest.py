"""
Daily Digest Service and Background Worker for LogShed.

A morning roll-up of what changed in the last 24 hours:
- sources past their quiet window (the quiet-source rules' list, as in the system metrics)
- error patterns first seen in the window (new patterns with an error or worse log)
- alerts fired, by rule
- maintenance windows that ran
When none of the first three has anything, one all-clear line says so. Total logs and the storage
change follow on one trailing line.

Records history to alert_history and dispatches notifications
to configured target channels.
"""

import asyncio
import datetime
import logging
from pathlib import Path
import sqlite3
from typing import Any, Optional, Union
import urllib.parse

from app.api.deps import run_db_query
from app.core.config import get_cached_setting, get_db_path, parse_bool
from app.core.redactor import redact
from app.core.utils import get_server_tzinfo, parse_iso_to_epoch
from app.services import log_store
from app.services.alert_incident import escape_markdown
from app.services.notifier import get_notifier
from app.services.retention import get_db_footprint_bytes
from app.services.system_settings import put_setting

logger = logging.getLogger(__name__)

# The digest's own History rows (no rule); Alerts fired counts rows with a rule only
DIGEST_RULE_NAME = "Daily Digest"
# Most new error patterns listed by template, the rest counted, and the longest template shown: a
# notification service may cut a long message (Pushover keeps about 1,024 characters), losing the end
NEW_PATTERNS_SHOWN = 3
TEMPLATE_SHOWN_CHARS = 60
_SEVERITY_NAMES = ("Emergency", "Alert", "Critical", "Error", "Warning", "Notice", "Info", "Debug")


def is_daily_digest_enabled(settings: dict[str, str]) -> bool:
    """The stored daily digest switch (off until saved)."""
    return parse_bool(settings.get("daily_digest_enabled"), False)


def format_bytes(num_bytes: Union[int, float]) -> str:
    """Format byte count into a clean, human-readable string."""
    sign = "-" if num_bytes < 0 else ""
    abs_b = float(abs(num_bytes))
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if abs_b < 1024.0 or unit == "TB":
            if unit == "B":
                return f"{sign}{int(abs_b)} {unit}"
            return f"{sign}{abs_b:.1f} {unit}"
        abs_b /= 1024.0
    return f"{num_bytes} B"


def _server_time(iso: Optional[str], with_date: bool = True) -> str:
    """A stored UTC time in the server's zone (TZ), as notifications show times."""
    if not iso:
        return "?"
    try:
        moment = datetime.datetime.fromtimestamp(parse_iso_to_epoch(iso), tz=datetime.timezone.utc)
    except (TypeError, ValueError):
        return iso
    local = moment.astimezone(get_server_tzinfo())
    return local.strftime("%Y-%m-%d %H:%M %Z" if with_date else "%H:%M")


def _alerts_fired(conn: sqlite3.Connection, since_iso: str) -> list[dict[str, Any]]:
    """
    Alert rule firings in the window, by rule name, most first: what the metrics count as firings,
    so a rule deleted since (its rows keep their name, rule_id NULL) is still listed.
    """
    from app.services.system_metrics import _ALERT_FIRING_FILTER

    rows = conn.execute(
        f"""
        SELECT rule_name, COUNT(*) FROM alert_history
        WHERE {_ALERT_FIRING_FILTER}
          AND unixepoch(triggered_at) >= unixepoch(?)
        GROUP BY rule_name ORDER BY COUNT(*) DESC, rule_name COLLATE NOCASE
        """,
        (since_iso,),
    ).fetchall()
    return [{"rule": str(r[0] or "(deleted rule)"), "count": int(r[1])} for r in rows]


def _maintenance_windows(conn: sqlite3.Connection, since_iso: str, now_iso: str) -> list[dict[str, Any]]:
    """Maintenance windows that ran in the window (started before now, ended or ending after its start)."""
    rows = conn.execute(
        """
        SELECT COALESCE(NULLIF(trigger_label, ''), NULLIF(reason, ''), 'Maintenance'), target_host, target_app,
               created_at, COALESCE(ended_at, expires_at), is_active, log_handling, dropped_count
        FROM maintenance_sessions
        WHERE unixepoch(created_at) <= unixepoch(?) AND unixepoch(COALESCE(ended_at, expires_at)) >= unixepoch(?)
        ORDER BY created_at
        """,
        (now_iso, since_iso),
    ).fetchall()
    return [
        {
            "name": str(r[0]), "host": r[1] or None, "app": r[2] or None, "started_at": r[3], "ends_at": r[4],
            "active": bool(r[5]) and r[4] is not None and parse_iso_to_epoch(r[4]) > parse_iso_to_epoch(now_iso),
            "dropped": int(r[7] or 0) if r[6] == "drop" else None,
        }
        for r in rows
    ]


def compute_daily_digest_rollup(
    conn: sqlite3.Connection,
    window_hours: int = 24,
    db_path: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """
    What the digest reports for the last window_hours, from the database:
    - total_logs, total_errors (severity <= 3) and sources (hosts, or Docker apps, that logged)
    - sources_before: the sources that logged in the window_hours before the window (None when no
      log is older than that earlier window, so it may not be covered whole); stopped_sources: the names of those that logged then and not since; started_sources:
      the names of those that logged since and not then (both empty when sources_before is None)
    - new_error_patterns (count) and new_patterns (the newest few, as (app, template, first_seen, severity))
    - alerts_fired: firings by rule; maintenance: the windows that ran
    - storage_delta_bytes & storage_delta_str: database footprint delta
    The quiet sources are the watcher's, in memory: run_daily_digest adds them.
    """
    from app.services.pattern_novelty import new_error_patterns

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    since_dt = now_utc - datetime.timedelta(hours=window_hours)
    since_iso = since_dt.isoformat()
    now_iso = now_utc.isoformat()

    cursor = conn.cursor()

    figures = log_store.digest_figures(conn, since_iso)
    # The window before, counted the same way from the stored logs, so a manual send compares alike;
    # only when logs older than it exist, since a new install's first day covers only part of it
    before_since = (since_dt - datetime.timedelta(hours=window_hours)).isoformat()
    before = (
        log_store.digest_sources(conn, before_since, since_iso) if log_store.holds_logs_before(conn, before_since) else {}
    )
    new_count, new_patterns = new_error_patterns(conn, limit=NEW_PATTERNS_SHOWN, now=now_utc)

    # Storage delta
    effective_db = Path(db_path) if db_path else get_db_path()
    # The day files count, as in the storage snapshots compared with below (storage_metrics)
    current_db_bytes = get_db_footprint_bytes(effective_db) + sum(f.size_bytes or 0 for f in log_store.files(conn))

    cursor.execute(
        """
        SELECT db_size_bytes, disk_free_bytes, recorded_at
        FROM storage_metrics
        WHERE recorded_at >= ?
        ORDER BY recorded_at ASC
        LIMIT 1
        """,
        (since_iso,),
    )
    past_metric = cursor.fetchone()
    if not past_metric:
        cursor.execute(
            """
            SELECT db_size_bytes, disk_free_bytes, recorded_at
            FROM storage_metrics
            ORDER BY recorded_at DESC
            LIMIT 1
            """
        )
        past_metric = cursor.fetchone()

    if past_metric:
        past_db_bytes = past_metric[0] if isinstance(past_metric, tuple) else past_metric["db_size_bytes"]
        delta_bytes = current_db_bytes - past_db_bytes
    else:
        delta_bytes = 0

    if delta_bytes > 0:
        storage_delta_str = f"+{format_bytes(delta_bytes)}"
    elif delta_bytes < 0:
        storage_delta_str = format_bytes(delta_bytes)
    else:
        storage_delta_str = "0 B"

    return {
        "since_iso": since_iso,
        "now_iso": now_iso,
        "total_logs": figures.total_logs,
        "total_errors": figures.total_errors,
        "sources": figures.sources,
        "sources_before": len(before) or None,
        "stopped_sources": sorted((name for key, name in before.items() if key not in figures.source_names), key=str.lower),
        "started_sources": sorted(
            (name for key, name in figures.source_names.items() if key not in before), key=str.lower,
        ) if before else [],
        "new_error_patterns": new_count,
        "new_patterns": new_patterns,
        "alerts_fired": _alerts_fired(conn, since_iso),
        "maintenance": _maintenance_windows(conn, since_iso, now_iso),
        "current_db_bytes": current_db_bytes,
        "delta_bytes": delta_bytes,
        "storage_delta_str": storage_delta_str,
    }


def _short_template(template: str) -> str:
    """A template cut to TEMPLATE_SHOWN_CHARS at a word break, with ... where it was cut."""
    text = " ".join(template.split())
    if len(text) <= TEMPLATE_SHOWN_CHARS:
        return text
    cut = text[:TEMPLATE_SHOWN_CHARS].rsplit(" ", 1)[0] or text[:TEMPLATE_SHOWN_CHARS]
    return cut.rstrip(" .,:;[(") + "..."


def _plural(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def needs_attention(rollup: dict[str, Any], quiet: list[Any]) -> bool:
    """Whether the digest has something to report beyond the all-clear line."""
    return bool(quiet or rollup["new_error_patterns"] or rollup["alerts_fired"] or not rollup["total_logs"])


def digest_headline(rollup: dict[str, Any], quiet: list[Any]) -> str:
    """The digest in one line: the all-clear line, or a count of each thing that needs a look."""
    if not rollup["total_logs"]:
        return "No logs received in the last 24 hours."
    if not needs_attention(rollup, quiet):
        n = rollup["sources"]
        logged = _plural(n, "source logged", "sources logged")
        # Only quiet-source rules say a source is missing, so the line says what was counted and how
        # that changed, not that every source reported
        before = rollup.get("sources_before")
        if before and before != n:
            logged += f" ({abs(n - before):,} {'fewer' if n < before else 'more'} than the day before)"
        return f"{logged}, no new error patterns."
    parts = []
    if quiet:
        parts.append(_plural(len(quiet), "quiet source", "quiet sources"))
    if rollup["new_error_patterns"]:
        parts.append(_plural(rollup["new_error_patterns"], "new error pattern", "new error patterns"))
    if rollup["alerts_fired"]:
        fired = sum(a["count"] for a in rollup["alerts_fired"])
        parts.append(_plural(fired, "alert fired", "alerts fired"))
    return ", ".join(parts) + "."


# Rows listed per section, as for the new error patterns: Pushover cuts a message at 1,024
# characters, so a busy day's lists would push the totals and the link off the end
ROWS_SHOWN = NEW_PATTERNS_SHOWN
# Longest name in the notification's opening lines, so that each fits a lock screen and the
# links after them stay within what Pushover keeps
SUMMARY_NAME_CHARS = 28


def _summary_name(name: Any) -> str:
    """A name on one line for the notification's opening lines, cut to SUMMARY_NAME_CHARS."""
    text = " ".join(str(name).split())
    return text if len(text) <= SUMMARY_NAME_CHARS else text[:SUMMARY_NAME_CHARS].rstrip() + "..."


def _quiet_name(source: Any) -> str:
    """The app first ("backup on nas"), so a cut takes the end of a long host name and not the app."""
    app = getattr(source, "app", None)
    # A rule that names apps and no host watches the app itself: its name is the app
    return _summary_name(f"{app} on {source.name}" if app and app != source.name else source.name)


def _named(names: list[str], more: int) -> str:
    """The names in a row, closed with how many are left out: "a, b, c and 2 more"."""
    return ", ".join(names) + (f" and {more:,} more" if more > 0 else "")


def notification_summary(rollup: dict[str, Any], quiet: list[Any]) -> str:
    """
    The notification's opening lines, which are all a phone's lock screen shows: a line for each
    thing that needs a look, with the first names (or the all-clear line), then the errors and logs.
    """
    lines: list[str] = []
    if not rollup["total_logs"] or not needs_attention(rollup, quiet):
        lines.append(digest_headline(rollup, quiet))
    if quiet:
        names = [_quiet_name(q) for q in quiet[:ROWS_SHOWN]]
        lines.append(f"{_plural(len(quiet), 'quiet source', 'quiet sources')}: {_named(names, len(quiet) - len(names))}")
    if rollup["new_error_patterns"]:
        count = rollup["new_error_patterns"]
        # An app with several of the newest patterns is named once
        names = [_summary_name(app) for app in dict.fromkeys(p[0] or "(no app)" for p in rollup["new_patterns"])]
        line = _plural(count, "new error pattern", "new error patterns")
        lines.append(f"{line}: {_named(names, count - len(rollup['new_patterns']))}" if names else line)
    if rollup["alerts_fired"]:
        rules = rollup["alerts_fired"]
        names = [
            _summary_name(a["rule"]) + (f" ({a['count']:,})" if a["count"] > 1 else "") for a in rules[:ROWS_SHOWN]
        ]
        more = len(rules) - len(names)
        line = f"{_plural(sum(a['count'] for a in rules), 'alert fired', 'alerts fired')}: {_named(names, more)}"
        lines.append(line + (f" {'rule' if more == 1 else 'rules'}" if more > 0 else ""))
    if rollup["total_logs"]:
        lines.append(
            f"{_plural(rollup['total_errors'], 'error or worse', 'errors or worse')} "
            f"in {_plural(rollup['total_logs'], 'log', 'logs')}"
        )
    # Names can come from a received line, so none may add a Markdown link. The two spaces make each
    # line end a line break in every Markdown app: some join lines with only a newline between them
    return "  \n".join(escape_markdown(line) for line in lines)


def _and_more(lines: list[str], total: int, noun: str = "") -> None:
    """Close a section cut to ROWS_SHOWN rows with how many it left out (the heading has the total)."""
    if total > ROWS_SHOWN:
        lines.append(f"- and {total - ROWS_SHOWN:,} more{' ' + noun if noun else ''}")


def format_digest_body(
    rollup: dict[str, Any],
    quiet: list[Any],
    app_url: str = "",
    for_notification: bool = False,
) -> str:
    """
    Format markdown body for notification push and alert history storage. quiet is the quiet-source
    list (system_metrics.quiet_sources_now, each with name, app and last_seen). Pattern templates are
    log text, so they are redacted before they leave LogShed. for_notification opens with
    notification_summary instead of the one-line headline, and shows source and app names, which a
    received line can set, with no Markdown link in them.
    """
    def shown(name: Any) -> str:
        return escape_markdown(str(name)) if for_notification else str(name)

    # The summary first: it is all a phone's notification shows before it is opened
    summary = notification_summary(rollup, quiet) if for_notification else digest_headline(rollup, quiet)
    body_parts: list[str] = [summary]
    # The links next: a service that cuts a long message (Pushover, 1,024 characters of HTML) cuts the
    # end of the lists and the totals, never a link
    if app_url and app_url.strip():
        clean_url = app_url.strip().rstrip("/")
        link_target = f"{clean_url}/"
        if rollup.get("since_iso"):
            encoded_time = urllib.parse.quote(rollup["since_iso"])
            link_target = f"{clean_url}/?time={encoded_time}&severity=3"
        body_parts.append(f"[Link to LogShed (Last 24h, Error+)]({link_target})")
        if rollup["new_error_patterns"] and rollup.get("since_iso"):
            query = urllib.parse.urlencode({
                "view": "patterns", "psort": "first_seen:desc", "severity": 3, "time": rollup["since_iso"],
            })
            body_parts.append(f"[Link to Patterns (Last 24h, Error+, newest first)]({clean_url}/?{query})")

    # On an all-clear day, which sources make up the change from the day before (with something to
    # look at, the quiet-source rules' list says which sources matter)
    if not needs_attention(rollup, quiet):
        for heading, names in (
            ("Stopped logging since the day before", rollup.get("stopped_sources") or []),
            ("Started logging since the day before", rollup.get("started_sources") or []),
        ):
            if names:
                lines = [f"### {heading} ({len(names):,})"]
                lines.extend(f"- {shown(name)}" for name in names[:ROWS_SHOWN])
                _and_more(lines, len(names))
                body_parts.append("\n".join(lines))

    if quiet:
        lines = [f"### Quiet sources ({len(quiet)})"]
        for q in quiet[:ROWS_SHOWN]:
            app = f" ({shown(q.app)})" if getattr(q, "app", None) else ""
            last = f"last log {_server_time(q.last_seen)}" if getattr(q, "last_seen", None) else "no logs seen yet"
            lines.append(f"- **{shown(q.name)}**{app}: {last}")
        _and_more(lines, len(quiet))
        body_parts.append("\n".join(lines))

    if rollup["new_error_patterns"]:
        lines = [f"### New error patterns ({rollup['new_error_patterns']:,})"]
        for app, template, _first_seen, severity in rollup["new_patterns"]:
            name = _SEVERITY_NAMES[severity] if 0 <= severity < len(_SEVERITY_NAMES) else str(severity)
            template_shown = _short_template(str(redact(template))).replace("`", "'")
            lines.append(f"- **{shown(app) if app else '(no app)'}** ({name}): `{template_shown}`")
        more = rollup["new_error_patterns"] - len(rollup["new_patterns"])
        if more > 0:
            lines.append(f"- and {more:,} more (Console > Patterns, sorted by Newest first)")
        body_parts.append("\n".join(lines))

    if rollup["alerts_fired"]:
        fired = sum(a["count"] for a in rollup["alerts_fired"])
        lines = [f"### Alerts fired ({fired:,})"]
        for a in rollup["alerts_fired"][:ROWS_SHOWN]:
            times = "once" if a["count"] == 1 else f"{a['count']:,} times"
            lines.append(f"- **{a['rule']}**: {times}")
        _and_more(lines, len(rollup["alerts_fired"]), "rules")
        body_parts.append("\n".join(lines))

    if rollup["maintenance"]:
        lines = [f"### Maintenance windows ({len(rollup['maintenance'])})"]
        for m in rollup["maintenance"][:ROWS_SHOWN]:
            scope = " on " + ", ".join(x for x in (m["host"], m["app"]) if x) if (m["host"] or m["app"]) else ""
            end = "still running" if m["active"] else f"to {_server_time(m['ends_at'], with_date=False)}"
            dropped = f", {_plural(m['dropped'], 'log', 'logs')} dropped" if m["dropped"] else ""
            lines.append(f"- **{m['name']}**{scope}: {_server_time(m['started_at'])} {end}{dropped}")
        _and_more(lines, len(rollup["maintenance"]))
        body_parts.append("\n".join(lines))

    body_parts.append(
        f"Last 24h: {_plural(rollup['total_logs'], 'log', 'logs')}, "
        f"{_plural(rollup['total_errors'], 'error or worse', 'errors or worse')}, "
        f"storage {rollup['storage_delta_str']}."
    )

    return "\n\n".join(body_parts)


async def run_daily_digest(
    db_path: Optional[Union[str, Path]] = None,
    force: bool = False,
    target_channel_id: Optional[int] = None,
) -> dict[str, Any]:
    """
    Execute 24-hour daily digest rollup, alert_history recording, and notification dispatch.
    """
    effective_db = Path(db_path) if db_path else get_db_path()

    def _read_config_and_channels(conn: sqlite3.Connection):
        cur = conn.cursor()
        cur.execute("SELECT key, value FROM system_settings WHERE key IN ('daily_digest_enabled', 'daily_digest_channel_id')")
        settings_map = {row[0]: row[1] for row in cur.fetchall()}

        cur.execute("SELECT id, name, is_enabled FROM notification_channels WHERE is_enabled = 1")
        active_channels = [{"id": r[0], "name": r[1]} for r in cur.fetchall()]

        return settings_map, active_channels

    settings_map, active_channels = await run_db_query(_read_config_and_channels, custom_db_path=effective_db)

    daily_digest_enabled = is_daily_digest_enabled(settings_map)

    if not force and not daily_digest_enabled:
        return {"status": "skipped", "reason": "daily_digest_disabled"}

    # Resolve target channel: parameter override > configured setting > None (all enabled channels)
    effective_channel_id = target_channel_id
    if effective_channel_id is None:
        configured_channel = settings_map.get("daily_digest_channel_id")
        if configured_channel and configured_channel.strip():
            try:
                effective_channel_id = int(configured_channel.strip())
            except ValueError:
                effective_channel_id = None

    # Compute analytical rollup
    def _compute(conn: sqlite3.Connection):
        return compute_daily_digest_rollup(conn, window_hours=24, db_path=effective_db)

    rollup = await run_db_query(_compute, custom_db_path=effective_db)

    # The quiet sources live in the watcher's memory, not the database (None without quiet-source rules)
    from app.services.system_metrics import quiet_sources_now

    quiet = quiet_sources_now() or []

    # Format notification body and title
    app_url = str(get_cached_setting("app_url", "")).strip().rstrip("/")
    digest_body = format_digest_body(rollup, quiet, app_url=app_url, for_notification=True)
    history_body = format_digest_body(rollup, quiet, app_url="")
    notification_title = "LogShed: Daily Digest"

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_iso = now_utc.isoformat()

    # The History table's one-line preview
    sample_preview = digest_headline(rollup, quiet)

    # Record in alert_history table
    def _insert_history(conn: sqlite3.Connection) -> int:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO alert_history
            (rule_id, rule_name, channel_id, trigger_count, sample_log, incident_summary, ai_enrichment, ai_model, ai_audit_id, triggered_at)
            VALUES (NULL, ?, ?, ?, ?, ?, 0, NULL, NULL, ?)
            """,
            (
                DIGEST_RULE_NAME,
                effective_channel_id,
                rollup["total_logs"],
                sample_preview,
                history_body,
                now_iso,
            ),
        )
        saved_history_id = cur.lastrowid
        put_setting(conn, "daily_digest_last_run", now_iso, now=now_iso)
        conn.commit()
        return saved_history_id

    history_id = await run_db_query(_insert_history, custom_db_path=effective_db)

    # Dispatch notification push
    notifier = get_notifier()
    send_success = False
    try:
        send_success = await notifier.send_notification(
            title=notification_title,
            body=digest_body,
            channel_id=effective_channel_id,
        )
    except Exception as notify_err:
        logger.error(f"Failed to dispatch daily digest notification: {notify_err}")

    logger.info(
        f"Daily digest completed: total_logs={rollup['total_logs']}, "
        f"errors={rollup['total_errors']}, quiet_sources={len(quiet)}, "
        f"new_error_patterns={rollup['new_error_patterns']}, history_id={history_id}, "
        f"notification_sent={send_success}"
    )

    return {
        "status": "ok",
        "history_id": history_id,
        "total_logs": rollup["total_logs"],
        "error_count": rollup["total_errors"],
        "sources": rollup["sources"],
        "quiet_sources": len(quiet),
        "new_error_patterns": rollup["new_error_patterns"],
        "alerts_fired": sum(a["count"] for a in rollup["alerts_fired"]),
        "storage_delta": rollup["storage_delta_str"],
        "channel_id": effective_channel_id,
        "notification_sent": send_success,
        "triggered_at": now_iso,
    }


class DailyDigestWorker:
    """
    Background worker that runs the 24-hour daily digest analytical rollup.
    Evaluates periodically whether 24 hours have elapsed since the last run
    when daily digest is enabled and active notification targets exist.
    """
    # Seconds between schedule checks, and the wait after an error (doubling up to the maximum)
    CHECK_INTERVAL = 30.0
    ERROR_BACKOFF = 5.0
    ERROR_BACKOFF_MAX = 3600.0

    def __init__(self, db_path: Union[str, Path]):
        self._db_path = Path(db_path)
        self._running = False
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        self._manual_trigger = asyncio.Event()

    def trigger(self) -> None:
        """Trigger an immediate daily digest run."""
        self._manual_trigger.set()
        self._wake_event.set()

    async def run(self) -> None:
        """Main loop: check hourly or on trigger for daily digest execution."""
        self._running = True
        logger.info("DailyDigestWorker started.")
        backoff = self.ERROR_BACKOFF

        while self._running:
            try:
                # Check if manual trigger was signaled or 24 hours elapsed
                triggered_manually = self._manual_trigger.is_set()
                if triggered_manually:
                    self._manual_trigger.clear()

                should_run = triggered_manually
                if not should_run:
                    should_run = await asyncio.to_thread(self._should_run_scheduled)

                if should_run:
                    await run_daily_digest(self._db_path, force=triggered_manually)
                    backoff = self.ERROR_BACKOFF

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"DailyDigestWorker error, backing off for {backoff}s: {e}")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                    break
                except asyncio.TimeoutError:
                    backoff = min(backoff * 2.0, self.ERROR_BACKOFF_MAX)
                    continue

            if not self._running:
                break

            # Check every CHECK_INTERVAL seconds or wake on stop/manual trigger
            self._wake_event.clear()
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=self.CHECK_INTERVAL)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

    def _should_run_scheduled(self) -> bool:
        """
        Synchronously check if daily digest is enabled, targets exist,
        and the configured local schedule time has arrived today without having run yet.
        A digest missed while LogShed was down is sent when it starts again that day, but a
        schedule set after today's schedule time (see `daily_digest_armed_at`) waits for tomorrow.
        """
        try:
            conn = sqlite3.connect(f"file:{self._db_path}?mode=ro", uri=True, timeout=5.0)
        except Exception:
            try:
                conn = sqlite3.connect(self._db_path, timeout=5.0)
            except Exception:
                return False

        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT key, value FROM system_settings WHERE key IN ('daily_digest_enabled', 'daily_digest_last_run', 'daily_digest_schedule_time', 'daily_digest_armed_at')"
            )
            rows = {r[0]: r[1] for r in cur.fetchall()}

            is_enabled = is_daily_digest_enabled(rows)
            if not is_enabled:
                return False

            now_local = datetime.datetime.now().astimezone()
            today_date_str = now_local.strftime("%Y-%m-%d")

            sched_time_str = rows.get("daily_digest_schedule_time", "09:00") or "09:00"
            try:
                parts = sched_time_str.strip().split(":")
                target_hour = int(parts[0])
                target_minute = int(parts[1]) if len(parts) > 1 else 0
            except (ValueError, IndexError):
                target_hour = 9
                target_minute = 0

            target_time = datetime.time(target_hour, target_minute)
            if now_local.time() < target_time:
                return False

            # A schedule that was just set (digest turned on, or its time changed) first sends at
            # the next occurrence of the schedule time, not at once. A missing or unreadable marker
            # (installs upgraded from 1.2.x) puts no limit on today's run.
            armed_at_str = rows.get("daily_digest_armed_at")
            if armed_at_str:
                try:
                    armed_at = datetime.datetime.fromisoformat(armed_at_str).astimezone()
                except ValueError:
                    armed_at = None
                if armed_at is not None:
                    today_target = now_local.replace(hour=target_hour, minute=target_minute, second=0, microsecond=0)
                    if today_target < armed_at:
                        return False

            last_run_str = rows.get("daily_digest_last_run")
            if not last_run_str:
                return True

            try:
                last_run_dt = datetime.datetime.fromisoformat(last_run_str).astimezone()
                last_run_date_str = last_run_dt.strftime("%Y-%m-%d")
                return last_run_date_str != today_date_str
            except Exception:
                last_run_epoch = parse_iso_to_epoch(last_run_str, fallback=0.0)
                now_epoch = now_local.timestamp()
                return (now_epoch - last_run_epoch) >= 86400.0

        except Exception as e:
            logger.warning(f"Error checking daily digest schedule condition: {e}")
            return False
        finally:
            conn.close()

    async def stop(self) -> None:
        """Signal graceful shutdown, ending the wait for the next schedule check."""
        self._running = False
        self._stop_event.set()
        self._wake_event.set()
        self._wake_event.set()
        logger.info("DailyDigestWorker stopping.")
