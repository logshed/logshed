"""
Start LogShed's web server: uvicorn with one worker, listening on PORT (8080) on every IPv4 address
and, where the host has IPv6, on every IPv6 address. `entrypoint.sh` runs `python -m app.serve`.

Two sockets, not one dual-stack socket on `::`: IPv4 clients then keep their plain address
(1.2.3.4, not ::ffff:1.2.3.4), which the login limit (per address, per /64 for IPv6), HTTP ingest's
source address and the audit lines use. Without IPv6 (turned off in the kernel or the container),
it listens on IPv4 only, as the syslog listeners do.
"""

import logging
import os
import socket
import sys
from typing import Optional

import uvicorn

from app.core.sockets import IPV4_ANY, ipv6_unavailable, make_ipv6_only_socket

DEFAULT_PORT = 8080

logger = logging.getLogger("uvicorn.error")


def make_ipv4_socket(port: int) -> socket.socket:
    """A TCP socket bound to every IPv4 address on `port`."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # As uvicorn does, so a restart can rebind at once
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((IPV4_ANY, port))
    except BaseException:
        sock.close()
        raise
    return sock


def bind_web_sockets(port: int) -> list[socket.socket]:
    """
    The IPv4 socket, and the IPv6-only one on the same port unless the host has no IPv6 (port 0
    picks a free port for both). Other errors are raised.
    """
    sockets = [make_ipv4_socket(port)]
    try:
        sockets.append(make_ipv6_only_socket(socket.SOCK_STREAM, sockets[0].getsockname()[1]))
    except OSError as e:
        if not ipv6_unavailable(e):
            for sock in sockets:
                sock.close()
            raise
        logger.info(f"IPv6 is not available ({e.strerror or e}): the web interface listens on IPv4 only")
    return sockets


def web_port(value: Optional[str]) -> int:
    """The port PORT names (8080 when unset or blank)."""
    value = (value or "").strip()
    if not value:
        return DEFAULT_PORT
    port = int(value)
    if not 0 < port < 65536:
        raise ValueError(f"PORT must be between 1 and 65535, not {port}")
    return port


def make_config(app: str = "app.main:app") -> uvicorn.Config:
    """
    As `uvicorn app.main:app --workers 1 --no-access-log --no-proxy-headers`: one worker, because
    the ingest queue, rate limiters and drop counters live in process memory; no proxy headers,
    because LogShed decides which proxies may set X-Forwarded-For and X-Forwarded-Proto
    (TRUSTED_PROXIES), and uvicorn would otherwise trust any connection from loopback.
    """
    return uvicorn.Config(app, workers=1, access_log=False, proxy_headers=False)


def main() -> None:
    try:
        port = web_port(os.environ.get("PORT"))
    except ValueError as e:
        sys.exit(f"Invalid PORT: {e}")
    # Made first: it sets up uvicorn's logging, which the binding below writes to
    config = make_config()
    try:
        sockets = bind_web_sockets(port)
    except OSError as e:
        logger.error(f"The web interface cannot listen on port {port}: {e}")
        sys.exit(1)
    # uvicorn names no address for sockets it is handed
    families = " and ".join("IPv6" if sock.family == socket.AF_INET6 else "IPv4" for sock in sockets)
    logger.info(f"Web interface listening on port {port} ({families})")
    uvicorn.Server(config).run(sockets=sockets)


if __name__ == "__main__":
    main()
