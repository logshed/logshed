"""
Tests for NotifierService, Apprise URL encryption, token masking, and Notifications API.
"""

from pathlib import Path
from unittest.mock import patch
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core import pipeline as pipeline_mod
from app.core.migrations import run_migrations
from app.core.rate_limiter import login_rate_limiter
from app.core.security import (
    SESSION_COOKIE_NAME,
    create_session_token,
    get_or_create_master_key,
    reset_crypto_cache,
)
from app.core.sse import sse_manager
from app.main import create_app
from app.services.drop_filter import init_drop_filter
from app.services.notifier import (
    NotifierService,
    decrypt_channel_url,
    encrypt_channel_url,
    mask_notification_url,
    validate_notification_url,
)
from tests.db_helpers import open_db


@pytest.fixture(autouse=True)
def reset_test_env(tmp_path: Path, monkeypatch):
    pipeline_mod._log_queue = None
    pipeline_mod._dropped_logs_total = 0
    pipeline_mod._dropped_by_filter_total = 0
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()

    db_file = tmp_path / "logs.db"
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)

    run_migrations(db_file)
    get_or_create_master_key(key_file)
    init_drop_filter(db_file)

    yield

    pipeline_mod._log_queue = None
    login_rate_limiter.reset()
    reset_crypto_cache()
    sse_manager.reset()


@pytest_asyncio.fixture
async def client():
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://testserver",
        headers={"x-requested-with": "XMLHttpRequest"},
    ) as ac:
        yield ac


@pytest.fixture
def auth_headers():
    token = create_session_token(user_id=1)
    return {
        "Cookie": f"{SESSION_COOKIE_NAME}={token}",
        "x-requested-with": "XMLHttpRequest",
    }


# ===================================================================
# 1. Unit Tests: URL Validation, Encryption, and Masking
# ===================================================================

class TestNotifierUnit:

    @patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))])
    @pytest.mark.parametrize("url, scheme", [
        ("http://nas.example.com/hook", "json://"),
        ("https://hooks.example.com/abc", "jsons://"),
    ])
    def test_a_plain_web_address_is_refused_with_the_scheme_to_use(self, mock_dns, url, scheme):
        valid, err = validate_notification_url(url)
        assert valid is False
        assert f"write {scheme} instead of" in err
        assert validate_notification_url(scheme + url.split("://", 1)[1]) == (True, None)

    @patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))])
    def test_a_web_address_apprise_knows_is_accepted(self, mock_dns):
        url = "https://discord.com/api/webhooks/123456789012345678/" + "abcdefgh" * 8
        assert validate_notification_url(url) == (True, None)

    @pytest.mark.parametrize("url", [
        "ntfy://my-topic",
        "ntfys://my-topic",
        "slack://T1JJ3T3L2/A1BRTD4JD/TIiajkdnlazkcOXrIdevi7FQ/",
        "twilio://AC" + "a" * 32 + ":" + "b" * 32 + "@15551234567/15557654321",
    ])
    def test_an_address_without_a_host_is_accepted(self, url):
        # conftest.py resolves no single label, as real DNS does for a topic or a token
        assert validate_notification_url(url) == (True, None)

    def test_a_self_hosted_name_that_does_not_resolve_is_still_refused(self):
        valid, err = validate_notification_url("json://nosuchhost/hook")
        assert (valid, err) == (False, "Unable to resolve destination hostname.")

    @pytest.mark.parametrize("url", ["ntfy://ntfy.invalid/topic", "matrixs://user:pass@matrix.invalid/#room"])
    def test_a_mistyped_server_of_a_service_with_both_forms_is_refused(self, url):
        valid, err = validate_notification_url(url)
        assert valid is False
        assert "Unable to resolve destination hostname" in err

    @pytest.mark.parametrize("keyfile, valid", [
        ("http://169.254.169.254/key.json", False),
        ("http://127.0.0.1:8080/key.json", False),
        ("https://files.example.com/key.json", True),
        ("/data/key.json", True),
    ])
    def test_a_key_file_from_the_web_has_its_address_checked(self, keyfile, valid):
        url = f"fcm://my-project/device?mode=oauth2&keyfile={keyfile}"
        assert validate_notification_url(url)[0] is valid

    @pytest.mark.parametrize("url", ["ntfy://169.254.169.254/topic", "ntfy://localhost/topic"])
    def test_a_service_with_and_without_a_host_still_has_its_host_checked(self, url):
        assert validate_notification_url(url)[0] is False

    @patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("169.254.169.254", 0))])
    def test_a_short_name_that_resolves_to_a_blocked_address_is_refused(self, mock_dns):
        assert validate_notification_url("ntfy://metadata/topic")[0] is False

    @patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))])
    def test_validate_notification_url_valid(self, mock_dns):
        valid, err = validate_notification_url("discord://123456789/abcdefghij")
        assert valid is True
        assert err is None

        valid, err = validate_notification_url("gotify://push.example.com/A1B2C3D4E5")
        assert valid is True
        assert err is None

        valid, err = validate_notification_url("ntfy://mytopic")
        assert valid is True
        assert err is None

    @patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("149.154.167.220", 0))])
    def test_validate_telegram_url_with_token_colon(self, mock_dns):
        # Telegram bot tokens contain ':' which urllib misreads as a port separator
        valid, err = validate_notification_url("tgram://123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw/987654321")
        assert valid is True
        assert err is None

    @patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("149.154.167.220", 0))])
    def test_validate_telegram_url_with_encoded_token_colon(self, mock_dns):
        # The 1.2.x workaround (colon written as %3A) must keep working after the fix
        valid, err = validate_notification_url("tgram://123456789%3AAAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw/987654321")
        assert valid is True
        assert err is None

    def test_validate_url_with_non_numeric_port_does_not_raise(self):
        # Apprise refuses the URL itself, so the check returns its message instead of raising
        valid, err = validate_notification_url("json://example.com:BOTTOKEN/path")
        assert valid is False
        assert "unsupported notification url" in (err or "").lower()

    def test_validate_url_blocked_port_still_rejected(self):
        valid, err = validate_notification_url("json://example.com:2375/path")
        assert valid is False
        assert "2375" in (err or "")

    def test_validate_notification_url_invalid(self):
        valid, err = validate_notification_url("")
        assert valid is False
        assert "empty" in err.lower()

        valid, err = validate_notification_url("not_a_valid_protocol://xyz")
        assert valid is False
        assert err is not None

    def test_mask_notification_url(self):
        # Discord webhook masking
        masked = mask_notification_url("discord://123456789/my_secret_token")
        assert "my_secret_token" not in masked
        assert "discord://" in masked

        # Gotify masking
        masked_gotify = mask_notification_url("gotify://push.example.com/verysecrettoken")
        assert "verysecrettoken" not in masked_gotify
        assert "gotify://" in masked_gotify

        # Empty
        assert mask_notification_url("") == ""

    def test_encrypt_and_decrypt_channel_url(self):
        plain = "discord://123456789/secret_token_value"
        encrypted = encrypt_channel_url(plain)
        assert encrypted != plain
        assert "secret_token_value" not in encrypted

        decrypted = decrypt_channel_url(encrypted)
        assert decrypted == plain

    def test_validate_ssrf_dangerous_schemes_rejected(self):
        valid, err = validate_notification_url("file:///etc/passwd")
        assert valid is False
        assert "not allowed" in (err or "").lower()

        valid, err = validate_notification_url("attach:///etc/shadow")
        assert valid is False
        assert "not allowed" in (err or "").lower()

    def test_validate_ssrf_metadata_ips_rejected(self):
        valid, err = validate_notification_url("json://169.254.169.254/latest/meta-data")
        assert valid is False
        assert "metadata" in (err or "").lower()

        valid, err = validate_notification_url("json://[fe80::1]/hook")
        assert valid is False
        assert "metadata" in (err or "").lower()

        valid, err = validate_notification_url("json://[::169.254.169.254]/hook")
        assert valid is False
        assert "metadata" in (err or "").lower()

        # A scoped IPv6 address (zone ID written %25 in a URL) is still link-local
        valid, err = validate_notification_url("json://[fe80::1%25eth0]/hook")
        assert valid is False
        assert "link-local" in (err or "").lower()

    @pytest.mark.parametrize(
        "url, blocked",
        [
            ("mailtos://user:pass@example.com?smtp=169.254.169.254", "169.254.169.254"),
            ("mailtos://user:pass@example.com?smtp=127.0.0.1", "127.0.0.1"),
            ("nostr://" + "1" * 64 + "?relay=ws://169.254.169.254", "169.254.169.254"),
        ],
    )
    def test_validate_checks_the_smtp_server_and_nostr_relays_in_the_url(self, url, blocked):
        valid, err = validate_notification_url(url)
        assert valid is False
        assert blocked in (err or "")

    def test_validate_smtp_server_on_the_lan_follows_the_private_targets_setting(self, monkeypatch):
        url = "mailtos://user:pass@example.com?smtp=192.168.1.25"
        assert validate_notification_url(url) == (True, None)
        monkeypatch.setattr(
            "app.core.config.get_cached_setting",
            lambda key, default=None: False if key == "allow_private_notification_targets" else default,
        )
        valid, err = validate_notification_url(url)
        assert valid is False
        assert "private" in (err or "")

    def test_validate_allows_nostr_url_with_public_relay_and_keeps_blocking_bad_relays(self):
        secret_key = "1" * 64
        # NIP-19 public test vector built with '+' so it does not trip secret scanners.
        bech32_key = "nsec1" + "vl029mgpspedva04g90vltkh6fvh240zqtv9k0t9af8935ke9laqsnlfe5"
        for key in (secret_key, bech32_key):
            assert validate_notification_url(f"nostr://{key}?relay=wss://relay.damus.io") == (True, None)
            assert validate_notification_url(f"nostr://{key}") == (True, None)
            valid, err = validate_notification_url(f"nostr://{key}?relay=ws://169.254.169.254")
            assert valid is False
            assert "169.254.169.254" in (err or "")
            assert key not in (err or "")

    def test_validate_does_not_echo_non_network_host_on_resolution_failure(self):
        valid, err = validate_notification_url("gotify://unresolvable-single-label-token/app-token")
        assert valid is False
        assert "unresolvable-single-label-token" not in (err or "")

    def test_validate_ssrf_loopback_targets_rejected(self):
        valid, err = validate_notification_url("json://127.0.0.1:8080/hook")
        assert valid is False
        assert "loopback" in (err or "").lower()

        valid, err = validate_notification_url("json://localhost:8080/hook")
        assert valid is False
        assert "loopback" in (err or "").lower()

        valid, err = validate_notification_url("json://[::1]:8080/hook")
        assert valid is False
        assert "loopback" in (err or "").lower()

        # Apprise 2 refuses this IPv4-compatible IPv6 form as an invalid address before the address check runs
        valid, err = validate_notification_url("json://[::127.0.0.1]:8080/hook")
        assert valid is False

    def test_validate_unresolvable_domains_rejected(self):
        valid, err = validate_notification_url("gotify://unresolvable-domain-987654321.invalid/token")
        assert valid is False
        assert "unable to resolve destination hostname" in (err or "").lower()

    def test_validate_ssrf_docker_ports_rejected(self):
        valid, err = validate_notification_url("json://192.168.1.50:2375/v1.41/containers/json")
        assert valid is False
        assert "blocked" in (err or "").lower() or "port" in (err or "").lower()

        valid, err = validate_notification_url("json://192.168.1.50:2376/v1.41/containers/json")
        assert valid is False
        assert "blocked" in (err or "").lower() or "port" in (err or "").lower()

    def test_validate_private_targets_toggle(self, monkeypatch):
        # Default allow_private=true allows private LAN targets
        monkeypatch.setenv("ALLOW_PRIVATE_NOTIFICATION_TARGETS", "true")
        valid, err = validate_notification_url("gotify://192.168.1.50:8080/token")
        assert valid is True
        assert err is None

        # When false, blocks private IP targets
        monkeypatch.setenv("ALLOW_PRIVATE_NOTIFICATION_TARGETS", "false")
        valid, err = validate_notification_url("gotify://192.168.1.50:8080/token")
        assert valid is False
        assert "private" in (err or "").lower()

    def test_mask_notification_url_scrubs_fallback_credentials(self):
        masked = mask_notification_url("http://user:secretPassword123@192.168.1.50/webhook")
        assert "secretPassword123" not in masked
        assert "***:***@192.168.1.50" in masked
        assert masked == "http://***:***@192.168.1.50/********"

        masked_custom = mask_notification_url("custom://admin:superSecretKey@myhost:8080/alert?api=1")
        assert "superSecretKey" not in masked_custom
        assert "***:***@myhost:8080" in masked_custom


# ===================================================================
# 2. Service Tests: Dispatch & Testing via Apprise
# ===================================================================

class TestNotifierService:

    @pytest.mark.asyncio
    async def test_test_channel_success(self):
        notifier = NotifierService()
        with patch("apprise.Apprise.notify", return_value=True):
            success, msg = await notifier.test_channel("discord://123456789/test_token")
            assert success is True
            assert "successfully" in msg.lower()

    @pytest.mark.asyncio
    async def test_test_channel_failure(self):
        notifier = NotifierService()
        with patch("apprise.Apprise.notify", return_value=False):
            success, msg = await notifier.test_channel("discord://123456789/test_token")
            assert success is False
            assert "rejected" in msg.lower() or "verify" in msg.lower()

    @pytest.mark.asyncio
    async def test_test_channel_invalid_url(self):
        notifier = NotifierService()
        success, msg = await notifier.test_channel("invalid://nothing")
        assert success is False
        assert "invalid" in msg.lower() or "unsupported" in msg.lower()

    @pytest.mark.asyncio
    async def test_test_channel_sanitizes_exception(self):
        notifier = NotifierService()
        with patch("apprise.Apprise.notify", side_effect=RuntimeError("Internal socket connection failed to 10.0.0.5:80")):
            success, msg = await notifier.test_channel("discord://123456789/test_token")
            assert success is False
            # Ensure raw internal details/stack traces are not leaked
            assert "10.0.0.5" not in msg
            assert "socket" not in msg.lower()
            assert "verify" in msg.lower() or "failed" in msg.lower()

    @pytest.mark.asyncio
    async def test_send_notification_to_all_channels(self, tmp_path):
        db_file = tmp_path / "logs.db"
        notifier = NotifierService(db_path=db_file)

        # Seed two channels: one enabled, one disabled
        with open_db(db_file) as conn:
            enc1 = encrypt_channel_url("discord://111/token1")
            enc2 = encrypt_channel_url("discord://222/token2")
            conn.execute(
                "INSERT INTO notification_channels (name, url, is_enabled, created_at, updated_at) VALUES (?, ?, 1, datetime('now'), datetime('now'))",
                ("Channel 1", enc1),
            )
            conn.execute(
                "INSERT INTO notification_channels (name, url, is_enabled, created_at, updated_at) VALUES (?, ?, 0, datetime('now'), datetime('now'))",
                ("Channel 2 Disabled", enc2),
            )
            conn.commit()

        with patch("apprise.Apprise.notify", return_value=True) as mock_notify:
            res = await notifier.send_notification(title="Alert", body="Disk full")
            assert res is True
            assert mock_notify.called

    @pytest.mark.asyncio
    async def test_send_notification_specific_channel(self, tmp_path):
        db_file = tmp_path / "logs.db"
        notifier = NotifierService(db_path=db_file)

        with open_db(db_file) as conn:
            enc1 = encrypt_channel_url("discord://111/token1")
            cur = conn.execute(
                "INSERT INTO notification_channels (name, url, is_enabled, created_at, updated_at) VALUES (?, ?, 1, datetime('now'), datetime('now'))",
                ("Target Channel", enc1),
            )
            conn.commit()
            cid = cur.lastrowid

        with patch("apprise.Apprise.notify", return_value=True) as mock_notify:
            res = await notifier.send_notification(title="Alert", body="Disk full", channel_id=cid)
            assert res is True
            assert mock_notify.called


# ===================================================================
# 3. API Integration Tests: CRUD and Test Endpoints
# ===================================================================

class TestNotificationsApi:

    @pytest.mark.asyncio
    async def test_crud_notification_channel(self, client: AsyncClient, auth_headers: dict, tmp_path: Path):
        # 1. Create channel
        create_payload = {
            "name": "Ops Discord",
            "url": "discord://123456789/my_real_secret_token",
            "is_enabled": True,
        }
        res = await client.post("/api/notifications/channels", json=create_payload, headers=auth_headers)
        assert res.status_code == 201
        data = res.json()
        assert data["name"] == "Ops Discord"
        assert data["is_enabled"] is True
        assert "my_real_secret_token" not in data["url"]
        channel_id = data["id"]

        # Verify ciphertext in database
        with open_db(tmp_path / "logs.db") as conn:
            stored = conn.execute("SELECT url FROM notification_channels WHERE id = ?", (channel_id,)).fetchone()[0]
        assert "my_real_secret_token" not in stored
        assert self._stored_url(tmp_path, channel_id) == "discord://123456789/my_real_secret_token"

        # 2. List channels
        list_res = await client.get("/api/notifications/channels", headers=auth_headers)
        assert list_res.status_code == 200
        channels = list_res.json()
        assert len(channels) >= 1
        found = [c for c in channels if c["id"] == channel_id]
        assert len(found) == 1
        assert found[0]["name"] == "Ops Discord"
        assert "my_real_secret_token" not in found[0]["url"]

        # 3. Update channel (toggle enabled, change name)
        update_payload = {
            "name": "Production Discord Alerts",
            "is_enabled": False,
        }
        update_res = await client.put(f"/api/notifications/channels/{channel_id}", json=update_payload, headers=auth_headers)
        assert update_res.status_code == 200
        updated_data = update_res.json()
        assert updated_data["name"] == "Production Discord Alerts"
        assert updated_data["is_enabled"] is False

        # 4. Delete channel
        del_res = await client.delete(f"/api/notifications/channels/{channel_id}", headers=auth_headers)
        assert del_res.status_code == 200

        # Verify not found after delete
        list_res2 = await client.get("/api/notifications/channels", headers=auth_headers)
        assert not any(c["id"] == channel_id for c in list_res2.json())

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sent_url", [None, "********", " ******** "])
    async def test_update_without_a_new_url_keeps_the_stored_url(
        self, client: AsyncClient, auth_headers: dict, tmp_path: Path, sent_url
    ):
        """No URL or the mask sent back keeps the stored URL; a new URL replaces it."""
        res = await client.post(
            "/api/notifications/channels",
            json={"name": "Ops", "url": "discord://123456789/kept_token"},
            headers=auth_headers,
        )
        channel_id = res.json()["id"]
        payload = {"name": "Ops renamed"} if sent_url is None else {"name": "Ops renamed", "url": sent_url}

        res = await client.put(f"/api/notifications/channels/{channel_id}", json=payload, headers=auth_headers)
        assert res.status_code == 200
        assert "kept_token" not in res.json()["url"]
        assert self._stored_url(tmp_path, channel_id) == "discord://123456789/kept_token"

        res = await client.put(
            f"/api/notifications/channels/{channel_id}",
            json={"url": "discord://123456789/new_token"},
            headers=auth_headers,
        )
        assert res.status_code == 200
        assert self._stored_url(tmp_path, channel_id) == "discord://123456789/new_token"

    @staticmethod
    def _stored_url(tmp_path: Path, channel_id: int) -> str:
        with open_db(tmp_path / "logs.db") as conn:
            row = conn.execute("SELECT url FROM notification_channels WHERE id = ?", (channel_id,)).fetchone()
        return decrypt_channel_url(row[0])

    @pytest.mark.asyncio
    async def test_create_channel_invalid_url_returns_400(self, client: AsyncClient, auth_headers: dict):
        payload = {
            "name": "Bad Target",
            "url": "notavalidscheme://test",
        }
        res = await client.post("/api/notifications/channels", json=payload, headers=auth_headers)
        assert res.status_code == 400

    @pytest.mark.asyncio
    async def test_create_channel_ssrf_metadata_blocked_returns_400(self, client: AsyncClient, auth_headers: dict):
        payload = {
            "name": "Metadata Exploit Target",
            "url": "json://169.254.169.254/latest/meta-data",
        }
        res = await client.post("/api/notifications/channels", json=payload, headers=auth_headers)
        assert res.status_code == 400
        assert "metadata" in res.json().get("detail", "").lower()

    @pytest.mark.asyncio
    async def test_create_channel_ssrf_docker_port_blocked_returns_400(self, client: AsyncClient, auth_headers: dict):
        payload = {
            "name": "Docker Socket Target",
            "url": "json://192.168.1.100:2375/v1.41/containers/json",
        }
        res = await client.post("/api/notifications/channels", json=payload, headers=auth_headers)
        assert res.status_code == 400
        assert "port" in res.json().get("detail", "").lower() or "blocked" in res.json().get("detail", "").lower()

    @pytest.mark.asyncio
    async def test_test_endpoint_with_raw_url(self, client: AsyncClient, auth_headers: dict):
        with patch("apprise.Apprise.notify", return_value=True):
            test_payload = {
                "url": "discord://123456789/valid_candidate_token",
            }
            res = await client.post("/api/notifications/test", json=test_payload, headers=auth_headers)
            assert res.status_code == 200
            data = res.json()
            assert data["success"] is True

    @pytest.mark.asyncio
    async def test_test_endpoint_with_channel_id(self, client: AsyncClient, auth_headers: dict):
        create_payload = {
            "name": "Test Target",
            "url": "discord://123456789/target_token",
        }
        res = await client.post("/api/notifications/channels", json=create_payload, headers=auth_headers)
        channel_id = res.json()["id"]

        with patch("apprise.Apprise.notify", return_value=True):
            test_payload = {"channel_id": channel_id}
            res = await client.post("/api/notifications/test", json=test_payload, headers=auth_headers)
            assert res.status_code == 200
            assert res.json()["success"] is True

    @pytest.mark.asyncio
    async def test_test_endpoint_decrypt_failure_hides_exception_text(
        self, client: AsyncClient, auth_headers: dict
    ):
        res = await client.post(
            "/api/notifications/channels",
            json={"name": "Test Target", "url": "discord://123456789/target_token"},
            headers=auth_headers,
        )
        channel_id = res.json()["id"]

        secret_error = "InvalidToken key material abc123"
        with patch(
            "app.api.notifications.decrypt_channel_url", side_effect=ValueError(secret_error)
        ), patch("app.api.notifications.logger") as mock_logger:
            res = await client.post(
                "/api/notifications/test", json={"channel_id": channel_id}, headers=auth_headers
            )
        assert res.status_code == 500
        assert secret_error not in res.json()["detail"]
        assert "server logs" in res.json()["detail"]
        mock_logger.exception.assert_called_once()

    @pytest.mark.asyncio
    async def test_unauthenticated_requests_rejected(self, client: AsyncClient):
        res = await client.get("/api/notifications/channels")
        assert res.status_code in (401, 403)

    def test_pushover_formatting_configures_html_and_converts_markdown(self):
        """Verify that Pushover targets receive html=1 and markdown converted to rich HTML tags."""
        from app.services.notifier import _sync_send_notification
        import apprise

        dispatched_payloads = []

        def fake_send(payload):
            dispatched_payloads.append(payload)
            return True

        with patch("apprise.plugins.pushover.NotifyPushover._send", side_effect=fake_send):
            success = _sync_send_notification(
                urls=["pover://user@token"],
                title="Alert Title",
                body="**Alert: Auth Spike**\n\n**IP:** 10.0.0.1\n\n**Log:**\nFailed login",
                body_format=apprise.NotifyFormat.MARKDOWN,
            )
            assert success is True
            assert len(dispatched_payloads) == 1
            payload = dispatched_payloads[0]
            assert payload.get("html") == 1
            assert "<b>Alert: Auth Spike</b>" in payload.get("message")
            assert "**Alert:" not in payload.get("message")

    def test_pushover_removes_newline_gaps_between_fields(self):
        """Verify that Pushover targets have newline gaps removed between fields."""
        from app.services.notifier import _sync_send_notification
        import apprise

        dispatched_payloads = []

        def fake_send(payload):
            dispatched_payloads.append(payload)
            return True

        body = (
            "**Host:** homelab-host\n"
            "**App:** testapp\n"
            "**Log:** [ERROR] failed\n"
            "**AI Analysis:** System recovery active\n"
            "[View in LogShed](http://10.0.0.1/operations/history?id=42)"
        )

        with patch("apprise.plugins.pushover.NotifyPushover._send", side_effect=fake_send):
            success = _sync_send_notification(
                urls=["pover://user@token"],
                title="Error Alert",
                body=body,
                body_format=apprise.NotifyFormat.MARKDOWN,
            )
            assert success is True
            assert len(dispatched_payloads) == 1
            msg = dispatched_payloads[0].get("message")
            assert dispatched_payloads[0].get("html") == 1
            assert "<b>Host:</b> homelab-host\n<b>App:</b> testapp" in msg
            assert '<a href="http://10.0.0.1/operations/history?id=42">View in LogShed</a>' in msg
            assert "<br" not in msg
            assert msg.startswith("<b>Host:</b>")
            # Verify lock screen plain text retains clean line breaks and tidy label
            import re
            plain_text = re.sub(r"<[^>]+>", "", msg)
            assert "Host: homelab-host\nApp: testapp" in plain_text
            assert "View in LogShed" in plain_text

    def test_incident_link_builders_and_apprise_format_conversions(self):
        """All four notification builders use tidy Markdown links that convert cleanly across Apprise formats."""
        from types import SimpleNamespace
        from apprise.common import NotifyFormat
        from apprise.conversion import convert_between
        from app.services.alert_incident import (
            AiEnrichment,
            AlertFacts,
            format_alert_notification,
            format_incident_link,
        )
        from app.services.new_pattern_alerts import PatternInfo, new_pattern_notification
        from app.services.silence_watcher import (
            QuietReport,
            RecoveryReport,
            WatchedSource,
            recovery_notification,
            silence_notification,
        )

        # Shared helper edge cases
        assert format_incident_link("") == ""
        assert format_incident_link("   ") == ""
        assert format_incident_link("https://logshed.lan/") == "[View in LogShed](https://logshed.lan/operations/history)"
        assert (
            format_incident_link("https://logshed.lan/", 99)
            == "[View in LogShed](https://logshed.lan/operations/history?id=99)"
        )

        rule = SimpleNamespace(
            name="Test Rule",
            rule_type="threshold",
            threshold_count=1,
            window_seconds=60,
            ai_enrichment=False,
        )
        facts = AlertFacts(log_count=1, host="web-1", app="nginx", sample_log="502 Bad Gateway", sample_log_id=1)
        ai_off = AiEnrichment(enabled=False)

        # 1. format_alert_notification
        _, body_with_id = format_alert_notification(rule, facts, ai_off, 12, "https://logshed.lan/")
        assert body_with_id.endswith("[View in LogShed](https://logshed.lan/operations/history?id=12)")
        assert "**Link:**" not in body_with_id
        _, body_no_id = format_alert_notification(rule, facts, ai_off, None, "https://logshed.lan")
        assert body_no_id.endswith("[View in LogShed](https://logshed.lan/operations/history)")
        _, body_no_url = format_alert_notification(rule, facts, ai_off, 12, "")
        assert "View in LogShed" not in body_no_url

        # 2. silence_notification
        source = WatchedSource(key="alias:nas", name="nas", kind="alias")
        quiet_report = QuietReport(source=source, last_seen_us=None)
        _, silence_with_id = silence_notification(rule, [quiet_report], 1_000_000, 34, "https://logshed.lan/")
        assert silence_with_id.endswith("[View in LogShed](https://logshed.lan/operations/history?id=34)")
        assert "**Link:**" not in silence_with_id
        _, silence_no_id = silence_notification(rule, [quiet_report], 1_000_000, None, "https://logshed.lan")
        assert silence_no_id.endswith("[View in LogShed](https://logshed.lan/operations/history)")
        _, silence_no_url = silence_notification(rule, [quiet_report], 1_000_000, 34, "")
        assert "View in LogShed" not in silence_no_url

        # 3. recovery_notification
        rec_report = RecoveryReport(source=source, quiet_from_us=None, back_at_us=2_000_000)
        _, rec_with_id = recovery_notification(rule, [rec_report], 56, "https://logshed.lan/")
        assert rec_with_id.endswith("[View in LogShed](https://logshed.lan/operations/history?id=56)")
        assert "**Link:**" not in rec_with_id
        _, rec_no_id = recovery_notification(rule, [rec_report], None, "https://logshed.lan")
        assert rec_no_id.endswith("[View in LogShed](https://logshed.lan/operations/history)")
        _, rec_no_url = recovery_notification(rule, [rec_report], 56, "")
        assert "View in LogShed" not in rec_no_url

        # 4. new_pattern_notification
        info = PatternInfo(
            id=1,
            app_name="nginx",
            template="upstream timed out",
            sample_message="upstream timed out",
            min_severity=3,
            first_seen="2026-12-20T00:00:00Z",
            last_seen="2026-12-20T00:01:00Z",
            total_count=2,
            hosts=[("web-1", "")],
        )
        _, np_with_id = new_pattern_notification(rule, [info], None, None, 78, "https://logshed.lan/")
        assert np_with_id.endswith("[View in LogShed](https://logshed.lan/operations/history?id=78)")
        assert "**Link:**" not in np_with_id
        _, np_no_id = new_pattern_notification(rule, [info], None, None, None, "https://logshed.lan")
        assert np_no_id.endswith("[View in LogShed](https://logshed.lan/operations/history)")
        _, np_no_url = new_pattern_notification(rule, [info], None, None, 78, "")
        assert "View in LogShed" not in np_no_url

        # Apprise conversion across Markdown, HTML, and plain text (URL never dropped)
        md_out = convert_between(NotifyFormat.MARKDOWN, NotifyFormat.MARKDOWN, body_with_id)
        assert "[View in LogShed](https://logshed.lan/operations/history?id=12)" in md_out

        html_out = convert_between(NotifyFormat.MARKDOWN, NotifyFormat.HTML, body_with_id)
        assert '<a href="https://logshed.lan/operations/history?id=12">View in LogShed</a>' in html_out

        text_out = convert_between(NotifyFormat.MARKDOWN, NotifyFormat.TEXT, body_with_id)
        assert "https://logshed.lan/operations/history?id=12" in text_out
        assert "View in LogShed" in text_out

    def test_notification_worker_pool_configuration(self):
        """Verify that the notification thread pool is configured with 4 workers and proper thread prefix."""
        import threading
        from concurrent.futures import ThreadPoolExecutor
        from app.services.notifier import get_notification_executor

        executor = get_notification_executor()
        assert isinstance(executor, ThreadPoolExecutor)
        assert executor._max_workers == 4
        assert executor._thread_name_prefix == "logshed-notifier"

        # Verify thread prefix on running thread
        def _get_thread_name():
            return threading.current_thread().name

        future = executor.submit(_get_thread_name)
        thread_name = future.result(timeout=2.0)
        assert thread_name.startswith("logshed-notifier")

    def test_notification_worker_pool_shutdown(self):
        """Verify shutdown_notifier_executor terminates executor and get_notification_executor refreshes."""
        from app.services.notifier import (
            get_notification_executor,
            shutdown_notifier_executor,
        )

        executor = get_notification_executor()
        shutdown_notifier_executor(wait=True)
        assert executor._shutdown is True

        # Calling get_notification_executor creates a fresh active pool
        fresh_executor = get_notification_executor()
        assert fresh_executor is not executor
        assert fresh_executor._shutdown is False
        assert fresh_executor._thread_name_prefix == "logshed-notifier"


class TestDigestChannelDelete:

    @pytest.mark.asyncio
    async def test_deleting_digest_channel_clears_digest_setting(self, client: AsyncClient, auth_headers: dict):
        res = await client.post(
            "/api/notifications/channels",
            json={"name": "Digest Target", "url": "discord://123456789/digest_token", "is_enabled": True},
            headers=auth_headers,
        )
        assert res.status_code == 201
        channel_id = res.json()["id"]

        save = await client.post(
            "/api/settings",
            json={"daily_digest_channel_id": channel_id},
            headers=auth_headers,
        )
        assert save.status_code == 200
        before = await client.get("/api/settings", headers=auth_headers)
        assert before.json()["daily_digest_channel_id"] == channel_id

        del_res = await client.delete(f"/api/notifications/channels/{channel_id}", headers=auth_headers)
        assert del_res.status_code == 200

        after = await client.get("/api/settings", headers=auth_headers)
        assert after.json()["daily_digest_channel_id"] is None

    @pytest.mark.asyncio
    async def test_deleting_other_channel_keeps_digest_setting(self, client: AsyncClient, auth_headers: dict):
        ids = []
        for name in ("Keep Target", "Other Target"):
            res = await client.post(
                "/api/notifications/channels",
                json={"name": name, "url": "discord://123456789/some_token", "is_enabled": True},
                headers=auth_headers,
            )
            ids.append(res.json()["id"])
        await client.post("/api/settings", json={"daily_digest_channel_id": ids[0]}, headers=auth_headers)

        await client.delete(f"/api/notifications/channels/{ids[1]}", headers=auth_headers)

        after = await client.get("/api/settings", headers=auth_headers)
        assert after.json()["daily_digest_channel_id"] == ids[0]


# ===================================================================
# SSRF pinning, event loop safety and log scrubbing
# ===================================================================

_PUBLIC_IP = "93.184.216.34"


def _fake_addrinfo(ip: str, port):
    import socket as socket_mod

    family = socket_mod.AF_INET6 if ":" in ip else socket_mod.AF_INET
    sockaddr = (ip, int(port or 0), 0, 0) if family == socket_mod.AF_INET6 else (ip, int(port or 0))
    return [(family, socket_mod.SOCK_STREAM, 6, "", sockaddr)]


class TestNotifierDestinationHardening:

    def test_fixed_endpoint_plugin_self_hosted_host_is_validated(self):
        """notica:// with a path is self-hosted and posts to the URL host, so that host is checked too."""
        def resolver(host, port, *args, **kwargs):
            ip = "169.254.169.254" if host == "169.254.169.254.nip.io" else _PUBLIC_IP
            return _fake_addrinfo(ip, port)

        with patch("_socket.getaddrinfo", side_effect=resolver):
            valid, err = validate_notification_url("notica://169.254.169.254.nip.io/x/token")
        assert valid is False
        assert "169.254" in err

    def test_fixed_endpoint_plugin_token_host_is_not_resolved_as_a_destination(self):
        """Token-like hosts of fixed-endpoint plugins (Discord webhook IDs) are not treated as destinations."""
        seen_hosts = []

        def resolver(host, port, *args, **kwargs):
            seen_hosts.append(host)
            return _fake_addrinfo(_PUBLIC_IP, port)

        with patch("_socket.getaddrinfo", side_effect=resolver):
            valid, err = validate_notification_url("discord://2130706433/abcdefghij")
        assert valid is True, err
        assert "2130706433" not in seen_hosts

    def test_dispatch_still_connects_to_public_destination(self):
        import socket as socket_mod
        from app.services.notifier import _sync_send_notification

        with patch("_socket.getaddrinfo", side_effect=lambda host, port, *a, **k: _fake_addrinfo(_PUBLIC_IP, port)):
            with patch.object(socket_mod.socket, "connect", side_effect=ConnectionRefusedError("refused")) as mock_connect:
                _sync_send_notification(["json://hooks.example.com:8080/hook"], "Alert", "Body")

        assert (_PUBLIC_IP, 8080) in [c.args[0] for c in mock_connect.call_args_list]

    @staticmethod
    def _answer_with_a_redirect(seen: list):
        """HTTPAdapter.send stand-in: the first request is redirected (307) to another public address."""
        import requests

        def fake_send(self, request, **kwargs):
            seen.append(request.url)
            resp = requests.Response()
            resp.request = request
            resp.url = request.url
            resp._content = b""
            resp.status_code = 307 if len(seen) == 1 else 200
            if len(seen) == 1:
                resp.headers["Location"] = "http://93.184.215.15/next"
            return resp

        return patch("requests.adapters.HTTPAdapter.send", fake_send)

    @pytest.mark.parametrize("path", ["dispatch", "test_channel"])
    def test_sends_do_not_follow_redirects(self, path):
        from app.services.notifier import _sync_send_notification, _sync_test_channel

        seen: list = []
        with self._answer_with_a_redirect(seen):
            if path == "dispatch":
                ok = _sync_send_notification([f"json://{_PUBLIC_IP}/hook"], "t", "b")
            else:
                ok = _sync_test_channel(f"json://{_PUBLIC_IP}/hook", "t", "b")[0]
        assert ok is False
        assert seen == [f"http://{_PUBLIC_IP}/hook"]

    def test_a_url_with_redirect_yes_follows_them(self):
        from app.services.notifier import _sync_send_notification

        seen: list = []
        with self._answer_with_a_redirect(seen):
            ok = _sync_send_notification([f"json://{_PUBLIC_IP}/hook?redirect=yes"], "t", "b")
        assert ok is True
        assert seen == [f"http://{_PUBLIC_IP}/hook", "http://93.184.215.15/next"]

    def test_several_targets_are_all_sent_to_and_one_failure_fails_the_send(self):
        import requests
        from app.services.notifier import _sync_send_notification

        seen: list = []

        def fake_send(self, request, **kwargs):
            seen.append(request.url)
            resp = requests.Response()
            resp.request = request
            resp.url = request.url
            resp._content = b"{}"
            resp.status_code = 500 if request.url.endswith("/bad") else 200
            return resp

        urls = [f"json://{_PUBLIC_IP}/good", f"json://{_PUBLIC_IP}/bad", "pover://" + "u" * 30 + "@" + "a" * 30]
        with patch("requests.adapters.HTTPAdapter.send", fake_send):
            ok = _sync_send_notification(urls, "Alert", "<p>Body</p>", body_format="html")
        assert ok is False
        assert f"http://{_PUBLIC_IP}/good" in seen and f"http://{_PUBLIC_IP}/bad" in seen
        assert any("pushover" in url for url in seen)

    def test_sends_use_apprise_default_send_mode(self):
        from app.services.notifier import _new_dispatch_apprise

        assert _new_dispatch_apprise().asset.async_mode is True

    @pytest.mark.asyncio
    async def test_test_channel_validates_off_the_event_loop(self):
        import threading
        import app.services.notifier as notifier_mod

        loop_thread = threading.get_ident()
        threads = []

        def recording_validate(url):
            threads.append(threading.get_ident())
            return False, "blocked in test"

        with patch.object(notifier_mod, "validate_notification_url", side_effect=recording_validate):
            success, msg = await NotifierService().test_channel("json://example.com/hook")

        assert success is False
        assert msg == "blocked in test"
        assert threads and loop_thread not in threads

    @pytest.mark.parametrize(
        "error_text",
        [
            "POST https://discord.com/api/webhooks/123456/SuperSecretToken123 failed",
            "HTTPSConnectionPool(host='discord.com', port=443): Max retries exceeded with url: "
            "/api/webhooks/123456/SuperSecretToken123 (Caused by NewConnectionError)",
            "bad request token=SuperSecretToken123",
        ],
    )
    @pytest.mark.parametrize("path", ["dispatch", "test_channel"])
    def test_apprise_errors_are_logged_without_secrets(self, caplog, error_text, path):
        import logging
        from app.services.notifier import _sync_send_notification, _sync_test_channel

        url = "discord://123456/SuperSecretToken123"
        with patch("_socket.getaddrinfo", side_effect=lambda host, port, *a, **k: _fake_addrinfo(_PUBLIC_IP, port)):
            with patch("apprise.Apprise.notify", side_effect=RuntimeError(error_text)):
                with caplog.at_level(logging.DEBUG, logger="app.services.notifier"):
                    if path == "dispatch":
                        assert _sync_send_notification([url], "t", "b") is False
                    else:
                        assert _sync_test_channel(url, "t", "b")[0] is False

        records = [r for r in caplog.records if r.name == "app.services.notifier"]
        assert records
        for record in records:
            assert "SuperSecretToken123" not in record.getMessage()
            assert not record.exc_info
