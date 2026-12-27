import type * as G from './api/generated.ts';
import type { AiProviderId } from './utils/aiProviders.ts';

// The API's request and response shapes are generated from the backend's models (api/generated.ts,
// written by backend/tools/api_types.py). The names below are the ones the frontend uses; Narrow
// gives a field a narrower type than the backend's str where the backend only ever sends those
// values, and fails to compile when the field is gone or the narrow type no longer fits.
export type Narrow<T, N extends { [K in keyof N]: K extends keyof T ? T[K] : never }> = Omit<T, keyof N> & N;

export type LogEntry = Narrow<G.LogEntry, { source_kind?: 'syslog' | 'docker' | 'ingest' | 'internal' | null }>;

export type LogContextResponse = Narrow<
  G.LogContextResponse,
  { logs: LogEntry[]; target_log: LogEntry | null; before_logs: LogEntry[]; after_logs: LogEntry[] }
>;

export interface LogDeleteParams {
  log_ids?: number[];
  sources?: string[];
  apps?: string[];
  severity_max?: number;
  severities?: number[];
  from?: string;
  to?: string;
  query?: string;
  delete_all?: boolean;
}

export type LogDeleteResponse = G.LogDeleteResponse;

export type LogDeletePreviewResponse = G.LogDeletePreviewResponse;

export type LogDeletePreviewLogsResponse = Narrow<G.LogDeletePreviewLogsResponse, { logs: LogEntry[] }>;


export type HostAlias = G.HostAliasResponse;
export type HostAliasAddress = G.HostAliasAddress;

/** An address with no alias whose logs are shown by a host name it reported for itself. */
export type SelfReportedHost = G.SelfReportedHost;

export type SelfReportedHosts = G.SelfReportedHostsResponse;

export type SourceCount = G.SourceCount;

/** The top hosts and apps of the 24 whole hours up to as_of (null until the server first works them out). */
export type TopSources = G.TopSourcesResponse;
export type StorageInsights = G.StorageInsightsResponse;
export type InsightSeries = G.InsightSeries;

export type AiProviderConfig = G.AiProviderConfig;

export type SystemSettings = Narrow<G.SettingsResponse, { ai_provider: AiProviderId }>;

export type AppTab = 'stream' | 'storage' | 'rules' | 'settings';
export type SettingsSubTab = 'app' | 'sources' | 'tokens' | 'security' | 'advanced';

export type StorageMetricsSnapshot = G.StorageMetricItem;

/** One place logs are stored: a UTC day's file. */
export type LogFileItem = G.LogFileItem;

export type StorageMetricsResponse = G.StorageOverviewResponse;

/**
 * Where a database upgrade is (status "upgrading"), where it stopped (status "migration_failed"), or
 * what LogShed is doing with the logs from before 1.4.0 (status "legacy_logs").
 */
// backup, migrate or starting while upgrading; backup or migration after a failure; choose, converting,
// deleting, shrinking or starting at the legacy logs screen; empty before a stage is known
export type UpgradeStatus = Narrow<
  G.UpgradeStatus,
  {
    stage:
      | 'backup'
      | 'migrate'
      | 'starting'
      | 'migration'
      | 'choose'
      | 'converting'
      | 'deleting'
      | 'shrinking'
      | '';
  }
>;

export type HealthResponse = Narrow<G.HealthResponse, { upgrade?: UpgradeStatus | null }>;
export type SyslogTLSStatus = G.SyslogTLSStatus;

export type PruneResponse = G.PruneResponse;

export type PrunePreview = G.PrunePreviewResponse;


export type AiPreviewRequest = G.AiPreviewRequest;

export type AiPreviewResponse = G.AiPreviewResponse;

export interface AiDiagnosisStreamEvent {
  stage: 'init' | 'calling' | 'delta' | 'complete' | 'error';
  model?: string;
  message?: string;
  /** A chunk of the answer's text (`delta`) */
  content?: string;
  result?: AiDiagnosisResponse;
}

export type AiDiagnosisRequest = G.AiDiagnosisRequest;

export type AiDiagnosisResponse = G.AiDiagnosisResponse;

export type AiConversationMessage = Narrow<G.AiConversationMessage, { role: 'user' | 'assistant' }>;

export type AiConversationHistoryResponse = Narrow<G.AiConversationHistoryResponse, { messages: AiConversationMessage[] }>;

export type AiFollowUpRequest = G.AiFollowUpRequest;

export type AiFollowUpResponse = Narrow<G.AiFollowUpResponse, { message: AiConversationMessage }>;

export interface AiFollowUpStreamEvent {
  stage: 'init' | 'calling' | 'delta' | 'complete' | 'error';
  model?: string;
  message?: string;
  content?: string;
  result?: AiFollowUpResponse;
}

export type AuthStatusResponse = G.AuthStatusResponse;
export type OIDCStatus = G.OIDCStatus;

export interface LogFilterParams {
  query?: string;
  severity_max?: number;
  source?: string | string[];
  sources?: string[];
  app_name?: string | string[];
  apps?: string[];
  /** Hosts and apps left out: every log but theirs (Storage Insights' Other row, the "Not" chip). */
  exclude_sources?: string[];
  exclude_apps?: string[];
  from?: string;
  to?: string;
  pattern_id?: number;
  limit?: number;
  offset?: number;
  /** With pattern_id: the position a page starts after (the last response's next_before_ts and next_before_id). */
  before_ts?: string;
  before_id?: number;
}

export type PatternSummary = G.PatternSummary;
export type NewerPattern = G.NewerPattern;
export type PatternListResponse = G.PatternListResponse;
export type PatternDetailResponse = G.PatternDetailResponse;

export type LogFacetsResponse = G.LogFacetsResponse;

export type AiModelInfo = G.AiModelInfo;

export type AiModelsResponse = G.AiModelsResponse;

export type VersionInfo = G.VersionResponse;

export type DropRule = G.DropRuleResponse;

export type DropRuleCreate = G.DropRuleCreate;

export type DropRuleUpdate = G.DropRuleUpdate;

export type DropRuleTestRequest = G.DropRuleTestRequest;

export type DropRuleTestResponse = G.DropRuleTestResponse;

/** A rule that changes the severity a line was sent with before it is stored. */
export type SeverityRule = G.SeverityRuleResponse;

export type SeverityRuleCreate = G.SeverityRuleCreate;

export type SeverityRuleUpdate = G.SeverityRuleUpdate;

export type SeverityRulePreviewRequest = G.SeverityRulePreviewRequest;
export type SeverityRuleMatchRequest = G.SeverityRuleMatchRequest;
export type SeverityRuleMatchResponse = G.SeverityRuleMatchResponse;

/** How many stored logs of the last 24 hours a rule would have matched ("Check last 24h"). */
export type RulePreviewResponse = G.RulePreviewResponse;

export type AlertPreviewRequest = G.AlertPreviewRequest;

/** The sources a quiet-source (silence) rule would watch, with when each last sent a log. */
export type SilencePreviewRequest = G.SilencePreviewRequest;

export type SilencePreviewSource = G.SilencePreviewSource;

export type SilencePreviewResponse = G.SilencePreviewResponse;

export type DropRulePreviewRequest = G.DropRulePreviewRequest;

export type SavedView = G.SavedViewResponse;

export type SavedViewCreate = G.SavedViewCreate;

export type SavedViewUpdate = G.SavedViewUpdate;

export type NotificationChannel = G.NotificationChannelResponse;

export type NotificationChannelCreate = G.NotificationChannelCreate;

export type NotificationChannelUpdate = G.NotificationChannelUpdate;

export type NotificationTestRequest = G.NotificationTestRequest;

export type NotificationTestResponse = G.NotificationTestResponse;

export type DailyDigestRunResponse = G.DailyDigestRunResponse;

// Alert rule types accepted by the backend (create and update return 422 for anything else)
export type AlertRuleType = 'threshold' | 'pattern' | 'rate' | 'silence' | 'new_pattern';
export type AlertGroupBy = 'host' | 'app' | 'host_app';

export type AlertRule = Narrow<G.AlertRuleResponse, { rule_type: AlertRuleType }>;

export type AlertRuleCreate = G.AlertRuleCreate;

export type AlertRuleUpdate = G.AlertRuleUpdate;

export type AlertTestRequest = G.AlertTestRequest;

export type AlertTestResponse = G.AlertTestResponse;

export type AlertPreset = G.AlertPresetResponse;

export type DropPreset = G.DropPresetResponse;


export type AlertHistoryItem = G.AlertHistoryItem;

export type AlertHistoryResponse = G.AlertHistoryListResponse;

export type AlertHistoryRetryRequest = G.AlertHistoryRetryRequest;

export type AlertHistoryRetryResponse = G.AlertHistoryRetryResponse;

export type MaintenanceLogHandling = 'silence_alerts' | 'drop_errors';

export type MaintenanceSchedule = Narrow<G.MaintenanceSchedule, { recurrence: 'daily' | 'weekly' | 'monthly'; log_handling: MaintenanceLogHandling }>;

export type MaintenanceSessionDetail = G.MaintenanceSessionDetail;

export type MaintenanceWindowResponse = Narrow<G.MaintenanceWindowResponse, { schedules: MaintenanceSchedule[] }>;

export type ApiToken = G.ApiTokenListItem;

export type ApiTokenCreateRequest = G.ApiTokenCreateRequest;

export type ApiTokenUpdateRequest = G.ApiTokenUpdateRequest;

export type ApiTokenCreateResponse = G.ApiTokenCreateResponse;

export type DockerEndpoint = G.DockerEndpointResponse;

export type DockerEndpointCreate = G.DockerEndpointCreateRequest;

export type DockerEndpointUpdate = G.DockerEndpointUpdateRequest;

export type DockerEndpointTestRequest = G.DockerEndpointTestRequest;

export type DockerEndpointTestResult = G.DockerEndpointTestResponse;

export type BackupItem = Narrow<G.BackupItem, { kind: 'pre-migration' | 'manual' | 'scheduled' }>;

export type BackupListResponse = Narrow<G.BackupListResponse, { backups: BackupItem[] }>;

/** The web UI's backup job: a VACUUM INTO copy, then compression with byte progress. */
export type BackupJob = Narrow<G.BackupJobResponse, { state: 'idle' | 'running' | 'done' | 'failed'; stage: 'copying' | 'compressing' | null }>;

export type BackupSchedule = G.BackupScheduleResponse;

export type BackupScheduleUpdate = G.BackupScheduleUpdateRequest;

/** The failed upgrade the recovery screen describes (signed in only). */
export type RecoveryDetails = G.RecoveryResponse;

/** The logs from before 1.4.0 LogShed waits about (status "legacy_logs"). */
export type LegacyLogsDetails = G.LegacyLogsResponse;
