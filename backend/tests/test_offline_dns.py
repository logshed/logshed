"""The test suite's own resolver (conftest.py): no host name lookup leaves the machine."""

import socket

import pytest

from tests.conftest import _PUBLIC_TEST_ADDRESS, _offline_getaddrinfo


def _real(host, port, family=0, type=0, proto=0, flags=0):
    return [("real", host, port)]


resolve = _offline_getaddrinfo(_real)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "[::1]", "localhost", "web.localhost", b"10.0.0.1", None])
def test_literals_and_localhost_go_to_the_real_resolver(host):
    assert resolve(host, 80) == [("real", host, 80)]


@pytest.mark.parametrize("host", ["discord.com", b"api.pushover.net", "hooks.slack.com."])
def test_a_public_name_resolves_to_the_public_test_address(host):
    [(family, type_, proto, _, address)] = resolve(host, 443)
    assert family == socket.AF_INET and type_ == socket.SOCK_STREAM and proto == socket.IPPROTO_TCP
    assert address == (_PUBLIC_TEST_ADDRESS, 443)


@pytest.mark.parametrize("port, expected", [(None, 0), ("8443", 8443), (b"80", 80), ("https", 443)])
def test_ports_given_as_text_or_service_names(port, expected):
    assert resolve("example.org", port)[0][4][1] == expected


@pytest.mark.parametrize("host", ["docker-proxy", "nas.lan", "printer.local", "x.invalid", "a.test", "box.home.arpa", "c.internal"])
def test_names_that_do_not_resolve_on_a_real_network_fail(host):
    with pytest.raises(socket.gaierror):
        resolve(host, 80)


def test_an_ipv6_only_lookup_of_a_public_name_fails():
    with pytest.raises(socket.gaierror):
        resolve("discord.com", 443, socket.AF_INET6)
