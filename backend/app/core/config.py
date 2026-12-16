"""
Application configuration for LogShed.
Manages environment variables, filesystem paths, and defaults.
"""

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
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
    """Returns the secret key override from environment if provided."""
    return os.environ.get("LOGSHED_SECRET_KEY")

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
    Resolves using three-tier hierarchy: system_settings -> SYSLOG_MAX_TCP_CONNECTIONS -> 250.
    """
    return int(get_cached_setting("syslog_max_tcp_connections", 250))

def get_syslog_max_tcp_connections_per_ip() -> int:
    """
    Returns the maximum concurrent Syslog TCP connections allowed from one source IP.
    Reads SYSLOG_MAX_TCP_CONNECTIONS_PER_IP (default: 20); values that are not
    integers >= 1 fall back to 20.
    """
    raw = os.environ.get("SYSLOG_MAX_TCP_CONNECTIONS_PER_IP", "20")
    try:
        val = int(raw.strip())
        if val >= 1:
            return val
    except (ValueError, TypeError):
        pass
    return 20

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
    Resolves using three-tier hierarchy: system_settings -> SYSLOG_TCP_INACTIVITY_TIMEOUT -> 0.0.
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
    Returns the maximum allowed log retention period in days.
    Defaults to 30 days. Configurable via the MAX_RETENTION_DAYS environment variable.
    Enforced to have a minimum value of at least 1 day.
    """
    raw = os.environ.get("MAX_RETENTION_DAYS")
    if raw is not None:
        try:
            val = int(raw.strip())
            return max(1, val)
        except ValueError:
            pass
    return 30


def get_auto_backup_on_migration() -> bool:
    """AUTO_BACKUP_ON_MIGRATION: back up the database before a schema upgrade. On unless set to false."""
    return parse_bool(os.environ.get("AUTO_BACKUP_ON_MIGRATION"), True)


def is_auto_backup_on_migration_overridden() -> bool:
    """True when AUTO_BACKUP_ON_MIGRATION is set, so it wins over the setting stored from the web UI."""
    return bool((os.environ.get("AUTO_BACKUP_ON_MIGRATION") or "").strip())


def resolve_backup_before_migration(stored: Optional[str]) -> bool:
    """
    Whether to back up before a schema upgrade: AUTO_BACKUP_ON_MIGRATION when it is set, otherwise
    the stored `backup_before_migration` setting (absent means on).
    """
    if is_auto_backup_on_migration_overridden():
        return get_auto_backup_on_migration()
    return parse_bool(stored, True)


def is_max_retention_days_overridden() -> bool:
    """
    Returns True if MAX_RETENTION_DAYS is explicitly defined as a valid integer in the environment.
    """
    raw = os.environ.get("MAX_RETENTION_DAYS")
    if raw is not None and raw.strip():
        try:
            int(raw.strip())
            return True
        except ValueError:
            return False
    return False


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
DEFAULT_AI_TIMEOUT: float = float(os.environ.get("LOGSHED_AI_TIMEOUT", "45.0"))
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
    Returns the configured logging level for LogShed's internal log handler.
    Reads the LOGSHED_INTERNAL_LOG_LEVEL environment variable (default: WARNING).
    Returns None if internal logging is disabled (e.g. 'DISABLED', 'OFF', 'NONE').
    """
    raw = os.environ.get("LOGSHED_INTERNAL_LOG_LEVEL")
    return parse_internal_log_level(raw)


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


def env_docker_disabled() -> bool:
    """True when ENABLE_DOCKER turns the local Docker host off, whatever the stored setting says (as in 1.2.x)."""
    return not env_bool("ENABLE_DOCKER", True)


def _cast_bool(v: Any) -> bool:
    """resolve_setting caster: an unrecognised word raises, so the next tier (or the default) is used."""
    parsed = parse_bool(v, None)
    if parsed is None:
        raise ValueError(f"not a yes/no value: {v!r}")
    return parsed


def resolve_setting(
    db_settings: dict[str, str],
    key: str,
    env_var: Optional[str] = None,
    default: Any = None,
    caster: Callable[[str], Any] = str,
    env_aliases: Optional[list[str]] = None,
) -> Any:
    """
    Resolves configuration using the three-tier hierarchy:
    Tier 1: SQLite system_settings table (Web UI configuration)
    Tier 2: Primary environment variable or legacy aliases
    Tier 3: Built-in default constant
    """
    # Tier 1: Check database configuration
    if key in db_settings and db_settings[key] is not None and db_settings[key] != "":
        try:
            return caster(db_settings[key])
        except (ValueError, TypeError):
            pass

    # Tier 2: Check primary environment variable
    if env_var:
        env_val = os.environ.get(env_var)
        if env_val is not None and env_val.strip() != "":
            try:
                return caster(env_val.strip())
            except (ValueError, TypeError):
                pass

    # Tier 2b: Silent legacy aliases (undocumented, backward compatibility)
    if env_aliases:
        for alias in env_aliases:
            alias_val = os.environ.get(alias)
            if alias_val is not None and alias_val.strip() != "":
                try:
                    return caster(alias_val.strip())
                except (ValueError, TypeError):
                    pass

    # Tier 3: Hardcoded default
    return default


def _cast_ai_timeout(v: str) -> float:
    val = float(v)
    if val > 0.0:
        return val
    raise ValueError("ai_timeout must be > 0.0")


def warn_retired_env_vars() -> None:
    """Log one warning for each retired variable that is set, so the administrator can remove it."""
    retired = (
        ("LOGSHED_AI_THINKING_LEVEL", os.environ.get("LOGSHED_AI_THINKING_LEVEL", ""), _THINKING_RETIRED),
        ("LOGSHED_AI_THINKING_BUDGET", os.environ.get("LOGSHED_AI_THINKING_BUDGET", ""), _THINKING_RETIRED),
    )
    for name, value, why in retired:
        if value.strip():
            logger.warning(f"{name} is set but no longer used and is ignored: {why}. Remove it from the container's settings.")


def _cast_syslog_max_connections(v: str) -> int:
    val = int(v)
    if val >= 1:
        return val
    raise ValueError("syslog_max_tcp_connections must be >= 1")


def _cast_syslog_inactivity_timeout(v: str) -> float:
    val = float(v)
    if val >= 0.0:
        return val
    raise ValueError("syslog_tcp_inactivity_timeout must be >= 0.0")


# The OIDC provider settings Settings > Security stores (the client secret is stored encrypted
# apart from these), with the environment variable each falls back to.
OIDC_SETTING_ENV = {
    "oidc_issuer_url": "OIDC_ISSUER_URL",
    "oidc_client_id": "OIDC_CLIENT_ID",
    "oidc_scopes": "OIDC_SCOPES",
    "oidc_provider_name": "OIDC_PROVIDER_NAME",
    "oidc_allowed_groups": "OIDC_ALLOWED_GROUPS",
    "oidc_groups_claim": "OIDC_GROUPS_CLAIM",
}
OIDC_SWITCH_ENV = {
    "oidc_disable_password_login": "OIDC_DISABLE_PASSWORD_LOGIN",
    "oidc_auto_redirect": "OIDC_AUTO_REDIRECT",
}
OIDC_SETTING_KEYS = ("oidc_enabled", *OIDC_SETTING_ENV, *OIDC_SWITCH_ENV)
OIDC_SECRET_STAMP_KEY = "oidc_client_secret_stamp"


def _resolve_oidc_settings(db_settings: dict[str, str]) -> dict[str, Any]:
    """
    The OIDC text settings by the usual order (stored, then the environment). oidc_enabled and the
    two switches are kept as stored (None when unset): core/oidc.py combines them with the
    environment by rules of its own, so that the environment can always turn password sign-in back
    on and existing env-only setups keep working without setting oidc_enabled.
    """
    resolved: dict[str, Any] = {
        key: resolve_setting(db_settings, key=key, env_var=env_var, default="")
        for key, env_var in OIDC_SETTING_ENV.items()
    }
    resolved["oidc_enabled"] = parse_bool(db_settings.get("oidc_enabled"), None)
    for key in OIDC_SWITCH_ENV:
        resolved[key] = parse_bool(db_settings.get(key), None)
    resolved[OIDC_SECRET_STAMP_KEY] = db_settings.get(OIDC_SECRET_STAMP_KEY, "")
    resolved["oidc_verified_fingerprint"] = db_settings.get("oidc_verified_fingerprint", "")
    return resolved


def resolve_all_system_settings(db_settings: dict[str, str]) -> dict[str, Any]:
    """
    Resolve the runtime advanced system settings using the three-tier hierarchy.
    """
    return {
        **_resolve_oidc_settings(db_settings),
        "ai_timeout": resolve_setting(
            db_settings,
            key="ai_timeout",
            env_var="LOGSHED_AI_TIMEOUT",
            default=45.0,
            caster=_cast_ai_timeout,
        ),
        # Legacy Alias: app_url (lowercase) was supported alongside APP_URL.
        # Retained silently for backward compatibility with existing configurations.
        "app_url": resolve_setting(
            db_settings,
            key="app_url",
            env_var="APP_URL",
            env_aliases=["app_url"],
            default="",
            caster=lambda v: v.strip().rstrip("/"),
        ),
        "allow_private_notification_targets": resolve_setting(
            db_settings,
            key="allow_private_notification_targets",
            env_var="ALLOW_PRIVATE_NOTIFICATION_TARGETS",
            default=True,
            caster=_cast_bool,
        ),
        "trusted_proxies": resolve_setting(
            db_settings,
            key="trusted_proxies",
            env_var="TRUSTED_PROXIES",
            default="",
            caster=str,
        ),
        # Legacy Aliases: TRUST_DOCKER_NETWORKS and TRUST_DOCKER_GATEWAY were used in
        # early versions as alternates to TRUST_DOCKER_PROXIES. Retained silently for
        # backward compatibility with existing docker-compose configurations.
        "trust_docker_proxies": resolve_setting(
            db_settings,
            key="trust_docker_proxies",
            env_var="TRUST_DOCKER_PROXIES",
            env_aliases=["TRUST_DOCKER_NETWORKS", "TRUST_DOCKER_GATEWAY"],
            default=False,
            caster=_cast_bool,
        ),
        "cookie_secure": resolve_setting(
            db_settings,
            key="cookie_secure",
            env_var="COOKIE_SECURE",
            default=False,
            caster=_cast_bool,
        ),
        "syslog_max_tcp_connections": resolve_setting(
            db_settings,
            key="syslog_max_tcp_connections",
            env_var="SYSLOG_MAX_TCP_CONNECTIONS",
            default=250,
            caster=_cast_syslog_max_connections,
        ),
        "syslog_tcp_inactivity_timeout": resolve_setting(
            db_settings,
            key="syslog_tcp_inactivity_timeout",
            env_var="SYSLOG_TCP_INACTIVITY_TIMEOUT",
            default=0.0,
            caster=_cast_syslog_inactivity_timeout,
        ),
        "enable_mcp": resolve_setting(
            db_settings,
            key="enable_mcp",
            env_var="LOGSHED_ENABLE_MCP",
            default=False,
            caster=_cast_bool,
        ),
    }


# The stored settings resolve_all_system_settings reads. None of them is a secret, so the
# cache reads only unencrypted rows and never decrypts anything. Of the stored OIDC client
# secret it keeps only a hash of the encrypted text (oidc_client_secret_stamp), which changes
# when the secret is saved again: enough to tell that the provider settings changed.
RUNTIME_SETTING_KEYS = (
    "ai_timeout",
    "app_url",
    "allow_private_notification_targets",
    "trusted_proxies",
    "trust_docker_proxies",
    "cookie_secure",
    "syslog_max_tcp_connections",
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



