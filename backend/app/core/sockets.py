"""
Listening sockets on every IPv4 and every IPv6 address, shared by the syslog listeners and the web
server (app/serve.py). Imports nothing from LogShed, so the web server's launcher can bind its
sockets before the app is loaded.
"""

import errno
import socket

# The addresses the syslog listeners bind when no host is given: every IPv4 and every IPv6 address.
IPV4_ANY = "0.0.0.0"
IPV6_ANY = "::"

# Errors that mean the container has no IPv6 (the kernel has it turned off, or no IPv6 address),
# as opposed to a port in use or a permission error.
_IPV6_UNAVAILABLE_ERRNOS = frozenset({errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT, errno.EADDRNOTAVAIL})


def ipv6_unavailable(exc: OSError) -> bool:
    """True when binding an IPv6 socket failed because there is no IPv6, not because of the port."""
    return exc.errno in _IPV6_UNAVAILABLE_ERRNOS


def make_ipv6_only_socket(kind: int, port: int) -> socket.socket:
    """
    A socket bound to every IPv6 address on `port`, with IPV6_V6ONLY set so it takes no IPv4
    traffic: IPv4 senders reach the IPv4 socket and keep their plain address (1.2.3.4, not
    ::ffff:1.2.3.4), which is what host aliases and host filters match.
    """
    if not socket.has_ipv6:
        raise OSError(errno.EAFNOSUPPORT, "Python was built without IPv6")
    sock = socket.socket(socket.AF_INET6, kind)
    try:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        if kind == socket.SOCK_STREAM:
            # As asyncio does for an IPv4 TCP server, so a restart can rebind at once
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((IPV6_ANY, port))
    except BaseException:
        sock.close()
        raise
    return sock
