"""
The one way to select logs by filter: ``LogFilter`` holds the filter, which the web UI list
(``app/api/logs.py``), REST v1 and MCP (``app/services/log_search.py``) and scoped deletion
(``app/services/log_deletion.py``) pass to the log store (``app/services/log_store.py``).
``build_where`` turns a filter into SQL for the store, and ``row_to_log_entry`` maps the rows
the store returns. The helpers below them keep FTS5 error handling, the FTS indexer wake-up,
newest-first windows and the search time limit the same on every path.
"""

import asyncio
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, Optional, TypeVar

from fastapi import HTTPException, Request, status

from app.core.day_files import KIND_DOCKER, KIND_NAMES, iso_to_us
from app.core.redactor import redact
from app.core.utils import (
    DOCKER_ALIASES_SQL,
    AliasIndex,
    escape_fts_tokens,
    format_fts_query,
    parse_multi_values,
    parse_relative_or_iso_time,
    source_filter_sql,
)
from app.models import LogEntry

logger = logging.getLogger(__name__)

T = TypeVar("T")

INVALID_DATETIME_DETAIL = (
    "Invalid datetime format. Expected ISO-8601 string or relative duration (e.g. '1h', '24h')."
)

DB_BUSY_DETAIL = "The database is busy. Try again in a moment."

# Uncorrelated subquery: FTS5 evaluates the MATCH exactly once. A JOIN lets the planner
# drive from a relational index (e.g. app_name) and re-run the MATCH per candidate row,
# rebuilding the full doclist of auto-prefixed terms each time (quadratic cost).
# :fts_min_rowid is 0 (every row) unless run_newest_first narrows the match to the newest rows.
FTS_MATCH_CLAUSE = (
    "logs.id IN (SELECT rowid FROM logs_fts WHERE logs_fts MATCH :fts_term AND rowid >= :fts_min_rowid)"
)

# Newest-first searches first match only the newest this many rows, widening in turn and then
# to every row. FTS5 seeks a rowid range in its doclists, so a common term or phrase no longer
# looks up and sorts every match in the database to show the newest page.
NEWEST_FIRST_WINDOWS = (100_000, 1_000_000, 10_000_000)

# A search still running after this long is stopped (the client gets HTTP 504), so a client
# with no timeout of its own cannot hold a database thread indefinitely.
SEARCH_TIME_LIMIT_SECONDS = 120.0
SEARCH_TIME_LIMIT_DETAIL = (
    "The search took longer than 2 minutes and was stopped. Narrow the time range or the search terms."
)
# How often a running search checks whether its client has gone away.
DISCONNECT_POLL_SECONDS = 0.25

# Error text SQLite raises when an FTS5 MATCH expression cannot be parsed. "no such column"
# comes from FTS5 column filters: "foo-bar" parses as "foo" plus an excluded column "bar".
_FTS_SYNTAX_MARKERS = (
    "fts5: syntax error",
    "fts5: parser stack overflow",
    "unterminated string",
    "no such column",
    "unknown special query",
    "malformed match expression",
)


def to_utc_bound(value: Optional[str]) -> Optional[str]:
    """
    Convert a client time bound to the stored ``logs.timestamp`` format.

    Accepts ISO-8601 strings with any offset (or none, read as UTC), ``Z`` suffixes and
    relative values such as ``1h`` or ``since_midnight``. Returns ``datetime.isoformat()``
    in UTC (for example ``2026-10-15T12:00:00+00:00``), so plain string comparison against
    stored rows is chronological. Returns None for empty input; raises ValueError when the
    value cannot be read.
    """
    if value is None:
        return None
    try:
        return parse_relative_or_iso_time(value)
    except (TypeError, OverflowError) as exc:
        raise ValueError(str(exc)) from exc


class InvalidTimeBound(ValueError):
    """A from or to bound that is neither ISO-8601 nor a relative duration; its text is INVALID_DATETIME_DETAIL."""

    def __init__(self) -> None:
        super().__init__(INVALID_DATETIME_DETAIL)


@dataclass(frozen=True)
class LogFilter:
    """
    Which logs a search, count or delete selects. Build it with LogFilter.parse, which reads
    the values as the routes receive them. Every criterion narrows the selection; an empty
    filter selects every log.
    """

    query: Optional[str] = None
    sources: tuple[str, ...] = ()
    apps: tuple[str, ...] = ()
    severity_max: Optional[int] = None
    severities: tuple[int, ...] = ()
    # Stored UTC layout (to_utc_bound), compared as strings
    from_ts: Optional[str] = None
    to_ts: Optional[str] = None
    log_ids: tuple[int, ...] = ()

    @classmethod
    def parse(
        cls,
        *,
        query: Optional[str] = None,
        sources: Optional[list[str]] = None,
        apps: Optional[list[str]] = None,
        severity_max: Optional[int] = None,
        severities: Optional[list[int]] = None,
        from_: Optional[str] = None,
        to: Optional[str] = None,
        log_ids: Optional[list[int]] = None,
    ) -> "LogFilter":
        """
        Read a filter from route values: repeated or comma-separated sources and apps, ISO or
        relative time bounds. A blank query or bound means no criterion. Raises InvalidTimeBound.
        """
        try:
            from_ts = to_utc_bound(from_)
            to_ts = to_utc_bound(to)
        except ValueError:
            raise InvalidTimeBound() from None
        return cls(
            query=query if query and query.strip() else None,
            sources=tuple(parse_multi_values(sources)),
            apps=tuple(parse_multi_values(apps)),
            severity_max=severity_max,
            severities=tuple(sorted(set(severities))) if severities else (),
            from_ts=from_ts,
            to_ts=to_ts,
            log_ids=tuple(log_ids or ()),
        )

    @property
    def is_empty(self) -> bool:
        """True when the filter has no criterion, so it selects every log."""
        return not (
            self.query or self.sources or self.apps or self.log_ids or self.severities
            or self.severity_max is not None or self.from_ts or self.to_ts
        )


def build_where(conn: Optional[sqlite3.Connection], f: LogFilter) -> tuple[str, dict[str, Any]]:
    """
    The WHERE clause (empty for an empty filter) and named parameters selecting f's logs. A host
    name or address matches through the configured host aliases (AliasIndex.expand), read from
    conn; without a connection, sources match as given.
    """
    where_clauses: list[str] = []
    params: dict[str, Any] = {}

    if f.log_ids:
        id_placeholders = ", ".join(f":id_{i}" for i in range(len(f.log_ids)))
        where_clauses.append(f"logs.id IN ({id_placeholders})")
        params.update({f"id_{i}": log_id for i, log_id in enumerate(f.log_ids)})

    add_fts_filter(where_clauses, params, f.query)

    if f.sources:
        sources = AliasIndex.load(conn).expand(list(f.sources)) if conn is not None else list(f.sources)
        where_clauses.append(source_filter_sql(", ".join(f":src_{i}" for i in range(len(sources)))))
        params.update({f"src_{i}": s for i, s in enumerate(sources)})

    if f.apps:
        app_placeholders = ", ".join(f":app_{i}" for i in range(len(f.apps)))
        where_clauses.append(f"logs.app_name IN ({app_placeholders})")
        params.update({f"app_{i}": a for i, a in enumerate(f.apps)})

    if f.severity_max is not None:
        where_clauses.append("logs.severity <= :severity_max")
        params["severity_max"] = f.severity_max

    if f.severities:
        sev_placeholders = ", ".join(f":sev_{i}" for i in range(len(f.severities)))
        where_clauses.append(f"logs.severity IN ({sev_placeholders})")
        params.update({f"sev_{i}": s for i, s in enumerate(f.severities)})

    if f.from_ts:
        where_clauses.append("logs.timestamp >= :from_ts")
        params["from_ts"] = f.from_ts

    if f.to_ts:
        where_clauses.append("logs.timestamp <= :to_ts")
        params["to_ts"] = f.to_ts

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    return where_sql, params


def expand_sources(conn: sqlite3.Connection, f: LogFilter) -> LogFilter:
    """f with its host names and addresses expanded through the configured host aliases (as build_where does)."""
    if not f.sources:
        return f
    return replace(f, sources=tuple(AliasIndex.load(conn).expand(list(f.sources))))


def docker_aliases(conn: sqlite3.Connection) -> list[str]:
    """The host names container logs are stored under (DOCKER_ALIASES_SQL), read from logs.db."""
    return sorted({r[0] for r in conn.execute(DOCKER_ALIASES_SQL).fetchall() if r[0]})


def day_docker_sql(docker_placeholders: str) -> str:
    """
    SQL true for a day file's Docker rows: by source kind, or for a row of unknown kind (0) by
    the Docker host names in docker_placeholders and the address "docker", as legacy rows are.
    """
    return (
        f"(logs.source_kind = {KIND_DOCKER} OR (logs.source_kind = 0 AND (logs.source_ip = 'docker'"
        f" OR logs.host_id IN (SELECT id FROM hosts WHERE name IN ({docker_placeholders})))))"
    )


def build_day_where(f: LogFilter, docker_names: list[str]) -> tuple[str, dict[str, Any]]:
    """
    build_where for a day file: the same selection on its stored forms (integer times, host and
    app ids). f's sources must be expanded already (expand_sources), and docker_names is
    docker_aliases(), because a day file cannot read logs.db's tables.
    """
    where_clauses: list[str] = []
    params: dict[str, Any] = {}

    if f.log_ids:
        id_placeholders = ", ".join(f":id_{i}" for i in range(len(f.log_ids)))
        where_clauses.append(f"logs.id IN ({id_placeholders})")
        params.update({f"id_{i}": log_id for i, log_id in enumerate(f.log_ids)})

    add_fts_filter(where_clauses, params, f.query)

    if f.sources:
        source_placeholders = ", ".join(f":src_{i}" for i in range(len(f.sources)))
        docker_placeholders = ", ".join(f":docker_{i}" for i in range(len(docker_names)))
        # A host name, or the address of syslog and ingest rows (never Docker rows, which share it)
        where_clauses.append(
            f"(logs.host_id IN (SELECT id FROM hosts WHERE name IN ({source_placeholders}))"
            f" OR (logs.source_ip IN ({source_placeholders}) AND NOT {day_docker_sql(docker_placeholders)}))"
        )
        params.update({f"src_{i}": s for i, s in enumerate(f.sources)})
        params.update({f"docker_{i}": s for i, s in enumerate(docker_names)})

    if len(f.apps) == 1 and not f.query:
        # One app as "=" to a single id: with IN (SELECT ...) SQLite cannot read idx_logs_app_time
        # in time order and sorts every row of the app in the file for one page (about 19 ms
        # against 0.7 ms for an app with 120,000 rows in the file). Not with a word search: there
        # the planner would then walk the app's rows instead of the full-text matches (a rare
        # word in a busy app went from 1 ms to 55 ms)
        where_clauses.append("logs.app_id = (SELECT id FROM apps WHERE name = :app_0)")
        params["app_0"] = f.apps[0]
    elif f.apps:
        app_placeholders = ", ".join(f":app_{i}" for i in range(len(f.apps)))
        where_clauses.append(f"logs.app_id IN (SELECT id FROM apps WHERE name IN ({app_placeholders}))")
        params.update({f"app_{i}": a for i, a in enumerate(f.apps)})

    if f.severity_max is not None:
        where_clauses.append("logs.severity <= :severity_max")
        params["severity_max"] = f.severity_max

    if f.severities:
        sev_placeholders = ", ".join(f":sev_{i}" for i in range(len(f.severities)))
        where_clauses.append(f"logs.severity IN ({sev_placeholders})")
        params.update({f"sev_{i}": s for i, s in enumerate(f.severities)})

    if f.from_ts:
        where_clauses.append("logs.ts >= :from_ts")
        params["from_ts"] = iso_to_us(f.from_ts)

    if f.to_ts:
        where_clauses.append("logs.ts <= :to_ts")
        params["to_ts"] = iso_to_us(f.to_ts)

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    return where_sql, params


LOG_COLUMNS = (
    "logs.id, logs.timestamp, logs.received_at, logs.source_ip, "
    "logs.source_alias, logs.app_name, logs.facility, logs.severity, logs.message"
)


def log_columns(include_raw: bool = True) -> str:
    """The SELECT column list for log rows, with the raw packet only when it is needed."""
    # Legacy rows have no source kind (they are classed by host name instead)
    # nor a reported host name
    extra = "NULL AS source_kind, NULL AS reported_host, 0 AS host_self_reported"
    return f"{LOG_COLUMNS}, logs.raw, {extra}" if include_raw else f"{LOG_COLUMNS}, {extra}"


def _kind_name(row: Any) -> Optional[str]:
    """The source kind's name, or None when it is unknown or the row was read without the column."""
    try:
        return KIND_NAMES.get(row["source_kind"])
    except (IndexError, KeyError):
        return None


def _reported(row: Any) -> dict[str, Any]:
    """The reported host name and self-reported flag, or nothing when the row was read without them."""
    try:
        return {"reported_host": row["reported_host"], "host_self_reported": bool(row["host_self_reported"])}
    except (IndexError, KeyError):
        return {}


def row_to_log_entry(row: Any, *, external: bool = False, include_raw: bool = True) -> LogEntry:
    """
    Map a logs row to a LogEntry. The web UI gets the row as stored. external is the form REST
    and MCP return to outside clients and AI assistants: message and raw pass through the
    redactor, an empty host alias reads as the address and a missing app name as "unknown".
    raw is None (and left out of REST responses) unless include_raw.
    """
    raw = row["raw"] if include_raw else None
    if not external:
        return LogEntry(
            id=row["id"],
            timestamp=str(row["timestamp"]),
            received_at=str(row["received_at"]),
            source_ip=row["source_ip"],
            source_alias=row["source_alias"],
            app_name=row["app_name"],
            facility=row["facility"],
            severity=row["severity"],
            message=row["message"],
            raw=raw,
            source_kind=_kind_name(row),
            **_reported(row),
        )
    return LogEntry(
        id=row["id"],
        timestamp=str(row["timestamp"]),
        received_at=str(row["received_at"]),
        source_ip=row["source_ip"],
        source_alias=row["source_alias"] or row["source_ip"],
        app_name=row["app_name"] if row["app_name"] is not None else "unknown",
        facility=row["facility"],
        severity=row["severity"],
        message=redact(row["message"]),
        raw=redact(raw) if raw is not None else None,
        source_kind=_kind_name(row),
        **_reported(row),
    )


def add_fts_filter(where_clauses: list[str], params: dict[str, Any], query: Optional[str]) -> None:
    """Append the FTS5 MATCH clause (and its ``fts_term`` parameter) for a non-empty query."""
    if not (query and query.strip()):
        return
    fts_term = format_fts_query(query)
    if not fts_term.strip():
        where_clauses.append("0")
        return
    where_clauses.append(FTS_MATCH_CLAUSE)
    params["fts_term"] = fts_term
    params["fts_min_rowid"] = 0


def run_newest_first(
    conn: sqlite3.Connection,
    params: dict[str, Any],
    run: Callable[[dict[str, Any]], T],
    oldest_needed: Callable[[T], Optional[str]],
    matches: Callable[[T], int],
    needed: int,
    day_file: bool = False,
) -> T:
    """
    Run a newest-first search ``run(params)``, matching full-text terms in the newest rows first.

    ``run`` executes the count and page statements of one attempt. ``oldest_needed`` returns
    the timestamp of the oldest row the caller needs from that attempt (the last row of a full
    page, with the capped count reached; with too few matches, the search's lower time bound),
    or None when only a search over every row can tell. A window's result is used only when
    every row at least that new lies inside the window, so results are exactly those of a
    search over every row; otherwise a wider window is tried, and the last attempt matches
    every row. ``matches`` is an attempt's capped match count and ``needed`` the count that
    fills a page and the total's cap: windows too small to hold that many at the density just
    seen are skipped, so a rare term goes straight to every row. Queries without a full-text
    term run once, unchanged. conn is the database whose logs table is searched; day_file says
    it is a day file (integer times in ts).
    """
    if "fts_term" not in params:
        return run(params)
    max_id = conn.execute("SELECT MAX(id) FROM logs").fetchone()[0]
    if max_id is not None:
        smallest_useful_span = 0.0
        for span in NEWEST_FIRST_WINDOWS:
            if span < smallest_useful_span:
                continue
            min_rowid = max_id - span + 1
            if min_rowid <= 1:
                break
            result = run({**params, "fts_min_rowid": min_rowid})
            cutoff = oldest_needed(result)
            if cutoff is not None:
                # Rows are mostly in id order, but a late or back-dated row outside the window
                # could still belong on the page. +id keeps SQLite on the timestamp index, read
                # from the cutoff up: the first row older than the window ends the scan, so a
                # window that does not cover the time range fails at once. With no row at or
                # after the cutoff, the window is accepted, which is still exact: no row outside
                # it can belong on the page.
                time_column, cutoff_value = ("ts", iso_to_us(cutoff)) if day_file else ("timestamp", cutoff)
                outside = conn.execute(
                    f"SELECT EXISTS(SELECT 1 FROM logs WHERE {time_column} >= ? AND +id < ?)", (cutoff_value, min_rowid)
                ).fetchone()[0]
                if not outside:
                    return result
            found = matches(result)
            smallest_useful_span = span * needed / found if found else float("inf")
    return run({**params, "fts_min_rowid": 0})


async def run_search_query(
    fn: Callable[[sqlite3.Connection], T],
    request: Optional[Request] = None,
    time_limit: Optional[float] = None,
    limit_detail: Optional[str] = None,
    what: str = "Search",
) -> T:
    """
    Run a log search with run_db_query, stopping its SQLite statements when the client
    disconnects (search as you type abandons each earlier request) or after time_limit seconds
    (SEARCH_TIME_LIMIT_SECONDS unless given, read at each call). Raises HTTP 504 with limit_detail
    (SEARCH_TIME_LIMIT_DETAIL unless given) at the time limit and HTTP 499 on disconnect; other
    database errors propagate unchanged.
    """
    if time_limit is None:
        time_limit = SEARCH_TIME_LIMIT_SECONDS
    if limit_detail is None:
        limit_detail = SEARCH_TIME_LIMIT_DETAIL
    from app.api.deps import run_db_query

    disconnected = threading.Event()
    deadline = time.monotonic() + time_limit

    def _should_interrupt() -> bool:
        return disconnected.is_set() or time.monotonic() > deadline

    task = asyncio.ensure_future(run_db_query(fn, should_interrupt=_should_interrupt))
    try:
        if request is not None:
            await _interrupt_on_disconnect(task, request, disconnected)
        return await task
    except asyncio.CancelledError:
        disconnected.set()
        raise
    except sqlite3.OperationalError as exc:
        if "interrupted" not in str(exc).lower():
            raise
        if disconnected.is_set():
            raise HTTPException(status_code=499, detail="The client closed the request.")
        logger.warning(f"{what} stopped after {time_limit:.0f} s")
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=limit_detail)


async def _interrupt_on_disconnect(task: Awaitable[Any], request: Request, disconnected: threading.Event) -> None:
    """Wait for task, setting disconnected as soon as the request's client goes away."""
    while True:
        done, _ = await asyncio.wait({task}, timeout=DISCONNECT_POLL_SECONDS)
        if done:
            return
        if await request.is_disconnected():
            disconnected.set()
            return


def is_fts_syntax_error(exc: BaseException) -> bool:
    """True when an OperationalError is an FTS5 query parse error (not a lock or I/O error)."""
    message = str(exc).lower()
    return any(marker in message for marker in _FTS_SYNTAX_MARKERS)


def notify_fts_worker() -> None:
    """Wake the FTS indexer so rows committed in the last poll interval are indexed promptly."""
    from app.services.fts_indexer import get_fts_worker

    worker = get_fts_worker()
    if worker is None:
        return
    try:
        worker.notify_new_logs()
    except Exception as exc:
        logger.debug(f"FTS indexer wake-up failed: {exc}")


def execute_with_fts_fallback(
    run: Callable[[dict[str, Any]], T],
    params: dict[str, Any],
    raw_query: Optional[str],
    empty: T,
    on_fallback: Optional[Callable[[str], None]] = None,
) -> T:
    """
    Run ``run(params)``, retrying once with escaped tokens when FTS5 rejects the query syntax.

    ``run`` executes every statement of one attempt (for example a count and a page query,
    or a batched delete loop) with the given parameters. When ``params`` carries an
    ``fts_term``, the FTS indexer is woken first. Only FTS5 syntax errors trigger the retry;
    other OperationalErrors such as "database is locked" propagate to the caller. ``empty``
    is returned when the escaped query has no searchable tokens or is also rejected. When
    ``on_fallback`` is given, it is called with a plain reason if FTS5 rejects the query.
    """
    if "fts_term" not in params:
        return run(params)

    notify_fts_worker()
    try:
        return run(params)
    except sqlite3.OperationalError as exc:
        if not raw_query or not is_fts_syntax_error(exc):
            raise
        if on_fallback is not None:
            on_fallback("query syntax was not accepted")
        fallback_term = escape_fts_tokens(raw_query)
        logger.info(
            f"FTS5 query {params['fts_term']!r} failed ({exc}), falling back to escaped token search."
        )
        if not fallback_term.strip() or fallback_term == params["fts_term"]:
            return empty
        try:
            return run({**params, "fts_term": fallback_term})
        except sqlite3.OperationalError as retry_exc:
            if not is_fts_syntax_error(retry_exc):
                raise
            logger.info(f"Escaped FTS5 query {fallback_term!r} also failed ({retry_exc}).")
            return empty


# The web UI routes accept as many source or app_name values as the facets lists can hold
# (the facets cap is 500), so the UI can always send every value it can show. Longer lists
# are refused early: each value becomes SQL parameters and SQLite rejects statements with
# more than 32,766 of them. REST v1 and MCP use the stricter MAX_API_FILTER_VALUES (each source
# becomes parameters twice, plus its alias expansion).
MAX_UI_FILTER_VALUES = 500
MAX_API_FILTER_VALUES = 50


def check_filter_value_counts(limit: int, **filters: Optional[list[str]]) -> None:
    """Raise HTTP 422 when a multi-value filter lists more than limit values."""
    for name, values in filters.items():
        if len(parse_multi_values(values)) > limit:
            raise HTTPException(
                status_code=422,
                detail=f"Too many '{name}' values: at most {limit} are allowed.",
            )


def check_ui_filter_value_counts(**filters: Optional[list[str]]) -> None:
    """Raise HTTP 422 when a web UI multi-value filter lists more than MAX_UI_FILTER_VALUES values."""
    check_filter_value_counts(MAX_UI_FILTER_VALUES, **filters)


def db_busy_exception(exc: BaseException, action: str) -> HTTPException:
    """Log a database OperationalError and return a generic 503 for the client."""
    logger.warning(f"Database error while {action}: {exc}")
    return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=DB_BUSY_DETAIL)


def context_source_clause(source_alias: Optional[str], source_ip: Optional[str]) -> tuple[str, tuple]:
    """
    WHERE fragment (and parameters) selecting the same host as a context target row.

    ``source_alias`` is NOT NULL and an empty string means "no alias", so alias-less rows
    are matched by ``source_ip`` as well; otherwise every alias-less host would mix into
    the context. The IS NULL branch covers older databases with a nullable column.
    """
    if source_alias is None:
        return "source_alias IS NULL AND source_ip = ? ", (source_ip,)
    if source_alias == "":
        return "source_alias = '' AND source_ip = ? ", (source_ip,)
    return "source_alias = ? ", (source_alias,)
