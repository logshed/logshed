"""
OpenID Connect login: configuration (Settings > Security, else the OIDC_* environment
variables), provider discovery, the token exchange and the ID token checks. The routes are in
api/auth.py; this module makes the outbound requests to the identity provider and decides whether
its answer signs the admin in.

Every request to the provider goes to an http(s) URL whose host does not resolve to a cloud
metadata or link-local address (the AI provider policy: private and loopback addresses are
allowed, as identity providers usually run on the LAN or in the same Docker network). Redirects
are followed only within the same origin. An https issuer needs https endpoints. OIDC_CA_CERT_FILE
(environment only, as the file is in the container) adds a homelab CA to the trusted ones for these
requests only (SSL_CERT_FILE, which httpx also reads, replaces the whole trust store instead, for
every outbound connection).
"""

import base64
import hashlib
import logging
import os
import asyncio
import secrets
import ssl
import time
from dataclasses import dataclass, replace
from typing import Any, Optional
from urllib.parse import quote_plus, urlencode, urljoin, urlsplit

import httpx
import jwt

from app.core.config import OIDC_SECRET_STAMP_KEY, env_bool, get_cached_setting, get_cached_system_settings
from app.core.net_guard import AI_PROVIDERS, url_resolves_to_blocked_address
from app.core.security import decrypt_value, oidc_settings_fingerprint
from app.core.tls_policy import hybrid_only_hint

logger = logging.getLogger(__name__)

CALLBACK_PATH = "/api/auth/oidc/callback"
DEFAULT_SCOPES = "openid profile email"
DEFAULT_GROUPS_CLAIM = "groups"
DEFAULT_PROVIDER_NAME = "Single Sign-On"

# Asymmetric algorithms only: "none" and the HMAC family (HS*), which would let anyone holding
# the client secret mint tokens, are refused.
ALLOWED_ALGORITHMS = (
    "RS256", "RS384", "RS512",
    "PS256", "PS384", "PS512",
    "ES256", "ES384", "ES512",
    "EdDSA",
)

REQUEST_TIMEOUT_SECONDS = 10.0
DISCOVERY_CACHE_SECONDS = 3600
# After a failed discovery, answer from the failure for a few seconds, so repeated clicks on the
# login button (or an unauthenticated client) do not each make a request to a provider that is down.
DISCOVERY_FAILURE_CACHE_SECONDS = 10
JWKS_REFRESH_MIN_SECONDS = 60
MAX_REDIRECTS = 3
CLOCK_SKEW_SECONDS = 60
# Discovery documents, key sets and token answers are a few KiB; a larger answer is not a provider's.
MAX_RESPONSE_BYTES = 1024 * 1024


class OIDCError(Exception):
    """
    A failed login step. code is what the login page shows (a fixed set, see the frontend's
    message table); the message is logged and may hold provider details.
    """

    def __init__(self, code: str, message: str, cause: Optional[BaseException] = None) -> None:
        hint = hybrid_only_hint(cause if cause is not None else message)
        if hint:
            message = f"{message} {hint}"
            code = "tls_hybrid_only" if code == "unreachable" else code
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class OIDCConfig:
    issuer_url: str
    client_id: str
    client_secret: Optional[str]
    scopes: str
    provider_name: str
    allowed_groups: tuple[str, ...]
    groups_claim: str
    disable_password_login: bool
    auto_redirect: bool
    redirect_uri: str
    secret_source: str = ""  # "stored" (Settings > Security, read by with_client_secret), "env" or ""
    fingerprint: str = ""  # oidc_settings_fingerprint of the provider settings, stored when a sign-in works
    password_login_pending: bool = False  # see switch_state

    @property
    def has_client_secret(self) -> bool:
        return bool(self.secret_source or self.client_secret)


def _clean(value: Optional[str]) -> str:
    return (value or "").strip()


def _is_http_url(url: str) -> bool:
    if not url or any(c.isspace() or ord(c) < 0x20 or ord(c) == 0x7F for c in url):
        return False
    try:
        parts = urlsplit(url)
        parts.port  # urlsplit checks the port only when it is read
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _parse_groups(raw: str) -> tuple[str, ...]:
    return tuple(g.strip() for g in raw.split(",") if g.strip())


def _scopes(raw: str) -> str:
    # Spaces, as OAuth writes them, or commas, as people often write lists in an environment variable
    scopes = raw.replace(",", " ").split() or DEFAULT_SCOPES.split()
    if "openid" not in scopes:
        scopes.insert(0, "openid")
    return " ".join(dict.fromkeys(scopes))


_last_reason: Optional[str] = None


def _log_reason_once(reason: Optional[str]) -> None:
    """Log why OIDC is off when that changes (the settings can change while running)."""
    global _last_reason
    if reason != _last_reason and reason is not None:
        logger.warning("OIDC login is off: %s Password login stays on.", reason)
    _last_reason = reason


def _settings() -> dict[str, Any]:
    """The OIDC settings as resolved by the settings cache: stored in Settings > Security, else the environment."""
    return get_cached_system_settings()


def _app_url(settings: dict[str, Any]) -> str:
    return (settings.get("app_url") or "").strip().rstrip("/")


def redirect_uri_for(app_url: str) -> str:
    """The OIDC callback URL for a valid root http(s) App URL, or '' if unset or unusable."""
    clean = (app_url or "").strip().rstrip("/")
    if not _is_http_url(clean):
        return ""
    parts = urlsplit(clean)
    if parts.path or parts.query or parts.fragment:
        return ""
    return f"{clean}{CALLBACK_PATH}"


def issuer_problem(issuer: str) -> Optional[str]:
    """Why an issuer URL cannot be used, or None (also the check a save in Settings > Security runs)."""
    if not _is_http_url(issuer):
        return "The issuer URL (OIDC_ISSUER_URL) must be an http or https URL."
    parts = urlsplit(issuer)
    if parts.query or parts.fragment:
        return "The issuer URL (OIDC_ISSUER_URL) must not have a query (?) or fragment (#)."
    return None


def groups_problem(groups: str) -> Optional[str]:
    """Why an allowed-groups value cannot be used, or None."""
    if groups.strip() and not _parse_groups(groups):
        # Fail closed: a value that names no group must not let every user in
        return f"The allowed groups (OIDC_ALLOWED_GROUPS) are set but name no group ({groups.strip()!r})."
    return None


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def oidc_config_problem() -> Optional[str]:
    """Why OIDC login is off although enabled or partially configured, or None."""
    settings = _settings()
    if settings.get("oidc_enabled") is False:
        return None
    issuer = _clean(settings.get("oidc_issuer_url"))
    client_id = _clean(settings.get("oidc_client_id"))
    if not issuer and not client_id:
        if settings.get("oidc_enabled") is True:
            return (
                "it needs both the issuer URL and the client ID (Settings > Security, or OIDC_ISSUER_URL and "
                "OIDC_CLIENT_ID)."
            )
        return None
    if not issuer or not client_id:
        return (
            "it needs both the issuer URL and the client ID (Settings > Security, or OIDC_ISSUER_URL and "
            "OIDC_CLIENT_ID)."
        )
    problem = issuer_problem(issuer) or groups_problem(_clean(settings.get("oidc_allowed_groups")))
    if problem:
        return _lower_first(problem)
    ca_file = _clean(os.environ.get("OIDC_CA_CERT_FILE"))
    if ca_file and not os.path.isfile(ca_file):
        return f"OIDC_CA_CERT_FILE ({ca_file!r}) is not a file in the container."
    app_url = _app_url(settings)
    if not app_url:
        return (
            "it needs the address LogShed is reached at (APP_URL, or Settings > Application > Public Instance URL) "
            "to build the redirect URI."
        )
    if not _is_http_url(app_url):
        return "the App URL must be an http or https URL."
    app_parts = urlsplit(app_url)
    if app_parts.path or app_parts.query or app_parts.fragment:
        return (
            f"the App URL ({app_url}) must be the address of LogShed's root, such as https://logshed.example.com, "
            "without a path: LogShed cannot be served under a sub-path."
        )
    return None


def _secret_source(settings: dict[str, Any]) -> tuple[str, str]:
    """
    Where the client secret comes from ("stored", "env" or "") and what stands for it in the
    fingerprint: the hash of the stored encrypted text, or the environment's value (only ever hashed
    with the server's key).
    """
    stamp = settings.get(OIDC_SECRET_STAMP_KEY) or ""
    if stamp:
        return "stored", f"stored:{stamp}"
    env_secret = _clean(os.environ.get("OIDC_CLIENT_SECRET"))
    if env_secret:
        return "env", f"env:{env_secret}"
    return "", ""


def switch_value(stored: Optional[bool], env: Optional[bool]) -> bool:
    """
    One of the two switches, from its stored value and its environment variable (None when unset).
    False in the environment always wins, so that an admin can always get password sign-in back from
    the container; otherwise a stored value wins over the environment, as for other settings.
    """
    if env is False:
        return False
    if stored is not None:
        return stored
    return bool(env)


@dataclass(frozen=True)
class SwitchState:
    disable_password_login: bool
    # The stored switch is on, but no sign-in has worked yet with the provider settings as they are now
    password_login_pending: bool
    # The environment turned a stored switch off (OIDC_..._LOGIN=false or OIDC_AUTO_REDIRECT=false)
    password_switch_overridden: bool
    auto_redirect: bool
    auto_redirect_overridden: bool


def switch_state(settings: dict[str, Any], fingerprint: str) -> SwitchState:
    stored_password = settings.get("oidc_disable_password_login")
    stored_redirect = settings.get("oidc_auto_redirect")
    env_password = env_bool("OIDC_DISABLE_PASSWORD_LOGIN", None)
    env_redirect = env_bool("OIDC_AUTO_REDIRECT", None)
    disable = switch_value(stored_password, env_password)
    pending = False
    # A switch stored in the card turns password sign-in off only once an OIDC sign-in has worked with
    # the provider settings as they are now, so a typo in them cannot lock the admin out. True in the
    # environment applies at once, as before the card existed.
    if disable and stored_password is True and env_password is not True:
        if not fingerprint or settings.get("oidc_verified_fingerprint") != fingerprint:
            disable, pending = False, True
    return SwitchState(
        disable_password_login=disable,
        password_login_pending=pending,
        password_switch_overridden=stored_password is True and env_password is False,
        auto_redirect=switch_value(stored_redirect, env_redirect),
        auto_redirect_overridden=stored_redirect is True and env_redirect is False,
    )


def get_oidc_config() -> Optional[OIDCConfig]:
    """
    The OIDC configuration, or None while OIDC login is off: not configured, or configured
    incompletely or wrongly (logged once), so that a typo never locks the admin out.
    Reads only the environment and the cached settings: it makes no request to the provider, and
    a client secret stored in Settings > Security is read only when a sign-in needs it
    (with_client_secret).
    """
    problem = oidc_config_problem()
    _log_reason_once(problem)
    settings = _settings()
    if settings.get("oidc_enabled") is False:
        return None
    issuer = _clean(settings.get("oidc_issuer_url"))
    if problem is not None or not issuer:
        return None
    client_id = _clean(settings.get("oidc_client_id"))
    scopes = _scopes(_clean(settings.get("oidc_scopes")))
    allowed = _parse_groups(_clean(settings.get("oidc_allowed_groups")))
    groups_claim = _clean(settings.get("oidc_groups_claim")) or DEFAULT_GROUPS_CLAIM
    redirect_uri = f"{_app_url(settings)}{CALLBACK_PATH}"
    source, secret_part = _secret_source(settings)
    fingerprint = oidc_settings_fingerprint(
        [issuer, client_id, secret_part, scopes, ",".join(allowed), groups_claim, redirect_uri]
    )
    switches = switch_state(settings, fingerprint)
    return OIDCConfig(
        issuer_url=issuer,
        client_id=client_id,
        client_secret=_clean(os.environ.get("OIDC_CLIENT_SECRET")) if source == "env" else None,
        scopes=scopes,
        provider_name=_clean(settings.get("oidc_provider_name")) or DEFAULT_PROVIDER_NAME,
        allowed_groups=allowed,
        groups_claim=groups_claim,
        disable_password_login=switches.disable_password_login,
        auto_redirect=switches.auto_redirect,
        redirect_uri=redirect_uri,
        secret_source=source,
        fingerprint=fingerprint,
        password_login_pending=switches.password_login_pending,
    )


async def with_client_secret(config: OIDCConfig) -> OIDCConfig:
    """config with the client secret stored in Settings > Security decrypted (read from the database)."""
    if config.secret_source != "stored" or config.client_secret:
        return config
    from app.api.deps import run_db_query

    def _read(conn) -> str:
        row = conn.execute(
            "SELECT value FROM system_settings WHERE key = 'oidc_client_secret' AND is_encrypted = 1"
        ).fetchone()
        return row[0] if row else ""

    try:
        secret = decrypt_value(await run_db_query(_read))
    except ValueError as exc:
        raise OIDCError(
            "provider_config",
            "The client secret stored in Settings > Security cannot be decrypted (was the server's key replaced?): "
            "enter it again.",
        ) from exc
    if not secret:
        raise OIDCError("provider_config", "The client secret stored in Settings > Security is gone: enter it again.")
    return replace(config, client_secret=secret)


def log_oidc_status() -> None:
    """At start: say whether OIDC login is on, so a user setting it up sees it in the container log."""
    config = get_oidc_config()
    if config is None:
        return
    client = "confidential client" if config.has_client_secret else "public client (PKCE, no secret)"
    logger.info(
        "OIDC login is on: %s at %s, %s, redirect URI %s%s.",
        config.provider_name,
        config.issuer_url,
        client,
        config.redirect_uri,
        ", password login off" if config.disable_password_login else "",
    )
    if urlsplit(config.redirect_uri).scheme == "https" and not _cookies_marked_secure():
        logger.warning(
            "The App URL is https, but LogShed cannot tell which requests came over HTTPS: set TRUSTED_PROXIES to "
            "your reverse proxy's address (or COOKIE_SECURE=true), so session cookies get the Secure flag and the "
            "sign-in limit counts each visitor rather than the proxy."
        )


def _cookies_marked_secure() -> bool:
    if get_cached_setting("cookie_secure", False) is True or env_bool("COOKIE_SECURE", False):
        return True
    return bool(str(get_cached_setting("trusted_proxies", "") or "").strip()) or bool(
        get_cached_setting("trust_docker_proxies", False)
    )


# --- Outbound requests ------------------------------------------------------------------------

_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin(url: str) -> tuple[str, str, Optional[int]]:
    """Scheme, host and port, with the scheme's default port filled in. Raises ValueError for a bad port."""
    parts = urlsplit(url)
    return parts.scheme, (parts.hostname or "").lower(), parts.port or _DEFAULT_PORTS.get(parts.scheme)


def _check_scheme(url: str, what: str, issuer_url: str) -> None:
    if not _is_http_url(url):
        raise OIDCError("provider_config", f"The identity provider's {what} is not an http or https URL: {url!r}.")
    # An https issuer with an http endpoint is a proxy in front of the provider that does not pass on
    # X-Forwarded-Proto, or a tampered document: either way the secret, the code or the keys would
    # travel in clear text.
    if urlsplit(issuer_url).scheme == "https" and urlsplit(url).scheme != "https":
        raise OIDCError(
            "provider_config",
            f"The identity provider's {what} ({url!r}) is http, but the issuer URL is https. Check that the proxy in "
            "front of the provider passes on X-Forwarded-Proto.",
        )


async def _check_url(url: str, what: str) -> None:
    if not _is_http_url(url):
        raise OIDCError("provider_config", f"The identity provider's {what} is not an http or https URL: {url!r}.")
    if await url_resolves_to_blocked_address(url, AI_PROVIDERS):
        raise OIDCError(
            "provider_config",
            f"The identity provider's {what} ({url!r}) points at a cloud metadata or link-local address, "
            "which LogShed does not connect to.",
        )


_ssl_context_cache: Optional[tuple[tuple[str, float], ssl.SSLContext]] = None


def _verify() -> "ssl.SSLContext | bool":
    """The default trust store (httpx's, which honours SSL_CERT_FILE) plus OIDC_CA_CERT_FILE when set."""
    global _ssl_context_cache
    ca_file = _clean(os.environ.get("OIDC_CA_CERT_FILE"))
    if not ca_file:
        return True
    try:
        key = (ca_file, os.path.getmtime(ca_file))
        if _ssl_context_cache is not None and _ssl_context_cache[0] == key:
            return _ssl_context_cache[1]
        ctx = httpx.create_ssl_context(trust_env=True)
        ctx.load_verify_locations(cafile=ca_file)
    except (OSError, ssl.SSLError) as exc:
        raise OIDCError("provider_config", f"OIDC_CA_CERT_FILE ({ca_file!r}) could not be read as PEM certificates: {exc}") from exc
    _ssl_context_cache = (key, ctx)
    return ctx


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, trust_env=True, verify=_verify()
    )


async def _send(client: httpx.AsyncClient, method: str, url: str, what: str, **kwargs: Any) -> httpx.Response:
    """One request, its body read up to MAX_RESPONSE_BYTES."""
    async with client.stream(method, url, **kwargs) as response:
        if response.is_redirect:
            return response
        body = bytearray()
        async for chunk in response.aiter_bytes():
            body += chunk
            if len(body) > MAX_RESPONSE_BYTES:
                raise OIDCError(
                    "provider_error", f"The identity provider's {what} answered more than {MAX_RESPONSE_BYTES} bytes."
                )
        response._content = bytes(body)
        return response


async def _request(method: str, url: str, what: str, **kwargs: Any) -> httpx.Response:
    """One request to the provider, following at most MAX_REDIRECTS redirects within the same origin."""
    await _check_url(url, what)
    try:
        async with _client() as client:
            for _ in range(MAX_REDIRECTS + 1):
                response = await _send(client, method, url, what, **kwargs)
                if not response.is_redirect:
                    return response
                location = response.headers.get("location", "")
                try:
                    target = urljoin(url, location)
                    same_origin = _is_http_url(target) and _origin(target) == _origin(url)
                except ValueError:
                    same_origin = False
                if not same_origin:
                    raise OIDCError(
                        "provider_config",
                        f"The identity provider's {what} redirected to another site ({location[:300]!r}), which LogShed does not follow.",
                    )
                url = target
            raise OIDCError("provider_config", f"The identity provider's {what} redirected too many times.")
    except httpx.HTTPError as exc:
        raise OIDCError(
            "unreachable",
            f"Could not reach the identity provider's {what} ({url}): {exc.__class__.__name__}: {exc}",
            cause=exc,
        ) from exc


def _json(response: httpx.Response, what: str) -> dict:
    if response.status_code != 200:
        raise OIDCError(
            # A reverse proxy answers these while the provider behind it is down
            "unreachable" if response.status_code in (502, 503, 504) else "provider_error",
            f"The identity provider's {what} answered HTTP {response.status_code}: {response.text[:300]!r}",
        )
    try:
        data = response.json()
    except ValueError as exc:
        raise OIDCError("provider_error", f"The identity provider's {what} did not answer with JSON.") from exc
    if not isinstance(data, dict):
        raise OIDCError("provider_error", f"The identity provider's {what} did not answer with a JSON object.")
    return data


# --- Discovery and keys ---------------------------------------------------------------------

_discovery_cache: dict[str, tuple[float, dict]] = {}
_discovery_failures: dict[str, tuple[float, OIDCError]] = {}
_jwks_cache: dict[str, tuple[float, dict]] = {}
# One discovery request at a time per issuer, so logins that arrive while a provider is timing out
# wait for that request rather than each starting their own.
_discovery_locks: dict[str, asyncio.Lock] = {}


def clear_caches() -> None:
    """Forget discovery documents, keys and failures (tests; a change of provider)."""
    _discovery_cache.clear()
    _discovery_failures.clear()
    _jwks_cache.clear()
    _discovery_locks.clear()


def _normalize_issuer(url: str) -> str:
    return url.rstrip("/")


async def get_discovery(config: OIDCConfig) -> dict:
    """
    The provider's discovery document. The configured issuer may differ from the document's by a
    trailing slash (Authentik's issuers end in one); the ID token's iss is then checked strictly
    against the document's issuer.
    """
    key = _normalize_issuer(config.issuer_url)
    async with _discovery_locks.setdefault(key, asyncio.Lock()):
        return await _get_discovery_locked(config, key)


async def _get_discovery_locked(config: OIDCConfig, key: str) -> dict:
    now = time.monotonic()
    cached = _discovery_cache.get(key)
    if cached and now - cached[0] < DISCOVERY_CACHE_SECONDS:
        return cached[1]
    failed = _discovery_failures.get(key)
    if failed and now - failed[0] < DISCOVERY_FAILURE_CACHE_SECONDS:
        raise failed[1]
    try:
        doc = await _fetch_discovery(config.issuer_url)
    except OIDCError as exc:
        # Stamped when it failed, not when it started: a timeout takes as long as the memory lasts
        _discovery_failures[key] = (time.monotonic(), exc)
        raise
    _discovery_failures.pop(key, None)
    _discovery_cache[key] = (now, doc)
    return doc


async def _fetch_discovery(issuer_url: str) -> dict:
    """The discovery document, fetched and checked (no cache)."""
    key = _normalize_issuer(issuer_url)
    url = f"{key}/.well-known/openid-configuration"
    doc = _json(await _request("GET", url, "discovery document"), "discovery document")
    issuer = doc.get("issuer")
    if not isinstance(issuer, str) or _normalize_issuer(issuer) != key:
        raise OIDCError(
            "provider_config",
            f"The discovery document names issuer {issuer!r}, which is not the issuer URL ({issuer_url}).",
        )
    for field in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        value = doc.get(field)
        if not isinstance(value, str) or not _is_http_url(value):
            raise OIDCError("provider_config", f"The discovery document has no valid {field}.")
        _check_scheme(value, field, issuer_url)
    userinfo = doc.get("userinfo_endpoint")
    if isinstance(userinfo, str) and userinfo:
        _check_scheme(userinfo, "userinfo_endpoint", issuer_url)
    methods = doc.get("code_challenge_methods_supported")
    if isinstance(methods, list) and methods and "S256" not in methods:
        raise OIDCError("provider_config", "The identity provider does not support PKCE with S256.")
    return doc


async def _fetch_jwks(jwks_uri: str) -> dict:
    jwks = _json(await _request("GET", jwks_uri, "key set (jwks_uri)"), "key set (jwks_uri)")
    if not isinstance(jwks.get("keys"), list):
        raise OIDCError("provider_error", "The identity provider's key set has no keys.")
    return jwks


async def test_provider(issuer_url: str, client_id: str, has_secret: bool) -> str:
    """
    Fetch the discovery document and the key set for an issuer, without the caches and without
    signing in (Settings > Security's Test button). Returns what was found; raises OIDCError.
    """
    problem = issuer_problem(issuer_url)
    if problem:
        raise OIDCError("provider_config", problem)
    doc = await _fetch_discovery(issuer_url)
    jwks = await _fetch_jwks(doc["jwks_uri"])
    usable = [k for k in jwks["keys"] if isinstance(k, dict) and k.get("use", "sig") == "sig" and k.get("kty") in _KEY_TYPES.values()]
    if not usable:
        raise OIDCError("provider_error", "The identity provider's key set has no signing key LogShed can use.")
    probe = OIDCConfig(
        issuer_url=issuer_url, client_id=client_id, client_secret=None, scopes="", provider_name="",
        allowed_groups=(), groups_claim="", disable_password_login=False, auto_redirect=False, redirect_uri="",
        secret_source="stored" if has_secret else "",
    )
    method = token_auth_method(probe, doc)
    client = {"none": "no client secret (public client)"}.get(method, f"the client secret sent by {method}")
    return (
        f"Found the provider at {doc['issuer']} with {len(usable)} signing key{'s' if len(usable) != 1 else ''}. "
        f"Sign-in will use {client}. The client ID and secret are checked only when someone signs in."
    )


async def _get_jwks(jwks_uri: str, refresh: bool = False) -> dict:
    now = time.monotonic()
    cached = _jwks_cache.get(jwks_uri)
    if cached and ((not refresh and now - cached[0] < DISCOVERY_CACHE_SECONDS) or now - cached[0] < JWKS_REFRESH_MIN_SECONDS):
        return cached[1]
    jwks = await _fetch_jwks(jwks_uri)
    _jwks_cache[jwks_uri] = (now, jwks)
    return jwks


_KEY_TYPES = {"RS": "RSA", "PS": "RSA", "ES": "EC", "Ed": "OKP"}
_EC_CURVES = {"ES256": "P-256", "ES384": "P-384", "ES512": "P-521"}


def _usable_for(k: Any, kty: str, alg: str) -> bool:
    if not isinstance(k, dict) or k.get("use", "sig") != "sig" or k.get("kty") != kty or k.get("alg") not in (None, alg):
        return False
    key_ops = k.get("key_ops")
    if isinstance(key_ops, list) and "verify" not in key_ops:
        return False
    return alg not in _EC_CURVES or k.get("crv") == _EC_CURVES[alg]


def _find_jwk(jwks: dict, kid: Optional[str], alg: str) -> Optional[dict]:
    """The signing key for kid (or the only key of alg's type when the token names none)."""
    kty = _KEY_TYPES[alg[:2]]
    candidates = [k for k in jwks["keys"] if _usable_for(k, kty, alg)]
    if kid is not None:
        candidates = [k for k in candidates if k.get("kid") == kid]
        return candidates[0] if candidates else None
    return candidates[0] if len(candidates) == 1 else None


async def _signing_key(jwks_uri: str, kid: Optional[str], alg: str) -> jwt.PyJWK:
    jwk = _find_jwk(await _get_jwks(jwks_uri), kid, alg)
    if jwk is None:
        # A new key after the provider rotated its keys: fetch the set again (at most once a minute).
        jwk = _find_jwk(await _get_jwks(jwks_uri, refresh=True), kid, alg)
    if jwk is None:
        raise OIDCError("token_invalid", f"The ID token's key (kid {kid!r}, {alg}) is not in the provider's key set.")
    try:
        return jwt.PyJWK(jwk, algorithm=alg)
    except (jwt.PyJWKError, jwt.InvalidKeyError) as exc:
        raise OIDCError("token_invalid", f"The provider's key {kid!r} cannot be used with {alg}: {exc}") from exc


# --- The login flow -------------------------------------------------------------------------

def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def new_login_state() -> dict:
    """The values kept in the browser's state cookie for one login: state, nonce and PKCE verifier."""
    return {
        "state": secrets.token_urlsafe(32),
        "nonce": secrets.token_urlsafe(32),
        "verifier": secrets.token_urlsafe(48),
    }


def authorization_url(config: OIDCConfig, discovery: dict, login_state: dict) -> str:
    challenge = _b64url(hashlib.sha256(login_state["verifier"].encode("ascii")).digest())
    params = {
        "response_type": "code",
        "response_mode": "query",
        "client_id": config.client_id,
        "redirect_uri": config.redirect_uri,
        "scope": config.scopes,
        "state": login_state["state"],
        "nonce": login_state["nonce"],
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    endpoint = discovery["authorization_endpoint"]
    separator = "&" if urlsplit(endpoint).query else "?"
    return f"{endpoint}{separator}{urlencode(params)}"


def token_auth_method(config: OIDCConfig, discovery: dict) -> str:
    """client_secret_basic where the provider allows it (the OIDC default), else client_secret_post; none without a secret."""
    if not config.has_client_secret:
        return "none"
    supported = discovery.get("token_endpoint_auth_methods_supported")
    if not isinstance(supported, list) or not supported or "client_secret_basic" in supported:
        return "client_secret_basic"
    if "client_secret_post" in supported:
        return "client_secret_post"
    raise OIDCError(
        "provider_config",
        "The identity provider supports neither client_secret_basic nor client_secret_post for the token endpoint "
        f"(it lists {', '.join(map(str, supported))}).",
    )


async def exchange_code(config: OIDCConfig, discovery: dict, code: str, verifier: str) -> dict:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": config.redirect_uri,
        "code_verifier": verifier,
    }
    headers = {"Accept": "application/json"}
    method = token_auth_method(config, discovery)
    if method == "client_secret_basic":
        # RFC 6749 2.3.1: both parts are form-encoded before Base64.
        pair = f"{quote_plus(config.client_id)}:{quote_plus(config.client_secret or '')}"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")
    else:
        form["client_id"] = config.client_id
        if method == "client_secret_post":
            form["client_secret"] = config.client_secret or ""
    response = await _request("POST", discovery["token_endpoint"], "token endpoint", data=form, headers=headers)
    tokens = _json(response, "token endpoint")
    if not isinstance(tokens.get("id_token"), str):
        raise OIDCError("provider_error", "The identity provider's token response has no id_token.")
    return tokens


async def validate_id_token(config: OIDCConfig, discovery: dict, id_token: str, nonce: str) -> dict:
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise OIDCError("token_invalid", f"The ID token is not a valid JWT: {exc}") from exc
    alg = header.get("alg")
    if alg not in ALLOWED_ALGORITHMS:
        raise OIDCError("token_invalid", f"The ID token is signed with {alg!r}, which LogShed does not accept.")
    # PyJWT has already refused a kid that is not a string
    key = await _signing_key(discovery["jwks_uri"], header.get("kid"), alg)
    try:
        claims = jwt.decode(
            id_token,
            key=key,
            algorithms=[alg],
            audience=config.client_id,
            issuer=discovery["issuer"],
            leeway=CLOCK_SKEW_SECONDS,
            options={"require": ["iss", "aud", "exp", "iat", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise OIDCError("token_invalid", f"The ID token was refused: {exc.__class__.__name__}: {exc}") from exc
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        raise OIDCError("token_invalid", "The ID token's sub is empty.")
    aud = claims.get("aud")
    azp = claims.get("azp")
    # OIDC Core 3.1.3.7: azp, when present, must be this client; with several audiences it must be present.
    if (azp is not None and azp != config.client_id) or (isinstance(aud, list) and len(aud) > 1 and azp is None):
        raise OIDCError("token_invalid", f"The ID token's authorized party (azp {azp!r}) is not this client.")
    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not secrets.compare_digest(token_nonce.encode(), nonce.encode()):
        raise OIDCError("token_invalid", "The ID token's nonce does not match this login.")
    return claims


def claim_at_path(claims: dict, path: str) -> Any:
    """A claim by name, or by a dotted path into nested objects (Keycloak's realm_access.roles)."""
    if path in claims:
        return claims[path]
    value: Any = claims
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _as_groups(value: Any) -> Optional[list[str]]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return None


async def fetch_userinfo(discovery: dict, access_token: str, sub: str) -> dict:
    endpoint = discovery.get("userinfo_endpoint")
    if not isinstance(endpoint, str) or not endpoint:
        return {}
    response = await _request(
        "GET", endpoint, "UserInfo endpoint",
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
    )
    info = _json(response, "UserInfo endpoint")
    if info.get("sub") != sub:
        raise OIDCError("token_invalid", "The UserInfo answer is for another subject than the ID token.")
    return info


_NAME_CLAIMS = ("preferred_username", "email", "name")


async def complete_login(config: OIDCConfig, code: str, login_state: dict) -> dict:
    """
    Exchange the code, check the ID token and the user's groups. Returns the ID token's claims,
    with the user's name from UserInfo when the ID token has none (Authelia's ID tokens carry only
    sub), so the log names who signed in. Raises OIDCError for any refusal.
    """
    config = await with_client_secret(config)
    discovery = await get_discovery(config)
    tokens = await exchange_code(config, discovery, code, login_state["verifier"])
    claims = await validate_id_token(config, discovery, tokens["id_token"], login_state["nonce"])
    access_token = tokens.get("access_token") if isinstance(tokens.get("access_token"), str) else None
    info: Optional[dict] = None
    if config.allowed_groups:
        # Groups from the ID token, else from UserInfo (Authelia's default)
        groups = _as_groups(claim_at_path(claims, config.groups_claim))
        if groups is None and access_token:
            info = await fetch_userinfo(discovery, access_token, claims["sub"])
            groups = _as_groups(claim_at_path(info, config.groups_claim))
        if groups is None:
            raise OIDCError(
                "group_missing",
                f"Neither the ID token nor UserInfo has the {config.groups_claim!r} claim, so the user's groups are "
                "unknown (are the groups in the scopes?).",
            )
        if not set(groups) & set(config.allowed_groups):
            raise OIDCError(
                "group_denied",
                # Both lists, so a near miss (a display name, a /path, quotes in the variable) shows in the log
                f"User {display_name(await _with_name(claims, info, discovery, access_token))!r} is in none of "
                f"the allowed groups {list(config.allowed_groups)!r}: the {config.groups_claim!r} claim holds "
                f"{[g[:100] for g in groups[:20]]!r}{' and more' if len(groups) > 20 else ''}.",
            )
    return await _with_name(claims, info, discovery, access_token)


async def _with_name(claims: dict, info: Optional[dict], discovery: dict, access_token: Optional[str]) -> dict:
    """claims plus the name claims from UserInfo when claims has none. A failed lookup only leaves the name out."""
    if any(isinstance(claims.get(k), str) and claims.get(k) for k in _NAME_CLAIMS):
        return claims
    if info is None and access_token:
        try:
            info = await fetch_userinfo(discovery, access_token, claims["sub"])
        except OIDCError as exc:
            logger.debug("Could not read the user's name from UserInfo: %s", exc)
            info = {}
    names = {k: info[k] for k in _NAME_CLAIMS if isinstance((info or {}).get(k), str)}
    return {**names, **claims}


def display_name(claims: dict) -> str:
    for key in _NAME_CLAIMS:
        value = claims.get(key)
        if isinstance(value, str) and value:
            return value
    return str(claims.get("sub", ""))
