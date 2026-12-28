"""
Lightweight SQLite migration runner for LogShed.

This module provides a simple mechanism to manage SQLite database schema versions
using `PRAGMA user_version`. It ensures that database schemas are set up
and upgraded sequentially during application startup.

It uses the standard library `sqlite3` module exclusively and is designed to
be executed synchronously (e.g., via `asyncio.to_thread` from an async context).
All database connections opened through this module will automatically have WAL
mode and other performance pragmas enabled.

Each migration, together with its `user_version` bump, runs in one explicit
`BEGIN IMMEDIATE` transaction, so a crash part way through leaves the previous
version intact. Statements run one at a time through `execute()`: `executescript()`
would commit the open transaction first and run the script in autocommit mode.

Before the pending steps of an existing database run, the database is backed up once
(`core/backup.py`), unless backups before upgrades are turned off (AUTO_BACKUP_ON_MIGRATION, or
the `backup_before_migration` setting when the variable is not set).
"""

import ipaddress
import json
import logging
import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Union

from app.core import backup as db_backup
from app.core import day_files
from app.core.config import (
    parse_bool,
    resolve_backup_before_migration,
)
from app.version import APP_VERSION

logger = logging.getLogger(__name__)

def get_connection(db_path: Union[str, Path], check_same_thread: bool = False) -> sqlite3.Connection:
    """
    Open a SQLite database connection and configure WAL mode pragmas.

    Args:
        db_path: Path to the SQLite database file.
        check_same_thread: If False, allow SQLite connection reuse across threads.

    Returns:
        A configured sqlite3.Connection instance.
    """
    conn = sqlite3.connect(str(db_path), check_same_thread=check_same_thread)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    # Ensure foreign keys are enforced
    conn.execute("PRAGMA foreign_keys=ON;")
    # Overwrite deleted text with zeros: SQLite's own default depends on how it was built
    conn.execute("PRAGMA secure_delete=ON;")
    return conn

def get_user_version(conn: sqlite3.Connection) -> int:
    """
    Read the current `PRAGMA user_version` from the database.

    Args:
        conn: The active sqlite3 connection.

    Returns:
        The current schema version as an integer.
    """
    cursor = conn.execute("PRAGMA user_version;")
    result = cursor.fetchone()
    return result[0] if result else 0

def set_user_version(conn: sqlite3.Connection, version: int) -> None:
    """
    Set the `PRAGMA user_version` in the database.

    Args:
        conn: The active sqlite3 connection.
        version: The new version integer to set.
    """
    conn.execute(f"PRAGMA user_version = {version};")


def _run_script(conn: sqlite3.Connection, script: str) -> None:
    """
    Run a multi-statement SQL script one statement at a time with `execute()`, so the
    statements join the caller's open transaction. Statements are split where
    `sqlite3.complete_statement` says one ends, which keeps trigger bodies whole.
    Each statement must end on its own line.
    """
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            conn.execute(buffer)
            buffer = ""
    if buffer.strip():
        raise ValueError(f"Incomplete SQL statement in migration script: {buffer.strip()[:80]}")


def migrate_v1(conn: sqlite3.Connection) -> None:
    """
    Execute the full v1 DDL schema. This is Migration 1.

    Args:
        conn: The active sqlite3 connection.
    """
    logger.info("Running migration v1...")
    _run_script(conn, '''
CREATE TABLE IF NOT EXISTS logs (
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

CREATE INDEX IF NOT EXISTS idx_logs_time_sev ON logs(timestamp DESC, severity);
CREATE INDEX IF NOT EXISTS idx_logs_app_time ON logs(app_name, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_logs_src_time ON logs(source_alias, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_logs_source_ip ON logs(source_ip);
CREATE INDEX IF NOT EXISTS idx_logs_source_app_ip ON logs(source_alias, app_name, source_ip);

CREATE VIRTUAL TABLE IF NOT EXISTS logs_fts USING fts5(
    app_name,
    source_alias,
    message,
    content='logs',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS logs_ai AFTER INSERT ON logs BEGIN
    INSERT INTO logs_fts(rowid, app_name, source_alias, message)
    VALUES (new.id, new.app_name, new.source_alias, new.message);
END;

CREATE TRIGGER IF NOT EXISTS logs_ad AFTER DELETE ON logs BEGIN
    INSERT INTO logs_fts(logs_fts, rowid, app_name, source_alias, message)
    VALUES('delete', old.id, old.app_name, old.source_alias, old.message);
END;

CREATE TRIGGER IF NOT EXISTS logs_au AFTER UPDATE ON logs BEGIN
    INSERT INTO logs_fts(logs_fts, rowid, app_name, source_alias, message)
    VALUES('delete', old.id, old.app_name, old.source_alias, old.message);
    INSERT INTO logs_fts(rowid, app_name, source_alias, message)
    VALUES (new.id, new.app_name, new.source_alias, new.message);
END;

CREATE TABLE IF NOT EXISTS host_aliases (
    ip TEXT PRIMARY KEY,
    alias TEXT NOT NULL,
    notes TEXT,
    created_at DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS storage_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at DATETIME NOT NULL,
    db_size_bytes INTEGER NOT NULL,
    disk_free_bytes INTEGER NOT NULL,
    disk_total_bytes INTEGER NOT NULL,
    total_logs_count INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_storage_metrics_time ON storage_metrics(recorded_at DESC);

CREATE TABLE IF NOT EXISTS ai_audit_log (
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

CREATE TABLE IF NOT EXISTS admin_auth (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    password_hash TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);

CREATE TABLE IF NOT EXISTS system_settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at DATETIME NOT NULL,
    is_encrypted BOOLEAN DEFAULT 0
);

INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted)
VALUES ('retention_days', '14', datetime('now'), 0);
''')


# Registry of migrations to run. Must be ordered by version ascending.
def migrate_v2(conn: sqlite3.Connection) -> None:
    """
    Execute Migration 2: Decoupled asynchronous FTS5 indexing, drop rules, saved views,
    notification channels, and alert rules (LogShed v1.2.0 upgrade).
    - Drop synchronous logs_ai trigger on logs.
    - Create fts_index_state tracking table and initialize last_indexed_id.
    - Recreate logs_ad and logs_au with WHEN condition guarding against unindexed rows.
    - Create drop_rules, saved_views, notification_channels, alert_rules, and alert_history tables.
    - Add trigger_source column to ai_audit_log if not present.
    - Clamp future-dated log timestamps to received_at.
    - Backfill historical on-demand ai_audit_log entries into alert_history.
    """
    logger.info("Running migration v2...")
    _run_script(conn, '''
DROP TRIGGER IF EXISTS logs_ai;

CREATE TABLE IF NOT EXISTS fts_index_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_indexed_id INTEGER NOT NULL DEFAULT 0,
    updated_at DATETIME NOT NULL
);

INSERT OR IGNORE INTO fts_index_state (id, last_indexed_id, updated_at)
VALUES (1, (SELECT COALESCE(MAX(id), 0) FROM logs), datetime('now'));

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
    VALUES (new.id, new.app_name, new.source_alias, new.message);
END;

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

CREATE TABLE IF NOT EXISTS saved_views (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    query_params TEXT NOT NULL,
    is_pinned BOOLEAN NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_saved_views_pinned ON saved_views(is_pinned, name);

CREATE TABLE IF NOT EXISTS notification_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    is_enabled BOOLEAN NOT NULL DEFAULT 1,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notification_channels_enabled ON notification_channels(is_enabled);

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
    created_at DATETIME NOT NULL
);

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
    triggered_at DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_alert_history_triggered_at ON alert_history(triggered_at DESC);
CREATE INDEX IF NOT EXISTS idx_alert_history_rule_time ON alert_history(rule_id, triggered_at DESC);
CREATE INDEX IF NOT EXISTS idx_alert_history_rule_name ON alert_history(rule_name, triggered_at DESC);
CREATE INDEX IF NOT EXISTS idx_alert_history_ai_audit_id ON alert_history(ai_audit_id);

INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted)
VALUES ('daily_digest_enabled', '0', datetime('now'), 0);
INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted)
VALUES ('daily_digest_schedule_time', '09:00', datetime('now'), 0);
INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted)
VALUES ('retention_days', '14', datetime('now'), 0);

CREATE INDEX IF NOT EXISTS idx_logs_source_app_ip ON logs(source_alias, app_name, source_ip);
''')

    # Add trigger_source column to existing v1 ai_audit_log table if not already present
    cur = conn.execute("PRAGMA table_info(ai_audit_log);")
    existing_columns = {row[1] for row in cur.fetchall()}
    if "trigger_source" not in existing_columns:
        conn.execute("ALTER TABLE ai_audit_log ADD COLUMN trigger_source TEXT NOT NULL DEFAULT 'on-demand'")

    # Defensively clamp future-dated timestamps using indexed timestamp bounds
    # to avoid expensive full-table scans across historical logs on boot.
    conn.execute(
        "UPDATE logs SET timestamp = received_at "
        "WHERE timestamp > strftime('%Y-%m-%dT%H:%M:%S', 'now', '+1 minute') AND timestamp > received_at;"
    )

    # Backfill on-demand ai_audit_log entries into alert_history
    conn.execute("""
        INSERT INTO alert_history (
            rule_id, rule_name, channel_id, trigger_count, sample_log,
            incident_summary, ai_enrichment, ai_model, ai_audit_id, triggered_at
        )
        SELECT
            NULL,
            'On-Demand Analysis',
            NULL,
            a.log_count,
            NULL,
            a.response_text,
            1,
            a.model,
            a.id,
            a.timestamp
        FROM ai_audit_log a
        WHERE (a.trigger_source = 'on-demand' OR a.trigger_source IS NULL)
          AND NOT EXISTS (
              SELECT 1 FROM alert_history h WHERE h.ai_audit_id = a.id
          );
    """)


SAVED_VIEW_NAME_MAX_LENGTH = 100
UNTITLED_SAVED_VIEW_NAME = "Untitled view"
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _nocase_key(name: str) -> str:
    """Fold a name the way SQLite COLLATE NOCASE compares it (ASCII letters only)."""
    return name.translate(_ASCII_LOWER)


def _numbered_name(base: str, number: int) -> str:
    """`<base> (<number>)`, shortening the base so the result fits the saved view name limit."""
    suffix = f" ({number})"
    if len(base) + len(suffix) > SAVED_VIEW_NAME_MAX_LENGTH:
        base = base[: SAVED_VIEW_NAME_MAX_LENGTH - len(suffix)].rstrip()
    return f"{base}{suffix}"


def dedupe_saved_view_names(conn: sqlite3.Connection) -> None:
    """
    Make saved view names unique ignoring case, then add the unique index that keeps them so.
    Idempotent and cheap, so it runs from both migrate_v3 and repair_v3 inside their transaction.
    - Trim every name; an empty name becomes "Untitled view".
    - Group names with the COLLATE NOCASE rule. In each group the lowest id keeps its name and
      each later view, in id order, becomes "<its name> (2)", "(3)" and so on, taking the next
      number that no other name uses.
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='saved_views';"
    ).fetchone()
    if not exists:
        return

    rows = [(row[0], row[1] or "") for row in conn.execute("SELECT id, name FROM saved_views ORDER BY id;")]
    trimmed = [(view_id, name.strip() or UNTITLED_SAVED_VIEW_NAME) for view_id, name in rows]

    # The first (lowest id) view of each group keeps its name; every kept name is reserved.
    taken: set[str] = set()
    later: list[tuple[int, str]] = []
    for view_id, name in trimmed:
        key = _nocase_key(name)
        if key in taken:
            later.append((view_id, name))
        else:
            taken.add(key)

    new_names = dict(trimmed)
    for view_id, base in later:
        number = 2
        while _nocase_key(candidate := _numbered_name(base, number)) in taken:
            number += 1
        taken.add(_nocase_key(candidate))
        new_names[view_id] = candidate

    changes = [(new_names[view_id], view_id) for view_id, name in rows if new_names[view_id] != name]
    if changes:
        # Drop the index while renaming: rows are updated one at a time, so a repair of names
        # that collide only after trimming could otherwise clash before every rename has landed.
        conn.execute("DROP INDEX IF EXISTS idx_saved_views_name_nocase;")
        conn.executemany("UPDATE saved_views SET name = ? WHERE id = ?;", changes)
        logger.info(f"Renamed {len(changes)} saved views whose names were duplicates")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_saved_views_name_nocase ON saved_views(name COLLATE NOCASE);"
    )


def migrate_v3(conn: sqlite3.Connection) -> None:
    """
    Execute Migration 3: Configurable rule ordering, external API tokens,
    multi-session maintenance tracking, multi-host Docker endpoints, and persistent system identity settings
    (LogShed v1.3.0 upgrade).
    - Add display_order column to drop_rules and alert_rules.
    - Backfill display_order from existing rule IDs.
    - Create composite indexes for ordered evaluation.
    - Create api_tokens table for Bearer token authentication.
    - Create maintenance_sessions table for concurrent maintenance tracking, including audit columns
      (ended_at, end_reason, dropped_count, trigger_label) and link alert_history rows via maintenance_session_id.
    - Add alert_history.sample_log_id: the id of the log that triggered a rule alert (the sample log), so
      the Console can open on it. Not a foreign key: the log can be pruned or deleted before the alert.
    - Create docker_endpoints table and seed default primary Docker host.
    - Create ai_conversation_messages table for AI follow-up conversation threads
      (cascade-deleted with their ai_audit_log entry).
    - Ensure persistent server_name and instance_id in system_settings.
    - Make saved view names unique ignoring case and add idx_saved_views_name_nocase
      (dedupe_saved_view_names).
    - Remove a stored OpenAI model gpt-4o (the 1.2.x default, shut down by OpenAI on 2027-01-14), so
      OpenAI uses the current default model.
    """
    logger.info("Running migration v3...")
    cur = conn.execute("PRAGMA table_info(drop_rules);")
    drop_cols = {row[1] for row in cur.fetchall()}
    if "display_order" not in drop_cols:
        conn.execute("ALTER TABLE drop_rules ADD COLUMN display_order INTEGER NOT NULL DEFAULT 0;")
        conn.execute("UPDATE drop_rules SET display_order = id WHERE display_order = 0;")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_drop_rules_order ON drop_rules(is_enabled, display_order ASC, id ASC);")

    cur = conn.execute("PRAGMA table_info(alert_rules);")
    alert_cols = {row[1] for row in cur.fetchall()}
    if "display_order" not in alert_cols:
        conn.execute("ALTER TABLE alert_rules ADD COLUMN display_order INTEGER NOT NULL DEFAULT 0;")
        conn.execute("UPDATE alert_rules SET display_order = id WHERE display_order = 0;")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_alert_rules_order ON alert_rules(is_enabled, display_order ASC, id ASC);")

    cur = conn.execute("PRAGMA table_info(alert_history);")
    history_cols = {row[1] for row in cur.fetchall()}
    if "maintenance_session_id" not in history_cols:
        conn.execute("ALTER TABLE alert_history ADD COLUMN maintenance_session_id TEXT;")
    if "sample_log_id" not in history_cols:
        conn.execute("ALTER TABLE alert_history ADD COLUMN sample_log_id INTEGER;")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_alert_history_maint_session ON alert_history(maintenance_session_id);")

    _run_script(conn, '''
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
    ended_at DATETIME,
    end_reason TEXT,
    dropped_count INTEGER NOT NULL DEFAULT 0,
    trigger_label TEXT
);

CREATE INDEX IF NOT EXISTS idx_maint_sessions_active ON maintenance_sessions(is_active, expires_at);

CREATE TABLE IF NOT EXISTS docker_endpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    source_alias TEXT NOT NULL DEFAULT 'docker',
    enabled INTEGER NOT NULL DEFAULT 1,
    tls_enabled INTEGER NOT NULL DEFAULT 0,
    ca_cert TEXT,
    client_cert TEXT,
    client_key TEXT,
    exclude_containers TEXT NOT NULL DEFAULT '',
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    verify_hostname INTEGER NOT NULL DEFAULT 1
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_docker_endpoints_name ON docker_endpoints(name);
CREATE INDEX IF NOT EXISTS idx_docker_endpoints_enabled ON docker_endpoints(enabled);

CREATE TABLE IF NOT EXISTS ai_conversation_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_id INTEGER NOT NULL REFERENCES ai_audit_log(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    tokens_in INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    tokens_thoughts INTEGER NOT NULL DEFAULT 0,
    tokens_used INTEGER NOT NULL DEFAULT 0,
    model TEXT NOT NULL,
    created_at DATETIME NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_conversation_audit_id ON ai_conversation_messages(audit_id, created_at ASC);

INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted)
VALUES ('server_name', 'LogShed', datetime('now'), 0);
''')
    cur = conn.execute("SELECT id FROM docker_endpoints WHERE id = 1 OR name = 'Primary Docker';")
    if not cur.fetchone():
        cur = conn.execute("SELECT key, value FROM system_settings WHERE key IN ('enable_docker', 'docker_source_alias', 'docker_exclude_containers');")
        db_settings = dict(cur.fetchall())
        enable_docker_val = db_settings.get("enable_docker", os.environ.get("ENABLE_DOCKER"))
        enabled = 1 if parse_bool(enable_docker_val, True) else 0
        docker_source_alias = db_settings.get("docker_source_alias", os.environ.get("DOCKER_SOURCE_ALIAS", "docker")) or "docker"
        docker_exclude_containers = db_settings.get("docker_exclude_containers", os.environ.get("DOCKER_EXCLUDE_CONTAINERS", "")) or ""
        docker_host = os.environ.get("DOCKER_HOST", "unix:///var/run/docker.sock") or "unix:///var/run/docker.sock"

        conn.execute(
            """
            INSERT INTO docker_endpoints (
                id, name, url, source_alias, enabled, tls_enabled, exclude_containers, created_at, updated_at
            ) VALUES (1, 'Primary Docker', ?, ?, ?, 0, ?, datetime('now'), datetime('now'));
            """,
            (docker_host, docker_source_alias, enabled, docker_exclude_containers),
        )

    cur = conn.execute("SELECT value FROM system_settings WHERE key = 'instance_id';")
    row = cur.fetchone()
    if not row or not row[0]:
        inst_id = str(uuid.uuid4())
        conn.execute(
            "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES ('instance_id', ?, datetime('now'), 0);",
            (inst_id,),
        )

    # gpt-4o was the default OpenAI model up to 1.2.x, and saving the settings page stored it even
    # when nobody had chosen it. OpenAI shuts it down on 2027-01-14, so a stored gpt-4o is removed
    # once and OpenAI follows LogShed's current default model.
    cleared = conn.execute(
        "DELETE FROM system_settings WHERE key = 'ai_model_openai' AND value = 'gpt-4o';"
    ).rowcount
    cleared += conn.execute(
        "DELETE FROM system_settings WHERE key = 'ai_model' AND value = 'gpt-4o' "
        "AND (SELECT value FROM system_settings WHERE key = 'ai_provider') = 'openai';"
    ).rowcount
    if cleared:
        logger.info("Removed the stored OpenAI model gpt-4o (OpenAI shuts it down on 2027-01-14); OpenAI now uses the default model.")

    dedupe_saved_view_names(conn)


# Where secrets are stored encrypted: (table, key column, value column, extra condition)
_ENCRYPTED_VALUES = (
    ("system_settings", "key", "value", "is_encrypted = 1"),
    ("notification_channels", "id", "url", None),
    ("docker_endpoints", "id", "client_key", None),
)


def _reencrypt_stored_secrets(conn: sqlite3.Connection) -> None:
    """
    Re-encrypt every stored secret in the current format (AES-256-GCM under the stored-secrets key)
    when an older key wrote it: the single pre-1.4.0 key (v4) or the 1.4.0 to 1.5.x Fernet key (v6).
    A value no key can read was already unusable before the upgrade: it is left as it is, and named
    in a warning, rather than stopping the upgrade.
    """
    from app.core.security import reencrypt_stored_secret

    moved = 0
    for table, id_col, value_col, condition in _ENCRYPTED_VALUES:
        where = f"{value_col} IS NOT NULL AND {value_col} != ''" + (f" AND {condition}" if condition else "")
        rows = conn.execute(f"SELECT {id_col}, {value_col} FROM {table} WHERE {where};").fetchall()
        for row_id, value in rows:
            new_value = reencrypt_stored_secret(value)
            if new_value is None:
                logger.warning(
                    f"Could not read the stored secret {table}.{value_col} for {id_col} {row_id!r} with the "
                    "encryption key; it was left as it is. Enter it again in the web interface."
                )
            elif new_value != value:
                conn.execute(f"UPDATE {table} SET {value_col} = ? WHERE {id_col} = ?;", (new_value, row_id))
                moved += 1
    if moved:
        logger.info(f"Re-encrypted {moved} stored secrets with AES-256-GCM.")


LOG_CATALOGUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS log_files (
    day TEXT PRIMARY KEY,
    file_name TEXT NOT NULL,
    layout INTEGER NOT NULL,
    state TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    min_id INTEGER,
    max_id INTEGER,
    min_ts INTEGER,
    max_ts INTEGER,
    size_bytes INTEGER,
    sealed_at TEXT
);
CREATE TABLE IF NOT EXISTS log_file_counts (
    day TEXT NOT NULL REFERENCES log_files(day) ON DELETE CASCADE,
    hour INTEGER NOT NULL,
    host TEXT NOT NULL,
    app TEXT NOT NULL,
    severity INTEGER NOT NULL,
    count INTEGER NOT NULL,
    PRIMARY KEY (day, hour, host, app, severity)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS log_file_sources (
    day TEXT NOT NULL REFERENCES log_files(day) ON DELETE CASCADE,
    source_ip TEXT NOT NULL,
    app TEXT NOT NULL,
    host TEXT NOT NULL,
    source_kind INTEGER NOT NULL,
    PRIMARY KEY (day, source_ip, app, host, source_kind)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS log_id_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    next_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS reported_hosts (
    name TEXT NOT NULL,
    source_ip TEXT NOT NULL,
    last_seen_us INTEGER NOT NULL,
    PRIMARY KEY (name, source_ip)
) WITHOUT ROWID;
"""

# When each source (address and kind of source) last sent a log, saved by
# services/source_activity.py once a minute; rows outlive the logs, so "last seen" survives retention
SOURCE_LAST_SEEN_SCHEMA = """
CREATE TABLE IF NOT EXISTS source_last_seen (
    source_ip TEXT NOT NULL,
    source_kind INTEGER NOT NULL,
    last_seen_us INTEGER NOT NULL,
    PRIMARY KEY (source_ip, source_kind)
) WITHOUT ROWID;
"""


def _stored_time_us(value: Optional[str]) -> Optional[int]:
    """A legacy timestamp in microseconds, or None when it is missing or unreadable."""
    if not value:
        return None
    try:
        return day_files.iso_to_us(str(value))
    except (ValueError, OverflowError):
        return None


def _register_legacy_logs(conn: sqlite3.Connection) -> None:
    """
    List the logs table every earlier version wrote as the 'legacy' entry of the day-file
    catalogue, and start the log id counter after its highest id. Every figure comes from the
    primary key or the timestamp index, so this is quick whatever the size of the table; the
    rows themselves are not touched.
    """
    count = conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0]
    min_id, max_id = conn.execute("SELECT MIN(id), MAX(id) FROM logs").fetchone()
    min_ts = conn.execute("SELECT MIN(timestamp) FROM logs").fetchone()[0]
    max_ts = conn.execute("SELECT MAX(timestamp) FROM logs").fetchone()[0]
    conn.execute(
        "INSERT INTO log_files (day, file_name, layout, state, row_count, min_id, max_id, min_ts, max_ts) "
        "VALUES (?, ?, 0, 'legacy', ?, ?, ?, ?, ?);",
        (day_files.LEGACY_DAY, "logs.db", count, min_id, max_id, _stored_time_us(min_ts), _stored_time_us(max_ts)),
    )
    sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'logs';").fetchone()
    next_id = max(sequence[0] if sequence else 0, max_id or 0) + 1
    conn.execute("INSERT INTO log_id_state (id, next_id) VALUES (1, ?);", (next_id,))


def _add_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """Add a column unless the table has it already."""
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table});").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition};")


def _store_alert_pattern_choice(conn: sqlite3.Connection) -> None:
    """Add alert_rules.is_regex, set for each rule from how its pattern has been read so far."""
    from app.core.regex_validator import alert_pattern_looks_like_regex

    columns = {row[1] for row in conn.execute("PRAGMA table_info(alert_rules);").fetchall()}
    if "is_regex" in columns:
        return
    conn.execute("ALTER TABLE alert_rules ADD COLUMN is_regex BOOLEAN NOT NULL DEFAULT 0;")
    regex_ids = [
        (rule_id,)
        for rule_id, pattern in conn.execute("SELECT id, match_pattern FROM alert_rules;").fetchall()
        if alert_pattern_looks_like_regex(pattern)
    ]
    conn.executemany("UPDATE alert_rules SET is_regex = 1 WHERE id = ?;", regex_ids)


def migrate_v4(conn: sqlite3.Connection) -> None:
    """
    Execute Migration 4 (LogShed 1.4.0):
    - stored secrets move to their own key, derived from the master key apart from the session key;
    - new logs go to one file per UTC day: the catalogue of day files and the log id counter
      are added, and the logs table so far is listed as the legacy entry. No day file is made
      and no log row is touched: the first write after start-up makes the day's file;
    - reported_hosts lists the host names syslog senders reported and are shown by;
    - source_last_seen keeps when each source last sent a log, across restarts;
    - alert rules can be limited to hosts (alert_rules.filter_host, NULL for every host);
    - alert rules store whether their pattern is a regular expression (alert_rules.is_regex), set
      for existing rules from how their pattern was read until now.
    """
    logger.info("Running migration v4...")
    _reencrypt_stored_secrets(conn)
    _run_script(conn, LOG_CATALOGUE_SCHEMA)
    _register_legacy_logs(conn)
    _run_script(conn, SOURCE_LAST_SEEN_SCHEMA)
    _add_column(conn, "alert_rules", "filter_host", "TEXT")
    _store_alert_pattern_choice(conn)


# AI settings LogShed 1.5.0 no longer reads: fallback model chains (one list, and one per provider)
# and the thinking level (and the thinking token budget of 1.2.x before it)
_RETIRED_AI_SETTINGS_SQL = (
    "DELETE FROM system_settings WHERE key IN ('ai_fallback_models', 'ai_thinking_level', 'ai_thinking_budget') "
    "OR key LIKE 'ai\\_fallback\\_models\\_%' ESCAPE '\\';"
)


# The local Docker host's settings, kept until 1.4.x both here and in its docker_endpoints row (id 1)
_DOCKER_HOST_SETTINGS = ("enable_docker", "docker_source_alias", "docker_exclude_containers")


def _keep_docker_host_settings_in_its_row(conn: sqlite3.Connection) -> None:
    """
    Delete the copies of the local Docker host's settings in system_settings: its row in
    docker_endpoints (id 1) is the one store from 1.5.0. Host 1 collected only while both its row
    and enable_docker were on, so a switch that was off turns the row off. A stored alias that is
    not the row's was also counted as a Docker alias (the source kind of legacy rows), so it joins
    the former Docker aliases while the legacy logs table exists.
    """
    placeholders = ", ".join("?" * len(_DOCKER_HOST_SETTINGS))
    stored = dict(
        conn.execute(
            f"SELECT key, value FROM system_settings WHERE key IN ({placeholders});", _DOCKER_HOST_SETTINGS
        ).fetchall()
    )
    row = conn.execute("SELECT source_alias FROM docker_endpoints WHERE id = 1;").fetchone()
    if row is not None:
        if not parse_bool(stored.get("enable_docker"), True):
            conn.execute("UPDATE docker_endpoints SET enabled = 0 WHERE id = 1;")
        alias = (stored.get("docker_source_alias") or "").strip()
        legacy = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'logs';"
        ).fetchone()
        if alias and alias != "docker" and alias != (row[0] or "").strip() and legacy:
            former_row = conn.execute(
                "SELECT value FROM system_settings WHERE key = 'former_docker_aliases';"
            ).fetchone()
            try:
                former = json.loads(former_row[0]) if former_row and former_row[0] else []
            except ValueError:
                former = []
            if not isinstance(former, list):
                former = []
            if alias not in former:
                conn.execute(
                    "INSERT INTO system_settings (key, value, updated_at, is_encrypted) "
                    "VALUES ('former_docker_aliases', ?, datetime('now'), 0) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at;",
                    (json.dumps([*former, alias]),),
                )
    conn.execute(f"DELETE FROM system_settings WHERE key IN ({placeholders});", _DOCKER_HOST_SETTINGS)


def _retire_maintenance_drop_errors(conn: sqlite3.Connection) -> None:
    """
    Rewrite active maintenance sessions and saved maintenance schedules from the deprecated
    `drop_errors` mode to `silence_alerts`. Historical ended sessions keep their stored rows
    and `dropped_count` column untouched.
    """
    conn.execute(
        "UPDATE maintenance_sessions SET log_handling = 'silence_alerts' "
        "WHERE is_active = 1 AND log_handling = 'drop_errors';"
    )
    row = conn.execute("SELECT value FROM system_settings WHERE key = 'maintenance_schedules';").fetchone()
    if not row or not row[0]:
        return
    try:
        schedules = json.loads(row[0])
    except ValueError:
        return
    if not isinstance(schedules, list):
        return
    changed = False
    for item in schedules:
        if isinstance(item, dict) and item.get("log_handling") == "drop_errors":
            item["log_handling"] = "silence_alerts"
            changed = True
    if changed:
        conn.execute(
            "UPDATE system_settings SET value = ?, updated_at = datetime('now') "
            "WHERE key = 'maintenance_schedules';",
            (json.dumps(schedules),),
        )


# What each quiet-source (silence) rule has already reported, saved by services/silence_watcher.py
# so a restart neither repeats a notice nor loses a pending recovery. A row with source_key ''
# records when the rule started watching; the other rows are sources that were already quiet when
# it started ('dormant') or whose quiet notice was sent ('quiet'). `fingerprint` is the rule's
# settings when the row was written: a row from other settings is stale.
ALERT_SILENCE_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS alert_silence_state (
    rule_id INTEGER NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
    source_key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    state TEXT NOT NULL,
    since_us INTEGER NOT NULL,
    PRIMARY KEY (rule_id, source_key)
) WITHOUT ROWID;
"""

ALERT_GROUP_COOLDOWN_SCHEMA = """
CREATE TABLE IF NOT EXISTS alert_group_cooldown (
    rule_id INTEGER NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
    bucket_key TEXT NOT NULL,
    until_us INTEGER NOT NULL,
    PRIMARY KEY (rule_id, bucket_key)
) WITHOUT ROWID;
"""


def _normalize_host_alias_ips(conn: sqlite3.Connection) -> None:
    """
    Rewrite each host alias address into the form syslog peers arrive in (IPv6 compressed and
    lower case, such as 2001:db8::1 for 2001:DB8:0::1), since the alias lookup compares text.
    When two rows name the same address, the one already in that form is kept, else the newest.
    Rows that are not an address ('docker', NULL, or anything unparseable) stay as they are.
    """
    rows = conn.execute("SELECT ip FROM host_aliases ORDER BY created_at DESC, rowid DESC").fetchall()
    for (ip,) in rows:
        if not isinstance(ip, str):
            continue
        try:
            normal = str(ipaddress.ip_address(ip.strip()))
        except ValueError:
            continue
        if normal == ip:
            continue
        if conn.execute("SELECT 1 FROM host_aliases WHERE ip = ?", (normal,)).fetchone():
            conn.execute("DELETE FROM host_aliases WHERE ip = ?", (ip,))
        else:
            conn.execute("UPDATE host_aliases SET ip = ? WHERE ip = ?", (normal, ip))


def migrate_v5(conn: sqlite3.Connection) -> None:
    """
    Execute Migration 5 (LogShed 1.5.0):
    - the AI settings 1.5.0 no longer reads are deleted: fallback model chains and the thinking
      level. A stored Google Gemini setup keeps its provider, key and model: Gemini is now called
      at its OpenAI-compatible address, which takes the same model names;
    - the local Docker host's settings are kept only in its docker_endpoints row: the copies in
      system_settings are deleted, after an enable_docker that was off turns the row off;
    - active maintenance sessions and saved maintenance schedules using the deprecated `drop_errors`
      mode are rewritten to `silence_alerts`;
    - quiet-source alert rules: alert_rules.notify_recovery (send "logs are arriving again"),
      alert_history.event ('silence' or 'recovery' for their rows, NULL for others) and the
      alert_silence_state table;
    - grouped threshold alert rules: alert_rules.group_by ('host', 'app' or 'host_app'; NULL counts
      all matching logs together), alert_history.trigger_host / trigger_app naming the bucket
      that fired, and the alert_group_cooldown table (each bucket's cooldown, kept across restarts);
    - host alias addresses are rewritten into the form syslog peers arrive in (IPv6 compressed and
      lower case), so an alias typed in another form matches;
    - alert_rules.notify: a rule with notify off only records to History (existing rules notify).
    """
    logger.info("Running migration v5...")
    conn.execute(_RETIRED_AI_SETTINGS_SQL)
    _keep_docker_host_settings_in_its_row(conn)
    _retire_maintenance_drop_errors(conn)
    _add_column(conn, "alert_rules", "notify_recovery", "BOOLEAN NOT NULL DEFAULT 1")
    _add_column(conn, "alert_rules", "group_by", "TEXT")
    _add_column(conn, "alert_rules", "notify", "BOOLEAN NOT NULL DEFAULT 1")
    _add_column(conn, "alert_history", "event", "TEXT")
    _add_column(conn, "alert_history", "trigger_host", "TEXT")
    _add_column(conn, "alert_history", "trigger_app", "TEXT")
    _run_script(conn, ALERT_SILENCE_STATE_SCHEMA)
    _run_script(conn, ALERT_GROUP_COOLDOWN_SCHEMA)
    _normalize_host_alias_ips(conn)


def migrate_v6(conn: sqlite3.Connection) -> None:
    """
    Execute Migration 6 (LogShed 2.0.0):
    - alert_history.trigger_bucket (the bucket key of a grouped threshold firing, such as 'host:unknown')
      and alert_history.trigger_source_ip (the address of the newest log in a host bucket), so a retried
      AI analysis reads the bucket that fired: only logs with no host for the unknown bucket, and a
      host renamed since by its address. Rows from before v6 keep both NULL.
    - Stored secrets (AI keys, notification URLs, Docker client keys) re-encrypted from Fernet
      (AES-128-CBC) to AES-256-GCM under the new stored-secrets key.
    - severity_rules: rules that change the severity a line was sent with (by host, app, message
      text and, optionally, the severity sent), run before the drop rules in display order.
    - log_patterns, pattern_sources, log_pattern_buckets, log_pattern_sources, pattern_miner_state,
      pattern_miner_info: per-app Drain templates, counts per pattern, day file, 15-minute slot
      (hourly once a day is 2 days old), host and severity, the first time each pattern was seen
      from each host, and the miner's progress, all written by the background pattern worker;
      pattern_apps: when each app's first pattern was made (its patterns' warm-up for "new");
      log_pattern_buckets.rewritten_mask: the severities (bit n for severity n) the bucket's logs
      were sent with where a severity rule gave them the bucket's severity.
    - drop_rule_daily_counts: the lines each drop rule dropped per UTC day (a Storage insights
      chart), added to at each count flush and pruned with the retention period.
    - drop_rules.pattern_template: the log pattern (a miner template with <*> and <**>) a regular
      expression rule was made from in the Patterns view, shown instead of the expression; NULL for
      every other rule, and cleared when the expression changes.
    - syslog_hosts and syslog_host_addresses: a syslog host alias (its name and notes, one host per
      name, letter case and surrounding spaces ignored) and the addresses it names, so a dual-stack
      host is one alias with an IPv4 and an IPv6 address. The host_aliases table becomes a view
      (ip, alias, notes, created_at) over them, one row per address, so its readers are unchanged;
      rows with the same name become one host (the newest row's spelling and notes, when it has any).
    - syslog_host_certificates: the client certificate names (a mutual-TLS sender's first
      subjectAltName DNS name, else its subject CN) that name a syslog host, beside its addresses.
    """
    logger.info("Running migration v6...")
    _add_column(conn, "alert_history", "trigger_bucket", "TEXT")
    _add_column(conn, "alert_history", "trigger_source_ip", "TEXT")
    _reencrypt_stored_secrets(conn)
    _run_script(conn, SEVERITY_RULES_SCHEMA)
    _run_script(conn, LOG_PATTERNS_SCHEMA)
    _run_script(conn, DROP_RULE_DAILY_COUNTS_SCHEMA)
    _add_column(conn, "drop_rules", "pattern_template", "TEXT")
    _split_host_aliases(conn)


def _split_host_aliases(conn: sqlite3.Connection) -> None:
    """Move the host_aliases rows into syslog_hosts and syslog_host_addresses, then make host_aliases a view."""
    found = conn.execute("SELECT type FROM sqlite_master WHERE name = 'host_aliases'").fetchone()
    _run_script(conn, SYSLOG_HOSTS_SCHEMA)
    if found and found[0] == "table":
        rows = conn.execute(
            "SELECT ip, trim(alias), lower(trim(alias)), notes, created_at FROM host_aliases"
            " ORDER BY created_at ASC, rowid ASC"
        ).fetchall()
        hosts: dict[str, int] = {}
        for ip, alias, key, notes, created_at in rows:
            if ip is None:
                continue  # a row with no address names no host
            if not alias:
                alias, key = ip, ip.lower()  # a blank name, saved before names were checked: shown as its address
            host_id = hosts.get(key)
            if host_id is None:
                host_id = conn.execute(
                    "INSERT INTO syslog_hosts (alias, notes, created_at) VALUES (?, ?, ?)", (alias, notes, created_at)
                ).lastrowid
                hosts[key] = host_id
            else:
                # Rows are oldest first, so the newest row's name and notes (when it has any) are kept
                conn.execute(
                    "UPDATE syslog_hosts SET alias = ?, notes = COALESCE(NULLIF(trim(?), ''), notes) WHERE id = ?",
                    (alias, notes, host_id),
                )
            conn.execute(
                "INSERT INTO syslog_host_addresses (ip, host_id, created_at) VALUES (?, ?, ?)", (ip, host_id, created_at)
            )
        conn.execute("DROP TABLE host_aliases")
    if not found or found[0] == "table":
        _run_script(conn, HOST_ALIASES_VIEW)


SYSLOG_HOSTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS syslog_hosts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alias TEXT NOT NULL,
    notes TEXT,
    created_at DATETIME NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_syslog_hosts_name ON syslog_hosts(lower(trim(alias)));

CREATE TABLE IF NOT EXISTS syslog_host_addresses (
    ip TEXT NOT NULL PRIMARY KEY,
    host_id INTEGER NOT NULL,
    created_at DATETIME NOT NULL,
    FOREIGN KEY (host_id) REFERENCES syslog_hosts(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_syslog_host_addresses_host ON syslog_host_addresses(host_id);

CREATE TABLE IF NOT EXISTS syslog_host_certificates (
    name TEXT NOT NULL PRIMARY KEY COLLATE NOCASE,
    host_id INTEGER NOT NULL,
    created_at DATETIME NOT NULL,
    FOREIGN KEY (host_id) REFERENCES syslog_hosts(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_syslog_host_certificates_host ON syslog_host_certificates(host_id);
"""

# One row per address, as the table was before schema 6. Writes through the view keep working: an
# insert adds the address to the host of that name (made when there is none), an update renames the
# address's host (or changes the address), and a delete removes the address and a host left with none
# (and no certificate names).
HOST_ALIASES_VIEW = """
CREATE VIEW IF NOT EXISTS host_aliases AS
    SELECT a.ip AS ip, h.alias AS alias, h.notes AS notes, a.created_at AS created_at
    FROM syslog_host_addresses a JOIN syslog_hosts h ON h.id = a.host_id;

CREATE TRIGGER IF NOT EXISTS host_aliases_insert INSTEAD OF INSERT ON host_aliases BEGIN
    INSERT INTO syslog_hosts (alias, notes, created_at)
        SELECT trim(NEW.alias), NEW.notes, NEW.created_at
        WHERE NOT EXISTS (SELECT 1 FROM syslog_hosts WHERE lower(trim(alias)) = lower(trim(NEW.alias)));
    INSERT INTO syslog_host_addresses (ip, host_id, created_at)
        VALUES (NEW.ip, (SELECT id FROM syslog_hosts WHERE lower(trim(alias)) = lower(trim(NEW.alias))), NEW.created_at);
    DELETE FROM syslog_hosts WHERE NOT EXISTS (SELECT 1 FROM syslog_host_addresses a WHERE a.host_id = syslog_hosts.id)
        AND NOT EXISTS (SELECT 1 FROM syslog_host_certificates c WHERE c.host_id = syslog_hosts.id);
END;

CREATE TRIGGER IF NOT EXISTS host_aliases_update INSTEAD OF UPDATE ON host_aliases BEGIN
    UPDATE syslog_hosts SET alias = trim(NEW.alias), notes = NEW.notes
        WHERE id = (SELECT host_id FROM syslog_host_addresses WHERE ip = OLD.ip);
    UPDATE syslog_host_addresses SET ip = NEW.ip WHERE ip = OLD.ip AND NEW.ip IS NOT OLD.ip;
END;

CREATE TRIGGER IF NOT EXISTS host_aliases_delete INSTEAD OF DELETE ON host_aliases BEGIN
    DELETE FROM syslog_host_addresses WHERE ip = OLD.ip;
    DELETE FROM syslog_hosts WHERE NOT EXISTS (SELECT 1 FROM syslog_host_addresses a WHERE a.host_id = syslog_hosts.id)
        AND NOT EXISTS (SELECT 1 FROM syslog_host_certificates c WHERE c.host_id = syslog_hosts.id);
END;
"""


SEVERITY_RULES_SCHEMA = """
CREATE TABLE IF NOT EXISTS severity_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    source_pattern TEXT,
    app_pattern TEXT,
    message_pattern TEXT NOT NULL DEFAULT '*',
    is_regex BOOLEAN NOT NULL DEFAULT 0,
    sent_severity INTEGER,
    new_severity INTEGER NOT NULL,
    is_enabled BOOLEAN NOT NULL DEFAULT 1,
    display_order INTEGER NOT NULL DEFAULT 0,
    changed_count INTEGER NOT NULL DEFAULT 0,
    created_at DATETIME NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_severity_rules_order ON severity_rules(is_enabled, display_order ASC, id ASC);
"""

LOG_PATTERNS_SCHEMA = """
CREATE TABLE IF NOT EXISTS log_patterns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_name TEXT NOT NULL,
    template TEXT NOT NULL,
    sample_message TEXT NOT NULL,
    is_overflow BOOLEAN NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    min_severity INTEGER NOT NULL DEFAULT 6,
    total_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_log_patterns_app ON log_patterns(app_name);
CREATE INDEX IF NOT EXISTS idx_log_patterns_last_seen ON log_patterns(last_seen DESC);

CREATE TABLE IF NOT EXISTS pattern_sources (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    source_ip TEXT NOT NULL,
    UNIQUE (name, source_ip)
);

CREATE TABLE IF NOT EXISTS log_pattern_buckets (
    pattern_id INTEGER NOT NULL,
    day INTEGER NOT NULL,
    slot INTEGER NOT NULL,
    source_id INTEGER NOT NULL,
    severity INTEGER NOT NULL,
    count INTEGER NOT NULL,
    rewritten_mask INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (pattern_id, day, slot, source_id, severity),
    FOREIGN KEY (pattern_id) REFERENCES log_patterns(id) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_log_pattern_buckets_slot ON log_pattern_buckets(slot);

CREATE TABLE IF NOT EXISTS log_pattern_sources (
    pattern_id INTEGER NOT NULL,
    source_id INTEGER NOT NULL,
    first_seen TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (pattern_id, source_id),
    FOREIGN KEY (pattern_id) REFERENCES log_patterns(id) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS pattern_miner_state (
    day TEXT PRIMARY KEY,
    last_mined_id INTEGER NOT NULL DEFAULT 0,
    hourly INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS pattern_miner_info (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pattern_apps (
    app_name TEXT PRIMARY KEY,
    first_created_at TEXT NOT NULL
) WITHOUT ROWID;
"""

DROP_RULE_DAILY_COUNTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS drop_rule_daily_counts (
    day TEXT NOT NULL,
    rule_id INTEGER NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, rule_id),
    FOREIGN KEY (rule_id) REFERENCES drop_rules(id) ON DELETE CASCADE
) WITHOUT ROWID;
"""


MIGRATIONS = [
    (1, migrate_v1),
    (2, migrate_v2),
    (3, migrate_v3),
    (4, migrate_v4),
    (5, migrate_v5),
    (6, migrate_v6),
]

# The newest LogShed release line that runs each schema. Users see these instead of schema numbers
# (backup names, the upgrade status page, recovery mode, restore), and that line's image runs a
# database at that schema, so it is the one to go back to. Schema 1 ran on 1.0 and 1.1. A step in
# a patch release (a v5 in 1.4.x) splits its line: name exact versions then (4: "1.4.0", 5: "1.4.1").
SCHEMA_RELEASES: dict[int, str] = {1: "1.1", 2: "1.2", 3: "1.3", 4: "1.4", 5: "1.5", 6: "2.0"}


def schema_release(schema: Optional[int]) -> Optional[str]:
    """The release line (or exact version) that runs a schema, or None for one this release does not know."""
    return SCHEMA_RELEASES.get(schema) if schema is not None else None


def schema_release_text(schema: Optional[int]) -> Optional[str]:
    """A schema as users read it ('1.3.x'), or None for one this release does not know."""
    release = schema_release(schema)
    return db_backup.release_text(release) if release else None


def release_label(schema: Optional[int]) -> str:
    """'LogShed 1.3.x' for a schema, or 'schema N' for one this release does not know."""
    text = schema_release_text(schema)
    return f"LogShed {text}" if text else f"schema {schema}"


def _no_extra_space(db_size: int) -> int:
    return 0


@dataclass(frozen=True)
class MigrationNeeds:
    """
    What a step needs from the backup made before it.
    - extra_space(db_size): bytes the step itself writes (beyond the database), kept free by the backup.
    - backup_without_logs: the step changes no log rows, and going back after it is a restore without
      logs, so its backup may leave the log tables out. The backup leaves them out only when every
      pending step says so: v3 does not, so an install jumping from 1.2.x keeps its logs in the backup.
    """

    extra_space: Callable[[int], int] = _no_extra_space
    backup_without_logs: bool = False
    # The step changes the day files of logs, so the backup before it holds them too (no step does yet)
    touches_day_files: bool = False


# Room v4 writes beyond the database: three small catalogue tables and the re-encrypted secrets
_V4_EXTRA_SPACE = 16 * 1024**2

# Steps not listed need nothing beyond the default (a full backup, no extra space).
# v4 to v6 change no log row (new logs go to day files, and v6's log patterns are mined after the upgrade), so their
# backups leave the logs out.
MIGRATION_NEEDS: dict[int, MigrationNeeds] = {
    4: MigrationNeeds(extra_space=lambda db_size: _V4_EXTRA_SPACE, backup_without_logs=True),
    5: MigrationNeeds(backup_without_logs=True),
    6: MigrationNeeds(backup_without_logs=True),
}


@dataclass
class MigrationRun:
    """How far a run of run_migrations got, filled in as it goes, so a caller can describe a failure."""

    from_version: int = 0
    target_version: int = 0
    current_version: int = 0
    stage: str = ""  # "backup" or "migrate"
    backup_path: Optional[Path] = None


class MigrationCancelled(Exception):
    """The run was stopped between steps (LogShed is shutting down); every finished step is kept."""


# progress(stage, done, total): stage "backup" counts bytes compressed, "migrate" counts steps.
MigrationProgress = Callable[[str, int, int], None]


class MigrationBackupError(RuntimeError):
    """The backup before a migration could not be made, so the migration was not started."""

    def __init__(self, cause: BaseException, from_version: int, target_version: int):
        self.cause = cause
        self.from_version = from_version
        self.target_version = target_version
        super().__init__(
            f"LogShed did not upgrade the database from schema {from_version} to {target_version}, because "
            f"the backup before the upgrade could not be made: {cause} The database is unchanged. "
            + ("Free some space" if isinstance(cause, db_backup.BackupSpaceError) else "Fix the cause")
            + " and retry the upgrade, or upgrade without a backup (from the recovery page, or with"
            " AUTO_BACKUP_ON_MIGRATION=false)."
        )


class DatabaseNewerThanAppError(RuntimeError):
    """The database's schema is newer than this version of LogShed knows, so it must not be used."""

    def __init__(self, found_version: int, latest_version: int, db_path: Union[str, Path] = "the database"):
        self.found_version = found_version
        self.latest_version = latest_version
        self.db_path = db_path
        super().__init__(
            f"The database at {db_path} was upgraded by a newer version of LogShed (schema {found_version}); "
            f"this version understands schema {latest_version} at most. LogShed will not start, so that it does "
            "not change data the newer version wrote. Start the newer version again, or go back by restoring "
            "the copy of the data folder made before that upgrade, or a backup the newer version made. "
            "See https://docs.logshed.dev/configuration/upgrading#going-back-to-an-older-version"
        )

# Indexes made redundant by another index: the UNIQUE autoindex on api_tokens.token_hash, or the
# leading columns of idx_alert_history_rule_time and the idx_*_rules_order indexes.
REDUNDANT_INDEXES = (
    "idx_api_tokens_hash",
    "idx_alert_history_rule_id",
    "idx_drop_rules_enabled",
    "idx_alert_rules_enabled",
)


def repair_v3(conn: sqlite3.Connection) -> None:
    """
    Idempotent repair of a v3 database, run on every start at schema 3 and once before a later step. It fixes databases left
    incomplete by earlier 1.3.0 builds, whose migrations were not atomic:
    - re-run migrate_v3 when its tables are missing (pre-release databases);
    - add docker_endpoints.verify_hostname (on by default, including existing endpoints);
    - add alert_history.sample_log_id;
    - number rules by id when a table holds more than one rule and none was ever ordered;
    - create the rule order indexes and drop the redundant ones;
    - make saved view names unique ignoring case and add their unique index (dedupe_saved_view_names);
    - replace a stored thinking budget with its thinking level (convert_thinking_budget).
    """
    cur = conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
        "AND name IN ('docker_endpoints', 'ai_conversation_messages');"
    )
    if cur.fetchone()[0] < 2:
        logger.info("Upgrading pre-release v3 database schema with missing v1.3.0 tables...")
        migrate_v3(conn)

    endpoint_cols = {row[1] for row in conn.execute("PRAGMA table_info(docker_endpoints);").fetchall()}
    if endpoint_cols and "verify_hostname" not in endpoint_cols:
        logger.info("Adding verify_hostname column to docker_endpoints...")
        conn.execute("ALTER TABLE docker_endpoints ADD COLUMN verify_hostname INTEGER NOT NULL DEFAULT 1;")

    history_cols = {row[1] for row in conn.execute("PRAGMA table_info(alert_history);").fetchall()}
    if history_cols and "sample_log_id" not in history_cols:
        logger.info("Adding sample_log_id column to alert_history...")
        conn.execute("ALTER TABLE alert_history ADD COLUMN sample_log_id INTEGER;")

    for table in ("drop_rules", "alert_rules"):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table});").fetchall()}
        if "display_order" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN display_order INTEGER NOT NULL DEFAULT 0;")
        total, ordered = conn.execute(
            f"SELECT COUNT(*), COALESCE(SUM(display_order <> 0), 0) FROM {table};"
        ).fetchone()
        if total > 1 and ordered == 0:
            logger.info(f"Restoring display_order for {total} rows in {table}...")
            conn.execute(f"UPDATE {table} SET display_order = id;")
        conn.execute(
            f"CREATE INDEX IF NOT EXISTS idx_{table}_order ON {table}(is_enabled, display_order ASC, id ASC);"
        )

    for index_name in REDUNDANT_INDEXES:
        conn.execute(f"DROP INDEX IF EXISTS {index_name};")

    dedupe_saved_view_names(conn)
    convert_thinking_budget(conn)


def thinking_level_for_budget(budget: int) -> str:
    """The thinking level for a thinking token budget (the setting up to 1.2.x); used only by repair_v3."""
    if budget <= 0:
        return "off"
    if budget <= 2048:
        return "low"
    if budget <= 8192:
        return "medium"
    return "high"


def convert_thinking_budget(conn: sqlite3.Connection) -> None:
    """
    Replace a stored thinking token budget (ai_thinking_budget, up to 1.2.x) with its thinking level:
    0 off, up to 2,048 low, up to 8,192 medium, above that high. A level saved already is kept, and an
    unreadable budget is dropped, so the level falls back to the environment or the default.
    """
    row = conn.execute("SELECT value FROM system_settings WHERE key = 'ai_thinking_budget';").fetchone()
    if row is None:
        return
    conn.execute("DELETE FROM system_settings WHERE key = 'ai_thinking_budget';")
    try:
        budget = int(str(row[0]).strip())
    except (TypeError, ValueError):
        logger.warning(f"Removed the stored thinking budget {row[0]!r}, which is not a number.")
        return
    level = thinking_level_for_budget(budget)
    added = conn.execute(
        "INSERT OR IGNORE INTO system_settings (key, value, updated_at, is_encrypted) "
        "VALUES ('ai_thinking_level', ?, datetime('now'), 0);",
        (level,),
    ).rowcount
    if added:
        logger.info(f"Replaced the stored thinking budget {budget} with the thinking level {level}.")


def _run_in_transaction(conn: sqlite3.Connection, step: Callable[[sqlite3.Connection], None]) -> None:
    """Run one migration step inside BEGIN IMMEDIATE ... COMMIT, rolling back on any error."""
    conn.execute("BEGIN IMMEDIATE;")
    try:
        step(conn)
        conn.execute("COMMIT;")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK;")
        raise


def _backup_wanted(conn: sqlite3.Connection) -> bool:
    """AUTO_BACKUP_ON_MIGRATION when set, otherwise the setting stored from the web UI (on when absent)."""
    try:
        row = conn.execute("SELECT value FROM system_settings WHERE key = 'backup_before_migration';").fetchone()
        stored = row[0] if row else None
    except sqlite3.Error:
        stored = None
    return resolve_backup_before_migration(stored)


def backup_leaves_out_logs(pending: list[int]) -> bool:
    """True when the backup before these steps leaves the logs out: every one of them allows it."""
    return all(MIGRATION_NEEDS.get(v, MigrationNeeds()).backup_without_logs for v in pending)


def backup_plan(db_path: Path, pending: list[int]) -> tuple[str, int]:
    """The backup method and the extra space the pending steps need (MIGRATION_NEEDS)."""
    needs = [MIGRATION_NEEDS.get(v, MigrationNeeds()) for v in pending]
    without_logs = backup_leaves_out_logs(pending)
    db_size = db_path.stat().st_size
    extra = sum(n.extra_space(db_size) for n in needs)
    return (db_backup.METHOD_WITHOUT_LOGS if without_logs else db_backup.METHOD_LOCKED_STREAM), extra


def pending_steps(current_version: int) -> list[int]:
    return [v for v, _ in MIGRATIONS if v > current_version]


def _backup_before_migrations(
    db_path: Path,
    current_version: int,
    pending: list[int],
    progress: Optional[MigrationProgress] = None,
    cancel: Optional[threading.Event] = None,
) -> db_backup.BackupResult:
    """
    One backup before the whole run of pending steps; raises MigrationBackupError if it cannot be
    made, and lets BackupCancelled through when `cancel` stops it.
    """
    target = pending[-1]
    method, extra = backup_plan(db_path, pending)
    day_files = any(MIGRATION_NEEDS.get(v, MigrationNeeds()).touches_day_files for v in pending)
    try:
        return db_backup.create_backup(
            db_path,
            kind=db_backup.upgrade_kind(
                schema_release(current_version) or str(current_version),
                without_logs=method == db_backup.METHOD_WITHOUT_LOGS,
            ),
            schema_version=current_version,
            target_schema=target,
            method=method,
            extra_space=extra,
            progress_cb=(lambda done, total: progress("backup", done, total)) if progress else None,
            cancel=cancel,
            day_files=day_files,
        )
    except (db_backup.BackupError, OSError, sqlite3.Error) as e:
        logger.warning(
            f"The backup before upgrading from {release_label(current_version)} (schema {current_version}) "
            f"to LogShed {APP_VERSION} (schema {target}) failed: {e}"
        )
        raise MigrationBackupError(e, current_version, target) from e


def run_migrations(
    db_path: Union[str, Path],
    backup: Optional[bool] = None,
    progress: Optional[MigrationProgress] = None,
    run: Optional[MigrationRun] = None,
    cancel: Optional[threading.Event] = None,
) -> None:
    """
    Main entry point for database migrations.

    Opens the database, enables WAL mode pragmas, and runs all pending migrations
    in order based on the current PRAGMA user_version. Each migration and its
    user_version bump commit together in one transaction. A database at schema 3 is
    repaired (repair_v3, its own transaction) before any later step, or at the end
    when 3 is the newest.

    A database whose user_version is above the newest migration was upgraded by a newer
    LogShed: it is closed without any change and DatabaseNewerThanAppError is raised.

    An existing database (user_version above 0) with steps pending is backed up first
    (_backup_before_migrations); if that fails, nothing is migrated and MigrationBackupError is raised.

    Args:
        db_path: Path to the SQLite database file.
        backup: back up before migrating; None reads AUTO_BACKUP_ON_MIGRATION, or the stored
            setting when the variable is not set (on unless one of them says false).
        progress: called with ("backup", bytes done, bytes total) and ("migrate", steps done, steps total).
        run: filled in with the versions, the stage and the backup made, for describing a failure.
        cancel: when set, the backup stops (BackupCancelled) and no further step starts
            (MigrationCancelled). A step that has started always finishes or rolls back.
    """
    db_path = Path(db_path)
    # Ensure the parent directory exists
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = get_connection(db_path)
    # Manual transaction control: no implicit BEGIN or COMMIT around the statements below
    conn.isolation_level = None
    try:
        current_version = get_user_version(conn)
        logger.info(f"Current database version: {current_version}")
        latest_version = MIGRATIONS[-1][0] if MIGRATIONS else 0
        if current_version > latest_version:
            raise DatabaseNewerThanAppError(current_version, latest_version, db_path)

        pending = [v for v, _ in MIGRATIONS if v > current_version]
        run = run if run is not None else MigrationRun()
        run.from_version = run.current_version = current_version
        run.target_version = pending[-1] if pending else current_version
        if pending and current_version > 0:
            if _backup_wanted(conn) if backup is None else backup:
                run.stage = "backup"
                run.backup_path = _backup_before_migrations(db_path, current_version, pending, progress, cancel).path
            else:
                logger.info(
                    "Upgrading without a backup: backups before upgrades are turned off."
                    if backup is None
                    else "Upgrading without a new backup, as asked (a retry reusing its backup, or an upgrade without one)."
                )
        run.stage = "migrate"

        repaired_v3 = False
        for target_version, migration_func in MIGRATIONS:
            if current_version >= target_version:
                logger.debug(f"Skipping migration {target_version}, already applied.")
                continue
            if cancel is not None and cancel.is_set():
                raise MigrationCancelled()
            # Later steps build on a whole v3 schema, so a v3 database is repaired before it moves on
            if current_version == 3 and not repaired_v3:
                _run_in_transaction(conn, repair_v3)
                repaired_v3 = True
            if progress:
                progress("migrate", pending.index(target_version), len(pending))
            logger.info(f"Migrating from {current_version} to {target_version}")

            def _apply(c: sqlite3.Connection, version: int = target_version, func=migration_func) -> None:
                # Re-read the version under the write lock in case another process migrated first
                if get_user_version(c) >= version:
                    return
                func(c)
                set_user_version(c, version)

            try:
                _run_in_transaction(conn, _apply)
            except Exception as e:
                logger.error(f"Migration to version {target_version} failed: {e}")
                raise
            current_version = run.current_version = target_version
            logger.info(f"Successfully migrated to version {target_version}")
        if progress and pending:
            progress("migrate", len(pending), len(pending))

        # Ensure schema integrity for v3 databases (pre-release and interrupted v1.3.0 upgrades)
        if current_version == 3 and not repaired_v3:
            _run_in_transaction(conn, repair_v3)
    finally:
        conn.close()


