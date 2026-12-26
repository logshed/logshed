"""
System settings API endpoints for LogShed.
Provides secure storage with encryption at rest for API keys.
"""

import datetime
import logging
import os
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
    resolve_backup_before_migration,
    get_syslog_port,
    resolve_all_system_settings,
    parse_bool,
    env_overrides,
    env_override_value,
    get_cached_system_settings,
    OIDC_SECRET_STAMP_KEY,
    OIDC_TEXT_KEYS,
)
from app.core import oidc
from app.core.security import keeps_stored_secret, mask_secret
from app.core.utils import get_server_timezone_name, parse_iso_to_utc_datetime

from app.models import (
    AiProviderConfig,
    MessageResponse,
    OIDCSettings,
    OIDCTestRequest,
    OIDCTestResponse,
    SettingsResponse,
    SettingsUpdateRequest,
)
from app.services.ai_engine import DEFAULT_SYSTEM_PROMPT
from app.services.ai_service import is_ai_enabled
from app.services.daily_digest import is_daily_digest_enabled
from app.services.system_settings import is_new_oidc_issuer, save_settings

router = APIRouter(prefix="/settings", tags=["Settings"])
logger = logging.getLogger(__name__)


class SettingsUpdateResponse(MessageResponse):
    """Result of a settings save, flagging stored secrets dropped because the address they were for changed."""
    ai_api_key_cleared: bool = False
    ai_api_key_cleared_providers: list[str] = []
    oidc_client_secret_cleared: bool = False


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

    locked = env_overrides()
    max_days = get_max_retention_days()
    # A read never writes: the effective value is clamped in the response only, so a stored value
    # applies again once MAX_RETENTION_DAYS is removed. The prune worker applies the same rule
    # itself (get_effective_retention_days).
    if "retention_days" in locked:
        retention_days = max_days
    else:
        retention_days = max(1, min(retention_days, max_days))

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
        has_ai_api_key=has_active_key,
        internal_log_level=resolved["internal_log_level"],
        check_for_updates=check_for_updates,
        show_severity_rewrite_markers=show_severity_rewrite_markers,
        backup_before_migration=backup_before_migration,
        maintenance_until=maintenance_until,
        ai_timeout=resolved["ai_timeout"],
        app_url=resolved["app_url"],
        allow_private_notification_targets=resolved["allow_private_notification_targets"],
        trusted_proxies=resolved["trusted_proxies"],
        trust_docker_proxies=resolved["trust_docker_proxies"],
        cookie_secure=resolved["cookie_secure"],
        syslog_max_tcp_connections=resolved["syslog_max_tcp_connections"],
        syslog_max_tcp_connections_per_ip=resolved["syslog_max_tcp_connections_per_ip"],
        syslog_tcp_inactivity_timeout=resolved["syslog_tcp_inactivity_timeout"],
        enable_mcp=resolved["enable_mcp"],
        oidc=_oidc_settings(stored, resolved, locked),
        env_overrides=locked,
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


def _oidc_settings(stored: dict[str, str], resolved: dict, locked: dict[str, str]) -> OIDCSettings:
    """Settings > Security's single sign-on card: the effective values and their effect."""
    config = oidc.get_oidc_config()
    if config is None:
        password_login = "on"
    elif config.disable_password_login:
        password_login = "off"
    else:
        password_login = "pending" if config.password_login_pending else "on"
    app_url = (resolved["app_url"] or "").strip().rstrip("/")
    # Never the environment's secret, and never the stored one while the environment's wins
    secret = "" if "oidc_client_secret" in locked else stored.get("oidc_client_secret", "")
    return OIDCSettings(
        oidc_enabled=parse_bool(stored.get("oidc_enabled"), None),
        **{key.removeprefix("oidc_"): resolved[key] or "" for key in OIDC_TEXT_KEYS},
        client_secret=mask_secret(secret) if secret else "",
        disable_password_login=resolved["oidc_disable_password_login"],
        auto_redirect=resolved["oidc_auto_redirect"],
        ca_cert_file=os.environ.get("OIDC_CA_CERT_FILE", "").strip(),
        redirect_uri=oidc.redirect_uri_for(app_url),
        enabled=config is not None,
        problem=oidc.oidc_config_problem(),
        password_login=password_login,
        auto_redirect_active=bool(config and config.auto_redirect),
    )


@router.post("/oidc/test", response_model=OIDCTestResponse)
async def test_oidc_provider(req: OIDCTestRequest, user: dict = Depends(get_current_user)) -> OIDCTestResponse:
    """
    Fetch the identity provider's discovery document and key set with the card's unsaved values
    (empty ones fall back to the effective settings). Nobody signs in.
    """
    cached = get_cached_system_settings()
    issuer = req.issuer_url.strip() or (cached.get("oidc_issuer_url") or "").strip()
    client_id = req.client_id.strip() or (cached.get("oidc_client_id") or "").strip()
    if not issuer:
        return OIDCTestResponse(ok=False, message="Enter the issuer URL first.")
    env_secret = bool(env_override_value("oidc_client_secret"))
    if keeps_stored_secret(req.client_secret):
        # Saving a changed issuer clears the stored secret, so a sign-in would not use it
        kept = not is_new_oidc_issuer(cached.get("oidc_issuer_url"), issuer)
        has_secret = (kept and bool(cached.get(OIDC_SECRET_STAMP_KEY))) or env_secret
    else:
        has_secret = bool(req.client_secret and req.client_secret.strip()) or env_secret
    try:
        message = await oidc.test_provider(issuer, client_id, has_secret)
    except oidc.OIDCError as exc:
        return OIDCTestResponse(ok=False, message=str(exc))
    return OIDCTestResponse(ok=True, message=message)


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
        oidc_client_secret_cleared=saved.oidc_secret_cleared,
    )
