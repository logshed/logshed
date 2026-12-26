"""Tests for the pattern worker's buckets: re-mining after changes, prune, roll-up, baseline, cap and pause."""

import asyncio
import datetime
import sqlite3
import threading
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.day_files import KIND_DOCKER, KIND_SYSLOG
from app.core.migrations import run_migrations
from app.core.pattern_miner import DrainMiner
from app.core.security import SESSION_COOKIE_NAME, create_session_token, get_or_create_master_key, reset_crypto_cache
from app.main import create_app
from app.services import log_store, pattern_worker
from app.services.log_query import LogFilter
from app.services.pattern_novelty import new_pattern_ids
from app.services.pattern_worker import PatternWorker, baseline_complete_at, mine_pending_logs, slot_of
from tests.db_helpers import open_db, store_logs
from tests.wait_helpers import wait_until


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    reset_crypto_cache()
    db_file = tmp_path / "logs.db"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(tmp_path / ".secret_key"))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    run_migrations(db_file)
    get_or_create_master_key(tmp_path / ".secret_key")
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


def _iso(dt: datetime.datetime) -> str:
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _ago(**kwargs) -> str:
    return _iso(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(**kwargs))


def _row(message: str, ts: str, host: str = "nas", ip: str = "10.0.0.1", app: str = "nginx", **extra) -> dict:
    return {
        "timestamp": ts, "source_ip": ip, "source_alias": host, "app_name": app,
        "severity": 6, "message": message, "source_kind": KIND_SYSLOG, **extra,
    }


def _bucket_sums(conn) -> dict[tuple[str, str, str], int]:
    """(app, template, host) -> count over every bucket."""
    rows = conn.execute(
        """
        SELECT p.app_name, p.template, s.name, SUM(b.count)
        FROM log_pattern_buckets b JOIN log_patterns p ON p.id = b.pattern_id JOIN pattern_sources s ON s.id = b.source_id
        GROUP BY p.app_name, p.template, s.name
        """
    ).fetchall()
    return {(r[0], r[1], r[2]): int(r[3]) for r in rows}


def _totals(conn) -> dict[tuple[str, str], int]:
    rows = conn.execute("SELECT app_name, template, total_count FROM log_patterns WHERE total_count > 0").fetchall()
    return {(r[0], r[1]): int(r[2]) for r in rows}


def test_host_relabel_counts_again_and_keeps_first_seen(env: Path):
    ts = _ago(hours=1)
    store_logs(env, _row("Request 1 ok", ts), _row("Request 2 ok", ts), _row("Request 3 ok", ts, host="pve", ip="10.0.0.2"))
    assert mine_pending_logs(env) == 3
    with open_db(env) as conn:
        before = conn.execute(
            "SELECT lps.first_seen, lps.created_at FROM log_pattern_sources lps JOIN pattern_sources s ON s.id = lps.source_id"
            " WHERE s.name = 'nas'"
        ).fetchone()
        log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert _bucket_sums(conn) == {("nginx", "Request <*> ok", "nas-main"): 2, ("nginx", "Request <*> ok", "pve"): 1}
        assert _totals(conn) == {("nginx", "Request <*> ok"): 3}
        after = conn.execute(
            "SELECT lps.first_seen, lps.created_at FROM log_pattern_sources lps JOIN pattern_sources s ON s.id = lps.source_id"
            " WHERE s.name = 'nas-main'"
        ).fetchone()
        assert after == before
        assert conn.execute(
            "SELECT COUNT(*) FROM log_pattern_sources lps JOIN pattern_sources s ON s.id = lps.source_id WHERE s.name = 'nas'"
        ).fetchone()[0] == 0


def test_host_relabel_leaves_a_skipped_certificate_hosts_patterns(env: Path):
    """A host named by its certificate behind the address keeps its logs, so it keeps its per-host pattern rows too."""
    store_logs(env, _row("Request 1 ok", _ago(hours=3), host="bravo"), _row("Request 2 ok", _ago(hours=1), host="10.0.0.1"))
    mine_pending_logs(env)
    first_seen = (
        "SELECT lps.first_seen FROM log_pattern_sources lps JOIN pattern_sources s ON s.id = lps.source_id WHERE s.name = ?"
    )
    with open_db(env) as conn:
        address_first = conn.execute(first_seen, ("10.0.0.1",)).fetchone()
        log_store.relabel_host(conn, "10.0.0.1", "alpha", skip_names=["bravo"])
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert _bucket_sums(conn) == {("nginx", "Request <*> ok", "bravo"): 1, ("nginx", "Request <*> ok", "alpha"): 1}
        # alpha takes the address's first-seen time, not bravo's older one
        assert address_first is not None and conn.execute(first_seen, ("alpha",)).fetchone() == address_first


def test_local_docker_host_rename_keeps_first_seen(env: Path):
    """The local Docker host's rows keep no address in the patterns' host rows, so its old name is read from its logs."""
    ts = _ago(hours=1)
    docker = {"ip": "docker", "host": "unraid", "source_kind": KIND_DOCKER}
    store_logs(env, _row("Request 1 ok", ts, **docker), _row("Request 2 ok", ts, host="unraid", ip="10.0.0.3"))
    mine_pending_logs(env)
    first_seen = (
        "SELECT lps.first_seen, lps.created_at FROM log_pattern_sources lps JOIN pattern_sources s ON s.id = lps.source_id"
        " WHERE s.name = ? AND s.source_ip = ?"
    )
    with open_db(env) as conn:
        before = conn.execute(first_seen, ("unraid", "")).fetchone()
        log_store.relabel_host(conn, "docker", "tower")
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert conn.execute(first_seen, ("tower", "")).fetchone() == before
        assert conn.execute(first_seen, ("unraid", "")).fetchone() is None
        # A syslog host of the old name keeps its own
        assert conn.execute(first_seen, ("unraid", "10.0.0.3")).fetchone() is not None


def test_host_relabel_by_address_renames_rows_stored_under_a_reported_name(env: Path):
    """Rows from the address stored under a name other than the address follow the relabel."""
    ts = _ago(hours=1)
    store_logs(env, _row("Link up on port 3", ts, host="edge", ip="10.0.0.9", app="kernel"))
    mine_pending_logs(env)
    with open_db(env) as conn:
        log_store.relabel_host(conn, "10.0.0.9", "router")
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert _bucket_sums(conn) == {("kernel", "Link up on port <*>", "router"): 1}


def test_a_chunk_read_before_a_rename_is_counted_again_after_it(env: Path, monkeypatch):
    """The worker reads rows under the old name; the rename commits before the chunk writes."""
    ts = _ago(hours=1)
    store_logs(env, _row("Request 1 ok", ts), _row("Request 2 ok", ts))
    worker = PatternWorker(env, batch_size=100)
    renamer: list[threading.Thread] = []
    real_read = log_store.read_unmined_batch

    def read_then_rename(conn, day, after_id, limit):
        rows = real_read(conn, day, after_id, limit)
        if rows and not renamer:
            def rename():
                with open_db(env) as rconn:
                    log_store.relabel_host(rconn, "10.0.0.1", "nas-main", only_alias="nas")
            renamer.append(threading.Thread(target=rename))
            renamer[0].start()
            # Wait until the rename's file changes are done and it is waiting for the worker's lock
            for _ in range(200):
                if _relabelled(env):
                    break
                threading.Event().wait(0.01)
        return rows

    monkeypatch.setattr(log_store, "read_unmined_batch", read_then_rename)
    try:
        assert worker._mine_once_sync() == 2
        renamer[0].join(timeout=10)
        monkeypatch.setattr(log_store, "read_unmined_batch", real_read)
        while worker._mine_once_sync():
            pass
    finally:
        worker.close()
        pattern_worker.set_pattern_worker(None)
    with open_db(env) as conn:
        assert _bucket_sums(conn) == {("nginx", "Request <*> ok", "nas-main"): 2}
        assert _totals(conn) == {("nginx", "Request <*> ok"): 2}


def _relabelled(env: Path) -> bool:
    with open_db(env) as conn:
        _total, rows = log_store.search(conn, LogFilter(sources=("nas-main",)), fetch=10, count_limit=10)
    return len(rows) == 2


def test_docker_app_rename_moves_counts_and_warms_up_only_that_app(env: Path):
    ts = _ago(hours=1)
    store_logs(
        env,
        _row("Job 1 done", ts, host="docker", ip="docker", app="abc123", source_kind=KIND_DOCKER),
        _row("Job 2 done", ts, host="docker", ip="docker", app="abc123", source_kind=KIND_DOCKER),
    )
    mine_pending_logs(env)
    with open_db(env) as conn:
        baseline = baseline_complete_at(conn)
        assert baseline is not None
        log_store.relabel_docker_app(conn, "abc123", "web")
        # Other apps' novelty stays: the baseline is kept
        assert baseline_complete_at(conn) == baseline
        warm_up = conn.execute("SELECT first_created_at FROM pattern_apps WHERE app_name = 'web'").fetchone()[0]
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert _totals(conn) == {("web", "Job <*> done"): 2}
        assert {k[0] for k in _bucket_sums(conn)} == {"web"}
        web_id = conn.execute("SELECT id FROM log_patterns WHERE app_name = 'web'").fetchone()[0]
        created = conn.execute("SELECT created_at FROM log_patterns WHERE id = ?", (web_id,)).fetchone()[0]
        assert warm_up >= baseline and created >= warm_up
        # Made again under the new name during its fresh warm-up: not news
        assert new_pattern_ids(conn, [web_id]) == set()


def test_a_day_mined_again_does_not_hold_back_live_logs(env: Path):
    """Days reset by a rename are mined after the newest day file, not before it."""
    store_logs(env, *[_row(f"Request {i} ok", _ago(days=3)) for i in range(5)])
    mine_pending_logs(env)
    with open_db(env) as conn:
        log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
    store_logs(env, _row("Disk sda full", _ago(minutes=1), app="kernel"))
    with open_db(env) as conn:
        miner = DrainMiner()
        pattern_worker.hydrate_miner(conn, miner)
        assert pattern_worker.mine_pending_chunk(conn, miner, batch_size=1) == 1
        assert _totals(conn).get(("kernel", "Disk sda full")) == 1
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert _totals(conn) == {("nginx", "Request <*> ok"): 5, ("kernel", "Disk sda full"): 1}


def test_a_prune_while_days_are_mined_again_keeps_their_patterns(env: Path):
    """A pattern with no bucket only because its day waits to be mined again keeps its id."""
    store_logs(env, _row("Request 1 ok", _ago(hours=1)))
    mine_pending_logs(env)
    with open_db(env) as conn:
        pattern_id = conn.execute("SELECT id FROM log_patterns").fetchone()[0]
        log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
        log_store.prune(conn, _ago(days=30), lambda: None)
        assert conn.execute("SELECT id FROM log_patterns").fetchone()[0] == pattern_id
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert conn.execute("SELECT id, total_count FROM log_patterns").fetchall() == [(pattern_id, 1)]
        assert conn.execute("SELECT COUNT(*) FROM pattern_miner_info WHERE key = 'remine_pending'").fetchone()[0] == 0


def _hosts(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM pattern_sources")}


def _hosts_by_pattern(conn) -> dict[tuple[str, str], str]:
    """(app, host) -> when the app's pattern was first seen from the host."""
    return {
        (r[0], r[1]): r[2]
        for r in conn.execute(
            """
            SELECT p.app_name, s.name, ps.first_seen FROM log_pattern_sources ps
            JOIN log_patterns p ON p.id = ps.pattern_id JOIN pattern_sources s ON s.id = ps.source_id
            """
        )
    }


def _store_made_up_hosts(env: Path) -> None:
    """Five made-up hosts four days ago, in a pattern of their own and in one a real host still sends."""
    old = _ago(days=4)
    store_logs(
        env,
        *[_row(f"Request {i} ok", old, host=f"made-up-{i}") for i in range(5)],
        *[_row(f"Request {i} ok", old, host=f"made-up-{i}", app="gone") for i in range(5)],
        _row("Request 7 ok", old),
        _row("Request 8 ok", _ago(hours=1)),
        _row("Disk sda full", old, app="kernel"),
        _row("Disk sda full", _ago(hours=1), host="pve", app="kernel"),
    )
    mine_pending_logs(env)


def test_the_prune_forgets_hosts_with_no_log_left(env: Path):
    _store_made_up_hosts(env)
    with open_db(env) as conn:
        first_seen = _hosts_by_pattern(conn)
        source_id = conn.execute("SELECT id FROM pattern_sources WHERE name = 'nas'").fetchone()[0]
        log_store.prune(conn, _ago(days=2), lambda: None)
        assert _hosts(conn) == {"nas", "pve"}
        # nas goes from the pattern whose logs of it expired, and keeps its time where it is still seen
        assert _hosts_by_pattern(conn) == {k: first_seen[k] for k in [("nginx", "nas"), ("kernel", "pve")]}
        assert conn.execute("SELECT id FROM pattern_sources WHERE name = 'nas'").fetchone()[0] == source_id


def test_the_prune_leaves_no_host_when_every_log_expired(env: Path):
    _store_made_up_hosts(env)
    with open_db(env) as conn:
        log_store.prune(conn, _iso(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=2)), lambda: None)
        assert _hosts(conn) == set() and _hosts_by_pattern(conn) == {}


def test_a_prune_while_days_are_mined_again_keeps_their_hosts(env: Path):
    store_logs(env, _row("Request 1 ok", _ago(days=1)))
    mine_pending_logs(env)
    with open_db(env) as conn:
        first_seen = _hosts_by_pattern(conn)[("nginx", "nas")]
        log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
        log_store.prune(conn, _ago(days=30), lambda: None)
        assert _hosts_by_pattern(conn) == {("nginx", "nas-main"): first_seen}
    mine_pending_logs(env)
    with open_db(env) as conn:
        log_store.prune(conn, _ago(days=30), lambda: None)
        assert _hosts_by_pattern(conn) == {("nginx", "nas-main"): first_seen}
        assert _hosts(conn) == {"nas-main"}


def test_a_host_counted_without_a_first_seen_row_keeps_its_name(env: Path):
    """The counts are shown by host name, so a name one of them still points at stays."""
    store_logs(env, _row("Request 1 ok", _ago(hours=1)))
    mine_pending_logs(env)
    with open_db(env) as conn:
        conn.execute("DELETE FROM log_pattern_sources")
        conn.commit()
        _prune(conn)
        assert _hosts(conn) == {"nas"}


def test_other_writers_get_a_turn_while_hosts_are_forgotten(env: Path, monkeypatch):
    _store_made_up_hosts(env)
    monkeypatch.setattr(pattern_worker, "FORGET_BATCH", 2)
    rests = _write_at_each_rest(env, monkeypatch)
    with open_db(env) as conn:
        _prune(conn)
        assert _hosts(conn) == {"nas", "pve"}
    # The expired day, then 5 hosts off one pattern, 1 off the other and 5 names, at most 2 at a time
    assert len(rests) == 1 + 3 + 1 + 3


def test_a_host_seen_again_while_hosts_are_forgotten_is_kept(env: Path, monkeypatch):
    _store_made_up_hosts(env)
    monkeypatch.setattr(pattern_worker, "FORGET_BATCH", 1)
    rests: list[int] = []

    def mine_all_again(_started: float) -> None:
        rests.append(1)
        if len(rests) == 4:
            store_logs(env, *[_row(f"Request {i} ok", _ago(minutes=1), host=f"made-up-{i}") for i in range(5)])
            mine_pending_logs(env)

    monkeypatch.setattr(pattern_worker, "_rest_after", mine_all_again)
    with open_db(env) as conn:
        _prune(conn)
        assert _hosts(conn) == {"nas", "pve", *(f"made-up-{i}" for i in range(5))}
        assert {h for _app, _template, h in _bucket_sums(conn)} == _hosts(conn)


class _Stopped(BaseException):
    """LogShed stops here: what was committed before it is all that is left."""


# host -> count after _store_four_days and a rename of nas to nas-main
RENAMED = {
    ("nginx", "Request <*> ok", "nas-main"): 10,
    ("nginx", "Request <*> ok", "pve"): 4,
    ("kernel", "Disk sda full", "nas-main"): 4,
}


def _stop_at_rest(monkeypatch, rest: int) -> None:
    """The rest-th rest between steps (from 1) does not return."""
    rests = []

    def stop(_started: float) -> None:
        rests.append(1)
        if len(rests) == rest:
            raise _Stopped

    monkeypatch.setattr(pattern_worker, "_rest_after", stop)


def _store_four_days(env: Path) -> None:
    for days in range(4):
        ts = _ago(days=days)
        store_logs(
            env,
            *[_row(f"Request {i} ok", ts) for i in range(days + 1)],
            _row("Request 9 ok", ts, host="pve", ip="10.0.0.2"),
            _row("Disk sda full", ts, app="kernel"),
        )
    mine_pending_logs(env)


def _count_with_worker(env: Path) -> None:
    """What a worker started now does until it has caught up."""
    worker = PatternWorker(env, batch_size=3)
    try:
        while worker._mine_once_sync() or worker._resets_left:
            pass
    finally:
        worker.close()
        pattern_worker.set_pattern_worker(None)


def _day_counts(conn) -> dict[int, dict[str, int]]:
    """day -> host -> count over the day's buckets."""
    days: dict[int, dict[str, int]] = {}
    for day, host, count in conn.execute(
        "SELECT b.day, s.name, SUM(b.count) FROM log_pattern_buckets b JOIN pattern_sources s ON s.id = b.source_id"
        " GROUP BY b.day, s.name"
    ):
        days.setdefault(day, {})[host] = count
    return days


@pytest.mark.parametrize("rest", [0, 1, 2, 3])
def test_a_rename_stopped_after_any_step_is_finished_after_a_restart(env: Path, monkeypatch, rest: int):
    """Each day is untouched or due to be mined again, and the counts end as if nothing had stopped."""
    _store_four_days(env)
    with open_db(env) as conn:
        before = _day_counts(conn)
        ids = sorted(conn.execute("SELECT id, app_name FROM log_patterns").fetchall())
        with monkeypatch.context() as patch:
            if rest:
                _stop_at_rest(patch, rest)
            else:
                # Stopped once the days are noted, before the first is reset
                patch.setattr(pattern_worker, "_reset_next_day", lambda _conn: (_ for _ in ()).throw(_Stopped()))
            with pytest.raises(_Stopped):
                log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
        mined_to = {
            pattern_worker.day_number(day): last
            for day, last in conn.execute("SELECT day, last_mined_id FROM pattern_miner_state")
        }
        counts = _day_counts(conn)
        reset = sorted(day for day, last in mined_to.items() if last == 0)
        assert reset == sorted(before)[len(before) - rest:]
        assert counts == {day: hosts for day, hosts in before.items() if day not in reset}
        # The totals always match the buckets, and a prune meanwhile keeps every pattern
        assert sum(_totals(conn).values()) == sum(_bucket_sums(conn).values())
        log_store.prune(conn, _ago(days=30), lambda: None)
        assert sorted(conn.execute("SELECT id, app_name FROM log_patterns").fetchall()) == ids

    _count_with_worker(env)
    with open_db(env) as conn:
        assert _bucket_sums(conn) == RENAMED
        assert _totals(conn) == {("nginx", "Request <*> ok"): 14, ("kernel", "Disk sda full"): 4}
        assert sorted(conn.execute("SELECT id, app_name FROM log_patterns").fetchall()) == ids
        assert conn.execute("SELECT key FROM pattern_miner_info").fetchall() == [("baseline_complete_at",)]


@pytest.mark.asyncio
async def test_a_started_worker_resets_the_days_left_without_waiting_for_its_poll(env: Path, monkeypatch):
    _store_four_days(env)
    with open_db(env) as conn:
        with monkeypatch.context() as patch:
            _stop_at_rest(patch, 1)
            with pytest.raises(_Stopped):
                pattern_worker.remine_days(conn, [r[0] for r in conn.execute("SELECT day FROM pattern_miner_state")])
    worker = PatternWorker(env, poll_interval=60, ingest_waiting=lambda: 0)
    task = asyncio.create_task(worker.run())
    try:
        def all_reset() -> bool:
            with open_db(env) as conn:
                return conn.execute("SELECT 1 FROM pattern_miner_info WHERE key = 'remine_reset_days'").fetchone() is None

        await wait_until(all_reset)
    finally:
        await worker.stop()
        await task
    _count_with_worker(env)
    with open_db(env) as conn:
        assert _totals(conn) == {("nginx", "Request <*> ok"): 14, ("kernel", "Disk sda full"): 4}


def test_a_rename_finishes_when_the_database_stays_locked_and_the_worker_counts_later(env: Path, monkeypatch, caplog):
    _store_four_days(env)
    worker = PatternWorker(env, batch_size=3)
    try:
        with open_db(env) as conn, open_db(env) as other:
            conn.execute("PRAGMA busy_timeout = 0")
            monkeypatch.setattr(pattern_worker, "_rest_after", lambda _started: other.execute("BEGIN IMMEDIATE"))
            # Returns: the caller goes on to the host's other addresses
            assert log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas") == 14
            assert "the pattern worker carries on" in caplog.text
            assert len(pattern_worker.days_to_reset(conn)) == 3
            # The worker fails while the lock lasts, and changes nothing
            worker._get_connection().execute("PRAGMA busy_timeout = 0")
            with pytest.raises(sqlite3.OperationalError):
                worker._mine_once_sync()
            other.rollback()
            assert len(pattern_worker.days_to_reset(conn)) == 3
        while worker._mine_once_sync() or worker._resets_left:
            pass
    finally:
        worker.close()
        pattern_worker.set_pattern_worker(None)
    with open_db(env) as conn:
        assert _bucket_sums(conn) == RENAMED


def test_a_reset_that_fails_half_way_changes_nothing(env: Path, monkeypatch):
    _store_four_days(env)

    def fail(*_args):
        raise sqlite3.OperationalError("disk I/O error")

    with open_db(env) as conn:
        totals, buckets = _totals(conn), _day_counts(conn)
        with monkeypatch.context() as patch:
            patch.setattr(pattern_worker, "_delete_day_buckets", fail)
            log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
        assert (_totals(conn), _day_counts(conn)) == (totals, buckets)
        assert len(pattern_worker.days_to_reset(conn)) == 4
        # Mining alone does not call the days done
        miner = DrainMiner()
        pattern_worker.hydrate_miner(conn, miner)
        assert pattern_worker.mine_pending_chunk(conn, miner) == 0
        assert conn.execute("SELECT 1 FROM pattern_miner_info WHERE key = 'remine_pending'").fetchone()
    _count_with_worker(env)
    with open_db(env) as conn:
        assert _bucket_sums(conn) == RENAMED


def test_a_worker_and_new_logs_beside_two_renames_count_every_log_once(env: Path):
    _store_four_days(env)
    worker = PatternWorker(env, batch_size=2)
    failures: list[BaseException] = []

    def rename():
        try:
            with open_db(env) as conn:
                log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
                log_store.relabel_host(conn, "10.0.0.2", "pve-main", only_alias="pve")
        except BaseException as exc:
            failures.append(exc)

    renamer = threading.Thread(target=rename)
    renamer.start()
    added = 0
    try:
        while renamer.is_alive():
            if added < 20:
                store_logs(env, _row(f"Request {added} ok", _ago(minutes=1), host="web", ip="10.0.0.3"))
                added += 1
            worker._mine_once_sync()
        while worker._mine_once_sync() or worker._resets_left:
            pass
    finally:
        renamer.join()
        worker.close()
        pattern_worker.set_pattern_worker(None)
    assert failures == [] and added > 0
    with open_db(env) as conn:
        assert _bucket_sums(conn) == {
            ("nginx", "Request <*> ok", "nas-main"): 10,
            ("nginx", "Request <*> ok", "pve-main"): 4,
            ("kernel", "Disk sda full", "nas-main"): 4,
            ("nginx", "Request <*> ok", "web"): added,
        }
        assert _totals(conn) == {("nginx", "Request <*> ok"): 14 + added, ("kernel", "Disk sda full"): 4}


def test_everything_deleted_while_days_wait_to_be_reset_leaves_no_counts(env: Path, monkeypatch):
    _store_four_days(env)
    with open_db(env) as conn:
        monkeypatch.setattr(pattern_worker, "_rest_after", lambda _started: pattern_worker.clear_all_patterns(conn))
        pattern_worker.remine_days(conn, [r[0] for r in conn.execute("SELECT day FROM pattern_miner_state")])
        assert conn.execute("SELECT (SELECT COUNT(*) FROM log_patterns), (SELECT COUNT(*) FROM pattern_miner_info)").fetchone() == (0, 0)


def test_the_rest_after_a_step_is_as_long_as_the_step(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(pattern_worker.time, "sleep", slept.append)
    pattern_worker._rest_after(pattern_worker.time.monotonic() - 3)
    pattern_worker._rest_after(pattern_worker.time.monotonic())
    assert slept[0] >= 3 and slept[1] >= 0.01


def _write_at_each_rest(env: Path, monkeypatch) -> list[int]:
    """Another connection that does not wait for a lock writes at every rest; returns the rests so far."""
    rests: list[int] = []

    def write(_started: float) -> None:
        with open_db(env) as other:
            other.execute("PRAGMA busy_timeout = 0")
            other.execute("INSERT INTO reported_hosts (name, source_ip, last_seen_us) VALUES (?, 'x', 0)", (f"h{len(rests)}",))
            other.commit()
        assert not pattern_worker._pattern_write_lock.locked()
        rests.append(1)

    monkeypatch.setattr(pattern_worker, "_rest_after", write)
    return rests


def test_other_writers_get_a_turn_between_the_days_of_a_rename(env: Path, monkeypatch):
    _store_four_days(env)
    rests = _write_at_each_rest(env, monkeypatch)
    with open_db(env) as conn:
        log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
    assert len(rests) == 3


def _bucket_scans(conn, run) -> list[str]:
    """The steps in the query plans of what run() executes that read every row of log_pattern_buckets."""
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        run()
    finally:
        conn.set_trace_callback(None)
    assert any("DELETE FROM log_pattern_buckets" in sql for sql in statements)
    return [
        f"{step[3]}: {sql}"
        for sql in statements
        if "log_pattern_buckets" in sql and not sql.startswith("--")
        for step in conn.execute(f"EXPLAIN QUERY PLAN {sql}")
        if step[3].startswith(("SCAN b", "SCAN log_pattern_buckets"))
    ]


def test_mining_days_again_never_reads_the_whole_bucket_table(env: Path):
    _store_four_days(env)
    with open_db(env) as conn:
        days = [r[0] for r in conn.execute("SELECT day FROM pattern_miner_state")]
        assert _bucket_scans(conn, lambda: pattern_worker.remine_days(conn, days)) == []


def _prune(conn) -> None:
    log_store.prune(conn, _ago(days=2), lambda: None)


def test_the_prune_never_reads_the_whole_bucket_table(env: Path):
    _store_four_days(env)
    with open_db(env) as conn:
        assert _bucket_scans(conn, lambda: _prune(conn)) == []


def test_other_writers_get_a_turn_between_the_days_of_a_prune(env: Path, monkeypatch):
    _store_four_days(env)
    rests = _write_at_each_rest(env, monkeypatch)
    with open_db(env) as conn:
        _prune(conn)
    # One day expired, one folded into hours
    assert len(rests) == 2


@pytest.mark.parametrize("rest", [1, 2])
def test_a_prune_stopped_after_any_day_is_finished_by_the_next(env: Path, monkeypatch, rest: int):
    _store_four_days(env)
    store_logs(env, _row("Backup 1 complete", _ago(days=3), app="backup"))
    mine_pending_logs(env)
    with open_db(env) as conn:
        with monkeypatch.context() as patch:
            _stop_at_rest(patch, rest)
            with pytest.raises(_Stopped):
                _prune(conn)
        _prune(conn)
        assert _bucket_sums(conn) == {
            ("nginx", "Request <*> ok", "nas"): 6,
            ("nginx", "Request <*> ok", "pve"): 3,
            ("kernel", "Disk sda full", "nas"): 3,
        }
        assert {r[0] for r in conn.execute("SELECT app_name FROM log_patterns")} == {"nginx", "kernel"}
        assert [r[0] for r in conn.execute("SELECT hourly FROM pattern_miner_state ORDER BY day")] == [1, 0, 0]


def test_scoped_delete_counts_again(env: Path):
    ts = _ago(hours=1)
    ids = store_logs(env, _row("Request 1 ok", ts), _row("Request 2 ok", ts), _row("Disk sda full", ts, app="kernel"))
    mine_pending_logs(env)
    with open_db(env) as conn:
        log_store.delete(conn, LogFilter(log_ids=(ids[0],)), 1000, lambda: None)
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert _totals(conn) == {("nginx", "Request <*> ok"): 1, ("kernel", "Disk sda full"): 1}
        assert sum(_bucket_sums(conn).values()) == 2


def _noted_days(conn) -> list[str]:
    return pattern_worker._load_days(conn, pattern_worker.CHANGING_DAYS_KEY)


def test_a_delete_killed_part_way_is_counted_again_after_a_restart(env: Path, monkeypatch):
    _store_four_days(env)
    batches: list[int] = []

    def killed_after_five_batches() -> None:
        batches.append(1)
        if len(batches) == 5:
            raise _Stopped

    with open_db(env) as conn:
        with monkeypatch.context() as patch:
            # A killed process does not get to have the days mined again
            patch.setattr(log_store, "_remine", lambda *args, **kwargs: None)
            with pytest.raises(_Stopped):
                log_store.delete(conn, LogFilter.parse(apps=["nginx"]), 1, killed_after_five_batches)
        assert _totals(conn) == {("nginx", "Request <*> ok"): 14, ("kernel", "Disk sda full"): 4}
    _count_with_worker(env)
    with open_db(env) as conn:
        assert _totals(conn) == {("nginx", "Request <*> ok"): 9, ("kernel", "Disk sda full"): 4}
        assert sum(_bucket_sums(conn).values()) == 13
        assert _noted_days(conn) == []


def test_the_worker_leaves_the_days_of_a_running_delete_until_it_ends(env: Path):
    _store_four_days(env)
    noted: list[list[str]] = []

    def worker_passes() -> None:
        _count_with_worker(env)
        with open_db(env) as other:
            assert pattern_worker.days_to_reset(other) == []
            noted.append(_noted_days(other))

    with open_db(env) as conn:
        days = [r[0] for r in conn.execute("SELECT day FROM pattern_miner_state ORDER BY day")]
        log_store.delete(conn, LogFilter.parse(apps=["nginx"]), 100, worker_passes)
        # Each day is noted when its first log goes, newest first
        assert noted == [days[-1:], days[-2:], days[-3:], days]
        assert _noted_days(conn) == []
    _count_with_worker(env)
    with open_db(env) as conn:
        assert _totals(conn) == {("kernel", "Disk sda full"): 4}


def test_a_day_stays_noted_while_another_delete_still_changes_it(env: Path):
    _store_four_days(env)
    with open_db(env) as conn, open_db(env) as other:
        today = max(r[0] for r in conn.execute("SELECT day FROM pattern_miner_state"))
        with pattern_worker.noting_changed_days(conn) as note:
            note(today)
            log_store.delete(other, LogFilter.parse(apps=["kernel"]), 100, lambda: None)
            assert _noted_days(conn) == [today]
        assert _noted_days(conn) == []


def _fail_to_remine(*args, **kwargs) -> None:
    raise sqlite3.OperationalError("database is locked")


def test_repeating_a_delete_that_failed_at_the_end_still_corrects_the_counts(env: Path, monkeypatch):
    ids = store_logs(env, *[_row(f"Request {i} ok", _ago(hours=1)) for i in range(4)])
    mine_pending_logs(env)
    # From the middle, so the repeated delete still looks for them in the file
    gone = LogFilter(log_ids=tuple(ids[1:3]))
    with open_db(env) as conn:
        with monkeypatch.context() as patch:
            patch.setattr(log_store, "_remine", _fail_to_remine)
            with pytest.raises(sqlite3.OperationalError):
                log_store.delete(conn, gone, 100, lambda: None)
        assert log_store.delete(conn, gone, 100, lambda: None) == 0
    _count_with_worker(env)
    with open_db(env) as conn:
        assert _totals(conn) == {("nginx", "Request <*> ok"): 2}
        assert _noted_days(conn) == []


def test_a_delete_that_fails_beside_another_is_still_counted_again(env: Path, monkeypatch):
    ids = store_logs(env, *[_row(f"Request {i} ok", _ago(hours=1)) for i in range(4)])
    mine_pending_logs(env)
    with open_db(env) as conn, open_db(env) as other:
        today = conn.execute("SELECT day FROM pattern_miner_state").fetchone()[0]
        with pattern_worker.noting_changed_days(other) as note:
            note(today)
            with monkeypatch.context() as patch:
                patch.setattr(log_store, "_remine", _fail_to_remine)
                with pytest.raises(sqlite3.OperationalError):
                    log_store.delete(conn, LogFilter(log_ids=tuple(ids[:3])), 100, lambda: None)
    _count_with_worker(env)
    with open_db(env) as conn:
        assert _totals(conn) == {("nginx", "Request <*> ok"): 1}
        assert _noted_days(conn) == []
    # Only this day: a test of an interrupted delete may have left another in this process
    assert today not in pattern_worker._unfinished_days


def test_a_delete_that_matches_nothing_notes_no_day(env: Path, monkeypatch):
    _store_four_days(env)
    monkeypatch.setattr(pattern_worker, "_save_days", lambda *args: pytest.fail("a day was noted"))
    with open_db(env) as conn:
        assert log_store.delete(conn, LogFilter.parse(apps=["none"]), 100, lambda: None) == 0


def test_buckets_are_pruned_with_their_day_file_not_by_event_time(env: Path):
    """A line whose own time is old (a clock in 1970) keeps its counts while its day file is kept."""
    now = _ago(hours=1)
    store_logs(
        env,
        _row("Clock reset happened", "1970-01-01T00:00:05Z", received_at=now),
        _row("Backup 1 complete", _ago(days=4), app="backup"),
    )
    mine_pending_logs(env)
    with open_db(env) as conn:
        log_store.prune(conn, _ago(days=2), lambda: None)
        assert _totals(conn) == {("nginx", "Clock reset happened"): 1}
        assert conn.execute("SELECT COUNT(*) FROM pattern_miner_state").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_rollup_folds_old_days_into_hours_and_keeps_the_sums(env: Path, client: AsyncClient):
    day = datetime.datetime.now(datetime.timezone.utc).replace(hour=10, minute=0, second=0, microsecond=0) - datetime.timedelta(days=3)
    store_logs(env, *[
        _row(f"Request {i} ok", _iso(day + datetime.timedelta(minutes=minute)))
        for i, minute in enumerate((1, 16, 31, 46, 61))
    ])
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert conn.execute("SELECT COUNT(DISTINCT slot) FROM log_pattern_buckets").fetchone()[0] == 5
        log_store.prune(conn, _ago(days=30), lambda: None)
        slots = [r[0] for r in conn.execute("SELECT slot FROM log_pattern_buckets ORDER BY slot")]
        assert [s % 4 for s in slots] == [0, 0]
        assert sum(_bucket_sums(conn).values()) == 5
        assert conn.execute("SELECT hourly FROM pattern_miner_state").fetchone()[0] == 1

    # A from time inside an hour of an hourly day counts that whole hour
    res = await client.get("/api/patterns", params={"from": _iso(day + datetime.timedelta(minutes=20))})
    assert res.json()["total_logs"] == 5
    # Mined again (after a rename), the day stays hourly
    with open_db(env) as conn:
        log_store.relabel_host(conn, "10.0.0.1", "nas-main", only_alias="nas")
    mine_pending_logs(env)
    with open_db(env) as conn:
        slots = [r[0] for r in conn.execute("SELECT slot FROM log_pattern_buckets ORDER BY slot")]
        assert [s % 4 for s in slots] == [0, 0]


@pytest.mark.asyncio
async def test_recent_counts_use_quarter_hours(env: Path, client: AsyncClient):
    """A 15-minute window on a recent day does not count the rest of its hour."""
    now = datetime.datetime.now(datetime.timezone.utc)
    store_logs(env, _row("Request 1 ok", _iso(now - datetime.timedelta(minutes=50))), _row("Request 2 ok", _iso(now)))
    mine_pending_logs(env)
    res = await client.get("/api/patterns", params={"from": _iso(now - datetime.timedelta(minutes=15))})
    assert res.json()["total_logs"] == 1


@pytest.mark.asyncio
async def test_a_host_filter_by_address_matches_syslog_rows(env: Path, client: AsyncClient):
    """The address of a syslog row finds its patterns, as in Logs."""
    store_logs(env, _row("Request 1 ok", _ago(hours=1), host="edge", ip="10.0.0.9"))
    mine_pending_logs(env)
    res = await client.get("/api/patterns", params={"source": ["10.0.0.9"]})
    assert res.json()["total_logs"] == 1
    assert res.json()["patterns"][0]["hosts"] == ["edge"]


def test_baseline_is_set_after_the_backfill_and_cleared_by_a_full_delete(env: Path):
    store_logs(env, _row("Request 1 ok", _ago(hours=1)))
    with open_db(env) as conn:
        assert baseline_complete_at(conn) is None
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert baseline_complete_at(conn) is not None
        log_store.delete_everything(conn, 1000, lambda: None)
        assert baseline_complete_at(conn) is None
        for table in ("log_patterns", "log_pattern_buckets", "log_pattern_sources", "pattern_sources", "pattern_miner_state"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_cap_counts_only_recently_seen_patterns():
    miner = DrainMiner(cap_per_app=2)
    old = 1_000_000.0
    miner.match_or_create("app", "alpha one", seen_s=old)
    miner.match_or_create("app", "beta two three", seen_s=old)
    # Both seen within the last 7 days: a third goes to overflow
    over, _created, _changed = miner.match_or_create("app", "gamma four five six", seen_s=old + 3600)
    assert over.is_overflow
    # Eight days on, the two are no longer recent: a new pattern is made (after the next recount)
    miner.recounted_at.clear()
    node, created, _changed = miner.match_or_create("app", "delta seven eight nine ten", seen_s=old + 8 * 86400)
    assert created and not node.is_overflow
    # The old patterns stay, with their ids
    assert len([n for n in miner.by_id.values() if not n.is_overflow]) == 3


@pytest.mark.asyncio
async def test_pause_mining_cancelled_while_waiting_does_not_stay_paused(env: Path):
    worker = PatternWorker(env)
    try:
        await worker._mine_lock.acquire()
        pause = asyncio.create_task(worker.pause_mining())
        await asyncio.sleep(0.01)
        pause.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pause
        worker._mine_lock.release()
        assert worker._pause_count == 0
        assert worker._paused is False
    finally:
        await worker.stop()
        pattern_worker.set_pattern_worker(None)


def test_slot_of_is_quarter_hours_since_1970():
    assert slot_of(0) == 0
    assert slot_of(900 * 1_000_000) == 1
    assert slot_of(-1) == -1


def _schema_tables(sql: str) -> set[str]:
    import re
    return set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", sql))


def test_backup_without_logs_leaves_every_pattern_table_out():
    """The list of left-out tables follows the schema, so a new pattern table cannot slip into settings backups."""
    from app.core import backup as db_backup
    from app.core.migrations import LOG_PATTERNS_SCHEMA

    assert _schema_tables(LOG_PATTERNS_SCHEMA) - {"severity_rules"} == set(db_backup.PATTERN_TABLES)


def test_settings_backup_holds_no_patterns_and_a_restore_starts_them_again(env: Path, capsys):
    """A backup without logs leaves the patterns out; after its restore there is no baseline and nothing to mine."""
    from app import cli
    from app.core import backup as db_backup
    from app.core.migrations import MIGRATIONS

    store_logs(env, _row("Request 1 ok", _ago(hours=1)))
    mine_pending_logs(env)
    with open_db(env) as conn:
        assert baseline_complete_at(conn) is not None
    result = db_backup.create_backup(env, kind=db_backup.scheduled_kind(), schema_version=MIGRATIONS[-1][0],
                                     method=db_backup.METHOD_WITHOUT_LOGS)
    assert cli.restore_database(str(result.path), str(env)) == 0
    with open_db(env) as conn:
        for table in db_backup.PATTERN_TABLES:
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table
        assert baseline_complete_at(conn) is None
    assert mine_pending_logs(env) == 0


def test_backup_with_logs_keeps_the_patterns_that_count_them(env: Path):
    """A backup with its day files keeps the patterns, and mining after its restore adds nothing."""
    from app import cli
    from app.core import backup as db_backup
    from app.core.migrations import MIGRATIONS

    ts = _ago(hours=1)
    store_logs(env, _row("Request 1 ok", ts), _row("Request 2 ok", ts), _row("Disk sda full", ts, app="kernel"))
    mine_pending_logs(env)
    with open_db(env) as conn:
        before = (_totals(conn), _bucket_sums(conn))
    result = db_backup.create_backup(env, kind=db_backup.manual_kind(), schema_version=MIGRATIONS[-1][0],
                                     method=db_backup.METHOD_VACUUM_INTO, day_files=True)
    assert cli.restore_database(str(result.path), str(env)) == 0
    assert mine_pending_logs(env) == 0
    with open_db(env) as conn:
        assert (_totals(conn), _bucket_sums(conn)) == before
        assert baseline_complete_at(conn) is not None


@pytest.mark.asyncio
async def test_backlog_waits_while_ingest_has_logs_waiting(env: Path, monkeypatch):
    """Between backlog chunks the worker waits for the ingest queue to empty, up to a ceiling."""
    monkeypatch.setattr(pattern_worker, "INGEST_WAIT_STEP_SECONDS", 0.001)
    waiting = [3, 2, 1, 0]
    worker = PatternWorker(env, ingest_waiting=lambda: waiting.pop(0) if waiting else 0)
    try:
        await worker._wait_for_ingest()
        assert waiting == []
        # Steady ingest: the wait ends at the ceiling
        monkeypatch.setattr(pattern_worker, "INGEST_WAIT_MAX_SECONDS", 0.01)
        busy = PatternWorker(env, ingest_waiting=lambda: 5)
        started = asyncio.get_running_loop().time()
        await busy._wait_for_ingest()
        assert asyncio.get_running_loop().time() - started < 1
        busy.close()
    finally:
        worker.close()
        pattern_worker.set_pattern_worker(None)


def test_a_cross_length_merge_updates_the_stored_pattern_in_place(env: Path):
    line = "[Info] DownloadService: Report for {} sent to SABnzbd from indexer NZBgeek. {}.1080p-GRP"
    ts = _ago(hours=1)
    store_logs(env, _row(line.format("Heat (1995)", "Heat.1995"), ts, app="radarr"))
    assert mine_pending_logs(env) == 1
    with open_db(env) as conn:
        (pid,) = conn.execute("SELECT id FROM log_patterns WHERE app_name = 'radarr'").fetchone()
    store_logs(
        env,
        _row(line.format("The Dark Knight (2008)", "The.Dark.Knight.2008"), ts, app="radarr"),
        _row(line.format("The Lord of the Rings (2001)", "LotR.2001"), ts, app="radarr"),
    )
    assert mine_pending_logs(env) == 2
    template = "[Info] DownloadService: Report for <**> <*> sent to SABnzbd from indexer NZBgeek. <*>"
    with open_db(env) as conn:
        rows = conn.execute("SELECT id, template, total_count FROM log_patterns WHERE app_name = 'radarr'").fetchall()
        assert rows == [(pid, template, 3)]
        assert _bucket_sums(conn) == {("radarr", template, "nas"): 3}


SECRET = "zqxleaktoken"


def _delete_log(db: Path, log_id: int) -> None:
    with open_db(db) as conn:
        assert log_store.delete(conn, LogFilter(log_ids=(log_id,)), 1000, lambda: None) == 1


def _samples(db: Path) -> dict[str, str]:
    with open_db(db) as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT template, sample_message FROM log_patterns")}


def _main_files_holding(db: Path, text: str) -> list[str]:
    """logs.db and its WAL, those whose raw bytes hold this text."""
    return [p.name for p in (db, Path(f"{db}-wal")) if p.exists() and text.encode() in p.read_bytes()]


def _clean(db: Path) -> None:
    with open_db(db) as conn:
        log_store.remove_deleted_text(conn, lambda: None)


@pytest.mark.asyncio
async def test_a_deleted_log_is_no_longer_its_patterns_sample(env: Path, client: AsyncClient):
    ts = _ago(hours=1)
    ids = store_logs(
        env, _row(f"login by {SECRET}1 accepted", ts), *[_row(f"login by user{i} accepted", ts) for i in range(50)]
    )
    mine_pending_logs(env)
    assert _samples(env) == {"login by <*> accepted": f"login by {SECRET}1 accepted"}
    _delete_log(env, ids[0])
    # Cleared with the delete, before the day is mined again
    assert _samples(env) == {"login by <*> accepted": ""}
    assert (await client.get("/api/patterns")).status_code == 200
    _clean(env)
    assert _main_files_holding(env, SECRET) == []
    mine_pending_logs(env)
    assert _samples(env) == {"login by <*> accepted": "login by user0 accepted"}
    assert SECRET not in (await client.get("/api/patterns")).text


def test_a_pattern_whose_only_log_is_deleted_goes_with_its_template(env: Path):
    """The template of a single log is its text, so clearing the sample would not be enough."""
    ts = _ago(hours=1)
    ids = store_logs(env, _row(f"rare {SECRET} broke", ts, app="kernel"), *[_row(f"Request {i} ok", ts) for i in range(5)])
    mine_pending_logs(env)
    assert f"rare {SECRET} broke" in _samples(env)
    _delete_log(env, ids[0])
    _clean(env)
    mine_pending_logs(env)
    assert _samples(env) == {"Request <*> ok": "Request 0 ok"}
    assert _main_files_holding(env, SECRET) == []


def test_a_worker_goes_on_mining_after_a_deleted_pattern_went(env: Path):
    """Its in-memory tree must forget the pattern too, or the next such line is counted for a missing row."""
    ts = _ago(hours=1)
    ids = store_logs(env, _row("rare thing broke", ts, app="kernel"), _row("Request 1 ok", ts))
    worker = PatternWorker(env)
    try:
        while worker._mine_once_sync():
            pass
        _delete_log(env, ids[0])
        while worker._mine_once_sync():
            pass
        assert "rare thing broke" not in _samples(env)
        store_logs(env, _row("rare thing broke", ts, app="kernel"))
        while worker._mine_once_sync():
            pass
        with open_db(env) as conn:
            assert _totals(conn) == {("nginx", "Request <*> ok"): 1, ("kernel", "rare thing broke"): 1}
    finally:
        worker.close()


def test_steady_ingest_does_not_keep_a_deleted_pattern_or_hold_back_an_older_day(env: Path):
    """On a busy server every pass finds new logs: the older day is still mined, and the pattern goes."""
    yesterday = _ago(hours=24)
    ids = store_logs(env, _row(f"rare {SECRET} broke", yesterday, app="kernel"), _row("Older 1 ok", yesterday, app="old"))
    worker = PatternWorker(env, batch_size=50)

    def pass_with_new_log(i: int) -> None:
        store_logs(env, _row(f"Request {i} ok", _ago()))
        assert worker._mine_once_sync() > 0

    try:
        for i in range(3):
            pass_with_new_log(i)
        assert f"rare {SECRET} broke" in _samples(env)
        _delete_log(env, ids[0])
        for i in range(3, 9):
            pass_with_new_log(i)
        assert _samples(env) == {"Request <*> ok": "Request 0 ok", "Older <*> ok": "Older 1 ok"}
        assert _main_files_holding(env, SECRET) == []
    finally:
        worker.close()


def test_the_worker_empties_the_wal_once_a_reader_lets_go(env: Path, monkeypatch):
    monkeypatch.setattr(pattern_worker, "WAL_RETRY_SECONDS", 0)
    ids = store_logs(env, _row(f"rare {SECRET} broke", _ago(hours=1), app="kernel"), _row("Request 1 ok", _ago(hours=1)))
    worker = PatternWorker(env)
    try:
        while worker._mine_once_sync():
            pass
        _delete_log(env, ids[0])
        with open_db(env) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT COUNT(*) FROM log_patterns").fetchone()
            while worker._mine_once_sync():
                pass
            assert _main_files_holding(env, SECRET) != []
            reader.rollback()
        worker._mine_once_sync()
        assert _main_files_holding(env, SECRET) == []
    finally:
        worker.close()


def test_a_delete_of_everything_that_stops_part_way_leaves_no_sample(env: Path):
    store_logs(env, _row(f"rare {SECRET} broke", _ago(hours=1)))
    mine_pending_logs(env)

    def stop() -> None:
        raise sqlite3.OperationalError("database is locked")

    with open_db(env) as conn, pytest.raises(sqlite3.OperationalError):
        log_store.delete_everything(conn, 1000, stop)
    assert _samples(env) == {}


def test_deleting_another_log_keeps_the_sample(env: Path):
    ts = _ago(hours=1)
    ids = store_logs(env, *[_row(f"Request {i} ok", ts) for i in range(5)])
    mine_pending_logs(env)
    _delete_log(env, ids[3])
    assert _samples(env) == {"Request <*> ok": "Request 0 ok"}
    mine_pending_logs(env)
    assert _samples(env) == {"Request <*> ok": "Request 0 ok"}


@pytest.mark.parametrize("message", ["x" * 700 + SECRET, "caf\u00e9 \U0001f600 " * 60, "before\x00after " + SECRET])
def test_a_long_or_odd_sample_is_recognized(env: Path, message: str):
    ids = store_logs(env, _row(message, _ago(hours=1)))
    mine_pending_logs(env)
    assert list(_samples(env).values()) != [""]
    _delete_log(env, ids[0])
    assert list(_samples(env).values()) == [""]


def test_a_chunk_being_mined_cannot_bring_a_deleted_sample_back(env: Path, monkeypatch):
    """The delete waits for the chunk that read the log, then clears the sample that chunk stored."""
    ids = store_logs(env, _row(f"rare {SECRET} broke", _ago(hours=1)))
    reading, go_on = threading.Event(), threading.Event()
    real_read = log_store.read_unmined_batch

    def slow_read(*args):
        rows = real_read(*args)
        reading.set()
        go_on.wait(10)
        return rows

    worker = PatternWorker(env)
    monkeypatch.setattr(log_store, "read_unmined_batch", slow_read)
    mining = threading.Thread(target=worker._mine_once_sync)
    deleting = threading.Thread(target=_delete_log, args=(env, ids[0]))
    try:
        mining.start()
        assert reading.wait(10)
        deleting.start()
        deleting.join(0.2)
        assert deleting.is_alive()
        go_on.set()
        mining.join(10)
        deleting.join(10)
    finally:
        go_on.set()
        worker.close()
    assert list(_samples(env).values()) in ([], [""])


def test_an_empty_sample_is_left_out_of_a_prompt_and_narrows_no_search(env: Path):
    from app.api.logs import _prefilter_words
    from app.services.new_pattern_alerts import load_pattern_infos, pattern_prompt_lines
    from app.services.pattern_membership import PatternMembership

    line = '{"level":"warn","msg":"caf\\u00e9 door opened"}'
    ids = store_logs(env, _row(line, _ago(hours=1)))
    mine_pending_logs(env)
    _delete_log(env, ids[0])
    with open_db(env) as conn:
        (pattern_id,) = conn.execute("SELECT id FROM log_patterns").fetchone()
        assert "sample:" not in pattern_prompt_lines(load_pattern_infos(conn, [pattern_id]))
        # The lines may be JSON, whose words the index can hold glued to an escape
        assert _prefilter_words(PatternMembership.load(conn, pattern_id)) == []
