"""
A sender over mutual TLS (a client CA is set) is named by its verified client certificate: a host
alias can name certificate names beside addresses, and an alias by certificate name wins over one
by address. With no alias, the certificate name takes the reported HOSTNAME's place, under the same
rule that it cannot take a name a configured host uses. Plain TCP, UDP and TLS without a client
certificate are named as before.
"""

import datetime
import sqlite3
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.collectors.syslog import AliasCache, name_syslog_host
from app.collectors.syslog_tls import certificate_name
from app.core import pipeline as pipeline_mod
from app.core.day_files import CERTIFICATE_NAME_KEY, KIND_SYSLOG
from app.core.migrations import run_migrations
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.main import create_app
from tests.db_helpers import insert_logs_sql_many, open_db

NAS_IP = "192.168.10.20"
VPS_IP = "203.0.113.7"
VPS_NEW_IP = "198.51.100.9"


@pytest.fixture(autouse=True)
def env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    reset_crypto_cache()
    db_file = tmp_path / "certs.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    run_migrations(db_file)
    get_or_create_master_key(tmp_path / ".secret_key")
    with open_db(db_file) as conn:
        conn.execute(
            "INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, 'truenas', ?)",
            (NAS_IP, datetime.datetime.now(datetime.timezone.utc).isoformat()),
        )
    yield db_file
    pipeline_mod._log_queue = None


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://testserver") as ac:
        yield ac


@pytest.fixture
def headers():
    return {
        "Cookie": f"{SESSION_COOKIE_NAME}={create_session_token(user_id=1)}",
        "x-requested-with": "XMLHttpRequest",
    }


def _certify(db: Path, name: str, alias: str) -> None:
    """Give the host called alias (made when there is none) the certificate name."""
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    with open_db(db) as conn:
        conn.execute(
            "INSERT INTO syslog_hosts (alias, created_at) SELECT ?, ? WHERE NOT EXISTS "
            "(SELECT 1 FROM syslog_hosts WHERE lower(alias) = lower(?))",
            (alias, now, alias),
        )
        conn.execute(
            "INSERT INTO syslog_host_certificates (name, host_id, created_at)"
            " VALUES (?, (SELECT id FROM syslog_hosts WHERE lower(alias) = lower(?)), ?)",
            (name, alias, now),
        )


def _named(db: Path, ip: str, cert: str | None, hostname: str = "reported-name") -> dict:
    parsed = {"hostname": hostname}
    name_syslog_host(parsed, ip, AliasCache(db, preload=True), cert)
    return parsed


class TestCertificateName:
    def test_the_first_subject_alt_name_dns_name_comes_before_the_common_name(self):
        cert = {
            "subject": ((("countryName", "NL"),), (("commonName", "vps-cn"),)),
            "subjectAltName": (("IP Address", "203.0.113.7"), ("DNS", "vps.example"), ("DNS", "other.example")),
        }
        assert certificate_name(cert) == "vps.example"

    def test_the_common_name_when_there_is_no_dns_name(self):
        cert = {"subject": ((("commonName", " router "),),), "subjectAltName": (("IP Address", "10.0.0.1"),)}
        assert certificate_name(cert) == "router"

    def test_no_name_without_a_certificate_or_a_usable_name(self):
        # A listener with no client CA asks for no certificate: getpeercert() gives an empty dict
        assert certificate_name({}) is None
        assert certificate_name(None) is None
        assert certificate_name({"subject": ((("organizationName", "Acme"),),)}) is None
        assert certificate_name({"subject": ((("commonName", "bad\nname"),),)}) is None
        assert certificate_name({"subject": ((("commonName", "x" * 254),),)}) is None


class TestNaming:
    def test_one_certificate_from_two_addresses_is_one_host(self, env):
        assert _named(env, VPS_IP, "vps.example")["source_alias"] == "vps.example"
        assert _named(env, VPS_NEW_IP, "vps.example")["source_alias"] == "vps.example"

    def test_the_certificate_name_replaces_the_reported_hostname_as_self_reported(self, env):
        assert _named(env, VPS_IP, "vps.example") == {
            "hostname": "reported-name", "reported_host": "vps.example", "source_alias": "vps.example",
            CERTIFICATE_NAME_KEY: "vps.example",
        }

    def test_a_certificate_name_a_configured_host_uses_is_not_taken(self, env):
        # Named as without a certificate: by its reported HOSTNAME, else its address
        assert _named(env, VPS_IP, "TrueNAS")["source_alias"] == "reported-name"
        assert _named(env, VPS_IP, "TrueNAS", hostname="truenas")["source_alias"] == VPS_IP
        assert _named(env, VPS_IP, "logshed", hostname="-")["source_alias"] == VPS_IP
        assert _named(env, VPS_IP, "10.1.2.3", hostname="-")["source_alias"] == VPS_IP

    def test_an_alias_by_certificate_name_wins_over_one_by_address(self, env):
        _certify(env, "VPS.example", "vps")
        named = _named(env, NAS_IP, "vps.example")
        assert named["source_alias"] == "vps"
        assert named["reported_host"] == "reported-name" and named["_reported_hidden"] is True
        assert _named(env, VPS_NEW_IP, "vps.example")["source_alias"] == "vps"

    def test_an_alias_by_address_still_names_a_sender_whose_certificate_has_none(self, env):
        named = _named(env, NAS_IP, "nas.example")
        assert named["source_alias"] == "truenas"
        assert named["reported_host"] == "reported-name" and named["_reported_hidden"] is True

    def test_without_a_certificate_naming_is_unchanged(self, env):
        _certify(env, "reported-name", "vps")
        assert _named(env, VPS_IP, None)["source_alias"] == "reported-name"
        assert _named(env, NAS_IP, None)["source_alias"] == "truenas"


class TestAliasesApi:
    @pytest.mark.asyncio
    async def test_a_host_named_by_certificate_only_is_listed_and_named(self, client, headers, env):
        res = await client.post(
            "/api/aliases", json={"alias": "vps", "certificate_names": [" vps.example ", "VPS.EXAMPLE"]}, headers=headers
        )
        assert res.status_code == 200, res.text
        assert (res.json()["addresses"], res.json()["certificate_names"]) == ([], ["vps.example"])
        hosts = {h["alias"]: h for h in (await client.get("/api/aliases", headers=headers)).json()}
        assert hosts["vps"]["certificate_names"] == ["vps.example"]
        assert hosts["truenas"]["certificate_names"] == []
        assert _named(env, VPS_IP, "Vps.Example")["source_alias"] == "vps"

    @pytest.mark.asyncio
    async def test_self_reported_sources_drop_a_certificate_name_once_an_alias_names_it(self, client, headers, env):
        # A certificate name with no alias is self-reported from the address it came from; aliasing
        # it by address there would be the wrong kind for a sender whose address changes
        with open_db(env) as conn:
            conn.execute("INSERT INTO reported_hosts VALUES ('vps.example', ?, 1000)", (VPS_IP,))

        async def listed() -> list:
            res = await client.get("/api/aliases/self-reported", headers=headers)
            assert res.status_code == 200
            return [(h["ip"], h["names"]) for h in res.json()["hosts"]]

        assert await listed() == [(VPS_IP, ["vps.example"])]
        res = await client.post("/api/aliases", json={"alias": "vps", "certificate_names": ["VPS.example"]}, headers=headers)
        assert res.status_code == 200, res.text
        assert await listed() == []

    @pytest.mark.asyncio
    async def test_an_alias_needs_an_address_or_a_certificate_name(self, client, headers):
        res = await client.post("/api/aliases", json={"alias": "nothing"}, headers=headers)
        assert res.status_code == 422
        res = await client.post("/api/aliases", json={"alias": "x", "certificate_names": ["a\tb"]}, headers=headers)
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_a_certificate_name_another_host_names_is_refused(self, client, headers):
        await client.post("/api/aliases", json={"alias": "vps", "certificate_names": ["vps.example"]}, headers=headers)
        res = await client.post(
            "/api/aliases", json={"alias": "other", "ips": [VPS_IP], "certificate_names": ["VPS.example"]}, headers=headers
        )
        assert res.status_code == 409
        assert "'vps.example' already belongs to the host alias 'vps'" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_saving_by_id_keeps_exactly_the_names_sent(self, client, headers, env):
        host = (await client.post(
            "/api/aliases", json={"alias": "vps", "certificate_names": ["a.example", "b.example"]}, headers=headers
        )).json()
        res = await client.post(
            "/api/aliases",
            json={"id": host["id"], "alias": "vps", "ips": [VPS_IP], "certificate_names": ["B.example", "c.example"]},
            headers=headers,
        )
        assert res.status_code == 200, res.text
        assert res.json()["certificate_names"] == ["B.example", "c.example"]
        assert [a["ip"] for a in res.json()["addresses"]] == [VPS_IP]
        # Without an id, a host of that name gets names added
        res = await client.post("/api/aliases", json={"alias": "VPS", "certificate_names": ["d.example"]}, headers=headers)
        assert res.json()["certificate_names"] == ["B.example", "c.example", "d.example"]

    @pytest.mark.asyncio
    async def test_a_certificate_name_keeps_its_host_when_the_last_address_goes(self, client, headers, env):
        host = (await client.post(
            "/api/aliases", json={"alias": "vps", "ips": [VPS_IP], "certificate_names": ["vps.example"]}, headers=headers
        )).json()
        res = await client.post(
            "/api/aliases", json={"id": host["id"], "alias": "vps", "certificate_names": ["vps.example"]}, headers=headers
        )
        assert res.status_code == 200, res.text
        assert res.json()["addresses"] == []

    @pytest.mark.asyncio
    async def test_deleting_the_host_frees_its_certificate_names(self, client, headers, env):
        host = (await client.post(
            "/api/aliases", json={"alias": "vps", "certificate_names": ["vps.example"]}, headers=headers
        )).json()
        assert (await client.delete(f"/api/aliases/{host['id']}", headers=headers)).status_code == 200
        with open_db(env) as conn:
            assert conn.execute("SELECT COUNT(*) FROM syslog_host_certificates").fetchone()[0] == 0
        assert _named(env, VPS_IP, "vps.example")["source_alias"] == "vps.example"

    @pytest.mark.asyncio
    async def test_a_docker_host_cannot_take_a_certificate_only_hosts_name(self, client, headers, monkeypatch):
        monkeypatch.setattr("app.api.docker_hosts._ensure_url_target_allowed", _allow, raising=False)
        await client.post("/api/aliases", json={"alias": "vps", "certificate_names": ["vps.example"]}, headers=headers)
        res = await client.post(
            "/api/docker/hosts",
            json={"name": "remote", "url": "tcp://10.0.0.7:2375", "source_alias": "VPS", "enabled": False},
            headers=headers,
        )
        assert res.status_code == 409, res.text


NAT_IP = "10.0.0.1"


def _seed_behind_nat(db: Path) -> None:
    """Logs from NAT_IP: some named by the certificate host 'bravo', some by the address, some self-reported."""
    with open_db(db) as conn:
        insert_logs_sql_many(conn, """
            INSERT INTO logs (timestamp, received_at, source_ip, source_alias, source_kind, app_name, facility, severity, message, raw)
            VALUES ('2026-10-12T00:00:00Z', '2026-10-12T00:00:00Z', ?, ?, ?, 'app', 1, 6, 'm', 'm')
            """,
            [(NAT_IP, "bravo", KIND_SYSLOG)] * 3 + [(NAT_IP, NAT_IP, KIND_SYSLOG)] * 2
            + [(NAT_IP, "printer", KIND_SYSLOG)] * 2,
        )
        conn.commit()


def _names_from(db: Path, ip: str) -> dict[str, int]:
    from app.services import log_store
    from app.services.log_query import LogFilter

    with open_db(db) as conn:
        total = log_store.count_rows(conn)
        _, rows = log_store.search(conn, LogFilter(), fetch=max(total, 1), count_limit=max(total, 1))
    names: dict[str, int] = {}
    for r in rows:
        if r["source_ip"] == ip:
            names[r["source_alias"]] = names.get(r["source_alias"], 0) + 1
    return names


class TestPastLogsBehindOneAddress:
    """A host named by its certificate keeps its past logs when another host's address alias changes."""

    @pytest.mark.asyncio
    async def test_adding_the_address_to_another_host_leaves_the_certificate_hosts_logs(self, client, headers, env):
        _certify(env, "bravo.example", "bravo")
        _seed_behind_nat(env)
        res = await client.post("/api/aliases", json={"alias": "alpha", "ips": [NAT_IP]}, headers=headers)
        assert res.status_code == 200, res.text
        # The address alias still wins over a self-reported name, as before
        assert _names_from(env, NAT_IP) == {"bravo": 3, "alpha": 4}

    @pytest.mark.asyncio
    async def test_renaming_and_deleting_the_address_host_leave_the_certificate_hosts_logs(self, client, headers, env):
        _certify(env, "bravo.example", "bravo")
        _seed_behind_nat(env)
        host = (await client.post("/api/aliases", json={"alias": "alpha", "ips": [NAT_IP]}, headers=headers)).json()
        res = await client.post("/api/aliases", json={"id": host["id"], "alias": "alfa", "ips": [NAT_IP]}, headers=headers)
        assert res.status_code == 200, res.text
        assert _names_from(env, NAT_IP) == {"bravo": 3, "alfa": 4}
        assert (await client.delete(f"/api/aliases/{host['id']}", headers=headers)).status_code == 200
        assert _names_from(env, NAT_IP) == {"bravo": 3, NAT_IP: 4}

    @pytest.mark.asyncio
    async def test_an_address_moving_from_a_certificate_host_takes_its_logs(self, env):
        from fastapi import BackgroundTasks

        from app.api.aliases import save_host_alias
        from app.models import HostAliasCreate

        _certify(env, "bravo.example", "bravo")
        with open_db(env) as conn:
            conn.execute(
                "INSERT INTO syslog_host_addresses (ip, host_id, created_at)"
                " VALUES (?, (SELECT id FROM syslog_hosts WHERE alias = 'bravo'), '2026-10-12T00:00:00Z')",
                (NAT_IP,),
            )
        _seed_behind_nat(env)
        bg = BackgroundTasks()
        # As a config import moves an address: the address was bravo's, so its logs go with it
        await save_host_alias(HostAliasCreate(alias="alpha", ips=[NAT_IP]), bg, move_addresses=True, replace_notes=True)
        await bg()
        assert _names_from(env, NAT_IP) == {"alpha": 7}


class TestReportedNamesBehindOneAddress:
    """The address host losing the address shows the reported names again, but not on the certificate host's rows."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["delete", "remove the address"])
    async def test_the_certificate_hosts_logs_keep_its_name(self, client, headers, env, how):
        from tests.db_helpers import store_logs

        _certify(env, "bravo.example", "bravo")
        host = (await client.post("/api/aliases", json={"alias": "alpha", "ips": [NAT_IP]}, headers=headers)).json()
        rows = []
        for cert in ["bravo.example"] * 3 + [None] * 2:
            named = _named(env, NAT_IP, cert, hostname="nas01")
            rows.append({
                "timestamp": "2026-10-12T00:00:00Z", "source_ip": NAT_IP, "source_kind": KIND_SYSLOG, "app_name": "app",
                "facility": 1, "severity": 6, "message": "m", "raw": "m",
                **{k: v for k, v in named.items() if k not in ("hostname", CERTIFICATE_NAME_KEY)},
            })
        store_logs(env, *rows)
        assert _names_from(env, NAT_IP) == {"bravo": 3, "alpha": 2}
        if how == "delete":
            assert (await client.delete(f"/api/aliases/{host['id']}", headers=headers)).status_code == 200
        else:
            res = await client.post(
                "/api/aliases", json={"id": host["id"], "alias": "alpha", "ips": ["10.9.9.9"]}, headers=headers
            )
            assert res.status_code == 200, res.text
        # The address's own rows show the name they reported, as new logs from it would
        assert _names_from(env, NAT_IP) == {"bravo": 3, "nas01": 2}


async def _allow(*_args, **_kwargs):
    return None


class TestSchema:
    def test_the_host_aliases_view_keeps_a_host_named_by_certificate_only(self, env):
        _certify(env, "vps.example", "vps")
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with open_db(env) as conn:
            # Both triggers delete the hosts left with no address
            conn.execute("INSERT INTO host_aliases (ip, alias, created_at) VALUES (?, 'router', ?)", (VPS_IP, now))
            conn.execute("DELETE FROM host_aliases WHERE ip = ?", (NAS_IP,))
            hosts = [r[0] for r in conn.execute("SELECT alias FROM syslog_hosts ORDER BY alias")]
        assert hosts == ["router", "vps"]

    def test_a_certificate_name_names_one_host_in_any_letter_case(self, env):
        _certify(env, "vps.example", "vps")
        with pytest.raises(sqlite3.IntegrityError):
            _certify(env, "VPS.Example", "other")

    def test_a_fresh_database_has_the_table(self, tmp_path):
        db = tmp_path / "fresh.db"
        run_migrations.uncached(db)
        with open_db(db) as conn:
            columns = [r[1] for r in conn.execute("PRAGMA table_info(syslog_host_certificates)")]
        assert columns == ["name", "host_id", "created_at"]
