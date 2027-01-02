"""
Online log template miner (Drain) using the Python standard library.

Groups log messages per application into templates by replacing variable tokens
(numbers, addresses, URLs, paths, UUIDs, hex and long opaque tokens) with ``<*>``
and clustering tokens of the same length in a fixed-depth prefix tree. Before the line
is split into words, a bracketed span, a JSON string value or a file path that contains
spaces (a media title, a folder name) becomes one ``<**>`` token, so titles of different
lengths share one template. In an HTTP access line, the status code after a method and path,
or after a protocol token, stays as it is, and lines with different codes never merge.

A template with exactly one bare ``<**>`` is variable: it matches lines of any length that keep
its words before and after the ``<**>``. Such templates come from the premasking above, or from
merging two lines of different lengths that share a strong prefix and suffix (``Report for <**>
sent to SABnzbd``), and are kept apart from the length tree.
"""

from dataclasses import dataclass, field
from functools import lru_cache
from itertools import product
import json
import re
import time
from typing import Optional

WILD = "<*>"
# One token standing for several words: a bracketed span, a JSON string value or a file path with spaces in it
WILD_MULTI = "<**>"
DEFAULT_SIMILARITY = 0.4
DEFAULT_DEPTH = 2
DEFAULT_CAP_PER_APP = 500
MAX_CHILDREN = 100
MAX_TOKENS = 80
MAX_LINE_CHARS = 2000
MAX_SAMPLE_CHARS = 500
# How a word up to this long is masked is remembered (longer ones are mostly identifiers, seen once)
MAX_REMEMBERED_WORD = 64
# The cap counts only an app's patterns seen in this many seconds before the line being mined, so
# a burst of one-off lines does not leave the app on its overflow pattern for the whole retention
CAP_RECENT_SECONDS = 7 * 86400
# At most one recount of an app's recent patterns per this many seconds while it is at the cap
CAP_RECOUNT_INTERVAL = 60.0

_RE_DIGIT = re.compile(r"\d")
_RE_HEX_OR_UUID = re.compile(
    r"^(?:0x)?[0-9a-fA-F]{8,}$"
    r"|^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
    r"|^(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}$"
)
_RE_URL = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://\S+$")
_RE_PATH = re.compile(r"^(?:~|\.\.?|)/[^\s/]+(?:/[^\s]*)+$")
# Characters of an IPv6 address written without dotted IPv4 (one with digits is masked anyway)
_IPV6_CHARS = "0123456789abcdefABCDEF:"
_RE_OPAQUE_TOKEN = re.compile(r"^[A-Za-z0-9_+/\-]{24,}={0,2}$")
# A CamelCase name (ClientConnectorCertificateError, HTTPServerError): kept, not masked as opaque
_RE_CAMEL_CASE = re.compile(r"^[a-z]*(?:[A-Z]{1,6}[a-z]{2,})+[A-Z]{0,6}$")
# Characters that make a token an identifier (a domain, address, path, user or logger name)
_IDENTIFIER_CHARS = frozenset(".@:/")
_RE_KEY_VALUE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]{0,40}=)(.+)$")
_RE_QUOTED = re.compile(r'^(".*?"|\'.*?\')([,;:]?)$')
# Whole words as the day files' full-text index (unicode61) splits them: letters and digits of any
# script, so a German or French word is one term, not fragments between its accented letters
_RE_FTS_WORD = re.compile(r"[^\W_]{3,}")
# A bracketed span with a space inside, with no brackets nested in it
_RE_SPACED_BRACKET = re.compile(r"\[[^\[\]\s]*\s[^\[\]]*\]")
# A JSON string value with a space in it: '"key":' (and any spaces), then the quoted value
_RE_SPACED_JSON_VALUE = re.compile(r'(":\s*")((?:[^"\\\s]|\\.)*\s(?:[^"\\]|\\.)*)"')
# Where a file path starts: a "/" (or "~/", "./", "../") at the start of a word or after "=", a quote or "("
_RE_PATH_START = re.compile(r"(?<![^\s=\"'(])(?:~|\.\.?)?/[^\s/,;\"']")
_RE_WORD = re.compile(r"\S+")
_RE_QUOTE = re.compile(r"[\"']")
_RE_NEXT_WORD = re.compile(r"\s+(\S+)")
# A file name's extension, with a letter first so a version number ("v1.2") is not one
_RE_EXTENSION = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,4}$")
# A protocol and version ("HTTP/1.1"): not part of a path before it
_RE_PROTOCOL_VERSION = re.compile(r"^[A-Za-z]+/[\d.]+$")
# Host name endings, so "from server.local" does not end a path as a file name would
_HOST_SUFFIXES = frozenset(("local", "lan", "home", "internal", "localdomain", "arpa", "com", "net", "org", "io"))
# A protocol and version before an HTTP status code ("HTTP/1.1"", "HTTP/2", and RTSP and SIP,
# which share HTTP's codes); other protocols ("TLS/1.3 256") keep their numbers masked
_RE_HTTP_PROTOCOL = re.compile(r"^(?:HTTP|RTSP|SIP)/\d(?:\.\d)?$")
# A word that may be a status code, so most lines skip the status check (a literal space first is
# about twice as fast to search for as any whitespace). Only a fast skip: a line with no such word
# after a space keeps every number masked, but once one is found every word is checked, so a
# status code after a tab is kept only when the line also has a 3-digit word after a space
_RE_STATUS_WORD = re.compile(r" [1-5]\d\d(?: |$)")
_HTTP_METHODS = frozenset(("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "CONNECT", "TRACE"))
# Log level words: not anchors for a cross-length merge, since nearly every line has one
_LEVEL_TAGS = frozenset((
    "trace", "debug", "dbg", "info", "inf", "information", "notice", "warn", "warning", "wrn", "error", "err",
    "eror", "fatal", "ftl", "critical", "crit", "alert", "emerg", "verbose", "vrb",
))
# How many words around a variable template's <**> must stay the same: this many before it and
# after it, or PREFIX_ONLY_FLOOR before it
ANCHOR_FLOOR = 3
PREFIX_ONLY_FLOOR = 5
# How many words after its first a spaced path may run to
_MAX_PATH_WORDS = 30

# JSON keys commonly holding the primary human-readable message (matches frontend formatters.ts)
_JSON_MSG_KEYS = ("msg", "message", "Message", "text", "error", "err")


def extract_pattern_text(message: str) -> str:
    """
    Extract the first line to mine from a stored log message.
    For a JSON object line with a non-empty string message field, mine that field
    so JSON logs form readable templates rather than raw punctuation.
    """
    if not message:
        return ""
    first = message.split("\n", 1)[0]
    stripped = first.lstrip()
    if stripped.startswith("{") and stripped.endswith("}") and len(stripped) <= 8192:
        try:
            obj = json.loads(stripped)
        except (ValueError, TypeError):
            obj = None
        if isinstance(obj, dict):
            for key in _JSON_MSG_KEYS:
                val = obj.get(key)
                if isinstance(val, str) and val.strip():
                    return val.split("\n", 1)[0][:MAX_LINE_CHARS]
    return first[:MAX_LINE_CHARS]


def _is_file_name(word: str) -> bool:
    """A name with one extension ("Heat Wave (1995).mkv"), not a host ("server.local")."""
    return word.count(".") == 1 and bool(_RE_EXTENSION.search(word)) and word.rsplit(".", 1)[1].lower() not in _HOST_SUFFIXES


def _continues_path(word: str) -> bool:
    """
    Whether a word with "/" in it goes on with a path that has spaces: it ends with "/", has two
    "/" and a letter ("Show/Season 1/"), names a capitalised folder after its "/" ("TV Shows/Dune")
    or a file ("my media/file.mkv"). Words such as "read/write", "text/html", "3/5" and
    "12/14/2026" are not, so a path with no spaces keeps the words after it.
    """
    if "/" not in word:
        return False
    if word.endswith("/") or (word.count("/") >= 2 and any(c.isalpha() for c in word)):
        return True
    after = word.rsplit("/", 1)[1]
    return (after[:1].isupper() and not after.isupper()) or _is_file_name(after)


def _mask_spaced_paths(text: str) -> str:
    """
    Replace each file path that has spaces in it with ``<**>``. A path runs from its first word
    over the next words up to the last one that goes on with the path (``_continues_path``), or to a file name with
    one extension that ends the run ("/data/movies/Sense and Sensibility (2026)/Sense and
    Sensibility (2026) - WEBDL-2160p.mkv, Id: 5"). A run stops at a comma, ";" or ":" after a
    word, at a quote (open "/x/My File.txt" gives "<**>"), at the end of the line, at a URL or a
    protocol version ("HTTP/1.1"), or at a word starting with "/" (the next path). A trailing ",", ";" or ":" stays outside, so
    "Path: <**>, Id: <*>" keeps its comma. Words after a path with no "/" in them ("/media/tv for
    new files", "GET /api/items 200 from server.local") stay words.
    """
    out: list[str] = []
    pos = 0
    i = 0
    text_end = len(text.rstrip())
    while True:
        m = _RE_PATH_START.search(text, i)
        if m is None:
            break
        start = m.start()
        first = _RE_WORD.match(text, start).group(0)
        j = start + len(first)
        i = j
        if first[-1] in ",;:\"'":
            continue
        end = 0
        for _ in range(_MAX_PATH_WORDS):
            w = _RE_NEXT_WORD.match(text, j)
            if w is None:
                break
            word = w.group(1)
            if word.startswith("/"):
                break
            quote = _RE_QUOTE.search(word)
            core = (word[: quote.start()] if quote else word).rstrip(",;:")
            last = bool(quote) or core != word or w.end() >= text_end
            if "://" in core or _RE_PROTOCOL_VERSION.match(core):
                break
            if _continues_path(core) or (last and _is_file_name(core)):
                end = w.start(1) + len(core)
            if last:
                break
            j = w.end()
        if end:
            out.append(text[pos:start])
            out.append(WILD_MULTI)
            pos = i = end
    if not out:
        return text
    out.append(text[pos:])
    return "".join(out)


def _premask(text: str) -> str:
    """
    Make each spaced bracketed span ``[<**>]``, each spaced JSON string value ``"<**>"`` and each
    spaced path ``<**>``, before splitting on spaces. Other quoted phrases ("connection refused")
    stay words, so a constant message keeps its own pattern.
    """
    if '":' in text:
        text = _RE_SPACED_JSON_VALUE.sub(r'\1' + WILD_MULTI + '"', text)
    if "[" in text and "]" in text:
        text = _RE_SPACED_BRACKET.sub("[" + WILD_MULTI + "]", text.replace("][", "] ["))
    if "/" in text:
        text = _mask_spaced_paths(text)
    return text


def _looks_like_ipv6(core: str) -> bool:
    """Hex digits and colons, with two colons after the first two characters. A plain test, as a
    regex for it backtracks for seconds on one word of many colons."""
    return core.count(":", 2) >= 2 and not core.strip(_IPV6_CHARS)


def _looks_like_email(core: str) -> bool:
    """One "@" with text before it, a dot inside the part after it and no whitespace. A plain
    test, as a regex for it takes time growing with the square of the word's length."""
    local, at, domain = core.partition("@")
    return bool(at and local) and "@" not in domain and "." in domain[1:-1] and not any(c.isspace() for c in core)


def _is_variable_value(val: str) -> bool:
    """Return True when a token (or key=value right-hand side) looks like a variable."""
    if not val:
        return False
    # Strip surrounding quotes/brackets for inspection
    core = val.strip("\"'()[]{}<>,;:")
    if not core:
        return False
    if _RE_DIGIT.search(core):
        return True
    if _RE_HEX_OR_UUID.match(core):
        return True
    if _RE_URL.match(core) or ("@" in core and _looks_like_email(core)):
        return True
    if "/" in core and _RE_PATH.match(core):
        return True
    if ":" in core and _looks_like_ipv6(core):
        return True
    # Long opaque tokens (base64, JWTs, random IDs): base64 punctuation, or mixed case that is not CamelCase
    if len(core) >= 24 and _RE_OPAQUE_TOKEN.match(core):
        if any(c in core for c in "+/="):
            return True
        if not core.islower() and not core.isupper() and not _RE_CAMEL_CASE.match(core.replace("-", "").replace("_", "")):
            return True
    return False


def _mask_token(tok: str) -> str:
    """Mask a single whitespace-delimited token, preserving ``key=`` prefixes."""
    if tok == WILD or WILD_MULTI in tok:
        return tok
    # Base64 padding ("...ZQ==") is not a key=value pair
    if tok.endswith("=") and _is_variable_value(tok):
        return WILD
    # Preserve key= prefix so key=123 becomes key=<*> (readable and drop-rule friendly)
    kv = _RE_KEY_VALUE.match(tok)
    if kv:
        key_eq, val = kv.group(1), kv.group(2)
        trailing = ""
        if len(val) > 1 and val[-1] in ",;:":
            trailing = val[-1]
            val = val[:-1]
        if _is_variable_value(val):
            return f"{key_eq}{WILD}{trailing}"
        # Quoted value with spaces isn't possible after whitespace split, keep constant key=val
        return tok
    qm = _RE_QUOTED.match(tok)
    if qm:
        inner, trailing = qm.group(1), qm.group(2)
        if _is_variable_value(inner):
            return f"{WILD}{trailing}"
        return tok
    if _is_variable_value(tok):
        trailing = tok[-1] if len(tok) > 1 and tok[-1] in ",;:" else ""
        return f"{WILD}{trailing}" if trailing else WILD
    return tok


@lru_cache(maxsize=8192)
def _mask_short_token(tok: str) -> str:
    """_mask_token, remembered: most words of a log line are ones its app logged before."""
    return _mask_token(tok)


def _is_status(tok: str) -> bool:
    """A bare HTTP status code (100 to 599); in a template, only a kept status code looks like this."""
    return len(tok) == 3 and tok.isascii() and tok.isdigit() and "1" <= tok[0] <= "5"


def _is_level_tag(tok: str) -> bool:
    """A log level word ("[Info]", "INF", "error:")."""
    return tok.strip("[]():").lower() in _LEVEL_TAGS


@lru_cache(maxsize=8192)
def _is_anchor(tok: str) -> bool:
    """A constant word that can anchor a variable template: no wildcard, not a level tag."""
    return WILD not in tok and WILD_MULTI not in tok and not _is_level_tag(tok)


def _is_variable(toks: list[str]) -> bool:
    """A template with exactly one bare ``<**>``, which matches lines of any length."""
    return toks.count(WILD_MULTI) == 1


def _keeps_status(words: list[str], i: int) -> bool:
    """
    Whether words[i] is an HTTP status code: it comes after a protocol token ("HTTP/1.1"" 404),
    or after a path or URL that follows an HTTP method ("GET /api/x 401").
    """
    if i == 0 or not _is_status(words[i]):
        return False
    prev = words[i - 1]
    if _RE_HTTP_PROTOCOL.match(prev.strip("\"'")):
        return True
    if i < 2 or words[i - 2].lstrip("\"") not in _HTTP_METHODS:
        return False
    return prev == WILD_MULTI or prev.startswith("/") or bool(_RE_URL.match(prev))


def tokenize_message(message: str) -> list[str]:
    """Tokenize and mask the first line of a log message."""
    text = extract_pattern_text(message)
    if not text:
        return []
    text = _premask(text)
    words = text.split()[:MAX_TOKENS]
    out = [_mask_short_token(raw) if len(raw) <= MAX_REMEMBERED_WORD else _mask_token(raw) for raw in words]
    if _RE_STATUS_WORD.search(text):
        for i, raw in enumerate(words):
            if len(raw) == 3 and _keeps_status(words, i):
                out[i] = raw
    return out


def _merge_token(a: str, b: str) -> str:
    """Merge two differing tokens at the same position, preserving a shared key= prefix."""
    if a == b:
        return a
    if WILD_MULTI in a or WILD_MULTI in b:
        # "[<**>]" stays as it is when the other word fits it ("[Hamish]"); anything else is "<**>"
        if WILD_MULTI in a and _token_matches(a, b):
            return a
        if WILD_MULTI in b and _token_matches(b, a):
            return b
        return WILD_MULTI
    if "=" in a and "=" in b:
        ka, _ = a.split("=", 1)
        kb, _ = b.split("=", 1)
        if ka == kb and ka:
            return f"{ka}={WILD}"
    return WILD


def _token_matches(tpl_tok: str, msg_tok: str) -> bool:
    """Check whether a single masked message token matches a template token."""
    if tpl_tok == msg_tok:
        return True
    if tpl_tok == WILD or tpl_tok == WILD_MULTI:
        return True
    if WILD_MULTI in tpl_tok:
        # "[<**>]" or "<**>,": the word has the same text around its several words
        pre, post = tpl_tok.split(WILD_MULTI, 1)
        return len(msg_tok) > len(pre) + len(post) and msg_tok.startswith(pre) and msg_tok.endswith(post)
    if tpl_tok.endswith(WILD):
        prefix = tpl_tok[: -len(WILD)]
        if msg_tok.startswith(prefix):
            return True
    if tpl_tok.startswith(WILD) and len(tpl_tok) > len(WILD):
        # e.g. <*>, or <*>:
        suffix = tpl_tok[len(WILD) :]
        if msg_tok.endswith(suffix):
            return True
    if WILD in tpl_tok:
        # e.g. key=<*>,
        pre, post = tpl_tok.split(WILD, 1)
        return msg_tok.startswith(pre) and msg_tok.endswith(post)
    return False


def matches_template(message: str, template: str) -> bool:
    """
    Return True if a stored log message matches a stored Drain template: word by word at the same
    length, or for a variable template, its words before ``<**>`` at the start, its words after
    it at the end and at least one word in between.
    """
    return template_fits(template.split(" ") if template else [], tokenize_message(message))


def template_fits(tpl_toks: list[str], msg_toks: list[str]) -> bool:
    """matches_template with both sides already split into masked words."""
    n, m = len(msg_toks), len(tpl_toks)
    if n == m:
        return all(_token_matches(t, w) for t, w in zip(tpl_toks, msg_toks))
    if n < m or not _is_variable(tpl_toks):
        return False
    v = tpl_toks.index(WILD_MULTI)
    off = n - m
    return all(_token_matches(tpl_toks[i], msg_toks[i]) for i in range(v)) and all(
        _token_matches(tpl_toks[j], msg_toks[j + off]) for j in range(v + 1, m)
    )


def _same_for_merge(a: str, b: str) -> bool:
    """Two words a cross-length merge keeps around the <**>: identical, or two wildcards that fit."""
    if a == b:
        return True
    if (WILD in a or WILD_MULTI in a) and (WILD in b or WILD_MULTI in b):
        return _token_matches(a, b) or _token_matches(b, a)
    return False


@lru_cache(maxsize=8192)
def _is_fixed_word(tok: str) -> bool:
    """
    A template word that says something: not a level word ("Info:"), and no wildcard in it or text
    beside it ("port=<*>", not "<*>," or "[<**>]").
    """
    if _is_level_tag(tok):
        return False
    if WILD not in tok and WILD_MULTI not in tok:
        return True
    return any(c.isalnum() for c in tok.replace(WILD_MULTI, "").replace(WILD, ""))


def _keeps_fixed_word(tpl: list[str], toks: list[str]) -> bool:
    """
    Whether merging a template and a line of the same length leaves a fixed word. Wildcards count as
    matched in the similarity, so without this a template with enough of them takes in a line it
    shares no word with, becomes all wildcards and then takes every line of its length. Level words
    do not count, since most of an app's lines share one. Two sides with no fixed word may merge
    when their level words agree ("12 INFO" and "56 INFO", not "56 ERROR").
    """
    for a, b in zip(tpl, toks):
        if _is_fixed_word(a if a == b else _merge_token(a, b)):
            return True
    return all(
        a == b or not (_is_fixed_word(a) or _is_fixed_word(b) or _is_level_tag(a) or _is_level_tag(b))
        for a, b in zip(tpl, toks)
    )


def _passes_floor(pre: int, post: int) -> bool:
    """Whether a variable template keeps enough anchors around its <**>."""
    return (pre >= ANCHOR_FLOOR and post >= ANCHOR_FLOOR) or pre >= PREFIX_ONLY_FLOOR


def _cross_length_template(tpl: list[str], toks: list[str]) -> tuple[Optional[list[str]], int]:
    """
    The variable template that joins an existing template and a line of another length, and the
    number of anchors it keeps; (None, 0) when they are not close enough. The common prefix and
    suffix stay (merged word by word) and everything between becomes one ``<**>``. A variable
    template only widens: its new prefix is part of its old one and its new suffix part of its
    old one. Refused when the anchors left fall below the floor, cover less than half of the
    shorter side's anchors, or a status code would fall inside the ``<**>``.
    """
    m, n = len(tpl), len(toks)
    limit = min(m, n) - 1
    if limit < 1:
        return None, 0
    if _is_variable(tpl):
        v = tpl.index(WILD_MULTI)
        pre_max, post_max = v, m - v - 1
    else:
        pre_max = post_max = limit
    p_max = 0
    while p_max < pre_max and p_max < limit and _same_for_merge(tpl[p_max], toks[p_max]):
        p_max += 1
    if p_max < ANCHOR_FLOOR:
        # Both floors need at least this many anchors before the <**>: skip the rest (an app at its
        # cap tries every pattern with the same first two routing keys for each line it overflows)
        return None, 0
    s_max = 0
    while s_max < post_max and s_max < limit and _same_for_merge(tpl[m - 1 - s_max], toks[n - 1 - s_max]):
        s_max += 1
    if p_max + s_max <= limit:
        return _join_around(tpl, toks, p_max, s_max)
    # The shorter side is all prefix and suffix ("for A B sent to" and "for A B C sent to"): the
    # overlap goes to the suffix first, since a later widening can still shrink the prefix to where
    # the title starts but could never give a fixed word lost from the suffix back
    new, kept = _join_around(tpl, toks, limit - s_max, s_max)
    if new is not None:
        return new, kept
    return _join_around(tpl, toks, p_max, limit - p_max)


def _join_around(tpl: list[str], toks: list[str], p: int, s: int) -> tuple[Optional[list[str]], int]:
    """The first p and last s words of both (merged), with one <**> between, if that passes the checks."""
    m, n = len(tpl), len(toks)
    new = [_merge_token(tpl[i], toks[i]) for i in range(p)]
    new.append(WILD_MULTI)
    new.extend(_merge_token(tpl[m - s + k], toks[n - s + k]) for k in range(s))
    if new.count(WILD_MULTI) != 1:
        return None, 0
    pre_c = sum(1 for t in new[:p] if _is_anchor(t))
    post_c = sum(1 for t in new[p + 1:] if _is_anchor(t))
    if not _passes_floor(pre_c, post_c):
        return None, 0
    shorter = tpl if m <= n else toks
    if 2 * (pre_c + post_c) < sum(1 for t in shorter if _is_anchor(t)):
        return None, 0
    if any(_is_status(t) for t in tpl[p:m - s]) or any(_is_status(t) for t in toks[p:n - s]):
        return None, 0
    return new, pre_c + post_c


def constant_tokens(template: str, limit: int = 4) -> list[str]:
    """
    Extract up to ``limit`` constant alphanumeric words from a template for FTS5 pre-filtering.
    Skips wildcard tokens and key=value tokens whose value is a wildcard.
    """
    if not template or template == WILD:
        return []
    words: list[str] = []
    seen: set[str] = set()
    for tok in template.split(" "):
        if WILD in tok or WILD_MULTI in tok:
            continue
        for m in _RE_FTS_WORD.findall(tok):
            low = m.lower()
            if low not in seen:
                seen.add(low)
                words.append(m)
    # Longest tokens are most selective for FTS5
    words.sort(key=len, reverse=True)
    return words[:limit]


def routing_key(token: str) -> str:
    """
    The prefix-tree key of a masked token. Wildcards, and tokens that look like identifiers (a
    domain, address, path or user: a ".", "@", ":" or "/" inside, not only at the end), share the
    wildcard branch, so lines that differ only in such a word (dnsmasq's "query[A] <domain> from
    <ip>") meet in one leaf and merge by similarity, rather than each value taking a branch of its
    own until the app's cap is full. The template keeps the word until a merge widens it.
    """
    if WILD in token or WILD_MULTI in token:
        return WILD
    core = token.rstrip(".,;:")
    if any(c in _IDENTIFIER_CHARS for c in core):
        return WILD
    return token


def _prefix_key(toks: list[str]) -> tuple[str, str]:
    """The routing keys of a template's first two words, which a cross-length merge never changes."""
    return (routing_key(toks[0]) if toks else "", routing_key(toks[1]) if len(toks) > 1 else "")


def _variable_similarity(tpl: list[str], toks: list[str]) -> float:
    """
    How well a line that routes to a variable template fits it; -1 when it cannot match. The
    template's words before ``<**>`` align with the line's start and those after it with its end,
    with ``<**>`` counted as matched (at the same length this is word by word, as in the tree).
    A longer line needs the anchors that stay equal to pass the floor; a line of the same length
    needs that only when it differs in one of the template's anchors, so a merge never wears a
    variable template's anchors below the floor. No status code may differ or fall inside the
    ``<**>``.
    """
    m, n = len(tpl), len(toks)
    if n < m:
        return -1.0
    v = tpl.index(WILD_MULTI)
    off = n - m
    same = 1
    kept = [0, 0]
    lost = False
    for side, pairs in ((0, zip(tpl[:v], toks[:v])), (1, zip(tpl[v + 1:], toks[v + 1 + off:]))):
        for a, b in pairs:
            if a == b:
                same += 1
                if _is_anchor(a):
                    kept[side] += 1
            elif (len(a) == 3 and _is_status(a)) or (len(b) == 3 and _is_status(b)):
                return -1.0
            else:
                if _token_matches(a, b):
                    same += 1
                if _is_anchor(a):
                    lost = True
    if (off or lost) and not _passes_floor(kept[0], kept[1]):
        return -1.0
    if any(_is_status(t) for t in toks[v:v + off + 1]):
        return -1.0
    return same / m


@dataclass(slots=True)
class PatternNode:
    pattern_id: int
    app_name: str
    tokens: list[str]
    is_overflow: bool = False
    dirty: bool = False
    # Unix seconds of the newest line it matched (event time), for the cap's recent count
    last_seen_s: float = 0.0
    # In DrainMiner.multi (a variable template) rather than the length tree
    in_multi: bool = False

    @property
    def template(self) -> str:
        return " ".join(self.tokens)


@dataclass
class DrainMiner:
    """
    Per-app Drain template miner.

    Tree layout: ``trees[app_name][token_count][prefix_1]...[prefix_depth] -> list[PatternNode]``.
    Variable templates (one bare ``<**>``) sit in ``multi[app_name][routing keys of the first
    depth words]`` instead, since they match lines of any length.
    ``by_prefix[app_name][(key_1, key_2)]`` lists every non-overflow pattern by its first two
    routing keys, for cross-length merges.
    Supports hydrating existing patterns from ``log_patterns`` on startup so pattern IDs stay
    stable across restarts.
    """

    similarity: float = DEFAULT_SIMILARITY
    depth: int = DEFAULT_DEPTH
    cap_per_app: int = DEFAULT_CAP_PER_APP
    trees: dict[str, dict[int, dict]] = field(default_factory=dict)
    multi: dict[str, dict[tuple[str, ...], list[PatternNode]]] = field(default_factory=dict)
    by_prefix: dict[str, dict[tuple[str, str], list[PatternNode]]] = field(default_factory=dict)
    per_app_count: dict[str, int] = field(default_factory=dict)
    overflow: dict[str, PatternNode] = field(default_factory=dict)
    by_id: dict[int, PatternNode] = field(default_factory=dict)
    # Monotonic time of each app's last recount at the cap
    recounted_at: dict[str, float] = field(default_factory=dict)

    def clear(self) -> None:
        self.trees.clear()
        self.multi.clear()
        self.by_prefix.clear()
        self.per_app_count.clear()
        self.overflow.clear()
        self.by_id.clear()
        self.recounted_at.clear()

    def _multi_key(self, toks: list[str]) -> tuple[str, ...]:
        """A variable template's routing keys at its first depth words ("" past its end)."""
        return tuple(routing_key(toks[i]) if i < len(toks) else "" for i in range(self.depth))

    def _add_multi(self, node: PatternNode) -> None:
        node.in_multi = True
        self.multi.setdefault(node.app_name, {}).setdefault(self._multi_key(node.tokens), []).append(node)

    def _remove_multi(self, node: PatternNode, old_tokens: list[str]) -> None:
        groups = self.multi.get(node.app_name, {})
        key = self._multi_key(old_tokens)
        for k in [key] + [k for k in groups if k != key]:
            lst = groups.get(k, [])
            for i, other in enumerate(lst):
                if other is node:
                    del lst[i]
                    if not lst:
                        del groups[k]
                    return

    def _insert(self, node: PatternNode) -> None:
        """Put a non-overflow node in the tree or multi, and in by_prefix."""
        app = node.app_name
        if _is_variable(node.tokens):
            self._add_multi(node)
        else:
            node.in_multi = False
            self._get_leaf(app, node.tokens, create=True).append(node)
        self.by_prefix.setdefault(app, {}).setdefault(_prefix_key(node.tokens), []).append(node)

    def _remove_from_tree(self, node: PatternNode, old_tokens: list[str]) -> None:
        """Take a node out of the tree leaf it sits in under its old length."""
        root = self.trees.get(node.app_name, {}).get(len(old_tokens))
        stack = [root] if root else []
        while stack:
            cur = stack.pop()
            for key, child in cur.items():
                if key == "":
                    for i, other in enumerate(child):
                        if other is node:
                            del child[i]
                            return
                else:
                    stack.append(child)

    def _rebucket(self, node: PatternNode, old_tokens: list[str]) -> None:
        """
        Move a node whose tokens changed to where its template now belongs: multi when it became
        variable, the tree at its new length when it stopped being variable. Its id, counts and
        by_prefix entry stay.
        """
        variable = _is_variable(node.tokens)
        if variable == node.in_multi and (variable or len(old_tokens) == len(node.tokens)):
            return
        app = node.app_name
        if node.in_multi:
            self._remove_multi(node, old_tokens)
        else:
            self._remove_from_tree(node, old_tokens)
        if variable:
            self._add_multi(node)
        else:
            node.in_multi = False
            self._get_leaf(app, node.tokens, create=True).append(node)

    def load_existing(
        self, pattern_id: int, app_name: str, template: str, is_overflow: bool, last_seen_s: float = 0.0
    ) -> PatternNode:
        """Insert a pattern previously persisted in logs.db into the in-memory tree."""
        toks = template.split(" ") if template else []
        node = PatternNode(
            pattern_id=pattern_id,
            app_name=app_name,
            tokens=toks,
            is_overflow=is_overflow,
            last_seen_s=last_seen_s,
        )
        self.by_id[pattern_id] = node
        if is_overflow:
            self.overflow[app_name] = node
            return node
        self._insert(node)
        self.per_app_count[app_name] = self.per_app_count.get(app_name, 0) + 1
        return node

    def _search_leaves(self, app_name: str, toks: list[str], keys: list[str]) -> list[list[PatternNode]]:
        """Return all candidate leaves matching exact or WILD prefix branches (keys: the line's routing keys)."""
        app_tree = self.trees.get(app_name)
        if not app_tree:
            return []
        root = app_tree.get(len(toks))
        if not root:
            return []
        nodes: list[dict] = [root]
        for key in keys:
            next_nodes: list[dict] = []
            for cur in nodes:
                exact = cur.get(key)
                if exact is not None:
                    next_nodes.append(exact)
                if key != WILD:
                    wild = cur.get(WILD)
                    if wild is not None:
                        next_nodes.append(wild)
            if not next_nodes:
                return []
            nodes = next_nodes
        return [cur[""] for cur in nodes if "" in cur]

    def _get_leaf(self, app_name: str, toks: list[str], create: bool) -> list[PatternNode]:
        n = len(toks)
        app_tree = self.trees.setdefault(app_name, {})
        node = app_tree.setdefault(n, {})
        for t in toks[: self.depth]:
            key = routing_key(t)
            nxt = node.get(key)
            if nxt is None:
                if key != WILD and len(node) >= MAX_CHILDREN:
                    key = WILD
                    nxt = node.get(key)
                if nxt is None:
                    if not create:
                        nxt = node.get(WILD)
                        if nxt is None:
                            return []
                    else:
                        nxt = node.setdefault(key, {})
            node = nxt
        if create:
            return node.setdefault("", [])
        return node.get("", [])

    def best_match(self, app_name: str, toks: list[str]) -> Optional[PatternNode]:
        """
        The pattern a tokenized line belongs to: the most similar one in the leaves it routes to
        (the first on a tie), then among the app's variable templates (which win only when more
        similar), when it reaches the similarity threshold; None when none does. A template whose
        status code differs from the line's never matches, nor does one that would be left with no
        fixed word. Reads the tree only.
        """
        n = len(toks)
        best: Optional[PatternNode] = None
        best_sim = -1.0
        line_keys = [routing_key(t) for t in toks[: self.depth]]
        for leaf in self._search_leaves(app_name, toks, line_keys):
            for candidate in leaf:
                same = 0
                for a, b in zip(candidate.tokens, toks):
                    if a == b:
                        same += 1
                    elif (len(a) == 3 and _is_status(a)) or (len(b) == 3 and _is_status(b)):
                        same = -1
                        break
                    elif _token_matches(a, b):
                        same += 1
                sim = same / n if n else 1.0
                if sim > best_sim and _keeps_fixed_word(candidate.tokens, toks):
                    best = candidate
                    best_sim = sim
        groups = self.multi.get(app_name)
        # A variable template wins only when more similar, which a full match leaves no room for
        if groups and best_sim < 1.0:
            # The groups a line routes to, as in the tree: each key as the line's or the wildcard
            padded = line_keys + [""] * (self.depth - len(line_keys))
            for key in product(*[(k,) if k == WILD else (k, WILD) for k in padded]):
                for candidate in groups.get(key, ()):
                    sim = _variable_similarity(candidate.tokens, toks)
                    # A longer line keeps the template's anchors (_variable_similarity)
                    if sim > best_sim and (len(candidate.tokens) != n or _keeps_fixed_word(candidate.tokens, toks)):
                        best = candidate
                        best_sim = sim
        if best is not None and (best_sim >= self.similarity or n == 0):
            return best
        return None

    @staticmethod
    def _aligned_merge(old: list[str], toks: list[str]) -> list[str]:
        """A variable template merged with a longer line: its words before and after the <**> merge."""
        m, n = len(old), len(toks)
        v = old.index(WILD_MULTI)
        off = n - m
        new = [_merge_token(old[i], toks[i]) for i in range(v)]
        new.append(WILD_MULTI)
        new.extend(_merge_token(old[i], toks[i + off]) for i in range(v + 1, m))
        return new

    def _cross_length_match(self, app_name: str, toks: list[str]) -> tuple[Optional[PatternNode], list[str]]:
        """
        The pattern with the same first two routing keys that a cross-length merge with this line
        keeps the most anchors of, and the variable template it would get; (None, []) if none.
        """
        if len(toks) < 2:
            return None, []
        cands = self.by_prefix.get(app_name, {}).get(_prefix_key(toks))
        best: Optional[PatternNode] = None
        best_new: list[str] = []
        best_kept = -1
        for cand in cands or ():
            new, kept = _cross_length_template(cand.tokens, toks)
            if new is not None and kept > best_kept:
                best, best_new, best_kept = cand, new, kept
        return best, best_new

    def _below_cap_after_recount(self, app_name: str, seen_s: float) -> bool:
        """
        Count again the app's patterns seen in the CAP_RECENT_SECONDS before seen_s (at most once a
        CAP_RECOUNT_INTERVAL per app); True when that leaves room for a new pattern. Older patterns
        stay in the tree, with their ids and counts.
        """
        now = time.monotonic()
        last = self.recounted_at.get(app_name)
        if last is not None and now - last < CAP_RECOUNT_INTERVAL:
            return False
        self.recounted_at[app_name] = now
        since = seen_s - CAP_RECENT_SECONDS
        recent = sum(
            1 for node in self.by_id.values()
            if node.app_name == app_name and not node.is_overflow and node.last_seen_s >= since
        )
        self.per_app_count[app_name] = recent
        return recent < self.cap_per_app

    def match_or_create(
        self,
        app_name: str,
        message: str,
        allocate_id: Optional[callable] = None,
        seen_s: float = 0.0,
    ) -> tuple[PatternNode, bool, bool]:
        """
        Match ``message`` under ``app_name`` or create a new pattern. ``seen_s`` is the line's own
        time (Unix seconds), kept on the node for the cap's count of recent patterns. A line that
        matches nothing but shares a strong prefix and suffix with a pattern of another length
        turns that pattern into a variable template (same id) instead of making a new one.

        Returns ``(node, created, template_changed)``.
        When a new pattern (or overflow node) is created, ``allocate_id(app_name, template, is_overflow)``
        is called to obtain its persistent ID (or a sequential local ID if omitted).
        """
        toks = tokenize_message(message)
        best = self.best_match(app_name, toks)

        if best is not None:
            # A merge never changes the node's first routing keys: reached by an exact key, the
            # tokens there are equal; reached by the wildcard key, the merged token still routes there
            old = best.tokens
            if len(old) == len(toks):
                new_tpl = [_merge_token(a, b) for a, b in zip(old, toks)]
            else:
                new_tpl = self._aligned_merge(old, toks)
            changed = new_tpl != old
            if changed:
                best.tokens = new_tpl
                best.dirty = True
                self._rebucket(best, old)
            if seen_s > best.last_seen_s:
                best.last_seen_s = seen_s
            return best, False, changed

        cand, new = self._cross_length_match(app_name, toks)
        if cand is not None:
            old = cand.tokens
            changed = new != old
            if changed:
                cand.tokens = new
                cand.dirty = True
                self._rebucket(cand, old)
            if seen_s > cand.last_seen_s:
                cand.last_seen_s = seen_s
            return cand, False, changed

        if self.per_app_count.get(app_name, 0) >= self.cap_per_app and not self._below_cap_after_recount(
            app_name, seen_s
        ):
            over = self.overflow.get(app_name)
            if over is None:
                pid = allocate_id(app_name, WILD, True) if allocate_id else (len(self.by_id) + 1)
                over = PatternNode(pattern_id=pid, app_name=app_name, tokens=[WILD], is_overflow=True)
                self.overflow[app_name] = over
                self.by_id[pid] = over
                return over, True, False
            return over, False, False

        tpl_str = " ".join(toks)
        pid = allocate_id(app_name, tpl_str, False) if allocate_id else (len(self.by_id) + 1)
        node = PatternNode(pattern_id=pid, app_name=app_name, tokens=toks, is_overflow=False, last_seen_s=seen_s)
        self._insert(node)
        self.per_app_count[app_name] = self.per_app_count.get(app_name, 0) + 1
        self.by_id[pid] = node
        return node, True, False
