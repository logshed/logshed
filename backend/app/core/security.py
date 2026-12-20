"""
Security and cryptography utilities for LogShed.
Includes Argon2id password hashing, the keys derived from the master key, AES-256-GCM secret encryption
at rest, and session token generation and verification.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHashError
from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_secret_key_override, get_secret_key_path

logger = logging.getLogger(__name__)

# Argon2id password hasher singleton
_password_hasher = PasswordHasher()


# The master key (SECRET_KEY, or the .secret_key file) is never used as it is. Three keys are
# derived from it with HKDF: one encrypts session cookies, one the OIDC sign-in state cookie, and one
# the secrets stored in the database (AI keys, notification URLs, Docker TLS keys), so none can be used
# for another's job.
# A master key that is not a generated key (a passphrase) first goes through scrypt, so each guess
# costs an attacker time and memory. Before 1.4.0 the master key (or one SHA-256 of a passphrase)
# did both jobs; that legacy key still reads secrets stored before the upgrade (a database waiting in
# recovery mode, for example), and the upgrade to schema 4 re-encrypts them under the new key.
# Since 2.0.0 both derived keys are 256-bit AES-GCM keys (labels "... 2"); 1.4.0 to 1.5.x used
# Fernet (AES-128-CBC with HMAC-SHA256) under the "... 1" labels. The Fernet stored-secrets key and
# the legacy key still read secrets from before the upgrade to schema 6, which re-encrypts them.
# Fernet session cookies are not read: everyone signs in again once after the upgrade.

# scrypt cost for passphrase keys: 2^17 x 8 x 128 bytes = 128 MiB for about half a second, once per
# start (the tests lower it)
SCRYPT_N = 2**17
SCRYPT_R = 8
SCRYPT_P = 1
# A fixed salt keeps a passphrase key reproducible from the environment variable alone. It belongs to
# LogShed, so a precomputed table would have to be built for LogShed and still pay scrypt per guess.
_SCRYPT_SALT = b"LogShed passphrase key 1"
_SESSION_KEY_INFO = b"LogShed session cookies 2"
_SECRETS_KEY_INFO = b"LogShed stored secrets 2"
_OIDC_STATE_KEY_INFO = b"LogShed OIDC login state 1"
_OIDC_FINGERPRINT_KEY_INFO = b"LogShed OIDC settings fingerprint 1"
_FERNET_SECRETS_KEY_INFO = b"LogShed stored secrets 1"  # 1.4.0 to 1.5.x

# A token: GCM_PREFIX, then unpadded urlsafe base64 of (version byte, 96-bit nonce, AES-256-GCM
# ciphertext with its 16-byte tag). The version byte is also the associated data, so it cannot be
# changed. Fernet tokens always start "gAAAAA", so the prefix tells the two formats apart.
GCM_PREFIX = "v2."
_GCM_VERSION = b"\x02"
_GCM_NONCE_BYTES = 12
_GCM_MIN_BYTES = len(_GCM_VERSION) + _GCM_NONCE_BYTES + 16


@dataclass(frozen=True)
class _Keys:
    session: AESGCM
    secrets: AESGCM
    oidc_state: AESGCM  # the short-lived cookie holding one OIDC login's state, nonce and PKCE verifier
    oidc_fingerprint: bytes  # HMAC key for the fingerprint of the OIDC settings a sign-in worked with
    fernet_secrets: Fernet  # the 1.4.0 to 1.5.x stored-secrets key, which only reads older secrets
    legacy: Fernet  # the pre-1.4.0 key, which only reads secrets stored before the upgrade
    old_secrets_reader: MultiFernet  # the 1.4.0 to 1.5.x key first, then the legacy key


_cached_keys: Optional[_Keys] = None
_cached_raw_key: Optional[bytes] = None

SESSION_COOKIE_NAME = "session"
DEFAULT_SESSION_DURATION_SECONDS = 7 * 24 * 3600  # 7 days


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """
    Verify a plaintext password against an Argon2id hash.
    Returns True if valid, False otherwise.
    """
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def _derive_fernet_key(raw_key: str | bytes) -> bytes:
    """
    The legacy (pre-1.4.0) key: a generated Fernet key as it is, anything else through one SHA-256.
    Used only to read secrets stored before the upgrade to schema 4.
    """
    if isinstance(raw_key, str):
        raw_bytes = raw_key.strip().encode("utf-8")
    else:
        raw_bytes = raw_key.strip()

    # If it's already a valid 44-byte base64-encoded Fernet key
    try:
        decoded = base64.urlsafe_b64decode(raw_bytes)
        if len(decoded) == 32:
            # Re-encode: cryptography 51 reads keys strictly, and 50 accepted "+", "/" and stray characters.
            return base64.urlsafe_b64encode(decoded)
    except Exception:
        pass

    # Derive 32-byte SHA256 digest and base64-urlsafe encode it
    digest = hashlib.sha256(raw_bytes).digest()
    return base64.urlsafe_b64encode(digest)


def _key_bytes(raw_key: str | bytes) -> bytes:
    return raw_key.strip().encode("utf-8") if isinstance(raw_key, str) else raw_key.strip()


def _generated_key_bytes(raw: bytes) -> Optional[bytes]:
    """The 32 key bytes of a generated (urlsafe base64) Fernet key, or None for anything else."""
    try:
        decoded = base64.urlsafe_b64decode(raw)
    except (ValueError, TypeError):
        return None
    return decoded if len(decoded) == 32 else None


def _master_secret(raw: bytes) -> bytes:
    """32 bytes of key material: a generated key as it is, anything else (a passphrase) through scrypt."""
    generated = _generated_key_bytes(raw)
    if generated is not None:
        return generated
    return hashlib.scrypt(
        raw,
        salt=_SCRYPT_SALT,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        maxmem=128 * SCRYPT_N * SCRYPT_R + (16 << 20),
        dklen=32,
    )


def _hkdf(master: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(master)


def _gcm_encrypt(key: AESGCM, data: bytes) -> str:
    nonce = os.urandom(_GCM_NONCE_BYTES)
    body = _GCM_VERSION + nonce + key.encrypt(nonce, data, _GCM_VERSION)
    return GCM_PREFIX + base64.urlsafe_b64encode(body).rstrip(b"=").decode("ascii")


_URLSAFE_B64 = re.compile(r"[A-Za-z0-9_-]*")


def _gcm_decrypt(key: AESGCM, token: str) -> Optional[bytes]:
    """The plain bytes of a token in the GCM format, or None when it is not one this key wrote."""
    if not token.startswith(GCM_PREFIX):
        return None
    text = token[len(GCM_PREFIX):]
    # b64decode with altchars still reads "+" and "/", so a token is checked against the urlsafe
    # alphabet first: each token has one spelling
    if _URLSAFE_B64.fullmatch(text) is None:
        return None
    try:
        # validate=True: a character outside the alphabet is an error, not skipped
        body = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except ValueError:
        return None
    if len(body) < _GCM_MIN_BYTES or body[:1] != _GCM_VERSION:
        return None
    nonce = body[1 : 1 + _GCM_NONCE_BYTES]
    try:
        return key.decrypt(nonce, body[1 + _GCM_NONCE_BYTES :], _GCM_VERSION)
    except InvalidTag:
        return None


def _use_master_key(raw_key: str | bytes) -> bytes:
    """Derive and cache the session, stored-secrets and legacy keys; return the legacy Fernet key."""
    global _cached_keys, _cached_raw_key
    raw = _key_bytes(raw_key)
    legacy_key = _derive_fernet_key(raw)
    # Start-up reads the key more than once (before an upgrade, then again with the services):
    # the same master key keeps the keys already derived, so scrypt runs once per start.
    if _cached_keys is not None and _cached_raw_key == raw:
        return legacy_key
    master = _master_secret(raw)
    fernet_secrets = Fernet(base64.urlsafe_b64encode(_hkdf(master, _FERNET_SECRETS_KEY_INFO)))
    legacy = Fernet(legacy_key)
    _cached_keys = _Keys(
        session=AESGCM(_hkdf(master, _SESSION_KEY_INFO)),
        secrets=AESGCM(_hkdf(master, _SECRETS_KEY_INFO)),
        oidc_state=AESGCM(_hkdf(master, _OIDC_STATE_KEY_INFO)),
        oidc_fingerprint=_hkdf(master, _OIDC_FINGERPRINT_KEY_INFO),
        fernet_secrets=fernet_secrets,
        legacy=legacy,
        old_secrets_reader=MultiFernet([fernet_secrets, legacy]),
    )
    _cached_raw_key = raw
    return legacy_key


def get_or_create_master_key(custom_key_path: Optional[Path] = None) -> bytes:
    """
    Retrieves or generates the master Fernet encryption key.
    
    1. Checks the SECRET_KEY (or LOGSHED_SECRET_KEY) environment variable.
    2. Reads from .secret_key file if present.
    3. If neither exists, generates a new Fernet key and writes to file with 0600 permissions.
    """
    # 1. Environment variable override
    env_override = get_secret_key_override()
    if env_override:
        return _use_master_key(env_override)

    key_path = custom_key_path or get_secret_key_path()
    key_path = Path(key_path)

    # 2. Key file exists. A key that exists but cannot be read is never replaced: every stored
    # secret is encrypted with it, so a new key would lose them all for good. A symlink to a key
    # file (a mounted secret, for example) is read; a dangling link or a link to a directory is not.
    if os.path.lexists(key_path):
        if not key_path.is_file():
            raise RuntimeError(
                f"The encryption key path {key_path} is not a regular file. LogShed will not replace it; "
                "fix or remove it, then start LogShed again."
            )
        try:
            content = key_path.read_bytes().strip()
        except OSError as e:
            raise RuntimeError(
                f"Cannot read the encryption key file {key_path}: {e}. LogShed will not start, so that the key "
                "and the secrets encrypted with it are not lost. Check the file and its permissions, then start LogShed again."
            ) from e
        if content:
            return _use_master_key(content)
        # An empty file holds no key, so nothing can depend on it. An empty file reached through a
        # link is refused instead: removing the link would leave the mounted secret silently unused.
        if key_path.is_symlink():
            raise RuntimeError(
                f"The encryption key file {key_path} is empty, and it is a symbolic link. LogShed will not "
                "replace it; put a key in the file it links to, or remove the link, then start LogShed again."
            )
        key_path.unlink()

    # 3. Generate new key and persist with 0600 permissions, never through a symlink or over another file
    new_key = Fernet.generate_key()
    try:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        mode = 0o600
        fd = os.open(str(key_path), flags, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(new_key)
        logger.debug(f"Generated new encryption master key at {key_path}")
    except Exception as e:
        logger.warning(f"Could not persist secret key to {key_path}: {e}")

    return _use_master_key(new_key)


def _keys() -> _Keys:
    if _cached_keys is None:
        get_or_create_master_key()
    return _cached_keys  # type: ignore[return-value]


def get_fernet_secrets_key() -> Fernet:
    """The key 1.4.0 to 1.5.x encrypted stored secrets with; it only reads secrets stored back then."""
    return _keys().fernet_secrets


def get_legacy_fernet() -> Fernet:
    """The key LogShed before 1.4.0 used for everything; it only reads secrets stored back then."""
    return _keys().legacy


def reset_crypto_cache() -> None:
    """Forget the derived keys (primarily for testing); the next use reads the master key again."""
    global _cached_keys, _cached_raw_key
    _cached_keys = None
    _cached_raw_key = None


def encrypt_value(plain_text: str) -> str:
    """Encrypt a secret for storage in the database."""
    if not plain_text:
        return ""
    return _gcm_encrypt(_keys().secrets, plain_text.encode("utf-8"))


def _read_stored_secret(cipher_text: str) -> tuple[Optional[bytes], bool]:
    """(plain bytes or None when no key reads it, True when it is in the current format)."""
    keys = _keys()
    if cipher_text.startswith(GCM_PREFIX):
        return _gcm_decrypt(keys.secrets, cipher_text), True
    try:
        return keys.old_secrets_reader.decrypt(cipher_text.encode("utf-8")), False
    except InvalidToken:
        return None, False


def decrypt_value(cipher_text: str) -> str:
    """
    Decrypt a stored secret, written by this version or (until the upgrade to schema 6 re-encrypts
    it) by 1.4.0 to 1.5.x or before 1.4.0.
    """
    if not cipher_text:
        return ""
    plain, _ = _read_stored_secret(cipher_text)
    if plain is None:
        logger.error("Failed to decrypt value: Invalid token/key.")
        raise ValueError("Decryption failed: invalid key or corrupted payload.")
    return plain.decode("utf-8")


def reencrypt_stored_secret(cipher_text: str) -> Optional[str]:
    """
    The stored secret in the current format: unchanged when it already is, re-encrypted when an
    older key wrote it (1.4.0 to 1.5.x, or before 1.4.0). None when no key reads it.
    """
    if not cipher_text:
        return cipher_text
    plain, current = _read_stored_secret(cipher_text)
    if plain is None:
        return None
    if current:
        return cipher_text
    return _gcm_encrypt(_keys().secrets, plain)


# Shown in place of a stored secret. A form that sends it back unchanged keeps the stored value.
MASKED_SECRET = "********"


def mask_secret(value: Optional[str]) -> str:
    """Returns MASKED_SECRET if value is non-empty, otherwise empty string."""
    if value and len(value.strip()) > 0:
        return MASKED_SECRET
    return ""


def keeps_stored_secret(submitted: Optional[str]) -> bool:
    """True when a submitted secret field asks to keep the stored value: not sent, or sent back as MASKED_SECRET."""
    return submitted is None or submitted == MASKED_SECRET


def create_session_token(
    user_id: int = 1,
    duration_seconds: int = DEFAULT_SESSION_DURATION_SECONDS,
    session_epoch: int = 0,
) -> str:
    """
    Creates a signed, encrypted session token containing user id, expiration and the session
    epoch it was issued under (a later logout or password change raises the epoch and ends it).
    """
    now = time.time()
    payload = {
        "user_id": user_id,
        "iat": now,
        "exp": now + duration_seconds,
        "iss": "logshed",
        "sv": session_epoch,
    }
    json_bytes = json.dumps(payload).encode("utf-8")
    return _gcm_encrypt(_keys().session, json_bytes)


def verify_session_token(token: str) -> Optional[dict[str, Any]]:
    """
    Verifies and decrypts a session token.
    Returns the decoded dict if valid and unexpired, or None if invalid/expired.
    """
    if not token:
        return None
    try:
        # A Fernet cookie from before 2.0.0 is not read, so its browser signs in again.
        decrypted_bytes = _gcm_decrypt(_keys().session, token)
        if decrypted_bytes is None:
            logger.debug("Invalid session token.")
            return None
        payload = json.loads(decrypted_bytes.decode("utf-8"))

        # Verify issuer claim
        if payload.get("iss") != "logshed":
            logger.warning("Session token has invalid issuer.")
            return None

        # Check expiration
        exp = payload.get("exp", 0)
        if time.time() > exp:
            logger.warning("Session token has expired.")
            return None

        return payload
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError) as e:
        logger.debug(f"Invalid session token: {e}")
        return None


def oidc_settings_fingerprint(parts: list[str]) -> str:
    """
    A keyed hash of OIDC provider settings (which may include the client secret), stored to remember
    which settings a sign-in worked with: without the server's key it reveals nothing about them.
    """
    message = json.dumps(parts, separators=(",", ":")).encode("utf-8")
    return hmac.new(_keys().oidc_fingerprint, message, hashlib.sha256).hexdigest()


OIDC_STATE_COOKIE_NAME = "logshed_oidc"
OIDC_STATE_DURATION_SECONDS = 600  # 10 minutes to sign in at the identity provider


def seal_oidc_state(values: dict[str, str], duration_seconds: int = OIDC_STATE_DURATION_SECONDS) -> str:
    """Encrypt one OIDC login's state, nonce and PKCE verifier for the browser's state cookie."""
    payload = {**values, "exp": time.time() + duration_seconds}
    return _gcm_encrypt(_keys().oidc_state, json.dumps(payload, separators=(",", ":")).encode("utf-8"))


def open_oidc_state(token: Optional[str]) -> Optional[dict[str, str]]:
    """The values sealed by seal_oidc_state, or None when the cookie is missing, altered or expired."""
    if not token:
        return None
    data = _gcm_decrypt(_keys().oidc_state, token)
    if data is None:
        return None
    try:
        payload = json.loads(data.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or time.time() > payload.get("exp", 0):
        return None
    if not all(isinstance(payload.get(k), str) for k in ("state", "nonce", "verifier")):
        return None
    return {k: payload[k] for k in ("state", "nonce", "verifier")}
