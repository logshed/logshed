"""
System settings API endpoints for LogShed.
Provides secure storage with encryption at rest for API keys.
"""

import asyncio
import datetime
import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status

from app.api.deps import get_current_user, run_db_query
from app.core.ai_providers import (
    AI_PROVIDERS,
    DEFAULT_AI_PROVIDER,
    get_ai_provider,
    normalize_provider_id,
    provider_has_fixed_base_url,
    stored_provider_setting,
)
from app.core.config import (
    DEFAULT_AI_MODEL,
    get_all_system_settings,
    get_max_retention_days,
    is_auto_backup_on_migration_overridden,
    resolve_backup_before_migration,
    get_syslog_port,
    is_max_retention_days_overridden,
    get_internal_log_level,
    get_internal_log_level_name,
    resolve_all_system_settings,
    refresh_settings_cache,
    get_cached_setting,
    parse_bool,
)
from app.core.net_guard import AI_PROVIDERS as AI_BASE_URL_POLICY, url_resolves_to_blocked_address
from app.core.security import encrypt_value, keeps_stored_secret, mask_secret
from app.core.utils import get_server_timezone_name, note_docker_alias_change, parse_iso_to_utc_datetime

from app.models import AI_BASE_URL_BLOCKED_MESSAGE, MessageResponse, SettingsResponse, SettingsUpdateRequest, AiProviderConfig
from app.services.ai_engine import DEFAULT_SYSTEM_PROMPT
from app.services.ai_service import is_ai_enabled
from app.services.daily_digest import is_daily_digest_enabled
from app.services.docker_endpoints import load_docker_endpoints

router = APIRouter(prefix="/settings", tags=["Settings"])
logger = logging.getLogger(__name__)


class SettingsUpdateResponse(MessageResponse):
    """Result of a settings save, flagging stored AI keys dropped because their endpoint changed."""
    ai_api_key_cleared: bool = False
    ai_api_key_cleared_providers: list[str] = []


def _normalize_base_url(value: Optional[str]) -> str:
    """Comparable form of an AI base URL (surrounding space and trailing slashes ignored)."""
    return (value or "").strip().rstrip("/")


def _model_to_store(provider: str, model: str) -> str:
    """
    The value stored for a provider's model. The settings page sends every provider's model on
    Save, including defaults nobody chose, so the default is stored as "" (follow LogShed's
    default) and a later change of the default reaches that provider.
    """
    entry = get_ai_provider(provider)
    default_model = entry.default_model if entry else DEFAULT_AI_MODEL
    return "" if model.strip() == default_model else model


def persist_retention_override(conn) -> bool:
    """
    Save MAX_RETENTION_DAYS as the stored retention when the variable is set.

    Called once at startup (a settings read never writes). While the variable is set the
    saved retention becomes its value, and removing the variable later leaves retention at
    that value until the user changes it in the UI, as in 1.2.x. Returns True when a value
    was written, False when the variable is unset or the stored value already matches.
    """
    if not is_max_retention_days_overridden():
        return False
    max_days = str(get_max_retention_days())
    row = conn.execute("SELECT value FROM system_settings WHERE key = 'retention_days'").fetchone()
    if row is not None and row[0] == max_days:
        return False
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    conn.execute(
        """
        INSERT INTO system_settings (key, value, is_encrypted, updated_at)
        VALUES ('retention_days', ?, 0, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (max_days, now),
    )
    conn.commit()
    logger.info(f"Retention set to {max_days} days from MAX_RETENTION_DAYS.")
    return True


@router.get("", response_model=SettingsResponse)
async def get_settings(user: dict = Depends(get_current_user)) -> SettingsResponse:
    """
    Retrieve application configuration.
    Sensitive secrets (API keys) are masked with MASKED_SECRET and never returned decrypted.
    """
    stored = await run_db_query(get_all_system_settings)

    active_provider = normalize_provider_id(stored.get("ai_provider"))

    providers_config: dict[str, AiProviderConfig] = {}
    for p, entry in AI_PROVIDERS.items():
        pkey = stored_provider_setting(stored, p, "ai_api_key", active_provider)
        pmodel = stored_provider_setting(stored, p, "ai_model", active_provider) or entry.default_model
        pfallbacks = stored_provider_setting(stored, p, "ai_fallback_models", active_provider)
        pbase = stored_provider_setting(stored, p, "ai_base_url", active_provider) or None
        try:
            pbase = AiProviderConfig.validate_ai_base_url(pbase)
        except ValueError:
            # A value stored before per-provider validation existed must not break the read.
            pbase = None
        has_pkey = bool(pkey.strip()) if entry.needs_api_key else True
        providers_config[p] = AiProviderConfig(
            has_api_key=has_pkey,
            ai_api_key=mask_secret(pkey) if pkey else "",
            ai_model=pmodel,
            ai_fallback_models=pfallbacks,
            ai_base_url=pbase,
        )

    active_config = providers_config.get(active_provider) or providers_config[DEFAULT_AI_PROVIDER]
    has_active_key = active_config.has_api_key
    ai_api_key_val = stored_provider_setting(stored, active_provider, "ai_api_key", active_provider)

    retention_raw = stored.get("retention_days", "14")
    try:
        retention_days = int(retention_raw)
    except ValueError:
        retention_days = 14

    max_days = get_max_retention_days()
    retention_overridden = is_max_retention_days_overridden()
    # A read never writes: the effective value is clamped in the response only. The prune
    # worker applies the same clamp itself (get_effective_retention_days).
    if retention_overridden:
        retention_days = max_days
    else:
        retention_days = max(1, min(retention_days, max_days))

    env_level = get_internal_log_level()
    env_level_name = get_internal_log_level_name(env_level)
    stored_level = stored.get("internal_log_level")
    if stored_level:
        from app.core.config import to_canonical_log_level_name
        internal_log_level = to_canonical_log_level_name(stored_level)
    else:
        internal_log_level = env_level_name

    check_for_updates = parse_bool(stored.get("check_for_updates"), True)
    backup_before_migration = resolve_backup_before_migration(stored.get("backup_before_migration"))

    stored_until = stored.get("maintenance_until")
    maintenance_until = None
    if stored_until and stored_until.strip():
        dt = parse_iso_to_utc_datetime(stored_until)
        if dt and datetime.datetime.now(datetime.timezone.utc) < dt:
            maintenance_until = stored_until.strip()

    resolved = resolve_all_system_settings(stored)

    ai_enabled = is_ai_enabled(stored, active_provider, ai_api_key_val or "")
    daily_digest_enabled = is_daily_digest_enabled(stored)

    daily_digest_channel_id_raw = stored.get("daily_digest_channel_id")
    daily_digest_channel_id = None
    if daily_digest_channel_id_raw and daily_digest_channel_id_raw.strip():
        try:
            daily_digest_channel_id = int(daily_digest_channel_id_raw.strip())
        except ValueError:
            daily_digest_channel_id = None

    daily_digest_schedule_time = stored.get("daily_digest_schedule_time") or "09:00"
    daily_digest_last_run = stored.get("daily_digest_last_run") or None

    now_local = datetime.datetime.now().astimezone()
    # An IANA name, or None when the server zone has none (the UI then shows browser time).
    # Never an abbreviation such as BST: the UI formats with it, and its offset depends on the date.
    server_timezone = get_server_timezone_name()
    server_tz_name = now_local.tzname() or "UTC"
    server_tz_offset_minutes = int(now_local.utcoffset().total_seconds() // 60) if now_local.utcoffset() else 0

    return SettingsResponse(
        ai_enabled=ai_enabled,
        ai_provider=active_provider,
        ai_model=active_config.ai_model,
        ai_fallback_models=active_config.ai_fallback_models or "",
        ai_api_key=mask_secret(ai_api_key_val) if ai_api_key_val else "",
        ai_base_url=active_config.ai_base_url,
        ai_system_prompt=stored.get("ai_system_prompt") or DEFAULT_SYSTEM_PROMPT,
        ai_providers_config=providers_config,
        retention_days=retention_days,
        max_retention_days=max_days,
        retention_overridden=retention_overridden,
        has_ai_api_key=has_active_key,
        internal_log_level=internal_log_level,
        check_for_updates=check_for_updates,
        backup_before_migration=backup_before_migration,
        backup_before_migration_overridden=is_auto_backup_on_migration_overridden(),
        maintenance_until=maintenance_until,
        ai_timeout=resolved["ai_timeout"],
        ai_thinking_level=resolved["ai_thinking_level"],
        app_url=resolved["app_url"],
        allow_private_notification_targets=resolved["allow_private_notification_targets"],
        enable_docker=resolved["enable_docker"],
        docker_exclude_containers=resolved["docker_exclude_containers"],
        docker_source_alias=resolved["docker_source_alias"],
        trusted_proxies=resolved["trusted_proxies"],
        trust_docker_proxies=resolved["trust_docker_proxies"],
        cookie_secure=resolved["cookie_secure"],
        syslog_max_tcp_connections=resolved["syslog_max_tcp_connections"],
        syslog_tcp_inactivity_timeout=resolved["syslog_tcp_inactivity_timeout"],
        enable_mcp=resolved["enable_mcp"],
        daily_digest_enabled=daily_digest_enabled,
        daily_digest_channel_id=daily_digest_channel_id,
        daily_digest_schedule_time=daily_digest_schedule_time,
        daily_digest_last_run=daily_digest_last_run,
        server_timezone=server_timezone,
        server_tz_name=server_tz_name,
        server_tz_offset_minutes=server_tz_offset_minutes,
        syslog_port=get_syslog_port(),
    )


@router.post("", response_model=SettingsUpdateResponse)
async def update_settings(
    req: SettingsUpdateRequest,
    background_tasks: BackgroundTasks,
    user: dict = Depends(get_current_user),
) -> SettingsUpdateResponse:
    """
    Update application configuration.
    Sensitive keys are encrypted at rest with Fernet.
    A key sent back as MASKED_SECRET keeps the stored key; an empty key clears it.
    """
    if req.retention_days is not None:
        max_days = get_max_retention_days()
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

    old_docker_alias_box: list[Optional[str]] = [None]
    cleared_providers: list[str] = []

    def _save_settings(conn):

        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        cursor = conn.cursor()

        if req.docker_source_alias is not None:
            cursor.execute("SELECT source_alias FROM docker_endpoints WHERE id = 1")
            ep1_row = cursor.fetchone()
            if ep1_row:
                old_docker_alias_box[0] = ep1_row[0]
            if not ep1_row or ep1_row[0] != req.docker_source_alias:
                from app.api.aliases import raise_if_alias_used_by_syslog
                raise_if_alias_used_by_syslog(conn, req.docker_source_alias)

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

        if req.ai_fallback_models is not None:
            updates.append(("ai_fallback_models", req.ai_fallback_models, 0))
            updates.append((f"ai_fallback_models_{target_provider}", req.ai_fallback_models, 0))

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
                # sends only what changed, and the model's defaults ("" for the key and the
                # fallback models) would otherwise clear them.
                sent = p_cfg.model_fields_set
                if "ai_model" in sent and p_cfg.ai_model is not None:
                    updates.append((f"ai_model_{p_clean}", _model_to_store(p_clean, p_cfg.ai_model), 0))
                    if p_clean == target_provider and req.ai_model is None:
                        updates.append(("ai_model", _model_to_store(p_clean, p_cfg.ai_model), 0))
                if "ai_fallback_models" in sent and p_cfg.ai_fallback_models is not None:
                    updates.append((f"ai_fallback_models_{p_clean}", p_cfg.ai_fallback_models, 0))
                    if p_clean == target_provider and req.ai_fallback_models is None:
                        updates.append(("ai_fallback_models", p_cfg.ai_fallback_models, 0))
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
        if req.backup_before_migration is not None:
            # Stored even while AUTO_BACKUP_ON_MIGRATION is set: it applies once the variable is removed
            updates.append(("backup_before_migration", "1" if req.backup_before_migration else "0", 0))

        # Advanced System Settings
        if req.ai_timeout is not None:
            updates.append(("ai_timeout", str(req.ai_timeout), 0))

        if req.ai_thinking_level is not None:
            updates.append(("ai_thinking_level", req.ai_thinking_level, 0))

        if req.app_url is not None:
            updates.append(("app_url", req.app_url, 0))

        if req.allow_private_notification_targets is not None:
            updates.append(("allow_private_notification_targets", "1" if req.allow_private_notification_targets else "0", 0))

        if req.enable_docker is not None:
            updates.append(("enable_docker", "1" if req.enable_docker else "0", 0))

        if req.docker_exclude_containers is not None:
            updates.append(("docker_exclude_containers", req.docker_exclude_containers, 0))

        if req.docker_source_alias is not None:
            updates.append(("docker_source_alias", req.docker_source_alias, 0))

        if req.trusted_proxies is not None:
            updates.append(("trusted_proxies", req.trusted_proxies, 0))

        if req.trust_docker_proxies is not None:
            updates.append(("trust_docker_proxies", "1" if req.trust_docker_proxies else "0", 0))

        if req.cookie_secure is not None:
            updates.append(("cookie_secure", "1" if req.cookie_secure else "0", 0))

        if req.syslog_max_tcp_connections is not None:
            updates.append(("syslog_max_tcp_connections", str(req.syslog_max_tcp_connections), 0))

        if req.syslog_tcp_inactivity_timeout is not None:
            updates.append(("syslog_tcp_inactivity_timeout", str(req.syslog_tcp_inactivity_timeout), 0))

        if req.enable_mcp is not None:
            updates.append(("enable_mcp", "1" if req.enable_mcp else "0", 0))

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
            for name in ("ai_api_key", "ai_model", "ai_fallback_models", "ai_base_url"):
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

        for key, val, is_enc in updates:
            cursor.execute(
                """
                INSERT INTO system_settings (key, value, updated_at, is_encrypted)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at,
                    is_encrypted = excluded.is_encrypted
                """,
                (key, val, now, is_enc),
            )

        # Synchronize Docker settings to docker_endpoints ID 1 (authoritative source of truth)
        if (
            req.enable_docker is not None
            or req.docker_exclude_containers is not None
            or req.docker_source_alias is not None
        ):
            cursor.execute(
                """
                UPDATE docker_endpoints SET
                    enabled = CASE WHEN ? IS NOT NULL THEN ? ELSE enabled END,
                    exclude_containers = CASE WHEN ? IS NOT NULL THEN ? ELSE exclude_containers END,
                    source_alias = CASE WHEN ? IS NOT NULL THEN ? ELSE source_alias END,
                    updated_at = ?
                WHERE id = 1
                """,
                (
                    1 if req.enable_docker else (0 if req.enable_docker is not None else None),
                    1 if req.enable_docker else 0,
                    req.docker_exclude_containers,
                    req.docker_exclude_containers,
                    req.docker_source_alias,
                    req.docker_source_alias,
                    now,
                ),
            )
        if req.docker_source_alias is not None and old_docker_alias_box[0] != req.docker_source_alias:
            note_docker_alias_change(conn, old_docker_alias_box[0], req.docker_source_alias)

        conn.commit()

    await run_db_query(_save_settings)

    # Reload the cached system settings in a thread, so what follows reads the saved values
    await refresh_settings_cache()

    if req.internal_log_level is not None:
        try:
            from app.main import configure_internal_log_handler
            configure_internal_log_handler(req.internal_log_level)
        except Exception as e:
            logger.warning(f"Internal log level saved but not applied until restart: {e}")

    if req.check_for_updates is not None:
        try:
            from app.services.version_service import clear_version_cache
            clear_version_cache()
        except Exception:
            pass

    # Dynamic worker dispatch
    if req.syslog_max_tcp_connections is not None or req.syslog_tcp_inactivity_timeout is not None:
        try:
            from app.main import get_syslog_server
            syslog_server = get_syslog_server()
            if syslog_server is not None:
                max_tcp = int(get_cached_setting("syslog_max_tcp_connections", 250)) if req.syslog_max_tcp_connections is not None else None
                inact_to = float(get_cached_setting("syslog_tcp_inactivity_timeout", 0.0)) if req.syslog_tcp_inactivity_timeout is not None else None
                syslog_server.update_limits(max_connections=max_tcp, inactivity_timeout=inact_to)
        except Exception:
            logger.exception("Failed to apply syslog limits after saving settings")

    if (
        req.enable_docker is not None
        or req.docker_exclude_containers is not None
        or req.docker_source_alias is not None
    ):
        try:
            from app.main import get_docker_pool
            docker_pool = get_docker_pool()
            if docker_pool is not None:
                # enable_docker switches the local host (endpoint 1) only; other hosts keep running.
                if req.enable_docker is not None:
                    await docker_pool.set_primary_enabled(req.enable_docker)

                def _get_ep1(conn):
                    rows = load_docker_endpoints(conn, endpoint_id=1)
                    return rows[0] if rows else None

                ep1_data = await run_db_query(_get_ep1)
                if ep1_data:
                    await docker_pool.reload_endpoint(1, ep1_data)
        except Exception:
            logger.exception("Failed to apply Docker settings to the collector pool after saving settings")

    if req.docker_source_alias is not None:
        prev_alias = old_docker_alias_box[0]
        new_alias = req.docker_source_alias.strip() or "docker"
        if prev_alias and prev_alias != new_alias:
            from app.api.docker_hosts import _batch_update_docker_aliases
            from app.services.alias_rename import follow_reported_names
            from app.collectors.docker_collector import effective_source_ip
            from app.collectors.syslog import reload_active_alias_caches

            await asyncio.to_thread(reload_active_alias_caches)

            def _run_docker_batch(conn):
                try:
                    # This request never changes host 1's URL, so its current URL is the one
                    # historical rows were stamped with (e.g. tcp://socket-proxy:2375).
                    url_row = conn.execute("SELECT url FROM docker_endpoints WHERE id = 1").fetchone()
                    old_source_ip = effective_source_ip(url_row[0] if url_row else None, prev_alias, 1)
                    _batch_update_docker_aliases(
                        conn,
                        source_ip=old_source_ip,
                        target_alias=new_alias,
                        old_alias=prev_alias,
                        batch_size=1000,
                    )
                    follow_reported_names(conn, taken=new_alias, freed=prev_alias)
                except Exception as exc:
                    logger.error(
                        f"Background retroactive Docker alias update failed for primary Docker ({prev_alias} -> {new_alias}): {exc}"
                    )

            background_tasks.add_task(run_db_query, _run_docker_batch)

    return SettingsUpdateResponse(
        status="ok",
        ai_api_key_cleared=bool(cleared_providers),
        ai_api_key_cleared_providers=cleared_providers,
    )
