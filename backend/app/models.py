"""
Pydantic v2 schemas and models for LogShed API.
"""

import ipaddress
import math
import re
from typing import Annotated, Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator

from app.core.ai_providers import AI_PROVIDERS, DEFAULT_AI_PROVIDER
from app.core.config import (
    AI_TIMEOUT_MAX,
    DEFAULT_AI_MODEL,
    SYSLOG_TCP_INACTIVITY_TIMEOUT_MAX,
    get_max_retention_days,
    is_max_retention_days_overridden,
)



# ---------------------------------------------------------------------------
# Auth Models
# ---------------------------------------------------------------------------

class SetupRequest(BaseModel):
    """Payload for first-run admin account creation."""
    password: str = Field(..., min_length=8, max_length=128, description="Admin password (8-128 characters)")


class LoginRequest(BaseModel):
    """Payload for session login."""
    password: str = Field(..., max_length=128, description="Admin password")


class PasswordChangeRequest(BaseModel):
    """Payload for changing admin password."""
    current_password: str = Field(..., min_length=1, max_length=128, description="Current password")
    new_password: str = Field(..., min_length=8, max_length=128, description="New password (8-128 characters)")


class OIDCStatus(BaseModel):
    """Whether the login page offers single sign-on through an OpenID Connect provider."""
    enabled: bool = False
    provider_name: str = ""
    # Send a signed-out visitor straight to the provider (OIDC_AUTO_REDIRECT)
    auto_redirect: bool = False


class AuthStatusResponse(BaseModel):
    """Authentication and setup status, and the ways the login page can sign in."""
    setup_required: bool
    authenticated: bool
    password_login_enabled: bool = True
    oidc: OIDCStatus = Field(default_factory=OIDCStatus)


class MessageResponse(BaseModel):
    """Generic status response."""
    status: str = "ok"
    detail: Optional[str] = None


# ---------------------------------------------------------------------------
# Log Models
# ---------------------------------------------------------------------------

class LogEntry(BaseModel):
    """Single structured log record."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    timestamp: str
    received_at: str
    source_ip: str
    source_alias: str
    app_name: str
    facility: int
    severity: int
    message: str
    raw: Optional[str] = None
    # syslog, docker, ingest or internal; None for logs stored before 1.4.0, which do not record it
    source_kind: Optional[str] = None
    # The HOSTNAME a syslog sender reported when its address had no alias, and whether it is the
    # name shown in source_alias (it is not when a configured host already uses that name)
    reported_host: Optional[str] = None
    host_self_reported: bool = False
    # The severity the sender gave, when a severity rule changed it (not stored: read back from raw)
    sent_severity: Optional[int] = None


class LogListResponse(BaseModel):
    """Paginated logs response."""
    logs: list[LogEntry]
    total: int
    limit: int
    offset: int
    total_capped: bool = False
    query_fallback_reason: Optional[str] = None
    # With pattern_id: where the next page starts (pass as before_ts and before_id), when there
    # may be more; and how many logs this page scanned when it stopped at its scan limit with
    # fewer matches than asked for
    next_before_ts: Optional[str] = None
    next_before_id: Optional[int] = None
    pattern_scanned: Optional[int] = None


class LogHistogramBucket(BaseModel):
    """One bar of the Console's volume histogram: its span and the logs in it by severity group."""
    start: str
    end: str
    error: int
    warning: int
    info: int
    debug: int


class LogHistogramResponse(BaseModel):
    """Log counts per time bucket over the Console's range (the last hour when it has no start)."""
    range_from: str
    range_to: str
    bucket_seconds: int
    buckets: list[LogHistogramBucket]
    # Set for a pattern chart only (pattern_id): its smallest bar (900 or 3600 seconds), the start
    # of the oldest day the miner counted, the newest log it has counted, and the day files
    # (YYYY-MM-DD, UTC) emptied for counting again and not started yet
    min_bucket_seconds: Optional[int] = None
    counted_from: Optional[str] = None
    counted_to: Optional[str] = None
    uncounted_days: Optional[list[str]] = None


class ExternalLogListResponse(BaseModel):
    """Keyset-paginated logs response for the external API."""
    logs: list[LogEntry]
    total: int
    limit: int
    total_capped: bool = False
    next_cursor: Optional[str] = None
    query_fallback_reason: Optional[str] = None

    @model_serializer(mode="wrap")
    def _always_include_next_cursor(self, handler):
        # Responses are serialized with exclude_none (to omit absent raw packets); keep an
        # explicit null next_cursor so clients can detect the last page.
        data = handler(self)
        data["next_cursor"] = self.next_cursor
        return data


class ExternalLogContextResponse(BaseModel):
    """Surrounding context lines for the external API (no combined list)."""
    target_id: int
    target_log: Optional[LogEntry] = None
    before_logs: list[LogEntry] = Field(default_factory=list)
    after_logs: list[LogEntry] = Field(default_factory=list)


class LogContextResponse(BaseModel):
    """Surrounding context lines for a given log ID."""
    target_id: int
    logs: list[LogEntry]
    target_log: Optional[LogEntry] = None
    before_logs: list[LogEntry] = Field(default_factory=list)
    after_logs: list[LogEntry] = Field(default_factory=list)


class LogFacetsResponse(BaseModel):
    """Distinct sources, apps, and bidirectional mappings across the database."""
    sources: list[str]
    apps: list[str]
    host_to_apps: dict[str, list[str]]
    app_to_hosts: dict[str, list[str]]
    source_app_mapping: dict[str, list[str]] = Field(default_factory=dict)
    truncated: bool = Field(False, description="True when a list or mapping was capped at `limit` entries")
    limit: int = Field(..., description="Most entries each list and mapping holds")
    former_docker_aliases: list[str] = Field(
        default_factory=list,
        description="Aliases of deleted or renamed Docker hosts; rows that carry one are Docker rows",
    )
    self_reported_sources: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Host names in `sources` that syslog senders reported for themselves, each with the addresses that sent it",
    )


class LogDeleteRequest(BaseModel):
    """Payload specifying criteria or IDs for log deletion."""
    # The caps match what the web UI can send: the Console holds at most 20,000 rows, and the host
    # and app lists come from the facets, which list at most 500 values each
    log_ids: Optional[list[int]] = Field(None, max_length=20_000, description="Specific log IDs to delete (at most 20,000)")
    sources: Optional[list[str]] = Field(None, max_length=500, description="Filter by source_alias or source_ip (multi-value supported, at most 500)")
    apps: Optional[list[str]] = Field(None, max_length=500, description="Filter by app_name (multi-value supported, at most 500)")
    severity_max: Optional[int] = Field(None, ge=0, le=7, description="Max severity (0-7, lower is more severe)")
    severities: Optional[list[Annotated[int, Field(ge=0, le=7)]]] = Field(
        None, max_length=8, description="Exact severities to match (0-7, multi-value)"
    )
    from_: Optional[str] = Field(None, alias="from", description="ISO datetime start filter")
    to: Optional[str] = Field(None, description="ISO datetime end filter")
    query: Optional[str] = Field(None, description="FTS5 search query to filter deletions")
    delete_all: bool = Field(False, description="Explicit confirmation flag required if deleting without filters")

    # An unknown criterion is refused: ignoring it would delete more logs than were asked for
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class LogExportRequest(BaseModel):
    """The logs to download from the Console: its search filters, or the ticked rows alone."""
    format: Literal["csv", "ndjson"] = Field("csv", description="csv or ndjson")
    mask_secrets: bool = Field(False, description="Run the redactor over each message and raw text")
    # The Console holds at most 20,000 rows, and its host and app lists at most 500 values each
    log_ids: Optional[list[int]] = Field(None, max_length=20_000, description="The ticked rows (at most 20,000), sent without filters")
    sources: Optional[list[str]] = Field(None, max_length=500, description="Filter by source_alias or source_ip")
    apps: Optional[list[str]] = Field(None, max_length=500, description="Filter by app_name")
    exclude_sources: Optional[list[str]] = Field(None, max_length=500, description="Leave out these hosts (source_alias or source_ip)")
    exclude_apps: Optional[list[str]] = Field(None, max_length=500, description="Leave out these app names")
    severity_max: Optional[int] = Field(None, ge=0, le=7, description="Max severity (0-7, lower is more severe)")
    from_: Optional[str] = Field(None, alias="from", description="ISO datetime start filter or relative duration")
    to: Optional[str] = Field(None, description="ISO datetime end filter or relative duration")
    query: Optional[str] = Field(None, description="Full-text search query (FTS5)")

    model_config = ConfigDict(populate_by_name=True)


class LogDeleteResponse(BaseModel):
    """Result of log deletion operation."""
    status: str = "ok"
    deleted_count: int
    message: str


class LogDeletePreviewResponse(BaseModel):
    """Preview count of logs matching deletion criteria."""
    matched_count: int


class LogDeletePreviewLogsRequest(LogDeleteRequest):
    """A delete request's criteria, and which page of the logs it matches to return, newest first."""
    limit: int = Field(50, ge=1, le=100, description="Max logs to return (at most 100)")
    before_ts: Optional[str] = Field(None, description="Return logs older than this position (the response's next_before_ts)")
    before_id: Optional[int] = Field(None, description="The id of the before_ts position (the response's next_before_id)")


class LogDeletePreviewLogsResponse(BaseModel):
    """One page of the logs a delete request matches, newest first."""
    logs: list[LogEntry]
    # Where the next page starts (pass as before_ts and before_id); None when this page is the last
    next_before_ts: Optional[str] = None
    next_before_id: Optional[int] = None


class LogCountResponse(BaseModel):
    """Aggregated log count matching criteria."""
    total: int
    grouped_by: Optional[str] = None
    breakdown: dict[str, int] = Field(default_factory=dict)
    truncated: bool = False
    time_range: dict[str, Optional[str]] = Field(default_factory=dict)
    query_fallback_reason: Optional[str] = None



# ---------------------------------------------------------------------------
# Settings Models
# ---------------------------------------------------------------------------

AI_BASE_URL_BLOCKED_MESSAGE = "ai_base_url must not point to a link-local or cloud metadata address"


class AiProviderConfig(BaseModel):
    """Configuration and state for an individual AI provider."""
    has_api_key: bool = False
    ai_api_key: str = ""
    ai_model: Optional[str] = None
    ai_base_url: Optional[str] = None

    @field_validator("ai_base_url")
    @classmethod
    def validate_ai_base_url(cls, v: Optional[str]) -> Optional[str]:
        """Empty clears it; otherwise http(s) only, and never a link-local or cloud metadata IP address."""
        if v is not None:
            v_clean = v.strip()
            if not v_clean:
                return ""
            from urllib.parse import urlparse
            from app.core.net_guard import AI_PROVIDERS, is_blocked_address
            parsed = urlparse(v_clean)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError("ai_base_url must be a valid HTTP or HTTPS URL")
            if parsed.hostname and is_blocked_address(parsed.hostname, AI_PROVIDERS):
                raise ValueError(AI_BASE_URL_BLOCKED_MESSAGE)
            return v_clean
        return v


class OIDCSettings(BaseModel):
    """
    Single sign-on in Settings > Security: the effective values (an OIDC_* variable when set, else
    the stored value; empty or null: neither), with their effect. Fields set by the environment are
    named in SettingsResponse.env_overrides.
    """
    # Stored toggle: null = unset (backwards-compatible: on when configured), true = enabled, false = disabled
    oidc_enabled: Optional[bool] = None
    issuer_url: str = ""
    client_id: str = ""
    client_secret: str = ""  # the stored secret masked; "" while OIDC_CLIENT_SECRET sets it
    scopes: str = ""
    provider_name: str = ""
    allowed_groups: str = ""
    groups_claim: str = ""
    disable_password_login: Optional[bool] = None
    auto_redirect: Optional[bool] = None
    # OIDC_CA_CERT_FILE, which only the environment sets
    ca_cert_file: str = ""
    # The address to register at the identity provider ("" without an App URL)
    redirect_uri: str = ""
    enabled: bool = False
    # Why sign-in with the provider is off although some settings are made
    problem: Optional[str] = None
    # off: password sign-in is turned off; pending: the stored switch waits for a sign-in to work
    # with the provider settings as they are now
    password_login: Literal["on", "off", "pending"] = "on"
    auto_redirect_active: bool = False


class OIDCTestRequest(BaseModel):
    """The Test button: the card's unsaved values (empty ones fall back to the saved settings, then the environment)."""
    issuer_url: str = Field("", max_length=2000)
    client_id: str = Field("", max_length=500)
    client_secret: Optional[str] = Field(None, max_length=2000)


class OIDCTestResponse(BaseModel):
    ok: bool
    message: str


class SettingsResponse(BaseModel):
    """Application runtime configuration response with masked secrets."""
    ai_enabled: bool = False
    ai_provider: str = DEFAULT_AI_PROVIDER
    ai_model: str = DEFAULT_AI_MODEL
    ai_api_key: str = ""
    ai_base_url: Optional[str] = None
    ai_system_prompt: str = ""
    ai_providers_config: dict[str, AiProviderConfig] = Field(default_factory=dict)
    retention_days: int = 14
    max_retention_days: int = Field(default_factory=get_max_retention_days)
    backup_before_migration: bool = True
    has_ai_api_key: bool = False
    internal_log_level: str = "WARNING"
    check_for_updates: bool = True
    show_severity_rewrite_markers: bool = True
    maintenance_until: Optional[str] = None

    # Advanced System Settings
    ai_timeout: float = 45.0
    app_url: str = ""
    allow_private_notification_targets: bool = True
    trusted_proxies: str = ""
    trust_docker_proxies: bool = False
    cookie_secure: bool = False
    syslog_max_tcp_connections: int = 250
    syslog_max_tcp_connections_per_ip: int = 20
    syslog_tcp_inactivity_timeout: float = 0.0
    enable_mcp: bool = False

    # Single sign-on (Settings > Security)
    oidc: OIDCSettings = Field(default_factory=OIDCSettings)

    # {setting key: environment variable} for each setting an environment variable sets: the value
    # above is the variable's, and the web UI locks the field (a save that changes it gets 409)
    env_overrides: dict[str, str] = Field(default_factory=dict)

    # Daily Digest Settings
    daily_digest_enabled: bool = False
    daily_digest_channel_id: Optional[int] = None
    daily_digest_schedule_time: str = "09:00"
    daily_digest_last_run: Optional[str] = None

    # Timezone Settings
    server_timezone: Optional[str] = "UTC"
    server_tz_name: str = "UTC"
    server_tz_offset_minutes: int = 0

    # The port the syslog listener uses inside the container, for UDP and TCP (SYSLOG_PORT). The
    # host port mapped to it is not known here.
    syslog_port: int = 1514
    # The syslog TLS listener's port while it listens (SYSLOG_TLS_CERT_FILE and SYSLOG_TLS_KEY_FILE set
    # and loaded), otherwise null
    syslog_tls_port: Optional[int] = None

    @model_validator(mode="after")
    def clamp_retention_days(self) -> "SettingsResponse":
        if "retention_days" in self.env_overrides:
            self.retention_days = self.max_retention_days
        elif self.retention_days > self.max_retention_days:
            self.retention_days = self.max_retention_days
        elif self.retention_days < 1:
            self.retention_days = 1
        return self


def _known_provider_id(value: str) -> str:
    """The registry id for a provider name in any case; ValueError (422) for an unknown one."""
    provider_id = value.strip().lower()
    if provider_id not in AI_PROVIDERS:
        known = ", ".join(AI_PROVIDERS)
        raise ValueError(f"Unknown AI provider '{value.strip()}'. Known providers: {known}.")
    return provider_id


class SettingsUpdateRequest(BaseModel):
    """
    Payload for updating runtime settings. A setting an environment variable sets (listed in
    SettingsResponse.env_overrides) cannot be changed here: a different value gets 409 Conflict,
    and the variable's own value is accepted and not stored.
    """
    ai_enabled: Optional[bool] = None
    ai_provider: Optional[str] = None
    ai_model: Optional[str] = None
    ai_api_key: Optional[str] = None
    ai_base_url: Optional[str] = None
    ai_system_prompt: Optional[str] = None
    ai_providers_config: Optional[dict[str, AiProviderConfig]] = None
    retention_days: Optional[int] = Field(
        None,
        description=(
            "Log retention period in days (1 to MAX_RETENTION_DAYS, default 14)."
        ),
    )
    internal_log_level: Optional[str] = Field(
        None,
        description="Internal application log capture level (DEBUG, INFO, WARNING, ERROR, CRITICAL, DISABLED).",
    )
    check_for_updates: Optional[bool] = Field(
        None,
        description="Whether to check GHCR periodically for new stable releases.",
    )
    show_severity_rewrite_markers: Optional[bool] = Field(
        None,
        description="Whether to show corner markers on Console severity badges rewritten by a severity rule.",
    )
    backup_before_migration: Optional[bool] = Field(
        None,
        description="Back up the database before an upgrade changes its schema.",
    )
    maintenance_until: Optional[str] = Field(
        None,
        description="Global alert maintenance window end time (ISO 8601 datetime string or null/empty to clear).",
    )

    # Advanced System Settings
    ai_timeout: Optional[float] = Field(
        None,
        description="AI completion request timeout in seconds (above 0, at most 3600).",
    )
    app_url: Optional[str] = Field(
        None,
        description="Public instance URL used for Single Sign-On redirect URIs, alert notification links and MCP URLs (root HTTP/HTTPS URL or empty).",
    )
    allow_private_notification_targets: Optional[bool] = Field(
        None,
        description="Whether notification channels are permitted to target private LAN endpoints.",
    )
    trusted_proxies: Optional[str] = Field(
        None,
        description="Comma-separated trusted reverse proxy IP addresses or CIDR ranges.",
    )
    trust_docker_proxies: Optional[bool] = Field(
        None,
        description="Whether to trust Docker bridge networks (172.16.0.0/12) as reverse proxies.",
    )
    cookie_secure: Optional[bool] = Field(
        None,
        description="Force the Secure attribute on HTTP session cookies.",
    )
    syslog_max_tcp_connections: Optional[int] = Field(
        None,
        description="Maximum concurrent Syslog TCP connections allowed (integer >= 1).",
    )
    syslog_max_tcp_connections_per_ip: Optional[int] = Field(
        None,
        ge=1,
        description="Maximum concurrent Syslog TCP connections allowed from one source IP (integer >= 1).",
    )
    syslog_tcp_inactivity_timeout: Optional[float] = Field(
        None,
        description="Syslog TCP client inactivity timeout in seconds (0 to 86400, 0 disables).",
    )
    enable_mcp: Optional[bool] = Field(
        None,
        description="Enable Model Context Protocol (MCP) server integration.",
    )
    # Single sign-on (Settings > Security)
    oidc_enabled: Optional[bool] = None
    oidc_issuer_url: Optional[str] = Field(None, max_length=2000)
    oidc_client_id: Optional[str] = Field(None, max_length=500)
    oidc_client_secret: Optional[str] = Field(
        None, max_length=2000, description="Sent back as the masked value to keep the stored secret; empty clears it."
    )
    oidc_scopes: Optional[str] = Field(None, max_length=500)
    oidc_provider_name: Optional[str] = Field(None, max_length=100)
    oidc_allowed_groups: Optional[str] = Field(None, max_length=2000)
    oidc_groups_claim: Optional[str] = Field(None, max_length=200)
    oidc_disable_password_login: Optional[bool] = None
    oidc_auto_redirect: Optional[bool] = None
    daily_digest_enabled: Optional[bool] = Field(
        None,
        description="Enable automated 24-hour daily digest notification.",
    )
    daily_digest_channel_id: Optional[int] = Field(
        None,
        description="Target notification channel ID for daily digest (null sends to all enabled channels).",
    )
    daily_digest_schedule_time: Optional[str] = Field(
        None,
        description="Local time of day (HH:MM) to dispatch the daily digest.",
    )

    @field_validator("daily_digest_schedule_time")
    @classmethod
    def validate_daily_digest_schedule_time(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v_clean = v.strip()
            parts = v_clean.split(":")
            if len(parts) != 2:
                raise ValueError("daily_digest_schedule_time must be in HH:MM format")
            try:
                hour = int(parts[0])
                minute = int(parts[1])
            except ValueError:
                raise ValueError("daily_digest_schedule_time must contain numeric hour and minute")
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                raise ValueError("daily_digest_schedule_time hour must be 00-23 and minute 00-59")
            return f"{hour:02d}:{minute:02d}"
        return v

    @field_validator("ai_base_url")
    @classmethod
    def validate_ai_base_url(cls, v: Optional[str]) -> Optional[str]:
        return AiProviderConfig.validate_ai_base_url(v)

    @field_validator("ai_provider")
    @classmethod
    def validate_ai_provider(cls, v: Optional[str]) -> Optional[str]:
        """A known provider id, stored in lower case. An empty value keeps the saved provider."""
        if not v:
            return v
        return _known_provider_id(v)

    @field_validator("ai_providers_config")
    @classmethod
    def validate_ai_providers_config(
        cls, v: Optional[dict[str, AiProviderConfig]]
    ) -> Optional[dict[str, AiProviderConfig]]:
        """Settings per known provider id, keyed in lower case. Empty keys are ignored."""
        if v is None:
            return v
        return {_known_provider_id(k): cfg for k, cfg in v.items() if k.strip()}

    @field_validator("retention_days")
    @classmethod
    def validate_retention_days(cls, v: Optional[int]) -> Optional[int]:
        if v is not None:
            if v < 1:
                raise ValueError("Retention days must be at least 1")
            # While MAX_RETENTION_DAYS sets retention, a different value is a 409 from the lock check
            # (save_settings), not a range error here.
            max_days = get_max_retention_days()
            if v > max_days and not is_max_retention_days_overridden():
                raise ValueError(f"Retention days must be between 1 and {max_days}")
        return v

    @field_validator("internal_log_level")
    @classmethod
    def validate_internal_log_level(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v_clean = v.strip().upper()
            from app.core.config import VALID_LOG_LEVELS, to_canonical_log_level_name
            if v_clean not in VALID_LOG_LEVELS:
                valid_keys = ", ".join(sorted(VALID_LOG_LEVELS.keys()))
                raise ValueError(f"Invalid internal_log_level '{v}'. Must be one of: {valid_keys}")
            return to_canonical_log_level_name(v_clean)
        return v

    @field_validator("ai_timeout")
    @classmethod
    def validate_ai_timeout(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and not (math.isfinite(v) and 0.0 < v <= AI_TIMEOUT_MAX):
            raise ValueError(f"ai_timeout must be greater than 0 and at most {AI_TIMEOUT_MAX:g} seconds")
        return v

    @field_validator(
        "oidc_issuer_url", "oidc_client_id", "oidc_scopes", "oidc_provider_name", "oidc_allowed_groups",
        "oidc_groups_claim",
    )
    @classmethod
    def validate_oidc_text(cls, v: Optional[str], info) -> Optional[str]:
        if v is None:
            return v
        clean = v.strip()
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in clean):
            raise ValueError(f"{info.field_name} must be one line of text")
        if not clean:
            return ""
        from app.core.oidc import groups_problem, issuer_problem
        problem = None
        if info.field_name == "oidc_issuer_url":
            problem = issuer_problem(clean)
        elif info.field_name == "oidc_allowed_groups":
            problem = groups_problem(clean)
        if problem:
            raise ValueError(problem)
        return clean

    @field_validator("app_url")
    @classmethod
    def validate_app_url(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            clean = v.strip()
            if not clean:
                return ""
            from urllib.parse import urlparse
            parsed = urlparse(clean)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError("app_url must be a valid HTTP or HTTPS URL or empty")
            return clean.rstrip("/")
        return v

    @field_validator("trusted_proxies")
    @classmethod
    def validate_trusted_proxies(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            clean = v.strip()
            if not clean:
                return ""
            for part in clean.split(","):
                part_clean = part.strip()
                if not part_clean:
                    continue
                if part_clean.startswith("[") and "]" in part_clean:
                    bracket_end = part_clean.find("]")
                    prefix = part_clean[1:bracket_end]
                    remainder = part_clean[bracket_end + 1:]
                    part_clean = prefix + remainder
                try:
                    ipaddress.ip_network(part_clean, strict=False)
                except ValueError:
                    raise ValueError(f"Invalid IP address or CIDR range in trusted_proxies: '{part.strip()}'")
            return clean
        return v

    @field_validator("syslog_max_tcp_connections")
    @classmethod
    def validate_syslog_max_tcp_connections(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and v < 1:
            raise ValueError("syslog_max_tcp_connections must be an integer greater than or equal to 1")
        return v

    @field_validator("syslog_tcp_inactivity_timeout")
    @classmethod
    def validate_syslog_tcp_inactivity_timeout(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and not (math.isfinite(v) and 0.0 <= v <= SYSLOG_TCP_INACTIVITY_TIMEOUT_MAX):
            raise ValueError(
                f"syslog_tcp_inactivity_timeout must be 0 to {SYSLOG_TCP_INACTIVITY_TIMEOUT_MAX:g} seconds (0 disables it)"
            )
        return v


SettingsUpdate = SettingsUpdateRequest



# ---------------------------------------------------------------------------
# Host Aliases Models
# ---------------------------------------------------------------------------

# At most this many addresses per syslog host alias
HOST_ALIAS_MAX_ADDRESSES = 32
HOST_ALIAS_MAX_PAYLOAD_ADDRESSES = 4096
# At most this many client certificate names per syslog host alias
HOST_ALIAS_MAX_CERTIFICATES = 32
# Longest client certificate name (a DNS name is at most 253 characters)
CERTIFICATE_NAME_MAX = 253


def normalize_certificate_name(value: str) -> str:
    """A client certificate name as stored: trimmed, one line of printable characters."""
    name = value.strip()
    if not name:
        raise ValueError("A certificate name cannot be blank.")
    if len(name) > CERTIFICATE_NAME_MAX:
        raise ValueError(f"A certificate name has at most {CERTIFICATE_NAME_MAX} characters.")
    if not name.isprintable():
        raise ValueError("A certificate name cannot hold control characters.")
    return name


def normalize_alias_address(value: str) -> str:
    """An alias address in the form syslog peers arrive in (IPv6 compressed, lower case), or 'docker'."""
    clean = value.strip()
    if clean.lower() == "docker":
        return "docker"
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        raise ValueError(f"'{clean}' is not an IPv4 or IPv6 address.")
    # The lookup compares text, so the address is stored the way peers arrive. The IPv6 sockets
    # take IPv6 only, so an IPv4 sender always arrives as IPv4, never as ::ffff:a.b.c.d
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    return str(addr)


class HostAliasCreate(BaseModel):
    """
    Payload for saving a syslog host alias: its name, notes and every address and client
    certificate name it names (at least one of either). With id, the host is changed and keeps
    exactly these; without, a host of that name (letter case ignored) gets these added, or a new
    host is made.
    """
    id: Optional[int] = Field(None, description="The host to change; omit to add one, or to add addresses to the host of that name.")
    alias: str = Field(..., min_length=1, max_length=255, description="Human-readable host name")
    notes: Optional[str] = None
    ips: list[str] = Field(
        # Far above the 32 checked when saving (hosts the v6 migration joined may hold more), to bound the work
        default_factory=list, max_length=HOST_ALIAS_MAX_PAYLOAD_ADDRESSES,
        description=(
            f"IPv4 or IPv6 addresses, or 'docker' (the local Docker host, on its own). A host may have "
            f"up to {HOST_ALIAS_MAX_ADDRESSES}; one already over that may keep them, but gain none."
        ),
    )
    certificate_names: list[str] = Field(
        default_factory=list, max_length=HOST_ALIAS_MAX_CERTIFICATES,
        description=(
            "Names of client certificates (the first subjectAltName DNS name, else the subject CN) whose "
            "senders over mutual TLS this host is, from any address. Letter case is ignored."
        ),
    )

    @field_validator("alias")
    @classmethod
    def validate_alias(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("The alias needs a name.")
        return v.strip()

    @field_validator("ips")
    @classmethod
    def validate_ips(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(normalize_alias_address(raw) for raw in v))

    @field_validator("certificate_names")
    @classmethod
    def validate_certificate_names(cls, v: list[str]) -> list[str]:
        clean: list[str] = []
        for raw in v:
            name = normalize_certificate_name(raw)
            if name.lower() not in (c.lower() for c in clean):
                clean.append(name)
        return clean

    @model_validator(mode="after")
    def needs_an_address_or_certificate(self) -> "HostAliasCreate":
        if not self.ips and not self.certificate_names:
            raise ValueError("Give the alias at least one address or certificate name.")
        return self


class HostAliasAddress(BaseModel):
    """One address a syslog host alias names."""
    ip: str
    created_at: str
    last_seen: Optional[str] = Field(
        None, description="When the address last sent a log (ISO 8601, UTC); null when it has not since schema 4."
    )


class HostAliasCertificate(BaseModel):
    """One client certificate name a syslog host alias names."""
    name: str
    last_seen: Optional[str] = Field(
        None,
        description=(
            "When a sender with this certificate last sent a log, from any address (ISO 8601, UTC); "
            "null when none has since LogShed 2.0.0."
        ),
    )


class HostAliasResponse(BaseModel):
    """
    A syslog host alias: its name and notes, the addresses it names (oldest first) and the
    client certificate names it names (oldest first, as names in certificate_names and with
    their Last seen in certificates).
    """
    id: int
    alias: str
    notes: Optional[str] = None
    created_at: str
    addresses: list[HostAliasAddress]
    certificate_names: list[str] = []
    certificates: list[HostAliasCertificate] = []
    last_seen: Optional[str] = Field(
        None, description="When any of its addresses or certificate names last sent a log (ISO 8601, UTC)."
    )


class SourceCount(BaseModel):
    """A host or app and how many logs it sent in the window."""
    name: str
    count: int


class TopSourcesResponse(BaseModel):
    """The hosts and apps with the most logs in the 24 whole hours up to as_of."""
    as_of: Optional[str] = Field(None, description="When the figures were worked out (ISO 8601, UTC); null until the first time after start-up.")
    since: Optional[str] = Field(None, description="The start of the window (ISO 8601, UTC, on the hour), by each log's own time.")
    total: int = 0
    hosts: list[SourceCount] = []
    apps: list[SourceCount] = []

class InsightDay(BaseModel):
    """One day (server time zone) and its logs by severity."""
    day: str = Field(..., description="The day (YYYY-MM-DD) in the server's time zone.")
    by_severity: list[int] = Field(..., description="Logs with severity 0 (emergency) to 7 (debug), 8 counts.")


class InsightDayFile(BaseModel):
    """One day file and its size on disk."""
    day: str = Field(..., description="The day file's UTC day (YYYY-MM-DD).")
    state: str
    logs: int
    size_bytes: int


class InsightSeriesDay(BaseModel):
    """One day of a top-five series: a count per name, and the rest."""
    day: str
    counts: list[int] = Field(..., description="One count per name, in the order of names.")
    other: int = Field(..., description="Logs from every name not in the top five.")


class InsightSeries(BaseModel):
    """The five names with the most logs over the period, per day."""
    names: list[str]
    days: list[InsightSeriesDay]


class InsightProblemDay(BaseModel):
    """One day of errors and warnings per host."""
    day: str
    errors: list[int] = Field(..., description="Logs with severity 0 to 3, one count per name.")
    warnings: list[int] = Field(..., description="Logs with severity 4, one count per name.")


class InsightHostProblems(BaseModel):
    """The five hosts with the most errors and warnings over the period, per day."""
    names: list[str]
    days: list[InsightProblemDay]


class InsightDropRule(BaseModel):
    id: int
    name: str


class InsightDrops(BaseModel):
    """The five drop rules that dropped most, per UTC day."""
    rules: list[InsightDropRule]
    days: list[InsightSeriesDay] = Field(..., description="UTC days; counts in the order of rules, other for the other rules.")


class StorageInsightsResponse(BaseModel):
    """The Storage page's Insights: what the stored logs are, day by day, over the retention period."""
    as_of: str = Field(..., description="When the figures were worked out (ISO 8601, UTC); they are reused for up to 5 minutes.")
    timezone: Optional[str] = Field(None, description="The server's time zone name, in which days and hours are counted.")
    days: list[InsightDay] = Field(..., description="Every day from the first with logs (from the local day before the oldest day file's) to today, oldest first.")
    day_files: list[InsightDayFile] = Field(..., description="Every day file, oldest first.")
    hosts: InsightSeries
    apps: InsightSeries
    host_problems: InsightHostProblems
    busy_hours: list[list[int]] = Field(..., description="Logs per hour of the week: 7 rows (Monday first) of 24 hours.")
    drops: InsightDrops
    earlier_logs: int = Field(0, description="Logs whose own time is before the first day in `days` (the local day before the oldest day file's), left out of the per-day series.")


class SelfReportedHost(BaseModel):
    """An address with no alias whose logs are shown by a host name it reported for itself."""
    ip: str
    names: list[str] = Field(description="The names it reported, the most recently seen first.")
    last_seen: Optional[str] = Field(None, description="When the address last sent a log (ISO 8601, UTC).")


class SelfReportedHostsResponse(BaseModel):
    """The addresses shown by a self-reported name, the most recently seen first."""
    hosts: list[SelfReportedHost]
    truncated: bool = Field(description="True when more addresses than the limit reported a name.")
    limit: int

# ---------------------------------------------------------------------------
# System, Health & Storage Models
# ---------------------------------------------------------------------------

class UpgradeStatus(BaseModel):
    """Where a database upgrade is (status upgrading) or where it stopped (status migration_failed)."""
    stage: str = Field(description=(
        "backup, migrate or starting while upgrading; backup or migration after a failure; choose, converting, "
        "deleting, shrinking or starting at the screen for logs from before 1.4.0."
    ))
    done: Optional[int] = Field(None, description="Bytes backed up, steps finished, or logs converted.")
    total: Optional[int] = Field(None, description="Bytes to back up, steps in all, or logs to convert.")
    from_schema: int
    target_schema: int
    # What users read instead of the schema numbers: "1.3.x" (null for a schema this release does not know), "1.4.0"
    from_release: Optional[str] = None
    target_release: Optional[str] = None
    failed_at: Optional[str] = None


class SyslogTLSStatus(BaseModel):
    """The syslog over TLS listener: its port, its certificate's expiry and its last failure."""
    port: Optional[int] = Field(None, description="The port it listens on; null while it is off")
    not_after: Optional[str] = Field(
        None, description="When the certificate in use expires (UTC); null before a certificate has loaded"
    )
    warn_from: Optional[str] = Field(
        None,
        description="When its expiry warning starts (UTC): 14 days before it expires, or a third of its "
        "lifetime before when that is shorter; null with not_after",
    )
    error: Optional[str] = Field(
        None, description="Why it last failed to start or to load renewed files; null after a good start or reload"
    )
    error_stage: Optional[Literal["load", "listen", "reload"]] = Field(
        None,
        description="load: the files could not be loaded at start; listen: its port could not be opened; "
        "reload: renewed files could not be loaded, so the previous certificate is still in use",
    )
    error_at: Optional[str] = Field(None, description="When that failure happened (UTC)")


class HealthResponse(BaseModel):
    """Container and ingestion health status."""
    status: str
    # Present while status is "upgrading", "migration_failed" or "legacy_logs" (all answer HTTP 200)
    upgrade: Optional[UpgradeStatus] = None
    db: Optional[str] = None
    queue_depth: Optional[int] = None
    dropped_logs: Optional[int] = None
    ingest_rate: Optional[float] = None
    # UDP datagrams the kernel dropped (receive buffer full) since syslog started; None when unknown
    udp_receive_errors: Optional[int] = None
    # Event loop wake-up lag over the last 60 s (latest, 95th percentile, maximum); None before the first sample
    loop_lag_ms: Optional[float] = None
    loop_lag_p95_ms: Optional[float] = None
    loop_lag_max_ms: Optional[float] = None
    # Syslog over TLS; null when its certificate variables are not set
    syslog_tls: Optional[SyslogTLSStatus] = None


class StorageMetricItem(BaseModel):
    """Storage metrics snapshot."""
    recorded_at: str
    db_size_bytes: int
    disk_free_bytes: int
    disk_total_bytes: int
    total_logs_count: int


class LogFileItem(BaseModel):
    """One place logs are stored: a day file."""
    day: str = Field(description="The UTC day ('YYYY-MM-DD') whose logs the file holds")
    file_name: str
    state: str = Field(description="'open' (today's, or still being indexed) or 'sealed'")
    logs: int
    size_bytes: Optional[int] = Field(None, description="File size with its WAL")
    expires_at: Optional[str] = Field(
        None,
        description="UTC time from which retention deletes the file (its whole day older than the retention)",
    )


class StorageOverviewResponse(BaseModel):
    """Storage overview with current metrics and history."""
    db_size_bytes: int = Field(description="logs.db and every day file, with their WAL and shared-memory files")
    disk_free_bytes: int
    disk_total_bytes: int
    total_logs_count: int
    main_db_size_bytes: int = 0
    day_files_size_bytes: int = 0
    log_files: list[LogFileItem] = []
    retention_days: Optional[int] = None
    backups_size_bytes: int = 0
    backups_count: int = 0
    history: list[StorageMetricItem]


class PruneResponse(BaseModel):
    """Response returned after manual retention prune."""
    status: str = "ok"
    deleted_logs: int
    deleted_metrics: int
    deleted_history: int
    deleted_ai_audit: int
    metrics: StorageMetricItem


class PrunePreviewResponse(BaseModel):
    """Read-only counts of what a prune with the given retention would delete right now."""
    retention_days: int
    cutoff: str
    logs: int
    history_alerts: int
    history_on_demand: int
    history_digests: int
    history_maintenance: int
    history_total: int
    metrics: int
    ai_audit: int
    total: int
    last_cleanup_at: Optional[str] = None
    next_cleanup_at: Optional[str] = None


class VacuumResponse(BaseModel):
    """Response returned after database vacuum compaction."""
    status: str = "ok"
    previous_size_bytes: int
    new_size_bytes: int
    reclaimed_bytes: int
    metrics: StorageMetricItem


class VersionResponse(BaseModel):
    """Application version and GHCR update availability."""
    current_version: str
    latest_version: Optional[str] = None
    update_available: bool = False
    check_enabled: bool = True
    checked_at: Optional[float] = None
    repo_deprecated: bool = False




# ---------------------------------------------------------------------------
# AI Models
# ---------------------------------------------------------------------------

# Free-text limits well above real use: the editable prompt holds at most 100,000 characters of log
# text (MAX_LOG_TEXT_CHARS in services/ai_engine.py) plus the template and the user context.
AI_USER_CONTEXT_MAX_CHARS = 20_000
AI_PROMPT_OVERRIDE_MAX_CHARS = 200_000


class AiPreviewRequest(BaseModel):
    """Payload for generating redacted AI prompt preview."""
    log_ids: list[int] = Field(..., min_length=1, max_length=200)
    user_context: Optional[str] = Field(None, max_length=AI_USER_CONTEXT_MAX_CHARS)
    prompt_override: Optional[str] = Field(None, max_length=AI_PROMPT_OVERRIDE_MAX_CHARS)
    client_timezone: Optional[str] = None
    client_utc_offset_minutes: Optional[int] = None


class AiPreviewResponse(BaseModel):
    """Preview of redacted prompt and token estimate."""
    redacted_prompt: str
    estimated_tokens: int
    provider: str
    model: str
    log_count: int
    source_alias: str
    app_name: str
    system_prompt: str = ""
    ai_enabled: bool = True
    has_ai_api_key: bool = True


class AiDiagnosisRequest(BaseModel):
    """Payload for triggering on-demand AI diagnosis."""
    log_ids: list[int] = Field(..., min_length=1, max_length=200)
    user_context: Optional[str] = Field(None, max_length=AI_USER_CONTEXT_MAX_CHARS)
    prompt_override: Optional[str] = Field(None, max_length=AI_PROMPT_OVERRIDE_MAX_CHARS)
    system_prompt_override: Optional[str] = Field(None, max_length=AI_PROMPT_OVERRIDE_MAX_CHARS)
    provider: Optional[str] = None
    model: Optional[str] = None
    client_timezone: Optional[str] = None
    client_utc_offset_minutes: Optional[int] = None


class AiDiagnosisResponse(BaseModel):
    """Structured root-cause diagnosis returned from LLM."""
    summary: str
    root_cause: str
    remediation: str
    model_used: str
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_thoughts: int = 0
    tokens_used: int
    audit_id: Optional[int] = None



class AiModelInfo(BaseModel):
    """Information regarding an available model discovered from a provider."""
    id: str
    name: str
    description: Optional[str] = None
    # Reported by OpenRouter only: the model has an end date
    is_deprecated: bool = False


class AiModelsResponse(BaseModel):
    """Response payload containing available models for a provider."""
    provider: str
    models: list[AiModelInfo] = Field(default_factory=list)
    has_api_key: bool = True
    cached_at: Optional[str] = None
    is_live: bool = True
    error: Optional[str] = None


class AiModelRefreshRequest(BaseModel):
    """Optional request payload for testing or refreshing models with a new API key."""
    api_key: Optional[str] = None
    base_url: Optional[str] = None

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, v: Optional[str]) -> Optional[str]:
        return AiProviderConfig.validate_ai_base_url(v)


class AiConversationMessage(BaseModel):
    """A single question or reply in an AI follow-up conversation thread."""
    id: int
    role: str
    content: str
    tokens_used: int = 0
    model: str
    created_at: str


class AiConversationHistoryResponse(BaseModel):
    """Follow-up conversation thread for an AI analysis."""
    audit_id: int
    messages: list[AiConversationMessage] = Field(default_factory=list)
    turn_count: int
    max_turns: int


class AiFollowUpRequest(BaseModel):
    """Payload for asking a follow-up question about an AI analysis."""
    message: str = Field(..., min_length=1, max_length=2000)
    provider: Optional[str] = Field(None, max_length=64)
    model: Optional[str] = Field(None, max_length=255)

    @field_validator("message", mode="before")
    @classmethod
    def strip_message(cls, v: Any) -> Any:
        return v.strip() if isinstance(v, str) else v

    @field_validator("provider", "model", mode="before")
    @classmethod
    def blank_override_to_none(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip() or None
        return v


class AiFollowUpResponse(BaseModel):
    """Model reply to a follow-up question, with token usage and turn counters."""
    message: AiConversationMessage
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_thoughts: int = 0
    tokens_used: int = 0
    model_used: str
    turn_count: int
    max_turns: int


# ---------------------------------------------------------------------------
# Drop Rules Models
# ---------------------------------------------------------------------------

# The longest log pattern a drop rule keeps (a miner template is the first 2,000 characters of a line)
PATTERN_TEMPLATE_MAX_LENGTH = 2000


class DropRuleCreate(BaseModel):
    """Payload for creating an ingestion drop rule."""
    name: Optional[str] = Field(None, max_length=100, description="Friendly drop rule name")
    source_pattern: Optional[str] = Field(
        None,
        max_length=255,
        description="Comma-separated host IP or alias patterns (each supports wildcards); any one must match",
    )
    app_pattern: Optional[str] = Field(
        None,
        max_length=255,
        description="Comma-separated container or application patterns (each supports wildcards); any one must match",
    )
    message_pattern: Optional[str] = Field("*", max_length=1000, description="Substring, wildcard, or regular expression match pattern")
    is_regex: bool = Field(False, description="Whether message_pattern should be evaluated as a regular expression")
    is_enabled: bool = Field(True, description="Whether the rule is active")
    severity_threshold: Optional[int] = Field(None, ge=0, le=7, description="Drop logs at or below this severity level (0-7, null matches any)")
    pattern_template: Optional[str] = Field(
        None,
        max_length=PATTERN_TEMPLATE_MAX_LENGTH,
        description="The log pattern a regular expression rule was made from (shown instead of the expression); only with is_regex",
    )


class DropRuleUpdate(BaseModel):
    """Payload for updating an ingestion drop rule."""
    name: Optional[str] = Field(None, max_length=100, description="Friendly drop rule name")
    source_pattern: Optional[str] = Field(None, max_length=255, description="Comma-separated host IP or alias patterns")
    app_pattern: Optional[str] = Field(None, max_length=255, description="Comma-separated container or application patterns")
    message_pattern: Optional[str] = Field(None, max_length=1000)
    is_regex: Optional[bool] = None
    is_enabled: Optional[bool] = None
    severity_threshold: Optional[int] = Field(None, ge=0, le=7)
    reset_counter: Optional[bool] = None
    pattern_template: Optional[str] = Field(
        None,
        max_length=PATTERN_TEMPLATE_MAX_LENGTH,
        description="Null or empty clears it; a new message_pattern or is_regex clears it too, unless one is sent with it",
    )


class RuleReorderRequest(BaseModel):
    """Payload specifying the complete ordered list of rule IDs."""
    rule_ids: list[int]


class NewerPattern(BaseModel):
    """The pattern that new logs of an old pattern count in, since LogShed stores their lines differently."""
    id: int
    template: str
    sample_message: str
    # The words the old template has before the newer one's ("[info]"), or empty when more than the start changed
    removed: str = ""
    # Whether it also covers lines the old pattern did not, apart from the level
    wider: bool = False


class DropRuleResponse(BaseModel):
    """Drop rule response representation."""
    id: int
    name: Optional[str] = None
    source_pattern: Optional[str] = None
    app_pattern: Optional[str] = None
    message_pattern: str
    is_regex: bool = False
    is_enabled: bool = True
    severity_threshold: Optional[int] = None
    dropped_count: int = 0
    display_order: int = 0
    created_at: str
    pattern_template: Optional[str] = None
    # Set when the rule can match no new log, because its pattern's lines are now stored without
    # their level: the pattern they count in, and an enabled rule that already drops that one
    newer_pattern: Optional[NewerPattern] = None
    newer_pattern_rule_id: Optional[int] = None


class DropRuleTestRequest(BaseModel):
    """Payload for testing candidate drop rule patterns against sample log data."""
    source_pattern: Optional[str] = Field(None, max_length=255)
    app_pattern: Optional[str] = Field(None, max_length=255)
    message_pattern: Optional[str] = Field("*", max_length=1000)
    is_regex: bool = Field(False)
    severity_threshold: Optional[int] = Field(None, ge=0, le=7)
    sample_message: str = Field(..., description="Sample message payload to test against")
    sample_source: Optional[str] = Field(None, description="Sample host alias or IP")
    sample_app: Optional[str] = Field(None, description="Sample application or container name")
    sample_severity: Optional[int] = Field(None, ge=0, le=7)


class DropRuleTestResponse(BaseModel):
    """Result of testing a drop rule pattern."""
    matched: bool
    error: Optional[str] = None


class DropRulePreviewRequest(BaseModel):
    """A drop rule's criteria, to count the stored logs of the last 24 hours it would have dropped."""
    source_pattern: Optional[str] = Field(None, max_length=255)
    app_pattern: Optional[str] = Field(None, max_length=255)
    message_pattern: Optional[str] = Field("*", max_length=1000)
    is_regex: bool = Field(False)
    severity_threshold: Optional[int] = Field(None, ge=0, le=7)


class RulePreviewResponse(BaseModel):
    """How many stored logs of the last 24 hours a rule would have matched, newest first."""
    matched: int = Field(0, description="Logs the rule matched among those checked")
    checked: int = Field(0, description="Logs checked")
    complete: bool = Field(True, description="Every stored log of the window was checked")
    stopped_by: Optional[Literal["rows", "time"]] = Field(
        None, description="Why the check stopped before the window's oldest log: the row cap or the time cap"
    )
    row_cap: int = Field(0, description="Most logs one check reads")
    window_start: str = Field("", description="Start of the window (UTC, ISO 8601)")
    oldest_checked: Optional[str] = Field(None, description="Time of the oldest log checked (UTC, ISO 8601)")
    pattern_timeouts: int = Field(0, description="Logs on which the pattern hit its per-match timeout (counted as no match, not logged)")
    examples: list[LogEntry] = Field(default_factory=list, description="The newest matches, at most five")
    error: Optional[str] = Field(None, description="Why the pattern cannot be checked; nothing was read")


class DropPresetResponse(BaseModel):
    """Predefined log drop rule preset."""
    id: str
    name: str
    # Groups the preset in the presets dialog; custom presets without one are shown as "Other"
    category: Optional[str] = None
    description: str
    source_pattern: Optional[str] = None
    app_pattern: Optional[str] = None
    message_pattern: str
    is_regex: bool = False
    severity_threshold: Optional[int] = None
    is_custom: bool = False


class DropRuleExportItem(BaseModel):
    """Exportable drop rule definition."""
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    source_pattern: Optional[str] = None
    app_pattern: Optional[str] = None
    message_pattern: str = "*"
    is_regex: bool = False
    is_enabled: bool = True
    severity_threshold: Optional[int] = None
    display_order: int = 0
    pattern_template: Optional[str] = None


class DropRuleExportBundle(BaseModel):
    """Bundle containing multiple exported drop rules."""
    version: str = "1"
    exported_at: str
    drop_rules: list[DropRuleExportItem]


class DropRuleExportSingle(BaseModel):
    """Export container for a single drop rule."""
    version: str = "1"
    exported_at: str
    drop_rule: DropRuleExportItem


class DropRuleImportResponse(BaseModel):
    """Outcome summary for imported drop rules."""
    imported: int
    skipped: int
    errors: list[str] = Field(default_factory=list)


class SeverityRuleCreate(BaseModel):
    """Payload for creating a severity rule."""
    name: Optional[str] = Field(None, max_length=100, description="Friendly severity rule name")
    source_pattern: Optional[str] = Field(
        None, max_length=255, description="Comma-separated host IP or alias patterns (each supports wildcards); any one must match"
    )
    app_pattern: Optional[str] = Field(
        None, max_length=255, description="Comma-separated container or application patterns (each supports wildcards); any one must match"
    )
    message_pattern: Optional[str] = Field("*", max_length=1000, description="Substring, wildcard, or regular expression match pattern")
    is_regex: bool = Field(False, description="Whether message_pattern is a regular expression")
    sent_severity: Optional[int] = Field(None, ge=0, le=7, description="Match only lines sent with this severity (null matches any)")
    new_severity: int = Field(..., ge=0, le=7, description="The severity a matching line is stored with")
    is_enabled: bool = Field(True, description="Whether the rule is active")


class SeverityRuleUpdate(BaseModel):
    """Payload for updating a severity rule; a field present as null or empty clears it, an absent one is kept."""
    name: Optional[str] = Field(None, max_length=100)
    source_pattern: Optional[str] = Field(None, max_length=255)
    app_pattern: Optional[str] = Field(None, max_length=255)
    message_pattern: Optional[str] = Field(None, max_length=1000)
    is_regex: Optional[bool] = None
    sent_severity: Optional[int] = Field(None, ge=0, le=7)
    new_severity: Optional[int] = Field(None, ge=0, le=7)
    is_enabled: Optional[bool] = None
    reset_counter: Optional[bool] = None


class SeverityRuleResponse(BaseModel):
    """Severity rule response representation."""
    id: int
    name: str
    source_pattern: Optional[str] = None
    app_pattern: Optional[str] = None
    message_pattern: str
    is_regex: bool = False
    sent_severity: Optional[int] = None
    new_severity: int
    is_enabled: bool = True
    changed_count: int = Field(0, description="Lines whose severity the rule changed")
    display_order: int = 0
    created_at: str


class SeverityRulePreviewRequest(BaseModel):
    """A severity rule's criteria, to count the stored logs of the last 24 hours it would have matched."""
    source_pattern: Optional[str] = Field(None, max_length=255)
    app_pattern: Optional[str] = Field(None, max_length=255)
    message_pattern: Optional[str] = Field("*", max_length=1000)
    is_regex: bool = Field(False)
    sent_severity: Optional[int] = Field(None, ge=0, le=7)


class SeverityRuleMatchRequest(BaseModel):
    """A stored line, to find the enabled severity rule that gave it its stored severity."""
    source_alias: Optional[str] = Field(None, max_length=255)
    source_ip: Optional[str] = Field(None, max_length=255)
    app_name: Optional[str] = Field(None, max_length=255)
    message: str = Field("", max_length=65536)
    sent_severity: int = Field(..., ge=0, le=7)
    severity: int = Field(..., ge=0, le=7)


class SeverityRuleMatchResponse(BaseModel):
    """The enabled severity rule that gives the line its stored severity, or nulls when none does."""
    rule_id: Optional[int] = None
    rule_name: Optional[str] = None


class SeverityRuleExportItem(BaseModel):
    """Exportable severity rule definition."""
    model_config = ConfigDict(extra="ignore")
    name: Optional[str] = None
    source_pattern: Optional[str] = None
    app_pattern: Optional[str] = None
    message_pattern: str = "*"
    is_regex: bool = False
    sent_severity: Optional[int] = None
    new_severity: int = Field(..., ge=0, le=7)
    is_enabled: bool = True
    display_order: int = 0


class SeverityRuleExportBundle(BaseModel):
    """Bundle containing exported severity rules."""
    version: str = "1"
    exported_at: str
    severity_rules: list[SeverityRuleExportItem]


class SeverityRuleExportSingle(BaseModel):
    """Export container for a single severity rule."""
    version: str = "1"
    exported_at: str
    severity_rule: SeverityRuleExportItem



# ---------------------------------------------------------------------------
# Saved Views Models
# ---------------------------------------------------------------------------

def _strip_saved_view_name(v: Any) -> Any:
    """Trim a saved view name before its 1 to 100 character limit is checked."""
    return v.strip() if isinstance(v, str) else v


class SavedViewCreate(BaseModel):
    """Payload for creating a saved search/filter view."""
    name: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="Human-readable view name, unique ignoring case (trimmed before the length check)",
    )
    query_params: dict[str, Any] = Field(..., description="JSON search and filter parameter dictionary")
    is_pinned: bool = Field(False, description="Whether the view is pinned as a quick chip")

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, v: Any) -> Any:
        return _strip_saved_view_name(v)


class SavedViewUpdate(BaseModel):
    """Payload for modifying a saved view."""
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    query_params: Optional[dict[str, Any]] = None
    is_pinned: Optional[bool] = None

    @field_validator("name", mode="before")
    @classmethod
    def strip_name(cls, v: Any) -> Any:
        return _strip_saved_view_name(v)


class SavedViewResponse(BaseModel):
    """Saved view representation."""
    id: int
    name: str
    query_params: dict[str, Any]
    is_pinned: bool = False
    created_at: str


# ---------------------------------------------------------------------------
# Notification Channel Models
# ---------------------------------------------------------------------------

class NotificationChannelCreate(BaseModel):
    """Payload for creating a new notification channel."""
    name: str = Field(..., min_length=1, max_length=100, description="Friendly channel name")
    url: str = Field(..., min_length=5, max_length=2000, description="Apprise-compatible notification target URL")
    is_enabled: bool = Field(True, description="Whether the channel is active")


class NotificationChannelUpdate(BaseModel):
    """Payload for updating an existing notification channel."""
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    url: Optional[str] = Field(None, min_length=5, max_length=2000)
    is_enabled: Optional[bool] = None


class NotificationChannelResponse(BaseModel):
    """Masked representation of a notification channel."""
    id: int
    name: str
    url: str
    is_enabled: bool
    created_at: str
    updated_at: str


class NotificationTestRequest(BaseModel):
    """Payload for testing an existing channel or a raw URL before saving."""
    channel_id: Optional[int] = Field(None, description="Existing channel ID to test")
    url: Optional[str] = Field(None, description="Raw candidate URL to test before creating")


class NotificationTestResponse(BaseModel):
    """Result of testing a notification target."""
    success: bool
    message: str


class DailyDigestRunResponse(BaseModel):
    """Result of running or testing the 24-hour daily digest."""
    status: str = "ok"
    history_id: Optional[int] = None
    total_logs: int = 0
    error_count: int = 0
    # Hosts (or Docker apps) that logged, quiet sources, new error patterns and alert firings in the window
    sources: int = 0
    quiet_sources: int = 0
    new_error_patterns: int = 0
    alerts_fired: int = 0
    storage_delta: str = "0 B"
    channel_id: Optional[int] = None
    notification_sent: bool = False
    triggered_at: Optional[str] = None


# ---------------------------------------------------------------------------
# Alert Rules, Presets & History Models
# ---------------------------------------------------------------------------

AlertRuleType = Literal["threshold", "pattern", "rate", "silence", "new_pattern"]

# Window limits: a quiet-source (silence) rule waits minutes to days, the others count logs in up to a day
MAX_ALERT_WINDOW_SECONDS = 86400
SILENCE_MIN_WINDOW_SECONDS = 300
SILENCE_MAX_WINDOW_SECONDS = 7 * 86400
_RULE_TYPE_HELP = (
    "Rule type: threshold, pattern, rate, silence (no logs from the hosts and apps for window_seconds), "
    "or new_pattern (a log pattern first seen on any host, from the hosts and apps, at or above the severity)"
)


def alert_window_error(rule_type: str, window_seconds: int) -> Optional[str]:
    """Why a rule of this type cannot have this window, or None when it can."""
    if rule_type == "silence":
        if not SILENCE_MIN_WINDOW_SECONDS <= window_seconds <= SILENCE_MAX_WINDOW_SECONDS:
            return "A quiet-source rule's window must be between 5 minutes and 7 days."
    elif window_seconds > MAX_ALERT_WINDOW_SECONDS:
        return "The window must be at most 86400 seconds (one day)."
    return None


def silence_app_error(rule_type: str, filter_app: Optional[str]) -> Optional[str]:
    """A quiet-source rule names apps exactly (no last-seen time is kept per wildcard)."""
    if rule_type == "silence" and filter_app and any(c in filter_app for c in "*?"):
        return "A quiet-source rule names apps exactly, without * or ?."
    return None


AlertGroupBy = Literal["host", "app", "host_app"]


class AlertRuleCreate(BaseModel):
    """Payload for creating a new alert rule."""
    name: str = Field(..., min_length=1, max_length=100, description="Friendly alert rule name")
    rule_type: AlertRuleType = Field("threshold", description=_RULE_TYPE_HELP)
    channel_id: Optional[int] = Field(
        None, description="Target notification channel ID (null dispatches to all enabled channels); ignored when notify is false"
    )
    filter_app: Optional[str] = Field(None, max_length=100, description="Optional application or container filter")
    filter_host: Optional[str] = Field(
        None, max_length=255, description="Optional comma-separated host name or IP patterns (wildcards * and ?)"
    )
    filter_severity: Optional[int] = Field(None, ge=0, le=7, description="Maximum severity threshold (0-7, lower is more critical)")
    match_pattern: Optional[str] = Field(None, max_length=1000, description="Regex or keyword pattern to match against log messages")
    is_regex: Optional[bool] = Field(
        None,
        description="Whether match_pattern is a regular expression (else case-insensitive plain text); "
        "left out, LogShed decides from the pattern as before 1.4.0",
    )
    threshold_count: int = Field(1, ge=1, le=100000, description="Occurrences or logs/sec needed within window to trigger")
    window_seconds: int = Field(
        60, ge=1, le=SILENCE_MAX_WINDOW_SECONDS,
        description="Sliding window duration in seconds (silence: how long without logs, 300 to 604800; others: at most 86400)",
    )
    cooldown_seconds: int = Field(300, ge=5, le=86400, description="Cooldown dampening duration in seconds")
    ai_enrichment: bool = Field(False, description="Whether to enrich incident alerts with LLM root-cause analysis")
    is_enabled: bool = Field(True, description="Whether the rule is actively evaluated")
    notify_recovery: bool = Field(
        True, description="Silence rules: also notify when logs arrive again from a source reported quiet"
    )
    group_by: Optional[AlertGroupBy] = Field(
        None,
        description="Threshold rules: count matches separately per host, per app, or per host and app (null counts all together)",
    )
    notify: bool = Field(
        True, description="Whether a firing sends a notification; false only records it in History (channel_id is then stored as null)"
    )

    @model_validator(mode="after")
    def _check_type_limits(self):
        error = alert_window_error(self.rule_type, self.window_seconds) or silence_app_error(self.rule_type, self.filter_app)
        if error:
            raise ValueError(error)
        return self


class AlertRuleUpdate(BaseModel):
    """Payload for updating an existing alert rule."""
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    rule_type: Optional[AlertRuleType] = Field(None, description=_RULE_TYPE_HELP)
    channel_id: Optional[int] = None
    filter_app: Optional[str] = Field(None, max_length=100)
    filter_host: Optional[str] = Field(None, max_length=255)
    filter_severity: Optional[int] = Field(None, ge=0, le=7)
    match_pattern: Optional[str] = Field(None, max_length=1000)
    is_regex: Optional[bool] = None
    threshold_count: Optional[int] = Field(None, ge=1, le=100000)
    window_seconds: Optional[int] = Field(None, ge=1, le=SILENCE_MAX_WINDOW_SECONDS)
    cooldown_seconds: Optional[int] = Field(None, ge=5, le=86400)
    ai_enrichment: Optional[bool] = None
    is_enabled: Optional[bool] = None
    notify_recovery: Optional[bool] = None
    group_by: Optional[AlertGroupBy] = None
    notify: Optional[bool] = Field(None, description="Whether a firing sends a notification; false only records it in History")
    reset_cooldown: Optional[bool] = Field(False, description="Clear active cooldown suppression immediately")


class AlertRuleResponse(BaseModel):
    """Representation of an alert rule."""
    id: int
    name: str
    rule_type: str
    channel_id: Optional[int] = None
    filter_app: Optional[str] = None
    filter_host: Optional[str] = None
    filter_severity: Optional[int] = None
    match_pattern: Optional[str] = None
    is_regex: bool = False
    threshold_count: int = 1
    window_seconds: int = 60
    cooldown_seconds: int = 300
    ai_enrichment: bool = False
    is_enabled: bool = True
    notify_recovery: bool = True
    group_by: Optional[AlertGroupBy] = None
    notify: bool = True
    trigger_count: int = 0
    display_order: int = 0
    last_triggered_at: Optional[str] = None
    suppress_until: Optional[str] = None
    created_at: str


class AlertTestRequest(BaseModel):
    """Payload for testing an alert rule pattern against sample input."""
    rule_type: str = "threshold"
    filter_app: Optional[str] = None
    filter_host: Optional[str] = None
    filter_severity: Optional[int] = None
    match_pattern: Optional[str] = None
    is_regex: Optional[bool] = None
    sample_message: str = Field(..., description="Sample message text to test")
    sample_app: Optional[str] = Field(None, description="Sample app name")
    sample_host: Optional[str] = Field(None, description="Sample host name or IP address")
    sample_severity: Optional[int] = Field(6, description="Sample severity (0-7)")


class AlertPreviewRequest(BaseModel):
    """An alert rule's filters and pattern, to count the stored logs of the last 24 hours it would have matched."""
    filter_app: Optional[str] = Field(None, max_length=100)
    filter_host: Optional[str] = Field(None, max_length=255)
    filter_severity: Optional[int] = Field(None, ge=0, le=7)
    match_pattern: Optional[str] = Field(None, max_length=1000)
    is_regex: Optional[bool] = None


class SilencePreviewRequest(BaseModel):
    """A quiet-source rule's hosts, apps and window, to list the sources it would watch."""
    filter_app: Optional[str] = Field(None, max_length=100)
    filter_host: Optional[str] = Field(None, max_length=255)
    window_seconds: int = Field(1800, ge=SILENCE_MIN_WINDOW_SECONDS, le=SILENCE_MAX_WINDOW_SECONDS)


class SilencePreviewSource(BaseModel):
    """A source a quiet-source rule would watch, and when it last sent a log."""
    name: str
    kind: Literal["alias", "docker", "address", "app"]
    app: Optional[str] = None
    # ISO 8601 UTC; None when it has sent nothing LogShed knows of
    last_seen: Optional[str] = None
    # Quiet longer than the window already: a new rule watches it only from its next log. None for
    # an app with no time yet (times are kept only for apps an enabled rule names), which is
    # likewise watched from its next log
    quiet: Optional[bool] = None


class SilencePreviewResponse(BaseModel):
    sources: list[SilencePreviewSource]


class AlertTestResponse(BaseModel):
    """Result of testing an alert rule pattern."""
    matched: bool
    extracted_ip: Optional[str] = None
    error: Optional[str] = None


class AlertPresetResponse(BaseModel):
    """Predefined alert preset."""
    id: str
    name: str
    # Groups the preset in the presets dialog; custom presets without one are shown as "Other"
    category: Optional[str] = None
    description: str
    rule_type: str
    filter_app: Optional[str] = None
    filter_host: Optional[str] = None
    filter_severity: Optional[int] = None
    match_pattern: Optional[str] = None
    is_regex: bool = False
    threshold_count: int = 1
    window_seconds: int = 60
    cooldown_seconds: int = 300
    ai_enrichment: bool = True
    notify_recovery: bool = True
    group_by: Optional[AlertGroupBy] = None
    is_custom: bool = False


class AlertRuleExportItem(BaseModel):
    """Exportable alert rule definition."""
    model_config = ConfigDict(extra="ignore")
    name: str
    rule_type: str = "threshold"
    filter_app: Optional[str] = None
    filter_host: Optional[str] = None
    filter_severity: Optional[int] = None
    match_pattern: Optional[str] = None
    is_regex: bool = False
    threshold_count: int = 1
    window_seconds: int = 60
    cooldown_seconds: int = 300
    ai_enrichment: bool = False
    is_enabled: bool = True
    notify_recovery: bool = True
    group_by: Optional[AlertGroupBy] = None
    notify: bool = True
    display_order: int = 0


class AlertRuleExportBundle(BaseModel):
    """Bundle containing multiple exported alert rules."""
    version: str = "1"
    exported_at: str
    alert_rules: list[AlertRuleExportItem]


class AlertRuleExportSingle(BaseModel):
    """Export container for a single alert rule."""
    version: str = "1"
    exported_at: str
    alert_rule: AlertRuleExportItem


class AlertRuleImportResponse(BaseModel):
    """Outcome summary for imported alert rules."""
    imported: int
    skipped: int
    errors: list[str] = Field(default_factory=list)


class AlertPresetInstallRequest(BaseModel):
    """Payload for installing a security preset."""
    channel_id: Optional[int] = Field(None, description="Target notification channel ID (null dispatches to all enabled channels)")
    notify: bool = Field(True, description="Whether the installed rule sends notifications; false only records to History")


class AlertHistoryItem(BaseModel):
    """Alert firing or analysis event record."""
    id: int
    rule_id: Optional[int] = None
    rule_name: str
    channel_id: Optional[int] = None
    trigger_count: int = 1
    sample_log: Optional[str] = None
    sample_log_id: Optional[int] = Field(None, description="Id of the log that triggered a rule alert (it may have been pruned or deleted since)")
    incident_summary: Optional[str] = None
    ai_enrichment: bool = False
    ai_model: Optional[str] = None
    ai_audit_id: Optional[int] = None
    triggered_at: str
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    tokens_thoughts: Optional[int] = None
    tokens_used: Optional[int] = None
    prompt_sent: Optional[str] = None
    system_prompt: Optional[str] = None
    response_text: Optional[str] = None
    source_alias: Optional[str] = None
    app_name: Optional[str] = None
    trigger_host: Optional[str] = None
    trigger_app: Optional[str] = None
    user_context: Optional[str] = None
    maintenance_session_id: Optional[str] = None
    maintenance_type: Optional[str] = None
    # A quiet-source rule's rows: "silence" (sources went quiet; no triggering log) or "recovery"
    # (logs arrive again); None for every other row
    event: Optional[Literal["silence", "recovery"]] = None
    maintenance_started_at: Optional[str] = None
    maintenance_ended_at: Optional[str] = None
    maintenance_end_reason: Optional[str] = None
    maintenance_trigger: Optional[str] = None
    maintenance_target_app: Optional[str] = None
    maintenance_target_host: Optional[str] = None
    maintenance_dropped_count: Optional[int] = None


class AlertHistoryListResponse(BaseModel):
    """Paginated list of historical alert firing events."""
    items: list[AlertHistoryItem]
    total: int
    limit: int
    offset: int


class AlertHistoryRetryRequest(BaseModel):
    """Optional provider and model overrides when retrying a failed AI alert analysis."""
    provider: Optional[str] = Field(None, max_length=64)
    model: Optional[str] = Field(None, max_length=255)

    @field_validator("provider", "model", mode="before")
    @classmethod
    def blank_override_to_none(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip() or None
        return v


class AlertHistoryRetryResponse(BaseModel):
    """Result of retrying a failed AI analysis on an alert history record."""
    item: AlertHistoryItem
    logs_found: int
    logs_expected: int


MaintenanceLogHandling = Literal["silence_alerts", "drop_errors"]


def _normalize_maintenance_log_handling(value: str, label: str = "log_handling") -> str:
    """Accept 'silence_alerts' and deprecated 'drop_errors', always applying 'silence_alerts'."""
    if value not in ("silence_alerts", "drop_errors"):
        raise ValueError(f"{label} must be either 'silence_alerts' or 'drop_errors'")
    return "silence_alerts"


def _blank_to_none(value: Optional[str]) -> Optional[str]:
    """A maintenance target as stored: trimmed, or None when empty."""
    if value is None:
        return None
    value = value.strip()
    return value or None


class MaintenanceWindowRequest(BaseModel):
    """Payload for starting a web UI maintenance session, or for ending every session."""
    until: Optional[str] = Field(None, description="End time in ISO 8601 format, or null to end every session.")
    log_handling: MaintenanceLogHandling = Field(
        "silence_alerts",
        description="'silence_alerts' (deprecated 'drop_errors' is accepted and applied as 'silence_alerts')",
    )
    target_app: Optional[str] = Field(
        None, max_length=255, description="Only this app (wildcards * and ?); with no target, every log"
    )
    target_host: Optional[str] = Field(
        None, max_length=255, description="Only this host name or IP (wildcards * and ?); with no target, every log"
    )

    @field_validator("log_handling")
    @classmethod
    def normalize_log_handling(cls, v: str) -> str:
        return _normalize_maintenance_log_handling(v)

    @field_validator("target_app", "target_host")
    @classmethod
    def blank_target_is_none(cls, v: Optional[str]) -> Optional[str]:
        return _blank_to_none(v)


class MaintenanceSessionExtendRequest(BaseModel):
    """Payload to move the end of one active maintenance session later."""
    minutes: int = Field(60, ge=1, le=1440, description="Minutes to add, from the current end or from now when later (1 - 1440)")


class MaintenanceSchedule(BaseModel):
    """Configuration for a recurring alert maintenance window schedule."""
    id: str = Field(default_factory=lambda: "")
    name: str = Field(..., min_length=1, max_length=100, description="Schedule name")
    enabled: bool = Field(True, description="Whether the schedule is enabled")
    recurrence: str = Field("weekly", description="daily, weekly, or monthly")
    start_time: str = Field("02:00", description="Start time in 24h HH:MM format")
    duration_minutes: int = Field(60, ge=1, le=1440, description="Duration in minutes (1 to 1440)")
    day_of_week: Optional[int] = Field(0, ge=0, le=6, description="0=Sunday, 1=Monday, ..., 6=Saturday")
    day_of_month: Optional[int] = Field(1, ge=1, le=31, description="Day of month 1 to 31")
    is_active: Optional[bool] = Field(False, description="Whether the schedule is active right now")
    next_run: Optional[str] = Field(None, description="ISO timestamp of next scheduled window start")
    # Schedules saved before 1.4.0 have neither: they silence every alert notification
    log_handling: str = Field(
        "silence_alerts",
        description="'silence_alerts' (deprecated 'drop_errors' is accepted and applied as 'silence_alerts')",
    )
    target_app: Optional[str] = Field(None, description="Only this app (wildcards * and ?)")
    target_host: Optional[str] = Field(None, description="Only this host name or IP (wildcards * and ?)")


_SCHEDULE_START_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class MaintenanceSchedulesUpdateRequest(BaseModel):
    """Payload for saving configured maintenance schedules."""
    schedules: list[MaintenanceSchedule]

    # Checked here rather than on MaintenanceSchedule, which also reads rows saved before this check:
    # one bad stored row must not stop the others from loading
    @field_validator("schedules")
    @classmethod
    def validate_start_times(cls, schedules: list[MaintenanceSchedule]) -> list[MaintenanceSchedule]:
        for schedule in schedules:
            if not _SCHEDULE_START_TIME.match(schedule.start_time):
                raise ValueError(
                    f"start_time of schedule '{schedule.name}' must be a 24-hour time HH:MM (00:00 to 23:59), "
                    f"not '{schedule.start_time}'"
                )
            schedule.log_handling = _normalize_maintenance_log_handling(
                schedule.log_handling, label=f"log_handling of schedule '{schedule.name}'"
            )
            schedule.target_app = _blank_to_none(schedule.target_app)
            schedule.target_host = _blank_to_none(schedule.target_host)
            for field, value in (("target_app", schedule.target_app), ("target_host", schedule.target_host)):
                if value is not None and len(value) > 255:
                    raise ValueError(f"{field} of schedule '{schedule.name}' is longer than 255 characters")
        return schedules


class MaintenanceSessionDetail(BaseModel):
    """Details of an active on-demand maintenance session."""
    session_id: str
    reason: Optional[str] = None
    log_handling: str = "silence_alerts"
    target_app: Optional[str] = None
    target_host: Optional[str] = None
    initiated_by: str
    expires_at: str


class MaintenanceWindowResponse(BaseModel):
    """Current status of the global alert maintenance window."""
    active: bool
    until: Optional[str] = None
    reason: Optional[str] = None
    schedule_name: Optional[str] = None
    on_demand_until: Optional[str] = None
    schedules: list[MaintenanceSchedule] = Field(default_factory=list)
    server_time: Optional[str] = None
    server_timezone: Optional[str] = None
    remaining_seconds: int = 0
    active_sessions_count: int = 0
    sessions: list[MaintenanceSessionDetail] = Field(default_factory=list)
    log_handling: str = "silence_alerts"
    silences_all_alerts: bool = Field(
        False,
        description="Whether a running window has no target, so every alert notification is held back; "
        "a window with a target keeps only its target's logs out of the alert rules",
    )


class ExternalMaintenanceEnableRequest(BaseModel):
    """Payload to start an on-demand external maintenance window."""
    duration_minutes: int = Field(..., ge=1, le=1440, description="Duration in minutes (1 - 1440)")
    reason: Optional[str] = Field(None, max_length=255, description="Reason for maintenance window")
    log_handling: str = Field(
        "silence_alerts",
        description="'silence_alerts' (deprecated 'drop_errors' is accepted and applied as 'silence_alerts')",
    )
    target_app: Optional[str] = Field(None, max_length=255, description="Optional application filter (wildcards * and ?)")
    target_host: Optional[str] = Field(None, max_length=255, description="Optional host filter (wildcards * and ?)")

    @field_validator("log_handling")
    @classmethod
    def validate_log_handling(cls, v: str) -> str:
        return _normalize_maintenance_log_handling(v)


class ExternalMaintenanceEnableResponse(BaseModel):
    """Response returned upon starting an on-demand maintenance session."""
    session_id: str
    active: bool
    until: str
    duration_minutes: int
    reason: Optional[str] = None
    log_handling: str = "silence_alerts"
    target_app: Optional[str] = None
    target_host: Optional[str] = None
    initiated_by: str
    server_time: str


class ExternalMaintenanceDisableRequest(BaseModel):
    """Optional payload to terminate a specific maintenance session."""
    session_id: Optional[str] = Field(None, description="Session ID to terminate, or omit to clear all")


class ExternalMaintenanceDisableResponse(BaseModel):
    """Response returned upon stopping maintenance window sessions."""
    active: bool
    terminated_sessions: int
    remaining_active_sessions: int
    server_time: str


class ExternalMaintenanceStatusResponse(BaseModel):
    """Response returned when querying external maintenance status."""
    active: bool
    until: Optional[str] = None
    remaining_seconds: int = 0
    log_handling: str = "silence_alerts"
    active_sessions_count: int = 0
    sessions: list[MaintenanceSessionDetail] = Field(default_factory=list)
    silences_all_alerts: bool = Field(
        False, description="Whether a running window has no target, so every alert notification is held back"
    )


# API Token Models
class ApiTokenListItem(BaseModel):
    """Metadata for an existing API token displayed in the management interface."""
    id: int
    name: str
    token_prefix: str
    scopes: list[str]
    created_at: str
    expires_at: Optional[str] = None
    last_used_at: Optional[str] = None
    created_by: Optional[str] = "admin"


class ApiTokenCreateRequest(BaseModel):
    """Payload to generate a new API token."""
    name: str = Field(..., min_length=1, max_length=100)
    scopes: list[str] = Field(default_factory=lambda: ["maintenance:write"])
    expires_days: Optional[int] = Field(None, ge=1, le=3650)

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        from app.core.api_tokens import validate_token_name

        return validate_token_name(v)

    @field_validator("scopes")
    @classmethod
    def validate_scopes(cls, v: list[str]) -> list[str]:
        from app.core.api_tokens import validate_token_scopes

        return validate_token_scopes(v)


class ApiTokenUpdateRequest(BaseModel):
    """Payload to rename an API token, change its scopes, or both. At least one field must be sent."""
    name: Optional[str] = Field(None, max_length=100)
    scopes: Optional[list[str]] = None

    @model_validator(mode="before")
    @classmethod
    def require_a_field(cls, data: Any) -> Any:
        if isinstance(data, dict):
            sent = [key for key in ("name", "scopes") if key in data]
            if not sent:
                raise ValueError("Send name, scopes or both.")
            null_fields = [key for key in sent if data[key] is None]
            if null_fields:
                raise ValueError(f"{' and '.join(null_fields)} may not be null.")
        return data

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        from app.core.api_tokens import validate_token_name

        return validate_token_name(v)

    @field_validator("scopes")
    @classmethod
    def validate_scopes(cls, v: list[str]) -> list[str]:
        from app.core.api_tokens import validate_token_scopes

        return validate_token_scopes(v)


class ApiTokenCreateResponse(BaseModel):
    """Response returned on API token creation containing the one-time raw secret."""
    token: ApiTokenListItem
    raw_token: str


class ApiTokenVerifyResponse(BaseModel):
    """Verification response returned to external Bearer token callers."""
    valid: bool
    name: str
    scopes: list[str]
    expires_at: Optional[str] = None


# System Telemetry & Metrics Models
class TopErrorEntity(BaseModel):
    name: str
    count: int


class TopErrorBreakdown(BaseModel):
    top_apps: list[TopErrorEntity] = Field(default_factory=list)
    top_hosts: list[TopErrorEntity] = Field(default_factory=list)


class SeverityCounts24h(BaseModel):
    """Rolling 24-hour log counts for each RFC 5424 severity from emergency (0) to warning (4)."""
    emergency: int = 0
    alert: int = 0
    critical: int = 0
    error: int = 0
    warning: int = 0


class SystemAlertState(BaseModel):
    active: bool
    recent_firing_count: int = 0
    last_triggered_at: Optional[str] = None
    last_rule_name: Optional[str] = None


class SystemMaintenanceMetrics(BaseModel):
    active: bool
    until: Optional[str] = None
    remaining_seconds: int = 0
    active_sessions_count: int = 0
    log_handling: str = "silence_alerts"


class SourceLastSeen(BaseModel):
    """A configured log source (a host alias or an enabled Docker host) and when it last sent a log."""
    name: str
    # "alias" (its addresses' and certificate names' logs of any kind but Docker) or "docker" (the
    # host's container logs)
    kind: Literal["alias", "docker"]
    # An alias's first address; "" for a host alias named by client certificate names only
    address: str
    # ISO 8601 UTC; None when the source has sent no log since LogShed 1.4.0
    last_seen: Optional[str] = None


class NewPatternBrief(BaseModel):
    """A new error pattern, its template redacted as text sent to an AI provider is."""
    app_name: str
    template: str
    # ISO 8601 UTC: the pattern's first log
    first_seen: str
    min_severity: int


class NewErrorPatterns(BaseModel):
    """Patterns first seen in the last 24 hours (on any host) with an error or worse log."""
    count: int
    # The newest first, at most 10; empty for a token without logs:read, since templates are log text
    patterns: list[NewPatternBrief] = Field(default_factory=list)


class QuietSource(BaseModel):
    """A source a quiet-source alert rule has reported quiet, and still is."""
    name: str
    # "alias", "docker", "address" (an address named in a rule that no alias covers) or "app"
    # (an app from any source, for a rule naming apps but no host)
    kind: Literal["alias", "docker", "address", "app"]
    # Set when the rule names apps: the app that went quiet on this source (or on any source)
    app: Optional[str] = None
    # ISO 8601 UTC; None when nothing was heard from it since LogShed started watching
    last_seen: Optional[str] = None
    rules: list[str] = Field(default_factory=list)


class LastBackup(BaseModel):
    """The newest database backup: when it was made and its size (the list itself is not exposed)."""
    created_at: str
    size_bytes: int


class SystemMetricsResponse(BaseModel):
    """Comprehensive system telemetry and performance metrics for external monitoring."""
    status: str = "ok"
    version: str
    instance_id: str
    server_name: str
    ingest_rate: float
    error_count_24h: int
    error_count_1h: int
    severity_counts_24h: SeverityCounts24h
    top_error_breakdown: TopErrorBreakdown
    alert_state: SystemAlertState
    queue_depth: int
    dropped_logs: int
    dropped_by_filter: int
    db_size_bytes: int
    db_size_mb: float
    total_logs_count: int
    disk_free_bytes: int
    disk_total_bytes: int
    disk_used_percent: float
    maintenance: SystemMaintenanceMetrics
    # UDP datagrams the kernel dropped (receive buffer full) since syslog started; None when unknown
    udp_receive_errors: Optional[int] = None
    # Event loop wake-up lag over the last 60 s, as on /api/health; None before the first sample
    loop_lag_ms: Optional[float] = None
    loop_lag_p95_ms: Optional[float] = None
    loop_lag_max_ms: Optional[float] = None
    # The configured sources and when each last sent a log
    sources: list[SourceLastSeen] = Field(default_factory=list)
    # The newest database backup; None when there is none
    last_backup: Optional[LastBackup] = None
    # Sources the enabled quiet-source alert rules have reported quiet; None when no such rule is enabled
    quiet_sources: Optional[list[QuietSource]] = None
    # New error patterns (first seen in the last 24 hours, after the miner's baseline and each app's
    # warm-up); None when the pattern tables are missing
    new_error_patterns: Optional[NewErrorPatterns] = None
    # Syslog over TLS, as on /api/health; None when its certificate variables are not set
    syslog_tls: Optional[SyslogTLSStatus] = None





class BackupItem(BaseModel):
    """One database backup archive in the backups folder."""
    filename: str
    kind: str = Field(description="pre-migration, manual or scheduled")
    # Only names made before 1.4.0 was released carry schema numbers; newer names carry versions
    schema_version: Optional[int] = None
    target_schema: Optional[int] = None
    from_release: Optional[str] = Field(None, description="The release upgraded from, as users read it (1.3.x); upgrade backups only.")
    release: Optional[str] = Field(None, description="The LogShed version that made it (1.4.0), or its release line (1.4.x) for an old name.")
    logs_included: bool = Field(True, description="False for a backup made without the logs (settings, rules and history only).")
    size_bytes: int
    created_at: str
    expires_at: Optional[str] = Field(None, description="Expiry time for manual and pre-migration backups; null for scheduled backups (kept by count).")
    days_until_expiry: Optional[int] = Field(None, description="Days left before expiry; null for scheduled backups (kept by count).")


class BackupScheduleResponse(BaseModel):
    """Scheduled database backup configuration and last run outcome."""
    enabled: bool = False
    frequency: Literal["daily", "weekly"] = "weekly"
    day_of_week: int = Field(0, ge=0, le=6, description="0 = Sunday through 6 = Saturday (used when frequency is weekly)")
    schedule_time: str = Field("03:00", description="24-hour local server time (HH:MM)")
    keep_count: int = Field(4, ge=1, le=30, description="Number of scheduled backups to keep")
    include_logs: bool = Field(False, description="When false, backs up settings, rules and history without stored logs")
    last_run: Optional[str] = None
    last_status: Optional[Literal["ok", "failed"]] = None
    last_error: Optional[str] = None
    last_filename: Optional[str] = None


class BackupScheduleUpdateRequest(BaseModel):
    """Update scheduled database backup configuration."""
    enabled: bool
    frequency: Literal["daily", "weekly"] = "weekly"
    day_of_week: int = Field(0, ge=0, le=6)
    schedule_time: str = Field("03:00", pattern=r"^([01]\d|2[0-3]):([0-5]\d)$")
    keep_count: int = Field(4, ge=1, le=30)
    include_logs: bool = False


class BackupListResponse(BaseModel):
    backups: list[BackupItem]
    total_size_bytes: int


class BackupJobResponse(BaseModel):
    """The web UI's backup job: idle, running, done or failed."""
    state: str
    stage: Optional[str] = Field(None, description="copying, then compressing")
    done: int = 0
    total: int = 0
    filename: Optional[str] = None
    size_bytes: Optional[int] = None
    error: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None


class RecoveryResponse(BaseModel):
    """What the recovery screen shows a signed-in admin after a failed upgrade."""
    status: str
    app_version: Optional[str] = None
    stage: Optional[str] = None
    from_schema: Optional[int] = None
    target_schema: Optional[int] = None
    current_schema: Optional[int] = None
    # The schemas as users read them: "1.3.x" (null for a schema this release does not know), and the version upgraded to
    from_release: Optional[str] = None
    target_release: Optional[str] = None
    current_release: Optional[str] = None
    failed_at: Optional[str] = None
    error: Optional[str] = None
    backup_filename: Optional[str] = None
    backup_available: bool = False
    disk_free_bytes: Optional[int] = None
    disk_total_bytes: Optional[int] = None
    database_size_bytes: Optional[int] = None
    backup_needed_bytes: Optional[int] = None
    backup_floor_bytes: Optional[int] = None
    # The Settings route is closed in recovery, so the screen shows times in this zone
    server_timezone: Optional[str] = None


class LegacyLogsResponse(BaseModel):
    """What the legacy logs screen shows a signed-in admin: the logs from before 1.4.0 and the space figures."""
    status: str
    # choose, converting, shrinking, deleting or starting (null when LogShed is not at the screen)
    stage: Optional[str] = None
    count: Optional[int] = None
    # The logs' own times (UTC ISO), and how many a stopped conversion copied already
    oldest: Optional[str] = None
    newest: Optional[str] = None
    converted: int = 0
    keep_needed_bytes: Optional[int] = None
    delete_needed_bytes: Optional[int] = None
    free_bytes: Optional[int] = None
    # Why the last Keep them or Delete them stopped (empty when none did)
    error: Optional[str] = None
    # The Settings route is closed at the screen, so it shows times in this zone
    server_timezone: Optional[str] = None
