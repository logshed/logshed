"""
The one place that writes system_settings (the migrations aside).

put_setting, put_settings and delete_settings are the writes every module uses, inside the
caller's transaction (the caller commits). save_settings is the settings save of the Settings
page and of a configuration import: it checks the request, writes it, reloads the settings cache
once the write is committed and applies the saved values to the running workers.

Values save_settings writes that the settings cache holds (RUNTIME_SETTING_KEYS in
core/config.py) are written only by it, because the cache is reloaded after its commit; a write
that skipped the reload would be read back stale for up to SETTINGS_CACHE_TTL.
"""

import datetime
import logging
import sqlite3
from dataclasses import dataclass, field
from typing import Iterable, Optional

from fastapi import HTTPException, status

from app.api.deps import run_db_query
from app.core.ai_providers import (
    DEFAULT_AI_PROVIDER,
    get_ai_provider,
    normalize_provider_id,
    provider_has_fixed_base_url,
)
from app.core.config import (
    DEFAULT_AI_MODEL,
    OIDC_SETTING_KEYS,
    LIST_SETTING_KEYS,
    SETTINGS_BY_KEY,
    env_override_value,
    env_setting,
    get_cached_setting,
    get_stored_retention_ceiling,
    list_entries,
    refresh_settings_cache,
)
from app.core.net_guard import AI_PROVIDERS as AI_BASE_URL_POLICY, url_resolves_to_blocked_address
from app.core.security import encrypt_value, keeps_stored_secret
from app.core.utils import parse_iso_to_utc_datetime
from app.models import AI_BASE_URL_BLOCKED_MESSAGE, SettingsUpdateRequest

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def put_settings(
    conn: sqlite3.Connection, values: Iterable[tuple[str, str, bool]], now: Optional[str] = None
) -> None:
    """Store each (key, value, encrypted) row, replacing a stored value. The caller commits."""
    stamp = now or _now_iso()
    conn.executemany(
        """
        INSERT INTO system_settings (key, value, updated_at, is_encrypted)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value = excluded.value,
            updated_at = excluded.updated_at,
            is_encrypted = excluded.is_encrypted
        """,
        [(key, value, stamp, 1 if encrypted else 0) for key, value, encrypted in values],
    )


def put_setting(
    conn: sqlite3.Connection, key: str, value: str, encrypted: bool = False, now: Optional[str] = None
) -> None:
    """Store one setting (see put_settings). The caller commits."""
    put_settings(conn, [(key, value, encrypted)], now)


def delete_settings(conn: sqlite3.Connection, keys: Iterable[str]) -> None:
    """Delete the named settings. The caller commits."""
    conn.executemany("DELETE FROM system_settings WHERE key = ?", [(key,) for key in keys])


def clear_setting_if(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Store "" for a setting whose stored value is `value` (a reference to something deleted). The caller commits."""
    conn.execute(
        "UPDATE system_settings SET value = '', updated_at = ? WHERE key = ? AND value = ?",
        (_now_iso(), key, value),
    )


async def record_oidc_sign_in(fingerprint: str) -> None:
    """Remember that an OIDC sign-in worked with the provider settings whose fingerprint this is."""

    def _write(conn: sqlite3.Connection) -> None:
        put_setting(conn, "oidc_verified_fingerprint", fingerprint)
        conn.commit()

    await run_db_query(_write)
    await refresh_settings_cache()
    logger.info("OIDC sign-in worked with the current provider settings.")


@dataclass
class SettingsSaveResult:
    """
    What a save did that its caller reports: providers whose stored AI key was dropped because their
    base URL changed, and whether the stored OIDC client secret was, because the issuer changed.
    """

    cleared_providers: list[str] = field(default_factory=list)
    oidc_secret_cleared: bool = False


def _normalize_base_url(value: Optional[str]) -> str:
    """Comparable form of an AI base URL or OIDC issuer (surrounding space and trailing slashes ignored)."""
    return (value or "").strip().rstrip("/")


def is_new_oidc_issuer(stored_issuer: Optional[str], issuer: Optional[str]) -> bool:
    """
    Whether an issuer being saved is neither the stored one nor the one OIDC_ISSUER_URL sets: a
    client secret kept with it would go to an address it was not entered for. A blank issuer is not
    new, since nothing is sent to it, and any issuer saved after a blank one is.
    """
    new = _normalize_base_url(issuer)
    known = (_normalize_base_url(stored_issuer), _normalize_base_url(env_override_value("oidc_issuer_url")))
    return bool(new) and new not in known


def _model_to_store(provider: str, model: str) -> str:
    """
    The value stored for a provider's model. The settings page sends every provider's model on
    Save, including defaults nobody chose, so the default is stored as "" (follow LogShed's
    default) and a later change of the default reaches that provider.
    """
    entry = get_ai_provider(provider)
    default_model = entry.default_model if entry else DEFAULT_AI_MODEL
    return "" if model.strip() == default_model else model


def _same_as_env(key: str, sent: object, env_value: object) -> bool:
    """Whether a value sent for a setting is the environment's value, in the setting's own terms."""
    if isinstance(sent, bool) or env_value is None:
        return sent == env_value
    if key in LIST_SETTING_KEYS:
        return list_entries(sent) == list_entries(env_value)
    try:
        return SETTINGS_BY_KEY[key].caster(str(sent).strip()) == env_value
    except (ValueError, TypeError):
        return False


def _drop_env_locked(req: SettingsUpdateRequest) -> SettingsUpdateRequest:
    """
    The request without the settings an environment variable sets that it sends with the variable's
    own value (a client that reads the settings and sends them all back keeps working). Raises
    HTTPException (409) naming the variables when it would change one.
    """
    same: list[str] = []
    conflicts: list[str] = []
    for key in SETTINGS_BY_KEY:
        sent = getattr(req, key, None)
        if sent is None or (key == "oidc_client_secret" and keeps_stored_secret(sent)):
            continue
        name, env_value = env_setting(key)
        if name is None:
            continue
        if _same_as_env(key, sent, env_value):
            same.append(key)
        else:
            conflicts.append(f"{key} ({name})")
    if conflicts:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Set by an environment variable on this server, so it cannot be changed here: "
                f"{', '.join(conflicts)}. Remove the variable from the container's settings to change it in LogShed."
            ),
        )
    return req.model_copy(update={key: None for key in same}) if same else req


async def save_settings(req: SettingsUpdateRequest, enforce_env_locks: bool = True) -> SettingsSaveResult:
    """
    Save the fields a settings request carries (fields left out keep their stored values), then
    reload the settings cache and apply the saved values to the running workers.
    Sensitive keys are encrypted at rest with AES-256-GCM. A key sent back as MASKED_SECRET keeps the
    stored key; an empty key clears it. Raises HTTPException (422) for a value it refuses, and (409)
    for a change to a setting an environment variable sets. A configuration import passes
    enforce_env_locks=False: it stores such values, which apply once the variable is removed.
    """
    from app.services.daily_digest import is_daily_digest_enabled

    if enforce_env_locks:
        req = _drop_env_locked(req)

    if req.retention_days is not None:
        max_days = get_stored_retention_ceiling()
        if req.retention_days < 1 or req.retention_days > max_days:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Retention days must be between 1 and {max_days}",
            )

    # The model refuses blocked IP literals; a host name is checked by the addresses it resolves to now
    base_urls = {req.ai_base_url, *(cfg.ai_base_url for cfg in (req.ai_providers_config or {}).values())}
    for base_url in base_urls:
        if await url_resolves_to_blocked_address(base_url, AI_BASE_URL_POLICY):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=AI_BASE_URL_BLOCKED_MESSAGE)

    if req.oidc_issuer_url and await url_resolves_to_blocked_address(req.oidc_issuer_url, AI_BASE_URL_POLICY):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The issuer URL points at a cloud metadata or link-local address, which LogShed does not connect to.",
        )
    oidc_sent = [key for key in OIDC_SETTING_KEYS if getattr(req, key) is not None]
    if not keeps_stored_secret(req.oidc_client_secret):
        oidc_sent.append("oidc_client_secret")

    cleared_providers: list[str] = []
    oidc_secret_cleared = False

    def _save_settings(conn):
        nonlocal oidc_secret_cleared

        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        cursor = conn.cursor()

        updates: list[tuple[str, str, int]] = []

        cursor.execute("SELECT value FROM system_settings WHERE key = 'ai_provider'")
        current_db_provider_row = cursor.fetchone()
        current_db_provider = current_db_provider_row[0] if current_db_provider_row else DEFAULT_AI_PROVIDER
        target_provider = normalize_provider_id(req.ai_provider or current_db_provider)

        if req.ai_enabled is not None:
            updates.append(("ai_enabled", "1" if req.ai_enabled else "0", 0))

        if req.ai_provider is not None:
            updates.append(("ai_provider", target_provider, 0))

        if req.ai_model is not None:
            updates.append(("ai_model", _model_to_store(target_provider, req.ai_model), 0))
            updates.append((f"ai_model_{target_provider}", _model_to_store(target_provider, req.ai_model), 0))

        # A provider with its own address keeps no base URL, so a stored key never follows one elsewhere.
        if req.ai_base_url is not None and not provider_has_fixed_base_url(target_provider):
            updates.append(("ai_base_url", req.ai_base_url, 0))
            updates.append((f"ai_base_url_{target_provider}", req.ai_base_url, 0))

        if req.ai_system_prompt is not None:
            updates.append(("ai_system_prompt", req.ai_system_prompt, 0))

        if req.ai_providers_config:
            for p, p_cfg in req.ai_providers_config.items():
                p_clean = (p or "").lower().strip()
                if not p_clean:
                    continue
                # A field left out of a provider's entry keeps its stored value: the settings page
                # sends only what changed, and the model's defaults ("" for the key) would
                # otherwise clear them.
                sent = p_cfg.model_fields_set
                if "ai_model" in sent and p_cfg.ai_model is not None:
                    updates.append((f"ai_model_{p_clean}", _model_to_store(p_clean, p_cfg.ai_model), 0))
                    if p_clean == target_provider and req.ai_model is None:
                        updates.append(("ai_model", _model_to_store(p_clean, p_cfg.ai_model), 0))
                if "ai_base_url" in sent and p_cfg.ai_base_url is not None and not provider_has_fixed_base_url(p_clean):
                    updates.append((f"ai_base_url_{p_clean}", p_cfg.ai_base_url, 0))
                    if p_clean == target_provider and req.ai_base_url is None:
                        updates.append(("ai_base_url", p_cfg.ai_base_url, 0))
                if "ai_api_key" in sent and not keeps_stored_secret(p_cfg.ai_api_key):
                    if p_cfg.ai_api_key == "":
                        updates.append((f"ai_api_key_{p_clean}", "", 1))
                        if p_clean == target_provider and req.ai_api_key is None:
                            updates.append(("ai_api_key", "", 1))
                    else:
                        enc = encrypt_value(p_cfg.ai_api_key)
                        updates.append((f"ai_api_key_{p_clean}", enc, 1))
                        if p_clean == target_provider and req.ai_api_key is None:
                            updates.append(("ai_api_key", enc, 1))

        if req.retention_days is not None:
            updates.append(("retention_days", str(req.retention_days), 0))

        if req.internal_log_level is not None:
            updates.append(("internal_log_level", req.internal_log_level, 0))

        if req.check_for_updates is not None:
            updates.append(("check_for_updates", "1" if req.check_for_updates else "0", 0))
        if req.show_severity_rewrite_markers is not None:
            updates.append(("show_severity_rewrite_markers", "1" if req.show_severity_rewrite_markers else "0", 0))
        if req.backup_before_migration is not None:
            # Stored even while AUTO_BACKUP_ON_MIGRATION is set: it applies once the variable is removed
            updates.append(("backup_before_migration", "1" if req.backup_before_migration else "0", 0))

        # Advanced System Settings
        if req.ai_timeout is not None:
            updates.append(("ai_timeout", str(req.ai_timeout), 0))


        if req.app_url is not None:
            updates.append(("app_url", req.app_url, 0))

        if req.allow_private_notification_targets is not None:
            updates.append(("allow_private_notification_targets", "1" if req.allow_private_notification_targets else "0", 0))

        if req.trusted_proxies is not None:
            updates.append(("trusted_proxies", req.trusted_proxies, 0))

        if req.trust_docker_proxies is not None:
            updates.append(("trust_docker_proxies", "1" if req.trust_docker_proxies else "0", 0))

        if req.cookie_secure is not None:
            updates.append(("cookie_secure", "1" if req.cookie_secure else "0", 0))

        if req.syslog_max_tcp_connections is not None:
            updates.append(("syslog_max_tcp_connections", str(req.syslog_max_tcp_connections), 0))

        if req.syslog_max_tcp_connections_per_ip is not None:
            updates.append(("syslog_max_tcp_connections_per_ip", str(req.syslog_max_tcp_connections_per_ip), 0))

        if req.syslog_tcp_inactivity_timeout is not None:
            updates.append(("syslog_tcp_inactivity_timeout", str(req.syslog_tcp_inactivity_timeout), 0))

        if req.enable_mcp is not None:
            updates.append(("enable_mcp", "1" if req.enable_mcp else "0", 0))

        for key in oidc_sent:
            value = getattr(req, key)
            if key == "oidc_client_secret":
                updates.append((key, encrypt_value(value) if value and value.strip() else "", 1))
            elif isinstance(value, bool):
                updates.append((key, "1" if value else "0", 0))
            else:
                updates.append((key, value, 0))

        # A changed issuer never receives the secret saved for the old one
        if req.oidc_issuer_url is not None and "oidc_client_secret" not in oidc_sent:
            stored_oidc = dict(
                cursor.execute(
                    "SELECT key, value FROM system_settings WHERE key IN ('oidc_issuer_url', 'oidc_client_secret')"
                ).fetchall()
            )
            if stored_oidc.get("oidc_client_secret") and is_new_oidc_issuer(
                stored_oidc.get("oidc_issuer_url"), req.oidc_issuer_url
            ):
                updates.append(("oidc_client_secret", "", 1))
                oidc_secret_cleared = True

        # A client may send digest fields that did not change, so compare with the stored values:
        # only a real change restarts the schedule (the first digest is then the next occurrence
        # of the schedule time) and a repeated save keeps the downtime catch-up.
        if req.daily_digest_enabled is not None or req.daily_digest_schedule_time is not None:
            cursor.execute(
                "SELECT key, value FROM system_settings "
                "WHERE key IN ('daily_digest_enabled', 'daily_digest_schedule_time')"
            )
            stored_digest = {k: v for k, v in cursor.fetchall()}
            was_enabled = is_daily_digest_enabled(stored_digest)
            stored_time = (stored_digest.get("daily_digest_schedule_time") or "09:00").strip()
            turned_on = bool(req.daily_digest_enabled) and not was_enabled
            time_changed = (
                req.daily_digest_schedule_time is not None
                and req.daily_digest_schedule_time.strip() != stored_time
            )
            if turned_on or time_changed:
                updates.append(("daily_digest_armed_at", now, 0))

        if req.daily_digest_enabled is not None:
            updates.append(("daily_digest_enabled", "1" if req.daily_digest_enabled else "0", 0))

        if "daily_digest_channel_id" in req.model_fields_set:
            val = "" if req.daily_digest_channel_id is None else str(req.daily_digest_channel_id)
            updates.append(("daily_digest_channel_id", val, 0))

        if req.daily_digest_schedule_time is not None:
            updates.append(("daily_digest_schedule_time", req.daily_digest_schedule_time.strip(), 0))

        if "maintenance_until" in req.model_fields_set:
            if req.maintenance_until is None or req.maintenance_until.strip() == "":
                updates.append(("maintenance_until", "", 0))
            else:
                dt = parse_iso_to_utc_datetime(req.maintenance_until)
                if dt is None:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail=f"Invalid ISO 8601 datetime format for maintenance_until: {req.maintenance_until}",
                    )
                stored_iso = dt.isoformat()
                updates.append(("maintenance_until", stored_iso, 0))

        # Handle sensitive fields
        if not keeps_stored_secret(req.ai_api_key):
            if req.ai_api_key == "":
                updates.append(("ai_api_key", "", 1))
                updates.append((f"ai_api_key_{target_provider}", "", 1))
            else:
                encrypted = encrypt_value(req.ai_api_key)
                updates.append(("ai_api_key", encrypted, 1))
                updates.append((f"ai_api_key_{target_provider}", encrypted, 1))

        # A stored key must never follow a changed endpoint: if a provider's base URL changes and
        # the request carries no key for that provider, drop the stored key.
        new_base_by_provider: dict[str, str] = {}
        for key, val, _is_enc in updates:
            if key.startswith("ai_base_url_"):
                new_base_by_provider[key[len("ai_base_url_"):]] = val
        written_key_providers = {
            key[len("ai_api_key_"):] for key, _val, _is_enc in updates if key.startswith("ai_api_key_")
        }
        for p_name, new_base in new_base_by_provider.items():
            if p_name in written_key_providers:
                continue
            cursor.execute("SELECT value FROM system_settings WHERE key = ?", (f"ai_base_url_{p_name}",))
            row = cursor.fetchone()
            old_base = (row[0] if row else "") or ""
            if not old_base and p_name == current_db_provider:
                cursor.execute("SELECT value FROM system_settings WHERE key = 'ai_base_url'")
                row = cursor.fetchone()
                old_base = (row[0] if row else "") or ""
            if _normalize_base_url(old_base) == _normalize_base_url(new_base):
                continue
            cursor.execute("SELECT value FROM system_settings WHERE key = ?", (f"ai_api_key_{p_name}",))
            row = cursor.fetchone()
            had_key = bool(row and row[0])
            if not had_key and p_name == current_db_provider:
                cursor.execute("SELECT value FROM system_settings WHERE key = 'ai_api_key'")
                row = cursor.fetchone()
                had_key = bool(row and row[0])
            if not had_key:
                continue
            updates.append((f"ai_api_key_{p_name}", "", 1))
            if p_name in (target_provider, current_db_provider):
                updates.append(("ai_api_key", "", 1))
            cleared_providers.append(p_name)

        # The single ai_* values are what older versions read, and the fallback for the selected
        # provider's own values. On a switch they follow the new provider, so a client that names only
        # some of its fields (an import) never leaves the old provider's key or endpoint in use for
        # it. The old provider first keeps them as its own when it has none (databases from before
        # per-provider settings).
        if req.ai_provider is not None and target_provider != normalize_provider_id(current_db_provider):
            written = {key for key, _val, _enc in updates}
            old_provider = normalize_provider_id(current_db_provider)
            for name in ("ai_api_key", "ai_model", "ai_base_url"):
                if name in written:
                    continue
                rows = {
                    row[0]: (row[1], row[2])
                    for row in cursor.execute(
                        "SELECT key, value, is_encrypted FROM system_settings WHERE key IN (?, ?, ?)",
                        (name, f"{name}_{old_provider}", f"{name}_{target_provider}"),
                    ).fetchall()
                }
                legacy_val, legacy_enc = rows.get(name, ("", 0))
                if legacy_val and not rows.get(f"{name}_{old_provider}", ("", 0))[0] and f"{name}_{old_provider}" not in written:
                    updates.append((f"{name}_{old_provider}", legacy_val, legacy_enc))
                new_val, new_enc = next(
                    ((val, enc) for key, val, enc in reversed(updates) if key == f"{name}_{target_provider}"),
                    rows.get(f"{name}_{target_provider}", ("", 1 if name == "ai_api_key" else 0)),
                )
                updates.append((name, new_val, new_enc))

        put_settings(conn, [(key, val, bool(is_enc)) for key, val, is_enc in updates], now)

        conn.commit()

    await run_db_query(_save_settings)

    # Reload the cached system settings in a thread, so what follows reads the saved values
    await refresh_settings_cache()

    if oidc_sent:
        # Another issuer, or the same one after a fix at the provider: fetch its documents again
        from app.core import oidc
        oidc.clear_caches()

    if req.internal_log_level is not None:
        try:
            from app.main import configure_internal_log_handler
            # The effective level: an import stores a level INTERNAL_LOG_LEVEL may override
            configure_internal_log_handler(get_cached_setting("internal_log_level", "WARNING"))
        except Exception as e:
            logger.warning(f"Internal log level saved but not applied until restart: {e}")

    if req.check_for_updates is not None:
        try:
            from app.services.version_service import clear_version_cache
            clear_version_cache()
        except Exception:
            pass

    # Dynamic worker dispatch
    if (
        req.syslog_max_tcp_connections is not None
        or req.syslog_max_tcp_connections_per_ip is not None
        or req.syslog_tcp_inactivity_timeout is not None
    ):
        try:
            from app.main import get_syslog_server
            syslog_server = get_syslog_server()
            if syslog_server is not None:
                max_tcp = int(get_cached_setting("syslog_max_tcp_connections", 250)) if req.syslog_max_tcp_connections is not None else None
                inact_to = float(get_cached_setting("syslog_tcp_inactivity_timeout", 0.0)) if req.syslog_tcp_inactivity_timeout is not None else None
                per_ip = int(get_cached_setting("syslog_max_tcp_connections_per_ip", 20)) if req.syslog_max_tcp_connections_per_ip is not None else None
                syslog_server.update_limits(max_connections=max_tcp, inactivity_timeout=inact_to, max_per_ip=per_ip)
        except Exception:
            logger.exception("Failed to apply syslog limits after saving settings")

    return SettingsSaveResult(cleared_providers=cleared_providers, oidc_secret_cleared=oidc_secret_cleared)
