"""
One address policy (app.core.net_guard) decides which outbound addresses are refused when saved:

- Docker hosts and AI provider base URLs: cloud metadata and link-local addresses;
- notification destinations: those, loopback addresses, and private addresses when
  allow_private_notification_targets is off.

Every IPv4 address is also checked in its IPv6 forms (IPv4-mapped, IPv4-compatible, NAT64).
Each policy is checked for IP literals and for a host name that resolves to the address (the
tests patch socket.getaddrinfo). The connection itself is not checked, and LogShed patches
nothing process-wide to do so.
"""

import ipaddress
import socket
from unittest.mock import patch

import apprise.utils.http as apprise_http
import pytest
import requests.sessions

from app.core.net_guard import (
    AI_PROVIDERS,
    DOCKER_HOSTS,
    is_blocked_address,
    is_blocked_docker_address,
    resolves_to_blocked_address,
    url_resolves_to_blocked_address,
)
from app.models import AiModelRefreshRequest, AiProviderConfig, SettingsUpdateRequest
from app.services.notifier import _check_ip_address_safety, validate_notification_url

PUBLIC_IP = "93.184.215.14"

# address -> (Docker hosts, AI providers, notifications, notifications with private targets off)
ADDRESS_TABLE = {
    "169.254.169.254": (True, True, True, True),
    "::169.254.169.254": (True, True, True, True),
    "::ffff:169.254.169.254": (True, True, True, True),
    "64:ff9b::a9fe:a9fe": (True, True, True, True),
    "100.100.100.200": (True, True, True, True),
    "fd00:ec2::254": (True, True, True, True),
    "fe80::1": (True, True, True, True),
    "127.0.0.1": (False, False, True, True),
    "::1": (False, False, True, True),
    "10.0.0.5": (False, False, False, True),
    "fd12:3456::7": (False, False, False, True),
    PUBLIC_IP: (False, False, False, False),
}
ADDRESSES = list(ADDRESS_TABLE)


def _addrinfo(ip: str, port) -> tuple:
    port_num = int(port) if port not in (None, "") else 0
    if ":" in ip:
        return (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, port_num, 0, 0))
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port_num))


def _install_resolver(monkeypatch, answers: dict[str, str]) -> None:
    """Patch socket.getaddrinfo: each name in answers resolves to its address."""

    def _fake_getaddrinfo(host, port, *args, **kwargs):
        if isinstance(host, bytes):
            host = host.decode("ascii")
        try:
            ipaddress.ip_address(host)
            return [_addrinfo(host, port)]
        except ValueError:
            pass
        if host not in answers:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [_addrinfo(answers[host], port)]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


def _private_targets(allowed: bool):
    def _setting(key, default=None):
        if key == "allow_private_notification_targets":
            return allowed
        return default

    return patch("app.core.config.get_cached_setting", side_effect=_setting)


class TestAddressTable:
    """IP literals, checked with the function each caller uses."""

    @pytest.mark.parametrize("address", ADDRESSES)
    def test_docker_hosts(self, address):
        assert is_blocked_docker_address(address) is ADDRESS_TABLE[address][0]

    @pytest.mark.parametrize("address", ADDRESSES)
    def test_ai_providers(self, address):
        assert is_blocked_address(address, AI_PROVIDERS) is ADDRESS_TABLE[address][1]

    @pytest.mark.parametrize("address", ADDRESSES)
    def test_notifications(self, address):
        is_safe, err = _check_ip_address_safety(ipaddress.ip_address(address), allow_private=True)
        assert is_safe is not ADDRESS_TABLE[address][2]
        assert (err is None) is is_safe

    @pytest.mark.parametrize("address", ADDRESSES)
    def test_notifications_with_private_targets_off(self, address):
        is_safe, _ = _check_ip_address_safety(ipaddress.ip_address(address), allow_private=False)
        assert is_safe is not ADDRESS_TABLE[address][3]

    def test_metadata_addresses_name_metadata_in_the_notification_error(self):
        for address in ("100.100.100.200", "fd00:ec2::254", "169.254.169.254"):
            _, err = _check_ip_address_safety(ipaddress.ip_address(address), allow_private=True)
            assert "metadata" in err


class TestHostNameResolvingToEachAddress:
    """A host name is checked by the addresses it resolves to."""

    @pytest.mark.parametrize("address", ADDRESSES)
    async def test_docker_host(self, monkeypatch, address):
        _install_resolver(monkeypatch, {"docker.example": address})
        assert await resolves_to_blocked_address("docker.example", DOCKER_HOSTS) is ADDRESS_TABLE[address][0]

    @pytest.mark.parametrize("address", ADDRESSES)
    async def test_ai_base_url(self, monkeypatch, address):
        _install_resolver(monkeypatch, {"ai.example": address})
        blocked = await url_resolves_to_blocked_address("http://ai.example:11434/v1", AI_PROVIDERS)
        assert blocked is ADDRESS_TABLE[address][1]

    @pytest.mark.parametrize("address", ADDRESSES)
    def test_notification_url(self, monkeypatch, address):
        _install_resolver(monkeypatch, {"hooks.example": address})
        with _private_targets(True):
            valid, _ = validate_notification_url("json://hooks.example/hook")
        assert valid is not ADDRESS_TABLE[address][2]

    @pytest.mark.parametrize("address", ADDRESSES)
    def test_notification_url_with_private_targets_off(self, monkeypatch, address):
        _install_resolver(monkeypatch, {"hooks.example": address})
        with _private_targets(False):
            valid, _ = validate_notification_url("json://hooks.example/hook")
        assert valid is not ADDRESS_TABLE[address][3]

    async def test_a_name_that_does_not_resolve_passes(self, monkeypatch):
        _install_resolver(monkeypatch, {})
        assert await resolves_to_blocked_address("down.example", DOCKER_HOSTS) is False
        assert await url_resolves_to_blocked_address("http://down.example/v1", AI_PROVIDERS) is False

    async def test_an_empty_url_passes(self):
        assert await url_resolves_to_blocked_address(None, AI_PROVIDERS) is False
        assert await url_resolves_to_blocked_address("", AI_PROVIDERS) is False


class TestDockerHostForms:
    """The Docker check takes the host as written in a URL: brackets and an IPv6 zone are dropped."""

    @pytest.mark.parametrize(
        "host",
        ["169.254.169.254", "169.254.1.1", "fe80::1", "fe80::1%eth0", "100.100.100.200",
         "fd00:ec2::254", "::ffff:169.254.169.254", "[fe80::2]"],
    )
    def test_blocked(self, host):
        assert is_blocked_docker_address(host) is True

    @pytest.mark.parametrize(
        "host", ["127.0.0.1", "::1", "192.168.1.20", "10.0.0.5", "172.17.0.1", "203.0.113.10", "docker.lan"]
    )
    def test_allowed(self, host):
        assert is_blocked_docker_address(host) is False


class TestAiBaseUrl:
    """AI base URLs given as an IP literal are refused by the request models."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://169.254.169.254/latest",
            "http://[::ffff:169.254.169.254]/v1",
            "http://[fd00:ec2::254]/v1",
            "https://100.100.100.200:8443/v1",
            "http://[fe80::1]:11434/v1",
        ],
    )
    def test_metadata_and_link_local_base_urls_are_refused(self, url):
        for model in (AiProviderConfig, SettingsUpdateRequest):
            with pytest.raises(ValueError, match="link-local or cloud metadata"):
                model(ai_base_url=url)
        with pytest.raises(ValueError, match="link-local or cloud metadata"):
            AiModelRefreshRequest(base_url=url)

    @pytest.mark.parametrize(
        "url",
        ["http://localhost:11434/v1", "http://127.0.0.1:1234/v1", "http://192.168.1.5:11434/v1", "https://openrouter.ai/api/v1"],
    )
    def test_local_private_and_public_base_urls_are_accepted(self, url):
        assert AiProviderConfig(ai_base_url=url).ai_base_url == url
        assert SettingsUpdateRequest(ai_base_url=url).ai_base_url == url
        assert AiModelRefreshRequest(base_url=url).base_url == url


class TestNothingPatchedProcessWide:
    """The address checks run where an address is saved; libraries keep their own behaviour."""

    def test_the_resolver_requests_and_apprise_are_left_as_they_are(self):
        import app.services.notifier  # noqa: F401  (loading it must change nothing)

        assert socket.getaddrinfo.__module__ == "socket"
        assert requests.sessions.SessionRedirectMixin.get_redirect_target.__module__ == "requests.sessions"
        pool = getattr(apprise_http, "_DNS_POOL", None)
        assert pool is None or type(pool).__module__.startswith("concurrent.futures")
