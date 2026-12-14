"""
Severity rules: a rule changes the severity a line was sent with before it is stored.
They run before the drop rules, the first enabled match in display order decides, and the log
list shows the sent severity ("Sent as") read back from the raw line.
"""

import datetime
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.collectors.syslog import parse_syslog_message
from app.core import pipeline as pipeline_mod
from app.core.day_files import KIND_DOCKER, KIND_INGEST, KIND_SYSLOG
from app.core.migrations import get_connection, run_migrations
from app.core.rate_limiter import login_rate_limiter
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.core.sse import sse_manager
from app.main import create_app
from app.services import severity_rules as severity_rules_mod
from app.services.drop_filter import init_drop_filter
from app.services.severity_rules import SeverityFilter, get_severity_filter, init_severity_filter, sender_severity
from tests.db_helpers import store_logs

# The reported lines (GitHub issue 7): the sender gives each a severity its text does not mean
OPENWRT = '<27>Dec  9 00:13:26 flint2 collectd[10565]: plugin_load: plugin "rrdtool" successfully loaded.'
APCUPSD = "<25>Dec  2 06:42:00 unraid apcupsd[1044516]: UPS Self Test completed: Battery OK"
APCUPSD_FAILED = "<25>Dec  2 06:42:00 unraid apcupsd[1044516]: UPS battery failed"
SUPERVISOR = "2026-12-09 00:05:37,746 supervisor[7]: [CRIT] Server 'unix_http_server' running without any HTTP authentication checking"


@pytest.fixture(autouse=True)
def env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_by_filter_total = 0
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()
    db_file = tmp_path / "logs.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    run_migrations(db_file)
    get_or_create_master_key(tmp_path / ".secret_key")
    monkeypatch.setattr(severity_rules_mod, "_severity_filter", None)
    init_drop_filter(db_file)
    init_severity_filter(db_file)
    yield db_file
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_by_filter_total = 0
    login_rate_limiter.reset()
    sse_manager.reset()


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://test",
        headers={"X-Requested-With": "XMLHttpRequest"},
        cookies={SESSION_COOKIE_NAME: create_session_token(user_id=1)},
    ) as ac:
        yield ac


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _add_rule(db_file: Path, *, name: str = "r", source=None, app=None, message="*", is_regex=False,
              sent=None, new=6, enabled=True, order=0) -> int:
    conn = get_connection(db_file)
    try:
        cur = conn.execute(
            "INSERT INTO severity_rules (name, source_pattern, app_pattern, message_pattern, is_regex, sent_severity, "
            "new_severity, is_enabled, display_order, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, source, app, message, int(is_regex), sent, new, int(enabled), order, _now()),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _syslog_entry(line: str) -> dict:
    return parse_syslog_message(line.encode(), "192.168.1.1")


def _docker_entry(container: str, message: str, severity: int) -> dict:
    return {
        "source_ip": "docker", "source_alias": "docker", "source_kind": KIND_DOCKER, "app_name": container,
        "severity": severity, "message": message, "raw": message, "timestamp": _now(), "facility": 1,
    }


def _filter(db_file: Path) -> SeverityFilter:
    return SeverityFilter(db_file)


class TestFilter:
    def test_the_three_reported_lines_get_the_new_severity(self, env):
        _add_rule(env, app="collectd", sent=3, new=6, order=1)
        _add_rule(env, app="apcupsd", message="completed", new=6, order=2)
        _add_rule(env, app="supervisor", message="running without any HTTP authentication", new=4, order=3)
        f = _filter(env)

        openwrt = _syslog_entry(OPENWRT)
        apc = _syslog_entry(APCUPSD)
        supervisor = _docker_entry("supervisor", SUPERVISOR, 2)
        assert (openwrt["severity"], apc["severity"]) == (3, 1)

        for entry in (openwrt, apc, supervisor):
            assert f.apply(entry) is not None
        assert (openwrt["severity"], openwrt["sent_severity"]) == (6, 3)
        assert (apc["severity"], apc["sent_severity"]) == (6, 1)
        assert (supervisor["severity"], supervisor["sent_severity"]) == (4, 2)

    def test_a_line_that_really_is_an_alert_stays_one(self, env):
        _add_rule(env, app="apcupsd", message="completed", new=6)
        entry = _syslog_entry(APCUPSD_FAILED)
        assert _filter(env).apply(entry) is None
        assert entry["severity"] == 1
        assert "sent_severity" not in entry

    def test_sent_as_matches_only_that_severity(self, env):
        _add_rule(env, app="collectd", sent=3, new=6)
        f = _filter(env)
        notice = _syslog_entry(OPENWRT.replace("<27>", "<29>"))
        assert f.apply(notice) is None
        assert notice["severity"] == 5

    def test_the_first_matching_rule_in_display_order_decides(self, env):
        _add_rule(env, name="second", app="collectd", new=7, order=2)
        first = _add_rule(env, name="first", app="collectd", new=5, order=1)
        entry = _syslog_entry(OPENWRT)
        assert _filter(env).apply(entry) == first
        assert entry["severity"] == 5

    def test_a_rule_giving_the_sent_severity_is_not_counted(self, env):
        rule = _add_rule(env, app="collectd", new=3)
        f = _filter(env)
        entry = _syslog_entry(OPENWRT)
        assert f.apply(entry) is None
        assert entry["severity"] == 3 and "sent_severity" not in entry
        assert f.get_pending_count(rule) == 0

    def test_disabled_rules_and_other_apps_are_left_alone(self, env):
        _add_rule(env, app="collectd", new=6, enabled=False)
        _add_rule(env, app="dnsmasq", new=6)
        entry = _syslog_entry(OPENWRT)
        assert _filter(env).apply(entry) is None
        assert entry["severity"] == 3

    def test_regex_and_host_criteria(self, env):
        _add_rule(env, source="192.168.1.1", message=r"plugin \"\w+\" successfully", is_regex=True, new=7)
        entry = _syslog_entry(OPENWRT)
        assert _filter(env).apply(entry) is not None
        assert entry["severity"] == 7

    def test_counts_are_flushed_to_changed_count(self, env):
        rule = _add_rule(env, app="collectd", new=6)
        f = _filter(env)
        for _ in range(3):
            f.apply(_syslog_entry(OPENWRT))
        assert f.flush_counts() == 3
        conn = get_connection(env)
        try:
            assert conn.execute("SELECT changed_count FROM severity_rules WHERE id = ?", (rule,)).fetchone()[0] == 3
            # Only drop rules keep counts per day; a severity rule's id could name a drop rule there
            assert conn.execute("SELECT COUNT(*) FROM drop_rule_daily_counts").fetchone()[0] == 0
        finally:
            conn.close()

    def test_a_timing_out_pattern_is_named_as_a_severity_rule(self, env):
        rule_id = _add_rule(env, app="collectd", message="x+y", is_regex=True, new=6)
        rule = _filter(env)._rules[0]
        assert rule.id == rule_id
        assert rule.timeout_label == f"severity rule {rule_id}"


class TestPipeline:
    def test_drop_thresholds_see_the_new_severity(self, env):
        # A drop rule for debug and info lines drops the router line only once it reads as info
        conn = get_connection(env)
        conn.execute(
            "INSERT INTO drop_rules (name, app_pattern, message_pattern, severity_threshold, created_at) "
            "VALUES ('quiet', 'collectd', '*', 6, ?)",
            (_now(),),
        )
        conn.commit()
        conn.close()
        init_drop_filter(env)
        assert pipeline_mod.should_discard(_syslog_entry(OPENWRT)) is False

        _add_rule(env, app="collectd", new=6)
        get_severity_filter().reload_rules()
        assert pipeline_mod.should_discard(_syslog_entry(OPENWRT)) is True

    def test_a_kept_entry_carries_its_new_severity(self, env):
        _add_rule(env, app="apcupsd", message="completed", new=6)
        get_severity_filter().reload_rules()
        entry = _syslog_entry(APCUPSD)
        assert pipeline_mod.should_discard(entry) is False
        assert (entry["severity"], entry["sent_severity"]) == (6, 1)


class TestSenderSeverity:
    def test_syslog_reads_the_pri(self):
        assert sender_severity(APCUPSD, "syslog", "192.168.1.1") == 1

    def test_docker_reads_the_level_word(self):
        assert sender_severity(SUPERVISOR, "docker", "docker") == 2

    def test_unknown_for_ingest_and_several_lines(self):
        assert sender_severity(APCUPSD, "ingest", "1.2.3.4") is None
        assert sender_severity("Traceback\n  File x", "docker", "docker") is None
        assert sender_severity(None, "syslog", "1.2.3.4") is None


def _stored(entry: dict, kind: int) -> dict:
    row = {k: entry[k] for k in ("source_ip", "source_alias", "app_name", "facility", "severity", "message", "raw")}
    return {**row, "timestamp": _now(), "source_kind": kind}


class TestApi:
    @pytest.mark.asyncio
    async def test_create_list_update_and_delete(self, client, env):
        res = await client.post("/api/severity-rules", json={
            "app_pattern": "collectd", "sent_severity": 3, "new_severity": 6,
        })
        assert res.status_code == 201, res.text
        rule = res.json()
        assert rule["name"] == "collectd as Info"
        assert rule["changed_count"] == 0

        entry = _syslog_entry(OPENWRT)
        pipeline_mod.should_discard(entry)
        assert entry["severity"] == 6
        listed = (await client.get("/api/severity-rules")).json()
        assert [r["changed_count"] for r in listed] == [1]

        res = await client.put(f"/api/severity-rules/{rule['id']}", json={"name": "Router noise"})
        assert res.json()["name"] == "Router noise"
        assert res.json()["changed_count"] == 1, "a rename keeps the counter"

        res = await client.put(f"/api/severity-rules/{rule['id']}", json={"new_severity": 7})
        assert res.json()["changed_count"] == 0, "a new severity resets it"

        res = await client.put(f"/api/severity-rules/{rule['id']}", json={"sent_severity": None})
        assert res.json()["sent_severity"] is None

        assert (await client.delete(f"/api/severity-rules/{rule['id']}")).status_code == 200
        entry = _syslog_entry(OPENWRT)
        pipeline_mod.should_discard(entry)
        assert entry["severity"] == 3

    @pytest.mark.asyncio
    async def test_a_rule_must_name_something(self, client):
        res = await client.post("/api/severity-rules", json={"new_severity": 6})
        assert res.status_code == 400
        res = await client.post("/api/severity-rules", json={"app_pattern": "x"})
        assert res.status_code == 422
        res = await client.post("/api/severity-rules", json={"app_pattern": "x", "sent_severity": 6, "new_severity": 6})
        assert res.status_code == 400
        assert "would change nothing" in res.json()["detail"]

    @pytest.mark.asyncio
    async def test_an_invalid_regex_is_refused(self, client):
        res = await client.post("/api/severity-rules", json={
            "message_pattern": "[invalid(regex", "is_regex": True, "new_severity": 6,
        })
        assert res.status_code == 400

    @pytest.mark.asyncio
    async def test_reorder_changes_which_rule_decides(self, client, env):
        a = (await client.post("/api/severity-rules", json={"app_pattern": "collectd", "new_severity": 5})).json()
        b = (await client.post("/api/severity-rules", json={"app_pattern": "collectd", "new_severity": 7})).json()
        entry = _syslog_entry(OPENWRT)
        pipeline_mod.should_discard(entry)
        assert entry["severity"] == 5

        res = await client.put("/api/severity-rules/reorder", json={"rule_ids": [b["id"], a["id"]]})
        assert [r["id"] for r in res.json()] == [b["id"], a["id"]]
        entry = _syslog_entry(OPENWRT)
        pipeline_mod.should_discard(entry)
        assert entry["severity"] == 7

    @pytest.mark.asyncio
    async def test_export_and_import(self, client):
        await client.post("/api/severity-rules", json={"name": "UPS", "app_pattern": "apcupsd",
                                                                        "message_pattern": "completed", "new_severity": 6})
        bundle = (await client.get("/api/severity-rules/export")).json()
        assert [r["name"] for r in bundle["severity_rules"]] == ["UPS"]

        res = await client.post("/api/severity-rules/import", json=bundle)
        assert res.json() == {"imported": 0, "skipped": 1, "errors": []}

        bundle["severity_rules"].append({"app_pattern": "collectd", "sent_severity": 3, "new_severity": 6})
        bundle["severity_rules"].append({"app_pattern": "x", "new_severity": 9})
        bundle["severity_rules"].append({"app_pattern": "y"})
        res = (await client.post("/api/severity-rules/import", json=bundle)).json()
        assert (res["imported"], res["skipped"]) == (1, 1)
        assert res["errors"] == ["Item #3: new_severity must be between 0 and 7.", "Item #4: new_severity is required."]

    @pytest.mark.asyncio
    async def test_reset_counters(self, client):
        rule = (await client.post("/api/severity-rules", json={"app_pattern": "collectd", "new_severity": 6})).json()
        pipeline_mod.should_discard(_syslog_entry(OPENWRT))
        assert (await client.post(f"/api/severity-rules/{rule['id']}/reset")).json()["changed_count"] == 0
        pipeline_mod.should_discard(_syslog_entry(OPENWRT))
        assert (await client.post("/api/severity-rules/reset")).status_code == 200
        assert (await client.get("/api/severity-rules")).json()[0]["changed_count"] == 0

    @pytest.mark.asyncio
    async def test_log_list_shows_the_sent_severity(self, client, env):
        rule = (await client.post("/api/severity-rules", json={
            "app_pattern": "apcupsd", "message_pattern": "completed", "new_severity": 6,
        })).json()
        changed = _syslog_entry(APCUPSD)
        pipeline_mod.should_discard(changed)
        failed = _syslog_entry(APCUPSD_FAILED)
        pipeline_mod.should_discard(failed)
        ingest = {**_syslog_entry(APCUPSD), "severity": 6}
        store_logs(env, _stored(changed, KIND_SYSLOG), _stored(failed, KIND_SYSLOG), _stored(ingest, KIND_INGEST))

        logs = (await client.get("/api/logs")).json()["logs"]
        by_message = {(log["message"], log["source_kind"]): log for log in logs}
        assert by_message[(changed["message"], "syslog")]["sent_severity"] == 1
        assert by_message[(changed["message"], "syslog")]["severity"] == 6
        assert by_message[(failed["message"], "syslog")]["sent_severity"] is None
        assert by_message[(changed["message"], "ingest")]["sent_severity"] is None

        # A rule deleted since leaves no "Sent as"
        await client.delete(f"/api/severity-rules/{rule['id']}")
        logs = (await client.get("/api/logs")).json()["logs"]
        assert all(log["sent_severity"] is None for log in logs)

    @pytest.mark.asyncio
    async def test_a_docker_line_shows_the_level_it_was_sent_with(self, client, env):
        await client.post("/api/severity-rules", json={
            "app_pattern": "supervisor", "message_pattern": "without any HTTP authentication", "new_severity": 4,
        })
        from app.collectors.docker_collector import _make_log_entry
        from app.core.log_formats import parse_message_content
        from app.core.pipeline import detect_severity

        message, severity = parse_message_content(SUPERVISOR, detect_severity(SUPERVISOR))
        entry = _make_log_entry("supervisor", "abc", message, severity=severity, raw=SUPERVISOR)
        pipeline_mod.should_discard(entry)
        assert (entry["severity"], entry["sent_severity"]) == (4, 2)
        store_logs(env, {k: entry[k] for k in (
            "timestamp", "source_ip", "source_alias", "source_kind", "app_name", "facility", "severity", "message", "raw",
        )})

        [log] = (await client.get("/api/logs")).json()["logs"]
        assert (log["severity"], log["sent_severity"], log["source_kind"]) == (4, 2, "docker")

    @pytest.mark.asyncio
    async def test_a_row_the_parser_now_reads_differently_shows_no_sent_as(self, client, env):
        # Stored by an older release as Error; today's parser reads the line's WARNING. Neither rule
        # gave the row its severity: one is for other text, the other stores Info
        raw = "2026-12-03 11:13:48 WARNING (MainThread) [homeassistant.core] Error: y"
        await client.post("/api/severity-rules", json={
            "app_pattern": "homeassistant", "message_pattern": "something else", "new_severity": 6,
        })
        await client.post("/api/severity-rules", json={
            "app_pattern": "homeassistant", "message_pattern": "Error: y", "new_severity": 6,
        })
        store_logs(env, {
            "timestamp": _now(), "source_ip": "docker", "source_alias": "docker", "source_kind": KIND_DOCKER,
            "app_name": "homeassistant", "facility": 1, "severity": 3, "message": raw, "raw": raw,
        })

        [log] = (await client.get("/api/logs")).json()["logs"]
        assert (log["severity"], log["sent_severity"]) == (3, None)

    @pytest.mark.asyncio
    async def test_match_names_the_rule_that_changed_a_line(self, client, env):
        first = _add_rule(env, name="first", app="collectd", sent=3, new=6, order=0)
        _add_rule(env, name="second", app="collectd", new=7, order=1)
        _add_rule(env, name="off", app="apcupsd", new=6, enabled=False, order=2)
        get_severity_filter().reload_rules()
        line = {"source_alias": "flint2", "source_ip": "192.168.1.1", "app_name": "collectd", "message": "plugin_load"}

        async def match(**fields) -> object:
            res = await client.post("/api/severity-rules/match", json={**line, **fields})
            assert res.status_code == 200, res.text
            return res.json()["rule_id"]

        assert await match(sent_severity=3, severity=6) == first
        res = await client.post("/api/severity-rules/match", json={**line, "sent_severity": 3, "severity": 6})
        assert res.json() == {"rule_id": first, "rule_name": "first"}
        assert await match(sent_severity=4, severity=7) != first, "the first rule takes only lines sent as Error"
        assert await match(sent_severity=3, severity=7) is None, "the first match gives Info, not Debug"
        assert await match(sent_severity=6, severity=6) is None, "a line kept as sent was not changed"
        assert await match(app_name="apcupsd", sent_severity=3, severity=6) is None, "a disabled rule is not offered"

    @pytest.mark.asyncio
    async def test_match_needs_a_session(self, env):
        async with AsyncClient(
            transport=ASGITransport(app=create_app()), base_url="http://test",
            headers={"X-Requested-With": "XMLHttpRequest"},
        ) as anon:
            res = await anon.post("/api/severity-rules/match", json={"sent_severity": 3, "severity": 6})
        assert res.status_code == 401

    @pytest.mark.asyncio
    async def test_preview_counts_stored_logs(self, client, env):
        store_logs(env, _stored(_syslog_entry(OPENWRT), KIND_SYSLOG), _stored(_syslog_entry(APCUPSD), KIND_SYSLOG))
        res = await client.post("/api/severity-rules/preview", json={"app_pattern": "collectd", "sent_severity": 3})
        assert res.status_code == 200, res.text
        assert res.json()["matched"] == 1
