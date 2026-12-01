"""
Shared address checks for outbound connections (SSRF protection).

classify_address knows every address class LogShed treats as special: cloud metadata service
addresses, link-local, loopback and private ranges, also when an IPv4 address is wrapped in an
IPv6 form (IPv4-mapped, IPv4-compatible or NAT64). Each kind of outbound connection has an
AddressPolicy naming the classes it refuses:

- Docker hosts and AI provider base URLs refuse cloud metadata and link-local addresses.
  Private and loopback addresses stay allowed on purpose: Docker hosts, socket proxies and
  local models (Ollama, LM Studio) normally live on the LAN or on this machine.
- Notification destinations also refuse loopback addresses and Docker's ports, and private
  addresses when allow_private_notification_targets is off (services/notifier.py).

The checks run when an address is saved (and, for notifications, again before each send): a
host name is checked by the addresses it resolves to then. The connection itself is not
checked, so a DNS answer that changes later (DNS rebinding) is not caught; only the signed-in
administrator can set these addresses.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# How long a save waits for a host name lookup before treating the name as unresolvable
RESOLVE_TIMEOUT_SECONDS = 3.0

CLOUD_METADATA = "cloud metadata"
LINK_LOCAL = "link-local"
LOOPBACK = "loopback"
PRIVATE = "private"

# 169.254.169.254: AWS, Google Cloud, Azure, Oracle Cloud, DigitalOcean and others. The other
# two are outside the link-local ranges: fd00:ec2::254 is AWS over IPv6 (inside the private
# fc00::/7) and 100.100.100.200 is Alibaba Cloud.
CLOUD_METADATA_ADDRESSES = frozenset({
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("fd00:ec2::254"),
    ipaddress.ip_address("100.100.100.200"),
})
_THIS_NETWORK = ipaddress.ip_network("0.0.0.0/8")
_IPV4_COMPATIBLE_NETWORK = ipaddress.ip_network("::/96")
_NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")


@dataclass(frozen=True)
class AddressPolicy:
    """The address classes and ports one kind of outbound connection refuses."""

    target: str
    blocked_classes: frozenset[str]
    blocked_ports: frozenset[int] = frozenset()


DOCKER_HOSTS = AddressPolicy("Docker host", frozenset({CLOUD_METADATA, LINK_LOCAL}))
AI_PROVIDERS = AddressPolicy("AI provider", frozenset({CLOUD_METADATA, LINK_LOCAL}))
NOTIFICATION_TARGETS = AddressPolicy(
    "notification destination",
    frozenset({CLOUD_METADATA, LINK_LOCAL, LOOPBACK}),
    frozenset({2375, 2376}),
)
PUBLIC_NOTIFICATION_TARGETS = AddressPolicy(
    "notification destination",
    NOTIFICATION_TARGETS.blocked_classes | {PRIVATE},
    NOTIFICATION_TARGETS.blocked_ports,
)


def notification_policy(allow_private: bool) -> AddressPolicy:
    """The notification policy for the allow_private_notification_targets setting."""
    return NOTIFICATION_TARGETS if allow_private else PUBLIC_NOTIFICATION_TARGETS


def unwrap_ipv4(ip: IPAddress) -> IPAddress:
    """The IPv4 address inside an IPv4-mapped, IPv4-compatible or NAT64 IPv6 address; ip otherwise."""
    if not isinstance(ip, ipaddress.IPv6Address):
        return ip
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    # :: and ::1 are the IPv6 unspecified and loopback addresses, not IPv4-compatible forms
    if (ip in _IPV4_COMPATIBLE_NETWORK and int(ip) > 1) or ip in _NAT64_NETWORK:
        return ipaddress.IPv4Address(ip.packed[-4:])
    return ip


def parse_ip(host: str) -> Optional[IPAddress]:
    """Parse an IP literal (dropping brackets and any IPv6 zone, unwrapping IPv4 in IPv6 forms)."""
    try:
        ip = ipaddress.ip_address(host.strip("[]").split("%", 1)[0])
    except ValueError:
        return None
    return unwrap_ipv4(ip)


def classify_address(ip: IPAddress) -> Optional[str]:
    """CLOUD_METADATA, LINK_LOCAL, LOOPBACK or PRIVATE (the first that applies), or None for other addresses."""
    ip = unwrap_ipv4(ip)
    if ip in CLOUD_METADATA_ADDRESSES:
        return CLOUD_METADATA
    if ip.is_link_local:
        return LINK_LOCAL
    if ip.is_loopback or ip.is_unspecified or ip in _THIS_NETWORK:
        return LOOPBACK
    if ip.is_private:
        return PRIVATE
    return None


def blocked_address_class(ip: IPAddress, policy: AddressPolicy) -> Optional[str]:
    """The class of ip when policy refuses it, otherwise None."""
    address_class = classify_address(ip)
    return address_class if address_class in policy.blocked_classes else None


def is_blocked_address(host: str, policy: AddressPolicy) -> bool:
    """True when host is an IP literal that policy refuses (host names are not resolved)."""
    ip = parse_ip(host)
    return ip is not None and blocked_address_class(ip, policy) is not None


def is_blocked_docker_address(host: str) -> bool:
    """True when host is an IP literal in a link-local range or a cloud metadata address."""
    return is_blocked_address(host, DOCKER_HOSTS)


async def resolve_host_addresses(host: str) -> list[str]:
    """Resolve a host name off the event loop; an unresolvable name yields no addresses."""
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(host, None, type=socket.SOCK_STREAM),
            timeout=RESOLVE_TIMEOUT_SECONDS,
        )
    except (OSError, UnicodeError, asyncio.TimeoutError):
        return []
    return [str(info[4][0]) for info in infos]


async def resolves_to_blocked_address(host: str, policy: AddressPolicy) -> bool:
    """True when host is, or is a name resolving to, an address policy refuses. A name that does not resolve passes."""
    if parse_ip(host) is not None:
        return is_blocked_address(host, policy)
    return any(is_blocked_address(addr, policy) for addr in await resolve_host_addresses(host))


async def url_resolves_to_blocked_address(url: Optional[str], policy: AddressPolicy) -> bool:
    """resolves_to_blocked_address for the host of an http(s) URL; False for an empty URL or one without a host."""
    try:
        host = urlsplit(url.strip()).hostname if url else None
    except ValueError:
        return False
    return bool(host) and await resolves_to_blocked_address(host, policy)
