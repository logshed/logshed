"""
Shared core utility functions for string matching, normalization, and timestamp parsing.
"""

import datetime
import fnmatch
import functools
import json
import os
import re
import zoneinfo
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional


@functools.lru_cache(maxsize=8)
def _load_zone(tz_env: str) -> Optional[datetime.tzinfo]:
    """Resolve the process time zone rules from the TZ value ('' means unset), or None."""
    try:
        if tz_env:
            # Accept the POSIX ':Europe/London' spelling as well as 'Europe/London'.
            return zoneinfo.ZoneInfo(tz_env.lstrip(":"))
        with open("/etc/localtime", "rb") as fh:
            return zoneinfo.ZoneInfo.from_file(fh)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return None


def get_server_tzinfo() -> datetime.tzinfo:
    """
    Return the server's local time zone with its daylight saving rules.

    The zone comes from the TZ environment variable (an IANA name such as Europe/London),
    or from /etc/localtime when TZ is unset. If neither can be read, it falls back to
    today's fixed UTC offset, which is correct today but not across a clock change.
    """
    zone = _load_zone(os.environ.get("TZ", "").strip())
    if zone is not None:
        return zone
    return datetime.datetime.now().astimezone().tzinfo or datetime.timezone.utc


def get_server_timezone_name() -> Optional[str]:
    """
    The IANA name of the server time zone (such as Europe/London), or None when it has none.

    The name comes from TZ (a leading ':' is dropped). A zone read from /etc/localtime carries no
    name, so it is reported as UTC only when it never moves off UTC, and otherwise as None.
    Abbreviations such as BST are never returned: they are not zone names, and their offset
    depends on the date.
    """
    zone = _load_zone(os.environ.get("TZ", "").strip())
    if zone is None:
        return None
    key = getattr(zone, "key", None)
    if key:
        return key
    january = datetime.datetime(2026, 1, 15, tzinfo=zone)
    july = datetime.datetime(2026, 7, 15, tzinfo=zone)
    if not january.utcoffset() and not july.utcoffset():
        return "UTC"
    return None


def zone_from_name(name: Optional[str]) -> Optional[datetime.tzinfo]:
    """The IANA time zone for a name such as Europe/London (a leading ':' is allowed), or None."""
    clean = (name or "").strip().lstrip(":")
    if not clean:
        return None
    return _load_zone(clean)


def format_utc_offset(minutes: int) -> str:
    """A UTC offset in minutes as 'UTC+01:00' or 'UTC-05:30'."""
    sign = "+" if minutes >= 0 else "-"
    hours, mins = divmod(abs(minutes), 60)
    return f"UTC{sign}{hours:02d}:{mins:02d}"


def match_wildcard(pattern: Optional[str], text: Optional[str]) -> bool:
    """
    Case-insensitive wildcard matching supporting '*' and '?'.
    If no wildcard characters exist in pattern, performs an exact case-insensitive match.
    """
    if not pattern or not pattern.strip():
        return True
    if not text:
        return False

    p = pattern.lower().strip()
    t = text.lower().strip()
    if "*" in p or "?" in p:
        return fnmatch.fnmatchcase(t, p)
    return p == t


def wildcard_text_key(text: Optional[str]) -> Optional[str]:
    """The form of text that match_wildcard compares (lowercased, stripped), or None for empty text."""
    return text.lower().strip() if text else None


def compile_wildcard(pattern: Optional[str]) -> Optional[Callable[[str], bool]]:
    """
    match_wildcard for one pattern, prepared once: a function of wildcard_text_key(text) (never
    None) that gives the same result, or None when the pattern is empty and matches any text.
    """
    if not pattern or not pattern.strip():
        return None
    p = pattern.lower().strip()
    if "*" in p or "?" in p:
        match = re.compile(fnmatch.translate(p)).match
        return lambda t: match(t) is not None
    return lambda t: t == p


def split_pattern_list(text: Optional[str]) -> list[str]:
    """
    The patterns in a comma-separated list such as a drop rule's host or app field: trimmed,
    without empty parts, and with later duplicates that differ only in letter case left out.
    """
    if not text:
        return []
    parts: list[str] = []
    seen: set[str] = set()
    for part in text.split(","):
        part = part.strip()
        key = part.lower()
        if part and key not in seen:
            seen.add(key)
            parts.append(part)
    return parts


def normalize_pattern_list(text: Optional[str]) -> Optional[str]:
    """A comma-separated pattern list in its stored form ("a, b"), or None when it holds no pattern."""
    parts = split_pattern_list(text)
    return ", ".join(parts) if parts else None


def compile_wildcard_list(text: Optional[str]) -> Optional[Callable[[str], bool]]:
    """
    compile_wildcard for a comma-separated list: a function of wildcard_text_key(text) that is
    true when any pattern in the list matches, or None when the list is empty and matches any text.
    """
    parts = split_pattern_list(text)
    if not parts:
        return None
    if len(parts) == 1:
        return compile_wildcard(parts[0])
    exact = frozenset(p.lower() for p in parts if "*" not in p and "?" not in p)
    wild = [p.lower() for p in parts if "*" in p or "?" in p]
    if not wild:
        return exact.__contains__
    match = re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in wild)).match
    if not exact:
        return lambda t: match(t) is not None
    return lambda t: t in exact or match(t) is not None


def compile_host_list(text: Optional[str]) -> Optional[Callable[[Optional[str], Optional[str]], bool]]:
    """
    The host match of drop rules, alert rules' host filter and the like: a function of the
    wildcard_text_key forms of a log's host name (source_alias) and address (source_ip) that is
    true when any pattern in the comma-separated list matches either, or None when the list is
    empty and matches any host. The host name is what the Console shows, so it is a self-reported
    name for a syslog sender with no alias.
    """
    match = compile_wildcard_list(text)
    if match is None:
        return None
    return lambda alias_key, ip_key: (alias_key is not None and match(alias_key)) or (
        ip_key is not None and match(ip_key)
    )


def parse_iso_to_utc_datetime(val: Any) -> Optional[datetime.datetime]:
    """Parse ISO-8601 string or numeric timestamp to timezone-aware UTC datetime."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        try:
            return datetime.datetime.fromtimestamp(float(val), tz=datetime.timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(val, datetime.datetime):
        if val.tzinfo is None:
            return val.replace(tzinfo=datetime.timezone.utc)
        return val.astimezone(datetime.timezone.utc)
    try:
        clean_str = str(val).strip().replace("Z", "+00:00")
        if not clean_str:
            return None
        dt = datetime.datetime.fromisoformat(clean_str)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        return None


def parse_iso_to_epoch(ts_val: Any, fallback: Optional[float] = None) -> float:
    """
    Parse an ISO-8601 timestamp string or datetime object into a UTC epoch timestamp.
    Returns fallback (defaulting to 0.0 if None) when parsing fails or input is empty.
    """
    default_fallback = 0.0 if fallback is None else fallback
    dt = parse_iso_to_utc_datetime(ts_val)
    if dt is not None:
        return dt.timestamp()
    return default_fallback


def parse_multi_values(values: Optional[list[str]]) -> list[str]:
    """
    Parse query parameters that may be passed repeatedly or comma-separated.
    e.g. ['pve1,pve2', 'pve3'] -> ['pve1', 'pve2', 'pve3']
    """
    if not values:
        return []
    result: list[str] = []
    for item in values:
        if not item:
            continue
        for part in item.split(","):
            part = part.strip()
            if part and part not in result:
                result.append(part)
    return result


# system_settings key holding a JSON list of the aliases of deleted Docker hosts and the old
# aliases of renamed ones, kept by 1.4.x and 1.5.x. Rows of the legacy logs table (stored before
# 1.4.0) have no source kind, so this list keeps those hosts' old container logs classed as Docker
# while the recovery screen converts them. It is deleted with the legacy table.
FORMER_DOCKER_ALIASES_KEY = "former_docker_aliases"

# Every source_alias that marks a row as Docker output: the alias of each Docker host (enabled or
# not), each former Docker alias and the built-in "docker". This
# one statement is the definition: SQL uses it in IN and NOT IN, and load_docker_source_aliases runs
# it. Only non-empty text is returned, so a damaged setting can never put NULL into NOT IN.
DOCKER_ALIASES_SQL = (
    "SELECT trim(source_alias) FROM docker_endpoints WHERE trim(source_alias) != ''"
    " UNION SELECT trim(value) FROM json_each(COALESCE((SELECT value FROM system_settings"
    f" WHERE key = '{FORMER_DOCKER_ALIASES_KEY}' AND json_valid(value) AND json_type(value) = 'array'), '[]'))"
    " WHERE type = 'text' AND trim(value) != ''"
    " UNION SELECT 'docker'"
)


def load_former_docker_aliases(conn: Any) -> list[str]:
    """The aliases of deleted Docker hosts and the old aliases of renamed ones, oldest first."""
    try:
        row = conn.execute(
            "SELECT value FROM system_settings WHERE key = ?", (FORMER_DOCKER_ALIASES_KEY,)
        ).fetchone()
        values = json.loads(row[0]) if row and row[0] else []
    except Exception:
        return []
    if not isinstance(values, list):
        return []
    return [v.strip() for v in values if isinstance(v, str) and v.strip()]


def load_docker_source_aliases(conn: Any) -> set[str]:
    """
    Return the source_alias values that mark a log row as Docker container output (the rows of
    DOCKER_ALIASES_SQL): every Docker host alias, the former Docker aliases and "docker".

    Syslog and Docker rows from the same machine share a source_ip, so this set is what
    keeps them apart. Matching is exact (as in SQL `IN`), never case-insensitive.
    """
    try:
        return {"docker"} | {str(r[0]) for r in conn.execute(DOCKER_ALIASES_SQL).fetchall() if r[0]}
    except Exception:
        return {"docker"}


# The host name of LogShed's own logs, which no syslog sender may take either
INTERNAL_HOST_NAME = "logshed"


def load_taken_host_names(conn: Any) -> frozenset[str]:
    """
    Every host name a configured host uses, lowercased: the Docker host names
    (load_docker_source_aliases), the syslog host aliases and LogShed's own. A HOSTNAME a
    syslog sender reports is never shown when it is one of these.
    """
    names = {a.lower() for a in load_docker_source_aliases(conn)} | {INTERNAL_HOST_NAME}
    # syslog_hosts also holds hosts named by client certificate only, which host_aliases (one row
    # per address) leaves out; before schema 6 there is only host_aliases
    for query in ("SELECT alias FROM syslog_hosts", "SELECT alias FROM host_aliases"):
        try:
            names.update(str(r[0]).strip().lower() for r in conn.execute(query) if r[0])
            break
        except Exception:
            continue
    return frozenset(names)


@dataclass(frozen=True)
class AliasIndex:
    """
    The host names that log filters, the live stream and the facets read: each configured syslog
    host alias with its address, and the names that mark a row as Docker output
    (load_docker_source_aliases). Load it once per request with AliasIndex.load(conn).
    """

    alias_by_ip: dict[str, str] = field(default_factory=dict)
    docker_aliases: frozenset[str] = frozenset({"docker"})
    # Each name or address, exact and folded to lower case, mapped to its alias pair
    _exact: dict[str, frozenset[str]] = field(default_factory=dict)
    _folded: dict[str, frozenset[str]] = field(default_factory=dict)

    @classmethod
    def load(cls, conn: Any) -> "AliasIndex":
        """Read host_aliases and the Docker names; an unreadable host_aliases table gives an empty index."""
        try:
            rows = conn.execute("SELECT ip, alias FROM host_aliases").fetchall()
        except Exception:
            return cls()
        alias_by_ip: dict[str, str] = {}
        exact: dict[str, set[str]] = {}
        folded: dict[str, set[str]] = {}
        for row in rows:
            ip = str(row[0]).strip() if row[0] is not None else ""
            alias = str(row[1]).strip() if row[1] is not None else ""
            if ip and alias:
                alias_by_ip[ip] = alias
            pair_items = {item for item in (ip, alias) if item}
            for item in pair_items:
                folded.setdefault(item.lower(), set()).update(pair_items)
                exact.setdefault(item, set()).update(pair_items)
        return cls(
            alias_by_ip=alias_by_ip,
            docker_aliases=frozenset(load_docker_source_aliases(conn)),
            _exact={k: frozenset(v) for k, v in exact.items()},
            _folded={k: frozenset(v) for k, v in folded.items()},
        )

    def is_docker(self, source_alias: Optional[str], source_ip: Optional[str], source_kind: Optional[str] = None) -> bool:
        """
        True when a row is Docker container output: by its source kind when it has one (rows in
        day files), otherwise by its alias and address (rows stored before 1.4.0).
        """
        if source_kind:
            return source_kind == "docker"
        return source_ip == "docker" or bool(source_alias and source_alias in self.docker_aliases)

    def expand(self, sources: Optional[list[str]]) -> list[str]:
        """
        Symmetrically expand source names or IPs using the configured host aliases.
        For each source, adds its corresponding IP and alias equivalents (bidirectionally and
        case-insensitively), ensuring queries and deletion filters match both raw IPs and
        historical alias spellings without requiring costly unindexed SQL functions.

        A source that is exactly a Docker host alias only expands through an exact host alias
        match, so a syslog alias spelled the same apart from letter case (for the same machine)
        never pulls that host's syslog logs into a Docker host filter.
        """
        parsed = parse_multi_values(sources)
        if not parsed:
            return []
        expanded: set[str] = set(parsed)
        for item in parsed:
            matches = self._exact.get(item) if item in self.docker_aliases else self._folded.get(item.lower())
            if matches:
                expanded.update(matches)
        return sorted(expanded)


def expand_source_aliases(
    sources: Optional[list[str]],
    conn: Optional[Any] = None,
) -> list[str]:
    """
    AliasIndex.expand with the index read from conn. Without a connection, the parsed sources
    are returned deduplicated and unexpanded.
    """
    if conn is None:
        return parse_multi_values(sources)
    if not parse_multi_values(sources):
        return []
    return AliasIndex.load(conn).expand(sources)


# Reserved FTS5 syntax operators
_FTS_OPERATORS = {"AND", "OR", "NOT", "NEAR"}
# Strict allowlist of searchable columns in logs_fts virtual table
_FTS_ALLOWED_COLUMNS = {"app_name", "source_alias", "message"}
# Shorthand prefixes the live stream matcher also accepts, mapped to their FTS column
_FTS_COLUMN_ALIASES = {
    "app": "app_name",
    "host": "source_alias",
    "source": "source_alias",
    "msg": "message",
}


# Search as you type matches a term as the start of a word only from this many characters on.
# A one or two letter prefix (e*, er*) merges the doclists of thousands of words on every
# keystroke, so shorter terms match whole words unless the user types the * themselves.
MIN_AUTO_PREFIX_LENGTH = 3


def _auto_prefix(fts_term: str, typed: str) -> str:
    """Append the search-as-you-type '*' to fts_term when the typed term is long enough."""
    return f"{fts_term}*" if len(typed) >= MIN_AUTO_PREFIX_LENGTH else fts_term


def _needs_fts_quoting(value: str) -> bool:
    """
    True when FTS5 cannot take value as a bare word: it holds a character other than a letter,
    digit, '_' or a non-ASCII character (dots and hyphens in IPs and host names, '=', '/', '@').
    FTS5's own '+' and a leading '^' (start of a column) stay as typed.
    """
    body = value[1:] if value.startswith("^") else value
    return any(not (ch.isalnum() or ch == "_" or ch == "+" or ord(ch) > 127) for ch in body)


def escape_fts_tokens(query_str: str) -> str:
    """
    Fallback token cleaner that wraps words in quotes with wildcard suffix
    to handle malformed user input without causing FTS5 syntax errors.
    """
    q = query_str.strip()
    if not q:
        return ""
    words = q.split()
    tokens = []
    for w in words:
        clean = w.replace('"', '').replace("'", '').replace('*', '').replace('\x00', '').strip()
        if clean:
            tokens.append(_auto_prefix(f'"{clean}"', clean))
    return " ".join(tokens)


# A quoted phrase, a column filter (its value may be quoted), a parenthesis or a bare term
_FTS_TOKEN_PATTERN = re.compile(r'("[^"]*"|\'[^\']*\'|[a-zA-Z_]+:(?:"[^"]*"|[^\s()]+)|\(|\)|[^\s()]+)')


def format_fts_query_with_reason(query_str: str) -> tuple[str, Optional[str]]:
    """
    Format user query for FTS5 search, returning ``(fts_query, fallback_reason)``.

    ``fallback_reason`` is ``None`` when the query parsed as an FTS5 expression, or a short
    plain-English reason when it fell back to quoted plain words (unbalanced quotes or brackets,
    a leading wildcard, an operator without an operand, an incomplete column filter, or brackets
    attached to a word).
    """
    q = query_str.strip()
    if not q:
        return "", None

    # Special FTS5 query syntax: queries starting with '*' trigger unknown special query errors
    if q.startswith("*"):
        return escape_fts_tokens(q), "a leading * is not supported"

    bracket_error = _fts_brackets_error(q)
    if bracket_error is not None:
        return escape_fts_tokens(q), bracket_error

    formatted_tokens = []
    spaced_before = []
    last_end = 0
    for match in _FTS_TOKEN_PATTERN.finditer(q):
        token = match.group(0).strip()
        if not token:
            continue
        formatted = _format_fts_token(token)
        if formatted is None:
            col = token.split(":", 1)[0]
            return escape_fts_tokens(q), f"{col}: needs a value"
        formatted_tokens.append(formatted)
        spaced_before.append(q[last_end:match.start()].strip() == "" and match.start() > last_end)
        last_end = match.end()

    formatted_tokens = _with_group_ands(formatted_tokens, spaced_before)
    seq_error = _fts_sequence_error(formatted_tokens)
    if seq_error is not None:
        return escape_fts_tokens(q), seq_error
    return " ".join(formatted_tokens), None


def format_fts_query(query_str: str) -> str:
    """
    Format user query for FTS5 search with prefix matching.
    - Strict allowlist for valid column prefixes (app_name, source_alias, message) and operators.
    - If search query contains unbalanced quotes or syntax errors, fall back cleanly
      to escaped token prefix queries so queries never trigger an unhandled OperationalError.
    - If user entered quoted phrases (e.g. "exact phrase"), preserve them.
    - If terms do not end in '*' and are not boolean operators (AND, OR, NOT, NEAR),
      automatically append '*' for search-as-you-type prefix matching, from
      MIN_AUTO_PREFIX_LENGTH characters on (shorter terms match whole words).
    - If column filters are used (e.g. app_name:nginx), apply wildcard to the value.
    - The shorthand prefixes app:, host:, source: and msg: (any case) map to app_name,
      source_alias, source_alias and message, matching the live stream filter.
    - Terms containing '.' or '-' (IP addresses, host names such as pve-node2) are quoted.
    - A parenthesised group beside a term or another group gets an explicit AND, which FTS5 needs.
    """
    return format_fts_query_with_reason(query_str)[0]


def _fts_brackets_error(q: str) -> Optional[str]:
    """None when q's quotes pair up and its parentheses nest correctly, else a plain reason."""
    if q.count('"') % 2 != 0 or q.count("'") % 2 != 0:
        return "unbalanced quotes"
    depth = 0
    for char in q:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return "unbalanced brackets"
    if depth != 0:
        return "unbalanced brackets"
    return None


def _fts_brackets_balanced(q: str) -> bool:
    """True when q's double and single quotes pair up and its parentheses nest correctly."""
    return _fts_brackets_error(q) is None


def _format_fts_token(token: str) -> Optional[str]:
    """
    One token of a user query in FTS5 syntax, or None when the query must fall back to
    escaped tokens (an incomplete column filter while the user is still typing).
    """
    if token.startswith(('"', "'")) or token in ("(", ")"):
        return token
    if token.upper() in _FTS_OPERATORS:
        return token.upper()
    if ":" not in token:
        return _format_fts_term(token)

    col, val = token.split(":", 1)
    col_lower = col.lower()
    col_lower = _FTS_COLUMN_ALIASES.get(col_lower, col_lower)
    if col_lower not in _FTS_ALLOWED_COLUMNS:
        # Column is not allowlisted - treat as literal token wrapped in quotes
        clean_token = token.replace('"', '""')
        if clean_token.endswith("*") and not clean_token.startswith("*"):
            return f'"{clean_token[:-1]}"*'
        return _auto_prefix(f'"{clean_token}"', token)
    if not val or val == "*":
        # Incomplete column filter while user is typing (e.g. "app_name:" or "app_name:*")
        return None
    if val.startswith(('"', "'")):
        return f"{col_lower}:{val}"
    return _format_fts_term(val, f"{col_lower}:")


def _format_fts_term(term: str, column: str = "") -> str:
    """
    A bare term (or a column filter's value, after column, such as "app_name:") as an FTS5
    prefix query: quoted when it has a leading '*' or characters FTS5 splits on, with the
    search-as-you-type '*' from MIN_AUTO_PREFIX_LENGTH characters on.
    """
    if term.startswith("*"):
        clean = term.replace('"', '""')
        return f'{column}"{clean}"*'
    if term.endswith("*"):
        core = term[:-1].replace('"', '""')
        return f'{column}"{core}"*' if _needs_fts_quoting(core) else f"{column}{core}*"
    clean = term.replace('"', '""')
    if _needs_fts_quoting(clean):
        return _auto_prefix(f'{column}"{clean}"', term)
    return _auto_prefix(f"{column}{clean}", term)


def _with_group_ands(tokens: list[str], spaced_before: list[bool]) -> list[str]:
    """
    tokens with AND between a parenthesised group and a term or another group a space apart.
    FTS5 takes words side by side as AND, but rejects "(a OR b) c" and "c (a OR b)" without it.
    A bracket glued to a word, as in pasted log text such as error(5), gets no AND, so the
    query falls back to quoted words as it always did.
    """
    out: list[str] = []
    for token, spaced in zip(tokens, spaced_before):
        if out and spaced:
            prev = out[-1]
            ends_operand = prev == ")" or (prev not in _FTS_OPERATORS and prev != "(")
            starts_operand = token == "(" or (token not in _FTS_OPERATORS and token != ")")
            if ends_operand and starts_operand and (prev == ")" or token == "("):
                out.append("AND")
        out.append(token)
    return out


def _fts_sequence_error(tokens: list[str]) -> Optional[str]:
    """
    None when formatted tokens make a well-formed FTS5 expression, else a plain reason why the
    query must fall back to plain words.
    """
    non_parens = [t for t in tokens if t not in ("(", ")")]
    if not non_parens:
        return "empty brackets"
    if non_parens[0] in _FTS_OPERATORS:
        return f"{non_parens[0]} needs a word before it"
    if non_parens[-1] in _FTS_OPERATORS:
        return f"{non_parens[-1]} needs a word after it"
    for t1, t2 in zip(tokens, tokens[1:]):
        if t1 in _FTS_OPERATORS and t2 in _FTS_OPERATORS:
            return f"{t1} and {t2} cannot sit side by side"
        if t1 == "(" and t2 in _FTS_OPERATORS:
            return f"{t2} needs a word before it"
        if t1 in _FTS_OPERATORS and t2 == ")":
            return f"{t1} needs a word after it"
        if t1 == "(" and t2 == ")":
            return "empty brackets"
        # Term directly before '(' without operator
        if t1 not in _FTS_OPERATORS and t1 != "(" and t2 == "(":
            return "brackets need a space around them"
        # Term directly after ')' without operator
        if t1 == ")" and t2 not in _FTS_OPERATORS and t2 != ")":
            return "brackets need a space around them"
    return None


def _is_valid_fts_sequence(tokens: list[str]) -> bool:
    """
    True when formatted tokens make a well-formed FTS5 expression: at least one term, no
    operator at either end, beside another operator or inside a parenthesis edge, no empty
    parentheses, and an operator between a term and a parenthesised group.
    """
    return _fts_sequence_error(tokens) is None


SEVERITY_NAME_MAP: dict[str, int] = {
    "emerg": 0,
    "emergency": 0,
    "alert": 1,
    "crit": 2,
    "critical": 2,
    "fatal": 2,
    "panic": 2,
    "err": 3,
    "error": 3,
    "warn": 4,
    "warning": 4,
    "notice": 5,
    "info": 6,
    "informational": 6,
    "log": 6,
    "debug": 7,
    "trace": 7,
    "verbose": 7,
}

# Level words in brackets also include Serilog's three-letter levels ([INF], [WRN]) and MariaDB's
# [Note]. These are read only in brackets, where they cannot be an ordinary word of the message.
BRACKETED_LEVELS: dict[str, int] = {
    **SEVERITY_NAME_MAP,
    "vrb": 7,
    "dbg": 7,
    "inf": 6,
    "wrn": 4,
    "ftl": 2,
    "note": 5,
}

SEVERITY_LABELS: dict[int, str] = {
    0: "emergency",
    1: "alert",
    2: "critical",
    3: "error",
    4: "warning",
    5: "notice",
    6: "info",
    7: "debug",
}


def resolve_severity(val: Any) -> Optional[int]:
    """
    Resolve a severity parameter (integer 0-7, numeric string, or name such as
    'error', 'warning', 'info', 'crit', 'debug') to an RFC 5424 integer level (0-7).
    Returns None if val is None or empty. Raises ValueError if invalid.
    """
    if val is None or type(val).__name__ == "Query":
        return None
    if isinstance(val, int):
        if 0 <= val <= 7:
            return val
        raise ValueError(f"Severity integer must be between 0 and 7, got {val}")
    s = str(val).strip().lower()
    if not s:
        return None
    if s.isdigit():
        iv = int(s)
        if 0 <= iv <= 7:
            return iv
        raise ValueError(f"Severity integer must be between 0 and 7, got {iv}")
    if s in SEVERITY_NAME_MAP:
        return SEVERITY_NAME_MAP[s]
    raise ValueError(
        f"Unknown severity name '{val}'. Valid options: emergency, alert, critical, error, warning, notice, info, debug"
    )


def format_severity_label(severity: Optional[int]) -> str:
    """Format numeric RFC 5424 severity (0-7) to a standard human-readable lowercase label."""
    if severity is None or type(severity).__name__ == "Query":
        return "unknown"
    return SEVERITY_LABELS.get(severity, "unknown")


_RE_RELATIVE_TIME = re.compile(
    r"^(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days|w|week|weeks)$",
    re.IGNORECASE,
)


def _local_midnight_utc(days_back: int = 0) -> datetime.datetime:
    """Return midnight (in the process local time zone) of the date ``days_back`` days ago, in UTC."""
    local_date = datetime.datetime.now().astimezone().date() - datetime.timedelta(days=days_back)
    # A naive datetime is read as local time, so astimezone() applies the zone's rules for
    # that date (including daylight saving time).
    local_midnight = datetime.datetime.combine(local_date, datetime.time.min)
    return local_midnight.astimezone(datetime.timezone.utc)


def parse_relative_or_iso_time(val: Any) -> Optional[str]:
    """
    Parse a relative time string (e.g. '15m', '1h', '24h', '7d', 'since_midnight', 'today', 'yesterday')
    or an ISO-8601 string into an ISO-8601 UTC string.
    Returns None if val is None or empty. Raises ValueError if format is unrecognized.
    """
    if val is None or type(val).__name__ == "Query":
        return None
    if isinstance(val, (int, float)):
        dt = datetime.datetime.fromtimestamp(float(val), tz=datetime.timezone.utc)
        return dt.isoformat()
    if isinstance(val, datetime.datetime):
        if val.tzinfo is None:
            val = val.replace(tzinfo=datetime.timezone.utc)
        return val.astimezone(datetime.timezone.utc).isoformat()

    clean = str(val).strip()
    if not clean:
        return None

    clean_lower = clean.lower()
    now_utc = datetime.datetime.now(datetime.timezone.utc)

    # Human relative keywords: "today" starts at midnight in the server's local time zone
    # (the zone the UI reports as server_tz_name), converted to UTC. Midnight is built from
    # the local date, not by subtracting hours, so days with a DST change stay correct.
    if clean_lower in ("since_midnight", "today"):
        return _local_midnight_utc(days_back=0).isoformat()
    if clean_lower == "yesterday":
        return _local_midnight_utc(days_back=1).isoformat()

    # Relative duration pattern (e.g., "1h", "30m", "24h", "7d")
    m = _RE_RELATIVE_TIME.match(clean)
    if m:
        num = int(m.group(1))
        unit = m.group(2).lower()
        if unit.startswith("s"):
            delta = datetime.timedelta(seconds=num)
        elif unit.startswith("m"):
            delta = datetime.timedelta(minutes=num)
        elif unit.startswith("h"):
            delta = datetime.timedelta(hours=num)
        elif unit.startswith("d"):
            delta = datetime.timedelta(days=num)
        elif unit.startswith("w"):
            delta = datetime.timedelta(weeks=num)
        else:
            delta = datetime.timedelta(minutes=num)
        return (now_utc - delta).isoformat()

    # Check ISO-8601 parsing
    parsed_dt = parse_iso_to_utc_datetime(clean)
    if parsed_dt is not None:
        return parsed_dt.isoformat()

    try:
        clean_std = clean.replace(" ", "T").replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(clean_std)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.astimezone(datetime.timezone.utc).isoformat()
    except Exception:
        raise ValueError(
            f"Invalid time format '{val}'. Expected relative duration (e.g. '1h', '24h', 'since_midnight') "
            "or ISO-8601 timestamp."
        )


# How many unknown names, and how much of each, a refusal repeats back
MAX_UNKNOWN_NAMES_SHOWN = 5
MAX_UNKNOWN_NAME_CHARS = 40


def unknown_names_message(kind: str, given: Iterable[str], accepted: Iterable[str], where: str) -> Optional[str]:
    """
    Why a request with names its endpoint or tool does not have is refused, listing the ones it has,
    or None when every name is known. kind is "parameter" or "argument".
    """
    names = sorted(set(accepted))
    unknown = sorted(set(given) - set(names))
    if not unknown:
        return None
    shown = ", ".join(name[:MAX_UNKNOWN_NAME_CHARS] for name in unknown[:MAX_UNKNOWN_NAMES_SHOWN])
    if len(unknown) > MAX_UNKNOWN_NAMES_SHOWN:
        shown += f" and {len(unknown) - MAX_UNKNOWN_NAMES_SHOWN} more"
    plural = "s" if len(unknown) > 1 else ""
    accepts = f"accepts: {', '.join(names)}" if names else f"accepts no {kind}s"
    return f"Unknown {kind}{plural}: {shown}. {where} {accepts}."
