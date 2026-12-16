"""The web server's launcher: an IPv4 socket and an IPv6-only socket, or IPv4 alone without IPv6."""

import errno
import logging
import socket
import threading
import time

import httpx
import pytest

from app import serve


def _ipv6_loopback_works() -> bool:
    if not socket.has_ipv6:
        return False
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


@pytest.fixture
def plain_logger(monkeypatch):
    """serve's logger is uvicorn's, which stops propagating once uvicorn sets up logging: caplog sees this one."""
    monkeypatch.setattr(serve, "logger", logging.getLogger("tests.serve"))


def _close(sockets):
    for sock in sockets:
        sock.close()


@pytest.mark.skipif(not _ipv6_loopback_works(), reason="no IPv6 on this machine")
def test_binds_ipv4_and_an_ipv6_only_socket_on_the_same_port():
    sockets = serve.bind_web_sockets(0)
    try:
        v4, v6 = sockets
        assert (v4.family, v4.getsockname()[0]) == (socket.AF_INET, "0.0.0.0")
        assert (v6.family, v6.getsockname()[0]) == (socket.AF_INET6, "::")
        assert v4.getsockname()[1] == v6.getsockname()[1]
        # IPv4 clients must reach the IPv4 socket, not arrive on the IPv6 one as ::ffff:1.2.3.4
        assert v6.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) == 1
    finally:
        _close(sockets)


def test_without_ipv6_it_listens_on_ipv4_only(monkeypatch, caplog, plain_logger):
    caplog.set_level(logging.INFO)
    def no_ipv6(kind, port):
        raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")

    monkeypatch.setattr(serve, "make_ipv6_only_socket", no_ipv6)
    sockets = serve.bind_web_sockets(0)
    try:
        assert [s.family for s in sockets] == [socket.AF_INET]
        assert "the web interface listens on IPv4 only" in caplog.text
    finally:
        _close(sockets)


def test_a_busy_ipv6_port_is_an_error_and_the_ipv4_socket_is_closed(monkeypatch):
    opened = []
    make_v4 = serve.make_ipv4_socket

    def track(port):
        opened.append(make_v4(port))
        return opened[-1]

    def busy(kind, port):
        raise OSError(errno.EADDRINUSE, "Address already in use")

    monkeypatch.setattr(serve, "make_ipv4_socket", track)
    monkeypatch.setattr(serve, "make_ipv6_only_socket", busy)
    with pytest.raises(OSError) as raised:
        serve.bind_web_sockets(0)
    assert raised.value.errno == errno.EADDRINUSE
    assert opened[0].fileno() == -1


def test_a_busy_port_stops_the_server_with_a_message(monkeypatch, caplog, plain_logger):
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        holder.bind(("0.0.0.0", 0))
        holder.listen()
        monkeypatch.setenv("PORT", str(holder.getsockname()[1]))
        monkeypatch.setattr(serve.uvicorn.Server, "run", lambda self, sockets=None: pytest.fail("must not start"))
        with pytest.raises(SystemExit) as stopped:
            serve.main()
        assert stopped.value.code == 1
        assert f"cannot listen on port {holder.getsockname()[1]}" in caplog.text
    finally:
        holder.close()


@pytest.mark.parametrize(("value", "port"), [(None, 8080), ("", 8080), (" 9000 ", 9000)])
def test_port_comes_from_the_environment(value, port):
    assert serve.web_port(value) == port


@pytest.mark.parametrize("value", ["http", "0", "70000"])
def test_a_port_that_is_not_one_is_refused(value):
    with pytest.raises(ValueError):
        serve.web_port(value)


def test_the_server_runs_one_worker_without_access_log_or_proxy_headers():
    config = serve.make_config()
    assert (config.app, config.workers, config.access_log, config.proxy_headers) == ("app.main:app", 1, False, False)


async def _echo_client_address(scope, receive, send):
    """A one-route app that answers with the client address uvicorn gives it."""
    if scope["type"] != "http":
        return
    body = scope["client"][0].encode()
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": body})


@pytest.mark.skipif(not _ipv6_loopback_works(), reason="no IPv6 on this machine")
def test_ipv4_and_ipv6_clients_arrive_with_their_own_address():
    config = serve.make_config()
    config.app = _echo_client_address
    config.lifespan = "off"
    sockets = serve.bind_web_sockets(0)
    port = sockets[0].getsockname()[1]
    server = serve.uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started
        with httpx.Client(timeout=5) as client:
            assert client.get(f"http://127.0.0.1:{port}/").text == "127.0.0.1"
            assert client.get(f"http://[::1]:{port}/").text == "::1"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        _close(sockets)


def test_the_start_names_the_port_and_families(monkeypatch, caplog, plain_logger):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("PORT", "0")
    started = []
    monkeypatch.setattr(serve.uvicorn.Server, "run", lambda self, sockets=None: started.append(sockets))
    monkeypatch.setattr(serve, "web_port", lambda value: 0)
    serve.main()
    try:
        families = "IPv4 and IPv6" if len(started[0]) == 2 else "IPv4"
        assert f"Web interface listening on port 0 ({families})" in caplog.text
    finally:
        _close(started[0])

