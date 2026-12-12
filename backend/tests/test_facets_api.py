"""GET /api/logs/facets: the host and app lists behind the Console's pickers, and their caps."""

import datetime
from pathlib import Path
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.security import SESSION_COOKIE_NAME, create_session_token
from app.core.migrations import run_migrations
from app.main import create_app
from tests.test_logs_api import _seed_logs
from tests.db_helpers import open_db, insert_logs_sql_many


@pytest.fixture(autouse=True)
def setup_env(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    run_migrations(db_file)


@pytest_asyncio.fixture
async def client():
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"X-Requested-With": "XMLHttpRequest"},
    ) as ac:
        yield ac


@pytest.fixture
def auth_cookie() -> dict[str, str]:
    token = create_session_token(user_id=1)
    return {SESSION_COOKIE_NAME: token}


class TestFacetsEndpoint:
    @pytest.mark.asyncio
    async def test_facets_endpoint_with_single_log_unaliased_host(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """End-to-end API test: a host that logged only once retains its entry in the host dropdown."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        db_file = tmp_path / "logs.db"

        now_utc = datetime.datetime.now(datetime.timezone.utc)
        # Logged 28 days ago (under 30-day retention, well past former 7-day cutoff)
        old_ts = (now_utc - datetime.timedelta(days=28)).isoformat()

        test_entries = [
            {
                "timestamp": old_ts,
                "received_at": old_ts,
                "source_ip": "10.50.0.1",
                "source_alias": "unaliased-monthly-worker",
                "app_name": "monthly-prune",
                "facility": 1,
                "severity": 6,
                "message": "prune complete",
                "raw": "prune complete",
            }
        ]
        run_migrations(db_file)
        _seed_logs(db_file, test_entries)

        response = await client.get("/api/logs/facets")
        assert response.status_code == 200
        data = response.json()

        assert "unaliased-monthly-worker" in data["sources"]
        assert "monthly-prune" in data["apps"]
        assert "monthly-prune" in data["host_to_apps"]["unaliased-monthly-worker"]
        assert "unaliased-monthly-worker" in data["app_to_hosts"]["monthly-prune"]


class TestFacetsCaps:
    """Unauthenticated syslog can create any number of app or host names; facets stay bounded."""

    def _insert(self, db_file: Path, rows: list[tuple]) -> None:
        with open_db(db_file) as conn:
            insert_logs_sql_many(conn, """INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, facility, severity, message, raw)
                   VALUES ('2026-10-15T12:00:00+00:00', '2026-10-15T12:00:00+00:00', ?, ?, ?, 1, 6, 'm', 'r')""",
                rows,
            )
            conn.commit()

    @pytest.mark.asyncio
    async def test_600_apps_are_capped_at_500(self, client: AsyncClient, auth_cookie: dict, tmp_path: Path):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        self._insert(tmp_path / "logs.db", [("10.0.0.1", "host-a", f"app-{i:04d}") for i in range(600)])

        res = await client.get("/api/logs/facets")
        assert res.status_code == 200
        data = res.json()
        assert data["truncated"] is True
        assert len(data["apps"]) == 500
        assert data["apps"] == sorted(data["apps"])
        assert len(data["app_to_hosts"]) <= 500
        assert all(len(apps) <= 500 for apps in data["host_to_apps"].values())

    @pytest.mark.asyncio
    async def test_600_hosts_are_capped_at_500(self, client: AsyncClient, auth_cookie: dict, tmp_path: Path):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        rows = [(f"10.0.{i // 250}.{i % 250}", f"host-{i:04d}", "web") for i in range(300)]
        rows += [(f"10.1.{i // 250}.{i % 250}", "", "web") for i in range(300)]
        self._insert(tmp_path / "logs.db", rows)

        res = await client.get("/api/logs/facets")
        assert res.status_code == 200
        data = res.json()
        assert data["truncated"] is True
        assert len(data["sources"]) == 500
        assert len(data["host_to_apps"]) <= 500
        assert all(len(hosts) <= 500 for hosts in data["app_to_hosts"].values())

    @pytest.mark.asyncio
    async def test_small_databases_are_not_truncated(self, client: AsyncClient, auth_cookie: dict, tmp_path: Path):
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        self._insert(tmp_path / "logs.db", [("10.0.0.1", "host-a", "web"), ("10.0.0.2", "", "db")])

        res = await client.get("/api/logs/facets")
        data = res.json()
        assert data["truncated"] is False
        assert "10.0.0.2" in data["sources"]
        assert data["host_to_apps"]["10.0.0.2"] == ["db"]

    @pytest.mark.asyncio
    async def test_response_reports_the_list_limit(self, client: AsyncClient, auth_cookie: dict, tmp_path: Path):
        """The UI's "Showing the first N" note reads the cap from the response."""
        from app.services.log_facets import FACET_LIMIT

        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        self._insert(tmp_path / "logs.db", [("10.0.0.1", "host-a", "web")])

        data = (await client.get("/api/logs/facets")).json()
        assert data["limit"] == FACET_LIMIT == 500

    @pytest.mark.asyncio
    async def test_facets_sorted_case_insensitively_with_deterministic_tie_breaker(
        self, client: AsyncClient, auth_cookie: dict, tmp_path: Path
    ):
        """Mixed-case host and app names sort alphabetically regardless of case."""
        client.cookies.set(SESSION_COOKIE_NAME, auth_cookie[SESSION_COOKIE_NAME])
        self._insert(
            tmp_path / "logs.db",
            [
                ("10.0.0.1", "Plex", "Zabbix"),
                ("10.0.0.2", "adguard", "HomeAssistant"),
                ("10.0.0.3", "Zabbix", "nginx"),
                ("10.0.0.4", "HomeAssistant", "Plex"),
                ("10.0.0.5", "nginx", "adguard"),
                ("10.0.0.6", "plex", "plex"),
            ],
        )

        data = (await client.get("/api/logs/facets")).json()
        assert data["sources"] == ["adguard", "docker", "HomeAssistant", "nginx", "Plex", "plex", "Zabbix"]
        assert data["apps"] == ["adguard", "HomeAssistant", "nginx", "Plex", "plex", "Zabbix"]
        assert list(data["host_to_apps"].keys()) == [
            "adguard", "docker", "HomeAssistant", "nginx", "Plex", "plex", "Zabbix",
        ]
        assert list(data["app_to_hosts"].keys()) == ["adguard", "HomeAssistant", "nginx", "Plex", "plex", "Zabbix"]
