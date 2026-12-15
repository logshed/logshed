"""
Hybrid-only key exchange (TLS_HYBRID_ONLY).

Python's ssl module cannot limit key exchange per connection, so the setting works through an
OpenSSL configuration file in the image (openssl-hybrid-only.cnf), which entrypoint.sh names in
OPENSSL_CONF before Python starts. OpenSSL reads that file once, so this module only reports on
it: whether it took effect, and a hint for errors that a refused key exchange would cause.
"""

import logging
import os
import shutil
import ssl
import tempfile
import threading
from contextlib import contextmanager
from typing import Iterator, Optional, Union

from app.core.config import env_bool

logger = logging.getLogger(__name__)

HYBRID_ONLY_ENV = "TLS_HYBRID_ONLY"
HYBRID_GROUP = "X25519MLKEM768"
HYBRID_ONLY_HINT = (
    f"{HYBRID_ONLY_ENV} is on, and this endpoint may not offer hybrid post-quantum key exchange ({HYBRID_GROUP})."
)

# OpenSSL's words for a handshake that found no key exchange or TLS version both ends take.
# "handshake failure" is the alert a server sends when it has no shared group; a TLS 1.2-only peer
# answers with a protocol version alert.
_KEY_EXCHANGE_FAILURE_MARKERS = (
    "handshake failure",
    "no suitable key share",
    "no shared group",
    "protocol version",
    "unsupported protocol",
)


def hybrid_only_enabled() -> bool:
    """True when TLS_HYBRID_ONLY asks for hybrid post-quantum key exchange only."""
    return env_bool("TLS_HYBRID_ONLY", False)


def _error_text(exc_or_text: Union[BaseException, str, None]) -> str:
    """The text of an error and of every exception it was raised from."""
    if exc_or_text is None:
        return ""
    if isinstance(exc_or_text, str):
        return exc_or_text
    parts: list[str] = []
    seen: set[int] = set()
    current: Optional[BaseException] = exc_or_text
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        parts.append(str(current))
        reason = getattr(current, "reason", None)
        if isinstance(reason, str):
            parts.append(reason)
        current = current.__cause__ or current.__context__
    return " ".join(parts)


def is_key_exchange_failure(exc_or_text: Union[BaseException, str, None]) -> bool:
    """True when an error reads like a TLS handshake that found no common key exchange or version."""
    text = _error_text(exc_or_text).lower().replace("_", " ")
    return any(marker in text for marker in _KEY_EXCHANGE_FAILURE_MARKERS)


def hybrid_only_hint(exc_or_text: Union[BaseException, str, None]) -> Optional[str]:
    """The hybrid-only hint for an error a refused key exchange could cause, while the setting is on."""
    if hybrid_only_enabled() and is_key_exchange_failure(exc_or_text):
        return HYBRID_ONLY_HINT
    return None


def with_hybrid_only_hint(
    message: Optional[str], cause: Union[BaseException, str, None] = None
) -> Optional[str]:
    """Append the hybrid-only hint to message when it (or cause) reads like a refused key exchange."""
    if not message or HYBRID_ONLY_HINT in message:
        return message
    hint = hybrid_only_hint(cause if cause is not None else message)
    return f"{message} {hint}" if hint else message


class _ThreadRecords(logging.Handler):
    """Keeps the messages logged by one thread."""

    def __init__(self, thread_id: int, level: int) -> None:
        super().__init__(level)
        self._thread_id = thread_id
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread == self._thread_id:
            self.messages.append(record.getMessage())


@contextmanager
def capture_thread_warnings(logger_name: str) -> Iterator[list[str]]:
    """
    Collect the warnings logger_name logs in this thread while the block runs, without changing
    any logger's level. Apprise reports a failed connection only as a log line, not an exception.
    """
    handler = _ThreadRecords(threading.get_ident(), logging.WARNING)
    target = logging.getLogger(logger_name)
    target.addHandler(handler)
    try:
        yield handler.messages
    finally:
        target.removeHandler(handler)


def notification_hybrid_only_hint(messages: list[str], several_targets: bool = False) -> Optional[str]:
    """
    The hybrid-only hint for a failed notification send whose library logged a connection error.
    Apprise sends to several targets from its own worker threads, whose warnings this thread's
    capture never sees, so a failed send to several targets always gets the hint.
    """
    if not hybrid_only_enabled():
        return None
    if several_targets:
        return HYBRID_ONLY_HINT
    if any("connection error" in m.lower() or is_key_exchange_failure(m) for m in messages):
        return HYBRID_ONLY_HINT
    return None


def _self_signed_pair(directory: str) -> tuple[str, str]:
    """A throwaway P-384 certificate and key in directory, for the in-memory handshake."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP384R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "logshed-self-check")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .sign(key, hashes.SHA384())
    )
    cert_path = os.path.join(directory, "cert.pem")
    key_path = os.path.join(directory, "key.pem")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    with open(os.open(cert_path, flags, 0o600), "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(os.open(key_path, flags, 0o600), "wb") as f:
        f.write(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    return cert_path, key_path


def classical_handshake_succeeds() -> bool:
    """
    Run a TLS handshake in memory between a server on the process's default settings and a client
    that offers only P-256. Under the hybrid-only configuration the server refuses it.
    """
    directory = tempfile.mkdtemp(prefix="logshed_tls_check_")
    try:
        cert_path, key_path = _self_signed_pair(directory)
        server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_ctx.load_cert_chain(cert_path, key_path)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ctx.check_hostname = False
    client_ctx.verify_mode = ssl.CERT_NONE
    client_ctx.set_ecdh_curve("prime256v1")

    c_in, c_out, s_in, s_out = ssl.MemoryBIO(), ssl.MemoryBIO(), ssl.MemoryBIO(), ssl.MemoryBIO()
    client = client_ctx.wrap_bio(c_in, c_out)
    server = server_ctx.wrap_bio(s_in, s_out, server_side=True)
    done = {"client": False, "server": False}
    for _ in range(8):
        for side, obj, outgoing, peer_in in (("client", client, c_out, s_in), ("server", server, s_out, c_in)):
            if not done[side]:
                try:
                    obj.do_handshake()
                    done[side] = True
                except ssl.SSLWantReadError:
                    pass
                except ssl.SSLError:
                    return False
            data = outgoing.read()
            if data:
                peer_in.write(data)
        if all(done.values()):
            return True
    return False


def log_hybrid_only_status() -> None:
    """At startup: say whether TLS_HYBRID_ONLY took effect. Does nothing while it is off."""
    if not hybrid_only_enabled():
        return
    try:
        refused = not classical_handshake_succeeds()
    except Exception as exc:
        logger.error(f"{HYBRID_ONLY_ENV} is on, but LogShed could not check that it took effect: {exc}")
        return
    if refused:
        logger.info(
            f"{HYBRID_ONLY_ENV} is on: every TLS connection uses {HYBRID_GROUP} key exchange, "
            "and endpoints without it are refused."
        )
    else:
        logger.error(
            f"{HYBRID_ONLY_ENV} is on, but OpenSSL still allows classical key exchange. Start the "
            "container through its own entrypoint, which points OpenSSL at LogShed's hybrid-only "
            "configuration before LogShed starts."
        )
