"""
Tests for database schema, WAL pragmas, FTS5 sync triggers, and migration runner.
"""

import datetime
import logging
from pathlib import Path
import sqlite3
from unittest import mock

import pytest

import app.core.migrations as migrations_mod
from app.core.migrations import (
    MIGRATIONS,
    get_connection,
    get_user_version,
    migrate_v1,
    set_user_version,
    run_migrations,
)
from tests.db_helpers import open_db

LATEST = MIGRATIONS[-1][0]

# Indexes that duplicate another index (a UNIQUE autoindex or the leading columns of a composite index)
REDUNDANT_INDEXES = (
    "idx_api_tokens_hash",
    "idx_alert_history_rule_id",
    "idx_drop_rules_enabled",
    "idx_alert_rules_enabled",
)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Create a fresh migrated database and return its path."""
    p = tmp_path / "logs.db"
    run_migrations(p)
    return p


# ===================================================================
# 1. Schema Integrity & Baseline v1.0.0 Checks
# ===================================================================

class TestSchemaIntegrity:

    def test_user_version_set_to_three(self, db_path: Path):
        """After migration runner finishes, user_version should be exactly 3."""
        conn = get_connection(db_path)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.close()
        assert version == LATEST

    def test_wal_mode_enabled(self, db_path: Path):
        """WAL journal mode and performance pragmas should be active."""
        conn = get_connection(db_path)
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        sync = conn.execute("PRAGMA synchronous").fetchone()[0]
        busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        conn.close()

        assert mode.lower() == "wal"
        # synchronous NORMAL is 1
        assert sync == 1
        assert busy == 5000
        assert fk == 1

    def test_all_tables_exist(self, db_path: Path):
        """All baseline v1.0.0, v2, and v3 tables should exist."""
        conn = get_connection(db_path)
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        conn.close()
        expected = {
            "logs",
            "syslog_hosts",
            "syslog_host_addresses",
            "storage_metrics",
            "ai_audit_log",
            "admin_auth",
            "system_settings",
            "fts_index_state",
            "drop_rules",
            "saved_views",
            "notification_channels",
            "alert_rules",
            "alert_history",
            "api_tokens",
            "maintenance_sessions",
            "docker_endpoints",
            "ai_conversation_messages",
        }
        assert expected.issubset(tables)

    def test_fts_table_exists(self, db_path: Path):
        """logs_fts virtual table should exist."""
        conn = get_connection(db_path)
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        conn.close()
        assert "logs_fts" in tables

    def test_triggers_exist(self, db_path: Path):
        """FTS sync triggers: logs_ai is removed in v2, while logs_ad and logs_au are present."""
        conn = get_connection(db_path)
        triggers = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            ).fetchall()
        }
        conn.close()
        assert "logs_ai" not in triggers
        assert {"logs_ad", "logs_au"}.issubset(triggers)

    def test_fts_index_state_table(self, db_path: Path):
        """fts_index_state table must enforce id=1 check constraint and track last_indexed_id."""
        conn = get_connection(db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(fts_index_state);")
        columns = {row[1] for row in cursor.fetchall()}
        assert {"id", "last_indexed_id", "updated_at"}.issubset(columns)

        # Confirm default initialized row
        row = conn.execute("SELECT id, last_indexed_id FROM fts_index_state WHERE id = 1").fetchone()
        assert row is not None
        assert row[0] == 1
        assert row[1] >= 0

        # Check constraint id=1 enforcement
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO fts_index_state (id, last_indexed_id, updated_at) "
                "VALUES (2, 0, datetime('now'))"
            )
        conn.close()

    def test_drop_rules_schema(self, db_path: Path):
        """drop_rules table should contain expected columns and defaults."""
        conn = get_connection(db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(drop_rules);")
        cols = {row[1]: row for row in cursor.fetchall()}
        conn.close()

        expected = {
            "id",
            "name",
            "source_pattern",
            "app_pattern",
            "message_pattern",
            "is_regex",
            "is_enabled",
            "dropped_count",
            "display_order",
            "created_at",
        }
        assert expected.issubset(set(cols.keys()))
        assert cols["message_pattern"][3] == 1  # NOT NULL

    def test_saved_views_schema(self, db_path: Path):
        """saved_views table should contain expected columns and defaults."""
        conn = get_connection(db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(saved_views);")
        cols = {row[1]: row for row in cursor.fetchall()}
        conn.close()

        expected = {
            "id",
            "name",
            "query_params",
            "is_pinned",
            "created_at",
        }
        assert expected.issubset(set(cols.keys()))
        assert cols["name"][3] == 1  # NOT NULL
        assert cols["query_params"][3] == 1  # NOT NULL

    def test_indexes_exist(self, db_path: Path):
        """B-tree indexes should exist."""
        conn = get_connection(db_path)
        indexes = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        conn.close()
        expected = {
            "idx_logs_time_sev",
            "idx_logs_app_time",
            "idx_logs_src_time",
            "idx_logs_source_ip",
            "idx_logs_source_app_ip",
            "idx_storage_metrics_time",
            "idx_drop_rules_order",
            "idx_saved_views_pinned",
            "idx_notification_channels_enabled",
            "idx_alert_rules_order",
            "idx_alert_history_triggered_at",
            "idx_alert_history_rule_time",
        }
        assert expected.issubset(indexes)

    def test_redundant_indexes_absent(self, db_path: Path):
        """Indexes that duplicate a UNIQUE autoindex or a composite index prefix are not created."""
        conn = get_connection(db_path)
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        conn.close()
        assert indexes.isdisjoint(REDUNDANT_INDEXES)

    @pytest.mark.parametrize(
        "query, expected_index",
        [
            (
                "SELECT id FROM drop_rules WHERE is_enabled = 1 ORDER BY display_order ASC, id ASC",
                "idx_drop_rules_order",
            ),
            (
                "SELECT id FROM alert_rules WHERE is_enabled = 1 ORDER BY display_order ASC, id ASC",
                "idx_alert_rules_order",
            ),
            ("SELECT COUNT(*) FROM alert_history WHERE rule_id = 1", "idx_alert_history_rule_time"),
            ("SELECT id FROM api_tokens WHERE token_hash = 'x'", "sqlite_autoindex_api_tokens_1"),
        ],
    )
    def test_queries_use_remaining_indexes(self, db_path: Path, query: str, expected_index: str):
        """The queries the dropped indexes used to serve still search through an index."""
        conn = get_connection(db_path)
        plan = " ".join(str(r) for r in conn.execute(f"EXPLAIN QUERY PLAN {query}").fetchall())
        conn.close()
        assert expected_index in plan

    def test_notification_channels_schema(self, db_path: Path):
        """notification_channels table should contain expected columns and constraints."""
        conn = get_connection(db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(notification_channels);")
        cols = {row[1]: row for row in cursor.fetchall()}
        conn.close()

        expected = {"id", "name", "url", "is_enabled", "created_at", "updated_at"}
        assert expected.issubset(set(cols.keys()))
        assert cols["name"][3] == 1  # NOT NULL
        assert cols["url"][3] == 1  # NOT NULL

    def test_alert_rules_schema(self, db_path: Path):
        """alert_rules table should contain expected columns and constraints."""
        conn = get_connection(db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(alert_rules);")
        cols = {row[1]: row for row in cursor.fetchall()}
        conn.close()

        expected = {
            "id",
            "name",
            "rule_type",
            "channel_id",
            "filter_app",
            "filter_host",
            "filter_severity",
            "match_pattern",
            "is_regex",
            "threshold_count",
            "window_seconds",
            "cooldown_seconds",
            "ai_enrichment",
            "is_enabled",
            "trigger_count",
            "last_triggered_at",
            "suppress_until",
            "display_order",
            "created_at",
        }
        assert expected.issubset(set(cols.keys()))
        assert cols["name"][3] == 1  # NOT NULL
        assert cols["rule_type"][3] == 1  # NOT NULL

    def test_alert_history_schema(self, db_path: Path):
        """alert_history table should contain expected columns and constraints."""
        conn = get_connection(db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(alert_history);")
        cols = {row[1]: row for row in cursor.fetchall()}
        conn.close()

        expected = {
            "id",
            "rule_id",
            "rule_name",
            "channel_id",
            "trigger_count",
            "sample_log",
            "incident_summary",
            "ai_enrichment",
            "triggered_at",
        }
        assert expected.issubset(set(cols.keys()))
        assert cols["rule_name"][3] == 1  # NOT NULL
        assert cols["triggered_at"][3] == 1  # NOT NULL

    def test_ai_audit_log_columns(self, db_path: Path):
        """ai_audit_log should include token metrics and system_prompt columns."""
        conn = get_connection(db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(ai_audit_log);")
        columns = {row[1] for row in cursor.fetchall()}
        conn.close()

        expected = {
            "id",
            "timestamp",
            "source_alias",
            "app_name",
            "log_count",
            "user_context",
            "model",
            "prompt_sent",
            "response_text",
            "tokens_in",
            "tokens_out",
            "tokens_thoughts",
            "tokens_used",
            "system_prompt",
            "trigger_source",
        }
        assert expected.issubset(columns)

    def test_host_aliases_columns(self, db_path: Path):
        """host_aliases should include notes column."""
        conn = get_connection(db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(host_aliases);")
        columns = {row[1] for row in cursor.fetchall()}
        conn.close()
        assert {"ip", "alias", "notes", "created_at"}.issubset(columns)

    def test_admin_auth_single_row_constraint(self, db_path: Path):
        """admin_auth should enforce id=1 check constraint."""
        conn = get_connection(db_path)
        conn.execute(
            "INSERT INTO admin_auth (id, password_hash, created_at, updated_at) "
            "VALUES (1, 'hash', '2024-01-01', '2024-01-01')"
        )
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO admin_auth (id, password_hash, created_at, updated_at) "
                "VALUES (2, 'hash2', '2024-01-01', '2024-01-01')"
            )
        conn.close()


# ===================================================================
# 2. Migration Runner
# ===================================================================

class TestMigrationRunner:

    def test_idempotent_migration(self, tmp_path: Path):
        """Running migrations repeatedly should be idempotent."""
        p = tmp_path / "idempotent.db"
        run_migrations(p)
        run_migrations(p)
        conn = get_connection(p)
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        conn.close()
        assert version == LATEST

    def test_sequential_future_migration_execution(self, tmp_path: Path, monkeypatch):
        """Sequential runner executes newly added migrations in ascending order."""
        p = tmp_path / "future_mig.db"
        run_migrations(p)

        # Confirm the newest schema
        conn = get_connection(p)
        assert get_user_version(conn) == LATEST
        conn.close()

        # Simulate adding the next release's migration
        next_ran = False

        def mock_migrate_next(conn: sqlite3.Connection) -> None:
            nonlocal next_ran
            next_ran = True
            conn.execute("CREATE TABLE future_test (id INTEGER PRIMARY KEY);")

        extended_migrations = list(MIGRATIONS) + [(LATEST + 1, mock_migrate_next)]
        monkeypatch.setattr("app.core.migrations.MIGRATIONS", extended_migrations)

        run_migrations(p)
        assert next_ran is True

        conn = get_connection(p)
        assert get_user_version(conn) == LATEST + 1
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "future_test" in tables
        conn.close()

    def test_migration_from_v1_to_v2(self, tmp_path: Path):
        """Upgrading an existing v1 database to v2 drops logs_ai, initializes fts_index_state to MAX(id), and applies v2 schema."""
        p = tmp_path / "v1_to_v2.db"
        conn = get_connection(p)
        from app.core.migrations import migrate_v1
        migrate_v1(conn)
        set_user_version(conn, 1)

        # In v1, logs_ai inserts into logs_fts synchronously
        conn.execute(
            "INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, message, raw) "
            "VALUES ('2024-01-01T00:00:00', '2024-01-01T00:00:00', '10.0.0.1', 'srv1', 'app1', 'msg in v1', 'raw1')"
        )
        # Insert on-demand ai_audit_log entry to test backfill into alert_history
        conn.execute(
            "INSERT INTO ai_audit_log (timestamp, source_alias, app_name, log_count, model, prompt_sent, response_text) "
            "VALUES ('2026-01-01T00:00:00', 'srv1', 'app1', 5, 'gemini', 'p', 'analysis result')"
        )
        conn.commit()
        # Verify it was indexed by logs_ai
        fts_rows = conn.execute("SELECT rowid FROM logs_fts WHERE logs_fts MATCH 'msg'").fetchall()
        assert len(fts_rows) == 1
        max_id = conn.execute("SELECT MAX(id) FROM logs").fetchone()[0]
        assert max_id >= 1
        conn.close()

        # Run migration runner to upgrade through all pending migrations to v3
        run_migrations(p)

        conn = get_connection(p)
        assert get_user_version(conn) == LATEST
        triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()}
        assert "logs_ai" not in triggers
        assert "logs_ad" in triggers
        assert "logs_au" in triggers

        # Verify fts_index_state initialized to previous MAX(id)
        state_row = conn.execute("SELECT last_indexed_id FROM fts_index_state WHERE id = 1").fetchone()
        assert state_row is not None
        assert state_row[0] == max_id

        # Verify previous FTS records are still searchable
        fts_after = conn.execute("SELECT rowid FROM logs_fts WHERE logs_fts MATCH 'msg'").fetchall()
        assert len(fts_after) == 1

        # Verify covering index idx_logs_source_app_ip exists
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        assert "idx_logs_source_app_ip" in indexes
        assert "idx_alert_history_rule_name" in indexes

        # Verify settings
        cur = conn.cursor()
        cur.execute("SELECT value FROM system_settings WHERE key = 'retention_days'")
        assert cur.fetchone()[0] == "14"
        cur.execute("SELECT value FROM system_settings WHERE key = 'daily_digest_enabled'")
        assert cur.fetchone()[0] == "0"
        cur.execute("SELECT value FROM system_settings WHERE key = 'daily_digest_schedule_time'")
        assert cur.fetchone()[0] == "09:00"

        # Verify alert_history backfill
        history = conn.execute("SELECT rule_name, incident_summary FROM alert_history WHERE rule_name = 'On-Demand Analysis'").fetchone()
        assert history is not None
        assert history[1] == "analysis result"
        conn.close()

    def test_migration_from_v2_to_v3(self, tmp_path: Path):
        """Upgrading an existing v2 database to v3 adds display_order, creates indexes, api_tokens, maintenance_sessions, and instance_id."""
        p = tmp_path / "v2_to_v3.db"
        conn = get_connection(p)
        from app.core.migrations import migrate_v1, migrate_v2
        migrate_v1(conn)
        migrate_v2(conn)
        set_user_version(conn, 2)

        # Insert drop_rules and alert_rules as they existed in v2
        conn.execute(
            """INSERT INTO drop_rules (name, message_pattern, is_regex, is_enabled, dropped_count, created_at)
               VALUES ('Drop 1', 'drop_pat_1', 0, 1, 0, datetime('now')),
                      ('Drop 2', 'drop_pat_2', 0, 1, 0, datetime('now'))"""
        )
        conn.execute(
            """INSERT INTO alert_rules (name, rule_type, is_enabled, created_at)
               VALUES ('Alert 1', 'threshold', 1, datetime('now')),
                      ('Alert 2', 'threshold', 1, datetime('now'))"""
        )
        conn.commit()
        conn.close()

        # Run migration runner to upgrade to v3
        run_migrations(p)

        conn = get_connection(p)
        assert get_user_version(conn) == LATEST

        # Verify display_order column and backfill display_order = id
        drop_rows = conn.execute("SELECT id, display_order FROM drop_rules ORDER BY id ASC").fetchall()
        assert len(drop_rows) == 2
        for r in drop_rows:
            assert r[0] == r[1]

        alert_rows = conn.execute("SELECT id, display_order FROM alert_rules ORDER BY id ASC").fetchall()
        assert len(alert_rows) == 2
        for r in alert_rows:
            assert r[0] == r[1]

        # Verify composite indexes
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        assert "idx_drop_rules_order" in indexes
        assert "idx_alert_rules_order" in indexes

        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "api_tokens" in tables
        assert "maintenance_sessions" in tables
        assert "docker_endpoints" in tables
        assert "ai_conversation_messages" in tables

        assert "idx_api_tokens_hash" not in indexes
        assert "idx_ai_conversation_audit_id" in indexes
        assert "idx_api_tokens_expires" in indexes
        assert "idx_maint_sessions_active" in indexes
        assert "idx_docker_endpoints_name" in indexes
        assert "idx_docker_endpoints_enabled" in indexes

        # Verify docker_endpoints default seed
        docker_row = conn.execute("SELECT id, name, url, source_alias, enabled FROM docker_endpoints WHERE id = 1").fetchone()
        assert docker_row is not None
        assert docker_row[1] == "Primary Docker"
        assert docker_row[3] == "docker"
        assert docker_row[4] == 1

        # Verify system_settings server_name and instance_id
        cur = conn.cursor()
        cur.execute("SELECT value FROM system_settings WHERE key = 'server_name'")
        assert cur.fetchone()[0] == "LogShed"

        cur.execute("SELECT value FROM system_settings WHERE key = 'instance_id'")
        instance_id = cur.fetchone()[0]
        assert len(instance_id) > 10
        conn.close()

    def test_migration_v2_to_v3_preserves_existing_identity(self, tmp_path: Path):
        """Upgrading v2 to v3 preserves existing custom server_name and instance_id if already present."""
        p = tmp_path / "v2_preserve_identity.db"
        conn = get_connection(p)
        from app.core.migrations import migrate_v1, migrate_v2
        migrate_v1(conn)
        migrate_v2(conn)
        set_user_version(conn, 2)

        # Pre-seed custom server_name and instance_id in v2
        conn.execute("INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES ('server_name', 'Production-Node-01', datetime('now'), 0)")
        conn.execute("INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES ('instance_id', 'custom-uuid-12345', datetime('now'), 0)")
        conn.commit()
        conn.close()

        run_migrations(p)

        conn = get_connection(p)
        assert get_user_version(conn) == LATEST
        cur = conn.cursor()
        cur.execute("SELECT value FROM system_settings WHERE key = 'server_name'")
        assert cur.fetchone()[0] == "Production-Node-01"
        cur.execute("SELECT value FROM system_settings WHERE key = 'instance_id'")
        assert cur.fetchone()[0] == "custom-uuid-12345"
        conn.close()

    def test_migration_v3_pre_release_seamless_upgrade(self, tmp_path: Path):
        """
        Deploying over a database already at PRAGMA user_version = 3 (e.g. from an
        earlier pre-release deployment without docker_endpoints) seamlessly ensures
        the docker_endpoints table and primary endpoint seed are created without error.
        """
        p = tmp_path / "v3_prerelease.db"
        conn = get_connection(p)
        from app.core.migrations import migrate_v1, migrate_v2
        migrate_v1(conn)
        migrate_v2(conn)
        # Create standard v3 tables without docker_endpoints and mark as user_version = 3
        conn.execute("ALTER TABLE drop_rules ADD COLUMN display_order INTEGER NOT NULL DEFAULT 0;")
        conn.execute("ALTER TABLE alert_rules ADD COLUMN display_order INTEGER NOT NULL DEFAULT 0;")
        conn.execute("""
            CREATE TABLE api_tokens (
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
        """)
        conn.execute("""
            CREATE TABLE maintenance_sessions (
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
                is_active INTEGER NOT NULL DEFAULT 1
            );
        """)
        set_user_version(conn, 3)
        conn.commit()

        # Verify docker_endpoints is absent before run_migrations
        cur = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='docker_endpoints';")
        assert cur.fetchone() is None
        conn.close()

        # Run migration runner over existing v3 database
        run_migrations(p)

        # Verify docker_endpoints and primary Docker host now exist
        conn = get_connection(p)
        assert get_user_version(conn) == LATEST
        cur = conn.execute("SELECT id, name, url, enabled FROM docker_endpoints WHERE id = 1;")
        row = cur.fetchone()
        assert row is not None
        assert row[0] == 1
        assert row[1] == "Primary Docker"
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "ai_conversation_messages" in tables
        conn.close()

    def test_migration_v3_pre_release_adds_conversation_table(self, tmp_path: Path):
        """A pre-release v3 database without ai_conversation_messages gains the table and index on startup."""
        p = tmp_path / "v3_no_conversations.db"
        _make_v3(p)
        conn = get_connection(p)
        conn.execute("DROP TABLE ai_conversation_messages;")
        conn.commit()
        conn.close()

        run_migrations(p)

        conn = get_connection(p)
        assert get_user_version(conn) == LATEST
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        conn.close()
        assert "ai_conversation_messages" in tables
        assert "idx_ai_conversation_audit_id" in indexes


# ===================================================================
# 2a. Migration Atomicity and v3 Repair
# ===================================================================

def _schema_snapshot(path: Path) -> tuple:
    """user_version plus every schema object and its SQL, for exact before/after comparisons."""
    conn = get_connection(path)
    try:
        objects = conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        return get_user_version(conn), objects
    finally:
        conn.close()


def _object_names(path: Path) -> set:
    return {(t, n) for t, n, _tbl, _sql in _schema_snapshot(path)[1]}


def _make_v3(path: Path) -> None:
    """A database built by the real migrations up to schema 3 (the 1.3.x schema)."""
    with mock.patch.object(migrations_mod, "MIGRATIONS", MIGRATIONS[:3]):
        run_migrations(path)


def _migrate_to(path: Path, version: int, monkeypatch) -> None:
    """Bring a database to an older schema version using the real migrations up to that version."""
    monkeypatch.setattr(migrations_mod, "MIGRATIONS", MIGRATIONS[:version])
    run_migrations(path)
    monkeypatch.setattr(migrations_mod, "MIGRATIONS", MIGRATIONS)


def _seed_v2_rules(path: Path) -> None:
    conn = get_connection(path)
    conn.execute(
        "INSERT INTO drop_rules (name, message_pattern, created_at) "
        "VALUES ('d1', 'p1', datetime('now')), ('d2', 'p2', datetime('now')), ('d3', 'p3', datetime('now'))"
    )
    conn.execute(
        "INSERT INTO alert_rules (name, rule_type, created_at) "
        "VALUES ('a1', 'threshold', datetime('now')), ('a2', 'threshold', datetime('now'))"
    )
    conn.commit()
    conn.close()


def _assert_rules_ordered_and_indexed(path: Path) -> None:
    conn = get_connection(path)
    try:
        for table in ("drop_rules", "alert_rules"):
            rows = conn.execute(f"SELECT id, display_order FROM {table} ORDER BY id").fetchall()
            assert rows, table
            assert all(rule_id == order for rule_id, order in rows), (table, rows)
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"idx_drop_rules_order", "idx_alert_rules_order"}.issubset(indexes)
    finally:
        conn.close()


def _make_beta_v3_db(path: Path, drop_order: tuple, alert_order: tuple) -> None:
    """A v3 database as an interrupted or earlier 1.3.0 build could leave it."""
    _make_v3(path)
    conn = get_connection(path)
    conn.execute("DROP INDEX idx_drop_rules_order")
    conn.execute("DROP INDEX idx_alert_rules_order")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_drop_rules_enabled ON drop_rules(is_enabled)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_alert_rules_enabled ON alert_rules(is_enabled)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_alert_history_rule_id ON alert_history(rule_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_api_tokens_hash ON api_tokens(token_hash)")
    for i, order in enumerate(drop_order):
        conn.execute(
            "INSERT INTO drop_rules (name, message_pattern, display_order, created_at) VALUES (?, 'p', ?, datetime('now'))",
            (f"d{i}", order),
        )
    for i, order in enumerate(alert_order):
        conn.execute(
            "INSERT INTO alert_rules (name, rule_type, display_order, created_at) VALUES (?, 'threshold', ?, datetime('now'))",
            (f"a{i}", order),
        )
    conn.commit()
    conn.close()


class TestMigrationAtomicity:

    @pytest.mark.parametrize("failing_version", [1, 2, 3])
    def test_failed_migration_leaves_previous_schema(self, tmp_path: Path, monkeypatch, failing_version: int):
        """A migration that fails after all its statements ran leaves no trace, and the next start completes it."""
        p = tmp_path / f"atomic_v{failing_version}.db"
        _migrate_to(p, failing_version - 1, monkeypatch)
        if failing_version == 3:
            _seed_v2_rules(p)
        before = _schema_snapshot(p)

        original = dict(MIGRATIONS)[failing_version]

        def _crash_after(conn: sqlite3.Connection) -> None:
            original(conn)
            raise RuntimeError("simulated crash")

        patched = [(v, _crash_after if v == failing_version else fn) for v, fn in MIGRATIONS]
        monkeypatch.setattr(migrations_mod, "MIGRATIONS", patched)
        with pytest.raises(RuntimeError, match="simulated crash"):
            run_migrations(p)
        assert _schema_snapshot(p) == before

        monkeypatch.setattr(migrations_mod, "MIGRATIONS", MIGRATIONS)
        run_migrations(p)
        assert _schema_snapshot(p)[0] == LATEST
        if failing_version == 3:
            _assert_rules_ordered_and_indexed(p)

    def test_failed_display_order_backfill_keeps_v2_state(self, tmp_path: Path, monkeypatch):
        """If the display_order backfill fails, the added column is rolled back and the next start backfills it."""
        p = tmp_path / "backfill_crash.db"
        _migrate_to(p, 2, monkeypatch)
        _seed_v2_rules(p)

        real_get_connection = migrations_mod.get_connection

        def _deny_backfill(action, arg1, arg2, _db, _source):
            if action == sqlite3.SQLITE_UPDATE and arg1 == "drop_rules" and arg2 == "display_order":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        def _connection_failing_backfill(path, *args, **kwargs):
            conn = real_get_connection(path, *args, **kwargs)
            conn.set_authorizer(_deny_backfill)
            return conn

        monkeypatch.setattr(migrations_mod, "get_connection", _connection_failing_backfill)
        with pytest.raises(sqlite3.DatabaseError):
            run_migrations(p)
        monkeypatch.setattr(migrations_mod, "get_connection", real_get_connection)

        conn = get_connection(p)
        assert get_user_version(conn) == 2
        assert "display_order" not in {r[1] for r in conn.execute("PRAGMA table_info(drop_rules)")}
        conn.close()

        run_migrations(p)
        _assert_rules_ordered_and_indexed(p)

    def test_v1_statements_tolerate_existing_objects(self, tmp_path: Path):
        """v1 uses IF NOT EXISTS, so it can run over objects left by an earlier partial run."""
        conn = get_connection(tmp_path / "v1_twice.db")
        migrate_v1(conn)
        conn.commit()
        migrate_v1(conn)
        conn.commit()
        conn.close()

    def test_run_migrations_twice_gives_identical_schema(self, tmp_path: Path):
        p = tmp_path / "twice.db"
        run_migrations(p)
        first = _schema_snapshot(p)
        run_migrations(p)
        assert _schema_snapshot(p) == first


class TestRepairV3:

    def test_unbackfilled_v3_database_is_backfilled_and_indexed(self, tmp_path: Path):
        """A v3 database whose rules were never backfilled gains display_order = id and the order indexes."""
        p = tmp_path / "beta_zeros.db"
        _make_beta_v3_db(p, drop_order=(0, 0, 0), alert_order=(0, 0))

        run_migrations(p)

        _assert_rules_ordered_and_indexed(p)
        fresh = tmp_path / "fresh.db"
        run_migrations(fresh)
        assert _object_names(p) == _object_names(fresh)

        repaired = _schema_snapshot(p)
        run_migrations(p)
        assert _schema_snapshot(p) == repaired

    def test_repair_drops_redundant_indexes(self, tmp_path: Path):
        p = tmp_path / "beta_indexes.db"
        _make_beta_v3_db(p, drop_order=(), alert_order=())
        run_migrations(p)
        conn = get_connection(p)
        indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        conn.close()
        assert indexes.isdisjoint(REDUNDANT_INDEXES)

    def test_repair_keeps_existing_rule_order(self, tmp_path: Path):
        """Rules that already carry an order, or a lone rule at 0, are left as they are."""
        p = tmp_path / "beta_ordered.db"
        _make_beta_v3_db(p, drop_order=(2, 3, 1), alert_order=(0,))

        run_migrations(p)

        conn = get_connection(p)
        drop_orders = [r[0] for r in conn.execute("SELECT display_order FROM drop_rules ORDER BY id")]
        alert_orders = [r[0] for r in conn.execute("SELECT display_order FROM alert_rules ORDER BY id")]
        conn.close()
        assert drop_orders == [2, 3, 1]
        assert alert_orders == [0]

    def test_repair_keeps_partly_ordered_rules(self, tmp_path: Path):
        """A table with some rules at 0 and others ordered is not renumbered."""
        p = tmp_path / "beta_mixed.db"
        _make_beta_v3_db(p, drop_order=(0, 0, 1), alert_order=(0, 0))
        run_migrations(p)
        conn = get_connection(p)
        drop_orders = [r[0] for r in conn.execute("SELECT display_order FROM drop_rules ORDER BY id")]
        alert_rows = conn.execute("SELECT id, display_order FROM alert_rules ORDER BY id").fetchall()
        conn.close()
        assert drop_orders == [0, 0, 1]
        assert all(rule_id == order for rule_id, order in alert_rows)

    @pytest.mark.parametrize("origin", ["fresh", "from_v2", "beta_v3_without_column"])
    def test_verify_hostname_defaults_on(self, tmp_path: Path, monkeypatch, origin: str):
        """Fresh, upgraded and repaired databases all end up with verify_hostname NOT NULL DEFAULT 1."""
        p = tmp_path / f"{origin}.db"
        if origin == "from_v2":
            _migrate_to(p, 2, monkeypatch)
        elif origin == "beta_v3_without_column":
            _make_v3(p)
            conn = get_connection(p)
            conn.execute("ALTER TABLE docker_endpoints DROP COLUMN verify_hostname")
            conn.commit()
            conn.close()

        run_migrations(p)

        conn = get_connection(p)
        info = {r[1]: r for r in conn.execute("PRAGMA table_info(docker_endpoints)")}
        conn.execute(
            "INSERT INTO docker_endpoints (name, url, created_at, updated_at) "
            "VALUES ('Second', 'tcp://10.0.0.9:2376', datetime('now'), datetime('now'))"
        )
        values = [r[0] for r in conn.execute("SELECT verify_hostname FROM docker_endpoints ORDER BY id")]
        conn.close()
        assert info["verify_hostname"][3] == 1  # NOT NULL
        assert info["verify_hostname"][4] == "1"  # DEFAULT 1
        assert values == [1, 1]

    @pytest.mark.parametrize("origin", ["fresh", "from_v2", "beta_v3_without_column"])
    def test_alert_history_has_sample_log_id(self, tmp_path: Path, monkeypatch, origin: str):
        """Fresh, upgraded and repaired databases all get a nullable alert_history.sample_log_id."""
        p = tmp_path / f"{origin}.db"
        if origin == "from_v2":
            _migrate_to(p, 2, monkeypatch)
            conn = get_connection(p)
            conn.execute(
                "INSERT INTO alert_history (rule_name, trigger_count, triggered_at) VALUES ('Old alert', 1, datetime('now'))"
            )
            conn.commit()
            conn.close()
        elif origin == "beta_v3_without_column":
            _make_v3(p)
            conn = get_connection(p)
            conn.execute("ALTER TABLE alert_history DROP COLUMN sample_log_id")
            conn.commit()
            conn.close()

        run_migrations(p)
        run_migrations(p)  # the repair is idempotent

        conn = get_connection(p)
        info = {r[1]: r for r in conn.execute("PRAGMA table_info(alert_history)")}
        values = [r[0] for r in conn.execute("SELECT sample_log_id FROM alert_history")]
        conn.close()
        assert info["sample_log_id"][2] == "INTEGER"
        assert info["sample_log_id"][3] == 0  # nullable
        assert all(v is None for v in values)



# ===================================================================
# 2b. AI Follow-up Conversation Messages
# ===================================================================

def _insert_audit(conn: sqlite3.Connection, timestamp: str = "2026-08-29T12:00:00+00:00") -> int:
    cur = conn.execute(
        "INSERT INTO ai_audit_log (timestamp, source_alias, app_name, log_count, model, prompt_sent, response_text) "
        "VALUES (?, 'srv', 'app', 1, 'm', 'prompt', 'diagnosis')",
        (timestamp,),
    )
    return cur.lastrowid


def _insert_message(conn: sqlite3.Connection, audit_id: int, role: str = "user", content: str = "q") -> None:
    conn.execute(
        "INSERT INTO ai_conversation_messages (audit_id, role, content, model, created_at) VALUES (?, ?, ?, 'm', datetime('now'))",
        (audit_id, role, content),
    )


class TestAiConversationMessages:

    def test_columns(self, db_path: Path):
        conn = get_connection(db_path)
        cols = {r[1]: (r[2], r[3], r[4]) for r in conn.execute("PRAGMA table_info(ai_conversation_messages)").fetchall()}
        fks = conn.execute("PRAGMA foreign_key_list(ai_conversation_messages)").fetchall()
        conn.close()

        assert set(cols) == {
            "id", "audit_id", "role", "content", "tokens_in", "tokens_out",
            "tokens_thoughts", "tokens_used", "model", "created_at",
        }
        assert cols["audit_id"][1] == 1
        assert cols["tokens_used"] == ("INTEGER", 1, "0")
        assert len(fks) == 1
        # (id, seq, table, from, to, on_update, on_delete, match)
        assert fks[0][2] == "ai_audit_log"
        assert fks[0][3] == "audit_id"
        assert fks[0][6] == "CASCADE"

    def test_role_check_constraint(self, db_path: Path):
        conn = get_connection(db_path)
        audit_id = _insert_audit(conn)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_message(conn, audit_id, role="system")
        conn.close()

    def test_unknown_audit_rejected(self, db_path: Path):
        conn = get_connection(db_path)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_message(conn, 4242)
        conn.close()

    def test_deleting_audit_entry_cascades(self, db_path: Path):
        conn = get_connection(db_path)
        kept = _insert_audit(conn)
        removed = _insert_audit(conn)
        _insert_message(conn, kept)
        _insert_message(conn, removed)
        _insert_message(conn, removed, role="assistant", content="a")
        conn.commit()

        conn.execute("DELETE FROM ai_audit_log WHERE id = ?", (removed,))
        conn.commit()
        rows = conn.execute("SELECT audit_id FROM ai_conversation_messages").fetchall()
        conn.close()
        assert rows == [(kept,)]

    def test_retention_prune_removes_threads_of_pruned_analyses(self, db_path: Path):
        from app.services.retention import execute_prune

        old_ts = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=30)).isoformat()
        new_ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        conn = get_connection(db_path)
        old_audit = _insert_audit(conn, old_ts)
        new_audit = _insert_audit(conn, new_ts)
        for audit_id, ts in ((old_audit, old_ts), (new_audit, new_ts)):
            conn.execute(
                "INSERT INTO alert_history (rule_name, trigger_count, ai_enrichment, ai_audit_id, triggered_at) "
                "VALUES ('On-Demand Analysis', 1, 1, ?, ?)",
                (audit_id, ts),
            )
            _insert_message(conn, audit_id)
        conn.commit()
        conn.close()

        result = execute_prune(db_path, retention_days=14)
        assert result["deleted_ai_audit"] == 1

        conn = get_connection(db_path)
        rows = conn.execute("SELECT audit_id FROM ai_conversation_messages").fetchall()
        conn.close()
        assert rows == [(new_audit,)]

    def test_data_access_functions(self, db_path: Path):
        from app.services.ai_service import (
            count_conversation_turns,
            delete_conversation_thread,
            get_conversation_messages,
            save_conversation_message,
        )

        conn = get_connection(db_path)
        audit_id = _insert_audit(conn)
        other_id = _insert_audit(conn)
        ts = "2026-08-29T12:10:00+00:00"
        save_conversation_message(conn, audit_id, "user", "why?", "gemini-x", ts)
        reply_id = save_conversation_message(
            conn, audit_id, "assistant", "because", "gemini-x", ts,
            tokens_in=100, tokens_out=20, tokens_thoughts=5, tokens_used=125,
        )
        save_conversation_message(conn, other_id, "user", "other", "gemini-x", ts)
        conn.commit()

        messages = get_conversation_messages(conn, audit_id)
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert messages[1] == {
            "id": reply_id,
            "role": "assistant",
            "content": "because",
            "tokens_used": 125,
            "model": "gemini-x",
            "created_at": ts,
        }
        assert count_conversation_turns(messages) == 1

        assert delete_conversation_thread(conn, audit_id) == 2
        conn.commit()
        assert get_conversation_messages(conn, audit_id) == []
        assert len(get_conversation_messages(conn, other_id)) == 1
        conn.close()



# ===================================================================
# 3. Start-up clean-up and the queries over the legacy logs table
# ===================================================================

class TestLegacyTableQueries:

    def test_startup_sanitization_clamps_future_timestamps(self, tmp_path: Path):
        """migrate_v2 should sanitize any future-dated timestamps without touching past logs."""
        db_file = tmp_path / "sanitize_test.db"
        from app.core.migrations import migrate_v1
        with open_db(db_file) as conn:
            migrate_v1(conn)
            set_user_version(conn, 1)
            conn.commit()

        future_ts = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=2)).isoformat()
        now_rec = datetime.datetime.now(datetime.timezone.utc).isoformat()
        past_ts = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1)).isoformat()
        past_rec = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1, seconds=5)).isoformat()

        with open_db(db_file) as conn:
            # Insert a corrupted row with timestamp in the future relative to now
            conn.execute(
                """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, '192.168.1.1', 'router', 'syslog', 1, 6, 'corrupted', 'raw')""",
                (future_ts, now_rec),
            )
            # Insert a historical row in the past (timestamp > received_at, but in past)
            conn.execute(
                """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES (?, ?, '192.168.1.1', 'router', 'syslog', 1, 6, 'historical_past', 'raw')""",
                (past_ts, past_rec),
            )
            conn.commit()

        # Run migration runner to upgrade to v2
        run_migrations(db_file)

        with open_db(db_file) as conn:
            row = conn.execute("SELECT timestamp, received_at FROM logs WHERE message = 'corrupted'").fetchone()
            assert row[0] == row[1]

            row_past = conn.execute("SELECT timestamp, received_at FROM logs WHERE message = 'historical_past'").fetchone()
            # Historical row in the past should NOT have been updated by bounded startup query
            assert row_past[0] == past_ts

    def test_startup_sanitization_query_uses_indexed_scan(self, db_path: Path):
        """Startup clamping query must use idx_logs_time_sev to prevent full table scans."""
        conn = get_connection(db_path)
        cur = conn.cursor()
        plan_rows = cur.execute(
            "EXPLAIN QUERY PLAN UPDATE logs SET timestamp = received_at "
            "WHERE timestamp > strftime('%Y-%m-%dT%H:%M:%S', 'now', '+1 minute') AND timestamp > received_at;"
        ).fetchall()
        conn.close()

        plan_str = " ".join(str(r) for r in plan_rows)
        assert "idx_logs_time_sev" in plan_str
        assert "SCAN logs" not in plan_str

    def test_facet_extraction_query_uses_indexes(self, db_path: Path):
        """Facet extraction query must use indexes for recent logs and configured host alias joins."""
        conn = get_connection(db_path)
        cur = conn.cursor()
        facet_plan = cur.execute(
            """EXPLAIN QUERY PLAN
            SELECT DISTINCT source_alias, source_ip, app_name
            FROM logs
            WHERE timestamp >= strftime('%Y-%m-%dT%H:%M:%S', 'now', '-7 days')
              AND (source_alias != '' OR source_ip != '')
              AND app_name != ''
            UNION
            SELECT DISTINCT l.source_alias, l.source_ip, l.app_name
            FROM host_aliases h
            JOIN logs l ON (l.source_ip = h.ip OR l.source_alias = h.alias OR l.source_alias = h.ip)
            WHERE (l.source_alias != '' OR l.source_ip != '') AND l.app_name != ''
            """
        ).fetchall()
        conn.close()

        plan_str = " ".join(str(r) for r in facet_plan)
        assert "idx_logs_time_sev" in plan_str
        assert "SEARCH l USING INDEX" in plan_str
        assert "SCAN logs" not in plan_str


# ===================================================================
# Unique saved view names (ignoring case)
# ===================================================================

_RENAMED_LOG = "saved views whose names were duplicates"


def _insert_saved_views(path: Path, views: list[tuple[int, str]]) -> None:
    conn = get_connection(path)
    conn.executemany(
        "INSERT INTO saved_views (id, name, query_params, is_pinned, created_at) VALUES (?, ?, '{}', 0, datetime('now'))",
        views,
    )
    conn.commit()
    conn.close()


def _saved_view_names(path: Path) -> dict[int, str]:
    conn = get_connection(path)
    try:
        return dict(conn.execute("SELECT id, name FROM saved_views ORDER BY id").fetchall())
    finally:
        conn.close()


def _renamed_log_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if _RENAMED_LOG in r.getMessage()]


# Views "Errors", "errors", " Errors ", "Errors (2)" and a blank name, as 1.2.1 could store them
_DUPLICATE_VIEWS = [(1, "Errors"), (2, "errors"), (3, " Errors "), (4, "Errors (2)"), (5, "   ")]
_DEDUPED_NAMES = {1: "Errors", 2: "errors (3)", 3: "Errors (4)", 4: "Errors (2)", 5: "Untitled view"}


class TestSavedViewNameDedupe:

    def test_upgrade_from_v2_renames_duplicates_and_adds_unique_index(self, tmp_path: Path, monkeypatch, caplog):
        """Later duplicates get the next free number (ignoring case), blank names become "Untitled view"."""
        p = tmp_path / "v2_views.db"
        _migrate_to(p, 2, monkeypatch)
        _insert_saved_views(p, _DUPLICATE_VIEWS)
        caplog.set_level(logging.INFO, logger="app.core.migrations")

        run_migrations(p)

        assert _saved_view_names(p) == _DEDUPED_NAMES
        assert _renamed_log_lines(caplog) == ["Renamed 3 saved views whose names were duplicates"]
        conn = get_connection(p)
        index = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='idx_saved_views_name_nocase'"
        ).fetchone()
        conn.close()
        assert index is not None
        assert "UNIQUE" in index[0].upper() and "COLLATE NOCASE" in index[0].upper()

    def test_repair_v3_renames_duplicates_and_second_run_changes_nothing(self, tmp_path: Path, caplog):
        """A v3 database from a 1.3.0 development build is cleaned up on start; the next start is a no-op."""
        p = tmp_path / "beta_views.db"
        _make_v3(p)
        conn = get_connection(p)
        conn.execute("DROP INDEX idx_saved_views_name_nocase")
        conn.commit()
        conn.close()
        _insert_saved_views(p, _DUPLICATE_VIEWS)
        caplog.set_level(logging.INFO, logger="app.core.migrations")

        run_migrations(p)

        assert _saved_view_names(p) == _DEDUPED_NAMES
        assert _renamed_log_lines(caplog) == ["Renamed 3 saved views whose names were duplicates"]

        snapshot = _schema_snapshot(p)
        caplog.clear()
        run_migrations(p)
        assert _saved_view_names(p) == _DEDUPED_NAMES
        assert _schema_snapshot(p) == snapshot
        assert _renamed_log_lines(caplog) == []

    def test_names_that_clash_only_after_trimming_are_renamed_with_the_index_present(self, tmp_path: Path):
        """The repair also works when the unique index already exists and two names differ only by spaces."""
        p = tmp_path / "trim_clash.db"
        _make_v3(p)
        _insert_saved_views(p, [(1, " Disk "), (2, "disk")])

        run_migrations(p)

        assert _saved_view_names(p) == {1: "Disk", 2: "disk (2)"}

    def test_several_blank_names(self, tmp_path: Path, monkeypatch):
        p = tmp_path / "blanks.db"
        _migrate_to(p, 2, monkeypatch)
        _insert_saved_views(p, [(1, ""), (2, "UNTITLED VIEW"), (3, "  "), (4, "Untitled view (2)")])

        run_migrations(p)

        assert _saved_view_names(p) == {
            1: "Untitled view",
            2: "UNTITLED VIEW (3)",
            3: "Untitled view (4)",
            4: "Untitled view (2)",
        }

    def test_suffix_fits_the_100_character_limit(self, tmp_path: Path, monkeypatch):
        """A long base name is shortened so the numbered name stays within 100 characters."""
        long_a = "a" * 100
        spaced = "b" * 95 + " " + "c" * 4  # cut at 96 characters leaves a trailing space
        p = tmp_path / "long_names.db"
        _migrate_to(p, 2, monkeypatch)
        _insert_saved_views(p, [(1, long_a), (2, long_a.upper()), (3, long_a), (4, spaced), (5, spaced)])

        run_migrations(p)

        names = _saved_view_names(p)
        assert names[1] == long_a
        assert names[2] == "A" * 96 + " (2)"
        assert names[3] == "a" * 96 + " (3)"
        assert names[4] == spaced
        assert names[5] == "b" * 95 + " (2)"
        assert all(len(name) <= 100 for name in names.values())

    def test_unique_names_are_left_alone(self, tmp_path: Path, monkeypatch, caplog):
        p = tmp_path / "unique.db"
        _migrate_to(p, 2, monkeypatch)
        _insert_saved_views(p, [(1, "Errors"), (2, "Warnings"), (3, "Errors (2)")])
        caplog.set_level(logging.INFO, logger="app.core.migrations")

        run_migrations(p)

        assert _saved_view_names(p) == {1: "Errors", 2: "Warnings", 3: "Errors (2)"}
        assert _renamed_log_lines(caplog) == []

    def test_index_refuses_a_name_that_differs_only_in_case(self, db_path: Path):
        conn = get_connection(db_path)
        conn.execute(
            "INSERT INTO saved_views (name, query_params, created_at) VALUES ('Errors', '{}', datetime('now'))"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO saved_views (name, query_params, created_at) VALUES ('ERRORS', '{}', datetime('now'))"
            )
        conn.close()


def _seed_settings(path: Path, values: dict[str, str]) -> None:
    conn = get_connection(path)
    for key, value in values.items():
        conn.execute(
            "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES (?, ?, datetime('now'), 0)",
            (key, value),
        )
    conn.commit()
    conn.close()


def _settings(path: Path, keys: tuple[str, ...]) -> dict[str, str]:
    conn = get_connection(path)
    rows = conn.execute(
        f"SELECT key, value FROM system_settings WHERE key IN ({', '.join('?' for _ in keys)})", keys
    ).fetchall()
    conn.close()
    return dict(rows)


class TestRetiredOpenAiDefaultModel:
    """gpt-4o, the 1.2.x default that saving the settings page stored, is removed once on upgrade."""

    KEYS = ("ai_provider", "ai_model", "ai_model_openai", "ai_model_openai_compatible", "ai_model_gemini")

    def test_upgrade_from_v2_removes_a_stored_gpt_4o(self, tmp_path: Path, monkeypatch, caplog):
        p = tmp_path / "v2_openai.db"
        _migrate_to(p, 2, monkeypatch)
        _seed_settings(p, {
            "ai_provider": "openai",
            "ai_model": "gpt-4o",
            "ai_model_openai": "gpt-4o",
            "ai_model_openai_compatible": "gpt-4o",
            "ai_model_gemini": "gemini-3.7-flash",
        })
        caplog.set_level(logging.INFO, logger="app.core.migrations")

        run_migrations(p)

        assert _settings(p, self.KEYS) == {
            "ai_provider": "openai",
            "ai_model_openai_compatible": "gpt-4o",
            "ai_model_gemini": "gemini-3.7-flash",
        }
        assert any("Removed the stored OpenAI model gpt-4o" in r.getMessage() for r in caplog.records)

    def test_other_choices_are_kept(self, tmp_path: Path, monkeypatch, caplog):
        p = tmp_path / "v2_other.db"
        _migrate_to(p, 2, monkeypatch)
        seeded = {"ai_provider": "gemini", "ai_model": "gpt-4o", "ai_model_openai": "gpt-4.1"}
        _seed_settings(p, seeded)
        caplog.set_level(logging.INFO, logger="app.core.migrations")

        run_migrations(p)

        assert _settings(p, self.KEYS) == seeded
        assert not any("Removed the stored OpenAI model" in r.getMessage() for r in caplog.records)

    def test_a_v3_database_keeps_gpt_4o_chosen_after_the_upgrade(self, tmp_path: Path):
        p = tmp_path / "v3_openai.db"
        run_migrations(p)
        _seed_settings(p, {"ai_provider": "openai", "ai_model_openai": "gpt-4o"})

        run_migrations(p)

        assert _settings(p, ("ai_model_openai",)) == {"ai_model_openai": "gpt-4o"}


def _make_newer_database(path: Path, version: int) -> bytes:
    """A real current database whose user_version claims a newer schema; returns the file's bytes."""
    run_migrations(path)
    conn = sqlite3.connect(str(path))
    conn.execute(f"PRAGMA user_version = {version}")
    conn.close()
    return path.read_bytes()


class TestDatabaseNewerThanApp:
    def test_a_newer_database_is_refused_and_left_unchanged(self, tmp_path: Path, caplog):
        p = tmp_path / "logs.db"
        latest = MIGRATIONS[-1][0]
        before = _make_newer_database(p, latest + 1)
        caplog.clear()  # building the newer database ran the migrations

        with caplog.at_level(logging.INFO, logger="app.core.migrations"):
            with pytest.raises(migrations_mod.DatabaseNewerThanAppError) as exc:
                run_migrations(p)

        assert exc.value.found_version == latest + 1
        assert exc.value.latest_version == latest
        message = str(exc.value)
        assert str(p) in message
        assert f"schema {latest + 1}" in message and f"schema {latest} at most" in message
        assert p.read_bytes() == before
        conn = sqlite3.connect(str(p))
        assert get_user_version(conn) == latest + 1
        conn.close()
        assert not any("Migrating" in r.getMessage() for r in caplog.records)

    def test_the_newest_known_version_still_starts(self, tmp_path: Path):
        p = tmp_path / "logs.db"
        run_migrations(p)
        run_migrations(p)
        conn = get_connection(p)
        assert get_user_version(conn) == MIGRATIONS[-1][0]
        conn.close()


class TestAlertRuleScopeUpgrade:
    """Schema v4 adds alert rule columns; rules made under 1.3.x keep what they did."""

    def test_v3_rules_get_no_host_filter(self, tmp_path: Path):
        p = tmp_path / "v3_rules.db"
        _make_v3(p)
        conn = get_connection(p)
        conn.execute(
            "INSERT INTO alert_rules (name, rule_type, filter_app, match_pattern, created_at) "
            "VALUES ('disk', 'threshold', 'smartd', 'failing', datetime('now'))"
        )
        conn.commit()
        conn.close()

        run_migrations(p)

        conn = get_connection(p)
        row = conn.execute("SELECT name, filter_app, filter_host FROM alert_rules").fetchone()
        conn.close()
        assert tuple(row) == ("disk", "smartd", None)

    def test_v3_rules_get_the_regex_choice_their_pattern_had(self, tmp_path: Path):
        p = tmp_path / "v3_patterns.db"
        _make_v3(p)
        conn = get_connection(p)
        patterns = {
            "words": "out of memory",
            "alternation": "failed (password|key)",
            "escape": r"error \d+",
            "windows path": r"C:\Temp",
            "empty": None,
            "star": "*",
        }
        for name, pattern in patterns.items():
            conn.execute(
                "INSERT INTO alert_rules (name, rule_type, match_pattern, created_at) VALUES (?, 'pattern', ?, datetime('now'))",
                (name, pattern),
            )
        conn.commit()
        conn.close()

        run_migrations(p)

        conn = get_connection(p)
        stored = dict(conn.execute("SELECT name, is_regex FROM alert_rules").fetchall())
        conn.close()
        assert stored == {"words": 0, "alternation": 1, "escape": 1, "windows path": 0, "empty": 0, "star": 0}


class TestLocalDockerHostSettingsMoveToItsRow:
    """Up to 1.4.x the local Docker host's settings were kept in system_settings and in its row."""

    KEYS = ("enable_docker", "docker_source_alias", "docker_exclude_containers")

    @staticmethod
    def _old(path: Path, schema: int, monkeypatch, settings: dict, row_enabled: int = 1) -> None:
        _migrate_to(path, schema, monkeypatch)
        with open_db(path) as conn:
            conn.execute(
                "UPDATE docker_endpoints SET source_alias = 'nas-docker', exclude_containers = 'cadvisor', enabled = ? WHERE id = 1",
                (row_enabled,),
            )
            for key, value in settings.items():
                conn.execute(
                    "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES (?, ?, datetime('now'), 0)",
                    (key, value),
                )
            conn.commit()

    def _after(self, path: Path) -> tuple[tuple, dict]:
        run_migrations(path)
        with open_db(path) as conn:
            row = tuple(conn.execute(
                "SELECT enabled, source_alias, exclude_containers FROM docker_endpoints WHERE id = 1"
            ).fetchone())
            stored = dict(conn.execute("SELECT key, value FROM system_settings").fetchall())
        return row, stored

    @pytest.mark.parametrize("schema", [3, 4])
    def test_a_switch_that_was_off_turns_the_row_off_and_the_copies_go(self, tmp_path: Path, monkeypatch, schema):
        p = tmp_path / "old.db"
        self._old(p, schema, monkeypatch, {
            "enable_docker": "0", "docker_source_alias": "nas-docker", "docker_exclude_containers": "cadvisor",
        })
        row, stored = self._after(p)
        assert row == (0, "nas-docker", "cadvisor")
        assert not set(self.KEYS) & set(stored)
        assert "former_docker_aliases" not in stored

    @pytest.mark.parametrize("switch", ["1", None])
    def test_a_switch_that_was_on_or_unset_leaves_the_row_as_it_was(self, tmp_path: Path, monkeypatch, switch):
        for row_enabled in (0, 1):
            p = tmp_path / f"old-{row_enabled}.db"
            self._old(p, 4, monkeypatch, {} if switch is None else {"enable_docker": switch}, row_enabled=row_enabled)
            row, stored = self._after(p)
            assert row == (row_enabled, "nas-docker", "cadvisor")
            assert not set(self.KEYS) & set(stored)

    def test_a_stored_alias_the_row_does_not_have_stays_a_docker_name(self, tmp_path: Path, monkeypatch):
        from app.core.utils import load_docker_source_aliases

        p = tmp_path / "old.db"
        self._old(p, 4, monkeypatch, {"docker_source_alias": " old-docker ", "former_docker_aliases": '["gone"]'})
        _row, stored = self._after(p)
        assert stored["former_docker_aliases"] == '["gone", "old-docker"]'
        with open_db(p) as conn:
            assert {"old-docker", "nas-docker", "gone", "docker"} == load_docker_source_aliases(conn)

    def test_the_built_in_name_is_not_listed_as_former(self, tmp_path: Path, monkeypatch):
        p = tmp_path / "old.db"
        self._old(p, 4, monkeypatch, {"docker_source_alias": "docker"})
        _row, stored = self._after(p)
        assert "former_docker_aliases" not in stored

    def test_no_legacy_table_adds_no_former_alias(self, tmp_path: Path, monkeypatch):
        p = tmp_path / "old.db"
        self._old(p, 4, monkeypatch, {"docker_source_alias": "old-docker"})
        with open_db(p) as conn:
            conn.execute("DROP TABLE IF EXISTS logs_fts")
            conn.execute("DROP TABLE logs")
        _row, stored = self._after(p)
        assert "former_docker_aliases" not in stored and "docker_source_alias" not in stored

    def test_a_damaged_former_list_or_switch_and_no_row_one(self, tmp_path: Path, monkeypatch):
        p = tmp_path / "old.db"
        self._old(p, 4, monkeypatch, {
            "enable_docker": "maybe", "docker_source_alias": "old-docker", "former_docker_aliases": '{"a": 1}',
        })
        row, stored = self._after(p)
        # An unreadable switch counted as on, so the row stays as it was
        assert row == (1, "nas-docker", "cadvisor")
        assert stored["former_docker_aliases"] == '["old-docker"]'

        q = tmp_path / "no-row.db"
        self._old(q, 4, monkeypatch, {"enable_docker": "0", "docker_source_alias": "old-docker"})
        with open_db(q) as conn:
            conn.execute("DELETE FROM docker_endpoints")
        run_migrations(q)
        with open_db(q) as conn:
            stored = dict(conn.execute("SELECT key, value FROM system_settings").fetchall())
            assert conn.execute("SELECT count(*) FROM docker_endpoints").fetchone()[0] == 0
        assert not set(self.KEYS) & set(stored) and "former_docker_aliases" not in stored


def test_the_docker_variables_fill_host_one_on_a_new_database_only(tmp_path: Path, monkeypatch):
    p = tmp_path / "new.db"
    monkeypatch.setenv("ENABLE_DOCKER", "false")
    monkeypatch.setenv("DOCKER_SOURCE_ALIAS", "nas-docker")
    monkeypatch.setenv("DOCKER_EXCLUDE_CONTAINERS", "cadvisor")
    run_migrations.uncached(p)
    monkeypatch.setenv("ENABLE_DOCKER", "true")
    monkeypatch.setenv("DOCKER_SOURCE_ALIAS", "other")
    monkeypatch.setenv("DOCKER_EXCLUDE_CONTAINERS", "")
    run_migrations(p)
    with open_db(p) as conn:
        row = conn.execute("SELECT enabled, source_alias, exclude_containers FROM docker_endpoints WHERE id = 1").fetchone()
        copies = conn.execute(
            "SELECT count(*) FROM system_settings WHERE key IN ('enable_docker', 'docker_source_alias', 'docker_exclude_containers')"
        ).fetchone()[0]
    assert tuple(row) == (0, "nas-docker", "cadvisor")
    assert copies == 0


class TestV5MaintenanceDropErrorsMigration:
    """Migration v5 rewrites active drop_errors sessions and schedules to silence_alerts."""

    @staticmethod
    def _v4_db(path: Path, monkeypatch) -> None:
        from app.core import migrations as m

        monkeypatch.setattr(m, "MIGRATIONS", [(v, fn) for v, fn in m.MIGRATIONS if v <= 4])
        m.run_migrations(path)

    def test_rewrites_active_sessions_and_schedules_keeping_ended_rows_and_dropped_count(
        self, tmp_path: Path, monkeypatch
    ):
        import json

        p = tmp_path / "maint.db"
        self._v4_db(p, monkeypatch)
        with open_db(p) as conn:
            conn.execute(
                "INSERT INTO maintenance_sessions "
                "(session_id, initiated_by, reason, log_handling, target_app, created_at, expires_at, is_active, dropped_count) "
                "VALUES ('active-1', 'web_ui', 'Backup', 'drop_errors', 'restic', '2026-12-01T00:00:00Z', '2099-01-01T00:00:00Z', 1, 0)"
            )
            conn.execute(
                "INSERT INTO maintenance_sessions "
                "(session_id, initiated_by, reason, log_handling, target_app, created_at, expires_at, is_active, dropped_count) "
                "VALUES ('ended-1', 'web_ui', 'Old', 'drop_errors', 'restic', '2026-11-01T00:00:00Z', '2026-11-01T01:00:00Z', 0, 7)"
            )
            schedules = [
                {"id": "s1", "name": "Nightly", "enabled": True, "recurrence": "daily", "start_time": "02:00",
                 "duration_minutes": 30, "log_handling": "drop_errors", "target_app": "restic"},
                {"id": "s2", "name": "Weekly", "enabled": True, "recurrence": "weekly", "start_time": "03:00",
                 "duration_minutes": 60, "log_handling": "silence_alerts"},
            ]
            conn.execute(
                "INSERT INTO system_settings (key, value, updated_at, is_encrypted) "
                "VALUES ('maintenance_schedules', ?, '2026-12-01T00:00:00Z', 0)",
                (json.dumps(schedules),),
            )
            conn.commit()

        monkeypatch.undo()
        run_migrations(p, backup=False)

        with open_db(p) as conn:
            rows = {
                r[0]: (r[1], r[2])
                for r in conn.execute("SELECT session_id, log_handling, dropped_count FROM maintenance_sessions").fetchall()
            }
            sched_raw = conn.execute(
                "SELECT value FROM system_settings WHERE key = 'maintenance_schedules'"
            ).fetchone()[0]
        assert rows["active-1"] == ("silence_alerts", 0)
        assert rows["ended-1"] == ("drop_errors", 7)
        saved_schedules = json.loads(sched_raw)
        assert [s["log_handling"] for s in saved_schedules] == ["silence_alerts", "silence_alerts"]

    def test_damaged_maintenance_schedules_json_does_not_fail_migration(self, tmp_path: Path, monkeypatch):
        p = tmp_path / "bad-sched.db"
        self._v4_db(p, monkeypatch)
        with open_db(p) as conn:
            conn.execute(
                "INSERT INTO system_settings (key, value, updated_at, is_encrypted) "
                "VALUES ('maintenance_schedules', '{not-json', '2026-12-01T00:00:00Z', 0)"
            )
            conn.commit()

        monkeypatch.undo()
        run_migrations(p, backup=False)
        with open_db(p) as conn:
            assert get_user_version(conn) == LATEST


def test_v5_adds_the_quiet_source_rule_columns_and_state_table(tmp_path: Path, monkeypatch):
    from app.core import migrations as m

    p = tmp_path / "v4.db"
    monkeypatch.setattr(m, "MIGRATIONS", [(v, fn) for v, fn in m.MIGRATIONS if v <= 4])
    m.run_migrations(p)
    with open_db(p) as conn:
        conn.execute(
            "INSERT INTO alert_rules (name, rule_type, is_enabled, created_at) VALUES ('Old', 'threshold', 1, '2026-01-01')"
        )
        conn.execute("INSERT INTO alert_history (rule_name, triggered_at) VALUES ('Old', '2026-01-01')")
        conn.commit()
    monkeypatch.undo()
    run_migrations(p, backup=False)
    with open_db(p) as conn:
        # Rules from before 1.5.0 keep notifying
        assert conn.execute("SELECT notify_recovery, group_by, notify FROM alert_rules").fetchall() == [(1, None, 1)]
        assert conn.execute("SELECT event, trigger_host, trigger_app FROM alert_history").fetchall() == [(None, None, None)]
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO alert_silence_state (rule_id, source_key, fingerprint, state, since_us) VALUES (1, '', 'f', 'armed', 1)"
        )
        conn.execute(
            "INSERT INTO alert_group_cooldown (rule_id, bucket_key, until_us) VALUES (1, 'host:nas', 1)"
        )
        conn.execute("DELETE FROM alert_rules")
        assert conn.execute("SELECT count(*) FROM alert_silence_state").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM alert_group_cooldown").fetchone()[0] == 0


def test_v5_rewrites_host_alias_addresses_into_the_form_peers_arrive_in(tmp_path: Path, monkeypatch):
    from app.core import migrations as m

    p = tmp_path / "v4.db"
    monkeypatch.setattr(m, "MIGRATIONS", [(v, fn) for v, fn in m.MIGRATIONS if v <= 4])
    m.run_migrations(p)
    rows = [
        ("192.168.1.10", "nas", "2026-01-01"),
        ("docker", "unraid", "2026-01-01"),
        ("2001:DB8::1", "router", "2026-01-02"),
        # Two forms of one address: the newer one is kept
        ("2001:db8:0::2", "old-switch", "2026-01-03"),
        ("2001:DB8::2", "switch", "2026-01-04"),
        # One already in the standard form is kept over a newer long form
        ("fd00::5", "printer", "2026-01-05"),
        ("FD00:0::5", "printer-new", "2026-01-06"),
        ("not-an-address", "legacy", "2026-01-07"),
        (None, "no-address", "2026-01-08"),
    ]
    with open_db(p) as conn:
        conn.executemany("INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, ?)", rows)
        conn.commit()
    monkeypatch.undo()
    monkeypatch.setattr(m, "MIGRATIONS", [(v, fn) for v, fn in m.MIGRATIONS if v <= 5])
    run_migrations(p, backup=False)
    with open_db(p) as conn:
        assert dict(conn.execute("SELECT ip, alias FROM host_aliases").fetchall()) == {
            "192.168.1.10": "nas",
            "docker": "unraid",
            "2001:db8::1": "router",
            "2001:db8::2": "switch",
            "fd00::5": "printer",
            "not-an-address": "legacy",
            None: "no-address",
        }


def test_v6_adds_the_alert_history_bucket_columns(tmp_path: Path, monkeypatch):
    from app.core import migrations as m

    p = tmp_path / "v5.db"
    monkeypatch.setattr(m, "MIGRATIONS", [(v, fn) for v, fn in m.MIGRATIONS if v <= 5])
    m.run_migrations(p)
    with open_db(p) as conn:
        conn.execute(
            "INSERT INTO alert_history (rule_name, triggered_at, trigger_host) VALUES ('Old', '2026-01-01', 'nas')"
        )
        conn.commit()
    monkeypatch.undo()
    run_migrations(p, backup=False)
    with open_db(p) as conn:
        assert get_user_version(conn) == 6
        # A firing recorded before 2.0.0 keeps its host and has no bucket, so a retry matches by name as before
        assert conn.execute(
            "SELECT trigger_host, trigger_bucket, trigger_source_ip FROM alert_history"
        ).fetchall() == [("nas", None, None)]


def test_v6_adds_the_drop_rule_log_pattern_column(tmp_path: Path, monkeypatch):
    from app.core import migrations as m

    p = tmp_path / "v5.db"
    monkeypatch.setattr(m, "MIGRATIONS", [(v, fn) for v, fn in m.MIGRATIONS if v <= 5])
    m.run_migrations(p)
    with open_db(p) as conn:
        conn.execute(
            "INSERT INTO drop_rules (name, message_pattern, is_regex, created_at) VALUES ('Old', '^x$', 1, '2026-01-01')"
        )
        conn.commit()
    monkeypatch.undo()
    run_migrations(p, backup=False)
    with open_db(p) as conn:
        # A rule from before 2.0.0 has no log pattern, so it shows as the expression it is
        assert conn.execute("SELECT name, message_pattern, pattern_template FROM drop_rules").fetchall() == [
            ("Old", "^x$", None)
        ]


def test_v6_adds_the_severity_rules_table(tmp_path: Path, monkeypatch):
    from app.core import migrations as m

    p = tmp_path / "v5.db"
    monkeypatch.setattr(m, "MIGRATIONS", [(v, fn) for v, fn in m.MIGRATIONS if v <= 5])
    m.run_migrations(p)
    with open_db(p) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'severity_rules'").fetchone() is None
    monkeypatch.undo()
    run_migrations(p, backup=False)
    with open_db(p) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(severity_rules)")}
        assert cols == {
            "id", "name", "source_pattern", "app_pattern", "message_pattern", "is_regex", "sent_severity",
            "new_severity", "is_enabled", "display_order", "changed_count", "created_at",
        }
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = 'idx_severity_rules_order'"
        ).fetchone()


def test_v6_makes_one_host_per_alias_name_with_its_addresses(tmp_path: Path, monkeypatch):
    from app.core import migrations as m

    p = tmp_path / "v5.db"
    monkeypatch.setattr(m, "MIGRATIONS", [(v, fn) for v, fn in m.MIGRATIONS if v <= 5])
    m.run_migrations(p)
    rows = [
        ("192.168.1.20", "nas", "Rack 2", "2026-01-01"),
        ("2001:db8::20", " NAS ", None, "2026-01-02"),
        ("192.168.1.1", "router", "", "2026-01-03"),
        ("docker", "unraid", "Local Docker", "2026-01-04"),
        ("192.168.1.30", "", None, "2026-01-05"),
        (None, "no-address", None, "2026-01-06"),
        # The same machine's syslog under the local Docker host's name, which v5 allowed
        ("192.168.1.10", "Unraid", None, "2026-01-07"),
    ]
    with open_db(p) as conn:
        conn.executemany("INSERT INTO host_aliases (ip, alias, notes, created_at) VALUES (?, ?, ?, ?)", rows)
        conn.commit()
    monkeypatch.undo()
    run_migrations(p, backup=False)
    with open_db(p) as conn:
        assert get_user_version(conn) == 6
        hosts = conn.execute(
            "SELECT h.alias, h.notes, group_concat(a.ip, ' ') FROM syslog_hosts h"
            " JOIN syslog_host_addresses a ON a.host_id = h.id GROUP BY h.id ORDER BY h.id"
        ).fetchall()
        # Same name in any case is one host, named as the newest row spells it, with the newest notes it had
        assert hosts == [
            ("NAS", "Rack 2", "192.168.1.20 2001:db8::20"),
            ("router", "", "192.168.1.1"),
            ("Unraid", "Local Docker", "docker 192.168.1.10"),
            ("192.168.1.30", None, "192.168.1.30"),
        ]
        assert conn.execute("SELECT type FROM sqlite_master WHERE name = 'host_aliases'").fetchone()[0] == "view"
        assert sorted(conn.execute("SELECT ip, alias, notes FROM host_aliases").fetchall()) == [
            ("192.168.1.1", "router", ""),
            ("192.168.1.10", "Unraid", "Local Docker"),
            ("192.168.1.20", "NAS", "Rack 2"),
            ("192.168.1.30", "192.168.1.30", None),
            ("2001:db8::20", "NAS", "Rack 2"),
            ("docker", "Unraid", "Local Docker"),
        ]


def test_host_aliases_view_takes_writes_as_the_table_did(db_path: Path):
    with open_db(db_path) as conn:
        add = "INSERT INTO host_aliases (ip, alias, notes, created_at) VALUES (?, ?, ?, '2026-01-01')"
        conn.execute(add, ("10.0.0.1", "nas", "Rack"))
        conn.execute(add, ("fd00::1", "NAS", None))  # joins the host of that name
        conn.execute(add, ("10.0.0.2", "printer", None))
        assert conn.execute("SELECT count(*) FROM syslog_hosts").fetchone()[0] == 2
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(add, ("10.0.0.1", "other", None))
        # Replacing an address moves it, and a host left with no address goes
        conn.execute("INSERT OR REPLACE INTO host_aliases (ip, alias, created_at) VALUES ('10.0.0.2', 'nas', 'x')")
        assert conn.execute("SELECT alias FROM syslog_hosts").fetchall() == [("nas",)]
        conn.execute("UPDATE host_aliases SET alias = 'storage' WHERE ip = 'fd00::1'")
        assert sorted(conn.execute("SELECT ip, alias FROM host_aliases").fetchall()) == [
            ("10.0.0.1", "storage"), ("10.0.0.2", "storage"), ("fd00::1", "storage")
        ]
        conn.execute("DELETE FROM host_aliases WHERE ip IN ('10.0.0.1', '10.0.0.2')")
        assert conn.execute("SELECT count(*) FROM syslog_hosts").fetchone()[0] == 1
        conn.execute("DELETE FROM host_aliases")
        assert conn.execute("SELECT count(*) FROM syslog_hosts").fetchone()[0] == 0


def _schema_text(path: Path) -> str:
    """Every table, index, view and trigger of a database as SQL, one per line and sorted, with whitespace evened out."""
    with open_db(path) as conn:
        # SQLite makes the shadow tables of a full-text index itself, so their SQL depends on its version
        shadow = {row[1] for row in conn.execute("PRAGMA table_list") if row[2] == "shadow"}
        rows = conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
            " ORDER BY type, name"
        ).fetchall()
    return "".join(" ".join(sql.split()) + ";\n" for _type, name, sql in rows if name not in shadow)


def test_v6_makes_the_schema_it_was_frozen_with(tmp_path: Path, monkeypatch):
    """
    Preview and beta databases are already at schema 6, so they never run an edit to v6: a schema
    change is a new step. Do not update the saved schema to make this test pass.
    """
    p = tmp_path / "v6.db"
    monkeypatch.setattr(migrations_mod, "MIGRATIONS", [(v, fn) for v, fn in MIGRATIONS if v <= 6])
    migrations_mod.run_migrations(p)
    with open_db(p) as conn:
        assert get_user_version(conn) == 6
    frozen = (Path(__file__).parent / "fixtures" / "schema_v6.sql").read_text()
    assert _schema_text(p).splitlines() == frozen.splitlines(), "v6 is frozen: add a new migration step instead"
