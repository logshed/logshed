# Specification: Database Schema & Storage Engine (SQLite + FTS5)

> Modular specification extracted from [docs/SPEC.md](../SPEC.md).

## 2. Database Schema & Storage Engine (SQLite + FTS5)
Database path: `/data/logs.db`. WAL mode enabled (`PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA busy_timeout=5000;`).
Schema migrations managed via [`backend/app/core/migrations.py`](../../backend/app/core/migrations.py) using `PRAGMA user_version`.

Before any migration step, `run_migrations` compares `user_version` with the newest version in `MIGRATIONS`. A higher value means a newer LogShed upgraded the database: the connection is closed without writing anything and `DatabaseNewerThanAppError` is raised, before `repair_v3` and before the encryption key is read or created. The web process logs the error (naming the database path, its schema and the newest one this version knows) and start-up fails, so the container exits; the `reset-admin` and `seed-logs` commands print it and exit with status 1. Going back after a schema upgrade is a restore of the backup made before it (2.8) or of an older copy of `/data` (see "Going back to an older version" in [Upgrading and going back](../configuration/upgrading.md#going-back-to-an-older-version)).

### 2.1 Core DDL (Migration v1)
```sql
PRAGMA user_version = 1;

CREATE TABLE logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME NOT NULL,
    received_at DATETIME NOT NULL,
    source_ip TEXT NOT NULL,
    source_alias TEXT NOT NULL,
    app_name TEXT NOT NULL,
    facility INTEGER NOT NULL DEFAULT 1,
    severity INTEGER NOT NULL DEFAULT 6,
    message TEXT NOT NULL,
    raw TEXT NOT NULL
);

-- Relational Indexes for Structured Query Filtering & Loose Index Skip-Scans
CREATE INDEX idx_logs_time_sev ON logs(timestamp DESC, severity);
CREATE INDEX idx_logs_app_time ON logs(app_name, timestamp DESC);
CREATE INDEX idx_logs_src_time ON logs(source_alias, timestamp DESC);
CREATE INDEX idx_logs_source_ip ON logs(source_ip);
CREATE INDEX idx_logs_source_app_ip ON logs(source_alias, app_name, source_ip);

-- Full-Text Search Virtual Table (External Content Table)
CREATE VIRTUAL TABLE logs_fts USING fts5(
    app_name,
    source_alias,
    message,
    content='logs',
    content_rowid='id'
);

-- FTS5 Sync Triggers (Explicit External Content Deletion Pattern)
CREATE TRIGGER logs_ai AFTER INSERT ON logs BEGIN
    INSERT INTO logs_fts(rowid, app_name, source_alias, message) 
    VALUES (new.id, new.app_name, new.source_alias, new.message);
END;

CREATE TRIGGER logs_ad AFTER DELETE ON logs BEGIN
    INSERT INTO logs_fts(logs_fts, rowid, app_name, source_alias, message) 
    VALUES('delete', old.id, old.app_name, old.source_alias, old.message);
END;

CREATE TRIGGER logs_au AFTER UPDATE ON logs BEGIN
    INSERT INTO logs_fts(logs_fts, rowid, app_name, source_alias, message) 
    VALUES('delete', old.id, old.app_name, old.source_alias, old.message);
    INSERT INTO logs_fts(rowid, app_name, source_alias, message) 
    VALUES (new.id, new.app_name, new.source_alias, new.message);
END;

-- Syslog host aliases (v6; one host_aliases row per address before). One host per name,
-- letter case and surrounding spaces ignored; each address belongs to one host.
CREATE TABLE syslog_hosts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alias TEXT NOT NULL,
    notes TEXT,
    created_at DATETIME NOT NULL
);
CREATE UNIQUE INDEX idx_syslog_hosts_name ON syslog_hosts(lower(trim(alias)));

CREATE TABLE syslog_host_addresses (
    ip TEXT NOT NULL PRIMARY KEY,         -- an address in the form peers arrive in, or 'docker' (the local Docker host's alias; it may share a host with the same machine's syslog addresses, as v5 allowed)
    host_id INTEGER NOT NULL,
    created_at DATETIME NOT NULL,
    FOREIGN KEY (host_id) REFERENCES syslog_hosts(id) ON DELETE CASCADE
);

-- Client certificate names that name a host (a mutual-TLS sender's first subjectAltName DNS name,
-- else its subject CN), beside its addresses; a host may have names and no address
CREATE TABLE syslog_host_certificates (
    name TEXT NOT NULL PRIMARY KEY COLLATE NOCASE,  -- one host per name, letter case ignored
    host_id INTEGER NOT NULL,
    created_at DATETIME NOT NULL,
    FOREIGN KEY (host_id) REFERENCES syslog_hosts(id) ON DELETE CASCADE
);

-- What the readers query: one row per address, as the table was before v6 (a host named only by
-- certificate names has no row)
CREATE VIEW host_aliases AS
    SELECT a.ip AS ip, h.alias AS alias, h.notes AS notes, a.created_at AS created_at
    FROM syslog_host_addresses a JOIN syslog_hosts h ON h.id = a.host_id;

CREATE TABLE storage_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at DATETIME NOT NULL,       -- not unique: hourly + manual-prune samples can land in the same second
    db_size_bytes INTEGER NOT NULL,      -- logs.db and every day file, each with its -wal and -shm
    disk_free_bytes INTEGER NOT NULL,    -- Free space on /data mount
    disk_total_bytes INTEGER NOT NULL,   -- Total capacity of /data mount
    total_logs_count INTEGER NOT NULL
);

CREATE INDEX idx_storage_metrics_time ON storage_metrics(recorded_at DESC);

CREATE TABLE ai_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp DATETIME NOT NULL,
    source_alias TEXT NOT NULL,
    app_name TEXT NOT NULL,
    log_count INTEGER NOT NULL,
    user_context TEXT,
    model TEXT NOT NULL,
    prompt_sent TEXT NOT NULL,
    response_text TEXT NOT NULL,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    tokens_thoughts INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    system_prompt TEXT
);

CREATE TABLE admin_auth (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    password_hash TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);

CREATE TABLE system_settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at DATETIME NOT NULL,
    is_encrypted BOOLEAN DEFAULT 0
);

INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted)
VALUES ('retention_days', '14', datetime('now'), 0);
```

### 2.2 Schema Migration v2 (LogShed v1.2.0 Upgrade)
Migration v2 constitutes the complete schema upgrade from LogShed v1.1.0 to v1.2.0, advancing the schema version to `PRAGMA user_version = 2;`:

1. **Decoupled Asynchronous FTS5 Indexing:**
   - Drops the synchronous `logs_ai` AFTER INSERT trigger to decouple raw ingestion from FTS token extraction and indexing:
     ```sql
     DROP TRIGGER IF EXISTS logs_ai;
     ```
     This eliminates indexing overhead from the raw ingestion transaction path, boosting write throughput and preventing ingestion stalls during burst traffic.
   - Creates `fts_index_state` table tracking the maximum log ID indexed into `logs_fts`:
     ```sql
     CREATE TABLE IF NOT EXISTS fts_index_state (
         id INTEGER PRIMARY KEY CHECK (id = 1),
         last_indexed_id INTEGER NOT NULL DEFAULT 0,
         updated_at DATETIME NOT NULL
     );

     INSERT OR IGNORE INTO fts_index_state (id, last_indexed_id, updated_at)
     VALUES (1, (SELECT COALESCE(MAX(id), 0) FROM logs), datetime('now'));
     ```
     For upgraded databases, `last_indexed_id` is set to the current `MAX(id)` from `logs`, ensuring historical logs already indexed under v1 are not re-indexed.
   - Replaces unconditional deletion and update triggers with conditional triggers guarded by `last_indexed_id`:
     ```sql
     DROP TRIGGER IF EXISTS logs_ad;
     CREATE TRIGGER logs_ad AFTER DELETE ON logs
     WHEN old.id <= (SELECT last_indexed_id FROM fts_index_state WHERE id = 1)
     BEGIN
         INSERT INTO logs_fts(logs_fts, rowid, app_name, source_alias, message)
         VALUES('delete', old.id, old.app_name, old.source_alias, old.message);
     END;

     DROP TRIGGER IF EXISTS logs_au;
     CREATE TRIGGER logs_au AFTER UPDATE ON logs
     WHEN old.id <= (SELECT last_indexed_id FROM fts_index_state WHERE id = 1)
     BEGIN
         INSERT INTO logs_fts(logs_fts, rowid, app_name, source_alias, message)
         VALUES('delete', old.id, old.app_name, old.source_alias, old.message);
         INSERT INTO logs_fts(rowid, app_name, source_alias, message)
         VALUES(new.id, new.app_name, new.source_alias, new.message);
     END;
     ```
     These trigger conditions guarantee that deleting or updating unindexed logs never invokes FTS deletion instructions for non-existent FTS records, preventing SQLite disk image corruption errors.

2. **Ingestion Drop Rules (`drop_rules`):**
   Stores user-defined drop filters applied during log ingestion to discard matching noisy lines prior to database insertion:
   ```sql
   CREATE TABLE IF NOT EXISTS drop_rules (
       id INTEGER PRIMARY KEY AUTOINCREMENT,
       name TEXT,
       source_pattern TEXT,
       app_pattern TEXT,
       message_pattern TEXT NOT NULL,
       is_regex BOOLEAN NOT NULL DEFAULT 0,
       is_enabled BOOLEAN NOT NULL DEFAULT 1,
       severity_threshold INTEGER,
       dropped_count INTEGER NOT NULL DEFAULT 0,
       created_at DATETIME NOT NULL
   );

   ```
   Later migrations add `display_order` (v3) and `pattern_template` (v6: the log pattern a regular expression rule was made from, see 2.3a-3). `source_pattern` and `app_pattern` each hold a comma-separated list of patterns (`*` and `?` wildcards; one pattern is a list of one), stored trimmed, without empty entries or repeats that differ only in letter case, joined with `", "`; `NULL` matches every host or app. The API's 255-character limit applies to the whole list.

3. **Saved Views (`saved_views`):**
   Persists custom query parameters and search filters with optional pinning:
   ```sql
   CREATE TABLE IF NOT EXISTS saved_views (
       id INTEGER PRIMARY KEY AUTOINCREMENT,
       name TEXT NOT NULL,
       query_params TEXT NOT NULL,
       is_pinned BOOLEAN NOT NULL DEFAULT 0,
       created_at DATETIME NOT NULL
   );

   CREATE INDEX IF NOT EXISTS idx_saved_views_pinned ON saved_views(is_pinned, name);
   ```
   Since migration v3, names are unique ignoring case (`idx_saved_views_name_nocase`, see 2.3).

4. **Notification Channels (`notification_channels`):**
   Stores Apprise notification targets for dispatching alert notifications and analytical rollups:
   ```sql
   CREATE TABLE IF NOT EXISTS notification_channels (
       id INTEGER PRIMARY KEY AUTOINCREMENT,
       name TEXT NOT NULL,
       url TEXT NOT NULL,
       is_enabled BOOLEAN NOT NULL DEFAULT 1,
       created_at DATETIME NOT NULL,
       updated_at DATETIME NOT NULL
   );

   CREATE INDEX IF NOT EXISTS idx_notification_channels_enabled ON notification_channels(is_enabled);
   ```

5. **Alert Rules (`alert_rules`):**
   Stores alert definitions, matching criteria, sliding-window thresholds, cooldown dampening, and automated AI enrichment settings:
   ```sql
   CREATE TABLE IF NOT EXISTS alert_rules (
       id INTEGER PRIMARY KEY AUTOINCREMENT,
       name TEXT NOT NULL,
       rule_type TEXT NOT NULL,
       channel_id INTEGER REFERENCES notification_channels(id) ON DELETE SET NULL,
       filter_app TEXT,
       filter_severity INTEGER,
       match_pattern TEXT,
       threshold_count INTEGER DEFAULT 1,
       window_seconds INTEGER DEFAULT 60,
       cooldown_seconds INTEGER DEFAULT 300,
       ai_enrichment BOOLEAN DEFAULT 0,
       is_enabled BOOLEAN NOT NULL DEFAULT 1,
       trigger_count INTEGER NOT NULL DEFAULT 0,
       last_triggered_at DATETIME,
       suppress_until DATETIME,
       created_at DATETIME NOT NULL,
       notify_recovery BOOLEAN NOT NULL DEFAULT 1,
       -- Added in migration 5: a quiet-source (rule_type 'silence') rule also notifies when logs arrive again
       group_by TEXT,
       -- Added in migration 5: threshold rules only ('host', 'app' or 'host_app'; NULL counts all matches together)
       notify BOOLEAN NOT NULL DEFAULT 1
       -- Added in migration 5: 0 records firings in alert_history only and sends no notification (channel_id is NULL)
   );

   ```
   A new-pattern rule (`rule_type` `new_pattern`) matches new patterns (see Log patterns, New patterns), not logs: it is stored with no pattern, a count of 1 and `filter_severity` 3 when none is sent; its firing's `alert_history` row has the number of patterns as `trigger_count`, the first template (redacted) as `sample_log`, the redacted list as `incident_summary` (followed by the AI diagnosis), and `trigger_host` and `trigger_app` set only when every pattern has the same one. A quiet-source rule (`rule_type` `silence`) matches no log, so it has no pattern or severity, a count of 1 and no AI enrichment; `window_seconds` is how long a source must send nothing (300 to 604800), and `filter_app` lists exact app names. Its firings add 1 to `trigger_count` and set `last_triggered_at`, but not `suppress_until`: each quiet spell is reported once (see `alert_silence_state` below). Each firing stores `last_triggered_at` and `suppress_until` and adds 1 to `trigger_count` (`trigger_count = trigger_count + 1`), rather than writing the count the evaluator holds in memory, so a reset (`POST /api/alerts/rules/reset`, or one rule's) is not undone by a firing whose rule was loaded before it.

6. **Alert Incident History (`alert_history`):**
   Records fired alert incidents, sample logs, AI root-cause summaries, and references to the AI audit log:
   ```sql
   CREATE TABLE IF NOT EXISTS alert_history (
       id INTEGER PRIMARY KEY AUTOINCREMENT,
       rule_id INTEGER REFERENCES alert_rules(id) ON DELETE SET NULL,
       rule_name TEXT NOT NULL,
       channel_id INTEGER,
       trigger_count INTEGER NOT NULL DEFAULT 1,
       sample_log TEXT,
       incident_summary TEXT,
       ai_enrichment BOOLEAN DEFAULT 0,
       ai_model TEXT,
       ai_audit_id INTEGER REFERENCES ai_audit_log(id) ON DELETE SET NULL,
       triggered_at DATETIME NOT NULL,
       maintenance_session_id TEXT,
       -- Added in migration 3: links a "Maintenance Window" row to maintenance_sessions.session_id
       sample_log_id INTEGER,
       -- Added in migration 3: id of the log that triggered a rule alert, so the Console can open on it.
       -- Not a foreign key: the log may be pruned or deleted while the alert row stays.
       event TEXT,
       -- Added in migration 5: 'silence' (a quiet-source rule's sources went quiet; trigger_count
       -- is how many, no sample log) or 'recovery' (their logs arrive again); NULL for every other row
       trigger_host TEXT,
       trigger_app TEXT,
       -- Added in migration 5: the host and/or app bucket that triggered a grouped threshold rule
       trigger_bucket TEXT,
       trigger_source_ip TEXT
       -- Added in migration 6: that bucket's key ('host:nas', 'host:unknown', 'host_app:nas' || char(0) || 'postgres')
       -- and, for a host bucket, the address of its newest log (read only when no log is in the bucket any
       -- more: a rename), so a retried AI analysis reads the bucket that fired; NULL for other rows and rows from before 2.0.0
   );

   CREATE INDEX IF NOT EXISTS idx_alert_history_triggered_at ON alert_history(triggered_at DESC);
   CREATE INDEX IF NOT EXISTS idx_alert_history_rule_time ON alert_history(rule_id, triggered_at DESC);
   CREATE INDEX IF NOT EXISTS idx_alert_history_rule_name ON alert_history(rule_name, triggered_at DESC);
   CREATE INDEX IF NOT EXISTS idx_alert_history_ai_audit_id ON alert_history(ai_audit_id);
   CREATE INDEX IF NOT EXISTS idx_alert_history_maint_session ON alert_history(maintenance_session_id);
   ```


6a. **Quiet-source rule state (`alert_silence_state`, migration 5):**
   What each quiet-source rule has reported, written by `SilenceWatcher` ([`backend/app/services/silence_watcher.py`](../../backend/app/services/silence_watcher.py)) when it changes, and read back at start-up so a restart repeats no notice and keeps a pending recovery:
   ```sql
   CREATE TABLE IF NOT EXISTS alert_silence_state (
       rule_id INTEGER NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
       source_key TEXT NOT NULL,
       fingerprint TEXT NOT NULL,
       state TEXT NOT NULL,
       since_us INTEGER NOT NULL,
       PRIMARY KEY (rule_id, source_key)
   ) WITHOUT ROWID;
   ```
   - The row with `source_key` `''` (`state` `armed`) records when the rule started watching. The others name a source (`alias:<name>`, `docker:<endpoint id>@<address>` (the address its containers' logs carry, so an edited URL or alias starts it afresh), `address:<ip>`, `app:<name>`, or a host's key with `|app:<name>`): `dormant` (already quiet longer than the window when the rule started; `since_us` is that moment, and its next log ends the state) or `quiet` (reported; `since_us` is its last log then, 0 for none, and a newer log is its recovery).
   - `fingerprint` is a hash of the rule's name, type, target, hosts, apps, window and `notify_recovery`, with a marker added when `notify` is off (so rules that notify kept the value they had before `notify` existed). Rows from other settings are discarded, so an edit made any way (the form, a config import, an alias rename) starts the rule afresh. Editing, enabling or disabling a rule through the API deletes its rows, and deleting the rule deletes them (`ON DELETE CASCADE`).
6b. **Grouped alert rule cooldowns (`alert_group_cooldown`, migration 5):**
   When a threshold rule that counts per host, per app or per host and app fires, the cooldown of the bucket that fired, written by `AlertEvaluator` ([`backend/app/services/alert_evaluator.py`](../../backend/app/services/alert_evaluator.py)) with the rule's trigger state and read back whenever the rules are loaded, so a restart does not let every bucket fire again at once:
   ```sql
   CREATE TABLE IF NOT EXISTS alert_group_cooldown (
       rule_id INTEGER NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
       bucket_key TEXT NOT NULL,
       until_us INTEGER NOT NULL,
       PRIMARY KEY (rule_id, bucket_key)
   ) WITHOUT ROWID;
   ```
   - `bucket_key` is `host:<host>`, `app:<app>` or `host_app:<host>` and `<app>` joined by a NUL character, lower case (`unknown` for a log with none); `until_us` is when the cooldown ends (microseconds since the epoch, UTC). Only keys of the rule's current grouping are read, and a rule's expired rows are deleted when it next fires.
   - Resetting the cooldown, changing it or changing the grouping through the API deletes the rule's rows, and deleting the rule deletes them (`ON DELETE CASCADE`). Disabling a rule keeps them, as it keeps an ungrouped rule's `suppress_until`, so a rule enabled again within a cooldown stays quiet for that bucket.
7. **Schema Additions, Default Settings & Data Migration:**
   - Adds `trigger_source TEXT NOT NULL DEFAULT 'on-demand'` column to `ai_audit_log`.
   - Creates composite index `CREATE INDEX IF NOT EXISTS idx_logs_source_app_ip ON logs(source_alias, app_name, source_ip);`.
   - Inserts default settings for daily digest and retention:
     ```sql
     INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted)
     VALUES ('daily_digest_enabled', '0', datetime('now'), 0);
     INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted)
     VALUES ('daily_digest_schedule_time', '09:00', datetime('now'), 0);
     INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted)
     VALUES ('retention_days', '14', datetime('now'), 0);
     ```
     The digest also uses two settings that are not seeded: `daily_digest_last_run` (UTC ISO 8601, written with the `alert_history` row when a digest runs) and `daily_digest_armed_at` (UTC ISO 8601, `is_encrypted = 0`). `POST /api/settings` writes `daily_digest_armed_at` when `daily_digest_enabled` goes from off or missing to on, or when `daily_digest_schedule_time` changes (compared with the stored values in the same transaction). `DailyDigestWorker` sends no digest on a day whose schedule time is earlier than it. A missing or unparsable value means no restriction. No schema change.
   - Clamps future-dated timestamps defensively to avoid indexing skew:
     ```sql
     UPDATE logs SET timestamp = received_at
     WHERE timestamp > strftime('%Y-%m-%dT%H:%M:%S', 'now', '+1 minute') AND timestamp > received_at;
     ```
   - Backfills historical on-demand `ai_audit_log` records into `alert_history`.

### 2.3 Schema Migration v3 (Rule Ordering, API Tokens & Multi-Session Maintenance Tracking)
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
- **Maintenance Audit History:** Each on-demand session (web UI, API token, MCP) writes one `alert_history` row (`rule_name = 'Maintenance Window'`, `maintenance_session_id` set, `triggered_at` = session start) when it starts. Start, end (or early-termination time), trigger, type and targets are read from the linked `maintenance_sessions` row at query time, so clearing alert history never removes the session audit data (the `dropped_count` column stays in the schema for pre-1.5.0 history rows and is always 0 for new sessions). Recurring schedules are not recorded. Sessions that pass their planned end are closed as `expired` by the 30-second `MaintenanceSweepWorker` (or lazily on status and history reads); early termination records `terminated`. Ended sessions older than the configured log retention, and their history rows, are pruned by the daily prune (see 2.6); a running session is never pruned. At most 20 sessions can be active at once, and `target_app` and `target_host` are limited to 255 characters.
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
  A second run changes nothing. The API applies the same rule (see the saved views routes in [api.md](api.md)).
- **Atomic Migrations:** Each migration step and its `user_version` bump run in one `BEGIN IMMEDIATE` transaction, so a crash during an upgrade rolls back instead of leaving rules without an order or a database that cannot start.
- **Removed Redundant Indexes:** `idx_api_tokens_hash` (the `UNIQUE` constraint on `token_hash` already indexes it), `idx_alert_history_rule_id` (covered by `idx_alert_history_rule_time`), `idx_drop_rules_enabled` and `idx_alert_rules_enabled` (covered by the `idx_*_rules_order` indexes) are no longer created and are dropped from existing databases.
- **Docker Endpoints Table:** `docker_endpoints` holds `id`, `name` (unique), `url`, `source_alias`, `enabled`, `tls_enabled`, `ca_cert`, `client_cert`, `client_key` (encrypted), `exclude_containers`, `created_at`, `updated_at` and `verify_hostname INTEGER NOT NULL DEFAULT 1`. `verify_hostname` makes the TLS handshake check the daemon certificate against the host name; existing rows get `1`.
- **Source kind:** each row in a day file records the collector that stored it (`source_kind`: 1 syslog, 2 Docker, 3 HTTP ingest, 4 LogShed itself), and that alone says whether it is Docker output: host filters, the live stream, syslog alias saves and Docker host and container renames read it, and the API gives its name (`syslog`, `docker`, `ingest`, `internal`). A row of kind 0 (unknown; nothing in LogShed writes it) is classed like a legacy row, below. No index covers it: no query selects rows by kind alone, only narrows the rows of an address or host it has already found.
- **Former Docker Aliases:** `system_settings` key `former_docker_aliases` holds a JSON list of the aliases of deleted Docker hosts and the old aliases of renamed ones, as 1.4.x kept them. It matters only to the legacy `logs` table (rows from before 1.4.0 have no source kind): the start-up screen's conversion gives a legacy row the Docker kind when `source_ip` is `docker` or its `source_alias` is a configured Docker host alias, `docker`, or one of these (`DOCKER_ALIASES_SQL` in `backend/app/core/utils.py` is that list's one definition, `load_docker_source_aliases` runs it for the Python side). Since 2.0.0 nothing adds an alias, because day-file rows record their kind; a list an upgrade carried over is deleted with the legacy table. A syslog alias that equals a listed alias is refused with `409`, and `GET /api/logs/facets` still returns the list as `former_docker_aliases` (empty once the table is gone).
- **Alias Renames:** When a syslog host alias (`POST /api/aliases` with the host's `id` and a new name, or a configuration import that moves the last address of a host to another) or a Docker host alias (`PUT /api/docker/hosts/{id}`) changes from one name to another, or a syslog host alias is deleted (`DELETE /api/aliases/{id}`, where the new name is the first address it was given, as the host's logs revert to their addresses), the same transaction replaces the old alias with the new one in each `drop_rules.source_pattern`, `severity_rules.source_pattern` and `alert_rules.filter_host` list (the entry that equals it, letter case and surrounding spaces ignored, as the matching does; duplicates removed, any case), sets the `target_host` of active `maintenance_sessions` (`is_active = 1`) to the new alias where it equals the old one, does the same for each maintenance schedule's `target_host` in the `maintenance_schedules` JSON, and replaces the old alias in each saved view's `sources` list and comma-separated `source` field (`query_params` JSON; duplicates removed; rows that fail to parse are left as they are). Patterns with `*` or `?` and ended sessions are not changed, and nothing is changed while another syslog host or Docker host still has the old alias (removing one address from a host changes nothing, since the host keeps its name). Giving a host its first alias changes nothing. Afterwards the drop filter, the alert evaluator (when an alert rule changed) and the maintenance cache reload, so the next log is matched against the new name, and one info line gives the counts (`backend/app/services/alias_rename.py`). Deleting a Docker host changes nothing, because no new logs arrive under its alias.
- **Session Epoch:** `system_settings` key `session_epoch` (an integer as text, `is_encrypted = 0`, not seeded) counts how many times every session was ended: logout, a password change (in the same transaction as the new hash) and `reset-admin` raise it by one, and a restore sets it above both the restored and the replaced value ([security.md](security.md), section 4).
- **Startup Repair (`repair_v3`):** Runs on every start of a version 3 database, and once before a version 3 database moves on to a later step (so a 1.3.0 beta database is repaired before v4 builds on it); it is idempotent. It re-runs `migrate_v3` when `docker_endpoints` or `ai_conversation_messages` is missing (a version 3 database left incomplete by an interrupted upgrade), adds `docker_endpoints.verify_hostname` and `alert_history.sample_log_id` when absent, adds missing `display_order` columns, numbers rules by id when a table holds more than one rule and none was ever ordered, creates the `idx_*_rules_order` indexes, drops the redundant indexes above, and makes saved view names unique (`dedupe_saved_view_names`, above).
- **System Identity Setup:**
  - `server_name` defaults to `'LogShed'` in `system_settings` table.
  - `instance_id` set to persistent UUID4 if not already present.

### 2.3a Schema Migration v4 (LogShed 1.4.0)

The one upgrade step of the 1.4.0 release, frozen since it shipped: a later schema change is a new step, never an edit to v4. Its backup leaves the logs out (`MIGRATION_NEEDS[4]`: `backup_without_logs`, 16 MiB `extra_space`), because it changes no log row; an install coming from 1.2.x also runs v3 and so gets a full backup.
- **Stored secrets re-encrypted:** every stored secret moves from the single pre-1.4.0 key to the stored-secrets key ([security.md](security.md), section 7): `system_settings.value` where `is_encrypted = 1`, `notification_channels.url` and `docker_endpoints.client_key` (empty values are skipped). A value already under the new key is left as it is. A value neither key reads was already unusable: it is left as it is and a `WARNING` names its table, column and row (never the value). The rewrite runs inside the step's transaction, so a failure part way leaves every value and `user_version` as they were; it runs after the backup before the upgrade, which therefore holds the old values. A new database has nothing to re-encrypt and does not read the key.

- **The list of day files:** new logs are stored in one file per UTC day (section 2.3c). v4 adds the file list to `logs.db` and lists the `logs` table every earlier version wrote as its `legacy` entry, without touching its rows or making a day file:
  ```sql
  CREATE TABLE log_files (
      day TEXT PRIMARY KEY,          -- 'YYYY-MM-DD' (UTC), or 'legacy' for the logs table in logs.db
      file_name TEXT NOT NULL,       -- 'logs-2026-11-12-UTC.db', or 'logs.db' for legacy
      layout INTEGER NOT NULL,       -- the file's layout version (0 = the legacy table)
      state TEXT NOT NULL,           -- 'open', 'sealed', 'legacy' or 'deleting'
      row_count INTEGER NOT NULL,
      min_id INTEGER, max_id INTEGER,
      min_ts INTEGER, max_ts INTEGER, -- the logs' own times, UTC microseconds
      size_bytes INTEGER,
      sealed_at TEXT
  );
  CREATE TABLE log_file_counts (     -- per sealed file: logs per hour x host x app x severity
      day TEXT NOT NULL REFERENCES log_files(day) ON DELETE CASCADE,
      hour INTEGER NOT NULL, host TEXT NOT NULL, app TEXT NOT NULL, severity INTEGER NOT NULL,
      count INTEGER NOT NULL,
      PRIMARY KEY (day, hour, host, app, severity)
  ) WITHOUT ROWID;
  CREATE TABLE log_file_sources (    -- per sealed file: every distinct (address, app, host, kind), for the host and app lists
      day TEXT NOT NULL REFERENCES log_files(day) ON DELETE CASCADE,
      source_ip TEXT NOT NULL, app TEXT NOT NULL, host TEXT NOT NULL, source_kind INTEGER NOT NULL,
      PRIMARY KEY (day, source_ip, app, host, source_kind)
  ) WITHOUT ROWID;
  CREATE TABLE log_id_state (id INTEGER PRIMARY KEY CHECK (id = 1), next_id INTEGER NOT NULL);
  CREATE TABLE reported_hosts (      -- host names syslog senders are shown by (2.3c, "Reported host names")
      name TEXT NOT NULL, source_ip TEXT NOT NULL, last_seen_us INTEGER NOT NULL,
      PRIMARY KEY (name, source_ip)
  ) WITHOUT ROWID;
  CREATE TABLE source_last_seen (    -- when each source last sent a log ("Last seen" below)
      source_ip TEXT NOT NULL, source_kind INTEGER NOT NULL, last_seen_us INTEGER NOT NULL,
      PRIMARY KEY (source_ip, source_kind)
  ) WITHOUT ROWID;
  ```
  The legacy entry's id range and time range come from the primary key and `idx_logs_time_sev`, and its row count from one `COUNT(*)` on the smallest index (0.4 s warm, 0.7 s cold at 50 million rows in batch C), so the step is quick at any size (a timestamp that cannot be read leaves the time range empty). `log_id_state.next_id` starts after the highest id the legacy table ever gave (`sqlite_sequence`, or `MAX(id)` if higher), so log ids keep increasing across the upgrade.
- **Last seen:** ingest notes the (address, kind) of every stored batch in memory with the time it was stored (and, for a log over syslog TLS with a verified client certificate, (`cert:` and the certificate name in lower case, kind) too: the collector puts the name on the entry as `_certificate_name`, which is neither stored nor streamed, and the row is saved like an address's, so a certificate name keeps its time from any address; when a host alias naming the certificate named the log and the address names another host or none, the collector also sets `_certificate_alias` and the address is not noted, so a host that owns a shared address (NAT, a relay) does not look active, nor stay quiet for quiet-source rules, while only the certificate's host sends), and of every log a drop rule discards (`should_discard`) or a full ingest queue loses (`enqueue_entry`), so a device whose logs are all dropped still shows as sending (`services/source_activity.py`, about 0.2 microseconds per log; LogShed's own logs count for `127.0.0.1` with kind `internal`, so an alias for that address shows when LogShed last logged). `SourceActivityWorker` saves the times changed since its last save to `source_last_seen` once a minute, and shutdown saves once more; start-up reads the table back, and a saved time never moves back. Rows outlive the logs, so a source keeps its last-seen time after its logs expire. Syslog addresses can be made up, so past 10,000 sources the ones heard from longest ago are forgotten (down to 9,000) and their rows deleted, except the addresses and certificate names of host aliases and the addresses of Docker hosts (read at start-up and again by `SourceActivityWorker` each minute) and the addresses quiet-source rules name, which a flood must not push out when they are quietest. For the apps enabled quiet-source rules name (exact names, any letter case), a second map keyed by (address, kind, app) is kept in memory only (`SilenceWatcher` sets the names each check; about 0.17 microseconds more per log while any is named, nothing otherwise); it is empty after a restart, when every quiet-source rule waits one window anyway. `GET /api/aliases` gives each address and certificate name of an alias its newest time over every kind but `docker` (container logs from that address belong to the Docker host's row), and the alias the newest of them, and `GET /api/docker/hosts` each Docker host the newest `docker` time of the address its containers' logs carry (`effective_source_ip`).
- **Alert rule host filter:** `ALTER TABLE alert_rules ADD COLUMN filter_host TEXT`: a comma-separated list of host name or IP patterns (wildcards `*` and `?`), matched as drop rules' `source_pattern` is (`compile_host_list` in `core/utils.py`: any pattern against `source_alias` or `source_ip`); `NULL` for existing rules, which keep watching every host. Alias renames and deletes rewrite exact entries (`follow_alias_rename`).
- **Alert rule regex choice:** `ALTER TABLE alert_rules ADD COLUMN is_regex BOOLEAN NOT NULL DEFAULT 0`, then `1` for each rule whose pattern was read as a regular expression until now (`alert_pattern_looks_like_regex`: one of `* + ? [ ] ( ) { } ^ $ |`, or a backslash in a valid regular expression; a stored `C:\Temp` matched as plain text and stays plain text). The evaluator follows the column; a rule built without it (the test endpoint without `is_regex`) decides the same way.

### 2.3a-2 Schema Migration v5 (LogShed 1.5.0)

The upgrade step of the 1.5.0 release, frozen since it shipped: a later schema change is a new step, never an edit to v5. Its backup leaves the logs out (`MIGRATION_NEEDS[5]`: `backup_without_logs`), because it changes no log row.
- **Retired AI settings:** deletes the `system_settings` rows 1.5.0 no longer reads: `ai_fallback_models` and every `ai_fallback_models_<provider>` (fallback model chains) and `ai_thinking_level` (and `ai_thinking_budget`, the 1.2.x budget, should one remain). A stored Google Gemini setup keeps its provider, key, model and model list: Gemini is now called at its OpenAI-compatible address, which takes the same model names ([ai-engine.md](ai-engine.md), section 2). `repair_v3`, unchanged, still turns a stored `ai_thinking_budget` into a level first, which v5 then deletes.
- **The local Docker host's settings in its row only:** up to 1.4.x the switch, alias and excluded containers of Docker host 1 were kept both in its `docker_endpoints` row and in `system_settings` (`enable_docker`, `docker_source_alias`, `docker_exclude_containers`), and host 1 collected only while both switches were on. v5 sets the row's `enabled` to 0 when `enable_docker` was off, then deletes the three rows. A stored `docker_source_alias` that is not the row's alias (and not `docker`) joins `former_docker_aliases` while the legacy `logs` table exists, because it counted as a Docker alias for legacy rows until now.
- **Quiet-source alert rules:** `ALTER TABLE alert_rules ADD COLUMN notify_recovery BOOLEAN NOT NULL DEFAULT 1`, `ALTER TABLE alert_history ADD COLUMN event TEXT` and the `alert_silence_state` table (see 6a). Existing rules and rows are unchanged.
- **Grouped threshold alert rules:** `ALTER TABLE alert_rules ADD COLUMN group_by TEXT` (`'host'`, `'app'`, `'host_app'` or `NULL`) and `ALTER TABLE alert_history ADD COLUMN trigger_host TEXT`, `trigger_app TEXT`, and the `alert_group_cooldown` table (see 6b). Existing rules and rows stay `NULL`.
- **History-only alert rules:** `ALTER TABLE alert_rules ADD COLUMN notify BOOLEAN NOT NULL DEFAULT 1`. Existing rules notify as before.
- **Maintenance `drop_errors` retired:** rewrites active `maintenance_sessions` rows and saved `maintenance_schedules` entries from `drop_errors` to `silence_alerts`. Historical ended sessions and the `dropped_count` column are left intact.
- **Host alias addresses in standard form:** rewrites each `host_aliases.ip` into the form syslog peers arrive in (`str(ipaddress.ip_address(...))`: IPv6 compressed and lower case, so `2001:DB8:0::1` becomes `2001:db8::1`), because the alias lookup compares text. When two rows name the same address, the one already in that form is kept, otherwise the newest. `docker` and anything that does not parse are left as they are. Logs stored before the upgrade keep the names they were stored with: an alias that never matched does not rename them.

### 2.3a-3 Schema Migration v6 (LogShed 2.0.0)

The upgrade step of the 2.0.0 release, still open until 2.0.0 ships (later 2.0.0 work adds to it). Its backup leaves the logs out (`MIGRATION_NEEDS[6]`: `backup_without_logs`), because it changes no log row.
- **Grouped alert buckets kept for a retry:** `ALTER TABLE alert_history ADD COLUMN trigger_bucket TEXT` and `trigger_source_ip TEXT` (see the table above). Existing rows stay `NULL`, and a retry of one matches on `trigger_host` and `trigger_app` as before.
- **Severity rules:** `CREATE TABLE severity_rules (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, source_pattern TEXT, app_pattern TEXT, message_pattern TEXT NOT NULL DEFAULT '*', is_regex BOOLEAN NOT NULL DEFAULT 0, sent_severity INTEGER, new_severity INTEGER NOT NULL, is_enabled BOOLEAN NOT NULL DEFAULT 1, display_order INTEGER NOT NULL DEFAULT 0, changed_count INTEGER NOT NULL DEFAULT 0, created_at DATETIME NOT NULL)` and `idx_severity_rules_order (is_enabled, display_order, id)`. `sent_severity` NULL matches any severity sent. Alias renames change `source_pattern` as for drop rules.
- **Stored secrets re-encrypted with AES-256-GCM:** the same three places as v4 (`system_settings.value` where `is_encrypted = 1`, `notification_channels.url`, `docker_endpoints.client_key`) move from the 1.4.0 to 1.5.x Fernet key to the AES-256-GCM stored-secrets key ([security.md](security.md), section 7), in the step's transaction. A value already in the new format is left alone; a value no key reads is left as it is and named in a warning (enter it again in the web interface), never dropped. From 1.3.x, v4 writes the new format directly. Going back to 1.5.x is a restore of the backup made before the step, which holds the Fernet values.
- **Log patterns:** written in the background by `PatternWorker` (backfilling the last 7 days on upgrade).
  - `log_patterns`: per-app Drain templates with `sample_message` (the first line seen, as sent), `is_overflow`, `first_seen` and `last_seen` (the lines' own times), `min_severity`, `total_count` and `created_at` (when it was mined, UTC). New patterns go to the app's overflow pattern while 500 of its patterns were seen in the 7 days before the line; older patterns and their counts stay.
  - `pattern_sources` (`id`, `name`, `source_ip`, unique together): the host names and addresses buckets point at. `source_ip` is empty for Docker rows, so a host filter given as an address matches syslog and ingest rows only, as in Logs.
  - `log_pattern_buckets` (`pattern_id`, `day`, `slot`, `source_id`, `severity`, `count`, `rewritten_mask`; `WITHOUT ROWID`, primary key on the first five, one index on `slot`): `rewritten_mask` has bit n set when some of the bucket's logs were sent with severity n and an enabled severity rule gave them the bucket's severity (worked out when mined, as the log drawer's "Sent as" is: only rows of a host and app a rule names are parsed again; ORed when buckets merge or fold into hours, and rebuilt by a re-mine); `day` is the day file (days since 1970), `slot` the 15-minute slot of the line's own time (quarter-hours since 1970, UTC). The prune folds a day's slots into the first slot of their hour once its file is 2 days old, so ranges on older days count whole hours.
  - `log_pattern_sources` (`pattern_id`, `source_id`, `first_seen`, `created_at`; `WITHOUT ROWID`): when each pattern was first seen from each host, kept while the pattern is.
  - `pattern_miner_state` (`day`, `last_mined_id`, `hourly`) and `pattern_miner_info` (`baseline_complete_at`: when the miner last caught up with its backfill window; patterns created before it are the baseline, not new; `remine_pending`: set while days reset for mining again are not done, so the prune keeps their patterns).
  - `pattern_apps` (`app_name`, `first_created_at`; `WITHOUT ROWID`): when the miner made each app's first pattern (UTC). Kept through the prune, so an app whose patterns all expired is not warmed up again when it comes back; cleared with the other pattern tables.
  - **New patterns** (`services/pattern_novelty.py`, used by the metrics and the New Pattern alerts): a pattern is new while it is not an overflow pattern, its `created_at` is after `baseline_complete_at`, its `created_at` is at least 24 hours after its app's `first_created_at` (an app's first day of patterns is its warm-up: a new host or container brings dozens at once), and its `first_seen` is less than 24 hours old (a pattern made while older days are mined again is not news). Novelty is per pattern, not per host: a known pattern first seen from another host is not new. Times are compared with `unixepoch()`, since `created_at` is written with `+00:00` and `first_seen` as the log's time.
  - Buckets and miner state go with their day file at the prune; a pattern with no bucket left goes too. When a delete, a host relabel (alias changes, reported names shown or withdrawn), a Docker app rename or the conversion of pre-1.4.0 logs changes a day file's rows, that day's buckets are deleted, their counts taken off the patterns, and the day is mined again; a host relabel (an alias or Docker host rename) first moves the old name's first-seen rows to the new name; showing, withdrawing or restoring a reported name does not, so its rows count as a host first seen when mined again. A Docker app rename starts the new name's warm-up again (`pattern_apps.first_created_at` set to now), so the patterns made again under it are not new for a day; the baseline and every other app's novelty stay. `delete_everything` clears every pattern table.
- **Drop rule counts per day:** `CREATE TABLE drop_rule_daily_counts (day TEXT NOT NULL, rule_id INTEGER NOT NULL, count INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, rule_id), FOREIGN KEY (rule_id) REFERENCES drop_rules(id) ON DELETE CASCADE) WITHOUT ROWID`. Each count flush (every 30 s, and at shutdown) adds each rule's drops to the row of the UTC day it runs on (`YYYY-MM-DD`), so up to 30 s of drops before midnight count on the next day; the counting on the ingest path is unchanged. A flush for a rule deleted since adds no row. Resetting a rule's `dropped_count` keeps its daily rows (they record what was dropped). Severity rules keep no daily counts. The table starts empty on upgrade, is not exported with the rules (it holds counts, not settings) and is pruned with the retention period (2.6). It feeds the Storage insights chart of what the drop rules saved.
- **Log pattern of a drop rule made from a pattern:** `ALTER TABLE drop_rules ADD COLUMN pattern_template TEXT`: the miner template (with `<*>` and `<**>`) a regular expression rule was made from in the Patterns view, which the Drop Rules list and the rule dialog show instead of the expression. Only a rule with `is_regex` and a message pattern other than `*` has one; changing `message_pattern` or `is_regex` sets it to `NULL`, so the rule becomes a plain regular expression or text rule and the pattern shown never differs from what the rule matches. Matching uses `message_pattern` only. Existing rules stay `NULL`. It is exported and imported with the rule (an import drops it where the rule could not keep it).
- **One syslog host alias for several addresses:** `CREATE TABLE syslog_hosts`, `syslog_host_addresses` and `syslog_host_certificates` (see the tables above; the last starts empty), then the `host_aliases` rows move into them and `host_aliases` becomes a view with the same columns, so the readers (the alias cache, the alias index, the AI host notes, the quiet-source and system metrics lists, the Sources activity) are unchanged. Rows with the same name (letter case and surrounding spaces ignored) become one host, oldest row first: the host takes the newest row's spelling and the newest notes that are not blank. A row with a blank name becomes a host named by its address; a row with no address is dropped. Logs stored before the upgrade keep the name they were stored with, so where two rows differed only in letter case, the older spelling stays on that address's past logs. The view takes writes through `INSTEAD OF` triggers (an insert adds the address to the host of that name, made when there is none; an update renames the address's host; a delete removes the address and a host left with no address and no certificate name), kept for tests and tools that wrote the old table; LogShed itself writes the two tables (`api/aliases.py`).

### 2.3b The Log Store ([`backend/app/services/log_store.py`](../../backend/app/services/log_store.py))
Every read and write of stored logs goes through the log store, so the way logs are stored can change without touching the modules that use them. No other module runs SQL against `logs` or `logs_fts`; `test_only_the_store_runs_sql_on_logs` (`backend/tests/test_log_store.py`) fails if one does. The exceptions are the store's own helpers (`services/log_query.py` turns a `LogFilter` into SQL and runs full-text searches newest first; `services/fts_indexer.py` keeps `logs_fts` up to date; `core/day_files.py` defines the day-file layout), the schema migrations and the backup, which copies whole tables.
- **Functions:** writing (`insert_rows`, `insert_row`), renaming hosts and Docker apps on stored logs (`relabel_host`, `relabel_docker_app`), deleting (`delete`, `delete_everything`, `prune`, `count_prunable`), searching and reading (`search`, `count`, `count_matching`, `get_many`, `context`, and `walk_newest`, which reads a filter's rows newest first in pages through `search`'s keyset paging, for the rule checks over the last 24 hours in `services/rule_preview.py`), the host and app names seen for the facets (`seen_names`), and figures for the dashboard, the daily digest and the Storage page (`error_figures`, `digest_figures`, `max_id`, `count_rows`, `files`).
- **Connections:** each function takes a connection to `logs.db` and runs on the calling thread, inside `run_db_query`, `run_search_query` or `asyncio.to_thread` as before. Functions that return rows need `sqlite3.Row` rows, as `run_db_query` connections have.
- **Rows:** mappings with the stored column names (`id`, `timestamp`, `received_at`, `source_ip`, `source_alias`, `app_name`, `facility`, `severity`, `message` and, when asked for, `raw`), with times as UTC ISO strings. `row_to_log_entry` (`services/log_query.py`) turns them into API responses.
- **Parts:** logs live in parts, one day file per UTC day (`services/day_store.py` finds and opens them; the legacy table is not a part: only the start-up screen reads it). A read that needs one part runs its SQL there; a read that needs several (`search`, `count`, `get_many`, `context`, `seen_names` and the figures) runs in each part whose time and id ranges can hold an answer and merges the results, so the answer is what one table would give. `search` takes the newest `offset + fetch` rows of each part, newest part first, and stops opening older parts once its page is full and its count cap is reached; groups are merged in full and capped afterwards. `seen_names` reads a sealed file's (address, app, host) from `log_file_sources` without opening it, and walks the file's index only when that list reaches the walk's limit (which triples a capped walk keeps follows the file's own index order) or is missing; at 50 million rows in 31 files, walking every file took 0.15 s warm and 3.8 s cold. A host name in `seen_names` is listed with the address of its first (app, address) pair, and the top-five lists of `error_figures` break ties by name. A sealed day file's ranges and row count come from the file list, and the file is opened only when a query reads it; `count` of a sealed file takes the file list's counts when the filter has no criterion but a time range that covers the whole file (by host only when every row in it has a host name, since a row without one is grouped by its address).
- **Day-file connections:** each thread keeps its own connections to the day files it reads (opened only when the file exists). `forget_connections` (a file deleted or replaced, and `reset_all_db_connections`) closes the calling thread's at once; every other thread sets its old ones aside at its next `connection()` call and closes them 3 minutes later (`RETIRED_CLOSE_SECONDS`, longer than the search limit), so a search or context that already holds one finishes. A connection unused for 10 minutes (`IDLE_CLOSE_SECONDS`) is set aside the same way. `open_day_connections` opens each file as the caller reaches it. A day's first write never adopts a file the file list does not hold: it is renamed `<name>.unlisted-<stamp>` with a warning; `run_db_query` passes its interrupt check to them, so the 2-minute search limit and a client going away stop a search in any part.
- **Writing**: new logs go only to day files (the store never adds a row to the legacy table; tests make legacy rows with `insert_legacy_rows` or `make_upgraded_with_legacy` in `backend/tests/db_helpers.py`, for the start-up screen only). `insert_rows` splits a batch by the UTC day of `received_at` and stores each day's rows in that day's file in one transaction; a batch that spans midnight writes two files. The first write of a day adds its file list row (state `open`, the only `logs.db` write ingest makes, once a day) and creates the file with the layout. Ids come from `next_ids`: the process reserves blocks of 100,000 from `log_id_state` in one small `logs.db` transaction and hands them out in memory (a restart leaves a harmless gap). If a file's write fails, the entries of files already committed keep their ids and the rest lose theirs; a retry skips entries that have an id, so no row is stored twice. `insert_rows_one_by_one` (the pipeline's fallback for a batch that fails as a whole) stores each row in a savepoint, repairing lone surrogates once and skipping a row that still fails; a busy file is rolled back and raised, with files already committed keeping their rows. A device time or receive time that cannot be read never drops a log: the receive time (or the current time) stands in. As in the legacy table, a field left out takes its default and an explicit `None` for `message` or `source_ip` fails `NOT NULL`. A day file made by a command run as root is given to `logs.db`'s owner. The web process is the only writer while it runs (`seed-logs` refuses while LogShed holds `.logshed.lock`), so ids increase in the order rows are stored in each file, which the full-text indexer relies on.
- **Relabels and deletes** run in each day file (newest first, every file in the file list): a relabel sets `host_id` or `app_id` (adding the name to the file's table) and replaces the changed rows' full-text entries; a delete removes the rows and their full-text entries (only rows already indexed have one). Each file commits in its own batches, so a crash leaves some files done and a rerun finishes the rest. A change to a sealed file rewrites its file list figures, counts and sources (`day_store.refresh_figures`). A filtered delete that leaves a day file before yesterday (UTC) with no logs deletes that file and its file list entry, as the prune would when it expires (`_delete_emptied_files`). Deleting every log deletes the day files before yesterday (UTC) whole and deletes the rows of today's and yesterday's files (a queued batch may still be written to them) row by row.
- **Compacting sparse day files** (`log_store.compact_sparse_sealed_files`). Each sealed day file before yesterday (UTC) with at least 25% of its pages on the freelist (`day_store.compact_if_sparse`, `SEALED_VACUUM_FREE_RATIO`; the free pages of every earlier delete count) is compacted, one at a time: a free disk headroom check (`check_vacuum_headroom`), FTS5 `optimize`, `VACUUM`, `PRAGMA wal_checkpoint(TRUNCATE)`, and its file list size (`refresh_figures`). Too little headroom or a failure logs a warning and leaves the file as is. It runs after every delete that removed logs, in the background under the shared operation lock as `compact-day-files` (`log_deletion.start_day_file_compaction`, so the delete's request does not wait and no prune, `execute_vacuum` or backup overlaps it), and in every prune; a delete that finds the lock taken leaves it to the next prune. Today's and yesterday's files are left, because a queued batch may still be written to them and `VACUUM` holds the file's write lock; a relabel of a file being compacted waits for it, for up to its `busy_timeout` (5 s).
- **Deleting a day file** (`day_store.delete_file`): the file list row is set to `deleting`, every thread's day-file connections are dropped, the file, `-wal` and `-shm` are deleted, then the file list row.
- **Long writes** (relabels, deletes, prunes) commit in batches. Deletes and prunes take a `between_batches` callback, which their callers set to `wait_for_ingest_write` so ingestion is not held up.

### 2.3c Day Files ([`backend/app/core/day_files.py`](../../backend/app/core/day_files.py))
Logs received on UTC day `D` are stored in `logs-D-UTC.db` beside `logs.db` (beside `DB_PATH`'s file when that is set), with its own `-wal` and `-shm` while open. The day comes from `received_at` (the server's clock), never from the device's `timestamp`, and is a UTC day so that no file is 23 or 25 hours long and a change of `TZ` renames nothing. `logs.db` keeps everything else, the file list (section 2.3a) and, after an upgrade from 1.3.x, the legacy `logs` table until the start-up screen converts or deletes it. A day file is readable alone: its lookup tables travel with it.

Each file's `PRAGMA user_version` is its layout version (1 in 1.4.0); a file in a newer layout is refused (`DayFileNewerThanAppError`). Layout 1:
```sql
CREATE TABLE hosts (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE apps (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE logs (
    id INTEGER PRIMARY KEY,          -- the global log id, given by the writer (no AUTOINCREMENT)
    ts INTEGER NOT NULL,             -- the log's own time, UTC microseconds (was timestamp)
    received_us INTEGER NOT NULL,    -- when LogShed received it, UTC microseconds (was received_at)
    source_ip TEXT NOT NULL,
    host_id INTEGER NOT NULL,        -- hosts.id; the name was source_alias ('' when the address has no alias)
    app_id INTEGER NOT NULL,         -- apps.id; the name was app_name
    source_kind INTEGER NOT NULL,    -- 1 syslog, 2 Docker, 3 HTTP ingest, 4 LogShed itself
    reported_host_id INTEGER,        -- hosts.id of the HOSTNAME a syslog sender reported; negated while its address has an alias
    facility INTEGER NOT NULL DEFAULT 1,
    severity INTEGER NOT NULL DEFAULT 6,
    message TEXT NOT NULL,
    raw TEXT,                        -- by raw_kind: 0 NULL (raw is message), 1 the prefix (raw is raw || message), 2 the whole line
    raw_kind INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_logs_time_sev ON logs(ts DESC, severity);
CREATE INDEX idx_logs_app_time ON logs(app_id, ts DESC);
CREATE INDEX idx_logs_host_time ON logs(host_id, ts DESC);
CREATE INDEX idx_logs_ip_app_host ON logs(source_ip, app_id, host_id, source_kind);
CREATE VIRTUAL TABLE logs_fts USING fts5(app_name, source_alias, message, content='', contentless_delete=1);
CREATE TABLE fts_index_state (id INTEGER PRIMARY KEY CHECK (id = 1), last_indexed_id INTEGER NOT NULL, updated_at INTEGER NOT NULL);
```
- **Stored forms.** Times are kept as integers and given back as `datetime.isoformat()` in UTC (`iso_sql` builds the same string in SQL, also for times before 1970). Host and app names become ids into the file's own tables, which never reuse an id. `raw` keeps only what `message` does not already hold, and is rebuilt byte for byte (`RAW_SQL`). A day file is about 55% of the size the same logs took in the legacy table (`.plans` storage design, measured in batch C).
- **Indexes.** Four instead of the legacy table's five: time, app, host, and (address, app, host, kind), which serves the host filter's address branch, relabels by address and the host and app lists (one index seek per distinct (address, app, host, kind)). The kind lets the host lists tell a Docker host's names from syslog names without the Docker host list (the facets class a name by the kinds of its day-file rows, and by name only when it has rows of kind 0), so a deleted Docker host's container logs stay listed under its name; it costs about 1.1 bytes per row (measured on 300,000 rows).
- **Full-text index.** Contentless (`content=''`), so it keeps no copy of the text and needs no triggers: the indexer adds each row with its text, and deletes remove rows by id (`contentless_delete=1`, SQLite 3.43 or later). The column names stay `app_name` and `source_alias`, so the search syntax (`host:`, `app:`) is unchanged.
- **Reported host names.** A syslog sender keeps the HOSTNAME it sent in `reported_host_id` (`abs()` gives the name); one whose address has no alias is shown by it (`host_id = reported_host_id`, "self-reported") unless a configured host uses that name, letter case ignored: a syslog host alias, a Docker host name (`load_docker_source_aliases`) or `logshed` (`load_taken_host_names` in `core/utils.py`). Then `host_id` is the address, so a device cannot pose as another host. The store returns `reported_host` and `host_self_reported` (`reported_host_id = host_id`). Stored rows follow configuration changes in the background (`follow_reported_names` in `services/alias_rename.py`): an address that gets an alias keeps its reported names hidden (`hide_reported_hosts` negates `reported_host_id`, so it never equals `host_id`; the collector stores the names of an aliased address the same way), and when the alias is deleted they are shown again and each row is named by its reported name where no configured host uses it, as the address's new logs are (`show_reported_hosts`), a name a syslog alias or Docker host starts using is withdrawn from other addresses' self-reported rows (`withdraw_reported_name`), and a name no configured host uses any more is shown again on the rows that reported it (`restore_reported_name`, which reads every row of every day file, as no index covers `reported_host_id`). `reported_hosts` in `logs.db` lists each (name, address) shown as self-reported, for the Console's host chips (`self_reported_sources` in the facets) and the self-reported rows of Settings > Sources (`GET /api/aliases/self-reported`): ingest writes a pair at most once an hour, an alias save deletes its address's pairs, and a prune deletes pairs not seen since the cutoff. Legacy rows have no reported name: a HOSTNAME stored before 1.4.0 stays as `source_alias` until retention removes it.
- **What the store returns:** ISO times, names and the whole `raw`, with the legacy column names, plus `source_kind`.

### 2.3d Sealing, Retention of Day Files and the Checks at Start-up
- **Sealing** (`day_store.seal`). When a UTC day has been over for 2 minutes and its file is fully indexed, the file is sealed: FTS5 `optimize` compacts its full-text index, its row count, id and time ranges, size and counts per hour x host x app x severity (`log_file_counts`, `hour` being the start of the hour of each log's own time, in epoch seconds) and its distinct (address, app, host, kind) (`log_file_sources`) are written to the file list, its state becomes `sealed`, then `PRAGMA optimize` and a WAL checkpoint. `FTSIndexWorker` does this after an indexing pass that left nothing to index, looking at most once a minute (`SEAL_CHECK_INTERVAL`); a pass paused for a compaction (`execute_vacuum`) or a delete does not seal. The day file's write lock is held from the check to the file list write, so no row can arrive between them. A batch written to a sealed day afterwards (a queue still draining after midnight) sets it back to `open`, so it is indexed and sealed again.
- **Open files' figures.** The writer does not keep the open files' figures as it goes: every storage snapshot (2.7) counts each open file and writes its row count, ranges and size, and every file's size, to the file list (`refresh_open_figures`).
- **Whole files expire** (`log_store.prune`): every file list entry whose whole UTC day is older than the cutoff is deleted (2.3b, "Deleting a day file"), including a file whose rows a delete has already removed and one left `deleting` by a crash.
- **Keeping or deleting the legacy table (2.0.0)** (`services/legacy_logs.py`; start-up stops at a screen while it holds rows, `docs/spec/architecture.md`, "Start-up States"). **Keep them**: `log_store.convert_legacy_chunk` reads 5,000 rows by id and `day_store.write_with_ids` stores each in the day file of its `received_at` day with its own id (`INSERT OR IGNORE`, so a chunk stored twice after a crash is stored once), and writes their `logs_fts` rows in the same transaction, raising the file's `last_indexed_id` to the highest converted id when it is lower: converted ids lie below every id handed out since v4 (`log_id_state.next_id` started above the legacy range), so the indexer, which goes up from `last_indexed_id`, would never reach them in a file that already has rows. A sealed day is opened again before it is written to, so a crash never leaves copies in a day the catalogue calls sealed. `source_kind` is 2 for a row whose `source_alias` is a Docker alias (`DOCKER_ALIASES_SQL`) or whose `source_ip` is `docker`, 4 for `127.0.0.1` with the alias `logshed` (how 1.3.x stored its own lines; syslog sent to `127.0.0.1` under host networking stays 1), and 1 for every other row (HTTP ingest rows were not marked); `reported_host_id` is NULL. After each chunk `/data/.legacy_logs_convert` holds the last id, the count done, and the table's count and highest id (a file that does not match the table is ignored). The file only says where to start: before the drop, `log_store.legacy_copies_on_disk` checkpoints each day file holding copies (`wal_checkpoint(FULL)`, since day files run `synchronous=NORMAL`) and counts its rows with ids up to the table's highest; when they are fewer than the table's rows (a progress file ahead of the day files, after a power loss or beside a restored table) the copy runs again from the start, and when a second pass is still short the conversion fails back to the screen with the table whole. Then `log_store.drop_legacy` drops the table as below without requiring it empty, `logs.db` is compacted (`VACUUM`, when `check_vacuum_headroom` allows) and the finished days are sealed; a failure in these last two only warns (the indexer seals later), so LogShed starts. The space figure is the legacy table's pages (`logs.db`'s pages in use less what `dbstat` gives the other tables), less the share already converted, plus twice the rest of `logs.db` and 100 MiB for the compaction. **Delete them**: the progress file is removed first (so a Delete stopped part way never tells **Keep them** to skip rows whose copies are gone), `log_store.delete_converted_legacy` deletes from every day file any rows with ids up to the table's highest (copies a stopped conversion made, found by reading each file, not the catalogue's id range; a file left empty is deleted), then the table is dropped and `logs.db` compacted.
- **Nothing but the start-up screen reads the legacy table** (2.0.0): searches, filters, counts, facets, context, relabels, deletes, prunes, figures and the indexer work on day files only. A database that still holds legacy rows stops at the screen until they are converted or deleted, so the code that served them is gone.
- **The end of the legacy table** (`log_store.drop_empty_legacy` and `drop_legacy`, called by the start-up screen: `legacy_logs.pending` drops an empty table at once, a conversion or a delete drops it after the copies are stored). It is dropped in one transaction with `logs_fts` (and its shadow tables), its triggers and `fts_index_state`, and its file list entry is deleted. The screen then compacts `logs.db` once with `execute_vacuum` (by then it holds settings and history, so this takes seconds); if `check_vacuum_headroom` finds too little room, it logs a warning and the space can be reclaimed later with `POST /api/v1/system/vacuum`.
- **At start-up** (`day_store.check_files`, before any worker starts): entries left `deleting` by a crash are finished, day files half built under a temporary name (`.logs-*.tmp`) are deleted, and day files beside the database that the file list does not list are named in one `WARNING` and never read or written: after a restore, or a run of 1.3.x, they may hold log ids that were handed out again.

### 2.4 Asynchronous FTS5 Indexing Model & Worker Architecture
- **Supervised Background Task:** `FTSIndexWorker` ([`backend/app/services/fts_indexer.py`](../../backend/app/services/fts_indexer.py)) runs as a supervised task under `_supervise_worker` in [`backend/app/main.py`](../../backend/app/main.py). Worker failures are isolated, logged, and restarted with exponential backoff.
- **Decoupled Ingestion Pipeline:** Ingestion tasks (`QueueConsumer`) commit raw log rows to the day files (2.3c) without waiting for FTS indexing.
- **Sealing:** a pass that leaves nothing to index also seals finished days (2.3d).
- **Per file:** each pass indexes one batch in each `open` day file with rows above its own `fts_index_state.last_indexed_id`, by `INSERT INTO logs_fts(rowid, app_name, source_alias, message) SELECT ... JOIN apps ... JOIN hosts ... WHERE logs.id > ? ORDER BY logs.id LIMIT ? RETURNING rowid`. `index_pending_logs` drains all of them.
- **Catch-Up Latency Target:** Catch-up latency target is <= 1000ms (empirically measured < 250ms).
- **Single-Statement Bulk Inserts with RETURNING rowid:**
  ```sql
  INSERT INTO logs_fts(rowid, app_name, source_alias, message)
  SELECT id, app_name, source_alias, message FROM logs
  WHERE id > ? ORDER BY id ASC LIMIT ?
  RETURNING rowid;
  ```
  Using `RETURNING rowid` allows the worker to atomically determine the highest rowid indexed in the batch and update `fts_index_state.last_indexed_id` within the same transaction.
- **Reactive Wake-Up & Fallback Polling:** `QueueConsumer` triggers `fts_indexer.notify_new_logs()` immediately upon committing a batch of logs to the database, waking up `FTSIndexWorker` via an internal `asyncio.Event` (`_wake_event`). A periodic polling interval (default 0.5s) serves as fallback in case of missed notifications, guaranteeing the <= 1000ms catch-up latency SLA.
- **Crash Resilience & State Tracking:** `fts_index_state.last_indexed_id` is committed atomically with each FTS insert batch. On worker crash or restart, indexing resumes from `last_indexed_id + 1`, eliminating duplicate or missing FTS rows.
- **Search Consistency Middleware:** When incoming search queries arrive at `/api/logs?query=...`, the middleware signals the supervised `FTSIndexWorker` via non-blocking event notification (`worker.notify_new_logs()`) to accelerate catch-up without stalling query execution threads. This ensures pending logs are indexed promptly while avoiding query latency bottlenecks under ingestion load.
- **Retention Coordination:** Retention pruning ([`backend/app/services/retention.py`](../../backend/app/services/retention.py)) first indexes pending logs (`index_pending_logs`) unless the caller asks not to, then deletes whole expired day files, so no log is purged unsearchable-then-orphaned in an index that outlives it: a file's index goes with the file.
- **Graceful Shutdown Sequencing:** Lifespan shutdown stops log collectors (`SyslogServer`, `DockerTailer`), flushes the multiline assembler, stops `QueueConsumer` (drains queue to DB), then stops `FTSIndexWorker` (flushes pending unindexed logs to `logs_fts`), followed by `PruneWorker`, `StorageMetricsWorker`, `AlertEvaluator`, `DailyDigestWorker`, notification executor, and flushes drop filter counts.

### 2.5 Thread-Local Connection Model & Concurrency
- **Thread-Local Connection Reuse:** In [`backend/app/api/deps.py`](../../backend/app/api/deps.py), synchronous database reads and writes are dispatched to worker threads via `run_db_query(fn, custom_db_path)` using `asyncio.to_thread()`. `get_thread_connection(db_path: Path) -> sqlite3.Connection` maintains a thread-local dictionary `_thread_local.connections` keyed by resolved database path, reusing connections across sequential queries on worker threads. When a worker thread ends (its executor shuts down), the connections it cached, to `logs.db` and to day files, are closed in that thread (`backend/app/core/thread_end.py`), because only the opening thread may close an SQLite connection.
- **One-Time Pragma Execution:** Pragmas and row factory are configured only once per newly opened thread connection:
  `PRAGMA journal_mode=WAL;`
  `PRAGMA synchronous=NORMAL;`
  `PRAGMA busy_timeout=5000;`
  `PRAGMA foreign_keys=ON;`
  `conn.row_factory = sqlite3.Row;`
- **Defensive Transaction Rollback Guard:** To prevent uncommitted transactions or dangling locks from leaking across thread pool invocations, `run_db_query` wraps query execution with defensive cleanup:
  ```python
  try:
      with conn:
          return fn(conn)
  finally:
      if conn.in_transaction:
          conn.rollback()
  ```
  This rollback guard prevents shared read locks on the WAL index (`-shm`) from blocking write checkpoints, allowing `PRAGMA wal_checkpoint(TRUNCATE)` to complete without contention.
- **Retiring Connections (`reset_all_db_connections`):** Connections are opened with `check_same_thread=True`, so only their own thread can close them. Each cached entry records the connection generation it was opened in; `reset_all_db_connections()` (called before `execute_vacuum` runs `VACUUM`) increments the generation and closes the calling thread's connections at once. Every other thread closes its stale connection and opens a fresh one the next time it calls `get_thread_connection`, so no query after a compact runs on a connection from before it. An idle thread keeps its old connection open until its next use.
- **Connection Teardown Hook:** `close_thread_local_connections()` closes all cached connections on the calling thread and clears the dictionary, ensuring clean test fixture teardown and process exit.

### 2.6 Retention Pruning
Day files go whole: every day file whose whole UTC day is older than the cutoff (`now - retention_days`) is deleted at once (2.3b, "Deleting a day file"; 2.3d), so a log is kept up to a day longer than the setting, counted from when LogShed received it, and its space comes back at once without `VACUUM`. The counts in the preview are the rows of those files.
1. Index the logs still waiting (`index_pending_logs(db_path)`) unless the caller asks not to, so everything is searchable before it is purged.
2. Delete the expired day files whole (`log_store.prune`), waiting between files (at most 1 s each) while a `QueueConsumer` batch is waiting for the write lock or being stored (`wait_for_ingest_write` in `backend/app/core/pipeline.py`), so ingestion writes between them.
3. Prune alert history and AI audit records older than the cutoff (all history follows the global `retention_days`):
   - Non-maintenance `alert_history` rows (alert firings, Daily Digest, On-Demand Analysis) are deleted when `triggered_at` is older than the cutoff.
   - Maintenance window rows are deleted when their session has ended and `ended_at` is older than the cutoff (a maintenance row whose session no longer exists falls back to `triggered_at`); running sessions are never deleted. Ended sessions older than the cutoff are then deleted too.
   - The `ai_audit_log` row linked by `ai_audit_id` is deleted with its history row unless a kept history row still references it. Unreferenced `ai_audit_log` rows older than the cutoff are deleted as well. Follow-up conversation threads in `ai_conversation_messages` are removed with their `ai_audit_log` row by cascade.
   - The prune result reports `deleted_logs` (logs only), `deleted_history` and `deleted_ai_audit` separately.
   - `drop_rule_daily_counts` rows for UTC days before the cutoff's day are deleted.
4. Compact the sealed day files a delete left sparse (`log_store.compact_sparse_sealed_files`; 2.3d). The full-text index of a file is compacted when the file is sealed, so nothing merges the index of a file in use.
5. Checkpoint and truncate the WAL:
   `PRAGMA wal_checkpoint(TRUNCATE);`
6. Delete database backups older than 30 days and stale temporary backup files (2.8).

Saving a lower retention does not prune by itself. Deletion happens at the next `PruneWorker` run (at startup, then 5 minutes after each UTC midnight, so a day file goes on the first run after its whole day passes the cutoff) or when the user chooses to purge immediately. `GET /api/maintenance/prune/preview` returns the counts a prune would delete using the same predicates, so the UI can confirm before anything is removed. The worker publishes its next scheduled run time in memory for the preview.

Deleting logs (`POST /api/logs/delete`, [`backend/app/services/log_deletion.py`](../../backend/app/services/log_deletion.py)) uses the same 5,000-row chunks (500 for a list of IDs alone) and waits for a pending ingest batch between them. A list of IDs together with other filters deletes only the listed logs that match the filters, which is what `POST /api/logs/delete/preview` counts. A filtered delete first indexes pending logs (a search-term delete matches only indexed rows), and each deleted row's full-text entry is removed with it in its day file.

Deleting every log (`delete_all` with no filter) deletes the day files before yesterday (UTC) whole and the rows of today's and yesterday's files in chunks (a queued batch may still be written to them): it first counts and deletes today's and yesterday's rows, then deletes the old files, because deleting a file drops every open day-file connection. Logs that arrive meanwhile have higher ids and are kept. `FTSIndexWorker` is paused during the delete (pauses nest, so a compaction running at the same time keeps it paused until both end) and then starts again, indexing the logs that arrived.

Database compaction (`execute_vacuum` in `services/retention.py`, called once automatically by the start-up screen after the legacy table is dropped, and via `POST /api/v1/system/vacuum`) pauses ingest writes and FTS indexing, then runs `wal_checkpoint(TRUNCATE)`, `VACUUM` and another checkpoint. `VACUUM` builds the repacked database in SQLite's temporary folder and, in WAL mode, then writes every page into the WAL, so at its peak it holds about twice the database's live data beside the original. `check_vacuum_headroom` measures the live data as `(page_count - freelist_count) * page_size` (`get_db_live_bytes`; the file's footprint if it cannot be read), so after the legacy table is dropped it asks only for what settings and history hold, and refuses first (`400`) when the disk of the database has less free space than twice the live data plus 100 MiB, or, when the temporary folder (`sqlite_temp_dir()`, chosen as SQLite chooses it: `SQLITE_TMPDIR`, `TMPDIR`, `/var/tmp`, `/usr/tmp`, `/tmp`) is on another filesystem, when either disk has less than the live data plus 100 MiB. The image keeps that folder beside the database (`SQLITE_TMPDIR`, see `architecture.md`), because the container's own filesystem is small and, on Unraid, shared by every container (`docker.img`).

### 2.7 Storage Metrics & Disk Monitoring
- **Sampling Strategy:** Background worker samples metrics hourly and immediately following any manual/automated prune event.
  - Bring the file list's figures for open day files up to date (2.3d), then compute the database disk footprint via `os.path.getsize()`: `logs.db` with its `-wal` and `-shm` (`main_db_size_bytes`), and every day file in the file list with its own (`day_files_size_bytes`). `db_size_bytes`, stored and reported everywhere, is their sum. The snapshot also carries the list of day files for the Storage page.
  - Read host mount capacity and free space using `shutil.disk_usage("/data")`.
  - Count logs (`count_logs` in `services/storage_metrics.py`): the count and the highest id are kept between snapshots, so a snapshot counts only the rows added since (a primary key range) instead of every row (about 1 s at 50 million logs). Pruning and log deletion call `note_logs_deleted()` before and after deleting, so the next snapshot counts every row again.
  - Record snapshot into `storage_metrics` table.
- **Metrics Retention:** Prune records from `storage_metrics` older than 30 days during the daily retention cleanup cycle.

### 2.8 Database Backups ([`backend/app/core/backup.py`](../../backend/app/core/backup.py))

**Before a migration.** When `0 < user_version < latest` (after the newer-database check), `run_migrations` makes one backup before the whole run of pending steps (for example v2 to v4 gives one archive), unless backups before upgrades are off: `AUTO_BACKUP_ON_MIGRATION` when set, otherwise the `backup_before_migration` row in `system_settings` (`"0"` is off; absent is on), read from the database being migrated. A fresh database (`user_version` 0) and `repair_v3` alone make none. If the backup cannot be made (too little space, or `OSError` or `sqlite3.Error` while writing), the partial file is deleted, one `WARNING` names the figures, and `MigrationBackupError` is raised before any step runs: the web process enters recovery mode ([architecture.md](architecture.md), "Start-up States"), and the `seed-logs` command prints it and exits 1. `reset-admin` migrates only a new database (`user_version` 0) and refuses a newer one; on an existing database it sets the password at the schema it is at, so it works in recovery mode and never runs an upgrade beside the web process. `run_migrations` also takes `progress(stage, done, total)` (`backup` in bytes, `migrate` in steps), a `MigrationRun` it fills with `from_version`, `target_version`, `current_version`, `stage` and `backup_path`, and a `cancel` event (`BackupCancelled` from the backup, `MigrationCancelled` before a step).

**Steps declare their needs** in `MIGRATION_NEEDS` (version to `MigrationNeeds`): `extra_space(db_size)`, bytes the step writes itself, which the backup leaves free; `backup_without_logs`, set on a step that changes no log rows and whose way back is a restore without logs; and `touches_day_files`, set on a step that changes the day files, so the backup before it holds them too (no step sets it yet: the backup before v4 holds `logs.db` only). The backup leaves the log tables out only when every pending step sets it; v4 to v6 do, v1 to v3 do not, so an install jumping from 1.2.x gets a full backup.

**Archive.** `backups/` beside the database file. Name `logshed-backup-<kind>-<UTC YYYYMMDD>T<HHMMSS>Z[-<n>].tar.gz`, where `<kind>` is `upgrade-<from release>-to-<version>[-settings]` or `manual-<version>` and `-2`, `-3` avoid a name already taken. `<version>` is `APP_VERSION` as `name_version` writes it (a leading `v` dropped, anything but letters, digits and dots turned into one `-`, `unknown` when nothing is left), so `1.4.0-beta.1` and `1.4.0-dev` stay as they are. `<from release>` is the release line of the schema upgraded from (`migrations.SCHEMA_RELEASES`: 1 is 1.1, 2 is 1.2, 3 is 1.3, 4 is 1.4, 5 is 1.5, 6 is 2.0; the newest line that runs each schema, since schema 1 ran on 1.0 and 1.1 too). Users see these instead of schema numbers: the card ("Before upgrade from 1.3.x to 1.4.0", "Manual, LogShed 1.4.0"), the upgrade status page, the recovery screen and notification, and `restore`'s output (which adds the schema in brackets). Names from the 1.4.0 previews (`pre-v<from>-to-v<to>`, `manual-v<schema>`) still match `ARCHIVE_NAME_RE` (tried first, so `manual-v4` is never read as a version `v4`), so they are listed (their schemas read through the same table), downloaded, deleted and expired as before; nothing renames them. The listing reads the name only: a new name gives `schema_version` and `target_schema` as null. `-settings` marks a backup without the logs (`METHOD_WITHOUT_LOGS`), so the listing's `logs_included` is false without unpacking the archive (the manifest is at its end); for an old `pre-v<from>-to-v<to>` name, `logs_included` comes from the same rule that chose the method (`backup_leaves_out_logs` over the steps after `<from>` up to `<to>`), so the previews' `pre-v3-to-v4` is settings only and `pre-v2-to-v4` is not. The card shows a "Settings only, no logs" badge and a line saying a restore brings back the settings, rules and history, but no logs, and the delete dialog says it too. A gzip (level 1) tar with the database under its own name, then `manifest.json`: `{"format": 1, "app_version", "created_at", "kind": "pre-migration" | "manual", "schema_version", "target_schema" (null for manual), "files": [{"name": "logs.db", "role": "main", "size_bytes", "omitted_tables"?}]}`. A manual backup (`day_files`) puts every day file its database copy's file list lists (`open` or `sealed`) before the database, each as a `files` entry `{"name": "logs-<day>-UTC.db", "role": "day", "day", "size_bytes"}`. `"format": 1` is a contract for restore code. `.secret_key` is never included. Written as `<name>.tmp`, `chmod 0640`, then renamed; a `backups/` folder LogShed creates gets mode `0750` (set outright, because `docker exec` runs with umask 0).

**Methods.**
- `locked_stream` (before a migration with logs): `wal_checkpoint(TRUNCATE)`, `BEGIN IMMEDIATE`, then a check that `logs.db-wal` is missing or empty; the file is then streamed in 4 MiB reads into the tar with no uncompressed copy, and `ROLLBACK` releases the lock. The checkpoint cannot run inside the transaction, so another process can commit in between; a non-empty WAL under the lock means that happened, and the backup falls back to `vacuum_into` (with its own space check).
- `vacuum_into` (the `backup` command): `VACUUM INTO '<name>.db.tmp'` from a read snapshot while writers carry on, then streamed into the tar and deleted. The SQLite backup API is not used: under constant ingest it restarts whenever the source changes.
- `without_logs`: a new database with every table, index and trigger of the source, and every row except those of `logs` and `logs_fts` (and its shadow tables) and of the pattern tables (`backup.PATTERN_TABLES`: their buckets grow with the log volume, and a restore of such a backup brings back no day files for them to count, so the worker starts from empty tables and no baseline), copied by `INSERT INTO ... SELECT` from the attached source in one read transaction, then `user_version`. `sqlite_sequence` is copied, so a restored database continues log ids after the old ones and `fts_index_state.last_indexed_id` stays valid. The manifest lists `omitted_tables`.
- Day files (manual backups): the database is copied by `vacuum_into` (or `without_logs`), never `locked_stream`, so its file list can be edited. Each listed day file is then copied in turn: when its `-wal` is empty after a read transaction has begun on it (a sealed file, checkpointed when it was sealed), the file itself is streamed inside that transaction, since a checkpoint does not write into a database file while a reader reads it without the WAL (`test_a_read_snapshot_keeps_a_file_still_while_it_is_written_and_checkpointed`); otherwise (today's file) a `VACUUM INTO` copy `<name>.day.tmp` is streamed and deleted. A listed file that is gone is skipped. Last, the copied database's file list is cut to the days archived, `log_id_state.next_id` is raised above the highest id in them (ids reserved after the database was copied may be in a day file copied later), and the database is streamed.
- Progress: an optional callback per read, counted over every file of the archive, and an `INFO` line about every 10% for archives of 256 MiB and more.

**Space.** Expired archives and stale `*.tmp` files are deleted first; no other archive is. Then `free >= needed + extra_space + floor`, where `needed` is `ceil(db_size * 0.30)` for `locked_stream` (the worst gzip -1 ratio measured was 0.229), `db_size` plus that for `vacuum_into`, and the non-log tables' `dbstat` size plus 30% for `without_logs`; with day files, also 30% of their total size and the size of the largest (its `VACUUM INTO` copy). `floor = max(2 GiB, min(10% of the filesystem, 20 GiB))`: `/data` often shares a small SSD with other containers, and the cap keeps a large, nearly full disk from refusing a small backup.

**Expiry.** `execute_prune` (2.6) deletes manual and pre-migration archives whose name matches the pattern and whose name time (or `mtime` if it does not parse) is more than 30 days old, and `*.tmp` files more than 24 hours old. A recent `*.tmp` can belong to a `backup` command still running in another process. Scheduled archives (`logshed-backup-scheduled-<version>(-settings)?-<stamp>.tar.gz`) are not expired by age; `prune_scheduled_backups` keeps the newest `keep_count` scheduled archives after each scheduled run without touching manual or pre-migration archives. Other files are left alone.

**Scheduled backups** (`services/backup_scheduler.py`). `BackupScheduleWorker` checks every 30 seconds whether a scheduled backup is due in the server's time zone (`TZ`). Off by default; configured via `GET/PUT /api/system/backups/schedule` (`system_settings` keys `backup_schedule_*`, also exported and imported by `config_transfer.py`). Enabling or changing the schedule sets `backup_schedule_armed_at` so it waits for the next scheduled slot. Each run takes the shared operation lock (`run_exclusive("backup", ...)`, deferring if busy), writes a settings-only archive (`METHOD_WITHOUT_LOGS`, clearing `log_files` for day files so a restore stays consistent) or a full archive (`METHOD_VACUUM_INTO`, `day_files=True`) when `include_logs` is opted in, checks the free-space floor, stores the last run time, status and error/filename in `system_settings`, then prunes older scheduled archives past `keep_count` (1-30; a failed prune is logged and tried again after the next run). A failed backup is recorded too and not retried: the next one runs at the next scheduled time. A run that raises (so its outcome may not be stored and the backup may still look due) holds the worker off for an hour, or until a schedule change wakes it, so an unwritable database does not mean a backup every few seconds.

**From the web UI** (`api/backups.py`). `POST /api/system/backups` makes a manual backup with day files. It checks the space for `vacuum_into` with the day files (`400` with the figures), takes the shared operation lock as `backup` (`start_exclusive`, so `409` while a prune, compaction or backup runs, and they get `409` while it runs) and returns `202` with the job at once. The job (`idle`, `running` with `stage` `copying` then `compressing` and byte `done`/`total`, `done` with `filename` and `size_bytes`, or `failed` with `error`) lives in the process and is read with `GET /api/system/backups/current`. The list reads only the folder and the names (newest first); a name must match the archive pattern exactly, and download and delete also require a regular file whose resolved parent is the backups folder (no symlink).

**`python -m app.cli restore <archive> [--db-path]`** (`core/restore.py`). For a stopped LogShed: the web process holds a shared `flock` on `.logshed.lock` beside the database for as long as its lifespan runs (and refuses to start while it is held exclusively), and the restore takes it exclusively without waiting, then checks that `BEGIN IMMEDIATE` succeeds at once (another process writing). `<archive>` is a path or a name in `backups/`. One streaming pass (`r|gz`): the database member (a plain name ending `.db`: no `/`, no leading dot) goes to `.restore-<stamp>.db.tmp` beside the database and each day file member (`logs-<day>-UTC.db`) to `.restore-<stamp>.db.tmp.<name>.tmp`, each after a check that its size plus 256 MiB is free; any other member, or one twice, refuses the archive. Then `manifest.json` is read. Refused, with every `.tmp` deleted and the data folder untouched: `format` above 1, a `files` entry with `role` `main` that does not name the database member or its exact size, day file members and `role` `day` entries that do not match one for one (name, `day` and exact size), a `schema_version` above the newest migration, a database copy that does not open, whose `integrity_check` is not `ok` or whose `user_version` differs from the manifest, or a day file copy whose `integrity_check` is not `ok` or whose layout is not one this image reads. Then, with `SIGTERM` and `SIGINT` blocked, the current database and every day file beside it are checkpointed (`TRUNCATE`) and moved, each with its `-wal` (`-shm` deleted), into a folder `before-restore-<stamp>/` (mode `0750`, given to the old database's owner when run as root) and kept, and the copies are renamed into place with mode `0640`. So the data folder holds exactly the archive's files: a day file it does not hold would carry log ids the restored database hands out again (a backup without day files, such as the one before v4, moves every day file aside). Exit 1 with "Nothing was changed." on any refusal. The CLI turns `SIGTERM` into `SystemExit` so the copies are deleted; stale `.restore-*.tmp` files are deleted under the exclusive lock at the start of each restore. A successful restore removes `.migration_failed`. An older schema is migrated (and backed up) at the next start.

**`python -m app.cli backup [--db-path]`.** Defaults to `get_db_path()`. A manual backup with day files; uses `vacuum_into`, so the running app keeps writing; it cannot use `run_exclusive` (that guard lives in the web process) and does not need it, since a prune or compaction at the same time only costs space. It prints the path, size and expiry; with too little space it exits 1 and says to stop the container and copy `/data`. Run as root (`docker exec`), it gives the `backups/` folder it creates, the `.db.tmp` and the archive to the owner of `logs.db`.
