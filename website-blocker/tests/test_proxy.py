import socket
import threading

from blocker.proxy import (
    FilterProxy,
    ProxyBackend,
    blocked_domain_for_host,
    build_pac_script,
    parse_connect_target,
    parse_http_proxy_target,
)


def test_blocked_domain_covers_www_and_subdomains():
    blocked = ["youtube.com", "news.google.com"]
    assert blocked_domain_for_host("youtube.com", blocked) == "youtube.com"
    assert blocked_domain_for_host("www.youtube.com", blocked) == "youtube.com"
    assert blocked_domain_for_host("m.youtube.com", blocked) == "youtube.com"
    assert blocked_domain_for_host("https://www.youtube.com/watch?v=1", blocked) == "youtube.com"
    assert blocked_domain_for_host("news.google.com", blocked) == "news.google.com"
    assert blocked_domain_for_host("google.com", blocked) is None
    assert blocked_domain_for_host("example.com", blocked) is None


def test_pac_sends_only_blocked_hosts_through_proxy():
    pac = build_pac_script(["facebook.com"], "127.0.0.1", 18765)
    assert "facebook.com" in pac
    assert "PROXY 127.0.0.1:18765" in pac
    assert "DIRECT" in pac


def test_parse_connect_and_http_targets():
    assert parse_connect_target("CONNECT www.reddit.com:443 HTTP/1.1") == ("www.reddit.com", 443)
    host, port, path = parse_http_proxy_target(
        "GET http://example.com/a?b=1 HTTP/1.1",
        "GET http://example.com/a?b=1 HTTP/1.1\r\nHost: example.com\r\n")
    assert (host, port, path) == ("example.com", 80, "/a?b=1")


def _proxy(blocked):
    seen = []
    event = threading.Event()

    def on_visit(domain):
        seen.append(domain)
        event.set()

    proxy = FilterProxy(is_blocked=lambda h: None, on_visit=on_visit)
    proxy.set_blocked(blocked)
    proxy.start()
    return proxy, seen, event


def _read_all(sock):
    chunks = []
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def test_proxy_serves_pac_and_blocks_http_and_connect():
    proxy, seen, event = _proxy(["reddit.com"])
    try:
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=3) as s:
            s.sendall(b"GET /proxy.pac HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            pac = _read_all(s)
        assert b"reddit.com" in pac
        assert b"PROXY 127.0.0.1:" in pac

        with socket.create_connection(("127.0.0.1", proxy.port), timeout=3) as s:
            s.sendall(b"GET http://www.reddit.com/ HTTP/1.1\r\nHost: www.reddit.com\r\n\r\n")
            reply = _read_all(s)
        assert event.wait(3)
        assert seen == ["reddit.com"]
        assert reply.startswith(b"HTTP/1.1 403")
        assert b"reddit.com is on your block list" in reply

        event.clear()
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=3) as s:
            s.sendall(b"CONNECT reddit.com:443 HTTP/1.1\r\nHost: reddit.com:443\r\n\r\n")
            reply = _read_all(s)
        assert event.wait(3)
        assert seen[-1] == "reddit.com"
        assert reply.startswith(b"HTTP/1.1 403")
    finally:
        proxy.stop()


def test_proxy_forwards_unblocked_http():
    origin = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    origin.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    origin.bind(("127.0.0.1", 0))
    origin.listen(1)
    origin_port = origin.getsockname()[1]

    def serve():
        conn, _ = origin.accept()
        with conn:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                data += chunk
            body = b"hello-from-origin"
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Length: 17\r\nConnection: close\r\n\r\n" + body
            )

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    proxy, _, _ = _proxy(["blocked.test"])
    try:
        req = (f"GET http://127.0.0.1:{origin_port}/ HTTP/1.1\r\n"
               f"Host: 127.0.0.1:{origin_port}\r\n\r\n").encode("ascii")
        with socket.create_connection(("127.0.0.1", proxy.port), timeout=3) as s:
            s.sendall(req)
            reply = _read_all(s)
        assert reply.startswith(b"HTTP/1.1 200")
        assert b"hello-from-origin" in reply
    finally:
        proxy.stop()
        origin.close()
        thread.join(2)


def test_proxy_backend_apply_and_clear():
    proxy = FilterProxy(is_blocked=lambda h: None)
    backend = ProxyBackend(proxy)
    assert backend.apply(["b.com", "a.com"]) is True
    assert backend.blocked_domains() == ["a.com", "b.com"]
    assert backend.apply(["a.com", "b.com"]) is False
    assert backend.clear() is True
    assert backend.blocked_domains() == []
