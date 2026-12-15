"""
Syslog over TLS (RFC 5425): the TLS listener beside the plain UDP and TCP one, its connection caps,
handshake failures, client certificates, certificate reload and settings.
"""

import asyncio
import datetime
import functools
import inspect
import ipaddress
import logging
import os
import ssl
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

import app.collectors.syslog as syslog_mod
from app.collectors.syslog import SyslogServer
from app.collectors.syslog_tls import SyslogTLSFiles, SyslogTLSState, build_tls_context, report_certificate_key
from app.core.config import get_syslog_tls_files, get_syslog_tls_port
from app.core.migrations import run_migrations
from app.core.pipeline import KeyedMultilineAssembler
from tests.test_syslog import needs_ipv6
import uvloop
from tests.wait_helpers import wait_until


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    p = tmp_path / "syslog_tls.db"
    run_migrations(p)
    return p


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _issue(subject_key, cn: str, issuer_key=None, issuer_cn: str | None = None, ca: bool = False, usage=None):
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(cn))
        .issuer_name(_name(issuer_cn or cn))
        .public_key(subject_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(subject_key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key((issuer_key or subject_key).public_key()), critical=False
        )
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=True, crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
    if not ca:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
    if usage:
        builder = builder.add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
    return builder.sign(issuer_key or subject_key, hashes.SHA384())


def _write_key(path: Path, key) -> None:
    path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )


def _write_cert(path: Path, cert) -> None:
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


@pytest.fixture
def pki(tmp_path: Path) -> dict[str, Path]:
    """A CA with a server and a client certificate (P-384), written to files."""
    ca_key = ec.generate_private_key(ec.SECP384R1())
    ca = _issue(ca_key, "Test CA", ca=True)
    server_key = ec.generate_private_key(ec.SECP384R1())
    server = _issue(server_key, "localhost", ca_key, "Test CA", usage=ExtendedKeyUsageOID.SERVER_AUTH)
    client_key = ec.generate_private_key(ec.SECP384R1())
    client = _issue(client_key, "sender", ca_key, "Test CA", usage=ExtendedKeyUsageOID.CLIENT_AUTH)
    paths = {
        "ca": tmp_path / "ca.pem",
        "cert": tmp_path / "server.pem",
        "key": tmp_path / "server-key.pem",
        "client_cert": tmp_path / "client.pem",
        "client_key": tmp_path / "client-key.pem",
    }
    _write_cert(paths["ca"], ca)
    _write_cert(paths["cert"], server)
    _write_key(paths["key"], server_key)
    _write_cert(paths["client_cert"], client)
    _write_key(paths["client_key"], client_key)
    return paths


@pytest.fixture
def dispatched(monkeypatch) -> list[tuple[bytes, str]]:
    received: list[tuple[bytes, str]] = []

    async def fake_dispatch(data, source_ip, alias_cache, assembler):
        received.append((data, source_ip))

    monkeypatch.setattr(syslog_mod, "dispatch_syslog_message", fake_dispatch)
    return received


def _client_context(pki: dict[str, Path], with_cert: bool = False) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=str(pki["ca"]))
    if with_cert:
        ctx.load_cert_chain(str(pki["client_cert"]), str(pki["client_key"]))
    return ctx


def _tls_port(server: SyslogServer) -> int:
    return server.tls_bound_port


class _Running:
    """Start a SyslogServer in a task and stop it at the end."""

    def __init__(self, server: SyslogServer):
        self.server = server
        self.task: asyncio.Task | None = None

    async def __aenter__(self) -> SyslogServer:
        self.task = asyncio.create_task(self.server.start())
        await wait_until(lambda: self.server.tcp_server is not None or self.task.done())
        return self.server

    async def __aexit__(self, *exc) -> None:
        await self.server.stop()
        await asyncio.wait_for(self.task, timeout=5.0)


def _server(db_path: Path, pki: dict[str, Path], client_ca: bool = False, **kwargs) -> SyslogServer:
    files = SyslogTLSFiles(str(pki["cert"]), str(pki["key"]), str(pki["ca"]) if client_ca else None)
    return SyslogServer(
        KeyedMultilineAssembler(), db_path, host="127.0.0.1", port=0, tls_port=0, tls_files=files, **kwargs
    )


def on_both_loops(fn):
    """
    Run an async test on asyncio's own loop and on uvloop, which LogShed runs on in production
    (uvicorn picks it up): the two differ in when a new connection's first bytes are read.
    """
    signature = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*args, loop_kind, **kwargs):
        (uvloop.run if loop_kind == "uvloop" else asyncio.run)(fn(*args, **kwargs))

    del wrapper.__wrapped__
    wrapper.__signature__ = signature.replace(
        parameters=[*signature.parameters.values(), inspect.Parameter("loop_kind", inspect.Parameter.KEYWORD_ONLY)]
    )
    return pytest.mark.parametrize("loop_kind", ["asyncio", "uvloop"])(wrapper)


class TestSyslogTLSListener:
    @on_both_loops
    async def test_octet_counted_and_newline_frames_arrive_with_the_sender_address(self, db_path, pki, dispatched):
        async with _Running(_server(db_path, pki)) as server:
            await wait_until(lambda: server.tls_listening)
            _, writer = await asyncio.open_connection(
                "127.0.0.1", _tls_port(server), ssl=_client_context(pki), server_hostname="localhost"
            )
            frame = b"<14>1 2026-12-15T10:00:00Z host app - - - counted"
            writer.write(f"{len(frame)} ".encode() + frame + b"<14>newline framed\n")
            await writer.drain()
            await wait_until(lambda: len(dispatched) == 2)
            writer.close()
        assert dispatched == [(frame, "127.0.0.1"), (b"<14>newline framed", "127.0.0.1")]

    @on_both_loops
    async def test_plain_syslog_keeps_working_beside_it(self, db_path, pki, dispatched):
        async with _Running(_server(db_path, pki)) as server:
            await wait_until(lambda: server.tls_listening)
            _, writer = await asyncio.open_connection("127.0.0.1", server.tcp_server.sockets[0].getsockname()[1])
            writer.write(b"<14>plain\n")
            await writer.drain()
            await wait_until(lambda: len(dispatched) == 1)
            writer.close()
        assert dispatched == [(b"<14>plain", "127.0.0.1")]

    @on_both_loops
    async def test_client_certificate_required_when_a_client_ca_is_set(self, db_path, pki, dispatched, caplog):
        async with _Running(_server(db_path, pki, client_ca=True)) as server:
            await wait_until(lambda: server.tls_listening)
            port = _tls_port(server)

            # Without a certificate the server ends the connection after the handshake
            with caplog.at_level(logging.WARNING, logger="app.collectors.syslog_tls"):
                reader, writer = await asyncio.open_connection(
                    "127.0.0.1", port, ssl=_client_context(pki), server_hostname="localhost"
                )
                writer.write(b"<14>refused\n")
                with pytest.raises((ssl.SSLError, ConnectionResetError, asyncio.IncompleteReadError)):
                    data = await asyncio.wait_for(reader.read(), timeout=5.0)
                    if data == b"":
                        raise asyncio.IncompleteReadError(b"", None)
                writer.close()
                await wait_until(lambda: server.active_tcp_connections == 0)
            assert any("Syslog TLS handshake from 127.0.0.1 failed" in r.getMessage() for r in caplog.records)

            _, writer = await asyncio.open_connection(
                "127.0.0.1", port, ssl=_client_context(pki, with_cert=True), server_hostname="localhost"
            )
            writer.write(b"<14>accepted\n")
            await writer.drain()
            await wait_until(lambda: len(dispatched) == 1)
            writer.close()
        assert dispatched == [(b"<14>accepted", "127.0.0.1")]

    @on_both_loops
    async def test_failed_handshake_frees_the_slot_and_is_logged_once(self, db_path, pki, dispatched, caplog):
        async with _Running(_server(db_path, pki)) as server:
            await wait_until(lambda: server.tls_listening)
            with caplog.at_level(logging.WARNING, logger="app.collectors.syslog_tls"):
                for _ in range(3):
                    reader, writer = await asyncio.open_connection("127.0.0.1", _tls_port(server))
                    writer.write(b"<14>plain text sent to the TLS port\n" * 20)
                    await writer.drain()
                    assert await asyncio.wait_for(reader.read(), timeout=5.0) == b""
                    writer.close()
                await wait_until(lambda: server.active_tcp_connections == 0)
        failures = [r for r in caplog.records if "Syslog TLS handshake from 127.0.0.1 failed" in r.getMessage()]
        assert len(failures) == 1  # rate limited per address
        assert dispatched == []

    @on_both_loops
    async def test_a_port_check_that_connects_and_closes_is_not_a_warning(self, db_path, pki, dispatched, caplog):
        async with _Running(_server(db_path, pki)) as server:
            await wait_until(lambda: server.tls_listening)
            with caplog.at_level(logging.DEBUG, logger="app.collectors.syslog_tls"):
                _, writer = await asyncio.open_connection("127.0.0.1", _tls_port(server))
                await wait_until(lambda: server.active_tcp_connections == 1)
                writer.close()
                await wait_until(lambda: server.active_tcp_connections == 0)
        closed = [r for r in caplog.records if "closed before the handshake finished" in r.getMessage()]
        assert [r.levelno for r in closed] == [logging.DEBUG]
        assert not [r for r in caplog.records if r.name == "app.collectors.syslog_tls" and r.levelno >= logging.WARNING]

    @on_both_loops
    async def test_accept_failures_back_off_warn_once_and_keep_listening(
        self, db_path, pki, dispatched, monkeypatch, caplog
    ):
        monkeypatch.setattr(syslog_mod, "TLS_ACCEPT_RETRY_DELAY", 0.01)
        async with _Running(_server(db_path, pki)) as server:
            await wait_until(lambda: server.tls_listening)
            loop = asyncio.get_running_loop()
            real_accept = loop.sock_accept
            failures = [OSError(24, "Too many open files"), RuntimeError("unexpected"), ConnectionAbortedError()]

            async def flaky_accept(sock):
                if failures:
                    raise failures.pop(0)
                return await real_accept(sock)

            with caplog.at_level(logging.WARNING, logger="app.collectors.syslog"):
                monkeypatch.setattr(loop, "sock_accept", flaky_accept)
                # The accept loop is already waiting in the real sock_accept: one connection wakes it
                reader, writer = await asyncio.open_connection(
                    "127.0.0.1", _tls_port(server), ssl=_client_context(pki), server_hostname="localhost"
                )
                writer.close()
                reader, writer = await asyncio.open_connection(
                    "127.0.0.1", _tls_port(server), ssl=_client_context(pki), server_hostname="localhost"
                )
                writer.write(b"<14>after the failures\n")
                await writer.drain()
                await wait_until(lambda: any(b"after the failures" in d for d, _ in dispatched))
                writer.close()
        warnings = [r for r in caplog.records if "could not accept a connection" in r.getMessage()]
        assert len(warnings) == 1  # EMFILE warned; the RuntimeError within the minute was not
        assert failures == []

    @on_both_loops
    async def test_per_ip_cap_applies_before_the_handshake(self, db_path, pki, dispatched):
        async with _Running(_server(db_path, pki, max_tcp_connections_per_ip=1)) as server:
            await wait_until(lambda: server.tls_listening)
            port = _tls_port(server)
            # A connection that never starts its handshake holds the one slot
            _, idle = await asyncio.open_connection("127.0.0.1", port)
            await wait_until(lambda: server.active_tcp_connections == 1)
            reader, second = await asyncio.open_connection("127.0.0.1", port)
            assert await asyncio.wait_for(reader.read(), timeout=2.0) == b""
            assert server.active_tcp_connections == 1
            idle.close()
            second.close()

    @on_both_loops
    async def test_handshake_timeout_frees_the_slot(self, db_path, pki, dispatched, monkeypatch, caplog):
        monkeypatch.setattr(syslog_mod, "TLS_HANDSHAKE_TIMEOUT", 0.3)
        async with _Running(_server(db_path, pki)) as server:
            await wait_until(lambda: server.tls_listening)
            with caplog.at_level(logging.WARNING, logger="app.collectors.syslog_tls"):
                reader, writer = await asyncio.open_connection("127.0.0.1", _tls_port(server))
                await wait_until(lambda: server.active_tcp_connections == 1)
                assert await asyncio.wait_for(reader.read(), timeout=5.0) == b""
                await wait_until(lambda: server.active_tcp_connections == 0)
                writer.close()
        assert any("Syslog TLS handshake from 127.0.0.1 failed" in r.getMessage() for r in caplog.records)

    @on_both_loops
    async def test_sender_hanging_up_during_the_handshake_frees_the_slot(self, db_path, pki, dispatched):
        async with _Running(_server(db_path, pki, max_tcp_connections_per_ip=1)) as server:
            await wait_until(lambda: server.tls_listening)
            port = _tls_port(server)
            for _ in range(3):
                _, writer = await asyncio.open_connection("127.0.0.1", port)
                await wait_until(lambda: server.active_tcp_connections == 1)
                # Half a ClientHello, then gone
                writer.write(bytes.fromhex("160301"))
                await writer.drain()
                writer.close()
                await wait_until(lambda: server.active_tcp_connections == 0)

    @on_both_loops
    async def test_stop_during_a_handshake(self, db_path, pki, dispatched):
        server = _server(db_path, pki)
        task = asyncio.create_task(server.start())
        await wait_until(lambda: server.tls_listening)
        reader, writer = await asyncio.open_connection("127.0.0.1", _tls_port(server))
        await wait_until(lambda: server.active_tcp_connections == 1)
        await asyncio.wait_for(server.stop(), timeout=5.0)
        await asyncio.wait_for(task, timeout=5.0)
        assert await asyncio.wait_for(reader.read(), timeout=2.0) == b""
        writer.close()
        assert not server.tls_sockets

    @on_both_loops
    async def test_unreadable_certificate_leaves_plain_syslog_running(self, db_path, tmp_path, dispatched, caplog):
        files = SyslogTLSFiles(str(tmp_path / "missing.pem"), str(tmp_path / "missing-key.pem"))
        server = SyslogServer(KeyedMultilineAssembler(), db_path, host="127.0.0.1", port=0, tls_port=0, tls_files=files)
        with caplog.at_level(logging.ERROR, logger="app.collectors.syslog"):
            async with _Running(server):
                await wait_until(lambda: any("Syslog over TLS is off" in r.getMessage() for r in caplog.records))
                assert server.tcp_server is not None and server.udp_transport is not None
                assert not server.tls_listening
                _, writer = await asyncio.open_connection("127.0.0.1", server.tcp_server.sockets[0].getsockname()[1])
                writer.write(b"<14>still here\n")
                await writer.drain()
                await wait_until(lambda: len(dispatched) == 1)
                writer.close()

    @on_both_loops
    async def test_starts_once_late_certificate_files_appear(self, db_path, pki, tmp_path, dispatched, monkeypatch, caplog):
        monkeypatch.setattr(syslog_mod, "TLS_START_RETRY_INTERVAL", 0.05)
        cert, key = tmp_path / "late.pem", tmp_path / "late-key.pem"
        server = SyslogServer(
            KeyedMultilineAssembler(), db_path, host="127.0.0.1", port=0, tls_port=0,
            tls_files=SyslogTLSFiles(str(cert), str(key)),
        )
        with caplog.at_level(logging.ERROR, logger="app.collectors.syslog"):
            async with _Running(server):
                await wait_until(lambda: any("tries again every" in r.getMessage() for r in caplog.records))
                await asyncio.sleep(0.2)  # several retries with the same reason
                assert not server.tls_listening
                assert sum("Syslog over TLS is off" in r.getMessage() for r in caplog.records) == 1
                cert.write_bytes(pki["cert"].read_bytes())
                key.write_bytes(pki["key"].read_bytes())
                await wait_until(lambda: server.tls_listening)
                _, writer = await asyncio.open_connection("127.0.0.1", _tls_port(server), ssl=_client_context(pki))
                writer.write(b"<14>late but here\n")
                await writer.drain()
                await wait_until(lambda: len(dispatched) == 1)
                writer.close()

    @on_both_loops
    async def test_stop_while_waiting_to_retry(self, db_path, tmp_path, dispatched, monkeypatch):
        monkeypatch.setattr(syslog_mod, "TLS_START_RETRY_INTERVAL", 0.05)
        files = SyslogTLSFiles(str(tmp_path / "missing.pem"), str(tmp_path / "missing-key.pem"))
        server = SyslogServer(KeyedMultilineAssembler(), db_path, host="127.0.0.1", port=0, tls_port=0, tls_files=files)
        async with _Running(server):
            await wait_until(lambda: server._tls_reload_task is not None)
            task = server._tls_reload_task
        await asyncio.sleep(0.15)
        assert task.done()
        assert not server.tls_sockets

    @needs_ipv6
    @on_both_loops
    async def test_listens_on_ipv6_too(self, db_path, pki, dispatched):
        files = SyslogTLSFiles(str(pki["cert"]), str(pki["key"]))
        server = SyslogServer(KeyedMultilineAssembler(), db_path, port=0, tls_port=0, tls_files=files)
        async with _Running(server):
            await wait_until(lambda: len(server.tls_sockets) == 2)
            port = _tls_port(server)
            ctx = _client_context(pki)
            ctx.check_hostname = False
            _, writer = await asyncio.open_connection("::1", port, ssl=ctx)
            writer.write(b"<14>over ipv6\n")
            await writer.drain()
            await wait_until(lambda: len(dispatched) == 1)
            writer.close()
        assert dispatched == [(b"<14>over ipv6", "::1")]


class TestCertificateReload:
    def test_a_changed_certificate_is_loaded_and_a_broken_one_keeps_the_old(self, pki, tmp_path, caplog):
        state = SyslogTLSState(SyslogTLSFiles(str(pki["cert"]), str(pki["key"])))
        first = state.load()
        assert state.reload_if_changed() is False

        new_key = ec.generate_private_key(ec.SECP384R1())
        _write_key(pki["key"], new_key)
        _write_cert(pki["cert"], _issue(new_key, "localhost"))
        os.utime(pki["cert"], (1, 1))  # a different mtime, whatever the clock's resolution
        assert state.reload_if_changed() is True
        assert state.context is not first

        second = state.context
        pki["key"].write_text("not a key")
        os.utime(pki["key"], (2, 2))
        with caplog.at_level(logging.ERROR, logger="app.collectors.syslog_tls"):
            assert state.reload_if_changed() is False
        assert state.context is second
        assert any("keeping the previous ones" in r.getMessage() for r in caplog.records)

    def test_a_failed_reload_is_tried_again_without_a_new_mtime(self, pki, caplog):
        """A renewal caught half-written, or a chmod fix, leaves the mtimes as they were."""
        state = SyslogTLSState(SyslogTLSFiles(str(pki["cert"]), str(pki["key"])))
        first = state.load()
        key_stat = os.stat(pki["key"])
        new_key = ec.generate_private_key(ec.SECP384R1())
        _write_cert(pki["cert"], _issue(new_key, "localhost"))  # the new certificate, the old key
        os.utime(pki["cert"], (1, 1))
        with caplog.at_level(logging.DEBUG, logger="app.collectors.syslog_tls"):
            assert state.reload_if_changed() is False
            assert state.reload_if_changed() is False
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert len(errors) == 1 and "trying again every 5 minutes" in errors[0].getMessage()
        assert state.context is first

        _write_key(pki["key"], new_key)  # the key arrives with the mtime the failed tries saw
        os.utime(pki["key"], ns=(key_stat.st_atime_ns, key_stat.st_mtime_ns))
        assert state.reload_if_changed() is True
        assert state.context is not first


class TestTLSContextAndConfig:
    def test_tls_versions(self, pki, monkeypatch):
        files = SyslogTLSFiles(str(pki["cert"]), str(pki["key"]))
        monkeypatch.delenv("TLS_HYBRID_ONLY", raising=False)
        assert build_tls_context(files).minimum_version == ssl.TLSVersion.TLSv1_2
        monkeypatch.setenv("TLS_HYBRID_ONLY", "true")
        assert build_tls_context(files).minimum_version == ssl.TLSVersion.TLSv1_3

    def test_client_ca_requires_certificates(self, pki):
        ctx = build_tls_context(SyslogTLSFiles(str(pki["cert"]), str(pki["key"]), str(pki["ca"])))
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert build_tls_context(SyslogTLSFiles(str(pki["cert"]), str(pki["key"]))).verify_mode == ssl.CERT_NONE

    def test_files_needs_both_certificate_and_key(self, monkeypatch):
        for name in ("SYSLOG_TLS_CERT_FILE", "SYSLOG_TLS_KEY_FILE", "SYSLOG_TLS_CLIENT_CA_FILE"):
            monkeypatch.delenv(name, raising=False)
        assert get_syslog_tls_files() is None
        monkeypatch.setenv("SYSLOG_TLS_CERT_FILE", "/certs/syslog.pem")
        assert get_syslog_tls_files() is None
        monkeypatch.setenv("SYSLOG_TLS_KEY_FILE", "/certs/syslog-key.pem")
        assert get_syslog_tls_files() == ("/certs/syslog.pem", "/certs/syslog-key.pem", None)
        monkeypatch.setenv("SYSLOG_TLS_CLIENT_CA_FILE", " /certs/ca.pem ")
        assert get_syslog_tls_files() == ("/certs/syslog.pem", "/certs/syslog-key.pem", "/certs/ca.pem")

    def test_port(self, monkeypatch):
        monkeypatch.delenv("SYSLOG_TLS_PORT", raising=False)
        assert get_syslog_tls_port() == 6514
        monkeypatch.setenv("SYSLOG_TLS_PORT", "16514")
        assert get_syslog_tls_port() == 16514
        for bad in ("0", "70000", "abc"):
            monkeypatch.setenv("SYSLOG_TLS_PORT", bad)
            assert get_syslog_tls_port() == 6514

    def test_server_certificate_key_line(self, tmp_path, caplog):
        cases = {
            "p256": ec.generate_private_key(ec.SECP256R1()),
            "rsa1024": rsa.generate_private_key(public_exponent=65537, key_size=1024),
            "p384": ec.generate_private_key(ec.SECP384R1()),
        }
        for label, key in cases.items():
            _write_cert(tmp_path / f"{label}.pem", _issue(key, "localhost"))
        with caplog.at_level(logging.INFO, logger="app.collectors.syslog_tls"):
            report_certificate_key(str(tmp_path / "p256.pem"))
            report_certificate_key(str(tmp_path / "rsa1024.pem"))
            report_certificate_key(str(tmp_path / "p384.pem"))
        lines = [(r.levelname, r.getMessage()) for r in caplog.records]
        assert lines[0][0] == "INFO" and "key is P-256" in lines[0][1]
        assert lines[1][0] == "WARNING" and "key is RSA-1024, which is too short" in lines[1][1]
        assert len(lines) == 2


class TestSettingsField:
    def test_tls_port_only_while_listening(self, monkeypatch):
        from app.api import settings as settings_api
        import app.main as main_mod

        monkeypatch.setattr(main_mod, "get_syslog_server", lambda: None)
        assert settings_api._syslog_tls_port() is None

        server = MagicMock()
        server.tls_bound_port = None
        monkeypatch.setattr(main_mod, "get_syslog_server", lambda: server)
        assert settings_api._syslog_tls_port() is None

        server.tls_bound_port = 6514
        assert settings_api._syslog_tls_port() == 6514
