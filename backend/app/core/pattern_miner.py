"""
Online log template miner (Drain) using the Python standard library.

Groups log messages per application into templates by replacing variable tokens
(numbers, addresses, URLs, paths, UUIDs, hex and long opaque tokens) with ``<*>``
and clustering tokens of the same length in a fixed-depth prefix tree. Before the line
is split into words, a bracketed span, a JSON string value or a file path that contains
spaces (a media title, a folder name) becomes one ``<**>`` token, so titles of different
lengths share one template.
"""

from dataclasses import dataclass, field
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
_RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_RE_PATH = re.compile(r"^(?:~|\.\.?|)/[^\s/]+(?:/[^\s]*)+$")
_RE_IPV6 = re.compile(r"^[0-9a-fA-F:]{2,}:[0-9a-fA-F:]*:[0-9a-fA-F:]*$")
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
    if _RE_URL.match(core) or _RE_EMAIL.match(core):
        return True
    if "/" in core and _RE_PATH.match(core):
        return True
    if ":" in core and _RE_IPV6.match(core):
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


def tokenize_message(message: str) -> list[str]:
    """Tokenize and mask the first line of a log message."""
    text = extract_pattern_text(message)
    if not text:
        return []
    out: list[str] = []
    for raw in _premask(text).split():
        out.append(_mask_token(raw))
        if len(out) == MAX_TOKENS:
            break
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
    """Return True if a stored log message matches a stored Drain template."""
    msg_toks = tokenize_message(message)
    tpl_toks = template.split(" ") if template else []
    if len(msg_toks) != len(tpl_toks):
        return False
    return all(_token_matches(t, m) for t, m in zip(tpl_toks, msg_toks))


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


@dataclass(slots=True)
class PatternNode:
    pattern_id: int
    app_name: str
    tokens: list[str]
    is_overflow: bool = False
    dirty: bool = False
    # Unix seconds of the newest line it matched (event time), for the cap's recent count
    last_seen_s: float = 0.0

    @property
    def template(self) -> str:
        return " ".join(self.tokens)


@dataclass
class DrainMiner:
    """
    Per-app Drain template miner.

    Tree layout: ``trees[app_name][token_count][prefix_1]...[prefix_depth] -> list[PatternNode]``.
    Supports hydrating existing patterns from ``log_patterns`` on startup so pattern IDs stay
    stable across restarts.
    """

    similarity: float = DEFAULT_SIMILARITY
    depth: int = DEFAULT_DEPTH
    cap_per_app: int = DEFAULT_CAP_PER_APP
    trees: dict[str, dict[int, dict]] = field(default_factory=dict)
    per_app_count: dict[str, int] = field(default_factory=dict)
    overflow: dict[str, PatternNode] = field(default_factory=dict)
    by_id: dict[int, PatternNode] = field(default_factory=dict)
    # Monotonic time of each app's last recount at the cap
    recounted_at: dict[str, float] = field(default_factory=dict)

    def clear(self) -> None:
        self.trees.clear()
        self.per_app_count.clear()
        self.overflow.clear()
        self.by_id.clear()
        self.recounted_at.clear()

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
        leaf = self._get_leaf(app_name, toks, create=True)
        leaf.append(node)
        self.per_app_count[app_name] = self.per_app_count.get(app_name, 0) + 1
        return node

    def _search_leaves(self, app_name: str, toks: list[str]) -> list[list[PatternNode]]:
        """Return all candidate leaves matching exact or WILD prefix branches."""
        app_tree = self.trees.get(app_name)
        if not app_tree:
            return []
        root = app_tree.get(len(toks))
        if not root:
            return []
        nodes: list[dict] = [root]
        for t in toks[: self.depth]:
            key = routing_key(t)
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
        (the first on a tie), when it reaches the similarity threshold; None when none does.
        Reads the tree only.
        """
        n = len(toks)
        best: Optional[PatternNode] = None
        best_sim = -1.0
        for leaf in self._search_leaves(app_name, toks):
            for candidate in leaf:
                same = 0
                for a, b in zip(candidate.tokens, toks):
                    if a == b or _token_matches(a, b):
                        same += 1
                sim = same / n if n else 1.0
                if sim > best_sim:
                    best = candidate
                    best_sim = sim
        if best is not None and (best_sim >= self.similarity or n == 0):
            return best
        return None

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
        time (Unix seconds), kept on the node for the cap's count of recent patterns.

        Returns ``(node, created, template_changed)``.
        When a new pattern (or overflow node) is created, ``allocate_id(app_name, template, is_overflow)``
        is called to obtain its persistent ID (or a sequential local ID if omitted).
        """
        toks = tokenize_message(message)
        best = self.best_match(app_name, toks)

        if best is not None:
            # A merge never changes the node's routing keys: reached by an exact key, the tokens
            # there are equal; reached by the wildcard key, the merged token still routes there
            changed = False
            new_tpl = [_merge_token(a, b) for a, b in zip(best.tokens, toks)]
            if new_tpl != best.tokens:
                best.tokens = new_tpl
                best.dirty = True
                changed = True
            if seen_s > best.last_seen_s:
                best.last_seen_s = seen_s
            return best, False, changed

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
        self._get_leaf(app_name, toks, create=True).append(node)
        self.per_app_count[app_name] = self.per_app_count.get(app_name, 0) + 1
        self.by_id[pid] = node
        return node, True, False
