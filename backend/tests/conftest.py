"""
Pytest configuration and global fixtures for LogShed backend test suite.
"""

import atexit
import errno
import ipaddress
import logging
import os
import shutil
import socket
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import _socket
import pytest
from argon2 import PasswordHasher
import app.core.migrations as migrations_mod
import app.main as main_mod
from app.core import security
from app.core.config import get_cors_origins, reset_settings_cache
from app.api.deps import reset_all_db_connections
from app.api.ingest import clear_ingest_token_cache
import app.services.drop_filter as drop_filter_mod
import app.services.severity_rules as severity_rules_mod

# Building the FastAPI app costs ~0.12s (route schema generation) and ~330 tests build one, so
# share instances. Swapped in before test modules run `from app.main import create_app`.
# The app only varies by CORS origins, ENABLE_API_DOCS and the presence of the built frontend; lifespan and
# request handling keep no per-app state. Use `create_app.uncached()` for a fresh instance.
_STATIC_DIR = Path(main_mod.__file__).resolve().parent / "static"
_uncached_create_app = main_mod.create_app
_app_cache: dict = {}


def _cached_create_app():
    key = (tuple(get_cors_origins()), main_mod._api_docs_enabled(), _STATIC_DIR.exists(), (_STATIC_DIR / "assets").exists())
    if key not in _app_cache:
        _app_cache[key] = _uncached_create_app()
    return _app_cache[key]


_cached_create_app.uncached = _uncached_create_app
main_mod.create_app = _cached_create_app

# Most tests start from a new, fully migrated database: about 2,000 run_migrations calls a run at 9 ms
# each, where copying a migrated file takes under 1 ms. So a plain run_migrations(path) on a file that
# does not exist yet copies a template migrated once per run. Anything else runs the real migrations: other
# arguments, an existing file, or steps, step needs or the connection patched by the test (patch.dict
# changes MIGRATION_NEEDS in place, so it is compared by value). The first step seeds the Docker endpoint
# from four variables, so there is a template per value of them. Copies share one instance_id, which
# nothing compares between databases. run_migrations.uncached(path) always runs the migrations.
# Swapped in before test modules run `from app.core.migrations import run_migrations`.
_real_run_migrations = migrations_mod.run_migrations
_REAL_MIGRATIONS = migrations_mod.MIGRATIONS
_REAL_MIGRATION_STEPS = list(_REAL_MIGRATIONS)
_REAL_MIGRATION_NEEDS = dict(migrations_mod.MIGRATION_NEEDS)
_REAL_GET_CONNECTION = migrations_mod.get_connection
_MIGRATION_ENV = ("ENABLE_DOCKER", "DOCKER_SOURCE_ALIAS", "DOCKER_EXCLUDE_CONTAINERS", "DOCKER_HOST")
_migrated_templates: dict[tuple, Path] = {}
_template_dir = Path(tempfile.mkdtemp(prefix="logshed-migrated-"))
atexit.register(shutil.rmtree, _template_dir, True)


def _migrations_unpatched() -> bool:
    return (
        migrations_mod.MIGRATIONS is _REAL_MIGRATIONS
        and list(_REAL_MIGRATIONS) == _REAL_MIGRATION_STEPS
        and migrations_mod.MIGRATION_NEEDS == _REAL_MIGRATION_NEEDS
        and migrations_mod.get_connection is _REAL_GET_CONNECTION
    )


def _migrated_template() -> Path:
    key = tuple(os.environ.get(name) for name in _MIGRATION_ENV)
    template = _migrated_templates.get(key)
    if template is None:
        template = _template_dir / f"logs-{len(_migrated_templates)}.db"
        _real_run_migrations(template)
        with closing(sqlite3.connect(template)) as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        _migrated_templates[key] = template
    return template


def _run_migrations(db_path, *args, **kwargs):
    path = Path(db_path)
    if args or kwargs or path.exists() or not _migrations_unpatched():
        return _real_run_migrations(db_path, *args, **kwargs)
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(_migrated_template(), path)


_run_migrations.uncached = _real_run_migrations
migrations_mod.run_migrations = _run_migrations


@pytest.fixture(autouse=True)
def _no_real_mountinfo(monkeypatch):
    """
    The start-up file system check reads /proc/self/mountinfo; point it at a missing file so a
    pytest temp folder on a network or FUSE file system adds no warning to tests that count them.
    Tests of the check set MOUNTINFO themselves.
    """
    from app.core import data_filesystem
    monkeypatch.setattr(data_filesystem, "MOUNTINFO", Path("/nonexistent/logshed-test-mountinfo"))


@pytest.fixture(autouse=True)
def _detach_internal_log_handler():
    """
    A test that saves internal_log_level through the Settings API attaches LogShed's stored-log
    handler to logger 'app', and nothing stops it (no lifespan runs). Left attached, every later
    warning in the same worker lands on the ingestion queue, so tests that count queued logs fail
    depending on which tests ran before them. Put the logger back as it was.
    """
    app_logger = logging.getLogger("app")
    handlers, level = list(app_logger.handlers), app_logger.level
    module_handler = main_mod._internal_log_handler
    yield
    for handler in app_logger.handlers[:]:
        if handler not in handlers:
            app_logger.removeHandler(handler)
    app_logger.setLevel(level)
    main_mod._internal_log_handler = module_handler


@pytest.fixture(autouse=True)
def auto_reset_settings_cache(monkeypatch):
    """Ensure in-memory settings cache is invalidated between test cases and on env changes."""
    reset_settings_cache()
    clear_ingest_token_cache()
    reset_all_db_connections()
    orig_setenv = monkeypatch.setenv
    orig_delenv = monkeypatch.delenv

    def custom_setenv(*args, **kwargs):
        orig_setenv(*args, **kwargs)
        reset_settings_cache()

    def custom_delenv(*args, **kwargs):
        orig_delenv(*args, **kwargs)
        reset_settings_cache()

    monkeypatch.setenv = custom_setenv
    monkeypatch.delenv = custom_delenv
    yield
    reset_settings_cache()
    clear_ingest_token_cache()
    reset_all_db_connections()


@pytest.fixture(autouse=True, scope="session")
def delete_test_files_after_the_run(request, tmp_path_factory):
    """A full run leaves about 1 GB, pytest keeps three runs, and /tmp is often held in memory. Each run (with
    xdist, each worker) deletes its own folder only. pytest's retention settings cannot do this: a count of 0
    also deletes the files of other runs in progress, and the policy "failed" deletes them between tests, while
    connections are still open. To look at the files afterwards, run with --basetemp=<folder> (and -n 0)."""
    yield
    if hasattr(request.config, "workerinput") or not request.config.getoption("basetemp"):
        shutil.rmtree(tmp_path_factory.getbasetemp(), ignore_errors=True)


@pytest.fixture(autouse=True, scope="session")
def fast_password_hasher():
    """Use minimal Argon2id cost parameters in tests; production cost adds ~125ms per hash.
    Verification reads parameters from the hash itself, so production-cost hashes still verify."""
    original = security._password_hasher
    security._password_hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    yield
    security._password_hasher = original


@pytest.fixture(autouse=True, scope="session")
def fast_passphrase_kdf():
    """Use a minimal scrypt cost in tests; production cost takes 128 MiB and about half a second per key."""
    original = security.SCRYPT_N
    security.SCRYPT_N = 2**4
    yield original
    security.SCRYPT_N = original


# Host name lookups never leave the machine, so the suite passes offline and does not depend on public
# DNS. A notification URL's host (discord.com and the like) resolves to a public address. Names that do not
# resolve on a real network either, single labels and reserved or local suffixes, still fail. IP literals and
# localhost go to the real resolver, which answers them without a network. A test that needs other answers
# patches _socket.getaddrinfo or socket.getaddrinfo; either replaces this one. End-to-end tests keep the real resolver.
_PUBLIC_TEST_ADDRESS = "93.184.216.34"
_UNRESOLVABLE_SUFFIXES = (".invalid", ".test", ".example", ".localdomain", ".lan", ".local", ".internal", ".home.arpa")


def _offline_getaddrinfo(real):
    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        name = host.decode("idna") if isinstance(host, bytes) else host
        bare = (name or "").rstrip(".").lower()
        try:
            ipaddress.ip_address(bare.strip("[]").split("%", 1)[0])
            literal = True
        except ValueError:
            literal = False
        if name is None or literal or bare == "localhost" or bare.endswith(".localhost"):
            return real(host, port, family, type, proto, flags)
        if "." not in bare or bare.endswith(_UNRESOLVABLE_SUFFIXES) or family == socket.AF_INET6:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        text = "" if port is None else port.decode() if isinstance(port, bytes) else str(port)
        port_num = int(text) if text.isdigit() else socket.getservbyname(text) if text else 0
        return [(socket.AF_INET, type or socket.SOCK_STREAM, proto or socket.IPPROTO_TCP, "", (_PUBLIC_TEST_ADDRESS, port_num))]
    return getaddrinfo


@pytest.fixture(autouse=True)
def offline_dns(request, monkeypatch):
    # End-to-end tests (-m e2e) call the real services, so they keep the real resolver
    if request.node.get_closest_marker("e2e"):
        return
    monkeypatch.setattr(_socket, "getaddrinfo", _offline_getaddrinfo(_socket.getaddrinfo))


@pytest.fixture(autouse=True)
def reset_lifecycle():
    """Start each test with LogShed ready. The start-up state is process-wide and only the lifespan's
    upgrade path resets it, so a test that left it upgrading or in recovery would make every later
    request answer 503."""
    from app.core import lifecycle
    lifecycle.set_retry_handler(None)
    lifecycle.reset()
    yield


@pytest.fixture(autouse=True)
def reset_source_activity():
    """Start each test with no source seen: the map is process-wide and every stored batch adds to it."""
    from app.services import source_activity
    source_activity._activity = None
    yield
    source_activity._activity = None


@pytest.fixture(autouse=True)
def reset_rule_filters():
    """
    Forget the drop and severity rules, and the drops counted, that the process keeps in memory. A rule
    that a test creates through the API would otherwise discard or change the logs of every later test in
    the same worker, and its counts would show on a later test's rule with the same id, so tests would
    fail depending on which tests ran before them.
    """
    def forget():
        drop_filter_mod._drop_filter = None
        severity_rules_mod._severity_filter = None

    forget()
    yield
    forget()


@pytest.fixture(autouse=True)
def reset_shared_app_overrides():
    """Keep dependency overrides set by one test from leaking into others through a shared app."""
    yield
    for app in _app_cache.values():
        app.dependency_overrides.clear()


@pytest.fixture
def free_syslog_port(monkeypatch) -> int:
    """
    Set SYSLOG_PORT to a port that is free for both TCP and UDP on 127.0.0.1, and on IPv6 where the
    machine has it (the syslog server binds both), for tests that run the lifespan.
    """
    import socket

    def free_on_ipv6(port: int) -> bool:
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            try:
                with socket.socket(socket.AF_INET6, kind) as sock:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    sock.bind(("::", port))
            except OSError as e:
                if e.errno == errno.EADDRINUSE:
                    return False
                return True  # no IPv6 here: the server runs on IPv4 only
        return True

    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp:
            tcp.bind(("127.0.0.1", 0))
            port = tcp.getsockname()[1]
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
                try:
                    udp.bind(("127.0.0.1", port))
                except OSError:
                    continue
        if not free_on_ipv6(port):
            continue
        monkeypatch.setenv("SYSLOG_PORT", str(port))
        return port
    raise RuntimeError("no free port for both TCP and UDP")


@pytest.fixture(autouse=True)
def forget_histogram_counts():
    """Start each test with no remembered volume chart counts: a fresh database looks the same as the last one."""
    from app.services import log_store
    log_store.forget_histogram_counts()
    yield
    log_store.forget_histogram_counts()


# What pytest_sessionfinish found still unclosed, for the summary, and what each pytest-xdist worker found
_unclosed_at_end: list[str] = []
_unclosed_in_workers: list[str] = []


def pytest_sessionfinish(session, exitstatus):
    """
    Fail the run when something is still unclosed at the end. A leaked SQLite connection sits in a
    reference cycle, so it is freed only when the garbage collector runs: during the run the
    filters in pytest.ini make that an error in the test then running, and this catches the ones
    still waiting at the end. Rerun with PYTHONTRACEMALLOC=12 to see where each was opened.
    With pytest-xdist each worker checks its own process and hands the list to the controller,
    which fails the run.
    """
    import gc
    import warnings

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        warnings.filterwarnings("ignore", message="Unclosed <MemoryObject", category=ResourceWarning)
        gc.collect()
    found = [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)]
    workeroutput = getattr(session.config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput["unclosed_at_end"] = found
        return
    _unclosed_at_end[:] = found + _unclosed_in_workers
    if _unclosed_at_end and session.exitstatus == 0:
        session.exitstatus = 1


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    """A pytest-xdist worker has finished: keep what it found unclosed (the controller's side)."""
    _unclosed_in_workers.extend(getattr(node, "workeroutput", {}).get("unclosed_at_end", []))


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if _unclosed_at_end:
        terminalreporter.section("unclosed at the end of the run", red=True)
        terminalreporter.write_line(f"{len(_unclosed_at_end)} left unclosed, so the run fails:", red=True)
        for message in _unclosed_at_end[:20]:
            terminalreporter.write_line(f"  {message}", red=True)
