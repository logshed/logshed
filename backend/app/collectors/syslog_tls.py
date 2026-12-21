"""
Syslog over TLS (RFC 5425): the listener's certificate files, its SSL context and their reload.

The certificate and key come from files named by environment variables, so a renewed certificate
(certbot, a cron job, a mounted secret) is picked up when the files change, without a restart.
"""

import logging
import os
import ssl
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal, Optional

from app.core.rate_limiter import ip_bucket_key
from app.core.tls_keys import RECOMMENDED_KEYS, describe_key
from app.core.tls_policy import hybrid_only_enabled, with_hybrid_only_hint
from app.models import normalize_certificate_name

logger = logging.getLogger(__name__)

# How long a TLS client has to finish its handshake once admitted
TLS_HANDSHAKE_TIMEOUT = 10.0
# How often the certificate files are checked for a change
CERT_RELOAD_INTERVAL = 300.0
# How often a TLS listener that could not start (files not there yet, port taken) tries again
TLS_START_RETRY_INTERVAL = 30.0
# At most one handshake failure warning per sender address in this many seconds
HANDSHAKE_WARNING_INTERVAL = 60.0
# From this many days before the certificate expires, LogShed logs one warning a day; a certificate
# that lives less than three times as long warns for the last third of its life instead (a 24-hour
# step-ca certificate from 8 hours before, as ACME clients renew), so it does not warn all the time
TLS_EXPIRY_WARNING_DAYS = 14
# A TLS listener that could not start logs "is still off" once after this many seconds, which the
# LogShed's Own Failures preset matches (the first failure may be a certificate sidecar starting late)
TLS_STILL_OFF_AFTER = 300.0

# Why the listener is off or kept an old certificate: its files could not be loaded at start,
# its port could not be bound, or renewed files could not be loaded
TLSErrorStage = Literal["load", "listen", "reload"]

# The sender closed or reset the connection before the handshake finished (a handshake
# timeout is a ConnectionAbortedError, which stays a warning).
_HUNG_UP = (ConnectionResetError, BrokenPipeError)
_HANDSHAKE_WARNING_MAX_ADDRESSES = 1024

def certificate_name(peercert: object) -> Optional[str]:
    """
    The name a verified client certificate gives its sender: its first subjectAltName DNS name,
    else its subject CN. peercert is ssl.SSLSocket.getpeercert()'s dict, which is empty or None
    when no certificate was asked for (a listener with no client CA). None when it has no name
    LogShed can show (blank, too long or with control characters).
    """
    if not isinstance(peercert, dict) or not peercert:
        return None
    names = [value for kind, value in peercert.get("subjectAltName", ()) if kind == "DNS"]
    names += [value for rdn in peercert.get("subject", ()) for key, value in rdn if key == "commonName"]
    for name in names:
        try:
            return normalize_certificate_name(str(name))
        except ValueError:
            continue
    return None


@dataclass(frozen=True)
class SyslogTLSFiles:
    """The files the TLS listener reads: certificate chain, private key and, optionally, client CAs."""

    cert_file: str
    key_file: str
    client_ca_file: Optional[str] = None

    def paths(self) -> list[str]:
        return [p for p in (self.cert_file, self.key_file, self.client_ca_file) if p]

    def mtimes(self) -> tuple[Optional[float], ...]:
        """Each file's modification time (None for a file that cannot be read now)."""
        stamps: list[Optional[float]] = []
        for path in self.paths():
            try:
                stamps.append(os.stat(path).st_mtime)
            except OSError:
                stamps.append(None)
        return tuple(stamps)


def build_tls_context(files: SyslogTLSFiles) -> ssl.SSLContext:
    """
    The listener's server context: TLS 1.2 and 1.3 (1.3 only while TLS_HYBRID_ONLY is on, as the
    hybrid key exchange needs it), and client certificates required when a client CA file is set.
    Raises OSError or ssl.SSLError when a file is missing or unreadable.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3 if hybrid_only_enabled() else ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=files.cert_file, keyfile=files.key_file)
    if files.client_ca_file:
        ctx.load_verify_locations(cafile=files.client_ca_file)
        ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def read_certificate_validity(cert_file: str) -> tuple[Optional[datetime], Optional[datetime]]:
    """The listener certificate's notBefore and notAfter (UTC), or (None, None) when it cannot be read."""
    try:
        from cryptography import x509

        with open(cert_file, "rb") as f:
            cert = x509.load_pem_x509_certificates(f.read())[0]
        return cert.not_valid_before_utc, cert.not_valid_after_utc
    except Exception:
        return None, None


def expiry_warning_from(not_before: Optional[datetime], not_after: datetime) -> datetime:
    """
    When the expiry warning starts: TLS_EXPIRY_WARNING_DAYS before notAfter, or a third of the
    certificate's lifetime before it when that is shorter.
    """
    window = timedelta(days=TLS_EXPIRY_WARNING_DAYS)
    if not_before is not None and not_after > not_before:
        window = min(window, (not_after - not_before) / 3)
    return not_after - window


def format_expiry_date(when: datetime) -> str:
    """'14 Mar 2027', in the server's time zone."""
    local = when.astimezone()
    return f"{local.day} {local:%b %Y}"


def expiry_warning(not_after: datetime, now: datetime, warn_from: Optional[datetime] = None) -> Optional[str]:
    """
    The daily warning for a certificate past warn_from (default TLS_EXPIRY_WARNING_DAYS before it
    expires; expiry_warning_from) or expired.
    """
    renew = "renew it, LogShed picks it up within 5 minutes."
    when = format_expiry_date(not_after)
    if not_after <= now:
        return f"Syslog TLS certificate expired on {when}: {renew}"
    if now <= (warn_from or expiry_warning_from(None, not_after)):
        return None
    days = (not_after - now).days
    left = "less than a day" if days == 0 else ("1 day" if days == 1 else f"{days} days")
    return f"Syslog TLS certificate expires in {left} ({when}): {renew}"


def report_certificate_key(cert_file: str) -> None:
    """
    One line about the listener certificate's key: info for a key the NSA advisory casts doubt on
    (P-256, Ed25519, RSA under 3072 bits), a warning for RSA under 2048 bits, nothing otherwise.
    """
    try:
        from cryptography import x509

        with open(cert_file, "rb") as f:
            cert = x509.load_pem_x509_certificates(f.read())[0]
        key_name, strong = describe_key(cert.public_key())
        rsa_bits = getattr(cert.public_key(), "key_size", None) if key_name.startswith("RSA-") else None
    except Exception:
        return
    if strong:
        return
    if rsa_bits is not None and rsa_bits < 2048:
        logger.warning(
            f"The syslog TLS certificate's key is {key_name}, which is too short to protect the "
            f"connection: reissue it with {RECOMMENDED_KEYS}."
        )
        return
    logger.info(
        f"The syslog TLS certificate's key is {key_name}. After the December 2026 NSA advisory, "
        f"{RECOMMENDED_KEYS} is the safer choice when you next reissue it."
    )


class SyslogTLSState:
    """The current SSL context for new TLS connections, reloaded when the certificate files change."""

    def __init__(self, files: SyslogTLSFiles):
        self.files = files
        self.context: Optional[ssl.SSLContext] = None
        self._mtimes: tuple[Optional[float], ...] = ()
        # The mtimes of files that failed to reload, so the error is logged once per change
        self._failed_mtimes: Optional[tuple[Optional[float], ...]] = None
        self._last_warned: dict[str, float] = {}
        # The certificate in use: when it expires (None before a good load or when it cannot be read)
        self.not_after: Optional[datetime] = None
        # When its expiry warning starts (expiry_warning_from), None with not_after
        self.warn_from: Optional[datetime] = None
        # The last failure to start or reload, cleared by the next good start or reload
        self.error: Optional[str] = None
        self.error_stage: Optional[TLSErrorStage] = None
        self.error_at: Optional[datetime] = None
        # The UTC day the expiry warning was last logged
        self._expiry_warned_on: Optional[date] = None

    def record_error(self, stage: TLSErrorStage, error: str) -> None:
        self.error = error
        self.error_stage = stage
        self.error_at = datetime.now(timezone.utc)

    def clear_error(self) -> None:
        self.error = None
        self.error_stage = None
        self.error_at = None

    def snapshot(self, port: Optional[int]) -> dict:
        """The state the health endpoint shows; port is the bound port, None while the listener is off."""
        return {
            "port": port,
            "not_after": self.not_after,
            "warn_from": self.warn_from,
            "error": self.error,
            "error_stage": self.error_stage,
            "error_at": self.error_at,
        }

    def load(self) -> ssl.SSLContext:
        """
        Build the context from the files (blocking: call it in a thread). Raises when they cannot be
        read, after recording the error for the health endpoint.
        """
        mtimes = self.files.mtimes()
        try:
            ctx = build_tls_context(self.files)
        except Exception as e:
            self.record_error("load", str(e) or type(e).__name__)
            raise
        self.context = ctx
        self._mtimes = mtimes
        self._read_validity()
        self.clear_error()
        report_certificate_key(self.files.cert_file)
        return ctx

    def _read_validity(self) -> None:
        not_before, self.not_after = read_certificate_validity(self.files.cert_file)
        self.warn_from = expiry_warning_from(not_before, self.not_after) if self.not_after else None

    def warn_if_expiring(self, now: Optional[datetime] = None) -> None:
        """Log the expiry warning, at most once per UTC day, while the certificate is near or past its expiry."""
        if self.not_after is None or self.context is None:
            return
        now = now or datetime.now(timezone.utc)
        if self._expiry_warned_on == now.date():
            return
        message = expiry_warning(self.not_after, now, self.warn_from)
        if message is None:
            return
        self._expiry_warned_on = now.date()
        logger.warning(message)

    def reload_if_changed(self) -> bool:
        """
        Build a new context when any file changed since the last load (blocking). Connections
        already open keep the old one. A file that cannot be read keeps the old context and
        logs an error, so a half-written renewal does not stop the listener. A failed reload is
        tried again at every check, because the fix may not change a file's mtime (the key
        written a moment after the certificate, or a chmod); the error is logged again only
        when the files change.
        """
        mtimes = self.files.mtimes()
        if mtimes == self._mtimes:
            return False
        try:
            ctx = build_tls_context(self.files)
        except (OSError, ssl.SSLError) as e:
            self.record_error("reload", str(e) or type(e).__name__)
            if mtimes != self._failed_mtimes:
                logger.error(
                    f"Syslog TLS certificate files changed but could not be loaded; keeping the previous ones "
                    f"and trying again every {CERT_RELOAD_INTERVAL / 60:.0f} minutes: {e}"
                )
                self._failed_mtimes = mtimes
            else:
                logger.debug(f"Syslog TLS certificate files still could not be loaded: {e}")
            return False
        self.context = ctx
        self._mtimes = mtimes
        self._failed_mtimes = None
        self._read_validity()
        self.clear_error()
        logger.info("Syslog TLS certificate files changed: new TLS connections use the new certificate.")
        report_certificate_key(self.files.cert_file)
        return True

    def log_handshake_failure(self, peer_ip: Optional[str], exc: BaseException) -> None:
        """A rate-limited warning naming the sender and why its TLS handshake failed."""
        # Keyed by /64 for IPv6, so a sender rotating addresses gets one warning per interval
        sender = peer_ip or "unknown"
        key = ip_bucket_key(peer_ip) if peer_ip else sender
        if isinstance(exc, _HUNG_UP):
            # A port check, monitor or scan connects and closes without a handshake: nothing to act on
            logger.debug(f"Syslog TLS connection from {sender} closed before the handshake finished.")
            return
        now = time.monotonic()
        last = self._last_warned.get(key)
        if last is not None and now - last < HANDSHAKE_WARNING_INTERVAL:
            return
        if len(self._last_warned) >= _HANDSHAKE_WARNING_MAX_ADDRESSES:
            self._last_warned.clear()
        self._last_warned[key] = now
        if isinstance(exc, TimeoutError):
            reason = f"no handshake within {TLS_HANDSHAKE_TIMEOUT:g} s"
        else:
            reason = str(exc) or type(exc).__name__
        message = f"Syslog TLS handshake from {sender} failed: {reason}."
        logger.warning(with_hybrid_only_hint(message, exc))
