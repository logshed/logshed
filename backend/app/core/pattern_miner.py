"""
Online log template miner (Drain) using the Python standard library.

Groups log messages per application into templates by replacing variable tokens
(numbers, addresses, URLs, paths, UUIDs, hex and long opaque tokens) with ``<*>``
and clustering tokens of the same length in a fixed-depth prefix tree.
"""

from dataclasses import dataclass, field
import json
import re
from typing import Optional

WILD = "<*>"
DEFAULT_SIMILARITY = 0.4
DEFAULT_DEPTH = 2
DEFAULT_CAP_PER_APP = 500
MAX_CHILDREN = 100
MAX_TOKENS = 80
MAX_LINE_CHARS = 2000
MAX_SAMPLE_CHARS = 500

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
_RE_KEY_VALUE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.-]{0,40}=)(.+)$")
_RE_QUOTED = re.compile(r'^(".*?"|\'.*?\')([,;:]?)$')
_RE_FTS_WORD = re.compile(r"[A-Za-z0-9_]{3,}")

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
    # Long opaque tokens (base64, JWTs, random IDs) with mixed case or punctuation
    if len(core) >= 24 and _RE_OPAQUE_TOKEN.match(core) and not core.islower() and not core.isupper():
        return True
    return False


def _mask_token(tok: str) -> str:
    """Mask a single whitespace-delimited token, preserving ``key=`` prefixes."""
    if tok == WILD:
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
    for raw in text.split():
        out.append(_mask_token(raw))
        if len(out) == MAX_TOKENS:
            break
    return out


def _merge_token(a: str, b: str) -> str:
    """Merge two differing tokens at the same position, preserving a shared key= prefix."""
    if a == b:
        return a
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
    if tpl_tok == WILD:
        return True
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
        if WILD in tok:
            continue
        for m in _RE_FTS_WORD.findall(tok):
            low = m.lower()
            if low not in seen:
                seen.add(low)
                words.append(m)
    # Longest tokens are most selective for FTS5
    words.sort(key=len, reverse=True)
    return words[:limit]


def template_to_drop_pattern(template: str) -> str:
    """
    Convert a Drain template into a plain-text drop-rule wildcard pattern.
    Replaces ``<*>`` with ``*``, collapses adjacent wildcards, and turns ``[`` / ``]``
    into ``?`` when wildcards are present so fnmatch does not treat them as character classes.
    """
    if not template or template == WILD:
        return "*"
    out = template.replace(WILD, "*")
    # Collapse runs like "* * *" or "**" into "*"
    out = re.sub(r"\*(?:\s*\*)+", "*", out)
    if "*" in out or "?" in out:
        out = out.replace("[", "?").replace("]", "?")
    return out.strip() or "*"


@dataclass(slots=True)
class PatternNode:
    pattern_id: int
    app_name: str
    tokens: list[str]
    is_overflow: bool = False
    dirty: bool = False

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

    def clear(self) -> None:
        self.trees.clear()
        self.per_app_count.clear()
        self.overflow.clear()
        self.by_id.clear()

    def load_existing(self, pattern_id: int, app_name: str, template: str, is_overflow: bool) -> PatternNode:
        """Insert a pattern previously persisted in logs.db into the in-memory tree."""
        toks = template.split(" ") if template else []
        node = PatternNode(
            pattern_id=pattern_id,
            app_name=app_name,
            tokens=toks,
            is_overflow=is_overflow,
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
            key = WILD if WILD in t else t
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
            key = WILD if WILD in t else t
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

    def _prefix_keys(self, toks: list[str]) -> tuple[str, ...]:
        return tuple(WILD if WILD in t else t for t in toks[: self.depth])

    def match_or_create(
        self,
        app_name: str,
        message: str,
        allocate_id: Optional[callable] = None,
    ) -> tuple[PatternNode, bool, bool]:
        """
        Match ``message`` under ``app_name`` or create a new pattern.

        Returns ``(node, created, template_changed)``.
        When a new pattern (or overflow node) is created, ``allocate_id(app_name, template, is_overflow)``
        is called to obtain its persistent ID (or a sequential local ID if omitted).
        """
        toks = tokenize_message(message)
        n = len(toks)
        candidate_leaves = self._search_leaves(app_name, toks)

        best: Optional[PatternNode] = None
        best_leaf: Optional[list[PatternNode]] = None
        best_sim = -1.0
        for leaf in candidate_leaves:
            for candidate in leaf:
                tpl = candidate.tokens
                same = 0
                for a, b in zip(tpl, toks):
                    if a == b or _token_matches(a, b):
                        same += 1
                sim = same / n if n else 1.0
                if sim > best_sim:
                    best = candidate
                    best_leaf = leaf
                    best_sim = sim

        if best is not None and (best_sim >= self.similarity or n == 0):
            changed = False
            old_prefix = self._prefix_keys(best.tokens)
            new_tpl = [_merge_token(a, b) for a, b in zip(best.tokens, toks)]
            if new_tpl != best.tokens:
                best.tokens = new_tpl
                best.dirty = True
                changed = True
                # If a prefix token widened to a wildcard, relocate node to the matching branch
                if self._prefix_keys(new_tpl) != old_prefix and best_leaf is not None:
                    try:
                        best_leaf.remove(best)
                    except ValueError:
                        pass
                    self._get_leaf(app_name, new_tpl, create=True).append(best)
            return best, False, changed

        if self.per_app_count.get(app_name, 0) >= self.cap_per_app:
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
        node = PatternNode(pattern_id=pid, app_name=app_name, tokens=toks, is_overflow=False)
        self._get_leaf(app_name, toks, create=True).append(node)
        self.per_app_count[app_name] = self.per_app_count.get(app_name, 0) + 1
        self.by_id[pid] = node
        return node, True, False
