"""
Key strength warnings for certificates users give LogShed.

After the December 2026 NSA advisory, 256-bit elliptic curve keys (P-256, Ed25519) may be forgeable
well before quantum computers arrive, and RSA keys under 2048 bits are too short. LogShed warns about
such keys but never refuses them, so users have time to reissue. RSA-2048 gets no warning: NIST's
schedule of 30 December 2026 gives it the same dates as RSA-3072 and P-384. Those two are still what
LogShed recommends for a new key.
"""

from functools import lru_cache
from typing import Optional

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa

RECOMMENDED_KEYS = "RSA-3072 or P-384"
MIN_RSA_BITS = 2048
MIN_EC_BITS = 384

_CURVE_NAMES = {"secp256r1": "P-256", "secp384r1": "P-384", "secp521r1": "P-521", "secp224r1": "P-224"}


def describe_key(public_key: object) -> tuple[str, bool]:
    """A public key's type as users name it (RSA-2048, P-256, Ed25519) and whether it is strong enough."""
    if isinstance(public_key, rsa.RSAPublicKey):
        return f"RSA-{public_key.key_size}", public_key.key_size >= MIN_RSA_BITS
    if isinstance(public_key, ec.EllipticCurvePublicKey):
        curve = public_key.curve
        return _CURVE_NAMES.get(curve.name, curve.name), curve.key_size >= MIN_EC_BITS
    if isinstance(public_key, ed25519.Ed25519PublicKey):
        return "Ed25519", False
    if isinstance(public_key, ed448.Ed448PublicKey):
        return "Ed448", True
    if isinstance(public_key, dsa.DSAPublicKey):
        return f"DSA-{public_key.key_size}", False
    # ML-DSA and other key types cryptography reads: nothing to say against them
    return type(public_key).__name__, True


def _load_certificates(pem: str) -> list[x509.Certificate]:
    try:
        return x509.load_pem_x509_certificates(pem.strip().encode("utf-8"))
    except Exception:
        # A file that is not PEM is reported by the TLS setup itself
        return []


@lru_cache(maxsize=64)
def _weak_key_warnings(pem: str, label: str) -> tuple[str, ...]:
    """describe_weak_keys for a non-empty pem, kept because the host list is read often."""
    certificates = _load_certificates(pem)
    warnings: list[str] = []
    for index, cert in enumerate(certificates):
        try:
            key_name, strong = describe_key(cert.public_key())
        except Exception:
            continue
        if strong:
            continue
        which = label if len(certificates) == 1 else f"{label} {index + 1} of {len(certificates)}"
        warning = f"{which} key is {key_name}, which may be forgeable: reissue it with {RECOMMENDED_KEYS}."
        if warning not in warnings:
            warnings.append(warning)
    return tuple(warnings)


def describe_weak_keys(pem: Optional[str], label: str) -> list[str]:
    """
    One warning for each certificate in pem whose key is weak (see describe_key).
    label names the field in the warning ("CA certificate", "Client certificate").
    """
    if not pem or not pem.strip():
        return []
    return list(_weak_key_warnings(pem, label))


def docker_key_warnings(ca_cert: Optional[str], client_cert: Optional[str]) -> list[str]:
    """Warnings for a Docker host's CA and client certificates (the client one carries its key's public half)."""
    return describe_weak_keys(ca_cert, "CA certificate") + describe_weak_keys(client_cert, "Client certificate")
