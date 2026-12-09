"""
Model Context Protocol (MCP) FastAPI routes.

Supports remote connections from AI assistants and IDE plugins via:
- /mcp and /api/v1/mcp (Streamable HTTP transport; the token is checked on every request)
- /api/v1/mcp/sse      (hidden alias of the same transport, for configs written for the SSE path)

The legacy Server-Sent Events transport was removed in 2.0.0: a GET on /api/v1/mcp/sse that opens
no Streamable HTTP stream, and any POST to /api/v1/mcp/messages, answer 410 naming /api/v1/mcp.

Enforces the enable_mcp runtime toggle and API token authentication. Connecting needs only
the logs:read scope; each tool and resource checks its own scope (see app.mcp.server), using
the verified caller that these routes attach to every request (MCP_ACCESS_SCOPE_KEY).
"""

import asyncio
import logging
import time
from typing import Any, Optional

import anyio
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from mcp.server.mcpserver import MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import Message, Receive, Scope, Send

from app.api.deps import parse_bearer_token, verify_api_token
from app.core.api_tokens import has_scope_permission
from app.core.config import env_bool, get_cached_setting
from app.mcp.server import MCP_ACCESS_SCOPE_KEY, McpAccess, create_mcp_server

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mcp", tags=["Model Context Protocol"])

# Scope needed to connect at all; tools and resources check their own scopes on top of this.
REQUIRED_MCP_SCOPES = ["logs:read"]

_mcp_server: Optional[MCPServer] = None
_session_manager: Optional[StreamableHTTPSessionManager] = None
_session_manager_task: Optional[asyncio.Task] = None
_session_manager_stop_event: Optional[asyncio.Event] = None
_session_manager_started_event: Optional[asyncio.Event] = None

# Token id -> cancel scopes of its open Streamable HTTP GET streams, so revoking the token ends them
_streamable_get_streams: dict[int, set[anyio.CancelScope]] = {}

# Largest accepted MCP request body. JSON-RPC messages are a few KB, and the MCP library reads a whole
# body into memory, so the routes read it first and refuse anything larger (413).
MCP_MAX_BODY_BYTES = 1024 * 1024

QUERY_TOKEN_WARNING_INTERVAL_SECONDS = 600.0
_last_query_token_warning = 0.0
_legacy_sse_warned = False

LEGACY_SSE_REMOVED_DETAIL = (
    "The legacy MCP SSE transport was removed in LogShed 2.0.0. "
    "Point your MCP client at /api/v1/mcp (Streamable HTTP)."
)


def _legacy_sse_gone() -> HTTPException:
    """The answer to a legacy SSE request, with one warning per process in LogShed's own log."""
    global _legacy_sse_warned
    if not _legacy_sse_warned:
        _legacy_sse_warned = True
        logger.warning(
            "An MCP client tried the legacy SSE transport (/api/v1/mcp/sse), which LogShed 2.0.0 removed. "
            "Point the client at /api/v1/mcp (Streamable HTTP)."
        )
    return HTTPException(status_code=status.HTTP_410_GONE, detail=LEGACY_SSE_REMOVED_DETAIL)

QUERY_TOKEN_DESCRIPTION = (
    "Refused by default; accepted only when MCP_ALLOW_QUERY_TOKEN=true, for clients that cannot send headers. "
    "URLs can end up in proxy logs, so prefer the Authorization: Bearer header."
)

class AlreadySentResponse(Response):
    """Sentinel response indicating ASGI response was already streamed to the client."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        pass


def get_mcp_server() -> MCPServer:
    """Retrieve or initialize the singleton MCP server instance."""
    global _mcp_server
    if _mcp_server is None:
        _mcp_server = create_mcp_server()
    return _mcp_server


def get_mcp_session_manager() -> StreamableHTTPSessionManager:
    """Retrieve or initialize the singleton StreamableHTTPSessionManager instance."""
    global _session_manager
    if _session_manager is None:
        server = get_mcp_server()
        _session_manager = StreamableHTTPSessionManager(
            app=server._lowlevel_server,
            event_store=None,
            json_response=False,
            stateless=False,
            security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
    return _session_manager


async def _run_session_manager_worker(
    sm: StreamableHTTPSessionManager,
    stop_event: asyncio.Event,
    started_event: asyncio.Event,
) -> None:
    try:
        async with sm.run():
            started_event.set()
            await stop_event.wait()
    except asyncio.CancelledError:
        pass
    except Exception as e:
        logger.warning(f"StreamableHTTP session manager terminated: {e}")


async def ensure_session_manager_started() -> StreamableHTTPSessionManager:
    """Ensure the StreamableHTTP session manager task group is running and ready."""
    global _session_manager, _session_manager_task, _session_manager_stop_event, _session_manager_started_event
    current_loop = asyncio.get_running_loop()
    if _session_manager_task is not None:
        try:
            task_loop = _session_manager_task.get_loop()
            if task_loop is not current_loop or task_loop.is_closed():
                _session_manager = None
                _session_manager_task = None
                _session_manager_stop_event = None
                _session_manager_started_event = None
        except Exception:
            _session_manager = None
            _session_manager_task = None
            _session_manager_stop_event = None
            _session_manager_started_event = None

    sm = get_mcp_session_manager()
    if sm._task_group is None:
        if _session_manager_task is None or _session_manager_task.done():
            _session_manager_stop_event = asyncio.Event()
            _session_manager_started_event = asyncio.Event()
            _session_manager_task = asyncio.create_task(
                _run_session_manager_worker(sm, _session_manager_stop_event, _session_manager_started_event)
            )
        await _session_manager_started_event.wait()
    return sm


async def stop_mcp_session_manager() -> None:
    """Gracefully stop the StreamableHTTP session manager and cancel background tasks."""
    global _session_manager, _session_manager_task, _session_manager_stop_event, _session_manager_started_event
    if _session_manager_stop_event is not None:
        _session_manager_stop_event.set()
    if _session_manager_task is not None and not _session_manager_task.done():
        try:
            await asyncio.wait_for(_session_manager_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _session_manager_task.cancel()
    _session_manager = None
    _session_manager_task = None
    _session_manager_stop_event = None
    _session_manager_started_event = None


async def validate_mcp_token(raw_token: str) -> dict[str, Any]:
    """
    Validate a raw API token against the SQLite api_tokens table.
    Enforces expiration, required MCP scopes, and rate limiting via the shared verifier.
    """
    return await verify_api_token(raw_token, REQUIRED_MCP_SCOPES)


def _require_mcp_enabled() -> None:
    if not get_cached_setting("enable_mcp", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Model Context Protocol is disabled in system settings",
        )


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def query_token_allowed() -> bool:
    """?token= is off by default because URLs (and so the token) are written to reverse proxy access logs."""
    return env_bool("MCP_ALLOW_QUERY_TOKEN", False)


def _warn_query_token_used() -> None:
    global _last_query_token_warning
    now = time.monotonic()
    if _last_query_token_warning and (now - _last_query_token_warning) < QUERY_TOKEN_WARNING_INTERVAL_SECONDS:
        return
    _last_query_token_warning = now
    logger.warning(
        "MCP accepted an API token from the URL query string (MCP_ALLOW_QUERY_TOKEN is on); URLs can end up "
        "in proxy logs, so prefer the Authorization header."
    )


def _extract_raw_token(request: Request, query_token: Optional[str]) -> Optional[str]:
    """Token from the Authorization header (Bearer or raw value), else from ?token= when allowed."""
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.strip():
        bearer_token = parse_bearer_token(auth_header)
        if bearer_token is not None:
            return bearer_token or None
        return auth_header.strip()
    if query_token and query_token.strip():
        if not query_token_allowed():
            raise _unauthorized(
                "API tokens in the URL query string are disabled because they are written to proxy access logs. "
                "Send the token in the Authorization: Bearer header (MCP_ALLOW_QUERY_TOKEN=true accepts "
                "query string tokens again)."
            )
        _warn_query_token_used()
        return query_token.strip()
    return None


def _close_token_get_streams(token_id: int) -> int:
    """End every open Streamable HTTP GET stream opened with the given token."""
    scopes = _streamable_get_streams.pop(token_id, set())
    for cancel_scope in scopes:
        cancel_scope.cancel()
    return len(scopes)


def on_token_revoked(token_id: int) -> None:
    """Called when an API token is deleted: its open Streamable HTTP GET streams are closed."""
    closed = _close_token_get_streams(token_id)
    if closed:
        logger.info("Closed %d MCP stream(s) for revoked API token %d", closed, token_id)


def on_token_updated(token_id: int, new_scopes: Optional[list[str]]) -> None:
    """
    Called after an API token's name or scopes change (new_scopes is None for a rename only).
    Every request re-reads the token, so only its open GET streams need closing, straight away,
    when the new scopes no longer allow connecting to MCP.
    """
    if new_scopes is None or has_scope_permission(new_scopes, REQUIRED_MCP_SCOPES):
        return
    closed = _close_token_get_streams(token_id)
    if closed:
        logger.info(
            "Closed %d MCP stream(s) for API token %d, whose scopes no longer include %s",
            closed,
            token_id,
            ", ".join(REQUIRED_MCP_SCOPES),
        )


def _body_too_large() -> HTTPException:
    return HTTPException(
        status_code=413,
        detail=f"MCP request body exceeds the limit of {MCP_MAX_BODY_BYTES} bytes.",
    )


async def _receive_with_capped_body(request: Request) -> Receive:
    """
    Read the request body, refusing it (413) above MCP_MAX_BODY_BYTES, and return a receive callable
    that hands the body to the MCP library and then passes on later messages (such as a disconnect).
    """
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            declared_len = int(declared)
        except ValueError:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid Content-Length header.")
        if declared_len > MCP_MAX_BODY_BYTES:
            raise _body_too_large()

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MCP_MAX_BODY_BYTES:
            raise _body_too_large()

    replayed = False
    raw_receive = request.receive

    async def receive() -> Message:
        nonlocal replayed
        if not replayed:
            replayed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}
        return await raw_receive()

    return receive


async def _handle_streamable_request(request: Request, scope: Scope, token_info: dict[str, Any]) -> None:
    """
    Pass a Streamable HTTP request to the session manager. A GET opens a long-lived event stream, which is
    registered under its token so that revoking the token, or removing its logs:read scope, ends it.
    Other requests carry a body, read first under the size cap.
    """
    sm = await ensure_session_manager_started()
    if request.method != "GET":
        receive = await _receive_with_capped_body(request)
        await sm.handle_request(scope, receive, request._send)
        return

    token_id = int(token_info["id"])
    with anyio.CancelScope() as cancel_scope:
        streams = _streamable_get_streams.setdefault(token_id, set())
        streams.add(cancel_scope)
        try:
            await sm.handle_request(scope, request.receive, request._send)
        finally:
            streams.discard(cancel_scope)
            if not streams and _streamable_get_streams.get(token_id) is streams:
                _streamable_get_streams.pop(token_id, None)


async def _dispatch_streamable_http(request: Request, token: Optional[str] = None) -> Response:
    """Validate token and dispatch request to the Streamable HTTP session manager."""
    # 1. Verify enable_mcp setting
    _require_mcp_enabled()

    # 2. Extract and validate Bearer token
    raw_token = _extract_raw_token(request, token)
    if not raw_token:
        raise _unauthorized("Authorization Bearer token required.")

    token_info = await validate_mcp_token(raw_token)

    # 3. Ensure Accept header includes application/json and text/event-stream for streaming compatibility
    scope = dict(request.scope)
    # Tools read the caller of each message from the request that carries it (see app.mcp.server)
    scope[MCP_ACCESS_SCOPE_KEY] = McpAccess.from_token(token_info)
    headers = list(scope.get("headers", []))
    accept_val = None
    accept_idx = -1
    for idx, (hname, hval) in enumerate(headers):
        if hname.lower() == b"accept":
            accept_val = hval
            accept_idx = idx
            break

    if accept_val is None or accept_val == b"*/*" or (b"application/json" in accept_val and b"text/event-stream" not in accept_val):
        new_accept = b"application/json, text/event-stream"
        if accept_idx >= 0:
            headers[accept_idx] = (b"accept", new_accept)
        else:
            headers.append((b"accept", new_accept))
        scope["headers"] = headers

    # 4. Dispatch to Streamable HTTP session manager
    await _handle_streamable_request(request, scope, token_info)
    return AlreadySentResponse()


# Streamable HTTP routes on /mcp and /mcp/
@router.post("")
@router.post("/")
@router.get("")
@router.get("/")
@router.delete("")
@router.delete("/")
async def handle_mcp_streamable_http_root(
    request: Request,
    token: Optional[str] = Query(None, description=QUERY_TOKEN_DESCRIPTION),
):
    """Handle Streamable HTTP transport requests on the root MCP endpoint."""
    return await _dispatch_streamable_http(request, token)


# Streamable HTTP routes on /mcp/sse (POST and DELETE; kept for clients configured with /sse)
@router.post("/sse", include_in_schema=False)
@router.delete("/sse", include_in_schema=False)
async def handle_mcp_streamable_http_sse(
    request: Request,
    token: Optional[str] = Query(None, description=QUERY_TOKEN_DESCRIPTION),
):
    """Handle Streamable HTTP requests directed at the SSE sub-path."""
    return await _dispatch_streamable_http(request, token)


@router.get("/sse", include_in_schema=False)
async def handle_mcp_sse(
    request: Request,
    token: Optional[str] = Query(None, description=QUERY_TOKEN_DESCRIPTION),
):
    """
    Open a Streamable HTTP standalone GET event stream (mcp-session-id present). Without that header
    this was the legacy SSE transport, removed in 2.0.0: the request gets 410 naming /api/v1/mcp.
    """
    _require_mcp_enabled()
    raw_token = _extract_raw_token(request, token)
    if not raw_token:
        raise _unauthorized("Authorization Bearer token required.")
    token_info = await validate_mcp_token(raw_token)

    if "mcp-session-id" not in request.headers:
        raise _legacy_sse_gone()
    request.scope[MCP_ACCESS_SCOPE_KEY] = McpAccess.from_token(token_info)
    await _handle_streamable_request(request, request.scope, token_info)
    return AlreadySentResponse()


@router.post("/messages", include_in_schema=False)
@router.post("/messages/", include_in_schema=False)
async def handle_mcp_messages(
    request: Request,
    token: Optional[str] = Query(None, description=QUERY_TOKEN_DESCRIPTION),
):
    """The legacy SSE transport's message path, removed in 2.0.0: 410 naming /api/v1/mcp."""
    _require_mcp_enabled()
    raw_token = _extract_raw_token(request, token)
    if not raw_token:
        raise _unauthorized("Authorization Bearer token required.")
    await validate_mcp_token(raw_token)
    raise _legacy_sse_gone()
