"""
Key strength warnings for Docker TLS certificates, and the TLS_HYBRID_ONLY setting: its hint on
errors a refused key exchange causes, and the startup check that the OpenSSL configuration took
effect.
"""

import datetime
import logging
import os
import ssl
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import NameOID
from httpx import ASGITransport, AsyncClient

from app.api.docker_hosts import _describe_connection_error
from app.core import tls_policy
from app.core.migrations import run_migrations
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.core.tls_keys import describe_weak_keys, docker_key_warnings
from app.core.tls_policy import (
    HYBRID_ONLY_HINT,
    capture_thread_warnings,
    hybrid_only_hint,
    is_key_exchange_failure,
    notification_hybrid_only_hint,
    with_hybrid_only_hint,
)
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
HYBRID_CONF = REPO_ROOT / "openssl-hybrid-only.cnf"

# The client's error when a server without the hybrid refuses the handshake (OpenSSL 3.5)
HANDSHAKE_ALERT = "[SSL: SSLV3_ALERT_HANDSHAKE_FAILURE] ssl/tls alert handshake failure (_ssl.c:1082)"


def _cert_pem(key) -> str:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
    )
    algorithm = None if isinstance(key, ed25519.Ed25519PrivateKey) else hashes.SHA256()
    return builder.sign(key, algorithm).public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture(scope="module")
def certs() -> dict[str, str]:
    return {
        "p256": _cert_pem(ec.generate_private_key(ec.SECP256R1())),
        "p384": _cert_pem(ec.generate_private_key(ec.SECP384R1())),
        "ed25519": _cert_pem(ed25519.Ed25519PrivateKey.generate()),
        "rsa1024": _cert_pem(rsa.generate_private_key(public_exponent=65537, key_size=1024)),
        "rsa2048": _cert_pem(rsa.generate_private_key(public_exponent=65537, key_size=2048)),
        "rsa3072": _cert_pem(rsa.generate_private_key(public_exponent=65537, key_size=3072)),
    }


class TestKeyWarnings:
    @pytest.mark.parametrize(
        "kind, key_name",
        [("p256", "P-256"), ("ed25519", "Ed25519"), ("rsa1024", "RSA-1024")],
    )
    def test_weak_keys_warn(self, certs, kind, key_name):
        warnings = describe_weak_keys(certs[kind], "CA certificate")
        assert warnings == [
            f"CA certificate key is {key_name}, which may be forgeable: reissue it with RSA-3072 or P-384."
        ]

    @pytest.mark.parametrize("kind", ["p384", "rsa2048", "rsa3072"])
    def test_strong_keys_do_not_warn(self, certs, kind):
        assert describe_weak_keys(certs[kind], "CA certificate") == []

    def test_empty_or_unreadable_text_gives_no_warning(self):
        assert describe_weak_keys(None, "CA certificate") == []
        assert describe_weak_keys("  ", "CA certificate") == []
        assert describe_weak_keys("-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----", "CA certificate") == []

    def test_bundle_names_each_weak_certificate(self, certs):
        bundle = certs["p384"] + certs["p256"]
        assert describe_weak_keys(bundle, "CA certificate") == [
            "CA certificate 2 of 2 key is P-256, which may be forgeable: reissue it with RSA-3072 or P-384."
        ]

    def test_docker_key_warnings_cover_ca_and_client(self, certs):
        warnings = docker_key_warnings(certs["p256"], certs["ed25519"])
        assert [w.split(" key is ")[0] for w in warnings] == ["CA certificate", "Client certificate"]


@pytest.fixture
def api_env(tmp_path: Path, monkeypatch):
    reset_crypto_cache()
    db_file = tmp_path / "tls_hardening.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    run_migrations(db_file)
    get_or_create_master_key(key_file)
    yield
    reset_crypto_cache()


@pytest_asyncio.fixture
async def client(api_env):
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://testserver") as ac:
        yield ac


@pytest.fixture
def auth_headers():
    return {
        "Cookie": f"{SESSION_COOKIE_NAME}={create_session_token(user_id=1)}",
        "x-requested-with": "XMLHttpRequest",
    }


class TestDockerHostApiKeyWarnings:
    @pytest.mark.asyncio
    async def test_saved_host_lists_weak_keys_while_tls_is_on(self, client, auth_headers, certs):
        created = await client.post(
            "/api/docker/hosts",
            json={
                "name": "Weak TLS",
                "url": "tcp://127.0.0.1:2376",
                "tls_enabled": True,
                "ca_cert": certs["p256"],
                "client_cert": certs["rsa3072"],
            },
            headers=auth_headers,
        )
        assert created.status_code == 200
        assert created.json()["key_warnings"] == [
            "CA certificate key is P-256, which may be forgeable: reissue it with RSA-3072 or P-384."
        ]
        listed = await client.get("/api/docker/hosts", headers=auth_headers)
        host = next(h for h in listed.json() if h["name"] == "Weak TLS")
        assert len(host["key_warnings"]) == 1

        # Certificates kept while TLS is off are not used, so they are not warned about
        updated = await client.put(
            f"/api/docker/hosts/{host['id']}", json={"tls_enabled": False}, headers=auth_headers
        )
        assert updated.status_code == 200
        assert updated.json()["key_warnings"] == []

    @pytest.mark.asyncio
    async def test_connection_test_reports_weak_keys_and_still_tries(self, client, auth_headers, certs):
        resp = await client.post(
            "/api/docker/hosts/test",
            json={"url": "tcp://127.0.0.1:1", "tls_enabled": True, "ca_cert": certs["ed25519"]},
            headers=auth_headers,
        )
        result = resp.json()
        assert result["success"] is False
        assert result["error"] == "Connection test failed: connection refused."
        assert result["key_warnings"] == [
            "CA certificate key is Ed25519, which may be forgeable: reissue it with RSA-3072 or P-384."
        ]


class TestHybridOnlyHint:
    def test_markers_found_in_the_exception_chain(self):
        try:
            try:
                raise ssl.SSLError(1, HANDSHAKE_ALERT)
            except ssl.SSLError as inner:
                raise RuntimeError("Connection error.") from inner
        except RuntimeError as outer:
            assert is_key_exchange_failure(outer)
        assert is_key_exchange_failure("[SSL: NO_SUITABLE_KEY_SHARE] no suitable key share")
        assert is_key_exchange_failure("tlsv1 alert protocol version")
        assert not is_key_exchange_failure("certificate verify failed: unable to get local issuer certificate")
        assert not is_key_exchange_failure(None)

    def test_hint_only_while_the_setting_is_on(self, monkeypatch):
        monkeypatch.delenv("TLS_HYBRID_ONLY", raising=False)
        assert hybrid_only_hint(HANDSHAKE_ALERT) is None
        assert with_hybrid_only_hint("Failed.", HANDSHAKE_ALERT) == "Failed."
        monkeypatch.setenv("TLS_HYBRID_ONLY", "true")
        assert hybrid_only_hint(HANDSHAKE_ALERT) == HYBRID_ONLY_HINT
        assert with_hybrid_only_hint("Failed.", HANDSHAKE_ALERT) == f"Failed. {HYBRID_ONLY_HINT}"
        # Added once, and not to unrelated errors
        assert with_hybrid_only_hint(f"Failed. {HYBRID_ONLY_HINT}", HANDSHAKE_ALERT) == f"Failed. {HYBRID_ONLY_HINT}"
        assert with_hybrid_only_hint("Connection refused") == "Connection refused"

    def test_docker_connection_test_error_names_the_setting(self, monkeypatch):
        monkeypatch.setenv("TLS_HYBRID_ONLY", "true")
        assert _describe_connection_error(ssl.SSLError(1, HANDSHAKE_ALERT)) == (
            f"Connection test failed: TLS error. {HYBRID_ONLY_HINT}"
        )
        monkeypatch.setenv("TLS_HYBRID_ONLY", "false")
        assert _describe_connection_error(ssl.SSLError(1, HANDSHAKE_ALERT)) == "Connection test failed: TLS error."

    def test_docker_host_last_error_gets_the_hint(self, monkeypatch):
        from app.collectors.docker_pool import with_tls_hostname_hint

        monkeypatch.setenv("TLS_HYBRID_ONLY", "1")
        assert with_hybrid_only_hint(with_tls_hostname_hint(HANDSHAKE_ALERT)) == f"{HANDSHAKE_ALERT} {HYBRID_ONLY_HINT}"

    def test_ai_provider_error_names_the_setting(self, monkeypatch):
        from app.services.ai_engine import _anthropic_error

        monkeypatch.setenv("TLS_HYBRID_ONLY", "true")
        try:
            try:
                raise ssl.SSLError(1, HANDSHAKE_ALERT)
            except ssl.SSLError as inner:
                raise ConnectionError("Connection error.") from inner
        except ConnectionError as outer:
            err = _anthropic_error(outer)
        assert str(err) == f"Anthropic endpoint error: Connection error. {HYBRID_ONLY_HINT}"

    @pytest.mark.asyncio
    async def test_update_check_warning_names_the_setting(self, monkeypatch, caplog):
        from app.services.version_service import check_for_updates, clear_version_cache

        monkeypatch.setenv("TLS_HYBRID_ONLY", "true")
        clear_version_cache()
        try:
            with patch("app.services.version_service.fetch_ghcr_tags", new_callable=AsyncMock) as fetch:
                fetch.side_effect = ssl.SSLError(1, HANDSHAKE_ALERT)
                with caplog.at_level(logging.WARNING, logger="app.services.version_service"):
                    await check_for_updates(force_refresh=True)
        finally:
            clear_version_cache()
        assert any(HYBRID_ONLY_HINT in r.getMessage() for r in caplog.records)


class TestNotificationHint:
    def test_capture_keeps_only_this_threads_warnings(self):
        import threading

        apprise_logger = logging.getLogger("apprise")
        with capture_thread_warnings("apprise") as messages:
            apprise_logger.warning("A Connection error occurred sending Pushover notification.")
            apprise_logger.info("not a warning")
            other = threading.Thread(target=lambda: apprise_logger.warning("from another thread"))
            other.start()
            other.join()
        assert messages == ["A Connection error occurred sending Pushover notification."]

    def test_hint_for_a_connection_error_while_on(self, monkeypatch):
        logged = ["A Connection error occurred sending Pushover notification."]
        monkeypatch.delenv("TLS_HYBRID_ONLY", raising=False)
        assert notification_hybrid_only_hint(logged) is None
        monkeypatch.setenv("TLS_HYBRID_ONLY", "true")
        assert notification_hybrid_only_hint(logged) == HYBRID_ONLY_HINT
        assert notification_hybrid_only_hint(["Failed to send Pushover notification: 401 Unauthorized."]) is None

    def test_a_failed_send_to_several_targets_gets_the_hint_while_on(self, monkeypatch):
        # Apprise logs from its own worker threads then, which this thread's capture cannot see
        monkeypatch.delenv("TLS_HYBRID_ONLY", raising=False)
        assert notification_hybrid_only_hint([], several_targets=True) is None
        monkeypatch.setenv("TLS_HYBRID_ONLY", "true")
        assert notification_hybrid_only_hint([], several_targets=True) == HYBRID_ONLY_HINT
        assert notification_hybrid_only_hint([]) is None

    def test_test_channel_reports_the_hint(self, monkeypatch):
        import apprise

        from app.services import notifier

        def failing_notify(self, **kwargs):
            logging.getLogger("apprise").warning("A Connection error occurred sending Pushover notification.")
            return False

        monkeypatch.setenv("TLS_HYBRID_ONLY", "true")
        monkeypatch.setattr(apprise.Apprise, "notify", failing_notify)
        ok, message = notifier._sync_test_channel("pover://" + "u" * 30 + "@" + "a" * 30, "t", "b")
        assert ok is False
        assert message.endswith(HYBRID_ONLY_HINT)


def _run_self_check(env_extra: dict[str, str]) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("OPENSSL_CONF", "TLS_HYBRID_ONLY")}
    env.update(env_extra)
    code = (
        "import logging, sys\n"
        "logging.basicConfig(level=logging.INFO, stream=sys.stdout, format='%(levelname)s %(message)s')\n"
        "from app.core.tls_policy import classical_handshake_succeeds, log_hybrid_only_status\n"
        "print('classical', classical_handshake_succeeds())\n"
        "log_hybrid_only_status()\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


class TestHybridOnlySelfCheck:
    def test_without_the_configuration_classical_key_exchange_works(self):
        out = _run_self_check({})
        assert "classical True" in out
        # Off: nothing is logged
        assert "TLS_HYBRID_ONLY" not in out

    def test_setting_on_without_the_configuration_logs_an_error(self):
        out = _run_self_check({"TLS_HYBRID_ONLY": "true"})
        assert "classical True" in out
        assert "ERROR TLS_HYBRID_ONLY is on, but OpenSSL still allows classical key exchange" in out

    def test_configuration_refuses_classical_key_exchange(self):
        out = _run_self_check({"TLS_HYBRID_ONLY": "true", "OPENSSL_CONF": str(HYBRID_CONF)})
        assert "classical False" in out
        assert "INFO TLS_HYBRID_ONLY is on: every TLS connection uses X25519MLKEM768" in out

    def test_entrypoint_selects_the_configuration(self):
        text = (REPO_ROOT / "entrypoint.sh").read_text()
        assert "export OPENSSL_CONF=/app/openssl-hybrid-only.cnf" in text
        assert "COPY openssl-hybrid-only.cnf /app/openssl-hybrid-only.cnf" in (REPO_ROOT / "Dockerfile").read_text()
        assert tls_policy.HYBRID_GROUP in HYBRID_CONF.read_text()
