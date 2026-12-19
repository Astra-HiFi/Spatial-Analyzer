"""G1 i: Selbst bei falsch injizierter Session darf kein HTTP zu REW gelangen."""
import socket
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest
import requests

from spatial_analyzer.rew_client import local_http_session as separate_factory


@pytest.mark.parametrize("factory", [requests.Session, separate_factory])
@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_http_before_adapter(factory, host, monkeypatch):
    # Zweite Sicherung der Gegenprobe: Auch ohne die Sperre erreicht nichts REW.
    def stop(*args, **kwargs):
        pytest.fail("Adapter erreicht")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", stop)
    with factory() as session, pytest.raises(pytest.fail.Exception, match="HTTP ausserhalb"):
        session.put(f"http://{host}:4735/measurements/test", timeout=0.1)


@pytest.mark.parametrize("method", ["connect", "connect_ex"])
def test_socket_before_os(method):
    # Kein echtes Socket-Handle. Der originale Deskriptor wuerde TypeError ausloesen.
    class Dummy:
        family = socket.AF_INET

    with pytest.raises(pytest.fail.Exception, match="Socket ausserhalb"):
        getattr(socket.socket, method)(Dummy(), ("127.0.0.1", 4735))


def test_only_own_server_after_explicit_registration(allow_test_server):
    class Probe(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(204)
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Probe) as server, separate_factory() as session:
        address = server.server_address
        url = f"http://127.0.0.1:{address[1]}/version"
        with pytest.raises(pytest.fail.Exception, match="HTTP ausserhalb"):
            session.get(url, timeout=1)
        with socket.socket() as sock, pytest.raises(pytest.fail.Exception, match="Socket ausserhalb"):
            sock.connect(address)
        allow_test_server(server)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            assert session.get(url, timeout=2).status_code == 204
            with pytest.raises(pytest.fail.Exception, match="HTTP ausserhalb"):
                session.put(url, timeout=1)
        finally:
            server.shutdown()
            thread.join(timeout=2)
