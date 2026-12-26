"""
Authentication API endpoints for LogShed.
Provides setup lockout, Argon2id verification, rate-limited login, and session cookies.
"""

import asyncio
import datetime
import ipaddress
import logging
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Optional
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse

from app.api.deps import (
    bump_session_epoch,
    get_current_user,
    get_optional_user,
    read_session_epoch,
    remember_session_epoch,
    run_db_query,
)
from app.core import lifecycle, oidc
from app.core.config import get_cached_setting
from app.core.rate_limiter import (
    ip_bucket_key,
    login_rate_limiter,
    oidc_callback_limiter,
    oidc_callback_warnings,
    oidc_start_limiter,
)
from app.core.security import (
    DEFAULT_SESSION_DURATION_SECONDS,
    OIDC_STATE_COOKIE_NAME,
    OIDC_STATE_DURATION_SECONDS,
    SESSION_COOKIE_NAME,
    create_session_token,
    hash_password,
    open_oidc_state,
    seal_oidc_state,
    verify_password,
)
from app.models import (
    AuthStatusResponse,
    LoginRequest,
    MessageResponse,
    OIDCStatus,
    PasswordChangeRequest,
    SetupRequest,
)
from app.services.system_settings import record_oidc_sign_in

logger = logging.getLogger(__name__)

DOCKER_BRIDGE_NETWORK = "172.16.0.0/12"
_docker_proxy_warning_logged = False


@asynccontextmanager
async def _auth_lifespan(_app):
    """
    Router lifespan, merged into the app lifespan by include_router (it runs after the app
    lifespan has started, so settings are readable). Resolves the trusted proxy settings once
    so the trust_docker_proxies WARNING appears at startup rather than on the first login.
    """
    try:
        _get_trusted_networks()
    except Exception as exc:  # never block startup on a diagnostic
        logger.debug("Could not check trusted proxy settings at startup: %s", exc)
    try:
        oidc.log_oidc_status()
    except Exception as exc:  # never block startup on a diagnostic
        logger.debug("Could not check the OIDC settings at startup: %s", exc)
    yield


router = APIRouter(prefix="/auth", tags=["Authentication"], lifespan=_auth_lifespan)


def _warn_trust_docker_proxies_once() -> None:
    """
    Log a one-time WARNING when trust_docker_proxies is in effect. Behind the Docker userland
    proxy or hairpin NAT, LAN clients reach LogShed from the bridge gateway, which this setting
    trusts, so they can set X-Forwarded-For to any address and get a fresh login limiter bucket.
    """
    global _docker_proxy_warning_logged
    if _docker_proxy_warning_logged:
        return
    _docker_proxy_warning_logged = True
    logger.warning(
        "trust_docker_proxies is enabled: every address in %s may set X-Forwarded-For. "
        "If clients can reach LogShed through the Docker userland proxy or hairpin NAT, they appear "
        "as the bridge gateway and can spoof their address to avoid per-IP login limits. "
        "Set TRUSTED_PROXIES=<reverse proxy container IP> instead.",
        DOCKER_BRIDGE_NETWORK,
    )


def _clean_ip(ip_str: str) -> str:
    """
    Clean whitespace and optional port numbers from an IP string. An IPv4-mapped IPv6 address
    becomes its IPv4 address, the form syslog peers and host aliases use.
    """
    ip_str = ip_str.strip()
    if ip_str.startswith("["):
        end_bracket = ip_str.find("]")
        if end_bracket != -1:
            ip_str = ip_str[1:end_bracket]
    elif ip_str.count(":") == 1 and "." in ip_str:
        return ip_str.split(":")[0]
    if ip_str.lower().startswith("::ffff:"):
        try:
            mapped = ipaddress.IPv6Address(ip_str).ipv4_mapped
        except ValueError:
            mapped = None
        if mapped is not None:
            return str(mapped)
    return ip_str


def _get_trusted_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """
    Parse comma-separated IPs/CIDRs from trusted_proxies setting or TRUSTED_PROXIES environment variable.
    If trusted_proxies is unset or empty, supports trust_docker_proxies (or TRUST_DOCKER_PROXIES / TRUST_DOCKER_NETWORKS)
    to trust standard Docker bridge subnets (172.16.0.0/12).
    """
    from app.core.config import get_cached_setting

    trusted_proxies = str(get_cached_setting("trusted_proxies", "")).strip()
    if trusted_proxies:
        networks = []
        for part in trusted_proxies.split(","):
            cleaned = _clean_ip(part)
            if cleaned:
                try:
                    networks.append(ipaddress.ip_network(cleaned, strict=False))
                except ValueError:
                    pass
        if networks:
            return networks

    # If trusted_proxies is unset or empty, check trust_docker_proxies (and legacy aliases)
    trust_docker = bool(get_cached_setting("trust_docker_proxies", False))
    if trust_docker:
        _warn_trust_docker_proxies_once()
        return [ipaddress.ip_network(DOCKER_BRIDGE_NETWORK, strict=False)]

    return []



def _is_trusted_proxy(ip_str: str, trusted_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    """
    Check if an IP string belongs to one of the trusted proxy networks. Loopback is trusted only
    when listed: a proxy or tunnel sharing the container's network can be reached by anyone it serves.
    """
    cleaned = _clean_ip(ip_str)
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return False
    for net in trusted_networks:
        if addr in net:
            return True
    return False


def get_client_ip(request: Request) -> str:
    """
    Extract client IP address safely with trusted proxy validation.
    Inspects request.client.host. When the direct peer is a trusted proxy (TRUSTED_PROXIES, or the
    Docker bridge range with TRUST_DOCKER_PROXIES), parses the client IP from the rightmost untrusted
    hop in X-Forwarded-For; otherwise uses request.client.host.
    """
    if not request.client or not request.client.host:
        return "127.0.0.1"

    peer_ip = _clean_ip(request.client.host)
    trusted_networks = _get_trusted_networks()

    # If the direct peer is not trusted, ignore X-Forwarded-For to prevent spoofing
    if not _is_trusted_proxy(peer_ip, trusted_networks):
        return peer_ip

    # A proxy such as HAProxy adds its own header after the client's instead of extending it: several
    # headers are one list, in order, so the last address is always the nearest proxy's
    forwarded = ",".join(request.headers.getlist("x-forwarded-for"))

    hops = [_clean_ip(h) for h in forwarded.split(",") if _clean_ip(h)]
    if not hops:
        return peer_ip

    # Walk hops right-to-left looking for the rightmost untrusted hop
    for hop in reversed(hops):
        if not _is_trusted_proxy(hop, trusted_networks):
            return hop

    # If all hops are trusted, fall back to the leftmost hop
    return hops[0]


def _is_secure_cookie(request: Request) -> bool:
    """
    Determine whether to set the 'secure' flag on session cookies.
    COOKIE_SECURE, when set to true or false, decides (it locks the setting). Otherwise the stored
    setting turned on forces the flag, and with it off the request's scheme decides (HTTPS, or
    X-Forwarded-Proto from a trusted proxy).
    """
    from app.core.config import env_override_value, get_cached_setting

    forced = env_override_value("cookie_secure")
    if forced is not None:
        return forced
    if get_cached_setting("cookie_secure", False) is True:
        return True
    if request.url.scheme == "https":
        return True

    return _effective_scheme(request) == "https"


def _from_trusted_proxy(request: Request) -> bool:
    return bool(request.client and request.client.host) and _is_trusted_proxy(
        _clean_ip(request.client.host), _get_trusted_networks()
    )


def _first_forwarded(request: Request, header: str) -> str:
    """The client-facing value of an X-Forwarded-* header (chained proxies append theirs: "https, http")."""
    return request.headers.get(header, "").split(",")[0].strip().lower()


def _effective_scheme(request: Request) -> str:
    """The scheme the browser used: X-Forwarded-Proto from a trusted proxy, else the connection's."""
    if request.url.scheme != "https" and _from_trusted_proxy(request):
        forwarded = _first_forwarded(request, "x-forwarded-proto")
        if forwarded in ("http", "https"):
            return forwarded
    return request.url.scheme


async def _issue_session_cookie(request: Request, response: Response, secure: Optional[bool] = None) -> None:
    """
    Set a new session cookie, issued under the current session epoch. The epoch is read from the
    database, not the cache: reset-admin raises it from another process, and a session issued under
    a stale cached value would end a few seconds later.
    """
    epoch = await run_db_query(read_session_epoch)
    remember_session_epoch(epoch)
    token = create_session_token(user_id=1, session_epoch=epoch)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=_is_secure_cookie(request) if secure is None else secure,
        path="/",
        max_age=DEFAULT_SESSION_DURATION_SECONDS,
    )


def _clear_session_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_secure_cookie(request),
    )


async def _end_every_session() -> None:
    """Raise the session epoch, which ends every session issued so far, in every browser."""
    def _bump(conn) -> int:
        epoch = bump_session_epoch(conn)
        conn.commit()
        return epoch

    remember_session_epoch(await run_db_query(_bump))


@router.post("/setup", response_model=MessageResponse)
async def setup_admin(req: SetupRequest, request: Request, response: Response) -> MessageResponse:
    """
    First-run setup: creates admin user and password.
    Returns 403 Forbidden once admin_auth is populated.
    """
    def _admin_exists(conn) -> bool:
        return conn.execute("SELECT COUNT(*) FROM admin_auth").fetchone()[0] > 0

    def _insert_if_first(conn, pwd_hash: str) -> bool:
        # One statement checks and inserts, so of two racing setups only one row is written.
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        cursor = conn.execute(
            "INSERT INTO admin_auth (id, password_hash, created_at, updated_at) "
            "SELECT 1, ?, ?, ? WHERE NOT EXISTS (SELECT 1 FROM admin_auth)",
            (pwd_hash, now, now),
        )
        conn.commit()
        return cursor.rowcount == 1

    already_set_up = HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Admin account has already been set up.",
    )

    # Refuse early so a finished setup never pays for an Argon2id hash.
    if await run_db_query(_admin_exists):
        raise already_set_up

    # Hash on the Argon2 pool, not inside the shared database pool, then check again and insert atomically.
    pwd_hash = await _hash_password_off_loop(req.password)
    if not await run_db_query(lambda conn: _insert_if_first(conn, pwd_hash)):
        raise already_set_up

    await _issue_session_cookie(request, response)
    return MessageResponse(status="ok")


_DUMMY_PASSWORD_HASH = "$argon2id$v=19$m=65536,t=3,p=4$gu2N9vYOMcHlRxyHZpufkw$qwwgz3w/Hzgd+c8DfOpw9Pe/YQjiKQ6G8SiO917I3M8"

# Argon2id verification (64 MiB, t=3) gets its own small pool so a burst of login attempts
# cannot occupy the default to_thread pool that run_db_query uses for every DB read.
# The pool is created on first use and again after shutdown_argon2_executor(); it is only
# touched from the event loop thread, so it needs no lock.
_argon2_executor: Optional[ThreadPoolExecutor] = None


def _get_argon2_executor() -> ThreadPoolExecutor:
    global _argon2_executor
    if _argon2_executor is None:
        _argon2_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="logshed-argon2")
    return _argon2_executor


def shutdown_argon2_executor(wait: bool = False) -> None:
    """Shut down the Argon2 pool; the next password check creates a fresh one."""
    global _argon2_executor
    executor, _argon2_executor = _argon2_executor, None
    if executor is not None:
        executor.shutdown(wait=wait)


_LOGIN_RATE_LIMITED_DETAIL = "Too many failed login attempts. Please try again in a minute."


async def _verify_password_off_loop(password_hash: str, password: str) -> bool:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_get_argon2_executor(), verify_password, password_hash, password)


async def _hash_password_off_loop(password: str) -> str:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_get_argon2_executor(), hash_password, password)


@router.post("/login", response_model=MessageResponse)
async def login(req: LoginRequest, request: Request, response: Response) -> MessageResponse:
    """
    Session login endpoint.
    Enforces strict in-memory rate limiting on login attempts: per client IP (IPv6 by /64),
    and per-IP concurrency.
    """
    if not _password_login_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password sign-in is turned off (Settings > Security or OIDC_DISABLE_PASSWORD_LOGIN): sign in with the identity provider.",
        )
    limiter_key = ip_bucket_key(get_client_ip(request))

    # Reserve the attempt before any await so concurrent requests count against each other.
    attempt = login_rate_limiter.begin(limiter_key)
    if attempt is None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=_LOGIN_RATE_LIMITED_DETAIL,
            headers={"Retry-After": str(login_rate_limiter.retry_after(limiter_key))},
        )

    is_valid = False
    try:
        def _get_admin(conn):
            cursor = conn.cursor()
            cursor.execute("SELECT password_hash FROM admin_auth WHERE id = 1")
            row = cursor.fetchone()
            return row[0] if row else None

        stored_hash = await run_db_query(_get_admin)
        target_hash = stored_hash if stored_hash else _DUMMY_PASSWORD_HASH
        is_valid = await _verify_password_off_loop(target_hash, req.password) and bool(stored_hash)
    finally:
        # A success releases the reservation and clears this IP's history; anything else
        # (wrong password, error, cancellation) stays counted as a failed attempt.
        login_rate_limiter.finish(attempt, success=is_valid)

    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid password.",
        )

    await _issue_session_cookie(request, response)
    return MessageResponse(status="ok")


@router.post("/logout", response_model=MessageResponse)
async def logout(request: Request, response: Response) -> MessageResponse:
    """
    Signs out every session, in every browser, and clears this browser's cookie. Only a valid
    session can end the others: a request without one just has its cookie cleared.
    """
    if await get_optional_user(request) is not None:
        await _end_every_session()
    _clear_session_cookie(request, response)
    return MessageResponse(status="ok")


@router.get("/status", response_model=AuthStatusResponse)
async def auth_status(request: Request) -> AuthStatusResponse:
    """Returns application setup status, whether the session is authenticated, and the ways to sign in."""
    is_setup = await _is_set_up()
    user = await get_optional_user(request)
    # Built from the environment and settings only: an unauthenticated status call never makes
    # LogShed contact the identity provider.
    # On the recovery screens the provider is named but not offered, so the page can say why.
    config = oidc.get_oidc_config()
    offered = config is not None and not _in_recovery_screen()

    return AuthStatusResponse(
        setup_required=not is_setup,
        authenticated=user is not None,
        password_login_enabled=_password_login_enabled(),
        oidc=OIDCStatus(
            enabled=offered,
            provider_name=config.provider_name if config else "",
            auto_redirect=bool(offered and config.auto_redirect),
        ),
    )


def _in_recovery_screen() -> bool:
    """The recovery and legacy-logs screens sign in with the local admin password only."""
    return lifecycle.status() in (lifecycle.RECOVERY, lifecycle.LEGACY_LOGS)


def _password_login_enabled() -> bool:
    """
    False only while OIDC login is configured completely and password sign-in is turned off
    (OIDC_DISABLE_PASSWORD_LOGIN, or the switch in Settings > Security once a sign-in has worked
    with the provider settings as they are, see oidc.switch_state).
    The provider being unreachable does not turn password login back on; an incomplete or wrong
    OIDC configuration does (OIDC is then off), as do the recovery and legacy-logs screens.
    """
    if _in_recovery_screen():
        return True
    config = oidc.get_oidc_config()
    return not (config and config.disable_password_login)


async def _is_set_up() -> bool:
    def _query(conn):
        return conn.execute("SELECT COUNT(*) FROM admin_auth").fetchone()[0] > 0

    return await run_db_query(_query)


def _oidc_error_redirect(request: Request, code: str) -> RedirectResponse:
    """Back to the login page, which shows the message for code (the details are in LogShed's log)."""
    response = RedirectResponse(f"/?{urlencode({'oidc_error': code})}", status_code=status.HTTP_302_FOUND)
    _clear_oidc_state_cookie(request, response)
    return response


def _clear_oidc_state_cookie(request: Request, response: Response, secure: Optional[bool] = None) -> None:
    response.delete_cookie(
        key=OIDC_STATE_COOKIE_NAME,
        path=_OIDC_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=_is_secure_cookie(request) if secure is None else secure,
    )


def _host_port(netloc: str, scheme: str) -> tuple[str, Optional[int]]:
    """Host and port of a Host header or URL netloc, with the scheme's default port filled in."""
    try:
        parts = urlsplit(f"//{netloc}")
        port = parts.port
    except ValueError:
        return netloc.lower(), None
    return (parts.hostname or "").lower(), port or {"http": 80, "https": 443}.get(scheme)


def _needs_app_url_hop(request: Request, redirect_uri: str) -> bool:
    """
    True when this request did not reach LogShed at the App URL, so the state cookie would be set
    where the provider's redirect does not return: another host (the LAN IP), or plain http when
    the App URL is https and the cookie is Secure (the browser would drop it).
    """
    app = urlsplit(redirect_uri)
    host = request.headers.get("host", "")
    if _from_trusted_proxy(request):
        host = _first_forwarded(request, "x-forwarded-host") or host
    if _host_port(host, app.scheme) != _host_port(app.netloc, app.scheme):
        return True
    return app.scheme == "https" and _effective_scheme(request) != "https" and _is_secure_cookie(request)


_OIDC_COOKIE_PATH = "/api/auth/oidc"


def _warn_callback_refused(reason: str, message: str, *args: object) -> None:
    """
    Log a refusal that the callback's limit does not count, once a minute per reason with a count of
    the ones left out. Refusals after the limit are logged each time: it already bounds them, and
    each can have a cause of its own that the admin needs to see.
    """
    held = oidc_callback_warnings.admit(reason)
    if held is None:
        return
    if held:
        message += " (%d more like this since the last such warning)"
        args = (*args, held)
    logger.warning(message, *args)


@router.get("/oidc/login", include_in_schema=False)
async def oidc_login(request: Request, hop: Optional[str] = None) -> RedirectResponse:
    """
    Starts a sign-in at the identity provider: keeps a new state, nonce and PKCE verifier in a
    short-lived encrypted cookie and redirects the browser to the provider's authorization endpoint.
    """
    config = oidc.get_oidc_config()
    if config is None:
        return _oidc_error_redirect(request, "disabled")
    if not oidc_start_limiter.check_and_record(ip_bucket_key(get_client_ip(request))):
        return _oidc_error_redirect(request, "rate_limited")
    if not await _is_set_up():
        return RedirectResponse("/", status_code=status.HTTP_302_FOUND)
    # The provider sends the browser back to the App URL, so the state cookie must be set there: a
    # visitor who opened LogShed by another address (its LAN IP, or http) is sent there first. hop
    # stops a loop behind a proxy that rewrites the Host header.
    if hop is None and _needs_app_url_hop(request, config.redirect_uri):
        target = config.redirect_uri[: -len(oidc.CALLBACK_PATH)] + "/api/auth/oidc/login?hop=1"
        return RedirectResponse(target, status_code=status.HTTP_302_FOUND)
    try:
        discovery = await oidc.get_discovery(config)
    except oidc.OIDCError as exc:
        logger.warning("OIDC sign-in could not start: %s", exc)
        return _oidc_error_redirect(request, exc.code)
    login_state = oidc.new_login_state()
    response = RedirectResponse(
        oidc.authorization_url(config, discovery, login_state), status_code=status.HTTP_302_FOUND
    )
    response.set_cookie(
        key=OIDC_STATE_COOKIE_NAME,
        value=seal_oidc_state(login_state),
        httponly=True,
        samesite="lax",
        secure=_is_secure_cookie(request),
        path=_OIDC_COOKIE_PATH,
        max_age=OIDC_STATE_DURATION_SECONDS,
    )
    return response


@router.get("/oidc/callback", include_in_schema=False)
async def oidc_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
) -> RedirectResponse:
    """
    Where the identity provider sends the browser back. Checks the state against the cookie,
    exchanges the code, checks the ID token and the allowed groups, and starts an admin session.
    """
    config = oidc.get_oidc_config()
    if config is None:
        return _oidc_error_redirect(request, "disabled")
    login_state = open_oidc_state(request.cookies.get(OIDC_STATE_COOKIE_NAME))
    # The state is checked first, so only the provider this browser was sent to can put its error
    # text in LogShed's log (anyone can call this route).
    state_ok = bool(login_state and state) and secrets.compare_digest(state.encode(), login_state["state"].encode())
    if error and state_ok:
        _warn_callback_refused(
            "provider_denied",
            "OIDC sign-in refused by the identity provider: %r%s",
            error[:100], f" ({error_description[:300]!r})" if error_description else "",
        )
        return _oidc_error_redirect(request, "provider_denied")
    if not state_ok:
        _warn_callback_refused(
            "state_mismatch" if login_state else "no_sign_in",
            "OIDC sign-in refused: %s.",
            "the state does not match this browser's sign-in" if login_state else
            "no sign-in in progress in this browser (it expired after 10 minutes, or started at another address than the App URL)",
        )
        return _oidc_error_redirect(request, "state")
    # Counted after the state check: a call without this browser's sign-in costs nothing, and behind
    # a proxy that is not in TRUSTED_PROXIES every visitor shares one address and one limit.
    if not oidc_callback_limiter.check_and_record(ip_bucket_key(get_client_ip(request))):
        return _oidc_error_redirect(request, "rate_limited")
    if not code:
        logger.warning("OIDC sign-in refused: the identity provider sent no authorization code.")
        return _oidc_error_redirect(request, "provider_error")
    if not await _is_set_up():
        return _oidc_error_redirect(request, "disabled")
    try:
        claims = await oidc.complete_login(config, code, login_state)
    except oidc.OIDCError as exc:
        logger.warning("OIDC sign-in refused: %s", exc)
        return _oidc_error_redirect(request, exc.code)
    logger.info("OIDC sign-in: %r (sub %r) via %s.", oidc.display_name(claims), claims.get("sub"), config.provider_name)
    if config.fingerprint and get_cached_setting("oidc_verified_fingerprint", "") != config.fingerprint:
        # These provider settings work: a password switch stored in Settings > Security may now apply
        await record_oidc_sign_in(config.fingerprint)
    response = RedirectResponse("/", status_code=status.HTTP_302_FOUND)
    # The browser reached this route at the redirect URI, so an https one means this response came over HTTPS
    secure = True if urlsplit(config.redirect_uri).scheme == "https" else None
    _clear_oidc_state_cookie(request, response, secure)
    await _issue_session_cookie(request, response, secure)
    return response


@router.post("/password", response_model=MessageResponse)
async def change_password(
    req: PasswordChangeRequest,
    request: Request,
    response: Response,
    user: dict = Depends(get_current_user),
) -> MessageResponse:
    """Change the admin password for an authenticated session."""
    def _read_hash(conn):
        cursor = conn.cursor()
        cursor.execute("SELECT password_hash FROM admin_auth WHERE id = 1")
        row = cursor.fetchone()
        return row[0] if row else None

    # Argon2 runs on its own pool so concurrent password changes cannot stall database reads.
    current_hash = await run_db_query(_read_hash)
    if not current_hash or not await _verify_password_off_loop(current_hash, req.current_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect.",
        )
    new_hash = await _hash_password_off_loop(req.new_password)

    def _store_hash(conn):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        cursor = conn.cursor()
        # Only replace the hash that was verified, so a concurrent change is not overwritten silently.
        cursor.execute(
            "UPDATE admin_auth SET password_hash = ?, updated_at = ? WHERE id = 1 AND password_hash = ?",
            (new_hash, now, current_hash),
        )
        if cursor.rowcount != 1:
            conn.rollback()
            return None
        # The new password and the end of every session issued under the old one are one commit.
        epoch = bump_session_epoch(conn)
        conn.commit()
        return epoch

    epoch = await run_db_query(_store_hash)
    if epoch is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The password was changed by another request. Please try again.",
        )
    remember_session_epoch(epoch)

    # This browser signs in again with the new password, like every other one
    _clear_session_cookie(request, response)
    return MessageResponse(status="ok")
