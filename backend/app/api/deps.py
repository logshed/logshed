"""
FastAPI dependency injectors and database execution helpers for LogShed.
All SQLite queries are dispatched via asyncio.to_thread() to keep the event loop non-blocking.
"""

import asyncio
import datetime
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional, TypeVar

from fastapi import HTTPException, Request, Response, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.api_tokens import (
    RateLimitStatus,
    ApiTokenRateLimiter,
    api_token_rate_limiter,
    has_scope_permission,
    hash_token,
    should_update_last_used,
)
from app.core.config import get_db_path
from app.core.security import SESSION_COOKIE_NAME, verify_session_token
from app.core.session_epoch import bump_session_epoch, read_session_epoch  # noqa: F401 (used by the auth routes and the CLI)
from app.core.thread_end import close_at_thread_end
from app.core.utils import parse_iso_to_utc_datetime
from app.services import day_store

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Every session token carries the session epoch it was issued under. Logout, a password change and
# reset-admin raise the stored epoch by one, which ends every session issued before. The value is
# cached per database for a few seconds; reset-admin runs in another process and is seen once the
# cache expires.
_SESSION_EPOCH_CACHE_TTL: float = 5.0  # seconds
_session_epoch_cache: dict[str, tuple[int, float]] = {}


def remember_session_epoch(epoch: int, custom_db_path: Optional[Path] = None) -> None:
    """Store a just-written epoch in the cache, so this process applies it at once."""
    _session_epoch_cache[str(custom_db_path or get_db_path())] = (epoch, time.monotonic())


def invalidate_session_epoch_cache() -> None:
    """Forget the cached session epochs; the next check reads the database."""
    _session_epoch_cache.clear()


async def current_session_epoch() -> int:
    """The stored session epoch, read from the database at most every few seconds."""
    db_key = str(get_db_path())
    cached = _session_epoch_cache.get(db_key)
    now_mono = time.monotonic()
    if cached is not None and now_mono - cached[1] <= _SESSION_EPOCH_CACHE_TTL:
        return cached[0]
    epoch = await run_db_query(read_session_epoch)
    _session_epoch_cache[db_key] = (epoch, now_mono)
    return epoch


_thread_local = threading.local()
# Bumped by reset_all_db_connections. A connection belongs to the thread that opened it
# (check_same_thread), so other threads cannot close it; each thread instead closes and reopens
# its cached connection on next use when it was opened before the latest reset.
_connection_generation = 0


# Resolved form of each database path asked for. Path.resolve() makes system calls for every
# path component (about 50 us), and every run_db_query call looks its connection up here.
_resolved_db_paths: dict[str, str] = {}


def _resolved_db_path(db_path: Path) -> str:
    raw = str(db_path)
    resolved = _resolved_db_paths.get(raw)
    if resolved is None:
        if len(_resolved_db_paths) >= 64:
            _resolved_db_paths.clear()
        resolved = _resolved_db_paths[raw] = str(Path(raw).resolve())
    return resolved


def get_thread_connection(db_path: Path) -> sqlite3.Connection:
    """
    Get or open the calling thread's cached connection for the given database path (used for
    reads and writes).
    Configures WAL mode and performance pragmas once upon connection creation.
    """
    if not hasattr(_thread_local, "connections"):
        _thread_local.connections = {}
        close_at_thread_end(_thread_local, _close_cached_connections)

    resolved_key = _resolved_db_path(db_path)
    generation = _connection_generation
    cached = _thread_local.connections.get(resolved_key)
    conn = None
    if cached is not None:
        conn, conn_generation = cached
        if conn_generation != generation:
            try:
                conn.close()
            except Exception:
                pass
            conn = None
        else:
            try:
                _ = conn.total_changes
            except sqlite3.ProgrammingError:
                conn = None

    if conn is None:
        conn = sqlite3.connect(resolved_key, check_same_thread=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA secure_delete=ON;")
        _thread_local.connections[resolved_key] = (conn, generation)

    return conn


def _close_cached_connections(state: dict) -> None:
    """Close the connections cached in one thread's attributes on _thread_local."""
    for conn, _ in list(state.get("connections", {}).values()):
        try:
            conn.close()
        except Exception:
            pass


def close_thread_local_connections() -> None:
    """
    Close all cached SQLite connections on the calling thread and clear the dictionary.
    Useful for test fixtures, thread teardown, and process shutdown.
    """
    if hasattr(_thread_local, "connections"):
        _close_cached_connections(_thread_local.__dict__)
        _thread_local.connections.clear()
    day_store.close_thread_connections()


# The SQLite connection caches, and what retires each. An operation that replaces or rewrites a
# database file while LogShed runs (as vacuum does) must reach every one of them:
# - this module's _thread_local.connections (logs.db, per thread): _connection_generation, bumped
#   here; each thread closes its own at its next use.
# - day_store's _local.connections (day files, per thread): day_store._generation, bumped by
#   day_store.forget_connections() (called here); old ones are set aside, then closed later.
# - day_store's _local.main (logs.db for catalogue writes, per thread, keyed by inode too, so a
#   replaced file gets a new one): the same day_store._generation.
# - QueueConsumer._conn (one shared connection): QueueConsumer.pause_writes() closes it.
# - core/config.py opens a short-lived connection per settings load and keeps none.
# Every per-thread cache is also closed when its thread ends (app.core.thread_end).
def reset_all_db_connections() -> None:
    """
    Retire every cached SQLite connection: the calling thread's are closed now, and every other
    thread closes its own and opens a fresh one the next time it asks for a connection.
    """
    global _connection_generation
    _connection_generation += 1
    _resolved_db_paths.clear()
    day_store.forget_connections()
    close_thread_local_connections()


async def reset_all_db_connections_async() -> None:
    """Async wrapper to reset all database connections."""
    await asyncio.to_thread(reset_all_db_connections)


# SQLite virtual machine instructions between two calls of a run_db_query interrupt check
INTERRUPT_CHECK_INSTRUCTIONS = 10_000


async def run_db_query(
    fn: Callable[[sqlite3.Connection], T],
    custom_db_path: Optional[Path] = None,
    should_interrupt: Optional[Callable[[], bool]] = None,
) -> T:
    """
    Executes a synchronous database function in a worker thread using asyncio.to_thread().
    Reuses the thread's cached connection across invocations on the same thread.

    ``should_interrupt`` is polled from the worker thread while statements run; when it returns
    True, the running statement stops with ``sqlite3.OperationalError("interrupted")``.
    """
    db_path = custom_db_path or get_db_path()

    def _execute() -> T:
        conn = get_thread_connection(db_path)
        if should_interrupt is not None:
            conn.set_progress_handler(should_interrupt, INTERRUPT_CHECK_INSTRUCTIONS)
        try:
            # The day files a search opens stop with it too
            with day_store.use_interrupt(should_interrupt), conn:
                return fn(conn)
        finally:
            if should_interrupt is not None:
                conn.set_progress_handler(None, 0)
            if conn.in_transaction:
                conn.rollback()

    return await asyncio.to_thread(_execute)


async def is_session_revoked(payload: dict[str, Any]) -> bool:
    """True when the session was issued under an older session epoch (a logout or password change since)."""
    try:
        token_epoch = int(payload.get("sv", 0))
    except (TypeError, ValueError):
        return True
    return token_epoch < await current_session_epoch()


async def get_current_user(request: Request) -> dict[str, Any]:
    """
    FastAPI dependency that validates the signed session cookie.
    Raises 401 Unauthorized if cookie is missing, invalid, or expired.
    Also checks that no logout or password change has ended the session since it was issued.
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    payload = verify_session_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session. Please log in again.",
        )

    if await is_session_revoked(payload):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="This session was ended by a sign-out or a password change. Please log in again.",
        )

    return payload


async def get_optional_user(request: Request) -> Optional[dict[str, Any]]:
    """
    FastAPI dependency that extracts user session if present, but does not raise.
    Treats user as unauthenticated if session is invalid, expired, or revoked.
    """
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return None
    payload = verify_session_token(token)
    if not payload:
        return None
    if await is_session_revoked(payload):
        return None
    return payload


# Strong references to in-flight fire-and-forget tasks (the event loop only keeps weak references).
_background_tasks: set[asyncio.Task] = set()


def _on_background_task_done(task: asyncio.Task) -> None:
    """Discard a finished background task and log any exception it raised."""
    _background_tasks.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("Background API token last_used_at update failed: %s", exc)


def _schedule_last_used_update(token_id: int) -> None:
    """Persist token last_used_at without blocking the request, retaining a reference to the task."""
    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

    def _update_last_used(conn: sqlite3.Connection) -> None:
        conn.execute(
            "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
            (now_iso, token_id),
        )
        conn.commit()

    task = asyncio.create_task(run_db_query(_update_last_used))
    _background_tasks.add(task)
    task.add_done_callback(_on_background_task_done)


def _bearer_error(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def parse_bearer_token(header: Optional[str]) -> Optional[str]:
    """
    Token from an `Authorization: Bearer <token>` header; the scheme name is case-insensitive (RFC 7235).
    Returns None when the header is missing or uses another scheme, and an empty string for a Bearer
    header that carries no token.
    """
    if not header:
        return None
    scheme, _, credentials = header.strip().partition(" ")
    if scheme.lower() != "bearer":
        return None
    return credentials.strip()


def rate_limit_headers(status_info: RateLimitStatus) -> dict[str, str]:
    """X-RateLimit-* headers (reset is in seconds until the oldest request leaves the window)."""
    return {
        "X-RateLimit-Limit": str(status_info.limit),
        "X-RateLimit-Remaining": str(status_info.remaining),
        "X-RateLimit-Reset": str(status_info.reset_seconds),
    }



async def verify_api_token(
    raw_token: str,
    required_scopes: list[str],
    *,
    rate_limiter: Optional[ApiTokenRateLimiter] = None,
    rate_limit_detail: str = "API token rate limit exceeded (maximum 120 requests per minute).",
    cache: Optional[dict[str, tuple[float, dict[str, Any]]]] = None,
    cache_lock: Optional[threading.Lock] = None,
    cache_ttl: float = 0.0,
    rate_status_sink: Optional[Callable[[RateLimitStatus], None]] = None,
) -> dict[str, Any]:
    """
    Shared Bearer API token verification used by require_api_token, the ingest endpoint and MCP.

    Check order (identical for every caller): hash lookup (or fresh cache hit) -> expiry ->
    scope -> rate limit -> throttled last_used_at update. Scope is checked before the rate
    limit so that requests rejected for insufficient scope do not consume rate limit quota.
    The optional cache stores the token record (not the scope or rate limit outcome) for cache_ttl seconds.
    On a 429 the exception carries Retry-After and X-RateLimit-* headers; on success the window status
    is passed to the optional rate_status_sink so REST callers can attach X-RateLimit-* headers.
    """
    limiter = rate_limiter if rate_limiter is not None else api_token_rate_limiter
    token_hash_val = hash_token(raw_token)
    token_info: Optional[dict[str, Any]] = None

    if cache is not None and cache_lock is not None:
        now_mono = time.monotonic()
        with cache_lock:
            entry = cache.get(token_hash_val)
            if entry is not None:
                if (now_mono - entry[0]) < cache_ttl:
                    token_info = entry[1]
                else:
                    cache.pop(token_hash_val, None)

    if token_info is None:
        def _lookup(conn: sqlite3.Connection):
            cur = conn.cursor()
            cur.execute(
                """
                SELECT id, name, token_prefix, scopes, created_at, expires_at, last_used_at, created_by
                FROM api_tokens
                WHERE token_hash = ?
                """,
                (token_hash_val,),
            )
            return cur.fetchone()

        row = await run_db_query(_lookup)
        if not row:
            raise _bearer_error("Invalid or unknown API token.")

        try:
            scopes_list = json.loads(row["scopes"]) if isinstance(row["scopes"], str) else row["scopes"]
        except Exception:
            scopes_list = []

        token_info = {
            "id": int(row["id"]),
            "name": row["name"],
            "token_prefix": row["token_prefix"],
            "scopes": scopes_list,
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
            "created_by": row["created_by"],
            "auth_type": "api_token",
        }
        if cache is not None and cache_lock is not None:
            with cache_lock:
                cache[token_hash_val] = (time.monotonic(), token_info)

    expires_at_str = token_info["expires_at"]
    if expires_at_str:
        exp_dt = parse_iso_to_utc_datetime(expires_at_str)
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        if exp_dt and exp_dt <= now_utc:
            raise _bearer_error("API token has expired.")

    if not has_scope_permission(token_info["scopes"], required_scopes):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Insufficient token scope. Required: {', '.join(required_scopes)}",
        )

    token_id = token_info["id"]
    rate_status = limiter.check_request(f"token_{token_id}")
    if not rate_status.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=rate_limit_detail,
            headers={**rate_limit_headers(rate_status), "Retry-After": str(rate_status.reset_seconds)},
        )

    if rate_status_sink is not None:
        rate_status_sink(rate_status)

    if should_update_last_used(token_id):
        _schedule_last_used_update(token_id)

    return dict(token_info)


# Registers the Bearer scheme in the OpenAPI document ("Authorize" in /docs). auto_error is off so
# the existing error responses and status codes produced by verify_api_token are unchanged.
bearer_scheme = HTTPBearer(auto_error=False, description="LogShed API token (ls_live_...)")


def require_api_token(required_scopes: list[str]) -> Callable[[Request], Any]:
    """
    FastAPI dependency factory enforcing valid Bearer API token and required scopes.
    Validates token SHA-256 hash against SQLite api_tokens table, checks expiration,
    verifies scope permissions, and enforces 120 req/min token rate limiting
    (see verify_api_token for the shared check order).
    """

    async def _dependency(
        request: Request,
        response: Response,
        _bearer: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
    ) -> dict[str, Any]:
        raw_token = parse_bearer_token(request.headers.get("Authorization"))
        if raw_token is None:
            raise _bearer_error("Authorization Bearer token required.")
        if not raw_token:
            raise _bearer_error("Invalid Bearer token.")

        def _attach_rate_headers(info: RateLimitStatus) -> None:
            response.headers.update(rate_limit_headers(info))

        return await verify_api_token(raw_token, required_scopes, rate_status_sink=_attach_rate_headers)

    return _dependency


def require_auth_or_token(required_scopes: list[str]) -> Callable[[Request], Any]:
    """
    Unified dependency: accepts either a valid admin session cookie (full access)
    or a Bearer API token with the required scopes.

    Whenever an Authorization header is present, only the token is checked and the session
    cookie is never used: the CSRF middleware skips requests carrying a Bearer header, so a
    cookie fallback would let a cross-site request with a junk token act as the admin.
    The scheme name is matched case-insensitively (RFC 7235).
    """

    async def _dependency(
        request: Request,
        response: Response,
        _bearer: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
    ) -> dict[str, Any]:
        auth_header = request.headers.get("Authorization")
        if auth_header is not None:
            raw_token = parse_bearer_token(auth_header)
            if raw_token is None:
                raise _bearer_error("Authorization Bearer token required.")
            if not raw_token:
                raise _bearer_error("Invalid Bearer token.")

            def _attach_rate_headers(info: RateLimitStatus) -> None:
                response.headers.update(rate_limit_headers(info))

            return await verify_api_token(raw_token, required_scopes, rate_status_sink=_attach_rate_headers)

        user = await get_optional_user(request)
        if user:
            user_dict = dict(user)
            user_dict["auth_type"] = "session_cookie"
            user_dict["scopes"] = ["*"]
            return user_dict

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Provide a valid session cookie or Bearer token.",
        )

    return _dependency

