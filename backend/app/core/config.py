"""
Application configuration for LogShed.
Manages environment variables, filesystem paths, and defaults.
"""

import asyncio
import hashlib
import json
import logging
import math
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar, Union

from app.core.ai_providers import AI_PROVIDERS, DEFAULT_AI_PROVIDER

logger = logging.getLogger(__name__)

def get_data_dir() -> Path:
    """Returns the configured data directory path."""
    return Path(os.environ.get("DATA_DIR", "/data"))

def get_db_path() -> Path:
    """Returns the configured database file path."""
    env_path = os.environ.get("DB_PATH")
    if env_path:
        return Path(env_path)
    return get_data_dir() / "logs.db"

def get_secret_key_path() -> Path:
    """Returns the path to the persisted secret key file."""
    env_path = os.environ.get("SECRET_KEY_PATH")
    if env_path:
        return Path(env_path)
    return get_data_dir() / ".secret_key"

def get_secret_key_override() -> Optional[str]:
    """
    LOGSHED_SECRET_KEY without surrounding whitespace, or None when it is unset or blank: read as a
    passphrase, a blank value would give a master key anyone can derive.
    """
    value = os.environ.get("LOGSHED_SECRET_KEY", "").strip()
    return value or None

def get_syslog_port() -> int:
    """
    Returns the configured Syslog UDP and TCP listening port.
    Reads SYSLOG_PORT environment variable (default: 1514).
    Validates that the port is an integer in the range 1 <= port <= 65535,
    falling back to 1514 if unset or invalid.
    """
    raw = os.environ.get("SYSLOG_PORT", "1514")
    try:
        val = int(raw.strip())
        if 1 <= val <= 65535:
            return val
    except (ValueError, TypeError):
        pass
    return 1514

def get_syslog_tls_port() -> int:
    """The syslog TLS listener's port (SYSLOG_TLS_PORT, default 6514; 6514 for a value out of range)."""
    raw = os.environ.get("SYSLOG_TLS_PORT", "6514")
    try:
        val = int(raw.strip())
        if 1 <= val <= 65535:
            return val
    except (ValueError, TypeError):
        pass
    return 6514


def get_syslog_tls_files() -> Optional[tuple[str, str, Optional[str]]]:
    """
    The syslog TLS listener's certificate, key and optional client CA files. None (listener off)
    unless both SYSLOG_TLS_CERT_FILE and SYSLOG_TLS_KEY_FILE are set.
    """
    cert = (os.environ.get("SYSLOG_TLS_CERT_FILE") or "").strip()
    key = (os.environ.get("SYSLOG_TLS_KEY_FILE") or "").strip()
    client_ca = (os.environ.get("SYSLOG_TLS_CLIENT_CA_FILE") or "").strip()
    if not cert or not key:
        return None
    return cert, key, client_ca or None


def get_syslog_max_tcp_connections() -> int:
    """
    Returns the maximum concurrent Syslog TCP connections allowed.
    The effective setting (resolve_setting): SYSLOG_MAX_TCP_CONNECTIONS, else Settings > Advanced, else 250.
    """
    return int(get_cached_setting("syslog_max_tcp_connections", 250))

def get_syslog_max_tcp_connections_per_ip() -> int:
    """
    Returns the maximum concurrent Syslog TCP connections allowed from one source IP:
    SYSLOG_MAX_TCP_CONNECTIONS_PER_IP, else Settings > Advanced, else 20.
    """
    return int(get_cached_setting("syslog_max_tcp_connections_per_ip", 20))

DEFAULT_SYSLOG_UDP_RECEIVE_BUFFER_BYTES = 8 * 1024 * 1024
_MAX_SOCKET_BUFFER_BYTES = 2**31 - 1

def get_syslog_udp_receive_buffer_bytes() -> int:
    """
    Returns the receive buffer size (SO_RCVBUF) requested for the Syslog UDP socket, in bytes.
    Reads SYSLOG_UDP_RECEIVE_BUFFER_BYTES (default: 8 MiB); 0 leaves the OS default. A value
    that is not an integer from 0 to 2147483647 falls back to the default with a warning.
    """
    raw = os.environ.get("SYSLOG_UDP_RECEIVE_BUFFER_BYTES", "").strip()
    if not raw:
        return DEFAULT_SYSLOG_UDP_RECEIVE_BUFFER_BYTES
    try:
        val = int(raw)
        if 0 <= val <= _MAX_SOCKET_BUFFER_BYTES:
            return val
    except ValueError:
        pass
    logging.getLogger(__name__).warning(
        f"Invalid SYSLOG_UDP_RECEIVE_BUFFER_BYTES value {raw!r}: expected a whole number of bytes "
        f"from 0 to {_MAX_SOCKET_BUFFER_BYTES}. Using the default of {DEFAULT_SYSLOG_UDP_RECEIVE_BUFFER_BYTES}."
    )
    return DEFAULT_SYSLOG_UDP_RECEIVE_BUFFER_BYTES

def get_syslog_tcp_inactivity_timeout() -> float:
    """
    Returns the Syslog TCP inactivity timeout in seconds.
    The effective setting (resolve_setting): SYSLOG_TCP_INACTIVITY_TIMEOUT, else Settings > Advanced, else 0.0.
    """
    return float(get_cached_setting("syslog_tcp_inactivity_timeout", 0.0))

def get_docker_host() -> str:
    """Returns the Docker host socket or proxy address."""
    return os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock")

def get_docker_additional_hosts() -> list[dict[str, Any]]:
    """
    Parse and validate DOCKER_ADDITIONAL_HOSTS from the environment.
    Returns a list of validated host dictionaries.
    """
    raw = os.environ.get("DOCKER_ADDITIONAL_HOSTS", "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except Exception as e:
        logger.warning(f"Invalid JSON in DOCKER_ADDITIONAL_HOSTS: {e}")
        return []
    if not isinstance(parsed, list):
        logger.warning("DOCKER_ADDITIONAL_HOSTS must be a JSON array of objects.")
        return []

    results: list[dict[str, Any]] = []
    for position, item in enumerate(parsed, start=1):
        if not isinstance(item, dict):
            logger.warning(f"DOCKER_ADDITIONAL_HOSTS entry {position} is not a JSON object and is skipped.")
            continue
        name = str(item.get("name", "")).strip()
        url = str(item.get("url", "")).strip()
        if not name or not url:
            logger.warning(f"DOCKER_ADDITIONAL_HOSTS entry {position} has no name or url and is skipped.")
            continue
        results.append({
            "name": name,
            "url": url,
            "source_alias": str(item.get("source_alias", "docker")).strip() or "docker",
            "enabled": 1 if parse_bool(item.get("enabled"), True) else 0,
            "tls_enabled": 1 if parse_bool(item.get("tls_enabled"), False) else 0,
            "ca_cert": str(item.get("ca_cert", "")).strip() or None if item.get("ca_cert") else None,
            "client_cert": str(item.get("client_cert", "")).strip() or None if item.get("client_cert") else None,
            "client_key": str(item.get("client_key", "")).strip() or None if item.get("client_key") else None,
            "exclude_containers": str(item.get("exclude_containers", "")).strip(),
        })
    return results

def is_debug_or_dev() -> bool:
    """Returns True if running in development mode or debug is enabled."""
    return (
        os.environ.get("ENVIRONMENT", "").lower() == "development"
        or env_bool("DEBUG", False)
    )


def get_cors_origins() -> list[str]:
    """
    Returns the list of allowed CORS origins.
    Strictly defaults to [] in production (same-origin React SPA bundle).
    Populates development origins only if ENVIRONMENT=development (DEBUG alone does not),
    or if explicitly overridden via the CORS_ORIGINS environment variable.
    A wildcard "*" entry is dropped: with credentials allowed, Starlette would echo any
    Origin back, letting every website send credentialed requests to LogShed.
    """
    env_origins = os.environ.get("CORS_ORIGINS")
    if env_origins is not None:
        origins = [origin.strip() for origin in env_origins.split(",") if origin.strip()]
        if "*" in origins:
            logging.getLogger(__name__).error(
                "CORS_ORIGINS contains '*', which is not allowed because LogShed sends credentialed "
                "cross-origin requests. The '*' entry is ignored; list each trusted origin instead."
            )
            origins = [origin for origin in origins if origin != "*"]
        return origins

    if os.environ.get("ENVIRONMENT", "").strip().lower() == "development":
        return [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:8080",
            "http://127.0.0.1:8080",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ]
    return []


def get_max_retention_days() -> int:
    """
    The longest log retention allowed, in days: MAX_RETENTION_DAYS when it is set to a whole number
    of at least 1 (it then also sets the retention), otherwise 30.
    """
    _name, value = env_setting("retention_days")
    return value if value is not None else RETENTION_CEILING


# The longest retention the Storage slider allows while MAX_RETENTION_DAYS is unset
RETENTION_CEILING = 30


def get_stored_retention_ceiling() -> int:
    """
    The longest retention that may be saved: while MAX_RETENTION_DAYS is set, a saved retention (only a
    configuration import can save one then) applies once the variable is removed, so the limit is the
    one without it.
    """
    return RETENTION_CEILING if is_max_retention_days_overridden() else get_max_retention_days()


def is_max_retention_days_overridden() -> bool:
    """True when MAX_RETENTION_DAYS is set to a valid value, so it sets the retention and locks the slider."""
    return env_setting("retention_days")[0] is not None


def resolve_backup_before_migration(stored: Optional[str]) -> bool:
    """
    Whether to back up before a schema upgrade: AUTO_BACKUP_ON_MIGRATION when it is set to a valid
    value, otherwise the stored `backup_before_migration` setting (absent means on).
    """
    return resolve_setting({"backup_before_migration": stored or ""}, "backup_before_migration")


VALID_LOG_LEVELS: dict[str, Optional[int]] = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
    "FATAL": logging.CRITICAL,
    "DISABLED": None,
    "OFF": None,
    "NONE": None,
    "FALSE": None,
    "0": None,
}

# The default provider's model; each provider's own default is in the registry (core/ai_providers.py)
DEFAULT_AI_MODEL = AI_PROVIDERS[DEFAULT_AI_PROVIDER].default_model


# The largest values Settings allows. A larger number from a variable, a value saved by an older
# version or an imported file counts as the limit, since older versions took it; far larger ones
# broke things (a timeout too long for a socket failed every AI request, a retention back past
# year 1 overflowed a date in every ingest and cleanup).
AI_TIMEOUT_MAX = 3600.0
SYSLOG_TCP_INACTIVITY_TIMEOUT_MAX = 86400.0
RETENTION_DAYS_MAX = 36500


def _cast_ai_timeout(v: str) -> float:
    val = float(v)
    if math.isfinite(val) and val > 0.0:
        return min(val, AI_TIMEOUT_MAX)
    raise ValueError("ai_timeout must be a number above 0")


def _env_ai_timeout() -> float:
    """AI_TIMEOUT (or LOGSHED_AI_TIMEOUT) when it is a valid timeout, else 45.0: a bad value must not stop start-up
    (warn_env_overrides reports it)."""
    for raw in (os.environ.get("AI_TIMEOUT"), os.environ.get("LOGSHED_AI_TIMEOUT")):
        try:
            return _cast_ai_timeout(raw or "")
        except ValueError:
            continue
    return 45.0


DEFAULT_AI_TIMEOUT: float = _env_ai_timeout()
# What replaced the variables LogShed still accepts but no longer reads (warn_retired_env_vars)
_THINKING_RETIRED = "LogShed 1.5.0 asks every OpenAI-style model for a low reasoning effort and leaves the rest to the provider"
DEFAULT_INTERNAL_LOG_LEVEL = logging.WARNING


def parse_internal_log_level(val: Optional[Union[str, int]]) -> Optional[int]:
    """
    Parses a log level representation into an integer logging level or None if disabled.
    Accepts string level names (DEBUG, INFO, WARNING, WARN, ERROR, CRITICAL, FATAL, DISABLED, OFF, NONE)
    or integer levels.
    Defaults to logging.WARNING if val is None or empty string.
    Falls back to logging.WARNING if val is unrecognized.
    """
    if val is None:
        return DEFAULT_INTERNAL_LOG_LEVEL
    if isinstance(val, int):
        return val
    s = str(val).strip().upper()
    if not s:
        return DEFAULT_INTERNAL_LOG_LEVEL
    if s in VALID_LOG_LEVELS:
        return VALID_LOG_LEVELS[s]
    try:
        return int(s)
    except ValueError:
        pass
    return DEFAULT_INTERNAL_LOG_LEVEL


def get_internal_log_level() -> Optional[int]:
    """
    Returns the configured logging level for LogShed's internal log handler: the effective
    internal_log_level setting (INTERNAL_LOG_LEVEL, else Settings > Application, else WARNING).
    Returns None if internal logging is disabled (e.g. 'DISABLED', 'OFF', 'NONE').
    """
    return parse_internal_log_level(get_cached_setting("internal_log_level", "WARNING"))


def get_internal_log_level_name(level: Optional[int] = ...) -> str:
    """
    Returns the canonical string representation of an internal logging level.
    If level is omitted, reads from current environment configuration.
    """
    if level is ...:
        level = get_internal_log_level()
    if level is None:
        return "DISABLED"
    name = logging.getLevelName(level)
    if isinstance(name, str) and not name.startswith("Level "):
        return name
    return str(level)


def to_canonical_log_level_name(val: Optional[Union[str, int]]) -> str:
    """
    Converts any log level representation (string name, alias, integer, None)
    to its canonical string name: DEBUG, INFO, WARNING, ERROR, CRITICAL, or DISABLED.
    """
    parsed = parse_internal_log_level(val)
    return get_internal_log_level_name(parsed)


def get_all_system_settings(conn: sqlite3.Connection) -> dict[str, str]:
    """
    Select all system_settings from the database and decrypt encrypted values.
    Returns a dictionary of setting keys to decrypted string values.
    """
    from app.core.security import decrypt_value

    cursor = conn.cursor()
    cursor.execute("SELECT key, value, is_encrypted FROM system_settings")
    rows = cursor.fetchall()
    settings: dict[str, str] = {}
    for r in rows:
        if isinstance(r, sqlite3.Row):
            k, v, enc = r["key"], r["value"], bool(r["is_encrypted"])
        else:
            k, v, enc = r[0], r[1], bool(r[2])
        if enc and v:
            try:
                settings[k] = decrypt_value(v)
            except Exception:
                settings[k] = ""
        else:
            settings[k] = v or ""
    return settings


_TRUE_WORDS = frozenset({"1", "true", "yes", "on", "enabled"})
_FALSE_WORDS = frozenset({"0", "false", "no", "off", "disabled"})
_Default = TypeVar("_Default", bool, Optional[bool])


def parse_bool(value: Any, default: _Default) -> Union[bool, _Default]:
    """
    Reads a yes/no setting or environment value: 1/0, true/false, yes/no, on/off or
    enabled/disabled, in any letter case. Anything else, including None and "", gives default.
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    word = str(value).strip().lower()
    if word in _TRUE_WORDS:
        return True
    if word in _FALSE_WORDS:
        return False
    return default


def env_bool(name: str, default: _Default) -> Union[bool, _Default]:
    """parse_bool for the environment variable name."""
    return parse_bool(os.environ.get(name), default)


DOCKER_HOST_OFF_WORDS = frozenset({"none", "off", "disabled"})


def primary_docker_env() -> dict[str, tuple[str, Any]]:
    """
    {field: (variable, value)} for each field of the local Docker host (Primary Docker, id 1) that
    an environment variable sets: url (DOCKER_HOST), enabled (ENABLE_DOCKER, or DOCKER_HOST=none,
    off or disabled, which turns the host off) and exclude_containers (DOCKER_EXCLUDE_CONTAINERS).
    These win over the stored row, which is left as it is; an invalid ENABLE_DOCKER sets nothing.
    """
    locked: dict[str, tuple[str, Any]] = {}
    docker_host = os.environ.get("DOCKER_HOST", "").strip()
    if docker_host:
        locked["url"] = ("DOCKER_HOST", docker_host)
        if docker_host.lower() in DOCKER_HOST_OFF_WORDS:
            locked["enabled"] = ("DOCKER_HOST", False)
    if "enabled" not in locked:
        enable = env_bool("ENABLE_DOCKER", None)
        if enable is not None:
            locked["enabled"] = ("ENABLE_DOCKER", enable)
    exclude = os.environ.get("DOCKER_EXCLUDE_CONTAINERS", "").strip()
    if exclude:
        locked["exclude_containers"] = ("DOCKER_EXCLUDE_CONTAINERS", exclude)
    return locked


def apply_primary_docker_env(row: dict[str, Any]) -> dict[str, Any]:
    """A Docker host row with the environment's values in force: host 1 only, other rows unchanged."""
    if int(row["id"]) != 1:
        return row
    locked = primary_docker_env()
    if not locked:
        return row
    row = dict(row)
    for field, (_name, value) in locked.items():
        row[field] = (1 if value else 0) if field == "enabled" else value
    return row


def list_entries(value: Any) -> frozenset[str]:
    """
    The entries of a comma-separated list (trusted proxies, excluded containers), for comparing two
    lists: spaces, letter case, blank entries, order and repeats make no difference to what they do.
    """
    return frozenset(part.strip().lower() for part in str(value or "").split(",") if part.strip())


# Settings holding such a list
LIST_SETTING_KEYS = frozenset({"trusted_proxies"})


def same_setting_value(key: str, a: Any, b: Any) -> bool:
    """Whether two values of a setting are the same, lists compared by their entries."""
    if key in LIST_SETTING_KEYS:
        return list_entries(a) == list_entries(b)
    return a == b


def warn_primary_docker_env(stored: Optional[dict[str, Any]]) -> None:
    """
    At startup: a warning when ENABLE_DOCKER is invalid (it is ignored), and one for each variable
    that overrides a different value stored on the local Docker host, as warn_env_overrides does
    for settings.
    """
    raw = os.environ.get("ENABLE_DOCKER")
    if raw is not None and raw.strip() and parse_bool(raw, None) is None:
        logger.warning(
            f"ENABLE_DOCKER is set to a value LogShed cannot use ({raw.strip()!r}), so it is ignored and Primary "
            "Docker can be turned on or off in the web interface. Correct or remove it in the container's settings."
        )
    if not stored:
        return
    for field, (name, value) in primary_docker_env().items():
        current: Any = stored.get(field)
        if field == "enabled":
            current = bool(current)
        else:
            current = str(current or "").strip()
        if current == value or (field == "exclude_containers" and list_entries(current) == list_entries(value)):
            continue
        # A new install with DOCKER_HOST=none saves that URL with the switch on: nothing saved is overridden
        if field == "enabled" and name == "DOCKER_HOST" and str(stored.get("url") or "").strip().lower() in DOCKER_HOST_OFF_WORDS:
            continue
        logger.warning(
            f"{name} overrides Primary Docker's saved {field} ({current!r} replaced by {value!r}), and the field "
            f"is locked. Remove {name} from the container's settings to use the saved value again."
        )


def _cast_bool(v: Any) -> bool:
    """resolve_setting caster: an unrecognised word raises, so the next tier (or the default) is used."""
    parsed = parse_bool(v, None)
    if parsed is None:
        raise ValueError(f"not a yes/no value: {v!r}")
    return parsed


def warn_retired_env_vars() -> None:
    """Log one warning for each retired variable that is set, so the administrator can remove it."""
    retired = (
        ("LOGSHED_AI_THINKING_LEVEL", os.environ.get("LOGSHED_AI_THINKING_LEVEL", ""), _THINKING_RETIRED),
        ("LOGSHED_AI_THINKING_BUDGET", os.environ.get("LOGSHED_AI_THINKING_BUDGET", ""), _THINKING_RETIRED),
    )
    for name, value, why in retired:
        if value.strip():
            logger.warning(f"{name} is set but no longer used and is ignored: {why}. Remove it from the container's settings.")


def _cast_positive_int(v: str) -> int:
    val = int(v)
    if val >= 1:
        return val
    raise ValueError("must be a whole number of at least 1")


def _cast_retention_days(v: str) -> int:
    return min(_cast_positive_int(v), RETENTION_DAYS_MAX)


def _cast_syslog_inactivity_timeout(v: str) -> float:
    val = float(v)
    if math.isfinite(val) and val >= 0.0:
        return min(val, SYSLOG_TCP_INACTIVITY_TIMEOUT_MAX)
    raise ValueError("syslog_tcp_inactivity_timeout must be a number of at least 0")


# {setting key: the largest value its caster returns}, for the start-up warning about a capped variable
SETTING_LIMITS: dict[str, float] = {
    "retention_days": RETENTION_DAYS_MAX,
    "ai_timeout": AI_TIMEOUT_MAX,
    "syslog_tcp_inactivity_timeout": SYSLOG_TCP_INACTIVITY_TIMEOUT_MAX,
}


def _cast_app_url(v: str) -> str:
    return v.strip().rstrip("/")


# The numbers 1.5.x also took for the standard levels; any other number raises (99999 would silence the log)
_NUMERIC_LOG_LEVELS = (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL)


def _cast_log_level(v: str) -> str:
    """The canonical level name (DEBUG to CRITICAL, or DISABLED); an unrecognised word or number raises."""
    word = str(v).strip().upper()
    if word in VALID_LOG_LEVELS:
        return get_internal_log_level_name(VALID_LOG_LEVELS[word])
    level = int(word)
    if level in _NUMERIC_LOG_LEVELS:
        return get_internal_log_level_name(level)
    raise ValueError(f"not a log level: {v!r}")


@dataclass(frozen=True)
class SettingSpec:
    """A setting the web UI stores that an environment variable can also set (and then locks)."""

    key: str  # the system_settings key, and the field name in the settings API
    env_var: str
    default: Any
    caster: Callable[[str], Any] = str  # raises ValueError for a value it refuses
    aliases: tuple[str, ...] = ()  # older names still read, undocumented
    sensitive: bool = False  # a secret: never resolved into the settings cache, never logged


# Every scalar setting both the web UI and the environment can set. One rule applies to all of
# them: a valid environment value wins and locks the field in the UI, otherwise the stored value,
# otherwise the default. The stored value stays in SQLite underneath and applies again once the
# variable is removed. An invalid environment value is reported at startup and ignored.
SETTING_SPECS: tuple[SettingSpec, ...] = (
    # INTERNAL_LOG_LEVEL, AI_TIMEOUT and ENABLE_MCP were LOGSHED_-prefixed before 2.0.0 (LOGSHED_SECRET_KEY keeps
    # its prefix: a bare SECRET_KEY from another app's env file would replace the master key)
    SettingSpec(
        "internal_log_level", "INTERNAL_LOG_LEVEL", "WARNING", _cast_log_level,
        aliases=("LOGSHED_INTERNAL_LOG_LEVEL",),
    ),
    SettingSpec("ai_timeout", "AI_TIMEOUT", 45.0, _cast_ai_timeout, aliases=("LOGSHED_AI_TIMEOUT",)),
    # app_url (lowercase) was read alongside APP_URL in early versions
    SettingSpec("app_url", "APP_URL", "", _cast_app_url, aliases=("app_url",)),
    SettingSpec("allow_private_notification_targets", "ALLOW_PRIVATE_NOTIFICATION_TARGETS", True, _cast_bool),
    SettingSpec("trusted_proxies", "TRUSTED_PROXIES", ""),
    # TRUST_DOCKER_NETWORKS and TRUST_DOCKER_GATEWAY were early names for TRUST_DOCKER_PROXIES
    SettingSpec(
        "trust_docker_proxies", "TRUST_DOCKER_PROXIES", False, _cast_bool,
        aliases=("TRUST_DOCKER_NETWORKS", "TRUST_DOCKER_GATEWAY"),
    ),
    SettingSpec("cookie_secure", "COOKIE_SECURE", False, _cast_bool),
    SettingSpec("syslog_max_tcp_connections", "SYSLOG_MAX_TCP_CONNECTIONS", 250, _cast_positive_int),
    SettingSpec("syslog_max_tcp_connections_per_ip", "SYSLOG_MAX_TCP_CONNECTIONS_PER_IP", 20, _cast_positive_int),
    SettingSpec("syslog_tcp_inactivity_timeout", "SYSLOG_TCP_INACTIVITY_TIMEOUT", 0.0, _cast_syslog_inactivity_timeout),
    SettingSpec("enable_mcp", "ENABLE_MCP", False, _cast_bool, aliases=("LOGSHED_ENABLE_MCP",)),
    SettingSpec("backup_before_migration", "AUTO_BACKUP_ON_MIGRATION", True, _cast_bool),
    # The environment's value is also the slider's ceiling (get_max_retention_days)
    SettingSpec("retention_days", "MAX_RETENTION_DAYS", 14, _cast_retention_days),
    SettingSpec("oidc_issuer_url", "OIDC_ISSUER_URL", ""),
    SettingSpec("oidc_client_id", "OIDC_CLIENT_ID", ""),
    SettingSpec("oidc_client_secret", "OIDC_CLIENT_SECRET", "", sensitive=True),
    SettingSpec("oidc_scopes", "OIDC_SCOPES", ""),
    SettingSpec("oidc_provider_name", "OIDC_PROVIDER_NAME", ""),
    SettingSpec("oidc_allowed_groups", "OIDC_ALLOWED_GROUPS", ""),
    SettingSpec("oidc_groups_claim", "OIDC_GROUPS_CLAIM", ""),
    # None while neither is set: core/oidc.py reads the switches
    SettingSpec("oidc_disable_password_login", "OIDC_DISABLE_PASSWORD_LOGIN", None, _cast_bool),
    SettingSpec("oidc_auto_redirect", "OIDC_AUTO_REDIRECT", None, _cast_bool),
)
SETTINGS_BY_KEY: dict[str, SettingSpec] = {spec.key: spec for spec in SETTING_SPECS}


def _env_candidates(spec: SettingSpec) -> list[tuple[str, str]]:
    """The (name, value) of each variable set for spec, the documented name first."""
    found = []
    for name in (spec.env_var, *spec.aliases):
        raw = os.environ.get(name)
        if raw is not None and raw.strip():
            found.append((name, raw.strip()))
    return found


def env_setting(key: str) -> tuple[Optional[str], Any]:
    """The variable that sets this setting and its value, or (None, None) when none is set to a valid value."""
    spec = SETTINGS_BY_KEY[key]
    for name, raw in _env_candidates(spec):
        try:
            return name, spec.caster(raw)
        except (ValueError, TypeError):
            continue
    return None, None


def env_override_value(key: str) -> Any:
    """The environment's value for a setting, or None when no variable sets it."""
    return env_setting(key)[1]


def resolve_setting(db_settings: dict[str, str], key: str) -> Any:
    """A setting's effective value: a valid environment value, else the stored value, else the default."""
    spec = SETTINGS_BY_KEY[key]
    name, value = env_setting(key)
    if name is not None:
        return value
    stored = db_settings.get(key)
    if stored is not None and stored != "":
        try:
            return spec.caster(stored)
        except (ValueError, TypeError):
            pass
    return spec.default


def env_overrides() -> dict[str, str]:
    """{setting key: the variable that sets it} for each setting the environment locks."""
    return {spec.key: name for spec in SETTING_SPECS if (name := env_setting(spec.key)[0]) is not None}


def warn_env_overrides(db_settings: dict[str, str]) -> None:
    """
    At startup: one warning for each variable whose value is invalid (it is ignored), naming the
    variable that sets the setting instead if there is one; one for each older name set to a different
    value than the variable in effect (it is ignored); and one for each variable that overrides a
    different value saved in the web UI, so that an upgrade from a version where saved values won shows
    which variables now take precedence. Secrets are never printed.
    """
    for spec in SETTING_SPECS:
        candidates = _env_candidates(spec)
        name, value = env_setting(spec.key)
        in_effect = False
        for other_name, raw in candidates:
            if other_name == name:
                in_effect = True
                continue
            shown = "" if spec.sensitive else f" ({raw!r})"
            if in_effect:
                try:
                    if same_setting_value(spec.key, spec.caster(raw), value):
                        continue
                except (ValueError, TypeError):
                    pass
                logger.warning(
                    f"{other_name} is also set{shown}, but {name} is set and wins, so {other_name} is ignored. "
                    f"Remove {other_name} from the container's settings."
                )
                continue
            where = f"the setting is locked by {name}" if name else "the setting can be changed in the web interface"
            logger.warning(
                f"{other_name} is set to a value LogShed cannot use{shown}, so it is ignored and {where}. "
                "Correct or remove it in the container's settings."
            )
        if name is None:
            continue
        limit = SETTING_LIMITS.get(spec.key)
        if limit is not None and value == limit:
            raw = dict(candidates)[name]
            if float(raw) > limit:
                logger.warning(
                    f"{name} is set to {raw!r}, above the largest value LogShed allows, so {limit:g} is used. "
                    f"Set {name} to {limit:g} or less in the container's settings."
                )
        stored = db_settings.get(spec.key)
        if stored is None or stored == "":
            continue
        try:
            stored_value = spec.caster(stored)
        except (ValueError, TypeError):
            continue
        if same_setting_value(spec.key, stored_value, value):
            continue
        if spec.sensitive:
            detail = "a different value saved in the web interface"
        else:
            detail = f"the value saved in the web interface ({stored_value!r} replaced by {value!r})"
        logger.warning(
            f"{name} overrides {detail}, and the field is locked. Remove {name} from the container's "
            "settings to use the saved value again."
        )


OIDC_TEXT_KEYS = (
    "oidc_issuer_url",
    "oidc_client_id",
    "oidc_scopes",
    "oidc_provider_name",
    "oidc_allowed_groups",
    "oidc_groups_claim",
)
OIDC_SWITCH_KEYS = ("oidc_disable_password_login", "oidc_auto_redirect")
# oidc_enabled is a web UI switch only: no variable sets it
OIDC_SETTING_KEYS = ("oidc_enabled", *OIDC_TEXT_KEYS, *OIDC_SWITCH_KEYS)
OIDC_SECRET_STAMP_KEY = "oidc_client_secret_stamp"


def resolve_all_system_settings(db_settings: dict[str, str]) -> dict[str, Any]:
    """
    The effective runtime settings: every registered setting except the secret and retention (which
    the prune worker reads itself), plus the stored-only OIDC values core/oidc.py needs.
    """
    resolved: dict[str, Any] = {
        spec.key: resolve_setting(db_settings, spec.key)
        for spec in SETTING_SPECS
        if not spec.sensitive and spec.key not in ("retention_days", "backup_before_migration")
    }
    resolved["oidc_enabled"] = parse_bool(db_settings.get("oidc_enabled"), None)
    resolved[OIDC_SECRET_STAMP_KEY] = db_settings.get(OIDC_SECRET_STAMP_KEY, "")
    resolved["oidc_verified_fingerprint"] = db_settings.get("oidc_verified_fingerprint", "")
    return resolved


# The stored settings resolve_all_system_settings reads. None of them is a secret, so the
# cache reads only unencrypted rows and never decrypts anything. Of the stored OIDC client
# secret it keeps only a hash of the encrypted text (oidc_client_secret_stamp), which changes
# when the secret is saved again: enough to tell that the provider settings changed.
RUNTIME_SETTING_KEYS = (
    "internal_log_level",
    "ai_timeout",
    "app_url",
    "allow_private_notification_targets",
    "trusted_proxies",
    "trust_docker_proxies",
    "cookie_secure",
    "syslog_max_tcp_connections",
    "syslog_max_tcp_connections_per_ip",
    "syslog_tcp_inactivity_timeout",
    "enable_mcp",
    *OIDC_SETTING_KEYS,
    "oidc_verified_fingerprint",
)

# The settings cache. Readers on the event loop never open the database: when the values are
# older than SETTINGS_CACHE_TTL they get them at once and one refresh starts in a worker
# thread, also just after an invalidation. Readers in threads (and the CLI, which has no loop)
# refresh directly. A read that fails keeps the last values read. Startup loads the cache in a
# thread before anything reads it. Each invalidation starts a new generation, and a refresh
# stores its result only if no invalidation happened while it read, so a refresh that read
# before a save cannot put the old values back after it.
_cached_db_settings: Optional[dict[str, str]] = None
_cached_resolved_settings: Optional[dict[str, Any]] = None
_cache_timestamp: float = 0.0
_cache_generation = 0
_cache_lock = threading.Lock()
_refresh_running = False
_background_refresh: Optional["asyncio.Future[None]"] = None  # the last one started, for tests
_read_failure_logged = False
SETTINGS_CACHE_TTL = 10.0


def invalidate_settings_cache() -> None:
    """
    Mark the cached settings stale. A reader in a thread reloads at once; a reader on the event loop
    gets the previous values while a refresh runs in a worker thread (after a save on the loop,
    await refresh_settings_cache() instead, so the saving request reads the new values).
    """
    global _cache_timestamp, _cache_generation
    with _cache_lock:
        _cache_timestamp = 0.0
        _cache_generation += 1


def reset_settings_cache() -> None:
    """Forget the cached settings entirely (tests, and the CLI when it switches to another database)."""
    global _cached_db_settings, _cached_resolved_settings, _cache_timestamp, _cache_generation, _read_failure_logged
    with _cache_lock:
        _cached_db_settings = None
        _cached_resolved_settings = None
        _cache_timestamp = 0.0
        _cache_generation += 1
        _read_failure_logged = False


def _read_runtime_settings() -> dict[str, str]:
    """The stored values of RUNTIME_SETTING_KEYS; raises when the database cannot be read."""
    db_p = get_db_path()
    if not db_p.exists():
        return {}
    query = (
        f"SELECT key, value FROM system_settings WHERE is_encrypted = 0 "
        f"AND key IN ({', '.join('?' * len(RUNTIME_SETTING_KEYS))})"
    )

    def _read(conn: sqlite3.Connection) -> dict[str, str]:
        try:
            values = {key: value or "" for key, value in conn.execute(query, RUNTIME_SETTING_KEYS)}
            row = conn.execute(
                "SELECT value FROM system_settings WHERE key = 'oidc_client_secret' AND is_encrypted = 1"
            ).fetchone()
            values[OIDC_SECRET_STAMP_KEY] = hashlib.sha256(row[0].encode("utf-8")).hexdigest() if row and row[0] else ""
            return values
        finally:
            conn.close()

    try:
        return _read(sqlite3.connect(f"file:{db_p}?mode=ro", uri=True, timeout=5.0))
    except sqlite3.Error:
        return _read(sqlite3.connect(db_p, timeout=5.0))


def _refresh_settings_cache_sync() -> dict[str, Any]:
    """Read the settings and store them, unless an invalidation came first; return what applies now."""
    global _cached_db_settings, _cached_resolved_settings, _cache_timestamp, _read_failure_logged
    with _cache_lock:
        generation = _cache_generation
    try:
        db_settings: Optional[dict[str, str]] = _read_runtime_settings()
    except Exception as e:
        db_settings = None
        if not _read_failure_logged:
            _read_failure_logged = True
            logger.warning(f"Could not read the settings from the database, keeping the last values read: {e}")
    now = time.monotonic()
    with _cache_lock:
        if db_settings is not None:
            _read_failure_logged = False
        if generation != _cache_generation:
            # Invalidated while this read ran: what it read may predate a save
            if _cached_resolved_settings is not None:
                return _cached_resolved_settings
            # Nothing stored since: answer this caller without storing what it read
            return resolve_all_system_settings(db_settings if db_settings is not None else _cached_db_settings or {})
        if db_settings is not None:
            _cached_db_settings = db_settings
        _cached_resolved_settings = resolve_all_system_settings(_cached_db_settings or {})
        _cache_timestamp = now
        return _cached_resolved_settings


async def refresh_settings_cache() -> None:
    """Invalidate the settings cache and reload it in a worker thread (after a save on the event loop)."""
    invalidate_settings_cache()
    await asyncio.to_thread(_refresh_settings_cache_sync)


def _background_refresh_job() -> None:
    global _refresh_running
    try:
        _refresh_settings_cache_sync()
    except Exception:
        logger.exception("Settings cache refresh failed")
    finally:
        with _cache_lock:
            _refresh_running = False


def _start_background_refresh(loop: asyncio.AbstractEventLoop) -> None:
    """Start one refresh in a worker thread, unless one is already running."""
    global _refresh_running, _background_refresh
    with _cache_lock:
        if _refresh_running:
            return
        _refresh_running = True
    try:
        _background_refresh = loop.run_in_executor(None, _background_refresh_job)
    except Exception:
        # For example the executor shutting down: let a later reader try again
        with _cache_lock:
            _refresh_running = False


def get_cached_system_settings() -> dict[str, Any]:
    """
    Returns the cached dictionary of effective system settings.
    Values older than SETTINGS_CACHE_TTL (10 s) are refreshed: in a worker thread when the caller
    is on the event loop (it gets the cached values meanwhile), otherwise before returning.
    """
    now = time.monotonic()
    with _cache_lock:
        cached = _cached_resolved_settings
        fresh = cached is not None and (now - _cache_timestamp) < SETTINGS_CACHE_TTL
    if fresh:
        return dict(cached)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if cached is not None and loop is not None:
        _start_background_refresh(loop)
        return dict(cached)
    # Nothing cached yet (before startup has loaded it), or not on the event loop
    return dict(_refresh_settings_cache_sync())


def get_cached_setting(key: str, default: Any = None) -> Any:
    """Convenience helper to retrieve a single effective system setting."""
    return get_cached_system_settings().get(key, default)



