"""
The whole configuration as one JSON file: export, reading a file back, and the plan of an import.

A file holds every setting and list a user configures (settings, notification targets, Docker
hosts, host aliases, alert, drop and severity rules, saved views, maintenance schedules) and never logs or
history. Stored secrets (AI keys, notification URLs, Docker TLS client keys, the OIDC client
secret) and API tokens are left out unless the user asks for them with a password: they then
travel in one block encrypted
with a key derived from that password (scrypt, then AES-256-GCM), so the file is no more readable
than the password is strong, and the server's own `.secret_key` never leaves it.

An import matches each item with one already on this server (by name; host aliases by address, API
tokens by their hash, the local Docker host by being the local one) and the file wins: a match is
replaced, anything else is added, and items only on this server are kept. The routes in
`api/config_transfer.py` apply the plan through the same handlers as the web UI, so every check and
follow-up (alias renames, collector and cache reloads) is the same as for a change made by hand.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import ipaddress
import json
import os
import sqlite3
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.ai_providers import AI_PROVIDERS, normalize_provider_id, stored_provider_setting
from app.core.config import env_overrides, get_all_system_settings, parse_bool, primary_docker_env
from app.core.security import decrypt_value
from app.models import normalize_certificate_name
from app.services.system_settings import is_new_oidc_issuer

FORMAT = "logshed-config"
FORMAT_VERSION = 1

# Applied in this order: rules and the daily digest name their notification target, and a host
# alias may not take a name a Docker host uses, so targets and Docker hosts come first.
SECTIONS: tuple[str, ...] = (
    "notification_targets",
    "docker_hosts",
    "host_aliases",
    "alert_rules",
    "drop_rules",
    "severity_rules",
    "saved_views",
    "maintenance_schedules",
    "api_tokens",
    "settings",
)

# Most items one section of a file may hold
MAX_SECTION_ITEMS = 5000

# The password-derived key: scrypt at the cost LogShed uses for a passphrase key (128 MiB, about
# half a second), so each guess at a stolen file's password costs the same.
SCRYPT_N = 2**17
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 256 * 1024 * 1024
_AAD = b"logshed-config-v1"
MIN_PASSWORD_LENGTH = 8

# Stored settings a file carries, with how each is read from its stored text. Docker's three
# settings belong to the local Docker host (section docker_hosts); maintenance_until, digest run
# times and other values LogShed keeps for itself are not configuration.
_SETTING_TYPES: dict[str, type] = {
    "ai_enabled": bool,
    "ai_provider": str,
    "ai_system_prompt": str,
    "retention_days": int,
    "internal_log_level": str,
    "check_for_updates": bool,
    "show_severity_rewrite_markers": bool,
    "backup_before_migration": bool,
    "ai_timeout": float,
    "app_url": str,
    "allow_private_notification_targets": bool,
    "trusted_proxies": str,
    "trust_docker_proxies": bool,
    "cookie_secure": bool,
    "syslog_max_tcp_connections": int,
    "syslog_max_tcp_connections_per_ip": int,
    "syslog_tcp_inactivity_timeout": float,
    "enable_mcp": bool,
    "oidc_enabled": bool,
    "oidc_issuer_url": str,
    "oidc_client_id": str,
    "oidc_scopes": str,
    "oidc_provider_name": str,
    "oidc_allowed_groups": str,
    "oidc_groups_claim": str,
    "oidc_disable_password_login": bool,
    "oidc_auto_redirect": bool,
    "daily_digest_enabled": bool,
    "daily_digest_schedule_time": str,
    "backup_schedule_enabled": bool,
    "backup_schedule_frequency": str,
    "backup_schedule_day_of_week": int,
    "backup_schedule_time": str,
    "backup_schedule_keep_count": int,
    "backup_schedule_include_logs": bool,
}
_PROVIDER_FIELDS = ("ai_model", "ai_base_url")
# Settings older files carry that this version no longer has, with the note a preview shows for them
RETIRED_SETTING_NOTES = {
    "ai_thinking_level": "The AI thinking level in the file is no longer a setting (LogShed now asks every OpenAI-style "
    "model for a low reasoning effort), so it is left out.",
}
RETIRED_PROVIDER_FIELD_NOTES = {
    "ai_fallback_models": "AI fallback models in the file are no longer a setting (LogShed now calls the one model "
    "chosen), so they are left out.",
}
# Settings that depend on how a server is reached: a preview names them when the file changes them
_HOW_REACHED = ("app_url", "trusted_proxies", "trust_docker_proxies", "cookie_secure")


class ConfigFileError(ValueError):
    """The file cannot be read as a LogShed configuration (the message says why, for the user)."""


class WrongPasswordError(ValueError):
    """The password does not open the file's secrets."""


# ---------------------------------------------------------------------------
# Secrets block
# ---------------------------------------------------------------------------

def _derive_key(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=32)


def encrypt_secrets(secrets: dict[str, Any], password: str) -> dict[str, Any]:
    """The secrets as the file's encrypted block. Runs scrypt: call it off the event loop."""
    salt = os.urandom(16)
    nonce = os.urandom(12)
    key = _derive_key(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    ciphertext = AESGCM(key).encrypt(nonce, json.dumps(secrets).encode("utf-8"), _AAD)
    return {
        "kdf": "scrypt",
        "n": SCRYPT_N,
        "r": SCRYPT_R,
        "p": SCRYPT_P,
        "salt": base64.b64encode(salt).decode("ascii"),
        "cipher": "aes-256-gcm",
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
    }


def decrypt_secrets(block: Any, password: str) -> dict[str, Any]:
    """The secrets in a file's encrypted block. Runs scrypt: call it off the event loop."""
    if not isinstance(block, dict) or block.get("kdf") != "scrypt" or block.get("cipher") != "aes-256-gcm":
        raise ConfigFileError("The file's secrets are in a form this version of LogShed cannot read.")
    try:
        n, r, p = int(block["n"]), int(block["r"]), int(block["p"])
        salt = base64.b64decode(block["salt"], validate=True)
        nonce = base64.b64decode(block["nonce"], validate=True)
        ciphertext = base64.b64decode(block["ciphertext"], validate=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigFileError("The file's secrets block is damaged.") from exc
    # A file sets its own cost: refuse one that would take far more memory or time than ours
    # Bounds keep scrypt within SCRYPT_MAXMEM (128 x r x n bytes) and the cipher's nonce size
    if not (2**10 <= n <= 2**17 and n & (n - 1) == 0 and 1 <= r <= 8 and 1 <= p <= 4) or len(nonce) != 12:
        raise ConfigFileError("The file's secrets use key settings LogShed does not accept.")
    try:
        plain = AESGCM(_derive_key(password, salt, n, r, p)).decrypt(nonce, ciphertext, _AAD)
    except InvalidTag as exc:
        raise WrongPasswordError("The password does not open this file's secrets.") from exc
    except ValueError as exc:
        raise ConfigFileError("The file's secrets block is damaged.") from exc
    try:
        secrets = json.loads(plain)
    except ValueError as exc:
        raise ConfigFileError("The file's secrets block is damaged.") from exc
    if not isinstance(secrets, dict):
        raise ConfigFileError("The file's secrets block is damaged.")
    return secrets


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _decrypt_or_none(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        return decrypt_value(value)
    except Exception:
        # A value this server cannot read (key changed) is left out, never exported as ciphertext
        return None


def _typed_setting(kind: type, raw: str) -> Any:
    if kind is bool:
        return parse_bool(raw, False)
    if kind is int:
        return int(raw)
    if kind is float:
        return float(raw)
    return raw


def _digest_channel_id(stored: dict[str, str]) -> Optional[int]:
    raw = (stored.get("daily_digest_channel_id") or "").strip()
    return int(raw) if raw.isdigit() else None


def _name_key(name: Any) -> str:
    """How names are compared: spaces around them and letter case do not count."""
    return name.strip().lower() if isinstance(name, str) else ""


def _target_refs(conn: sqlite3.Connection) -> dict[int, tuple[str, Optional[int]]]:
    """
    How the file names each notification target: its name, and its place in the file's
    notification_targets (from 0) when another target has the same name, otherwise None.
    """
    rows = conn.execute("SELECT id, name FROM notification_channels ORDER BY id").fetchall()
    counts = Counter(_name_key(row[1]) for row in rows)
    return {row[0]: (row[1], place if counts[_name_key(row[1])] > 1 else None) for place, row in enumerate(rows)}


def _alert_rule_item(row: sqlite3.Row) -> dict[str, Any]:
    """An alert rule as the file holds it, without its target."""
    return {
        "name": row["name"],
        "rule_type": row["rule_type"],
        "filter_app": row["filter_app"],
        "filter_host": row["filter_host"],
        "filter_severity": row["filter_severity"],
        "match_pattern": row["match_pattern"],
        "is_regex": bool(row["is_regex"]),
        "threshold_count": row["threshold_count"],
        "window_seconds": row["window_seconds"],
        "cooldown_seconds": row["cooldown_seconds"],
        "ai_enrichment": bool(row["ai_enrichment"]),
        "is_enabled": bool(row["is_enabled"]),
        "notify_recovery": bool(row["notify_recovery"]),
        "group_by": row["group_by"],
        "notify": bool(row["notify"]),
    }


def _drop_rule_item(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "name": row["name"],
        "source_pattern": row["source_pattern"],
        "app_pattern": row["app_pattern"],
        "message_pattern": row["message_pattern"],
        "is_regex": bool(row["is_regex"]),
        "is_enabled": bool(row["is_enabled"]),
        "severity_threshold": row["severity_threshold"],
        "pattern_template": row["pattern_template"],
    }


def _stored_schedules(raw: Optional[str]) -> list[dict[str, Any]]:
    try:
        schedules = json.loads(raw or "[]")
    except ValueError:
        return []
    return [s for s in schedules if isinstance(s, dict)] if isinstance(schedules, list) else []


def _schedule_item(schedule: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in schedule.items() if k not in ("id", "is_active", "next_run")}


def _export_settings(conn: sqlite3.Connection, stored: dict[str, str]) -> tuple[dict[str, Any], dict[str, str]]:
    """The settings section, and the AI keys for the secrets block (provider -> key)."""
    out: dict[str, Any] = {}
    for key, kind in _SETTING_TYPES.items():
        raw = stored.get(key)
        if raw is None or (raw == "" and kind is not str):
            continue
        try:
            out[key] = _typed_setting(kind, raw)
        except ValueError:
            continue

    channel_id = _digest_channel_id(stored)
    if channel_id is not None:
        out["daily_digest_target"], index = _target_refs(conn).get(channel_id, (None, None))
        if index is not None:
            out["daily_digest_target_index"] = index
    elif "daily_digest_channel_id" in stored:
        out["daily_digest_target"] = None

    active = normalize_provider_id(stored.get("ai_provider"))
    providers: dict[str, dict[str, str]] = {}
    keys: dict[str, str] = {}
    for provider in AI_PROVIDERS:
        fields = {
            name: stored_provider_setting(stored, provider, name, active)
            for name in _PROVIDER_FIELDS
        }
        fields = {k: v for k, v in fields.items() if v}
        if fields:
            providers[provider] = fields
        # get_all_system_settings has already decrypted stored keys
        key = stored_provider_setting(stored, provider, "ai_api_key", active)
        if key:
            keys[provider] = key
    if providers:
        out["ai_providers"] = providers
    return out, keys


def build_export(conn: sqlite3.Connection, include_secrets: bool, app_version: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    The configuration file without its secrets block, and the secrets (empty when left out) for
    encrypt_secrets. Reads the database only.
    """
    conn.row_factory = sqlite3.Row
    stored = get_all_system_settings(conn)
    settings, ai_keys = _export_settings(conn, stored)
    secrets: dict[str, Any] = {}

    targets = []
    target_urls: dict[str, str] = {}
    urls_in_order: list[Optional[str]] = []
    for row in conn.execute("SELECT name, url, is_enabled FROM notification_channels ORDER BY id"):
        targets.append({"name": row["name"], "is_enabled": bool(row["is_enabled"])})
        url = _decrypt_or_none(row["url"])
        urls_in_order.append(url)
        if url:
            target_urls[row["name"]] = url

    docker_hosts = []
    client_keys: dict[str, str] = {}
    for row in conn.execute("SELECT * FROM docker_endpoints ORDER BY id"):
        docker_hosts.append({
            "name": row["name"],
            "local": row["id"] == 1,
            "url": row["url"],
            "source_alias": row["source_alias"],
            "enabled": bool(row["enabled"]),
            "tls_enabled": bool(row["tls_enabled"]),
            "verify_hostname": bool(row["verify_hostname"]),
            "ca_cert": row["ca_cert"] or None,
            "client_cert": row["client_cert"] or None,
            "has_client_key": bool(row["client_key"]),
            "exclude_containers": row["exclude_containers"] or "",
        })
        key = _decrypt_or_none(row["client_key"])
        if key:
            client_keys[row["name"]] = key

    aliases = [
        {"ip": row["ip"], "alias": row["alias"], "notes": row["notes"]}
        for row in conn.execute("SELECT ip, alias, notes FROM host_aliases ORDER BY ip")
    ]
    # A client certificate name is an entry of its own, beside the addresses: a server that does not
    # know them skips it as an entry with no address
    aliases += [
        {"certificate_name": row["name"], "alias": row["alias"], "notes": row["notes"]}
        for row in conn.execute(
            "SELECT c.name, h.alias, h.notes FROM syslog_host_certificates c JOIN syslog_hosts h ON h.id = c.host_id"
            " ORDER BY lower(c.name)"
        )
    ]

    refs = _target_refs(conn)
    alert_rules = []
    for row in conn.execute("SELECT * FROM alert_rules ORDER BY display_order, id"):
        rule = _alert_rule_item(row)
        rule["target"], index = refs.get(row["channel_id"], (None, None))
        if index is not None:
            rule["target_index"] = index
        alert_rules.append(rule)

    drop_rules = [_drop_rule_item(row) for row in conn.execute("SELECT * FROM drop_rules ORDER BY display_order, id")]

    severity_rules = [
        {
            "name": row["name"],
            "source_pattern": row["source_pattern"],
            "app_pattern": row["app_pattern"],
            "message_pattern": row["message_pattern"],
            "is_regex": bool(row["is_regex"]),
            "sent_severity": row["sent_severity"],
            "new_severity": row["new_severity"],
            "is_enabled": bool(row["is_enabled"]),
        }
        for row in conn.execute("SELECT * FROM severity_rules ORDER BY display_order, id")
    ]

    saved_views = []
    for row in conn.execute("SELECT name, query_params, is_pinned FROM saved_views ORDER BY id"):
        try:
            params = json.loads(row["query_params"] or "{}")
        except ValueError:
            continue
        saved_views.append({"name": row["name"], "query_params": params, "is_pinned": bool(row["is_pinned"])})

    schedules = [_schedule_item(s) for s in _stored_schedules(stored.get("maintenance_schedules"))]

    sections: dict[str, Any] = {
        "settings": settings,
        "notification_targets": targets,
        "docker_hosts": docker_hosts,
        "host_aliases": aliases,
        "alert_rules": alert_rules,
        "drop_rules": drop_rules,
        "severity_rules": severity_rules,
        "saved_views": saved_views,
        "maintenance_schedules": schedules,
    }

    if include_secrets:
        tokens = [
            {
                "name": row["name"],
                "token_hash": row["token_hash"],
                "token_prefix": row["token_prefix"],
                "scopes": json.loads(row["scopes"] or "[]"),
                "created_at": row["created_at"],
                "expires_at": row["expires_at"],
                "created_by": row["created_by"],
            }
            for row in conn.execute("SELECT * FROM api_tokens ORDER BY id")
        ]
        secrets = {
            "ai_api_keys": ai_keys,
            "oidc_client_secret": stored.get("oidc_client_secret", ""),
            "notification_urls": target_urls,
            "docker_client_keys": client_keys,
            "api_tokens": tokens,
        }
        # notification_urls, which older versions read, has room for one URL per name
        if any(index is not None for _name, index in refs.values()):
            secrets["notification_target_urls"] = urls_in_order

    document = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "logshed_version": app_version,
        "exported_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "secrets_included": include_secrets,
        "sections": sections,
    }
    return document, secrets


# ---------------------------------------------------------------------------
# Reading a file
# ---------------------------------------------------------------------------

@dataclass
class ConfigFile:
    """A configuration file read back, with its secrets when the password opened them."""
    sections: dict[str, Any]
    has_secrets: bool
    secrets: Optional[dict[str, Any]] = None
    logshed_version: Optional[str] = None
    exported_at: Optional[str] = None


def read_file(document: Any, password: Optional[str]) -> ConfigFile:
    """
    Checks a file's form and opens its secrets with the password. No password, or an empty one,
    reads the file without its secrets. Runs scrypt when there is a password: call it off the
    event loop.
    """
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise ConfigFileError("This is not a LogShed configuration file.")
    version = document.get("version")
    if not isinstance(version, int) or version < 1:
        raise ConfigFileError("The file has no format version.")
    if version > FORMAT_VERSION:
        raise ConfigFileError(
            "The file was exported by a newer version of LogShed. Update this server before importing it."
        )
    sections = document.get("sections")
    if not isinstance(sections, dict):
        raise ConfigFileError("The file has no sections.")
    for name, content in sections.items():
        if name == "settings":
            if not isinstance(content, dict):
                raise ConfigFileError("The file's settings are not an object.")
        elif name in SECTIONS:
            if not isinstance(content, list):
                raise ConfigFileError(f"The file's {name} section is not a list.")
            if len(content) > MAX_SECTION_ITEMS:
                raise ConfigFileError(f"The file's {name} section holds more than {MAX_SECTION_ITEMS} items.")

    block = document.get("secrets")
    secrets = None
    if block is not None and password:
        secrets = decrypt_secrets(block, password)
    return ConfigFile(
        sections={k: v for k, v in sections.items() if k in SECTIONS},
        has_secrets=block is not None,
        secrets=secrets,
        logshed_version=document.get("logshed_version") if isinstance(document.get("logshed_version"), str) else None,
        exported_at=document.get("exported_at") if isinstance(document.get("exported_at"), str) else None,
    )


# ---------------------------------------------------------------------------
# Import plan
# ---------------------------------------------------------------------------

@dataclass
class PlanItem:
    """One item of a section: what the import does with it."""
    label: str
    action: str  # "add", "replace", "unchanged" (a match already the same) or "skip"
    data: dict[str, Any] = field(default_factory=dict)
    existing_id: Any = None
    note: Optional[str] = None
    # What a replace replaces, as this server would export it (sections whose names may repeat)
    current: Optional[dict[str, Any]] = None
    # An alert rule's notification target on this server (None: every target, or the one it names is missing)
    channel_id: Optional[int] = None


@dataclass
class SectionPlan:
    name: str
    items: list[PlanItem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # The settings section: the daily digest's target on this server
    channel_id: Optional[int] = None

    def count(self, action: str) -> int:
        return sum(1 for item in self.items if item.action == action)


def _item_dicts(cfg: ConfigFile, section: str, plan: SectionPlan) -> list[dict[str, Any]]:
    items = []
    for index, raw in enumerate(cfg.sections.get(section) or []):
        if isinstance(raw, dict):
            items.append(raw)
        else:
            plan.items.append(PlanItem(label=f"Item {index + 1}", action="skip", note="Not an object."))
    return items


def _name_of(raw: dict[str, Any]) -> str:
    value = raw.get("name")
    return value.strip() if isinstance(value, str) else ""


def _secret_map(cfg: ConfigFile, key: str) -> dict[str, Any]:
    value = (cfg.secrets or {}).get(key)
    return value if isinstance(value, dict) else {}


def _content_key(item: dict[str, Any]) -> str:
    """Two items with the same key are the same in every field (one left out is the same as null)."""
    return json.dumps({k: v for k, v in item.items() if v is not None}, sort_keys=True, default=str)


def _pair(wanted: list[list[Any]], existing: list[list[Any]]) -> list[Optional[int]]:
    """
    Which existing item each wanted one is, as an index into existing (None: a new one). Names may
    repeat, so each item brings a list of keys, the closest match first: every item is tried by its
    first key, then those left by their second, and so on. An existing item is used once, in order.
    A key of None matches nothing.
    """
    pairs: list[Optional[int]] = [None] * len(wanted)
    used: set[int] = set()
    for level in range(max((len(keys) for keys in wanted), default=0)):
        free: dict[Any, deque[int]] = {}
        for j, keys in enumerate(existing):
            if j not in used and keys[level] is not None:
                free.setdefault(keys[level], deque()).append(j)
        for i, keys in enumerate(wanted):
            if pairs[i] is None and keys[level] is not None and free.get(keys[level]):
                pairs[i] = free[keys[level]].popleft()
                used.add(pairs[i])
    return pairs


class _Targets:
    """Finds the notification target on this server that a file's alert rule or daily digest means."""

    def __init__(self, conn: sqlite3.Connection, cfg: ConfigFile, plan: SectionPlan):
        self._here: dict[str, list[int]] = {}
        for row in conn.execute("SELECT id, name FROM notification_channels ORDER BY id"):
            self._here.setdefault(_name_key(row[1]), []).append(row[0])
        # The file's own targets: place in its list and what the import does with each
        self._file: dict[str, dict[int, PlanItem]] = {}
        planned = iter(item for item in plan.items if item.data)
        for place, raw in enumerate(cfg.sections.get("notification_targets") or []):
            if isinstance(raw, dict) and _name_of(raw):
                self._file.setdefault(_name_key(raw["name"]), {})[place] = next(planned)

    def find(self, name: str, index: Any, now: Optional[int]) -> tuple[Optional[int], bool]:
        """
        The target's id here (None when it is not here), and whether importing the file's targets
        would add it. now is the target in use here, kept when it has that name and the file does
        not say for certain which one it means: an older version's file with several of that name,
        or a file read without the target's URL, where namesakes are only matched in order.
        """
        key = _name_key(name)
        here, in_file = self._here.get(key, []), self._file.get(key, {})
        if not in_file:
            return (now if now in here else here[-1] if here else None), False
        if isinstance(index, int) and index in in_file:
            meant = [in_file[index]]
        else:
            meant = list(in_file.values())
        if now in here and (len(meant) > 1 or not meant[0].data["url"]):
            return now, False
        ids = [item.existing_id for item in meant if item.existing_id is not None]
        return (ids[-1] if ids else None), any(item.action == "add" for item in meant)


def _plan_targets(conn: sqlite3.Connection, cfg: ConfigFile) -> SectionPlan:
    plan = SectionPlan("notification_targets")
    by_name = _secret_map(cfg, "notification_urls")
    # From a file whose names repeat: each target's URL, in the order of the section
    in_order = (cfg.secrets or {}).get("notification_target_urls")
    raws = cfg.sections.get("notification_targets") or []
    in_order = in_order if isinstance(in_order, list) and len(in_order) == len(raws) else None
    # An older file has one URL for a name, that of the last target with it
    last_place = {raw.get("name"): place for place, raw in enumerate(raws)
                  if isinstance(raw, dict) and isinstance(raw.get("name"), str)}

    wanted: list[dict[str, Any]] = []
    namesake: list[bool] = []
    for place, raw in enumerate(raws):
        if not isinstance(raw, dict):
            plan.items.append(PlanItem(label=f"Item {place + 1}", action="skip", note="Not an object."))
            continue
        name = _name_of(raw)
        if not name:
            plan.items.append(PlanItem(label="(no name)", action="skip", note="A target needs a name."))
            continue
        shared = in_order is None and last_place[raw["name"]] != place
        url = in_order[place] if in_order is not None else None if shared else by_name.get(raw["name"])
        wanted.append({"name": name, "is_enabled": bool(raw.get("is_enabled", True)),
                       "url": url if isinstance(url, str) and url else None})
        namesake.append(shared and isinstance(by_name.get(raw["name"]), str))

    def keys(item: dict[str, Any]) -> list[Any]:
        name, enabled, url = _name_key(item["name"]), item["is_enabled"], item["url"]
        return [(name, enabled, url) if url else None, (name, url) if url else None, (name, enabled), name]

    ids, existing = [], []
    for row in conn.execute("SELECT id, name, url, is_enabled FROM notification_channels ORDER BY id"):
        ids.append(row[0])
        # Its URL is compared only with a file whose secrets were read
        url = _decrypt_or_none(row[2]) if cfg.secrets is not None else None
        existing.append({"name": row[1], "is_enabled": bool(row[3]), "url": url})
    pairs = _pair([keys(w) for w in wanted], [keys(e) for e in existing])
    for data, match, no_url_of_its_own in zip(wanted, pairs, namesake):
        item = PlanItem(label=data["name"], action="add", data=data)
        if match is not None:
            item.action, item.existing_id, item.current = "replace", ids[match], existing[match]
            item.note = None if data["url"] else "Keeps this server's URL."
        elif not data["url"]:
            item.action = "skip"
            item.note = (
                "The file has only the URL of another target of the same name: add this one by hand."
                if no_url_of_its_own else "Its URL is a secret: import the file with its password to add it."
            )
        plan.items.append(item)
    return plan


def _plan_docker_hosts(conn: sqlite3.Connection, cfg: ConfigFile) -> SectionPlan:
    plan = SectionPlan("docker_hosts")
    existing = {row[1]: row[0] for row in conn.execute("SELECT id, name FROM docker_endpoints")}
    keys = _secret_map(cfg, "docker_client_keys")
    for raw in _item_dicts(cfg, "docker_hosts", plan):
        name = _name_of(raw)
        local = bool(raw.get("local"))
        if not name and not local:
            plan.items.append(PlanItem(label="(no name)", action="skip", note="A Docker host needs a name."))
            continue
        key = keys.get(raw.get("name")) if isinstance(keys.get(raw.get("name")), str) else None
        data = {
            "name": name,
            "url": raw.get("url"),
            "source_alias": raw.get("source_alias") or "docker",
            "enabled": bool(raw.get("enabled", True)),
            "tls_enabled": bool(raw.get("tls_enabled", False)),
            "verify_hostname": bool(raw.get("verify_hostname", True)),
            "ca_cert": raw.get("ca_cert") or None,
            "client_cert": raw.get("client_cert") or None,
            "exclude_containers": raw.get("exclude_containers") or "",
        }
        if key:
            data["client_key"] = key
        missing_key = bool(raw.get("has_client_key")) and not key
        if local:
            # The local host is always host 1 and keeps its name, and its address: that comes from
            # this server's own DOCKER_HOST (a socket, or a socket proxy beside it)
            data.pop("name")
            data.pop("url")
            plan.items.append(PlanItem(label="Local Docker host", action="replace", data=data, existing_id=1,
                                       note="Keeps this server's client key." if missing_key else None))
            # The import stores these, but the environment's values keep applying on this server
            for env_field, (var, _value) in primary_docker_env().items():
                if env_field in data:
                    plan.notes.append(
                        f"Primary Docker's {env_field} is set by {var} on this server: the imported value is saved "
                        f"and takes effect only if {var} is removed."
                    )
            continue
        match = existing.get(name)
        if match is not None:
            plan.items.append(PlanItem(label=name, action="replace", data=data, existing_id=match,
                                       note="Keeps this server's client key." if missing_key else None))
        else:
            note = None
            if missing_key:
                data["enabled"] = False
                note = "Added turned off: its TLS client key is a secret. Add the key in Settings > Sources, then turn it on."
            plan.items.append(PlanItem(label=name, action="add", data=data, note=note))
    return plan


def _plan_aliases(conn: sqlite3.Connection, cfg: ConfigFile) -> SectionPlan:
    plan = SectionPlan("host_aliases")
    existing = {row[0] for row in conn.execute("SELECT ip FROM host_aliases")}
    certificates = {row[0].lower() for row in conn.execute("SELECT name FROM syslog_host_certificates")}
    for raw in _item_dicts(cfg, "host_aliases", plan):
        alias = raw.get("alias").strip() if isinstance(raw.get("alias"), str) else ""
        if "certificate_name" in raw and "ip" not in raw:
            cert = raw["certificate_name"].strip() if isinstance(raw["certificate_name"], str) else ""
            try:
                cert = normalize_certificate_name(cert)
            except ValueError:
                cert = ""
            if not cert or not alias:
                plan.items.append(PlanItem(
                    label=cert or "(no certificate name)", action="skip",
                    note="A certificate name entry needs a certificate name and an alias.",
                ))
                continue
            known = cert.lower() in certificates
            data = {
                "certificate_name": cert, "alias": alias,
                "notes": raw.get("notes") if isinstance(raw.get("notes"), str) else None,
            }
            plan.items.append(PlanItem(label=f"certificate {cert} = {alias}", action="replace" if known else "add",
                                       data=data, existing_id=cert.lower() if known else None))
            continue
        ip = raw.get("ip").strip() if isinstance(raw.get("ip"), str) else ""
        if not ip or not alias:
            plan.items.append(PlanItem(label=ip or "(no address)", action="skip", note="An alias needs an address and a name."))
            continue
        try:
            # Saved aliases are in this form; a file from before 1.5.0 may hold another one
            ip = str(ipaddress.ip_address(ip))
        except ValueError:
            pass  # 'docker'; an address that does not parse is refused when applied
        data = {"ip": ip, "alias": alias, "notes": raw.get("notes") if isinstance(raw.get("notes"), str) else None}
        plan.items.append(PlanItem(label=f"{ip} = {alias}", action="replace" if ip in existing else "add", data=data,
                                   existing_id=ip if ip in existing else None))
    # A file lists a host once per address and certificate name (a 1.5.x file once per address, each
    # with its own notes), and each entry replaces the host's notes. So every entry carries its host's
    # last non-blank note, as the v6 migration keeps, and None only when all of them are blank.
    # A skipped entry has no data.
    host_notes: dict[str, Optional[str]] = {}
    for item in plan.items:
        if not item.data:
            continue
        key = item.data["alias"].strip().lower()
        note = item.data["notes"]
        if note is not None and note.strip():
            host_notes[key] = note
        else:
            host_notes.setdefault(key, None)
    for item in plan.items:
        if item.data:
            item.data["notes"] = host_notes[item.data["alias"].strip().lower()]
    return plan


def _plan_by_name(conn: sqlite3.Connection, cfg: ConfigFile, section: str, table: str) -> SectionPlan:
    plan = SectionPlan(section)
    existing = {row[1].strip().lower(): row[0] for row in conn.execute(f"SELECT id, name FROM {table}") if row[1]}
    for raw in _item_dicts(cfg, section, plan):
        name = _name_of(raw)
        if not name:
            plan.items.append(PlanItem(label="(no name)", action="skip", note="It needs a name."))
            continue
        match = existing.get(name.lower())
        plan.items.append(PlanItem(label=name, action="replace" if match is not None else "add", data=dict(raw),
                                   existing_id=match))
    return plan


# A file from before 1.5.0 has no notify_recovery, group_by or notify; importing it keeps the defaults
_ALERT_RULE_DEFAULTS: dict[str, Any] = {"notify_recovery": True, "group_by": None, "notify": True}


def _alert_rule_content(raw: dict[str, Any]) -> dict[str, Any]:
    return {**_ALERT_RULE_DEFAULTS, **{k: v for k, v in raw.items() if k not in ("target", "target_index")}}


def _plan_alert_rules(conn: sqlite3.Connection, cfg: ConfigFile, targets: _Targets) -> SectionPlan:
    plan = SectionPlan("alert_rules")
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM alert_rules ORDER BY display_order, id").fetchall()
    existing = [_alert_rule_item(row) for row in rows]
    wanted = []
    for raw in _item_dicts(cfg, "alert_rules", plan):
        if _name_of(raw):
            wanted.append(raw)
        else:
            plan.items.append(PlanItem(label="(no name)", action="skip", note="It needs a name."))

    def named_target(raw: dict[str, Any]) -> Optional[str]:
        # A rule that only records to History uses no target
        target = raw.get("target") if raw.get("notify", True) else None
        return target if isinstance(target, str) and target.strip() else None

    def keys(item: dict[str, Any], channel: Any) -> list[Any]:
        content, name = _content_key(item), _name_key(item["name"])
        lines = [item.get(k) for k in ("rule_type", "filter_app", "filter_host", "filter_severity", "match_pattern")]
        return [(content, channel), content, (name, _content_key(dict(enumerate(lines)))), name]

    wanted_keys = []
    for raw in wanted:
        target = named_target(raw)
        channel = targets.find(target, raw.get("target_index"), None)[0] if target else None
        wanted_keys.append(keys(_alert_rule_content(raw), channel))
    pairs = _pair(wanted_keys, [keys(e, row["channel_id"] if e["notify"] else None) for e, row in zip(existing, rows)])
    for raw, match in zip(wanted, pairs):
        item = PlanItem(label=_name_of(raw), action="add", data=dict(raw))
        now = None
        if match is not None:
            now = rows[match]["channel_id"]
            item.action, item.existing_id, item.current = "replace", rows[match]["id"], existing[match]
        target = named_target(raw)
        added = False
        if target:
            item.channel_id, added = targets.find(target, raw.get("target_index"), now)
        if target and item.channel_id is None:
            if added:
                item.note = f"Its target '{target}' is added by this file: import Notification targets too, or the rule is imported turned off."
            else:
                item.note = f"Its target '{target}' will not be on this server, so it is imported turned off."
        elif match is not None and _same(_alert_rule_content(raw), existing[match]) and (
            item.channel_id == now or not existing[match]["notify"]
        ):
            item.action = "unchanged"
        plan.items.append(item)
    return plan


def _drop_rule_key(raw: dict[str, Any]) -> tuple:
    def text(v: Any) -> str:
        return v.strip() if isinstance(v, str) else ""
    return (
        text(raw.get("source_pattern")).lower(),
        text(raw.get("app_pattern")).lower(),
        text(raw.get("message_pattern")),
        bool(raw.get("is_regex")),
        raw.get("severity_threshold"),
    )


def _plan_drop_rules(conn: sqlite3.Connection, cfg: ConfigFile) -> SectionPlan:
    plan = SectionPlan("drop_rules")
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM drop_rules ORDER BY display_order, id").fetchall()
    existing = [_drop_rule_item(row) for row in rows]
    wanted = _item_dicts(cfg, "drop_rules", plan)

    def keys(raw: dict[str, Any]) -> list[Any]:
        # A drop rule without a name is the same rule when it drops the same logs
        name, criteria = _name_key(raw.get("name")), repr(_drop_rule_key(raw))
        return [_content_key(raw), (name, criteria), name or None]

    for raw, match in zip(wanted, _pair([keys(w) for w in wanted], [keys(e) for e in existing])):
        item = PlanItem(label=_name_of(raw) or f"(no name) {raw.get('message_pattern') or '*'}", action="add", data=dict(raw))
        if match is not None:
            item.action, item.existing_id, item.current = "replace", rows[match]["id"], existing[match]
        plan.items.append(item)
    return plan


def _severity_rule_key(raw: dict[str, Any]) -> tuple:
    from app.services.severity_rules import criteria_key

    def text(v: Any) -> Optional[str]:
        return v if isinstance(v, str) else None
    sent = raw.get("sent_severity")
    return criteria_key(text(raw.get("source_pattern")), text(raw.get("app_pattern")),
                        text(raw.get("message_pattern")), sent if isinstance(sent, int) else None)


def _plan_severity_rules(conn: sqlite3.Connection, cfg: ConfigFile) -> SectionPlan:
    """
    A severity rule is the same rule when it matches the same lines (hosts, apps, text and sent
    severity), as in the Rules tab's import: its name is often the default, so names repeat.
    """
    plan = SectionPlan("severity_rules")
    conn.row_factory = sqlite3.Row
    by_criteria: dict[tuple, int] = {}
    for row in conn.execute("SELECT * FROM severity_rules ORDER BY display_order, id"):
        by_criteria.setdefault(_severity_rule_key(dict(row)), row["id"])
    seen: set[tuple] = set()
    for raw in _item_dicts(cfg, "severity_rules", plan):
        key = _severity_rule_key(raw)
        label = _name_of(raw) or f"(no name) {raw.get('message_pattern') or '*'}"
        if key in seen:
            plan.items.append(PlanItem(label=label, action="skip",
                                       note="An earlier rule in this file matches the same lines."))
            continue
        seen.add(key)
        match = by_criteria.get(key)
        plan.items.append(PlanItem(label=label, action="replace" if match is not None else "add", data=dict(raw),
                                   existing_id=match))
    return plan


def _plan_schedules(conn: sqlite3.Connection, cfg: ConfigFile) -> SectionPlan:
    plan = SectionPlan("maintenance_schedules")
    row = conn.execute("SELECT value FROM system_settings WHERE key = 'maintenance_schedules'").fetchone()
    stored = [s for s in _stored_schedules(row[0] if row else None) if isinstance(s.get("name"), str)]
    existing = [_schedule_item(s) for s in stored]
    wanted = []
    for raw in _item_dicts(cfg, "maintenance_schedules", plan):
        if _name_of(raw):
            wanted.append(raw)
        else:
            plan.items.append(PlanItem(label="(no name)", action="skip", note="A schedule needs a name."))

    def keys(raw: dict[str, Any]) -> list[Any]:
        name = _name_key(raw["name"])
        times = [raw.get(k) for k in ("recurrence", "day_of_week", "day_of_month", "start_time", "target_app", "target_host")]
        return [_content_key(raw), (name, _content_key(dict(enumerate(times)))), name]

    for raw, match in zip(wanted, _pair([keys(w) for w in wanted], [keys(e) for e in existing])):
        item = PlanItem(label=_name_of(raw), action="add", data=dict(raw))
        if match is not None:
            item.action, item.existing_id, item.current = "replace", stored[match].get("id"), existing[match]
        plan.items.append(item)
    return plan


def _parse_time(value: str) -> Optional[datetime.datetime]:
    try:
        return datetime.datetime.fromisoformat(value)
    except ValueError:
        return None


def _plan_tokens(conn: sqlite3.Connection, cfg: ConfigFile) -> SectionPlan:
    plan = SectionPlan("api_tokens")
    tokens = (cfg.secrets or {}).get("api_tokens")
    if not isinstance(tokens, list):
        return plan
    existing = {row[1]: row[0] for row in conn.execute("SELECT id, token_hash FROM api_tokens")}
    for raw in tokens:
        if not isinstance(raw, dict):
            continue
        name = _name_of(raw)
        token_hash = raw.get("token_hash")
        expires_at = raw.get("expires_at")
        # A token whose expiry cannot be read would never expire
        bad_expiry = expires_at is not None and (not isinstance(expires_at, str) or _parse_time(expires_at) is None)
        if not name or not isinstance(token_hash, str) or len(token_hash) != 64 or bad_expiry:
            plan.items.append(PlanItem(label=name or "(no name)", action="skip", note="The token is damaged."))
            continue
        match = existing.get(token_hash)
        plan.items.append(PlanItem(label=name, action="replace" if match is not None else "add", data=dict(raw),
                                   existing_id=match))
    return plan


def _plan_settings(conn: sqlite3.Connection, cfg: ConfigFile, targets: _Targets) -> SectionPlan:
    plan = SectionPlan("settings")
    wanted = cfg.sections.get("settings")
    if not isinstance(wanted, dict):
        return plan
    stored_now = get_all_system_settings(conn)
    current, current_keys = _export_settings(conn, stored_now)
    ai_keys = _secret_map(cfg, "ai_api_keys")
    for key, value in wanted.items():
        if key == "ai_providers":
            if not isinstance(value, dict):
                continue
            for provider, fields in value.items():
                if not isinstance(fields, dict) or normalize_provider_id(provider) not in AI_PROVIDERS:
                    plan.notes.append(f"AI provider '{provider}' is not one this version knows, so it is left out.")
                    continue
                now = (current.get("ai_providers") or {}).get(provider, {})
                for name, note in RETIRED_PROVIDER_FIELD_NOTES.items():
                    if fields.get(name) and note not in plan.notes:
                        plan.notes.append(note)
                for name in _PROVIDER_FIELDS:
                    if name in fields and fields[name] != now.get(name, ""):
                        plan.items.append(PlanItem(label=f"{provider} {name}", action="replace"))
            continue
        if key in RETIRED_SETTING_NOTES:
            plan.notes.append(RETIRED_SETTING_NOTES[key])
            continue
        if key == "daily_digest_target_index":
            continue
        if key == "daily_digest_target" and isinstance(value, str) and value.strip():
            now = _digest_channel_id(stored_now)
            plan.channel_id, _added = targets.find(value, wanted.get("daily_digest_target_index"), now)
            if plan.channel_id is None or plan.channel_id != now:
                plan.items.append(PlanItem(label=key, action="replace"))
            continue
        if key not in _SETTING_TYPES and key != "daily_digest_target":
            plan.notes.append(f"Setting '{key}' is not one this version knows, so it is left out.")
            continue
        if current.get(key) != value:
            plan.items.append(PlanItem(label=key, action="replace"))
    locked = env_overrides()
    reached = [i.label for i in plan.items if i.label in _HOW_REACHED and i.label not in locked]
    if reached:
        plan.notes.append(
            f"{', '.join(reached)} describe how the old server was reached. Leave Settings unticked if this server "
            "is reached another way: with Force Secure Session Cookies on, signing in over plain HTTP fails."
        )
    for provider, key in ai_keys.items():
        if normalize_provider_id(provider) in AI_PROVIDERS and key != current_keys.get(normalize_provider_id(provider)):
            plan.items.append(PlanItem(label=f"{provider} API key", action="replace"))
    oidc_secret = (cfg.secrets or {}).get("oidc_client_secret")
    if isinstance(oidc_secret, str) and oidc_secret and oidc_secret != stored_now.get("oidc_client_secret", ""):
        plan.items.append(PlanItem(label="OIDC client secret", action="replace"))
    _note_new_issuer(plan, wanted.get("oidc_issuer_url"), stored_now, locked, bool(oidc_secret))
    # The import stores these, but the environment's values keep applying on this server
    in_file = [key for key in wanted if key in locked]
    if isinstance(oidc_secret, str) and oidc_secret and "oidc_client_secret" in locked:
        in_file.append("oidc_client_secret")
    for key in in_file:
        plan.notes.append(
            f"{key} is set by {locked[key]} on this server: the imported value is saved and takes effect only if "
            f"{locked[key]} is removed."
        )
    return plan


def _note_new_issuer(
    plan: SectionPlan, issuer: Any, stored_now: dict[str, str], locked: dict[str, str], secret_in_file: bool
) -> None:
    """Says what a file that changes the OIDC issuer does to this server's client secret (the import's result repeats it)."""
    if not isinstance(issuer, str) or not is_new_oidc_issuer(stored_now.get("oidc_issuer_url"), issuer):
        return
    if "oidc_client_secret" not in locked and stored_now.get("oidc_client_secret") and not secret_in_file:
        note = "The file changes the OIDC issuer URL, which clears the client secret saved on this server. "
        if "oidc_issuer_url" in locked:
            note += (
                f"Single sign-on here uses that secret with {locked['oidc_issuer_url']}, so it stops working until you "
                "enter the secret again."
            )
        else:
            note += "Enter it again after the import if the new provider needs one."
        plan.notes.append(note)
    if "oidc_client_secret" in locked and "oidc_issuer_url" not in locked:
        plan.notes.append(
            f"The file changes the OIDC issuer URL: signing in then sends the secret from {locked['oidc_client_secret']} "
            "to the new address. Set OIDC_ISSUER_URL as well to lock the address."
        )


def _same(wanted: dict[str, Any], current: Optional[dict[str, Any]], keys: Optional[tuple[str, ...]] = None) -> bool:
    if current is None:
        return False
    # Without a list, every key either side has: a row stored before a field existed has no value
    # for it, and a file that sets one is a change, not the same
    return all(wanted.get(k) == current.get(k) for k in (keys or tuple(set(current) | set(wanted))))


def _mark_unchanged(plans: dict[str, SectionPlan], current: dict[str, Any], secrets: dict[str, Any]) -> None:
    """Marks each replace whose item already matches this server's as "unchanged" (nothing to do)."""
    def by(section: str, key) -> dict[Any, dict[str, Any]]:
        return {key(item): item for item in current.get(section, [])}

    for item in plans["notification_targets"].items:
        # Without a URL in the file, this server's is kept, so only the rest is compared
        fields = ("name", "is_enabled", "url") if item.data.get("url") else ("name", "is_enabled")
        if item.action == "replace" and _same(item.data, item.current, fields):
            item.action, item.note = "unchanged", None

    for section in ("drop_rules", "maintenance_schedules"):
        for item in plans[section].items:
            if item.action == "replace" and _same(item.data, item.current):
                item.action = "unchanged"

    client_keys = secrets.get("docker_client_keys", {})
    hosts = by("docker_hosts", lambda d: ("local",) if d["local"] else d["name"])
    host_fields = ("source_alias", "enabled", "tls_enabled", "verify_hostname", "ca_cert", "client_cert", "exclude_containers")
    for item in plans["docker_hosts"].items:
        if item.action != "replace":
            continue
        cur = hosts.get(("local",) if item.existing_id == 1 else item.data.get("name"))
        key = item.data.get("client_key")
        fields = host_fields if item.existing_id == 1 else ("url", *host_fields)
        if _same(item.data, cur, fields) and (key is None or key == client_keys.get(cur["name"])):
            item.action, item.note = "unchanged", None

    def alias_key(a: dict[str, Any]) -> Any:
        return a["ip"] if "ip" in a else ("certificate", a["certificate_name"].lower())

    aliases = by("host_aliases", alias_key)
    for item in plans["host_aliases"].items:
        if item.action == "replace" and _same(item.data, aliases.get(alias_key(item.data)), ("alias", "notes")):
            item.action = "unchanged"

    severities = {_severity_rule_key(r): r for r in reversed(current.get("severity_rules", []))}
    for item in plans["severity_rules"].items:
        if item.action == "replace" and _same(item.data, severities.get(_severity_rule_key(item.data))):
            item.action, item.note = "unchanged", None

    views = by("saved_views", lambda v: _name_key(v["name"]))
    for item in plans["saved_views"].items:
        if item.action == "replace" and _same(item.data, views.get(_name_key(item.data["name"]))):
            item.action = "unchanged"

    tokens = {t["token_hash"]: t for t in secrets.get("api_tokens", [])}
    for item in plans["api_tokens"].items:
        if item.action == "replace" and _same(item.data, tokens.get(item.data.get("token_hash")), ("name", "scopes", "expires_at")):
            item.action = "unchanged"


def plan_import(conn: sqlite3.Connection, cfg: ConfigFile) -> list[SectionPlan]:
    """What an import of every section in the file would do, in the order it is applied."""
    current, current_secrets = build_export(conn, cfg.secrets is not None, "")
    conn.row_factory = sqlite3.Row
    target_plan = _plan_targets(conn, cfg)
    targets = _Targets(conn, cfg, target_plan)
    plans = {
        "notification_targets": target_plan,
        "docker_hosts": _plan_docker_hosts(conn, cfg),
        "host_aliases": _plan_aliases(conn, cfg),
        "alert_rules": _plan_alert_rules(conn, cfg, targets),
        "drop_rules": _plan_drop_rules(conn, cfg),
        "severity_rules": _plan_severity_rules(conn, cfg),
        "saved_views": _plan_by_name(conn, cfg, "saved_views", "saved_views"),
        "maintenance_schedules": _plan_schedules(conn, cfg),
        "api_tokens": _plan_tokens(conn, cfg),
        "settings": _plan_settings(conn, cfg, targets),
    }
    _mark_unchanged(plans, current["sections"], current_secrets)
    in_file = set(cfg.sections) | ({"api_tokens"} if cfg.secrets and cfg.secrets.get("api_tokens") else set())
    return [plans[name] for name in SECTIONS if name in in_file]
