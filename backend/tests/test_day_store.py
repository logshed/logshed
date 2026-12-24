"""
Reading logs from a sealed day file (its ranges and counts from the catalogue) gives the same
results as reading them from an open one (read from the file itself).

The same logs are stored twice: in open day files, and in the same files with every day sealed.
Every read of the log store must give the same answer on both, so sealing changes no API or MCP
response.
"""

import datetime
import random
import sqlite3
from pathlib import Path

import pytest

from app.core import day_files
from app.core.day_files import iso_to_us
from app.core.migrations import run_migrations
from app.services import day_store, log_store
from app.services.log_query import LogFilter
from tests.db_helpers import open_db

_UTC = datetime.timezone.utc
START = datetime.datetime(2026, 3, 27, 20, 0, tzinfo=_UTC)

# (address, host name, app) of each sender; "dock1" is the Docker host name
SENDERS = [
    ("10.0.0.1", "nas", "kernel"),
    ("10.0.0.1", "nas", "smartd"),
    ("10.0.0.2", "", "dnsmasq"),
    ("10.0.0.3", "", "sshd"),
    ("10.0.0.3", "", "kernel"),
    ("docker", "dock1", "nginx"),
    ("10.0.0.5", "dock1", "postgres"),
    ("10.0.0.5", "", "cron"),
    ("10.0.0.6", "pve", ""),
]
WORDS = ["timeout", "disk", "full", "connection", "refused", "started", "stopped", "nginx", "499", "error"]


def _rows(count: int = 900, seed: int = 7) -> list[dict]:
    """Logs received over about three UTC days, in received order, some with late or early device times."""
    rng = random.Random(seed)
    rows = []
    for i in range(count):
        received = START + datetime.timedelta(minutes=5 * i, microseconds=rng.choice([0, 0, 1, 250_000, 999_999]))
        own = received
        if i % 37 == 0:
            own = received - datetime.timedelta(hours=rng.choice([1, 30, 50]))
        elif i % 41 == 0:
            own = received - datetime.timedelta(seconds=rng.randint(0, 50))
        ip, alias, app = SENDERS[i % len(SENDERS) if i % 13 else (i // 13) % len(SENDERS)]
        message = " ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 5))) + f" #{i}"
        raw = rng.choice([message, f"<13>1 {own.isoformat()} {alias or ip} {app} - - - {message}", f"other {i}"])
        rows.append({
            "timestamp": own.isoformat(),
            "received_at": received.isoformat(),
            "source_ip": ip,
            "source_alias": alias,
            "app_name": app,
            "facility": rng.choice([1, 3, 16]),
            "severity": rng.choice([0, 2, 3, 3, 4, 5, 6, 6, 6, 7]),
            "message": message,
            "raw": raw,
        })
    return rows


ROWS = _rows()
def _configure(path: Path) -> None:
    with open_db(path) as conn:
        conn.execute("UPDATE docker_endpoints SET source_alias = 'dock1' WHERE id = 1")
        conn.execute("INSERT INTO host_aliases (ip, alias, created_at) VALUES ('10.0.0.2', 'router', datetime('now'))")


def _write_days(path: Path, rows: list[dict]) -> None:
    with open_db(path) as conn:
        day_store.write_rows(conn, [dict(r) for r in rows])
        for day, _state in day_store.catalogue_days(conn):
            if day != day_files.LEGACY_DAY:
                day_conn = day_store.connection(day_files.day_path(path, day))
                while day_store.index_pending(day_conn, 100):
                    pass


@pytest.fixture(scope="module")
def layouts(tmp_path_factory) -> dict[str, Path]:
    """The same logs as open day files, and with every day sealed."""
    day_store.forget_id_blocks()
    base = tmp_path_factory.mktemp("day-store")
    paths = {}
    days = base / "days" / "logs.db"
    days.parent.mkdir()
    run_migrations(days)
    _configure(days)
    _write_days(days, ROWS)
    paths["days"] = days

    # The same with every day sealed: ranges and whole-file counts come from the catalogue
    for name, source in (("sealed", days),):
        copy = base / name / "logs.db"
        copy.parent.mkdir()
        for f in source.parent.iterdir():
            copy.parent.joinpath(f.name).write_bytes(f.read_bytes())
        day_store.forget_connections()
        with open_db(copy) as conn:
            sealed = day_store.seal_finished_days(conn)
            assert sealed and all(state == "sealed" for day, state in day_store.catalogue_days(conn) if day != "legacy")
        paths[name] = copy
    yield paths
    day_store.forget_connections()


def _each(layouts: dict[str, Path], fn):
    """fn(conn) on each layout, as plain values."""
    results = {}
    for name, path in layouts.items():
        with open_db(path, sqlite3.Row) as conn:
            results[name] = _plain(fn(conn))
    return results


def _plain(value):
    if isinstance(value, sqlite3.Row):
        return dict(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_plain(v) for v in value)
    if hasattr(value, "__dataclass_fields__"):
        return {k: _plain(getattr(value, k)) for k in value.__dataclass_fields__}
    return value


def _assert_same(results: dict) -> None:
    assert results["sealed"] == results["days"]


def test_the_layouts_hold_what_they_should(layouts):
    with open_db(layouts["days"], sqlite3.Row) as conn:
        files = {day for day, _ in day_store.catalogue_days(conn)}
        assert files == {"legacy", "2026-03-27", "2026-03-28", "2026-03-29", "2026-03-30"}
        assert len(day_store.parts(conn)) == 4
    # Ids are the same in both layouts
    results = _each(layouts, lambda c: [r["id"] for r in log_store.get_many(c, list(range(1, 1000)))])
    _assert_same(results)
    assert len(results["days"]) == len(ROWS)


def test_rows_come_back_exactly_as_they_were_stored(layouts):
    with open_db(layouts["days"], sqlite3.Row) as conn:
        _, rows = log_store.search(conn, LogFilter(), fetch=len(ROWS), count_limit=len(ROWS))
    by_id = {r["id"]: dict(r) for r in rows}
    for i, stored in enumerate(ROWS, start=1):
        # A row stored without a source kind reads back as unknown (0), with no reported host
        assert by_id[i] == {"id": i, "source_kind": 0, "reported_host": None, "host_self_reported": 0, **stored}


FILTERS = [
    LogFilter(),
    LogFilter(query="timeout"),
    LogFilter(query='"connection refused"'),
    LogFilter(query="nginx 499"),
    LogFilter(query="host:nas"),
    LogFilter(query="app:kernel OR disk"),
    LogFilter(query="err"),
    LogFilter(query="zzznotthere"),
    LogFilter(query='bad"syntax('),
    LogFilter(sources=("nas",)),
    LogFilter(sources=("10.0.0.5",)),
    LogFilter(sources=("router",)),
    LogFilter(sources=("10.0.0.2",)),
    LogFilter(sources=("dock1", "10.0.0.3")),
    LogFilter(sources=("docker",)),
    LogFilter(apps=("kernel",)),
    LogFilter(apps=("kernel", "nginx", "")),
    LogFilter(apps=("nothere",)),
    LogFilter(severity_max=3),
    LogFilter(from_ts="2026-03-28T00:00:00+00:00"),
    LogFilter(to_ts="2026-03-28T12:00:00+00:00"),
    LogFilter(from_ts="2026-03-28T23:00:00+00:00", to_ts="2026-03-29T01:00:00+00:00"),
    LogFilter(from_ts="2026-03-28T23:00:00+00:00", to_ts="2026-03-29T01:00:00+00:00", query="disk"),
    LogFilter(from_ts="2027-01-01T00:00:00+00:00"),
    LogFilter(log_ids=(1, 2, 300, 301, 899, 5000)),
    LogFilter(log_ids=(1, 2, 300, 301, 899), sources=("nas",)),
    LogFilter(query="disk", sources=("nas", "10.0.0.2"), apps=("kernel", "dnsmasq"), severity_max=6),
]


@pytest.mark.parametrize("log_filter", FILTERS, ids=lambda f: repr(f)[10:70])
@pytest.mark.parametrize("fetch, count_limit, offset", [(50, 1001, 0), (10, 5, 0), (20, 300, 30), (900, 2000, 0), (7, 0, 3)])
def test_search_gives_the_same_page_and_count(layouts, log_filter, fetch, count_limit, offset):
    _assert_same(_each(layouts, lambda c: log_store.search(c, log_filter, fetch=fetch, count_limit=count_limit, offset=offset)))


@pytest.mark.parametrize("log_filter", FILTERS[:12], ids=lambda f: repr(f)[10:70])
def test_keyset_pages_give_the_same_rows(layouts, log_filter):
    def _pages(conn):
        pages = []
        before = None
        for _ in range(6):
            _, rows = log_store.search(conn, log_filter, fetch=40, count_limit=100, before=before, include_raw=False)
            pages.append(rows)
            if not rows:
                break
            before = (rows[-1]["timestamp"], rows[-1]["id"])
        return pages

    _assert_same(_each(layouts, _pages))


@pytest.mark.parametrize("log_filter", FILTERS, ids=lambda f: repr(f)[10:70])
@pytest.mark.parametrize("group_by", [None, "severity", "app", "source"])
def test_counts_are_the_same(layouts, log_filter, group_by):
    _assert_same(_each(layouts, lambda c: log_store.count(c, log_filter, group_by)))


@pytest.mark.parametrize("group_by", ["app", "source"])
def test_truncated_groups_are_the_same(layouts, group_by):
    _assert_same(_each(layouts, lambda c: log_store.count(c, LogFilter(), group_by, group_limit=3)))


@pytest.mark.parametrize("log_id", [1, 2, 150, 299, 300, 301, 302, 450, 880, 900])
@pytest.mark.parametrize("same_app", [False, True])
def test_context_is_the_same_across_midnight_and_the_switch_over(layouts, log_id, same_app):
    _assert_same(_each(layouts, lambda c: log_store.context(c, log_id, 12, 12, same_app=same_app)))


def test_context_of_a_missing_log_is_none(layouts):
    _assert_same(_each(layouts, lambda c: log_store.context(c, 99999, 5, 5)))


def test_get_many_is_the_same(layouts):
    _assert_same(_each(layouts, lambda c: log_store.get_many(c, [900, 5, 299, 300, 301, 77, 12345])))


def test_seen_names_are_the_same(layouts):
    _assert_same(_each(layouts, lambda c: log_store.seen_names(c, 502, 10000)))


def test_seen_names_are_capped(layouts):
    _assert_same(_each(layouts, lambda c: log_store.seen_names(c, 2, 3)))


def test_figures_are_the_same(layouts):
    _assert_same(_each(layouts, lambda c: (log_store.max_id(c), log_store.count_rows(c), log_store.count_rows(c, after_id=250))))
    for since in ("2026-03-27T00:00:00+00:00", "2026-03-28T22:00:00+00:00", "2026-03-30T00:00:00+00:00"):
        hour = (datetime.datetime.fromisoformat(since) + datetime.timedelta(hours=1)).isoformat()
        _assert_same(_each(layouts, lambda c: log_store.error_figures(c, hour, since)))
        _assert_same(_each(layouts, lambda c: log_store.digest_figures(c, since)))
        _assert_same(_each(layouts, lambda c: log_store.digest_sources(c, since, hour)))


def test_a_search_does_not_open_older_files_once_its_page_is_full(layouts, monkeypatch):
    opened = []
    real_search_part = log_store._search_part

    def _spy(table_conn, day_file, where_sql, params, log_filter, fetch, *args):
        opened.append(fetch)
        return real_search_part(table_conn, day_file, where_sql, params, log_filter, fetch, *args)

    monkeypatch.setattr(log_store, "_search_part", _spy)
    with open_db(layouts["days"], sqlite3.Row) as conn:
        total, rows = log_store.search(conn, LogFilter(), fetch=10, count_limit=10)
    assert total == 10 and len(rows) == 10
    # The newest file fills the page and the count; the older files are not searched
    assert opened == [10]


def test_a_search_stops_when_its_client_goes_away(layouts):
    """run_db_query passes its interrupt check (the 2-minute limit, a client gone) to the day files."""
    calls = []

    def _stop() -> bool:
        calls.append(1)
        return True

    with open_db(layouts["days"], sqlite3.Row) as conn, day_store.use_interrupt(_stop):
        with pytest.raises(sqlite3.OperationalError, match="interrupt"):
            log_store.search(conn, LogFilter(query="timeout OR disk OR full"), fetch=900, count_limit=100000)
    assert calls


def test_a_new_day_file_appears_whole_in_wal_mode(tmp_path):
    """The file is built under a temporary name, so a reader never opens it without its tables."""
    path = tmp_path / "logs-2026-11-13-UTC.db"
    conn = day_store.connection(path, create=True)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("SELECT COUNT(*) FROM logs").fetchone()[0] == 0
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".")) == []
    # A second builder finds the file there and keeps it
    day_store._build(path)
    assert conn.execute("SELECT COUNT(*) FROM fts_index_state").fetchone()[0] == 1
    day_store.close_thread_connections()


def test_only_the_connection_a_thread_stores_logs_through_has_a_large_page_cache(tmp_path):
    """
    Every thread that searches keeps a connection to every day file, so those have a small page cache:
    with SQLite's 2,000 KB each, they held several hundred MB. Storing logs keeps SQLite's size, for one
    file per thread.
    """
    day_store.forget_id_blocks()
    path = tmp_path / "logs.db"
    run_migrations(path)

    def store(day: str) -> None:
        stamp = f"{day}T01:00:00+00:00"
        day_store.write_rows(conn, [{"timestamp": stamp, "received_at": stamp, "source_ip": "10.0.0.1", "message": "x", "raw": "x"}])

    def cache_kb(day: str) -> int:
        return -day_store.connection(day_files.day_path(path, day)).execute("PRAGMA cache_size").fetchone()[0]

    with open_db(path) as conn:
        store("2026-11-12")
        day_store.close_thread_connections()
        assert cache_kb("2026-11-12") == day_store.READ_CACHE_KB == 200
        store("2026-11-12")
        assert cache_kb("2026-11-12") == day_store.WRITE_CACHE_KB == 2000
        # After midnight the new day's file has the large cache, and the day before's gives its up
        store("2026-11-13")
        assert (cache_kb("2026-11-12"), cache_kb("2026-11-13")) == (200, 2000)
        # The day before's connection may be gone by then
        day_store.close_thread_connections()
        store("2026-11-14")
        assert cache_kb("2026-11-14") == 2000
    day_store.close_thread_connections()


def test_a_batch_is_stored_by_the_retry_after_a_day_file_could_not_be_opened(tmp_path, monkeypatch):
    """An entry with an id counts as stored, so none may keep one from an attempt that never reached its file."""
    path = tmp_path / "logs.db"
    run_migrations(path)
    entries = [
        {"timestamp": stamp, "received_at": stamp, "source_ip": "10.0.0.1", "message": stamp, "raw": stamp}
        for stamp in ("2026-11-12T23:59:59+00:00", "2026-11-13T00:00:01+00:00")
    ]
    real_open = day_store._open_day
    failures = ["2026-11-13"]

    def locked_once(conn, db_path, day):
        if day in failures:
            failures.remove(day)
            raise sqlite3.OperationalError("database is locked")
        return real_open(conn, db_path, day)

    monkeypatch.setattr(day_store, "_open_day", locked_once)
    with open_db(path) as conn:
        with pytest.raises(sqlite3.OperationalError):
            day_store.write_rows(conn, entries)
        assert [e.get("id") is None for e in entries] == [False, True]
        day_store.write_rows(conn, entries)
        stored = [r[0] for _day, d in day_store.open_day_connections(conn) for r in d.execute("SELECT message FROM logs")]
        assert sorted(stored) == [e["message"] for e in entries]
    day_store.close_thread_connections()


def test_batches_of_every_size_are_stored_with_the_same_few_statements(tmp_path):
    """
    sqlite3 keeps the last 128 statements of each connection prepared. A statement per batch size, with
    up to 500 rows of parameters, held over 30 MB for every thread that stored logs.
    """
    path = tmp_path / "logs.db"
    run_migrations(path)
    inserts: list[str] = []
    statements: set[str] = set()

    class Recorder:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args):
            inserts.append(sql)
            return self._conn.execute(sql, *args)

    day_conn = day_store.connection(day_files.day_path(path, "2026-11-12"), create=True)
    first = 1
    for size in (*range(1, 130), 499, 500, 501, 1203):
        inserts.clear()
        day_store._insert(Recorder(day_conn), [({"id": first + i, "message": "x"}, first + i, first + i) for i in range(size)])
        statements.update(sql for sql in inserts if sql.startswith("INSERT INTO logs "))
        # Few statements per batch as well: each one gives up the GIL, which costs time while Python is busy
        assert sum(sql.startswith("INSERT INTO logs ") for sql in inserts) <= size // 500 + 8
        first += size
    day_conn.commit()
    assert day_conn.execute("SELECT COUNT(*), MAX(id) FROM logs").fetchone()[:] == (first - 1, first - 1)
    assert len(statements) <= 10
    day_store.close_thread_connections()


def test_the_facet_walk_seeks_each_distinct_source_once(tmp_path):
    """
    The facet walk reads one index entry per distinct (address, app, host), not every row of an
    address: on a busy file from few addresses, a row-value range read most of the file per step.
    SQLite's instruction count stands in for time, so the check does not depend on the machine.
    """
    day_store.forget_id_blocks()
    path = tmp_path / "logs.db"
    run_migrations(path)
    received = datetime.datetime(2026, 11, 13, 1, tzinfo=datetime.timezone.utc)
    senders = [("10.0.0.1", "nas", "smartd"), ("10.0.0.1", "nas", "nginx"), ("10.0.0.1", "", "cron"),
               ("10.0.0.2", "router", "filterlog"), ("10.0.0.2", "router", "dhcpd"), ("10.0.0.2", "ap", "hostapd")]
    rows = []
    for i in range(20_000):
        ip, alias, app = senders[i % len(senders)]
        stamp = (received + datetime.timedelta(seconds=i)).isoformat()
        rows.append({"timestamp": stamp, "received_at": stamp, "source_ip": ip, "source_alias": alias,
                     "app_name": app, "message": f"line {i}", "raw": f"line {i}"})
    with open_db(path) as conn:
        day_store.write_rows(conn, rows)
    day_conn = day_store.connection(day_files.day_path(path, "2026-11-13"))
    steps = []
    day_conn.set_progress_handler(lambda: steps.append(1), 1000)
    try:
        seen, first_pair = log_store._day_seen(day_conn, 502, 10000)
    finally:
        day_conn.set_progress_handler(None, 0)
    assert first_pair is not None
    assert sorted((ip, app, host) for host, app, ip in seen.alias_apps) == sorted(
        (ip, app, alias) for ip, alias, app in senders if alias
    )
    assert seen.bare_ip_apps == [("cron", "10.0.0.1")]
    # Six seeks and their name lookups take a few thousand instructions; reading the rows took hundreds of thousands
    assert len(steps) < 20, f"{len(steps) * 1000} instructions"
    day_store.close_thread_connections()


def test_error_figures_and_the_digest_read_only_the_time_range_of_a_sealed_day(tmp_path):
    """
    The top error hosts of the last 24 hours read the time index, which holds the severity: grouped
    by the bare host column, the planner skip-scanned the host index and read the table row of every
    log in the range (0.7 s on a 1.7M-row day). The plan is checked, because in a small file both
    plans take about the same instructions; the cost is the table pages read.
    """
    day_store.forget_id_blocks()
    path = tmp_path / "logs.db"
    run_migrations(path)
    start = datetime.datetime(2026, 11, 13, tzinfo=datetime.timezone.utc)
    rows = []
    for i in range(20_000):
        stamp = (start + datetime.timedelta(seconds=4 * i)).isoformat()
        rows.append({"timestamp": stamp, "received_at": stamp, "source_ip": f"10.0.0.{i % 40}",
                     "source_alias": f"host{i % 40}", "app_name": f"app{i % 7}", "severity": 3 if i % 5 == 0 else 6,
                     "message": f"line {i}", "raw": f"line {i}"})
    with open_db(path) as conn:
        day_store.write_rows(conn, rows)
        day_conn = day_store.connection(day_files.day_path(path, "2026-11-13"))
        while day_store.index_pending(day_conn, 5000):
            pass
        assert day_store.seal(conn, "2026-11-13")
    # The second half of the day: 10,000 rows, 2,000 of them errors
    since = (start + datetime.timedelta(seconds=4 * 10_000)).isoformat()
    with open_db(path, sqlite3.Row) as conn:
        found = log_store.error_figures(conn, since[:19], since[:19])
    assert found.severity_counts["count_24h"] == 2000
    assert sum(r["cnt"] for r in found.top_hosts) == 5 * 250  # errors are every fifth row: 8 hosts of 250
    day_conn = sqlite3.connect(day_files.day_path(path, "2026-11-13"))
    try:
        # The daily digest's hosts, addresses and apps read the time range by an index too
        plans = [
            [r[3] for r in day_conn.execute("EXPLAIN QUERY PLAN " + sql, (iso_to_us(since), log_store._NO_END_US)[:sql.count("?")])]
            for sql in (log_store._DAY_ERROR_HOSTS_SQL, log_store._DAY_DIGEST_SOURCES_SQL)
        ]
    finally:
        day_conn.close()
    for plan in plans:
        assert any("idx_logs_time_sev" in step for step in plan), plan
    day_store.close_thread_connections()


def test_one_app_filter_reads_the_app_index_in_time_order(tmp_path: Path):
    """A page filtered to one app reads idx_logs_app_time newest first instead of sorting all of the app's rows."""
    from app.services.log_query import build_day_where

    path = tmp_path / "logs.db"
    run_migrations(path)
    start = datetime.datetime(2026, 11, 13, tzinfo=datetime.timezone.utc)
    rows = []
    for i in range(3000):
        stamp = (start + datetime.timedelta(seconds=i)).isoformat()
        rows.append({"timestamp": stamp, "received_at": stamp, "source_ip": "10.0.0.1", "source_alias": "host1",
                     "app_name": f"app{i % 3}", "severity": 6, "message": f"line {i}", "raw": f"line {i}"})
    with open_db(path) as conn:
        day_store.write_rows(conn, rows)
    day_conn = sqlite3.connect(day_files.day_path(path, "2026-11-13"))
    try:
        where, params = build_day_where(LogFilter.parse(apps=["app1"]), [])
        sql = f"SELECT logs.id FROM logs {where} ORDER BY logs.ts DESC, logs.id DESC LIMIT 50"
        plan = " | ".join(r[3] for r in day_conn.execute("EXPLAIN QUERY PLAN " + sql, params))
        assert "idx_logs_app_time" in plan
        assert "USE TEMP B-TREE FOR ORDER BY" not in plan, plan
        # With a word, the full-text matches drive the query, not a walk of the app's rows
        where, params = build_day_where(LogFilter.parse(apps=["app1"], query="line"), [])
        sql = f"SELECT logs.id FROM logs {where} ORDER BY logs.ts DESC, logs.id DESC LIMIT 50"
        plan = " | ".join(r[3] for r in day_conn.execute("EXPLAIN QUERY PLAN " + sql, params))
        assert "INTEGER PRIMARY KEY" in plan and "idx_logs_app_time" not in plan, plan
    finally:
        day_conn.close()

    # The same rows as the form for several apps, with a name that matches nothing beside it
    with open_db(path, sqlite3.Row) as conn:
        one = log_store.search(conn, LogFilter.parse(apps=["app1"]), fetch=100, offset=0, count_limit=2000)
        two = log_store.search(conn, LogFilter.parse(apps=["app1", "absent"]), fetch=100, offset=0, count_limit=2000)
        none = log_store.search(conn, LogFilter.parse(apps=["absent"]), fetch=100, offset=0, count_limit=2000)
    assert one[0] == two[0] == 1000
    assert [r["id"] for r in one[1]] == [r["id"] for r in two[1]]
    assert none[0] == 0 and not none[1]


# sqlite_stat1 of a sealed 1.7M-row day in the 50M-row load test (2026-12-21): PRAGMA optimize
# samples, so every index looks like about 2,000 rows per value
_SEALED_DAY_STATS = [
    ("hosts", "sqlite_autoindex_hosts_1", "40 1"),
    ("apps", "sqlite_autoindex_apps_1", "18 1"),
    ("logs", "idx_logs_ip_app_host", "1666667 2001 2001 2001 2001"),
    ("logs", "idx_logs_host_time", "1666667 2001 1"),
    ("logs", "idx_logs_app_time", "1666667 2001 1"),
    ("logs", "idx_logs_time_sev", "1666667 1 1"),
]


def test_the_batch_readers_walk_a_sealed_day_by_id(tmp_path: Path):
    """
    The full-text indexer and the pattern backfill read a day file in id order from a cursor. With
    the statistics sealing writes, the planner started from apps, read every row after the cursor
    by idx_logs_app_time and sorted them, so each 2,000-row chunk read the rest of the file (2.6 s
    against 0.003 s on the 50M-row load test). Both must seek logs by id and sort nothing.
    """
    day_store.forget_id_blocks()
    path = tmp_path / "logs.db"
    run_migrations(path)
    start = datetime.datetime(2026, 11, 13, tzinfo=_UTC)
    rows = []
    for i in range(3000):
        stamp = (start + datetime.timedelta(seconds=i)).isoformat()
        rows.append({"timestamp": stamp, "received_at": stamp, "source_ip": f"10.0.0.{i % 40}",
                     "source_alias": f"host{i % 40}", "app_name": f"app{i % 18}", "severity": 6,
                     "message": f"line {i}", "raw": f"line {i}"})
    with open_db(path) as conn:
        day_store.write_rows(conn, rows)
        day_conn = day_store.connection(day_files.day_path(path, "2026-11-13"))
        while day_store.index_pending(day_conn, 1000):
            pass
        assert day_store.seal(conn, "2026-11-13")
        first = day_store.read_unmined_batch(conn, "2026-11-13", 0, 2000)
    day_store.close_thread_connections()
    assert len(first) == 2000 and [r[0] for r in first] == sorted(r[0] for r in first)
    assert (first[0][3], first[0][5]) == ("host0", "app0")

    day_file = day_files.day_path(path, "2026-11-13")
    setup = sqlite3.connect(day_file)
    try:
        with setup:
            setup.execute("DELETE FROM sqlite_stat1 WHERE tbl IN ('logs', 'apps', 'hosts')")
            setup.executemany("INSERT INTO sqlite_stat1 (tbl, idx, stat) VALUES (?, ?, ?)", _SEALED_DAY_STATS)
    finally:
        setup.close()
    day_conn = sqlite3.connect(day_file)  # statistics load when a connection opens
    try:
        for sql in (day_store._INDEX_PENDING_SQL, day_store._UNMINED_BATCH_SQL):
            plan = [r[3] for r in day_conn.execute("EXPLAIN QUERY PLAN " + sql, (1000, 2000))]
            assert plan[0].startswith("SEARCH logs USING INTEGER PRIMARY KEY"), plan
            assert not any("TEMP B-TREE" in step for step in plan), plan
    finally:
        day_conn.close()
