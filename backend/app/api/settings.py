"""
System settings API endpoints for LogShed.
Provides secure storage with encryption at rest for API keys.
"""

import datetime
import logging
from typing import Optional

from fastapi import APIRouter, Depends

from app.api.deps import get_current_user, run_db_query
from app.core.ai_providers import (
    AI_PROVIDERS,
    DEFAULT_AI_PROVIDER,
    normalize_provider_id,
    stored_provider_setting,
)
from app.core.config import (
    get_all_system_settings,
    get_max_retention_days,
    is_auto_backup_on_migration_overridden,
    resolve_backup_before_migration,
    get_syslog_port,
    is_max_retention_days_overridden,
    get_internal_log_level,
    get_internal_log_level_name,
    resolve_all_system_settings,
    parse_bool,
)
from app.core.security import mask_secret
from app.core.utils import get_server_timezone_name, parse_iso_to_utc_datetime

from app.models import MessageResponse, SettingsResponse, SettingsUpdateRequest, AiProviderConfig
from app.services.ai_engine import DEFAULT_SYSTEM_PROMPT
from app.services.ai_service import is_ai_enabled
from app.services.daily_digest import is_daily_digest_enabled
from app.services.system_settings import save_settings

router = APIRouter(prefix="/settings", tags=["Settings"])
logger = logging.getLogger(__name__)


class SettingsUpdateResponse(MessageResponse):
    """Result of a settings save, flagging stored AI keys dropped because their endpoint changed."""
    ai_api_key_cleared: bool = False
    ai_api_key_cleared_providers: list[str] = []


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
    show_severity_rewrite_markers = parse_bool(stored.get("show_severity_rewrite_markers"), True)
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
        show_severity_rewrite_markers=show_severity_rewrite_markers,
        backup_before_migration=backup_before_migration,
        backup_before_migration_overridden=is_auto_backup_on_migration_overridden(),
        maintenance_until=maintenance_until,
        ai_timeout=resolved["ai_timeout"],
        app_url=resolved["app_url"],
        allow_private_notification_targets=resolved["allow_private_notification_targets"],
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
        syslog_tls_port=_syslog_tls_port(),
    )


def _syslog_tls_port() -> Optional[int]:
    """The port the syslog TLS listener is bound to, or None while it is off."""
    from app.main import get_syslog_server

    server = get_syslog_server()
    return server.tls_bound_port if server is not None else None


@router.post("", response_model=SettingsUpdateResponse)
async def update_settings(
    req: SettingsUpdateRequest,
    user: dict = Depends(get_current_user),
) -> SettingsUpdateResponse:
    """
    Update application configuration (only the fields sent change).
    Sensitive keys are encrypted at rest with AES-256-GCM.
    A key sent back as MASKED_SECRET keeps the stored key; an empty key clears it.
    """
    saved = await save_settings(req)
    return SettingsUpdateResponse(
        status="ok",
        ai_api_key_cleared=bool(saved.cleared_providers),
        ai_api_key_cleared_providers=saved.cleared_providers,
    )
