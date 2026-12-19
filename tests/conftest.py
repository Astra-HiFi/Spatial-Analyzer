"""Gemeinsame Test-Einstellungen."""

import os
import socket
from contextvars import ContextVar
from urllib.parse import urlsplit

import pytest
import requests

# G1 i: Bereits vor der Test-Collection sperren, auch wenn eine Session-Fabrik
# vorher in einen anderen Namensraum importiert wurde. Keine echten REW-Ports.
_test_servers: set[tuple[str, int]] = set()


def live_modus(config) -> bool:
    """M3: Nur mit SPATIAL_REW_LIVE UND `-m live` laufen ausschliesslich die Live-Vertragstests,
    dann ohne Netzsperre. Jeder andere Lauf behaelt die Sperre (G1 i)."""
    return bool(os.environ.get("SPATIAL_REW_LIVE")) and config.getoption("markexpr") == "live"


def pytest_configure(config):
    if live_modus(config):
        return
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    send = requests.Session.send
    # Windows baut das interne asyncio-Socketpaar über einen vom System
    # zugewiesenen Loopback-Port auf. Nur innerhalb dieses Aufrufs zulassen.
    in_pair = ContextVar("in_socketpair", default=False)
    socketpair = socket.socketpair

    def local_pair(*args, **kwargs):
        token = in_pair.set(True)
        try:
            return socketpair(*args, **kwargs)
        finally:
            in_pair.reset(token)

    patch.setattr(socket, "socketpair", local_pair)

    def checked_send(session, request, **kwargs):
        url = urlsplit(request.url)
        if (request.method != "GET" or url.scheme != "http"
                or (url.hostname, url.port) not in _test_servers):
            pytest.fail("HTTP ausserhalb des lokalen Testservers gesperrt")
        return send(session, request, **kwargs)

    def protect(connect):
        def checked(sock, address):
            if sock.family in (socket.AF_INET, socket.AF_INET6) and address[:2] not in _test_servers:
                host, port = address[:2]
                if not (in_pair.get() and host in ("127.0.0.1", "::1") and port >= 1024 and not 4735 <= port <= 4745):
                    pytest.fail("Socket ausserhalb des lokalen Testservers gesperrt")
            return connect(sock, address)
        return checked

    patch.setattr(requests.Session, "send", checked_send)
    for method in ("connect", "connect_ex"):
        patch.setattr(socket.socket, method, protect(getattr(socket.socket, method)))


@pytest.fixture
def allow_test_server():
    """Nur den gebundenen HTTP-Testserver auf einem dynamischen Loopback-Port zulassen."""
    def allow(server):
        host, port = server.socket.getsockname()
        assert host == "127.0.0.1" and port >= 1024 and not 4735 <= port <= 4745
        _test_servers.add((host, port))

    try:
        yield allow
    finally:
        _test_servers.clear()


@pytest.fixture(autouse=True)
def _no_rew_port_probe(monkeypatch):
    """CLI-Tests sollen keine echten localhost-Ports nach REW absuchen (langsam,
    und ein lokal laufendes REW wuerde das Ergebnis beeinflussen)."""
    from spatial_analyzer import guided_session

    from spatial_analyzer import rew_client

    monkeypatch.setattr(guided_session, "find_rew_base_url", lambda *a, **k: rew_client.DEFAULT_BASE_URL)
    monkeypatch.setattr(rew_client, "pruefe_einzelinstanz", lambda url: None)

@pytest.fixture(scope="session", autouse=True)
def _isolierte_rew_sperre(tmp_path_factory):
    """Parallele Testlaeufe konkurrieren nie mit der produktiven Messkampagne."""
    from spatial_analyzer import rew_sperre

    pfad = tmp_path_factory.mktemp("rew-sperre") / "test.lock"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(rew_sperre, "_pfad", lambda: pfad)
        yield
