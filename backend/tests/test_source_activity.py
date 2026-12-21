"""
When each source last sent a log: ingest notes every stored batch in memory, the times are saved
to source_last_seen and read back at start-up, and Settings -> Sources shows them on alias and
Docker host rows.
"""

import asyncio
import datetime
import sqlite3
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import pipeline as pipeline_mod
from app.collectors.syslog import AliasCache, name_syslog_host
from app.core.day_files import CERTIFICATE_NAME_KEY, KIND_DOCKER, KIND_INGEST, KIND_INTERNAL, KIND_SYSLOG
from app.core.migrations import run_migrations
from app.core.pipeline import QueueConsumer, get_queue
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.main import create_app
from app.services import source_activity
from app.services.source_activity import (
    SourceActivity,
    certificate_key,
    get_source_activity,
    init_source_activity,
    us_to_iso,
)
from tests.db_helpers import open_db
from tests.alias_helpers import flat_aliases

NAS_IP = "192.168.10.20"
VPS_IP = "203.0.113.7"
T0 = 1_763_200_000_000_000  # 2025-11-15 09:46:40 UTC, in microseconds


@pytest.fixture
def db_file(tmp_path: Path, monkeypatch) -> Path:
    pipeline_mod._log_queue = None
    reset_crypto_cache()
    path = tmp_path / "activity.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    run_migrations(path)
    get_or_create_master_key(tmp_path / ".secret_key")
    yield path
    pipeline_mod._log_queue = None


def _saved(db_file: Path) -> dict[tuple[str, int], int]:
    with open_db(db_file) as conn:
        rows = conn.execute("SELECT source_ip, source_kind, last_seen_us FROM source_last_seen").fetchall()
    return {(r[0], r[1]): r[2] for r in rows}


class TestMap:
    def test_a_batch_marks_each_source_as_seen_once(self):
        activity = SourceActivity()
        activity.note(
            [
                {"source_ip": NAS_IP, "source_kind": KIND_SYSLOG},
                {"source_ip": NAS_IP, "source_kind": KIND_SYSLOG},
                {"source_ip": NAS_IP, "source_kind": KIND_INGEST},
                {"source_ip": "docker", "source_kind": KIND_DOCKER},
            ],
            now_us=T0,
        )
        assert activity.last_seen(NAS_IP, KIND_SYSLOG) == T0
        assert activity.last_seen(NAS_IP, KIND_INGEST) == T0
        assert activity.last_seen("docker", KIND_DOCKER) == T0
        assert activity.last_seen(NAS_IP, KIND_DOCKER) is None

    def test_an_address_shows_its_newest_log_of_any_kind(self):
        activity = SourceActivity()
        activity.note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0)
        activity.note([{"source_ip": NAS_IP, "source_kind": KIND_INGEST}], now_us=T0 + 5)
        assert activity.by_address() == {NAS_IP: T0 + 5}
        assert activity.last_seen(NAS_IP) == T0 + 5
        assert activity.last_seen("10.9.9.9") is None

    def test_logshed_own_logs_count_for_its_own_address(self):
        activity = SourceActivity()
        activity.note([{"source_ip": "127.0.0.1", "source_kind": KIND_INTERNAL}], now_us=T0)
        assert activity.by_address() == {"127.0.0.1": T0}

    def test_made_up_addresses_cannot_grow_the_map_without_end(self, monkeypatch):
        monkeypatch.setattr(source_activity, "MAX_SOURCES", 10)
        monkeypatch.setattr(source_activity, "KEEP_AFTER_EVICTION", 6)
        activity = SourceActivity()
        for i in range(11):
            activity.note([{"source_ip": f"10.0.0.{i}", "source_kind": KIND_SYSLOG}], now_us=T0 + i)
        kept = activity.by_address()
        # The newest six stay, the ones heard from longest ago go
        assert set(kept) == {f"10.0.0.{i}" for i in range(5, 11)}


    def test_configured_sources_are_never_forgotten(self, db_file: Path, monkeypatch):
        """A flood of made-up addresses does not push out a quiet alias or Docker host."""
        monkeypatch.setattr(source_activity, "MAX_SOURCES", 10)
        monkeypatch.setattr(source_activity, "KEEP_AFTER_EVICTION", 6)
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, 'nas', CURRENT_TIMESTAMP)", (NAS_IP,)
            )
            conn.execute(
                "INSERT INTO docker_endpoints (name, url, source_alias, enabled, created_at, updated_at) VALUES"
                " ('Media', 'tcp://10.0.5.20:2375', 'media', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        activity = SourceActivity(db_file)
        activity.load()
        # The configured sources are the quietest
        activity.note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0 - 100)
        activity.note([{"source_ip": "10.0.5.20", "source_kind": KIND_DOCKER}], now_us=T0 - 99)
        for i in range(11):
            activity.note([{"source_ip": f"10.0.0.{i}", "source_kind": KIND_SYSLOG}], now_us=T0 + i)
        kept = activity.by_address()
        assert kept[NAS_IP] == T0 - 100
        assert kept["10.0.5.20"] == T0 - 99
        # The flood's oldest go: past 10 sources (at 10.0.0.8) the map was cut to 6, the two configured
        # ones and the four newest others, and 10.0.0.9 and 10.0.0.10 came after
        assert set(kept) - {NAS_IP, "10.0.5.20"} == {f"10.0.0.{i}" for i in range(5, 11)}


class TestSaved:
    def test_flush_saves_and_load_reads_back_after_a_restart(self, db_file: Path):
        activity = SourceActivity(db_file)
        activity.note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0)
        assert activity.flush() == 1
        assert _saved(db_file) == {(NAS_IP, KIND_SYSLOG): T0}
        # Nothing changed since: nothing to write
        assert activity.flush() == 0

        restarted = SourceActivity(db_file)
        assert restarted.load() == 1
        assert restarted.last_seen(NAS_IP, KIND_SYSLOG) == T0

    def test_a_saved_time_never_moves_back(self, db_file: Path):
        with open_db(db_file) as conn:
            conn.execute("INSERT INTO source_last_seen VALUES (?, ?, ?)", (NAS_IP, KIND_SYSLOG, T0 + 100))
        activity = SourceActivity(db_file)
        activity.note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0)
        activity.flush()
        assert _saved(db_file) == {(NAS_IP, KIND_SYSLOG): T0 + 100}
        # And loading keeps a newer time already in memory
        activity.note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0 + 200)
        activity.load()
        assert activity.last_seen(NAS_IP, KIND_SYSLOG) == T0 + 200

    def test_forgotten_sources_are_deleted_from_the_table(self, db_file: Path, monkeypatch):
        monkeypatch.setattr(source_activity, "MAX_SOURCES", 2)
        monkeypatch.setattr(source_activity, "KEEP_AFTER_EVICTION", 2)
        activity = SourceActivity(db_file)
        activity.note([{"source_ip": "10.0.0.1", "source_kind": KIND_SYSLOG}], now_us=T0)
        activity.flush()
        activity.note([{"source_ip": "10.0.0.2", "source_kind": KIND_SYSLOG}], now_us=T0 + 1)
        activity.note([{"source_ip": "10.0.0.3", "source_kind": KIND_SYSLOG}], now_us=T0 + 2)
        activity.flush()
        assert sorted(_saved(db_file)) == [("10.0.0.2", KIND_SYSLOG), ("10.0.0.3", KIND_SYSLOG)]

    def test_a_failed_save_is_tried_again_at_the_next_flush(self, db_file: Path):
        activity = SourceActivity(db_file)
        activity.note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0)
        with open_db(db_file) as conn:
            conn.execute("ALTER TABLE source_last_seen RENAME TO moved")
        with pytest.raises(sqlite3.Error):
            activity.flush()
        with open_db(db_file) as conn:
            conn.execute("ALTER TABLE moved RENAME TO source_last_seen")
        assert activity.flush() == 1
        assert _saved(db_file) == {(NAS_IP, KIND_SYSLOG): T0}

    def test_a_database_without_the_table_loads_nothing(self, tmp_path: Path):
        path = tmp_path / "old.db"
        sqlite3.connect(path).close()
        assert SourceActivity(path).load() == 0

    def test_start_up_reads_the_saved_times_into_the_process_map(self, db_file: Path):
        with open_db(db_file) as conn:
            conn.execute("INSERT INTO source_last_seen VALUES (?, ?, ?)", (NAS_IP, KIND_SYSLOG, T0))
        init_source_activity(db_file)
        assert get_source_activity().last_seen(NAS_IP) == T0

    def test_the_upgrade_to_schema_4_adds_the_table(self, db_file: Path):
        with open_db(db_file) as conn:
            columns = [r[1] for r in conn.execute("PRAGMA table_info(source_last_seen)")]
        assert columns == ["source_ip", "source_kind", "last_seen_us"]


class TestIngest:
    @pytest.mark.asyncio
    async def test_a_stored_batch_marks_its_sources_seen(self, db_file: Path):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        entry = {
            "timestamp": now, "received_at": now, "source_ip": NAS_IP, "source_alias": NAS_IP,
            "source_kind": KIND_SYSLOG, "app_name": "smartd", "facility": 1, "severity": 6,
            "message": "disk ok", "raw": "disk ok",
        }
        q = get_queue()
        q.put_nowait(entry)
        batch = [q.get_nowait()]
        consumer = QueueConsumer(db_file)
        consumer._running = True
        assert await asyncio.wait_for(consumer._flush_batch(batch, q), timeout=5) is True
        await asyncio.to_thread(consumer._close_conn)
        assert get_source_activity().last_seen(NAS_IP, KIND_SYSLOG) is not None


@pytest_asyncio.fixture
async def client(db_file: Path):
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://testserver") as ac:
        yield ac


@pytest.fixture
def headers():
    return {
        "Cookie": f"{SESSION_COOKIE_NAME}={create_session_token(user_id=1)}",
        "x-requested-with": "XMLHttpRequest",
    }


class TestSourcesPage:
    @pytest.mark.asyncio
    async def test_alias_rows_carry_when_their_address_last_sent_a_log(self, client, headers, db_file: Path):
        with open_db(db_file) as conn:
            for ip, alias in ((NAS_IP, "truenas"), ("10.1.1.1", "quiet")):
                conn.execute(
                    "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, ?, '2026-11-01T00:00:00+00:00')",
                    (ip, alias),
                )
        get_source_activity().note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0)

        resp = await client.get("/api/aliases", headers=headers)

        assert resp.status_code == 200
        by_ip = {a["ip"]: a for a in flat_aliases(resp.json())}
        assert by_ip[NAS_IP]["last_seen"] == us_to_iso(T0)
        assert by_ip["10.1.1.1"]["last_seen"] is None

    @pytest.mark.asyncio
    async def test_a_host_with_two_addresses_shows_each_and_the_newest_of_them(self, client, headers, db_file: Path):
        with open_db(db_file) as conn:
            for ip in (NAS_IP, "2001:db8::5"):
                conn.execute(
                    "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, 'truenas', '2026-11-01T00:00:00+00:00')",
                    (ip,),
                )
        get_source_activity().note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0)
        get_source_activity().note([{"source_ip": "2001:db8::5", "source_kind": KIND_SYSLOG}], now_us=T0 + 60_000_000)

        [host] = (await client.get("/api/aliases", headers=headers)).json()

        assert host["alias"] == "truenas"
        assert {a["ip"]: a["last_seen"] for a in host["addresses"]} == {
            NAS_IP: us_to_iso(T0), "2001:db8::5": us_to_iso(T0 + 60_000_000)
        }
        assert host["last_seen"] == us_to_iso(T0 + 60_000_000)

    @pytest.mark.asyncio
    async def test_the_alias_of_the_local_docker_host_shows_when_a_container_last_logged(self, client, headers, db_file: Path):
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('docker', 'Docker on Unraid', '2026-11-01T00:00:00+00:00')"
            )
        get_source_activity().note([{"source_ip": "docker", "source_kind": KIND_DOCKER}], now_us=T0)

        resp = await client.get("/api/aliases", headers=headers)

        assert resp.status_code == 200
        assert {a["ip"]: a["last_seen"] for a in flat_aliases(resp.json())}["docker"] == us_to_iso(T0)

    @pytest.mark.asyncio
    async def test_an_alias_for_logshed_itself_shows_when_it_last_logged(self, client, headers, db_file: Path):
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES ('127.0.0.1', 'LogShed', '2026-11-01T00:00:00+00:00')"
            )
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        # A log LogShed wrote about itself, as InternalLogHandler queues it
        entry = {
            "timestamp": now, "received_at": now, "source_ip": "127.0.0.1", "source_alias": "LogShed",
            "source_kind": KIND_INTERNAL, "app_name": "backup", "facility": 1, "severity": 6,
            "message": "Database backup written", "raw": "Database backup written",
        }
        q = get_queue()
        q.put_nowait(entry)
        consumer = QueueConsumer(db_file)
        consumer._running = True
        assert await asyncio.wait_for(consumer._flush_batch([q.get_nowait()], q), timeout=5) is True
        await asyncio.to_thread(consumer._close_conn)

        resp = await client.get("/api/aliases", headers=headers)

        by_ip = {a["ip"]: a for a in flat_aliases(resp.json())}
        assert by_ip["127.0.0.1"]["last_seen"] is not None

    @pytest.mark.asyncio
    async def test_docker_host_rows_carry_their_containers_newest_log(self, client, headers, db_file: Path):
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT INTO docker_endpoints (name, url, source_alias, enabled, tls_enabled, created_at, updated_at)"
                " VALUES ('nas', 'tcp://nas.lan:2375', 'nas-docker', 0, 0, '2026-11-01', '2026-11-01')"
            )
        # A syslog log from the same name is not the Docker host's
        get_source_activity().note([{"source_ip": "nas.lan", "source_kind": KIND_SYSLOG}], now_us=T0 + 9)
        get_source_activity().note([{"source_ip": "nas.lan", "source_kind": KIND_DOCKER}], now_us=T0)

        resp = await client.get("/api/docker/hosts", headers=headers)

        assert resp.status_code == 200
        [nas] = [h for h in resp.json() if h["name"] == "nas"]
        assert nas["last_seen"] == us_to_iso(T0)


class TestAliasRowsAndDocker:
    @pytest.mark.asyncio
    async def test_an_alias_row_ignores_container_logs_from_its_address(self, client, headers, db_file: Path):
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, 'nas', '2026-11-01T00:00:00+00:00')",
                (NAS_IP,),
            )
        get_source_activity().note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0)
        # A Docker host at the same address keeps sending; the syslog sender has gone quiet
        get_source_activity().note([{"source_ip": NAS_IP, "source_kind": KIND_DOCKER}], now_us=T0 + 500)

        resp = await client.get("/api/aliases", headers=headers)

        [nas] = resp.json()
        assert nas["last_seen"] == us_to_iso(T0)


def _certify(db: Path, name: str, alias: str) -> None:
    """Give the host called alias (made when there is none) the client certificate name."""
    with open_db(db) as conn:
        conn.execute(
            "INSERT INTO syslog_hosts (alias, created_at) SELECT ?, '2026-11-01T00:00:00+00:00' WHERE NOT EXISTS "
            "(SELECT 1 FROM syslog_hosts WHERE lower(alias) = lower(?))",
            (alias, alias),
        )
        conn.execute(
            "INSERT INTO syslog_host_certificates (name, host_id, created_at)"
            " VALUES (?, (SELECT id FROM syslog_hosts WHERE lower(alias) = lower(?)), '2026-11-01T00:00:00+00:00')",
            (name, alias),
        )


class TestCertificateNames:
    """A sender named by its verified client certificate is seen under its certificate name too (BL-331)."""

    def test_a_log_over_a_certificate_marks_its_address_and_its_name_in_any_letter_case(self, db_file: Path):
        activity = SourceActivity(db_file)
        activity.note([{"source_ip": VPS_IP, "source_kind": KIND_SYSLOG, CERTIFICATE_NAME_KEY: "VPS.Example"}], now_us=T0)
        assert activity.by_address() == {VPS_IP: T0, certificate_key("vps.example"): T0}
        # Kept across a restart with no new table
        assert activity.flush() == 2
        restarted = SourceActivity(db_file)
        restarted.load()
        assert restarted.last_seen(certificate_key("vps.EXAMPLE"), KIND_SYSLOG) == T0

    def test_a_configured_certificate_name_is_never_forgotten(self, db_file: Path, monkeypatch):
        monkeypatch.setattr(source_activity, "MAX_SOURCES", 10)
        monkeypatch.setattr(source_activity, "KEEP_AFTER_EVICTION", 6)
        _certify(db_file, "vps.example", "vps")
        activity = SourceActivity(db_file)
        activity.load()
        activity.note([{"source_ip": VPS_IP, "source_kind": KIND_SYSLOG, CERTIFICATE_NAME_KEY: "vps.example"}], now_us=T0 - 100)
        for i in range(11):
            activity.note([{"source_ip": f"10.0.0.{i}", "source_kind": KIND_SYSLOG}], now_us=T0 + i)
        kept = activity.by_address()
        assert kept[certificate_key("vps.example")] == T0 - 100
        assert VPS_IP not in kept

    def test_ingest_puts_the_certificate_name_on_the_entry_whatever_names_the_host(self, db_file: Path):
        _certify(db_file, "vps.example", "vps")
        cache = AliasCache(db_file, preload=True)
        for cert in ("vps.example", "other.example"):
            parsed = {"hostname": "reported"}
            name_syslog_host(parsed, VPS_IP, cache, cert)
            assert parsed[CERTIFICATE_NAME_KEY] == cert
        parsed = {"hostname": "reported"}
        name_syslog_host(parsed, VPS_IP, cache, None)
        assert CERTIFICATE_NAME_KEY not in parsed

    def test_a_host_named_by_its_certificate_does_not_keep_its_address_alias_fresh(self, db_file: Path):
        # alpha owns the address; bravo sends through the same address (a NAT) with its own certificate
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, 'alpha', '2026-11-01T00:00:00+00:00')",
                (VPS_IP,),
            )
        _certify(db_file, "bravo.example", "bravo")
        cache = AliasCache(db_file, preload=True)
        activity = SourceActivity(db_file)
        for cert in ("bravo.example", "self-named.example"):
            parsed = {"hostname": "reported", "source_ip": VPS_IP, "source_kind": KIND_SYSLOG}
            name_syslog_host(parsed, VPS_IP, cache, cert)
            activity.note([parsed], now_us=T0 if cert == "bravo.example" else T0 + 5)
            if cert == "bravo.example":
                assert parsed["source_alias"] == "bravo"
                assert activity.by_address() == {certificate_key("bravo.example"): T0}
        # A certificate no alias names leaves the address alias naming the log, so its address is seen
        assert activity.by_address()[VPS_IP] == T0 + 5

    @pytest.mark.asyncio
    async def test_a_stored_batch_marks_its_certificate_name(self, db_file: Path):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        entry = {
            "timestamp": now, "received_at": now, "source_ip": VPS_IP, "source_alias": "vps",
            "source_kind": KIND_SYSLOG, "app_name": "sshd", "facility": 1, "severity": 6,
            "message": "accepted", "raw": "accepted", CERTIFICATE_NAME_KEY: "vps.example",
        }
        q = get_queue()
        q.put_nowait(entry)
        batch = [q.get_nowait()]
        consumer = QueueConsumer(db_file)
        consumer._running = True
        assert await asyncio.wait_for(consumer._flush_batch(batch, q), timeout=5) is True
        await asyncio.to_thread(consumer._close_conn)
        assert get_source_activity().last_seen(certificate_key("vps.example"), KIND_SYSLOG) is not None

    @pytest.mark.asyncio
    async def test_each_certificate_name_has_a_last_seen_and_the_host_the_newest(self, client, headers, db_file: Path):
        with open_db(db_file) as conn:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, 'truenas', '2026-11-01T00:00:00+00:00')",
                (NAS_IP,),
            )
        _certify(db_file, "nas.example", "truenas")
        _certify(db_file, "vps.example", "vps")
        _certify(db_file, "vps2.example", "vps")
        activity = get_source_activity()
        activity.note([{"source_ip": NAS_IP, "source_kind": KIND_SYSLOG}], now_us=T0)
        activity.note([{"source_ip": VPS_IP, "source_kind": KIND_SYSLOG, CERTIFICATE_NAME_KEY: "nas.example"}], now_us=T0 + 5)
        activity.note([{"source_ip": VPS_IP, "source_kind": KIND_SYSLOG, CERTIFICATE_NAME_KEY: "vps.example"}], now_us=T0 + 9)

        hosts = {h["alias"]: h for h in (await client.get("/api/aliases", headers=headers)).json()}

        assert hosts["vps"]["certificates"] == [
            {"name": "vps.example", "last_seen": us_to_iso(T0 + 9)}, {"name": "vps2.example", "last_seen": None},
        ]
        assert hosts["vps"]["last_seen"] == us_to_iso(T0 + 9)
        assert hosts["truenas"]["addresses"][0]["last_seen"] == us_to_iso(T0)
        assert hosts["truenas"]["certificates"] == [{"name": "nas.example", "last_seen": us_to_iso(T0 + 5)}]
        assert hosts["truenas"]["last_seen"] == us_to_iso(T0 + 5)
