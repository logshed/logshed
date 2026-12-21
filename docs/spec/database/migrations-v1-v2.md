# Schema migrations v1 and v2

## Core DDL (Migration v1)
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

## Schema Migration v2 (LogShed v1.2.0 Upgrade)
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
   Later migrations add `display_order` (v3) and `pattern_template` (v6: the log pattern a regular expression rule was made from, see [Schema Migration v6](migrations-v4-v6.md#schema-migration-v6-logshed-200)). `source_pattern` and `app_pattern` each hold a comma-separated list of patterns (`*` and `?` wildcards; one pattern is a list of one), stored trimmed, without empty entries or repeats that differ only in letter case, joined with `", "`; `NULL` matches every host or app. The API's 255-character limit applies to the whole list.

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
   Since migration v3, names are unique ignoring case (`idx_saved_views_name_nocase`, see [Schema Migration v3](migrations-v3.md)).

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
   A new-pattern rule (`rule_type` `new_pattern`) matches new patterns (see Log patterns, New patterns in [Schema Migration v6](migrations-v4-v6.md#schema-migration-v6-logshed-200)), not logs: it is stored with no pattern, a count of 1 and `filter_severity` 3 when none is sent; its firing's `alert_history` row has the number of patterns as `trigger_count`, the first template (redacted) as `sample_log`, the redacted list as `incident_summary` (followed by the AI diagnosis), and `trigger_host` and `trigger_app` set only when every pattern has the same one. A quiet-source rule (`rule_type` `silence`) matches no log, so it has no pattern or severity, a count of 1 and no AI enrichment; `window_seconds` is how long a source must send nothing (300 to 604800), and `filter_app` lists exact app names. Its firings add 1 to `trigger_count` and set `last_triggered_at`, but not `suppress_until`: each quiet spell is reported once (see `alert_silence_state` below). Each firing stores `last_triggered_at` and `suppress_until` and adds 1 to `trigger_count` (`trigger_count = trigger_count + 1`), rather than writing the count the evaluator holds in memory, so a reset (`POST /api/alerts/rules/reset`, or one rule's) is not undone by a firing whose rule was loaded before it.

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
   What each quiet-source rule has reported, written by `SilenceWatcher` ([`backend/app/services/silence_watcher.py`](../../../backend/app/services/silence_watcher.py)) when it changes, and read back at start-up so a restart repeats no notice and keeps a pending recovery:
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
   When a threshold rule that counts per host, per app or per host and app fires, the cooldown of the bucket that fired, written by `AlertEvaluator` ([`backend/app/services/alert_evaluator.py`](../../../backend/app/services/alert_evaluator.py)) with the rule's trigger state and read back whenever the rules are loaded, so a restart does not let every bucket fire again at once:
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
