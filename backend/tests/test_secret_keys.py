"""
Tests for the keys derived from the master key (one for session cookies, one for stored secrets),
their AES-256-GCM token format, the slow derivation of passphrase keys, and the upgrades that
re-encrypt stored secrets (schema 4 from the pre-1.4.0 key, schema 6 from the 1.4.0 to 1.5.x key).
"""

import base64
import hashlib
import json
import logging
import time
from pathlib import Path
from unittest import mock

import pytest
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import app.core.migrations as migrations_mod
from app.core import security
from app.core.migrations import MIGRATIONS, get_user_version, run_migrations
from app.core.security import (
    GCM_PREFIX,
    create_session_token,
    decrypt_value,
    encrypt_value,
    get_fernet_secrets_key,
    get_legacy_fernet,
    get_or_create_master_key,
    reset_crypto_cache,
    verify_session_token,
)
from tests.db_helpers import open_db

PASSPHRASE = "correct horse battery staple"


@pytest.fixture(autouse=True)
def key_env(tmp_path: Path, monkeypatch):
    reset_crypto_cache()
    key_file = tmp_path / ".secret_key"
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "logs.db"))
    monkeypatch.setenv("SECRET_KEY_PATH", str(key_file))
    monkeypatch.setenv("AUTO_BACKUP_ON_MIGRATION", "false")
    monkeypatch.delenv("LOGSHED_SECRET_KEY", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    yield key_file
    reset_crypto_cache()


def _legacy_session_token() -> str:
    """A session cookie as LogShed 1.3.x made it: signed with the master key itself."""
    now = time.time()
    payload = {"user_id": 1, "iat": now, "exp": now + 3600, "iss": "logshed"}
    return get_legacy_fernet().encrypt(json.dumps(payload).encode()).decode()


def _fernet_session_token_1_5(raw_master: bytes) -> str:
    """A session cookie as LogShed 1.4.0 to 1.5.x made it: Fernet under the "session cookies 1" key."""
    now = time.time()
    payload = {"user_id": 1, "iat": now, "exp": now + 3600, "iss": "logshed", "sv": 0}
    key = security._hkdf(security._master_secret(raw_master), b"LogShed session cookies 1")
    return Fernet(base64.urlsafe_b64encode(key)).encrypt(json.dumps(payload).encode()).decode()


def _gcm_body(token: str) -> bytes:
    text = token[len(GCM_PREFIX):]
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _gcm_token(body: bytes) -> str:
    return GCM_PREFIX + base64.urlsafe_b64encode(body).rstrip(b"=").decode()


class TestDerivedKeys:

    def test_session_and_secrets_keys_differ_from_each_other_and_from_the_master_key(self, key_env):
        master = get_or_create_master_key(key_env)
        keys = security._keys()
        cookie = create_session_token()
        stored = encrypt_value("x")

        assert security._gcm_decrypt(keys.secrets, cookie) is None
        assert security._gcm_decrypt(keys.session, stored) is None
        from_master = security._gcm_encrypt(AESGCM(base64.urlsafe_b64decode(master)), b"x")
        assert security._gcm_decrypt(keys.secrets, from_master) is None
        assert security._gcm_decrypt(keys.session, from_master) is None

    def test_a_stored_secret_is_not_a_session_cookie(self, key_env):
        get_or_create_master_key(key_env)
        now = time.time()
        payload = json.dumps({"user_id": 1, "iat": now, "exp": now + 3600, "iss": "logshed", "sv": 0})
        assert verify_session_token(encrypt_value(payload)) is None
        assert verify_session_token(create_session_token()) is not None

    def test_a_session_cookie_cannot_be_read_as_a_stored_secret(self, key_env):
        get_or_create_master_key(key_env)
        with pytest.raises(ValueError):
            decrypt_value(create_session_token())

    def test_a_1_3_session_cookie_is_refused(self, key_env):
        """Every browser signs in again once after the upgrade."""
        get_or_create_master_key(key_env)
        assert verify_session_token(_legacy_session_token()) is None

    @pytest.mark.parametrize("master", ["generated", "passphrase"])
    def test_a_1_5_fernet_session_cookie_is_refused(self, key_env, monkeypatch, master):
        """2.0.0 reads only the AES-256-GCM cookie, so every browser signs in again once."""
        if master == "passphrase":
            monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE)
            raw = PASSPHRASE.encode()
        else:
            get_or_create_master_key(key_env)
            raw = key_env.read_bytes().strip()
        get_or_create_master_key(key_env)
        old = _fernet_session_token_1_5(raw)
        assert old.startswith("gAAAAA")
        assert verify_session_token(old) is None

    def test_a_secret_stored_by_1_5_is_still_read(self, key_env):
        get_or_create_master_key(key_env)
        old = get_fernet_secrets_key().encrypt(b"sk-ant-api03-EXAMPLE").decode()
        assert decrypt_value(old) == "sk-ant-api03-EXAMPLE"

    def test_the_key_file_is_unchanged_and_the_keys_survive_a_restart(self, key_env):
        get_or_create_master_key(key_env)
        file_before = key_env.read_bytes()
        stored = encrypt_value("sk-test-value")
        cookie = create_session_token()

        reset_crypto_cache()
        get_or_create_master_key(key_env)

        assert key_env.read_bytes() == file_before
        assert decrypt_value(stored) == "sk-test-value"
        assert verify_session_token(cookie) is not None

    def test_a_secret_stored_before_the_upgrade_is_still_read(self, key_env):
        get_or_create_master_key(key_env)
        legacy = get_legacy_fernet().encrypt(b"https://hooks.example/abc").decode()
        assert decrypt_value(legacy) == "https://hooks.example/abc"


class TestTokenFormat:

    def test_round_trip_and_format(self, key_env):
        get_or_create_master_key(key_env)
        text = "tgram://123456:EXAMPLE/987654 \u00e9\u4e2d"
        token = encrypt_value(text)
        assert token.startswith(GCM_PREFIX)
        assert not token.startswith("gAAAAA")
        assert "=" not in token
        body = _gcm_body(token)
        assert body[0] == 2
        assert len(body) == 1 + 12 + len(text.encode()) + 16
        assert decrypt_value(token) == text

    def test_the_same_value_encrypts_differently_each_time(self, key_env):
        get_or_create_master_key(key_env)
        first, second = encrypt_value("sk-test-value"), encrypt_value("sk-test-value")
        assert first != second
        assert _gcm_body(first)[1:13] != _gcm_body(second)[1:13]

    def test_an_empty_value_stays_empty(self, key_env):
        assert encrypt_value("") == ""
        assert decrypt_value("") == ""

    @pytest.mark.parametrize("where", ["version", "nonce", "ciphertext", "tag"])
    def test_a_changed_byte_is_refused(self, key_env, where):
        get_or_create_master_key(key_env)
        stored = encrypt_value("sk-test-value")
        cookie = create_session_token()
        for token, refused in ((stored, lambda t: pytest.raises(ValueError, decrypt_value, t)),
                               (cookie, lambda t: verify_session_token(t) is None)):
            body = bytearray(_gcm_body(token))
            index = {"version": 0, "nonce": 5, "ciphertext": 14, "tag": len(body) - 1}[where]
            body[index] ^= 0x01
            assert refused(_gcm_token(bytes(body)))

    def test_a_truncated_token_is_refused(self, key_env):
        get_or_create_master_key(key_env)
        stored = encrypt_value("sk-test-value")
        cookie = create_session_token()
        for cut in (1, 4, 22, len(stored) - len(GCM_PREFIX)):
            with pytest.raises(ValueError):
                decrypt_value(stored[:-cut])
        for cut in (1, 4, 22, len(cookie) - len(GCM_PREFIX)):
            assert verify_session_token(cookie[:-cut]) is None
        # A body shorter than version, nonce and tag
        with pytest.raises(ValueError):
            decrypt_value(_gcm_token(b"\x02" + bytes(27)))

    def test_characters_outside_the_alphabet_are_refused_not_skipped(self, key_env):
        get_or_create_master_key(key_env)
        stored = encrypt_value("sk-test-value")
        cookie = create_session_token()
        for bad in ("!", "+", "/", " ", "="):
            middle = len(GCM_PREFIX) + 8
            with pytest.raises(ValueError):
                decrypt_value(stored[:middle] + bad + stored[middle:])
            assert verify_session_token(cookie[:middle] + bad + cookie[middle:]) is None

    def test_the_standard_alphabet_spelling_is_refused(self, key_env):
        """"+" and "/" decode to the same bytes as "-" and "_", so they would give a second spelling."""
        get_or_create_master_key(key_env)
        for _ in range(20):
            cookie = create_session_token()
            body = cookie[len(GCM_PREFIX):]
            if "-" in body or "_" in body:
                break
        respelled = GCM_PREFIX + body.replace("-", "+").replace("_", "/")
        assert verify_session_token(cookie) is not None
        assert verify_session_token(respelled) is None

    def test_another_master_key_reads_nothing(self, key_env, monkeypatch):
        get_or_create_master_key(key_env)
        stored = encrypt_value("sk-test-value")
        cookie = create_session_token()
        monkeypatch.setenv("LOGSHED_SECRET_KEY", Fernet.generate_key().decode())
        reset_crypto_cache()
        get_or_create_master_key(key_env)
        with pytest.raises(ValueError):
            decrypt_value(stored)
        assert verify_session_token(cookie) is None


class TestPassphraseKeys:

    def test_a_generated_key_skips_scrypt(self, key_env, monkeypatch):
        monkeypatch.setattr(security.hashlib, "scrypt", mock.Mock(side_effect=AssertionError("scrypt called")))
        get_or_create_master_key(key_env)
        monkeypatch.setenv("LOGSHED_SECRET_KEY", Fernet.generate_key().decode())
        reset_crypto_cache()
        get_or_create_master_key(key_env)

    def test_a_passphrase_goes_through_scrypt_with_the_fixed_salt(self, key_env, monkeypatch):
        monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE)
        calls = []
        real_scrypt = hashlib.scrypt

        def _recording_scrypt(password, **kwargs):
            calls.append((password, kwargs))
            return real_scrypt(password, **kwargs)

        monkeypatch.setattr(security.hashlib, "scrypt", _recording_scrypt)
        get_or_create_master_key(key_env)

        ((password, kwargs),) = calls
        assert password == PASSPHRASE.encode()
        assert kwargs["salt"] == b"LogShed passphrase key 1"
        assert (kwargs["n"], kwargs["r"], kwargs["p"], kwargs["dklen"]) == (security.SCRYPT_N, 8, 1, 32)
        # No key file is written for a key given in the environment
        assert not key_env.exists()

    def test_a_passphrase_written_to_the_key_file_also_goes_through_scrypt(self, key_env, monkeypatch):
        key_env.write_text(PASSPHRASE)
        scrypt = mock.Mock(wraps=hashlib.scrypt)
        monkeypatch.setattr(security.hashlib, "scrypt", scrypt)
        get_or_create_master_key(key_env)
        assert scrypt.call_count == 1

    def test_the_same_passphrase_gives_the_same_keys_on_another_machine(self, key_env, monkeypatch):
        monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE)
        get_or_create_master_key(key_env)
        stored = encrypt_value("sk-test-value")
        cookie = create_session_token()

        reset_crypto_cache()
        get_or_create_master_key(key_env)
        assert decrypt_value(stored) == "sk-test-value"
        assert verify_session_token(cookie) is not None

        monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE + " ")  # surrounding spaces are ignored, as before
        reset_crypto_cache()
        get_or_create_master_key(key_env)
        assert decrypt_value(stored) == "sk-test-value"

    def test_secret_key_is_read_and_comes_before_its_old_name(self, key_env, monkeypatch):
        """2.0.0 dropped the LOGSHED_ prefix: the old name still works, the new one wins, a blank one is skipped."""
        monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE)
        get_or_create_master_key(key_env)
        stored = encrypt_value("sk-test-value")

        monkeypatch.delenv("LOGSHED_SECRET_KEY")
        monkeypatch.setenv("SECRET_KEY", PASSPHRASE)
        reset_crypto_cache()
        get_or_create_master_key(key_env)
        assert decrypt_value(stored) == "sk-test-value"
        assert not key_env.exists()

        monkeypatch.setenv("LOGSHED_SECRET_KEY", "another passphrase")
        reset_crypto_cache()
        get_or_create_master_key(key_env)
        assert decrypt_value(stored) == "sk-test-value"

        monkeypatch.setenv("SECRET_KEY", "  ")
        monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE)
        reset_crypto_cache()
        get_or_create_master_key(key_env)
        assert decrypt_value(stored) == "sk-test-value"

    def test_another_passphrase_reads_nothing(self, key_env, monkeypatch):
        monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE)
        get_or_create_master_key(key_env)
        stored = encrypt_value("sk-test-value")

        monkeypatch.setenv("LOGSHED_SECRET_KEY", "another passphrase")
        reset_crypto_cache()
        get_or_create_master_key(key_env)
        with pytest.raises(ValueError):
            decrypt_value(stored)

    def test_reading_the_same_key_again_does_not_run_scrypt_again(self, key_env, monkeypatch):
        """Start-up reads the key before an upgrade and again when the services start."""
        monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE)
        scrypt = mock.Mock(wraps=hashlib.scrypt)
        monkeypatch.setattr(security.hashlib, "scrypt", scrypt)
        get_or_create_master_key(key_env)
        get_or_create_master_key(key_env)
        assert scrypt.call_count == 1

        monkeypatch.setenv("LOGSHED_SECRET_KEY", "another passphrase")
        get_or_create_master_key(key_env)
        assert scrypt.call_count == 2

    def test_production_cost_is_2_to_the_17(self, fast_passphrase_kdf):
        """128 MiB once per start: OWASP's minimum for scrypt (the tests run with a lower cost)."""
        assert fast_passphrase_kdf == 2**17
        assert 128 * fast_passphrase_kdf * security.SCRYPT_R == 128 * 1024**2


# ===================================================================
# The upgrade to schema 4 re-encrypts the stored secrets
# ===================================================================

def _v3_database(path: Path) -> None:
    with mock.patch.object(migrations_mod, "MIGRATIONS", MIGRATIONS[:3]):
        run_migrations(path)


def _seed_legacy_secrets(path: Path) -> dict[str, str]:
    """A 1.3.x database's secrets, encrypted with the master key as 1.3.x did. Returns the plain values."""
    legacy = get_legacy_fernet()

    def enc(text: str) -> str:
        return legacy.encrypt(text.encode()).decode()

    plain = {
        "ai_api_key": "sk-ant-api03-EXAMPLEEXAMPLE",
        "ai_api_key_openai": "sk-proj-EXAMPLEEXAMPLE",
        "channel": "tgram://123456:EXAMPLE/987654",
        "client_key": "-----BEGIN PRIVATE KEY-----\nEXAMPLE\n-----END PRIVATE KEY-----",
    }
    with open_db(path) as conn:
        for key in ("ai_api_key", "ai_api_key_openai"):
            conn.execute(
                "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES (?, ?, datetime('now'), 1)",
                (key, enc(plain[key])),
            )
        conn.execute(
            "INSERT OR REPLACE INTO system_settings (key, value, updated_at, is_encrypted) VALUES ('server_name', 'nas', datetime('now'), 0)"
        )
        conn.execute(
            "INSERT INTO notification_channels (name, url, is_enabled, created_at, updated_at) VALUES ('Phone', ?, 1, datetime('now'), datetime('now'))",
            (enc(plain["channel"]),),
        )
        conn.execute(
            "INSERT INTO docker_endpoints (name, url, source_alias, enabled, tls_enabled, client_key, created_at, updated_at) "
            "VALUES ('NAS', 'tcp://10.0.0.5:2376', 'nas-docker', 1, 1, ?, datetime('now'), datetime('now'))",
            (enc(plain["client_key"]),),
        )
    return plain


def _stored(path: Path) -> dict[str, str]:
    with open_db(path) as conn:
        values = dict(conn.execute("SELECT key, value FROM system_settings WHERE key IN ('ai_api_key', 'ai_api_key_openai', 'server_name')"))
        values["channel"] = conn.execute("SELECT url FROM notification_channels WHERE name = 'Phone'").fetchone()[0]
        values["client_key"] = conn.execute("SELECT client_key FROM docker_endpoints WHERE name = 'NAS'").fetchone()[0]
        return values


class TestReencryptionAtUpgrade:

    @pytest.mark.parametrize("master", ["generated", "passphrase"])
    def test_every_stored_secret_moves_to_the_secrets_key(self, tmp_path, key_env, monkeypatch, master):
        if master == "passphrase":
            monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE)
        get_or_create_master_key(key_env)
        db = tmp_path / "logs.db"
        _v3_database(db)
        plain = _seed_legacy_secrets(db)
        before = _stored(db)

        run_migrations(db)

        after = _stored(db)
        with open_db(db) as conn:
            assert get_user_version(conn) == len(MIGRATIONS)
        assert after["server_name"] == "nas"
        for name, text in plain.items():
            assert after[name] != before[name]
            assert after[name].startswith(GCM_PREFIX)
            assert decrypt_value(after[name]) == text

    def test_a_secret_no_key_reads_is_left_as_it_is_with_a_warning(self, tmp_path, key_env, caplog):
        get_or_create_master_key(key_env)
        db = tmp_path / "logs.db"
        _v3_database(db)
        _seed_legacy_secrets(db)
        foreign = Fernet(Fernet.generate_key()).encrypt(b"from another key").decode()
        with open_db(db) as conn:
            conn.execute("UPDATE notification_channels SET url = ? WHERE name = 'Phone'", (foreign,))

        with caplog.at_level(logging.WARNING, logger="app.core.migrations"):
            run_migrations(db)

        after = _stored(db)
        assert after["channel"] == foreign
        assert decrypt_value(after["ai_api_key"]) == "sk-ant-api03-EXAMPLEEXAMPLE"
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any("notification_channels.url" in w for w in warnings)
        assert not any("from another key" in w for w in warnings)

    def test_a_secret_already_under_the_new_key_is_not_touched(self, tmp_path, key_env):
        get_or_create_master_key(key_env)
        db = tmp_path / "logs.db"
        _v3_database(db)
        _seed_legacy_secrets(db)
        current = encrypt_value("sk-already-new")
        with open_db(db) as conn:
            conn.execute("UPDATE system_settings SET value = ? WHERE key = 'ai_api_key'", (current,))

        run_migrations(db)

        assert _stored(db)["ai_api_key"] == current

    def test_a_restored_1_3_backup_is_re_encrypted_again(self, tmp_path, key_env):
        """Going back by a restore and upgrading again works like the first upgrade."""
        get_or_create_master_key(key_env)
        db = tmp_path / "logs.db"
        _v3_database(db)
        _seed_legacy_secrets(db)
        old_copy = db.read_bytes()
        run_migrations(db)

        db.write_bytes(old_copy)
        for suffix in ("-wal", "-shm"):
            db.with_name(db.name + suffix).unlink(missing_ok=True)
        run_migrations(db)
        assert decrypt_value(_stored(db)["channel"]) == "tgram://123456:EXAMPLE/987654"

    def test_a_new_database_needs_no_key(self, tmp_path, monkeypatch):
        """A new database has nothing to re-encrypt, so creating it never reads or creates the key."""
        monkeypatch.setattr(security, "get_or_create_master_key", mock.Mock(side_effect=AssertionError("key read")))
        run_migrations(tmp_path / "new.db")

    def test_a_failure_part_way_rolls_back_every_value(self, tmp_path, key_env, monkeypatch):
        get_or_create_master_key(key_env)
        db = tmp_path / "logs.db"
        _v3_database(db)
        _seed_legacy_secrets(db)
        before = _stored(db)
        real = security.reencrypt_stored_secret
        calls = []

        def _fail_on_third(value):
            calls.append(value)
            if len(calls) == 3:
                raise RuntimeError("stopped part way")
            return real(value)

        monkeypatch.setattr(security, "reencrypt_stored_secret", _fail_on_third)
        with pytest.raises(RuntimeError, match="stopped part way"):
            run_migrations(db)

        assert _stored(db) == before
        with open_db(db) as conn:
            assert get_user_version(conn) == 3


# ===================================================================
# The upgrade to schema 6 re-encrypts the 1.4.0 to 1.5.x secrets with AES-256-GCM
# ===================================================================

def _v5_database(path: Path) -> None:
    with mock.patch.object(migrations_mod, "MIGRATIONS", MIGRATIONS[:5]):
        run_migrations(path)


def _seed_1_5_secrets(path: Path) -> dict[str, str]:
    """_seed_legacy_secrets, then moved to the 1.4.0 to 1.5.x Fernet key as schema 4 left them."""
    plain = _seed_legacy_secrets(path)
    fernet = get_fernet_secrets_key()
    with open_db(path) as conn:
        for key in ("ai_api_key", "ai_api_key_openai"):
            conn.execute("UPDATE system_settings SET value = ? WHERE key = ?", (fernet.encrypt(plain[key].encode()).decode(), key))
        conn.execute("UPDATE notification_channels SET url = ?", (fernet.encrypt(plain["channel"].encode()).decode(),))
        conn.execute("UPDATE docker_endpoints SET client_key = ?", (fernet.encrypt(plain["client_key"].encode()).decode(),))
    return plain


class TestReencryptionAtV6:

    @pytest.mark.parametrize("master", ["generated", "passphrase"])
    def test_every_1_5_secret_moves_to_aes_gcm(self, tmp_path, key_env, monkeypatch, master):
        if master == "passphrase":
            monkeypatch.setenv("LOGSHED_SECRET_KEY", PASSPHRASE)
        get_or_create_master_key(key_env)
        db = tmp_path / "logs.db"
        _v5_database(db)
        plain = _seed_1_5_secrets(db)
        before = _stored(db)
        for name in plain:
            assert before[name].startswith("gAAAAA")

        run_migrations(db)

        after = _stored(db)
        with open_db(db) as conn:
            assert get_user_version(conn) == 6
        assert after["server_name"] == "nas"
        for name, text in plain.items():
            assert after[name].startswith(GCM_PREFIX)
            assert decrypt_value(after[name]) == text
            with pytest.raises(InvalidToken):
                get_fernet_secrets_key().decrypt(after[name].encode())

    def test_a_1_5_secret_no_key_reads_is_left_as_it_is_with_a_warning(self, tmp_path, key_env, caplog):
        get_or_create_master_key(key_env)
        db = tmp_path / "logs.db"
        _v5_database(db)
        _seed_1_5_secrets(db)
        foreign = Fernet(Fernet.generate_key()).encrypt(b"from another key").decode()
        with open_db(db) as conn:
            conn.execute("UPDATE docker_endpoints SET client_key = ?", (foreign,))

        with caplog.at_level(logging.WARNING, logger="app.core.migrations"):
            run_migrations(db)

        after = _stored(db)
        assert after["client_key"] == foreign
        assert decrypt_value(after["channel"]) == "tgram://123456:EXAMPLE/987654"
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any("docker_endpoints.client_key" in w for w in warnings)

    def test_a_1_3_database_ends_on_aes_gcm_in_one_run(self, tmp_path, key_env):
        get_or_create_master_key(key_env)
        db = tmp_path / "logs.db"
        _v3_database(db)
        plain = _seed_legacy_secrets(db)

        run_migrations(db)

        after = _stored(db)
        for name, text in plain.items():
            assert after[name].startswith(GCM_PREFIX)
            assert decrypt_value(after[name]) == text


def test_standard_base64_key_still_makes_a_fernet_key():
    # `openssl rand -base64 32` writes "+" and "/"; cryptography 50 accepted it, 51 reads keys strictly.
    import base64
    from cryptography.fernet import Fernet
    from app.core.security import _derive_fernet_key

    raw = bytes(range(250, 218, -1))  # base64 of these bytes contains "/" and "+"
    key = base64.b64encode(raw).decode()
    assert "/" in key or "+" in key
    derived = _derive_fernet_key(key)
    assert Fernet(derived).decrypt(Fernet(base64.urlsafe_b64encode(raw)).encrypt(b"x")) == b"x"
