import socket
import ssl
import threading

from blocker.visit_monitor import VisitMonitor, parse_http_host, parse_tls_sni


def client_hello(server_name: str) -> bytes:
    """Produce a real TLS ClientHello using Python's own ssl module."""
    ctx = ssl.create_default_context()
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = ctx.wrap_bio(incoming, outgoing, server_hostname=server_name)
    try:
        tls.do_handshake()
    except ssl.SSLWantReadError:
        pass
    return outgoing.read()


def test_parse_sni_from_real_client_hello():
    assert parse_tls_sni(client_hello("www.facebook.com")) == "www.facebook.com"


def test_parse_sni_rejects_garbage():
    assert parse_tls_sni(b"") is None
    assert parse_tls_sni(b"GET / HTTP/1.1\r\n") is None
    assert parse_tls_sni(b"\x16\x03\x01\x00\x05\x01\x00") is None


def test_parse_http_host():
    req = b"GET / HTTP/1.1\r\nHost: Reddit.com:80\r\nUser-Agent: x\r\n\r\n"
    assert parse_http_host(req) == "reddit.com"
    assert parse_http_host(b"GET / HTTP/1.1\r\n\r\n") is None
    assert parse_http_host(b"\x16\x03\x01") is None


def _monitor(blocked):
    seen = []
    event = threading.Event()

    def on_visit(domain):
        seen.append(domain)
        event.set()

    mon = VisitMonitor([(0, "http"), (0, "tls")],
                       is_blocked=lambda h: h.replace("www.", "") if h.replace("www.", "") in blocked else None,
                       on_visit=on_visit, hosts=["127.0.0.1"])
    mon.start()
    ports = {kind: port for _, port, kind in mon.bound}
    return mon, ports, seen, event


def test_http_visit_gets_block_page_and_alert():
    mon, ports, seen, event = _monitor({"reddit.com"})
    try:
        with socket.create_connection(("127.0.0.1", ports["http"]), timeout=3) as s:
            s.sendall(b"GET / HTTP/1.1\r\nHost: www.reddit.com\r\n\r\n")
            reply = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                reply += chunk
        assert event.wait(3)
        assert seen == ["reddit.com"]
        assert reply.startswith(b"HTTP/1.1 403")
        assert b"reddit.com is on your block list" in reply
    finally:
        mon.stop()


def test_https_visit_is_detected_via_sni():
    mon, ports, seen, event = _monitor({"facebook.com"})
    try:
        with socket.create_connection(("127.0.0.1", ports["tls"]), timeout=3) as s:
            s.sendall(client_hello("facebook.com"))
            try:
                s.recv(10)  # server closes the connection
            except ConnectionResetError:  # Windows reports the close as a reset
                pass
        assert event.wait(3)
        assert seen == ["facebook.com"]
    finally:
        mon.stop()


def test_unblocked_host_does_not_alert():
    mon, ports, seen, event = _monitor({"facebook.com"})
    try:
        with socket.create_connection(("127.0.0.1", ports["http"]), timeout=3) as s:
            s.sendall(b"GET / HTTP/1.1\r\nHost: example.com\r\n\r\n")
            s.recv(4096)
        assert not event.wait(0.3)
        assert seen == []
    finally:
        mon.stop()
