"""
The Storage page's Insights: figures per day from the catalogue (sealed day files) and the open
files, in the server's time zone, with the top five hosts and apps, errors and warnings per host,
the busy hours of the week and the drops per drop rule.
"""
import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import day_files
from app.core.migrations import run_migrations
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.main import create_app
from app.services import day_store, log_store, storage_insights
from app.services.fts_indexer import index_pending_logs
from app.services.log_query import NO_APP_NAME
from tests.db_helpers import open_db

_UTC = datetime.timezone.utc
D1, D2 = "2026-03-27", "2026-03-28"  # a Friday and a Saturday


def _now(day: str, hour: int) -> float:
    return day_files.day_start_us(day) / 1_000_000 + hour * 3600


def _row(day: str, hour: int, host: str = "nas", app: str = "kernel", severity: int = 6, ip: str = "10.0.0.1") -> dict:
    at = datetime.datetime.fromisoformat(day).replace(hour=hour, tzinfo=_UTC).isoformat()
    return {
        "timestamp": at, "received_at": at, "source_ip": ip, "source_alias": host,
        "app_name": app, "facility": 1, "severity": severity, "message": "m", "raw": "m",
    }


def _write(path: Path, rows: list[dict]) -> None:
    with open_db(path) as conn:
        day_store.write_rows(conn, [dict(r) for r in rows])


def _seal_d1(path: Path) -> None:
    index_pending_logs(path)
    with open_db(path) as conn:
        assert day_store.seal_finished_days(conn, now_us=day_files.day_start_us(D2) + 300_000_000) == [D1]


@pytest.fixture
def db(tmp_path: Path) -> Path:
    day_store.forget_id_blocks()
    day_store.forget_connections()
    storage_insights.forget()
    path = tmp_path / "logs.db"
    run_migrations(path)
    yield path
    storage_insights.forget()
    day_store.forget_connections()


def _work_out(db: Path, tz: datetime.tzinfo = _UTC, at: float = _now(D2, 12), max_age: float = 0.0):
    return storage_insights.work_out(db, tz=tz, now=at, max_age=max_age)


class TestDays:
    def test_sealed_and_open_days_are_counted_by_severity(self, db):
        _write(db, [_row(D1, 3, severity=3), _row(D1, 10), _row(D1, 10, severity=4), _row(D2, 1, severity=6)])
        _seal_d1(db)

        found = _work_out(db)

        assert [d for d, _ in found.days] == [D1, D2]
        assert found.days[0][1] == [0, 0, 0, 1, 1, 0, 1, 0]
        assert found.days[1][1] == [0, 0, 0, 0, 0, 0, 1, 0]
        assert [(f.day, f.state, f.logs) for f in found.day_files] == [(D1, "sealed", 3), (D2, "open", 1)]
        assert all(f.size_bytes > 0 for f in found.day_files)

    def test_days_with_no_logs_up_to_today_are_shown_empty(self, db):
        _write(db, [_row(D1, 3)])
        found = _work_out(db, at=_now("2026-03-30", 12))
        assert [d for d, _ in found.days] == [D1, D2, "2026-03-29", "2026-03-30"]
        assert found.days[-1][1] == [0] * 8

    def test_a_log_dated_long_before_its_day_file_is_counted_apart(self, db):
        # A device that sends 1970 before its clock is set: received on D2, so stored in D2's file
        old = dict(_row(D2, 1, host="cam"), timestamp="1970-01-01T00:00:05+00:00")
        early = dict(_row(D2, 2), timestamp=f"{D1}T23:00:00+00:00")  # a day early: still shown
        _write(db, [old, early, _row(D2, 3)])

        found = _work_out(db)

        assert [d for d, _ in found.days] == [D1, D2]
        assert found.earlier_logs == 1
        assert sum(sum(c) for _, c in found.days) == 2
        assert "cam" not in found.hosts.names
        assert [day for day, _, _ in found.hosts.days] == [D1, D2]

    def test_hours_go_to_the_local_day_and_hour(self, db):
        # 01:00 UTC on Saturday is 21:00 on Friday in New York (UTC-4 in March)
        _write(db, [_row(D2, 1)])
        found = _work_out(db, tz=ZoneInfo("America/New_York"))
        assert [d for d, _ in found.days] == [D1, D2]
        assert sum(found.days[0][1]) == 1
        assert found.busy_hours[4][21] == 1  # Friday (Monday is row 0), 21:00

    def test_a_half_hour_zone_counts_the_hour_its_utc_hour_starts_in(self, db):
        # 23:00 UTC on Friday is 04:30 on Saturday in Kolkata: counted at 04:00
        _write(db, [_row(D1, 23)])
        found = _work_out(db, tz=ZoneInfo("Asia/Kolkata"))
        assert [d for d, _ in found.days][0] == D2
        assert found.busy_hours[5][4] == 1

    def test_an_empty_database_has_no_days(self, db):
        found = _work_out(db)
        assert found.days == [] and found.day_files == []
        assert found.hosts.names == [] and found.hosts.days == []
        assert found.busy_hours == [[0] * 24 for _ in range(7)]
        assert found.drops.rules == [] and found.drops.days == []


class TestSources:
    def test_the_top_five_hosts_and_apps_and_the_rest_per_day(self, db):
        rows = [_row(D1, 5, host=f"h{i}", app=f"a{i}") for i in range(7) for _ in range(i + 1)]
        rows += [_row(D2, 5, host="h0", app="a6")]
        _write(db, rows)
        _seal_d1(db)

        found = _work_out(db)

        assert found.hosts.names == ["h6", "h5", "h4", "h3", "h2"]
        assert found.hosts.days[0] == (D1, [7, 6, 5, 4, 3], 3)  # h1 and h0
        assert found.hosts.days[1] == (D2, [0, 0, 0, 0, 0], 1)
        assert found.apps.names[0] == "a6"
        assert found.apps.days[1] == (D2, [1, 0, 0, 0, 0], 0)

    def test_logs_without_a_host_name_are_shown_by_address(self, db):
        _write(db, [_row(D1, 10, host="", ip="10.0.0.7"), _row(D1, 11, host="", ip="10.0.0.8"), _row(D2, 1, host="", ip="10.0.0.7")])
        _seal_d1(db)
        found = _work_out(db)
        assert found.hosts.names == ["10.0.0.7", "10.0.0.8"]
        assert found.hosts.days == [(D1, [1, 1], 0), (D2, [1, 0], 0)]

    def test_logs_without_an_app_name_are_shown_apart_from_an_app_called_unknown(self, db):
        _write(db, [_row(D1, 10, app=""), _row(D1, 11, app=""), _row(D1, 12, app="unknown")])
        _seal_d1(db)
        found = _work_out(db)
        # The name the Console's app filter reads for them
        assert found.apps.names == [NO_APP_NAME, "unknown"]
        assert found.apps.days[0] == (D1, [2, 1], 0)

    def test_errors_and_warnings_per_host_per_day(self, db):
        _write(db, [
            _row(D1, 1, host="nas", severity=0), _row(D1, 1, host="nas", severity=3), _row(D1, 2, host="nas", severity=4),
            _row(D1, 2, host="pve", severity=4), _row(D1, 3, host="quiet", severity=5),
            _row(D2, 2, host="pve", severity=2),
        ])
        found = _work_out(db)
        assert found.host_problems.names == ["nas", "pve"]
        assert found.host_problems.days == [(D1, [2, 0], [1, 1]), (D2, [0, 1], [0, 0])]


class TestKept:
    def test_a_sealed_day_is_read_once_until_logs_change(self, db):
        _write(db, [_row(D1, 10)])
        _seal_d1(db)
        assert _work_out(db).days[0][1][6] == 1
        with open_db(db) as conn:
            conn.execute("UPDATE log_file_counts SET count = 10 WHERE day = ?", (D1,))
            conn.commit()

        assert _work_out(db).days[0][1][6] == 1
        log_store._bump_generation()
        assert _work_out(db).days[0][1][6] == 10

    def test_a_sealed_day_is_folded_again_in_another_zone(self, db):
        _write(db, [_row(D1, 23)])
        _seal_d1(db)
        assert [d for d, c in _work_out(db).days if sum(c)] == [D1]
        # 23:00 UTC on D1 is D2 two hours east; the day kept from the UTC working-out must not be reused
        east = datetime.timezone(datetime.timedelta(hours=2))
        assert [d for d, c in _work_out(db, tz=east).days if sum(c)] == [D2]

    def test_a_working_out_is_reused_until_it_is_too_old(self, db):
        _write(db, [_row(D2, 1)])
        first = _work_out(db, max_age=300)
        _write(db, [_row(D2, 2)])

        assert _work_out(db, at=_now(D2, 12) + 299, max_age=300) is first
        assert sum(_work_out(db, at=_now(D2, 12) + 301, max_age=300).days[-1][1]) == 2


class TestDrops:
    def test_the_five_rules_that_dropped_most_and_the_rest_per_utc_day(self, db):
        with open_db(db) as conn:
            ids = [
                conn.execute(
                    "INSERT INTO drop_rules (name, message_pattern, is_regex, is_enabled, created_at) "
                    "VALUES (?, 'x', 0, 1, datetime('now'))",
                    (f"rule {i}",),
                ).lastrowid
                for i in range(6)
            ]
            conn.executemany(
                "INSERT INTO drop_rule_daily_counts (day, rule_id, count) VALUES (?, ?, ?)",
                [(D1, rule, 10 * (i + 1)) for i, rule in enumerate(ids)] + [("2026-03-26", ids[0], 1)],
            )
            conn.commit()

        found = _work_out(db)

        assert [r.name for r in found.drops.rules] == ["rule 5", "rule 4", "rule 3", "rule 2", "rule 1"]
        assert found.drops.days == [
            ("2026-03-26", [0, 0, 0, 0, 0], 1),
            (D1, [60, 50, 40, 30, 20], 10),
            (D2, [0, 0, 0, 0, 0], 0),
        ]


@pytest_asyncio.fixture
async def client(db: Path, tmp_path: Path, monkeypatch):
    reset_crypto_cache()
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    get_or_create_master_key(tmp_path / ".secret_key")
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://testserver") as ac:
        yield ac


class TestRoute:
    @pytest.mark.asyncio
    async def test_the_route_needs_a_session(self, client):
        assert (await client.get("/api/system/storage/insights")).status_code == 401

    @pytest.mark.asyncio
    async def test_the_route_returns_the_figures(self, client, db, monkeypatch):
        monkeypatch.setenv("TZ", "UTC")
        today = datetime.datetime.now(_UTC).date().isoformat()
        _write(db, [_row(today, 0, host="nas", severity=3)])
        headers = {"Cookie": f"{SESSION_COOKIE_NAME}={create_session_token(user_id=1)}"}

        resp = await client.get("/api/system/storage/insights", headers=headers)

        assert resp.status_code == 200
        body = resp.json()
        assert body["timezone"] == "UTC"
        assert body["days"] == [{"day": today, "by_severity": [0, 0, 0, 1, 0, 0, 0, 0]}]
        assert body["hosts"] == {"names": ["nas"], "days": [{"day": today, "counts": [1], "other": 0}]}
        assert body["host_problems"]["days"] == [{"day": today, "errors": [1], "warnings": [0]}]
        assert [f["day"] for f in body["day_files"]] == [today]
        assert len(body["busy_hours"]) == 7
        assert body["drops"] == {"rules": [], "days": []}
