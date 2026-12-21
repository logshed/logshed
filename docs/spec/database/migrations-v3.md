# Schema migration v3 (LogShed 1.3.0)

Migration v3 constitutes the complete schema upgrade from LogShed v1.2.0 to v1.3.0, advancing the schema version to `PRAGMA user_version = 3;`:
- **Version Stamp:** `PRAGMA user_version = 3;`.
- **Display Order Columns:** Adds `display_order INTEGER NOT NULL DEFAULT 0` to both `drop_rules` and `alert_rules`.
- **Backfill Existing Rows:** Sets `display_order = id` for existing records in both tables where `display_order = 0`.
- **Composite Indexes:**
  ```sql
  CREATE INDEX IF NOT EXISTS idx_drop_rules_order ON drop_rules(is_enabled, display_order ASC, id ASC);
  CREATE INDEX IF NOT EXISTS idx_alert_rules_order ON alert_rules(is_enabled, display_order ASC, id ASC);
  ```
- **API Tokens Table:**
  ```sql
  CREATE TABLE IF NOT EXISTS api_tokens (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL,
      token_hash TEXT NOT NULL UNIQUE,
      token_prefix TEXT NOT NULL,
      scopes TEXT NOT NULL DEFAULT '["maintenance:write"]',
      created_at DATETIME NOT NULL,
      expires_at DATETIME,
      last_used_at DATETIME,
      created_by TEXT DEFAULT 'admin'
  );
  CREATE INDEX IF NOT EXISTS idx_api_tokens_expires ON api_tokens(expires_at);
  ```
- **Maintenance Sessions Table (Multi-Session Tracking):**
  ```sql
  CREATE TABLE IF NOT EXISTS maintenance_sessions (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL UNIQUE,
      token_id INTEGER REFERENCES api_tokens(id) ON DELETE SET NULL,
      initiated_by TEXT NOT NULL,
      reason TEXT,
      log_handling TEXT NOT NULL DEFAULT 'silence_alerts',
      target_app TEXT,
      target_host TEXT,
      created_at DATETIME NOT NULL,
      expires_at DATETIME NOT NULL,
      is_active INTEGER NOT NULL DEFAULT 1,
      ended_at DATETIME,          -- actual end: expires_at on expiry, termination time if ended early
      end_reason TEXT,            -- 'expired' | 'terminated' (NULL while running)
      dropped_count INTEGER NOT NULL DEFAULT 0,
      trigger_label TEXT          -- 'UI', 'MCP', or 'API - <token name>' (snapshot, survives token deletion)
  );
  CREATE INDEX IF NOT EXISTS idx_maint_sessions_active ON maintenance_sessions(is_active, expires_at);
  ```
- **Maintenance Audit History:** Each on-demand session (web UI, API token, MCP) writes one `alert_history` row (`rule_name = 'Maintenance Window'`, `maintenance_session_id` set, `triggered_at` = session start) when it starts. Start, end (or early-termination time), trigger, type and targets are read from the linked `maintenance_sessions` row at query time, so clearing alert history never removes the session audit data (the `dropped_count` column stays in the schema for pre-1.5.0 history rows and is always 0 for new sessions). Recurring schedules are not recorded. Sessions that pass their planned end are closed as `expired` by the 30-second `MaintenanceSweepWorker` (or lazily on status and history reads); early termination records `terminated`. Ended sessions older than the configured log retention, and their history rows, are pruned by the daily prune (see [Retention Pruning](retention.md#retention-pruning)); a running session is never pruned. At most 20 sessions can be active at once, and `target_app` and `target_host` are limited to 255 characters.
- **Recurring Schedule Evaluation:** Schedules are stored in `system_settings` (`maintenance_schedules`) and their `start_time` is a wall-clock time in the server time zone, the IANA zone named by `TZ` (or `/etc/localtime` when `TZ` is unset; an unknown `TZ`, or a POSIX rule string such as `CET-1CEST`, falls back to the current fixed UTC offset, which is wrong across a clock change). Each start is placed on its own date with the offset in force then, so `next_run` after a daylight saving change carries the new offset (Sunday 02:00 on 25 Oct 2026 in `Europe/London` is `2026-10-25T02:00:00+00:00`). A window lasts `duration_minutes` of real time, so a 90-minute window that spans a clock change still ends 90 minutes after it starts. A start time inside the hour skipped by a spring-forward change is moved forward by the length of the gap (01:30 becomes 02:30), and a start time inside the hour repeated by an autumn change starts at its first occurrence.
- **AI Follow-up Conversation Messages Table:**
  ```sql
  CREATE TABLE IF NOT EXISTS ai_conversation_messages (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      audit_id INTEGER NOT NULL REFERENCES ai_audit_log(id) ON DELETE CASCADE,
      role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
      content TEXT NOT NULL,           -- user rows hold the redacted question as sent to the provider
      tokens_in INTEGER NOT NULL DEFAULT 0,
      tokens_out INTEGER NOT NULL DEFAULT 0,
      tokens_thoughts INTEGER NOT NULL DEFAULT 0,
      tokens_used INTEGER NOT NULL DEFAULT 0,
      model TEXT NOT NULL,             -- model that produced the reply
      created_at DATETIME NOT NULL
  );
  CREATE INDEX IF NOT EXISTS idx_ai_conversation_audit_id ON ai_conversation_messages(audit_id, created_at ASC);
  ```
  Each follow-up question and its reply are written in one `BEGIN IMMEDIATE` transaction that re-checks the 10-question limit, so concurrent requests cannot exceed it. Deleting an `ai_audit_log` row (single history delete, clear all history, or retention pruning) removes its thread through `ON DELETE CASCADE` (every connection enables `PRAGMA foreign_keys=ON`).
- **Unique Saved View Names:** `dedupe_saved_view_names` runs at the end of `migrate_v3` and again in `repair_v3`, inside their transaction. It trims every `saved_views.name` (an empty name becomes `Untitled view`), then groups names with the `COLLATE NOCASE` rule (ASCII letters only). In each group the lowest `id` keeps its name and each later view, in `id` order, becomes `<its name> (2)`, `<its name> (3)` and so on, taking the next number that does not match any other name ignoring case; the base name is shortened when needed so the result stays within 100 characters. It logs `Renamed N saved views whose names were duplicates` at INFO when it changed anything, and nothing otherwise. It then creates the index that keeps names unique:
- **Retired OpenAI Default Model:** `migrate_v3` deletes `system_settings` row `ai_model_openai` when it holds `gpt-4o` (the 1.2.x default, which saving the settings page stored even when nobody chose it; OpenAI shuts it down on 2027-01-14), and `ai_model` when it holds `gpt-4o` while `ai_provider` is `openai`, and logs it, so OpenAI uses the current default model. It runs once, with the upgrade, and not in `repair_v3`, so a `gpt-4o` chosen again later is kept.
  ```sql
  CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_views_name_nocase ON saved_views(name COLLATE NOCASE);
  ```
  A second run changes nothing. The API applies the same rule (see the saved views routes in [the endpoint list](../api/endpoints-logs.md)).
- **Atomic Migrations:** Each migration step and its `user_version` bump run in one `BEGIN IMMEDIATE` transaction, so a crash during an upgrade rolls back instead of leaving rules without an order or a database that cannot start.
- **Removed Redundant Indexes:** `idx_api_tokens_hash` (the `UNIQUE` constraint on `token_hash` already indexes it), `idx_alert_history_rule_id` (covered by `idx_alert_history_rule_time`), `idx_drop_rules_enabled` and `idx_alert_rules_enabled` (covered by the `idx_*_rules_order` indexes) are no longer created and are dropped from existing databases.
- **Docker Endpoints Table:** `docker_endpoints` holds `id`, `name` (unique), `url`, `source_alias`, `enabled`, `tls_enabled`, `ca_cert`, `client_cert`, `client_key` (encrypted), `exclude_containers`, `created_at`, `updated_at` and `verify_hostname INTEGER NOT NULL DEFAULT 1`. `verify_hostname` makes the TLS handshake check the daemon certificate against the host name; existing rows get `1`.
- **Source kind:** each row in a day file records the collector that stored it (`source_kind`: 1 syslog, 2 Docker, 3 HTTP ingest, 4 LogShed itself), and that alone says whether it is Docker output: host filters, the live stream, syslog alias saves and Docker host and container renames read it, and the API gives its name (`syslog`, `docker`, `ingest`, `internal`). A row of kind 0 (unknown; nothing in LogShed writes it) is classed like a legacy row, below. No index covers it: no query selects rows by kind alone, only narrows the rows of an address or host it has already found.
- **Former Docker Aliases:** `system_settings` key `former_docker_aliases` holds a JSON list of the aliases of deleted Docker hosts and the old aliases of renamed ones, as 1.4.x kept them. It matters only to the legacy `logs` table (rows from before 1.4.0 have no source kind): the start-up screen's conversion gives a legacy row the Docker kind when `source_ip` is `docker` or its `source_alias` is a configured Docker host alias, `docker`, or one of these (`DOCKER_ALIASES_SQL` in `backend/app/core/utils.py` is that list's one definition, `load_docker_source_aliases` runs it for the Python side). Since 2.0.0 nothing adds an alias, because day-file rows record their kind; a list an upgrade carried over is deleted with the legacy table. A syslog alias that equals a listed alias is refused with `409`, and `GET /api/logs/facets` still returns the list as `former_docker_aliases` (empty once the table is gone).
- **Alias Renames:** When a syslog host alias (`POST /api/aliases` with the host's `id` and a new name, or a configuration import that moves the last address of a host to another) or a Docker host alias (`PUT /api/docker/hosts/{id}`) changes from one name to another, or a syslog host alias is deleted (`DELETE /api/aliases/{id}`, where the new name is the first address it was given, as the host's logs revert to their addresses), the same transaction replaces the old alias with the new one in each `drop_rules.source_pattern`, `severity_rules.source_pattern` and `alert_rules.filter_host` list (the entry that equals it, letter case and surrounding spaces ignored, as the matching does; duplicates removed, any case), sets the `target_host` of active `maintenance_sessions` (`is_active = 1`) to the new alias where it equals the old one, does the same for each maintenance schedule's `target_host` in the `maintenance_schedules` JSON, and replaces the old alias in each saved view's `sources` list and comma-separated `source` field (`query_params` JSON; duplicates removed; rows that fail to parse are left as they are). Patterns with `*` or `?` and ended sessions are not changed, and nothing is changed while another syslog host or Docker host still has the old alias (removing one address from a host changes nothing, since the host keeps its name). Giving a host its first alias changes nothing. Afterwards the drop filter, the alert evaluator (when an alert rule changed) and the maintenance cache reload, so the next log is matched against the new name, and one info line gives the counts (`backend/app/services/alias_rename.py`). Deleting a Docker host changes nothing, because no new logs arrive under its alias.
- **Session Epoch:** `system_settings` key `session_epoch` (an integer as text, `is_encrypted = 0`, not seeded) counts how many times every session was ended: logout, a password change (in the same transaction as the new hash) and `reset-admin` raise it by one, and a restore sets it above both the restored and the replaced value ([Session Security & Cookie Handling](../security/sign-in.md#session-security--cookie-handling)).
- **Startup Repair (`repair_v3`):** Runs on every start of a version 3 database, and once before a version 3 database moves on to a later step (so a 1.3.0 beta database is repaired before v4 builds on it); it is idempotent. It re-runs `migrate_v3` when `docker_endpoints` or `ai_conversation_messages` is missing (a version 3 database left incomplete by an interrupted upgrade), adds `docker_endpoints.verify_hostname` and `alert_history.sample_log_id` when absent, adds missing `display_order` columns, numbers rules by id when a table holds more than one rule and none was ever ordered, creates the `idx_*_rules_order` indexes, drops the redundant indexes above, and makes saved view names unique (`dedupe_saved_view_names`, above).
- **System Identity Setup:**
  - `server_name` defaults to `'LogShed'` in `system_settings` table.
  - `instance_id` set to persistent UUID4 if not already present.
