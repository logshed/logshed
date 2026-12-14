"""
The search and filter cases in fixtures/search_filter_cases.json, run against history search and
the live stream's filter. frontend/src/test/searchFilterCases.test.ts runs the same searches
against the Console's live matcher, so the two sides cannot drift apart unnoticed.
"""

import json
import sqlite3
from pathlib import Path

import pytest

from app.api.logs import live_stream_filter
from app.core.day_files import KIND_DOCKER, KIND_INGEST, KIND_SYSLOG
from app.core.sse import SSELogEvent
from app.core.utils import AliasIndex
from app.services import log_store
from app.services.fts_indexer import index_pending_logs
from app.services.log_query import LogFilter
from app.core.migrations import run_migrations
from tests.db_helpers import open_db, store_logs, insert_logs_sql_many

CASES = json.loads((Path(__file__).parent / "fixtures" / "search_filter_cases.json").read_text(encoding="utf-8"))
KINDS = {"syslog": KIND_SYSLOG, "docker": KIND_DOCKER, "ingest": KIND_INGEST}


def _rows() -> list[dict]:
    rows = []
    for i, (name, log) in enumerate(CASES["logs"].items()):
        ts = f"2026-11-01T10:{i:02d}:00+00:00"
        rows.append({
            "timestamp": ts, "received_at": ts, "raw": log["message"], "_name": name,
            **{k: v for k, v in log.items() if k != "source_kind"},
            "source_kind": KINDS[log["source_kind"]],
        })
    return rows


def _new_db(tmp_path_factory) -> Path:
    """A migrated database with the cases' host aliases."""
    db_file = tmp_path_factory.mktemp("cases") / "logs.db"
    run_migrations(db_file)
    with open_db(db_file) as conn:
        for alias in CASES["host_aliases"]:
            conn.execute(
                "INSERT INTO host_aliases (ip, alias, notes, created_at) VALUES (?, ?, '', datetime('now'))",
                (alias["ip"], alias["alias"]),
            )
    return db_file


@pytest.fixture(scope="module", params=["day files", "legacy table"])
def db(request, tmp_path_factory):
    """Every case log, stored in day files as 1.4.0 and later store them, or in 1.3.x's legacy table."""
    db_file = _new_db(tmp_path_factory)
    rows = _rows()
    with open_db(db_file) as conn:
        if request.param == "legacy table":
            # 1.3.x rows have no source kind: Docker rows are known by their host name
            insert_logs_sql_many(conn, "INSERT INTO logs (timestamp, received_at, source_ip, source_alias, app_name, severity, message, raw) "
                "VALUES (:timestamp, :received_at, :source_ip, :source_alias, :app_name, :severity, :message, :raw)",
                rows,
            )
    if request.param == "day files":
        store_logs(db_file, *({k: v for k, v in r.items() if k != "_name"} for r in rows))
    index_pending_logs(db_file)
    return db_file


def _names_by_message() -> dict[str, str]:
    return {log["message"]: name for name, log in CASES["logs"].items()}


def _stored_matches(db_file: Path, log_filter: LogFilter) -> list[str]:
    with open_db(db_file, sqlite3.Row) as conn:
        _, rows = log_store.search(conn, log_filter, fetch=100, count_limit=100)
    by_message = _names_by_message()
    return sorted(by_message[r["message"]] for r in rows)


def _case_id(case: dict) -> str:
    return case.get("query") or json.dumps(case.get("filter"), sort_keys=True)


def test_every_case_names_known_logs():
    names = set(CASES["logs"])
    for case in CASES["searches"] + CASES["filters"]:
        assert set(case["matches"]) <= names, _case_id(case)
        assert set(case.get("console_matches", [])) <= names, _case_id(case)
        assert ("console_matches" in case) == ("why" in case), _case_id(case)


@pytest.mark.parametrize("case", CASES["searches"], ids=_case_id)
def test_history_search_matches_the_case(db, case):
    assert _stored_matches(db, LogFilter.parse(query=case["query"])) == sorted(case["matches"])


@pytest.mark.parametrize("case", CASES["filters"], ids=_case_id)
def test_history_filter_matches_the_case(db, case):
    f = case["filter"]
    log_filter = LogFilter.parse(
        sources=f.get("sources"), apps=f.get("apps"), severity_max=f.get("severity_max"),
        exclude_sources=f.get("exclude_sources"), exclude_apps=f.get("exclude_apps"),
    )
    assert _stored_matches(db, log_filter) == sorted(case["matches"])


@pytest.fixture(scope="module")
def alias_index(tmp_path_factory) -> AliasIndex:
    with open_db(_new_db(tmp_path_factory)) as conn:
        return AliasIndex.load(conn)


@pytest.mark.parametrize("case", CASES["filters"], ids=_case_id)
def test_live_stream_filter_matches_the_case(alias_index, case):
    f = case["filter"]
    accept = live_stream_filter(
        alias_index, f.get("severity_max"), f.get("sources"), f.get("apps"),
        exclude_source=f.get("exclude_sources"), exclude_app=f.get("exclude_apps"),
    )
    assert accept is not None
    events = {r["_name"]: SSELogEvent.from_entry({k: v for k, v in r.items() if k != "_name"}) for r in _rows()}
    assert sorted(name for name, event in events.items() if accept(event)) == sorted(case["matches"])
