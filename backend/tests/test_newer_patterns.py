"""
Old patterns of logs stored with their level, and the drop rules made from them, name the pattern
that new logs count in (services/newer_patterns.py).
"""

import datetime
import re

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.log_formats import strip_message_header
from app.core.migrations import run_migrations
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.main import create_app
from app.services.drop_filter import get_drop_filter, init_drop_filter
from app.services.pattern_worker import mine_pending_logs
from tests.db_helpers import open_db, store_logs

JOB = "[Jobs]: Starting scheduled job: Plex Recently Added {}"
LIBRARY = "[Plex Scan]: Beginning to process recently added for library: Movies {}"


@pytest.fixture
def env(tmp_path, monkeypatch):
    reset_crypto_cache()
    db_file = tmp_path / "logs.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    run_migrations(db_file)
    get_or_create_master_key(tmp_path / ".secret_key")
    init_drop_filter(db_file)
    return db_file


@pytest_asyncio.fixture
async def client(env):
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://test",
        headers={"X-Requested-With": "XMLHttpRequest"},
        cookies={SESSION_COOKIE_NAME: create_session_token(user_id=1)},
    ) as ac:
        yield ac


def _log(env, app: str, hours_ago: float, *messages: str) -> None:
    """Store and mine lines of an app, a second apart."""
    start = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_ago)
    store_logs(env, *[
        {
            "timestamp": (start + datetime.timedelta(seconds=i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source_ip": "10.0.0.1", "source_alias": "nas", "app_name": app, "severity": 6, "message": message,
        }
        for i, message in enumerate(messages)
    ])
    mine_pending_logs(env)


def _seerr(env) -> None:
    """The two forms of seerr's lines, before and after the upgrade."""
    for line in (JOB, LIBRARY):
        _log(env, "seerr", 30, *[f"[info]{line.format(i)}" for i in (1, 2)])
        _log(env, "seerr", 2, *[line.format(i) for i in (3, 4)])


async def _patterns(client: AsyncClient) -> dict[str, dict]:
    res = await client.get("/api/patterns")
    assert res.status_code == 200, res.text
    return {p["template"]: p for p in res.json()["patterns"]}


async def _add_rule(client: AsyncClient, template: str, app: str = "seerr", **extra) -> dict:
    # Any expression: only the pattern decides what is shown
    body = {
        "name": template[:50], "app_pattern": app, "message_pattern": "^" + re.escape(template), "is_regex": True,
        "pattern_template": template, **extra,
    }
    res = await client.post("/api/drop-rules", json=body)
    assert res.status_code == 201, res.text
    return res.json()


async def _listed(client: AsyncClient, rule_id: int) -> dict:
    return next(r for r in (await client.get("/api/drop-rules")).json() if r["id"] == rule_id)


OLD_JOB = "[info] [Jobs]: Starting scheduled job: Plex Recently Added <*>"
NEW_JOB = "[Jobs]: Starting scheduled job: Plex Recently Added <*>"
OLD_LIBRARY = "[info] [<**>]: Beginning to process recently added for library: Movies <*>"
NEW_LIBRARY = "[<**>]: Beginning to process recently added for library: Movies <*>"


@pytest.mark.asyncio
@pytest.mark.parametrize("old, new", [(OLD_JOB, NEW_JOB), (OLD_LIBRARY, NEW_LIBRARY)])
async def test_old_pattern_and_its_rule_name_the_newer_pattern(env, client, old, new):
    _seerr(env)
    patterns = await _patterns(client)
    assert patterns[new]["newer_pattern"] is None
    newer = patterns[old]["newer_pattern"]
    assert (newer["id"], newer["template"], newer["removed"]) == (patterns[new]["id"], new, "[info]")
    assert newer["sample_message"] == patterns[new]["sample_message"]

    # The answers to a create, an update and a reset say it too, as the page puts them in its list
    rule = await _add_rule(client, old)
    assert rule["newer_pattern"] == newer and rule["newer_pattern_rule_id"] is None
    assert (await client.put(f"/api/drop-rules/{rule['id']}", json={"is_enabled": False})).json()["newer_pattern"] == newer
    assert (await client.post(f"/api/drop-rules/{rule['id']}/reset")).json()["newer_pattern"] == newer
    assert (await _listed(client, rule["id"]))["newer_pattern"] == newer


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "app, old, body, removed",
    [
        ("gunicorn", "[42] [INFO] ", "Booting worker with pid: {}", "<*> [INFO]"),
        ("bazarr", "- root                            (7f0c9b9d4b38) :  INFO (server:39) - ", "BAZARR started on {}", "- root <*> : INFO <*> -"),
    ],
)
async def test_other_preambles_before_the_level(env, client, app, old, body, removed):
    # As LogShed stores it today
    assert strip_message_header("2026-01-01 00:00:00,000 " + old + body) == (body, 6)
    _log(env, app, 30, *[old + body.format(i) for i in (1, 2)])
    _log(env, app, 2, *[body.format(i) for i in (3, 4)])
    first, second = sorted((await _patterns(client)).values(), key=lambda p: p["first_seen"])
    assert (first["newer_pattern"]["id"], first["newer_pattern"]["removed"]) == (second["id"], removed)


@pytest.mark.asyncio
async def test_lines_still_stored_with_their_level_get_no_notice(env, client):
    line = "[Info] DiskScanService: Scanning disk for Movie {}"
    _log(env, "radarr", 30, line.format(1), line.format(2))
    # Another line that is only similar to the one without its level
    _log(env, "radarr", 2, "DiskScanService: Scanning folder of Show 9 again")
    old = "[Info] DiskScanService: Scanning disk for Movie <*>"
    assert (await _patterns(client))[old]["newer_pattern"] is None
    assert (await _add_rule(client, old, "radarr"))["newer_pattern"] is None


@pytest.mark.asyncio
async def test_an_app_that_writes_both_forms_gets_no_notice(env, client):
    _seerr(env)
    _log(env, "seerr", 1, "[info]" + JOB.format(9))
    assert (await _patterns(client))[OLD_JOB]["newer_pattern"] is None
    assert (await _add_rule(client, OLD_JOB))["newer_pattern"] is None


@pytest.mark.asyncio
async def test_a_rule_that_dropped_a_log_works(env, client):
    _seerr(env)
    rule = await _add_rule(client, OLD_JOB)
    get_drop_filter()._count(rule["id"])
    assert (await _listed(client, rule["id"]))["newer_pattern"] is None
    get_drop_filter().flush_counts()
    assert (await _listed(client, rule["id"]))["newer_pattern"] is None


@pytest.mark.asyncio
async def test_a_newer_pattern_that_already_has_an_enabled_rule(env, client):
    _seerr(env)
    old = await _add_rule(client, OLD_JOB)
    elsewhere = await _add_rule(client, NEW_JOB, "plex*")
    assert (await _listed(client, old["id"]))["newer_pattern_rule_id"] is None
    covering = await _add_rule(client, NEW_JOB, "plex, SEERR")
    assert covering["newer_pattern"] is None
    assert (await _listed(client, old["id"]))["newer_pattern_rule_id"] == covering["id"]
    await client.put(f"/api/drop-rules/{covering['id']}", json={"is_enabled": False})
    assert (await _listed(client, old["id"]))["newer_pattern_rule_id"] is None
    assert elsewhere["id"] != covering["id"]


@pytest.mark.asyncio
async def test_a_rule_for_several_apps_needs_all_of_them_to_have_moved_on(env, client):
    _seerr(env)
    _log(env, "overseerr", 2, *["[info]" + JOB.format(i) for i in (1, 2)])
    assert (await _add_rule(client, OLD_JOB, "*seerr"))["newer_pattern"] is None
    assert (await _add_rule(client, OLD_JOB, "seerr"))["newer_pattern"]["template"] == NEW_JOB


@pytest.mark.asyncio
async def test_without_a_sample_or_the_old_pattern_the_template_stands_in(env, client):
    _seerr(env)
    with open_db(env) as conn:
        conn.execute("UPDATE log_patterns SET sample_message = '' WHERE template = ?", (OLD_LIBRARY,))
        conn.commit()
    assert (await _patterns(client))[OLD_LIBRARY]["newer_pattern"]["template"] == NEW_LIBRARY
    rule = await _add_rule(client, OLD_LIBRARY)
    assert rule["newer_pattern"]["template"] == NEW_LIBRARY
    with open_db(env) as conn:
        conn.execute("DELETE FROM log_patterns WHERE template = ?", (OLD_LIBRARY,))
        conn.commit()
    assert (await _listed(client, rule["id"]))["newer_pattern"]["template"] == NEW_LIBRARY
    # With no app to look in, nothing is claimed
    everywhere = await _add_rule(client, OLD_LIBRARY, "")
    assert everywhere["newer_pattern"] is None


@pytest.mark.asyncio
async def test_updating_the_rule_to_the_newer_pattern_keeps_that_pattern(env, client):
    _seerr(env)
    rule = await _add_rule(client, OLD_JOB)
    res = await client.put(
        f"/api/drop-rules/{rule['id']}",
        json={"message_pattern": "^" + re.escape(NEW_JOB), "is_regex": True, "pattern_template": NEW_JOB},
    )
    assert res.status_code == 200, res.text
    assert (res.json()["pattern_template"], res.json()["newer_pattern"]) == (NEW_JOB, None)
    assert (await _listed(client, rule["id"]))["pattern_template"] == NEW_JOB


@pytest.mark.asyncio
async def test_a_pattern_stored_with_its_own_time_and_level(env, client):
    # 1.5.x stored Jellyfin's lines whole
    _log(env, "jellyfin", 30, *[f"[11:13:4{i}] [INF] [42] Emby.Server: Starting task {i}" for i in (1, 2)])
    _log(env, "jellyfin", 2, *[f"Emby.Server: Starting task {i}" for i in (3, 4)])
    old = "<*> [INF] <*> Emby.Server: Starting task <*>"
    newer = (await _patterns(client))[old]["newer_pattern"]
    assert (newer["template"], newer["removed"]) == ("Emby.Server: Starting task <*>", "<*> [INF] <*>")
    assert (await _add_rule(client, old, "jellyfin"))["newer_pattern"] == newer


@pytest.mark.asyncio
async def test_says_when_the_newer_pattern_covers_more_than_the_old_one(env, client):
    _log(env, "x", 30, "[info] Closed the door 1 now", "[info] Closed the door 2 now")
    _log(env, "x", 2, "Closed the door 3 now", "Closed the gate 4 now")
    newer = (await _patterns(client))["[info] Closed the door <*> now"]["newer_pattern"]
    assert (newer["template"], newer["removed"], newer["wider"]) == ("Closed the <*> <*> now", "[info]", True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "old, other, covers",
    [
        ({}, {}, True),
        ({}, {"source_pattern": "pve"}, False),
        ({}, {"severity_threshold": 7}, False),
        ({"source_pattern": "nas, pve", "severity_threshold": 6}, {"source_pattern": "PVE, nas", "severity_threshold": 6}, True),
        ({"app": "seerr, overseerr"}, {}, False),
        ({"app": "seerr, overseerr"}, {"app": "*seerr"}, True),
    ],
)
async def test_a_rule_covers_only_what_it_drops_in_full(env, client, old, other, covers):
    _seerr(env)
    for hours, prefix in ((30, "[info]"), (2, "")):
        _log(env, "overseerr", hours, *[prefix + JOB.format(i) for i in (1, 2)])
    other_rule = await _add_rule(client, NEW_JOB, **other)
    rule = await _add_rule(client, OLD_JOB, **old)
    assert rule["newer_pattern"]["template"] == NEW_JOB
    assert rule["newer_pattern_rule_id"] == (other_rule["id"] if covers else None)


@pytest.mark.asyncio
async def test_a_rule_whose_pattern_widened_since_is_checked_against_that_pattern(env, client):
    _log(env, "x", 30, "[info] Closed the door 1 now", "[info] Closed the gate 2 now")
    _log(env, "x", 2, "Closed the door 3 now", "Closed the gate 4 now")
    rule = await _add_rule(client, "[info] Closed the door <*> now", "x")
    assert rule["newer_pattern"]["template"] == "Closed the <*> <*> now"
    # The app writes the old form again
    _log(env, "x", 1, "[info] Closed the gate 5 now")
    assert (await _listed(client, rule["id"]))["newer_pattern"] is None


@pytest.mark.asyncio
async def test_an_error_in_the_check_only_loses_the_notice(env, client, monkeypatch):
    _seerr(env)

    def fail(*args):
        raise ValueError("broken")

    monkeypatch.setattr("app.services.newer_patterns.find_newer_pattern", fail)
    rule = await _add_rule(client, OLD_JOB)
    assert (await _listed(client, rule["id"]))["newer_pattern"] is None
