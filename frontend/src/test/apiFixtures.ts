// Complete API objects for tests. Each builder returns every field the server sends, with the
// backend model's default where it has one and a neutral value (null, empty, zero, false) where it
// has none, plus the fields a test passes. A field the backend adds,
// renames or retypes then fails `tsc` here once, rather than in each test that mocks a response.
import type {
  AiDiagnosisResponse, AiModelInfo, AiModelsResponse, AiPreviewResponse, AlertHistoryItem, AlertHistoryResponse, AlertPreset,
  AiConversationMessage, AlertRule, AuthStatusResponse, AlertTestResponse, LogContextResponse, NotificationChannel, ApiToken, ApiTokenCreateResponse, BackupItem, BackupJob, BackupSchedule, DailyDigestRunResponse, DockerEndpoint,
  DockerEndpointTestResult, DropPreset, DropRule, HealthResponse, SeverityRule, SyslogTLSStatus, HostAlias, LogEntry, LogFacetsResponse, MaintenanceSchedule,
  LegacyLogsDetails, MaintenanceSessionDetail, MaintenanceWindowResponse, PatternSummary, PrunePreview, RecoveryDetails, StorageInsights, StorageMetricsResponse, SystemSettings,
  UpgradeStatus, VersionInfo,
} from '../types.ts';
import type { UpdateSettingsResponse as SettingsUpdateResponse } from '../api/settings.ts';
import type { OIDCSettings } from '../api/generated.ts';
import type { LogListResult } from '../api/logs.ts';
import type { ConfigPlanItem } from '../api/config.ts';

export const makeSettingsUpdateResponse = (fields: Partial<SettingsUpdateResponse> = {}): SettingsUpdateResponse => ({
  status: 'ok', detail: null, ai_api_key_cleared: false, ai_api_key_cleared_providers: [],
  ...fields,
});

export const makePatternSummary = (fields: Partial<PatternSummary> = {}): PatternSummary => ({
  id: 1, app_name: '', template: '', sample_message: '', is_overflow: false, count: 0, total_count: 0, first_seen: '', last_seen: '', min_severity: 6, host_count: 0, hosts: [], sparkline: Array(24).fill(0), rewritten_from: [],
  ...fields,
});

export const makeAiModelInfo = (fields: Partial<AiModelInfo> = {}): AiModelInfo => ({
  id: '', name: '', description: null, is_deprecated: false,
  ...fields,
});

export const makeAlertHistoryItem = (fields: Partial<AlertHistoryItem> = {}): AlertHistoryItem => ({
  id: 1, rule_id: null, rule_name: '', channel_id: null, trigger_count: 1, sample_log: null, sample_log_id: null, incident_summary: null, ai_enrichment: false, ai_model: null, ai_audit_id: null, triggered_at: '', tokens_in: null, tokens_out: null, tokens_thoughts: null, tokens_used: null, prompt_sent: null, system_prompt: null, response_text: null, source_alias: null, app_name: null, trigger_host: null, trigger_app: null, user_context: null, maintenance_session_id: null, maintenance_type: null, maintenance_started_at: null, maintenance_ended_at: null, maintenance_end_reason: null, maintenance_trigger: null, maintenance_target_app: null, maintenance_target_host: null, maintenance_dropped_count: null, event: null,
  ...fields,
});

export const makeDropRule = (fields: Partial<DropRule> = {}): DropRule => ({
  id: 1, name: null, source_pattern: null, app_pattern: null, message_pattern: '', is_regex: false, is_enabled: true, severity_threshold: null, dropped_count: 0, display_order: 0, created_at: '', pattern_template: null,
  ...fields,
});

export const makeSeverityRule = (fields: Partial<SeverityRule> = {}): SeverityRule => ({
  id: 1, name: 'Rule', source_pattern: null, app_pattern: null, message_pattern: '*', is_regex: false, sent_severity: null, new_severity: 6,
  is_enabled: true, changed_count: 0, display_order: 0, created_at: '',
  ...fields,
});

export const makeAiPreviewResponse = (fields: Partial<AiPreviewResponse> = {}): AiPreviewResponse => ({
  redacted_prompt: '', estimated_tokens: 0, provider: '', model: '', log_count: 0, source_alias: '', app_name: '', system_prompt: '', ai_enabled: true, has_ai_api_key: true,
  ...fields,
});

export const makeDockerEndpoint = (fields: Partial<DockerEndpoint> = {}): DockerEndpoint => ({
  id: 1, name: '', url: '', source_alias: '', enabled: false, tls_enabled: false, ca_cert: null, client_cert: null, has_client_key: false, verify_hostname: true, exclude_containers: '', created_at: '', updated_at: '', is_connected: false, active_containers: 0, last_error: null, last_activity: null, latency_ms: null, last_seen: null, key_warnings: [],
  ...fields,
});

let nextHostAliasId = 1;

/**
 * A host alias; `ip` is a short way to give it one address (with the host's created_at and
 * last_seen). Each gets its own id unless one is given, and its certificate_names their
 * certificates entries (not seen) unless those are given.
 */
export const makeHostAlias = ({ ip, ...fields }: Partial<HostAlias> & { ip?: string } = {}): HostAlias => ({
  id: nextHostAliasId++, alias: '', notes: null, created_at: '', last_seen: null, certificate_names: [],
  addresses: ip === undefined ? [] : [{ ip, created_at: fields.created_at ?? '', last_seen: fields.last_seen ?? null }],
  certificates: (fields.certificate_names ?? []).map((name) => ({ name, last_seen: null })),
  ...fields,
});

export const makeMaintenanceSchedule = (fields: Partial<MaintenanceSchedule> = {}): MaintenanceSchedule => ({
  id: '', name: '', enabled: true, recurrence: 'weekly', start_time: '02:00', duration_minutes: 60, day_of_week: 0, day_of_month: 1, is_active: false, next_run: null, log_handling: 'silence_alerts', target_app: null, target_host: null,
  ...fields,
});

export const makeVersionInfo = (fields: Partial<VersionInfo> = {}): VersionInfo => ({
  current_version: '', latest_version: null, update_available: false, check_enabled: true, checked_at: null, repo_deprecated: false,
  ...fields,
});

export const makeMaintenanceWindowResponse = (fields: Partial<MaintenanceWindowResponse> = {}): MaintenanceWindowResponse => ({
  active: false, until: null, reason: null, schedule_name: null, on_demand_until: null, schedules: [], server_time: null, server_timezone: null, remaining_seconds: 0, active_sessions_count: 0, sessions: [], log_handling: 'silence_alerts', silences_all_alerts: false,
  ...fields,
});

export const makeDockerEndpointTestResult = (fields: Partial<DockerEndpointTestResult> = {}): DockerEndpointTestResult => ({
  success: false, version: null, latency_ms: null, error: null, key_warnings: [],
  ...fields,
});

export const makeAlertRule = (fields: Partial<AlertRule> = {}): AlertRule => ({
  id: 1, name: '', rule_type: 'threshold', channel_id: null, filter_app: null, filter_host: null, filter_severity: null, match_pattern: null, is_regex: false, threshold_count: 1, window_seconds: 60, cooldown_seconds: 300, ai_enrichment: false, is_enabled: true, notify_recovery: true, group_by: null, notify: true, trigger_count: 0, display_order: 0, last_triggered_at: null, suppress_until: null, created_at: '',
  ...fields,
});

export const makeAlertTestResponse = (fields: Partial<AlertTestResponse> = {}): AlertTestResponse => ({
  matched: false, extracted_ip: null, error: null,
  ...fields,
});

export const makeStorageMetricsResponse = (fields: Partial<StorageMetricsResponse> = {}): StorageMetricsResponse => ({
  db_size_bytes: 0, disk_free_bytes: 0, disk_total_bytes: 0, total_logs_count: 0, main_db_size_bytes: 0, day_files_size_bytes: 0, log_files: [], retention_days: null, backups_size_bytes: 0, backups_count: 0, history: [],
  ...fields,
});

export const makeStorageInsights = (fields: Partial<StorageInsights> = {}): StorageInsights => ({
  as_of: '2026-03-28T12:00:00+00:00', timezone: null, days: [], day_files: [], hosts: { names: [], days: [] }, apps: { names: [], days: [] },
  host_problems: { names: [], days: [] }, busy_hours: Array.from({ length: 7 }, () => Array(24).fill(0)), drops: { rules: [], days: [] }, earlier_logs: 0,
  ...fields,
});

export const makeAlertPreset = (fields: Partial<AlertPreset> = {}): AlertPreset => ({
  id: '', name: '', category: null, description: '', rule_type: 'threshold', filter_app: null, filter_host: null, filter_severity: null, match_pattern: null, is_regex: false, threshold_count: 1, window_seconds: 60, cooldown_seconds: 300, ai_enrichment: true, notify_recovery: true, group_by: null, is_custom: false,
  ...fields,
});

export const makeAlertHistoryResponse = (fields: Partial<AlertHistoryResponse> = {}): AlertHistoryResponse => ({
  items: [], total: 0, limit: 0, offset: 0,
  ...fields,
});

export const makeAiModelsResponse = (fields: Partial<AiModelsResponse> = {}): AiModelsResponse => ({
  provider: '', models: [], has_api_key: true, cached_at: null, is_live: true, error: null,
  ...fields,
});

export const makeOidcSettings = (fields: Partial<OIDCSettings> = {}): OIDCSettings => ({
  oidc_enabled: null, issuer_url: '', client_id: '', client_secret: '', scopes: '', provider_name: '', allowed_groups: '', groups_claim: '', disable_password_login: null, auto_redirect: null,
  env: { issuer_url: '', client_id: '', client_secret_set: false, scopes: '', provider_name: '', allowed_groups: '', groups_claim: '', disable_password_login: null, auto_redirect: null, ca_cert_file: '' },
  redirect_uri: '', enabled: false, problem: null, password_login: 'on', auto_redirect_active: false, password_switch_overridden: false, auto_redirect_overridden: false,
  ...fields,
});

export const makeSystemSettings = (fields: Partial<SystemSettings> = {}): SystemSettings => ({
  ai_enabled: false, ai_provider: 'gemini', ai_model: 'gemini-3.7-flash', ai_api_key: '', ai_base_url: null, ai_system_prompt: '', ai_providers_config: {}, retention_days: 14, max_retention_days: 30, retention_overridden: false, backup_before_migration: true, backup_before_migration_overridden: false, has_ai_api_key: false, internal_log_level: 'WARNING', check_for_updates: true, show_severity_rewrite_markers: true, maintenance_until: null, ai_timeout: 45.0, app_url: '', allow_private_notification_targets: true, trusted_proxies: '', trust_docker_proxies: false, cookie_secure: false, syslog_max_tcp_connections: 250, syslog_tcp_inactivity_timeout: 0.0, enable_mcp: false, daily_digest_enabled: false, daily_digest_channel_id: null, daily_digest_schedule_time: '09:00', daily_digest_last_run: null, server_timezone: 'UTC', server_tz_name: 'UTC', server_tz_offset_minutes: 0, syslog_port: 1514, syslog_tls_port: null, oidc: makeOidcSettings(),
  ...fields,
});

export const makeMaintenanceSessionDetail = (fields: Partial<MaintenanceSessionDetail> = {}): MaintenanceSessionDetail => ({
  session_id: '', reason: null, log_handling: 'silence_alerts', target_app: null, target_host: null, initiated_by: '', expires_at: '',
  ...fields,
});

export const makeLogFacetsResponse = (fields: Partial<LogFacetsResponse> = {}): LogFacetsResponse => ({
  sources: [], apps: [], host_to_apps: {}, app_to_hosts: {}, source_app_mapping: {}, truncated: false, limit: 0, former_docker_aliases: [], self_reported_sources: {},
  ...fields,
});

export const makeApiToken = (fields: Partial<ApiToken> = {}): ApiToken => ({
  id: 1, name: '', token_prefix: '', scopes: [], created_at: '', expires_at: null, last_used_at: null, created_by: 'admin',
  ...fields,
});

export const makeRecoveryDetails = (fields: Partial<RecoveryDetails> = {}): RecoveryDetails => ({
  status: 'ready', app_version: null, stage: null, from_schema: null, target_schema: null, current_schema: null, from_release: null, target_release: null, current_release: null, failed_at: null, error: null, backup_filename: null, backup_available: false, disk_free_bytes: null, disk_total_bytes: null, database_size_bytes: null, backup_needed_bytes: null, backup_floor_bytes: null, server_timezone: null,
  ...fields,
});

export const makeLegacyLogsDetails = (fields: Partial<LegacyLogsDetails> = {}): LegacyLogsDetails => ({
  status: 'ready', stage: null, count: null, oldest: null, newest: null, converted: 0, keep_needed_bytes: null, delete_needed_bytes: null, free_bytes: null, error: null, server_timezone: null,
  ...fields,
});

export const makePrunePreview = (fields: Partial<PrunePreview> = {}): PrunePreview => ({
  retention_days: 0, cutoff: '', logs: 0, history_alerts: 0, history_on_demand: 0, history_digests: 0, history_maintenance: 0, history_total: 0, metrics: 0, ai_audit: 0, total: 0, last_cleanup_at: null, next_cleanup_at: null,
  ...fields,
});

export const makeDropPreset = (fields: Partial<DropPreset> = {}): DropPreset => ({
  id: '', name: '', category: null, description: '', source_pattern: null, app_pattern: null, message_pattern: '', is_regex: false, severity_threshold: null, is_custom: false,
  ...fields,
});

export const makeDailyDigestRunResponse = (fields: Partial<DailyDigestRunResponse> = {}): DailyDigestRunResponse => ({
  status: 'ok', history_id: null, total_logs: 0, error_count: 0, sources: 0, quiet_sources: 0, new_error_patterns: 0, alerts_fired: 0, storage_delta: '0 B', channel_id: null, notification_sent: false, triggered_at: null,
  ...fields,
});

export const makeAiDiagnosisResponse = (fields: Partial<AiDiagnosisResponse> = {}): AiDiagnosisResponse => ({
  summary: '', root_cause: '', remediation: '', model_used: '', tokens_in: 0, tokens_out: 0, tokens_thoughts: 0, tokens_used: 0, audit_id: null,
  ...fields,
});

export const makeBackupJob = (fields: Partial<BackupJob> = {}): BackupJob => ({
  state: 'idle', stage: null, done: 0, total: 0, filename: null, size_bytes: null, error: null, started_at: null, finished_at: null,
  ...fields,
});

export const makeBackupItem = (fields: Partial<BackupItem> = {}): BackupItem => ({
  filename: '', kind: 'manual', schema_version: null, target_schema: null, from_release: null, release: null, logs_included: true, size_bytes: 0, created_at: '', expires_at: '', days_until_expiry: 0,
  ...fields,
});

export const makeBackupSchedule = (fields: Partial<BackupSchedule> = {}): BackupSchedule => ({
  enabled: false,
  frequency: 'weekly',
  day_of_week: 0,
  schedule_time: '03:00',
  keep_count: 4,
  include_logs: false,
  last_run: null,
  last_status: null,
  last_error: null,
  last_filename: null,
  ...fields,
});

export const makeApiTokenCreateResponse = (fields: Partial<ApiTokenCreateResponse> = {}): ApiTokenCreateResponse => ({
  token: makeApiToken(), raw_token: '',
  ...fields,
});

export const makeLogEntry = (fields: Partial<LogEntry> = {}): LogEntry => ({
  id: 1, timestamp: '', received_at: '', source_ip: '', source_alias: '', app_name: '', facility: 1, severity: 6, message: '',
  ...fields,
});

export const makeUpgradeStatus = (fields: Partial<UpgradeStatus> = {}): UpgradeStatus => ({
  stage: 'backup', from_schema: 0, target_schema: 0,
  ...fields,
});

export const makeHealthResponse = (fields: Partial<HealthResponse> = {}): HealthResponse => ({
  status: 'ok',
  ...fields,
});

export const makeSyslogTlsStatus = (fields: Partial<SyslogTLSStatus> = {}): SyslogTLSStatus => ({
  port: 6514, not_after: null, warn_from: null, error: null, error_stage: null, error_at: null,
  ...fields,
});

export const makeLogListResult = (fields: Partial<LogListResult> = {}): LogListResult => ({
  logs: [], total: 0, limit: 100, offset: 0, total_capped: false, query_fallback_reason: null,
  next_before_ts: null, next_before_id: null, pattern_scanned: null,
  ...fields,
});

export const makeLogContextResponse = (fields: Partial<LogContextResponse> = {}): LogContextResponse => ({
  target_id: 1, logs: [], target_log: null, before_logs: [], after_logs: [],
  ...fields,
});

export const makeConfigPlanItem = (fields: Partial<ConfigPlanItem> = {}): ConfigPlanItem => ({
  label: '', action: 'add', note: null,
  ...fields,
});

export const makeNotificationChannel = (fields: Partial<NotificationChannel> = {}): NotificationChannel => ({
  id: 1, name: '', url: '', is_enabled: true, created_at: '', updated_at: '',
  ...fields,
});

export const makeAiConversationMessage = (fields: Partial<AiConversationMessage> = {}): AiConversationMessage => ({
  id: 1, role: 'assistant', content: '', tokens_used: 0, model: '', created_at: '',
  ...fields,
});

export function makeAuthStatus(overrides: Partial<AuthStatusResponse> = {}): AuthStatusResponse {
  return {
    setup_required: false,
    authenticated: false,
    password_login_enabled: true,
    oidc: { enabled: false, provider_name: '', auto_redirect: false },
    ...overrides,
  };
}
