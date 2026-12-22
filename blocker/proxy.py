"""Local filter proxy used to block sites without admin rights.

The app starts an HTTP proxy on 127.0.0.1 and points the OS auto-proxy
(PAC) URL at it. Only blocked hosts are sent through the proxy; every
other site stays DIRECT. That way a crash cannot take the whole internet
down, and editing ``/etc/hosts`` (which needs a password) is unnecessary.
"""

from __future__ import annotations

import select
import socket
import threading
from typing import Callable, Iterable, List, Optional, Set
from urllib.parse import urlparse

from .config import InvalidDomainError, normalize_domain
from .visit_monitor import BLOCK_PAGE

BUFFER = 65536
HEADER_LIMIT = 65536


def blocked_domain_for_host(host: str, blocked: Iterable[str]) -> Optional[str]:
    """Return the block-list domain that covers ``host``, or None.

    ``youtube.com`` covers ``youtube.com``, ``www.youtube.com`` and
    ``m.youtube.com``. A more specific entry such as ``news.google.com``
    does not block ``google.com``.
    """
    raw = (host or "").strip().lower().rstrip(".")
    if not raw:
        return None
    try:
        normalised = normalize_domain(raw)
    except InvalidDomainError:
        normalised = raw[4:] if raw.startswith("www.") else raw
    candidates = []
    for domain in blocked:
        if (normalised == domain or normalised.endswith("." + domain)
                or raw == domain or raw.endswith("." + domain)):
            candidates.append(domain)
    if not candidates:
        return None
    return max(candidates, key=len)


def build_pac_script(domains: Iterable[str], proxy_host: str, proxy_port: int) -> str:
    """PAC file that sends only blocked hosts through the local proxy."""
    unique = sorted(set(domains))
    listed = ", ".join(f'"{d}"' for d in unique)
    return (
        "function FindProxyForURL(url, host) {\n"
        "  host = (host || '').toLowerCase();\n"
        f"  var blocked = [{listed}];\n"
        "  for (var i = 0; i < blocked.length; i++) {\n"
        "    var d = blocked[i];\n"
        "    if (host === d || host === 'www.' + d || dnsDomainIs(host, '.' + d))\n"
        f"      return 'PROXY {proxy_host}:{proxy_port}';\n"
        "  }\n"
        "  return 'DIRECT';\n"
        "}\n"
    )


def _html_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))


def block_page_response(host: str) -> bytes:
    html = BLOCK_PAGE.replace("{host}", _html_escape(host or "This site"))
    body = html.encode("utf-8")
    return (
        "HTTP/1.1 403 Forbidden\r\n"
        "Content-Type: text/html; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii") + body


def parse_connect_target(request_line: str) -> Optional[tuple]:
    parts = request_line.split()
    if len(parts) < 2 or parts[0].upper() != "CONNECT":
        return None
    target = parts[1]
    if target.startswith("["):
        end = target.find("]")
        if end == -1:
            return None
        host = target[1:end]
        port = 443
        if end + 1 < len(target) and target[end + 1] == ":":
            try:
                port = int(target[end + 2:])
            except ValueError:
                return None
        return host.lower(), port
    host, _, port_s = target.rpartition(":")
    if not host:
        host, port_s = target, "443"
    try:
        port = int(port_s)
    except ValueError:
        return None
    return host.lower(), port


def parse_http_proxy_target(request_line: str, headers: str) -> Optional[tuple]:
    """Return (host, port, path) for a proxied HTTP request."""
    parts = request_line.split()
    if len(parts) < 2:
        return None
    target = parts[1]
    if target.startswith("http://") or target.startswith("https://"):
        parsed = urlparse(target)
        host = (parsed.hostname or "").lower()
        if not host:
            return None
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        return host, port, path
    host = None
    for line in headers.split("\r\n")[1:]:
        name, _, value = line.partition(":")
        if name.strip().lower() == "host":
            host = value.strip()
            break
    if not host:
        return None
    if host.startswith("["):
        return None
    hostname, _, port_s = host.partition(":")
    port = int(port_s) if port_s.isdigit() else 80
    path = target if target.startswith("/") else "/"
    return hostname.lower(), port, path


class FilterProxy:
    """Loopback HTTP proxy that blocks listed domains and serves the PAC file."""

    def __init__(self, is_blocked: Callable[[str], Optional[str]],
                 on_visit: Optional[Callable[[str], None]] = None,
                 host: str = "127.0.0.1", port: int = 0):
        self.is_blocked = is_blocked
        self.on_visit = on_visit
        self.host = host
        self.requested_port = port
        self.port = port
        self._blocked: Set[str] = set()
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self.pac_version = 0

    def set_blocked(self, domains: Iterable[str]) -> None:
        with self._lock:
            self._blocked = set(domains)
            self.pac_version += 1

    def blocked_domains(self) -> List[str]:
        with self._lock:
            return sorted(self._blocked)

    def match(self, host: str) -> Optional[str]:
        with self._lock:
            blocked = set(self._blocked)
        found = blocked_domain_for_host(host, blocked)
        if found:
            return found
        return self.is_blocked(host) if host else None

    def pac_url(self) -> str:
        return f"http://{self.host}:{self.port}/proxy.pac?v={self.pac_version}"

    def pac_script(self) -> str:
        return build_pac_script(self.blocked_domains(), self.host, self.port)

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.host, self.requested_port))
        sock.listen(64)
        sock.settimeout(0.5)
        self._sock = sock
        self.port = sock.getsockname()[1]
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def _accept_loop(self) -> None:
        while not self._stop.is_set() and self._sock is not None:
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(10.0)
            try:
                header_bytes, rest = _read_headers(conn)
            except OSError:
                return
            if not header_bytes:
                return
            try:
                header_text = header_bytes.decode("latin-1")
            except UnicodeDecodeError:
                return
            request_line = header_text.split("\r\n", 1)[0]
            parts = request_line.split()
            if len(parts) < 2:
                return
            method, target = parts[0].upper(), parts[1]
            path = target.split("?", 1)[0]
            if method == "GET" and path == "/proxy.pac":
                self._serve_pac(conn)
                return
            if method == "CONNECT":
                self._handle_connect(conn, request_line)
                return
            self._handle_http(conn, request_line, header_text, rest)

    def _serve_pac(self, conn: socket.socket) -> None:
        body = self.pac_script().encode("utf-8")
        response = (
            "HTTP/1.1 200 OK\r\n"
            "Content-Type: application/x-ns-proxy-autoconfig\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store, no-cache, must-revalidate\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + body
        try:
            conn.sendall(response)
        except OSError:
            pass

    def _handle_connect(self, conn: socket.socket, request_line: str) -> None:
        parsed = parse_connect_target(request_line)
        if parsed is None:
            _send_error(conn, 400, "Bad CONNECT")
            return
        host, port = parsed
        domain = self.match(host)
        if domain:
            self._notify(domain)
            try:
                conn.sendall(block_page_response(domain))
            except OSError:
                pass
            return
        self._tunnel_to(conn, host, port, preface=b"HTTP/1.1 200 Connection Established\r\n\r\n")

    def _handle_http(self, conn: socket.socket, request_line: str,
                     header_text: str, rest: bytes) -> None:
        parsed = parse_http_proxy_target(request_line, header_text)
        if parsed is None:
            _send_error(conn, 400, "Bad request")
            return
        host, port, path = parsed
        domain = self.match(host)
        if domain:
            self._notify(domain)
            try:
                conn.sendall(block_page_response(domain))
            except OSError:
                pass
            return
        parts = request_line.split()
        version = parts[2] if len(parts) > 2 else "HTTP/1.1"
        new_line = f"{parts[0]} {path} {version}"
        headers = header_text.split("\r\n")
        rebuilt = [new_line]
        for line in headers[1:]:
            name = line.partition(":")[0].strip().lower()
            if name in ("proxy-connection", "connection"):
                continue
            rebuilt.append(line)
        rebuilt.append("Connection: close")
        payload = ("\r\n".join(rebuilt) + "\r\n\r\n").encode("latin-1") + rest
        self._tunnel_to(conn, host, port, preface=None, first_payload=payload)

    def _notify(self, domain: str) -> None:
        if self.on_visit is not None:
            try:
                self.on_visit(domain)
            except Exception:
                pass

    def _tunnel_to(self, client: socket.socket, host: str, port: int,
                   preface: Optional[bytes], first_payload: bytes = b"") -> None:
        try:
            upstream = socket.create_connection((host, port), timeout=10)
        except OSError:
            _send_error(client, 502, "Bad gateway")
            return
        try:
            if preface:
                client.sendall(preface)
            if first_payload:
                upstream.sendall(first_payload)
            _tunnel(client, upstream)
        except OSError:
            pass
        finally:
            try:
                upstream.close()
            except OSError:
                pass


class ProxyBackend:
    """Controller backend that blocks through the local proxy, not the hosts file."""

    def __init__(self, proxy: FilterProxy, on_change: Optional[Callable[[], None]] = None):
        from pathlib import Path
        self.proxy = proxy
        self.on_change = on_change
        self.path = Path("system-proxy")

    def can_write(self) -> bool:
        return True

    def blocked_domains(self) -> List[str]:
        return self.proxy.blocked_domains()

    def apply(self, domains: Iterable[str]) -> bool:
        wanted = sorted(set(domains))
        if wanted == self.proxy.blocked_domains():
            return False
        self.proxy.set_blocked(wanted)
        if self.on_change is not None:
            self.on_change()
        return True

    def clear(self) -> bool:
        return self.apply([])


def _read_headers(conn: socket.socket) -> tuple:
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(BUFFER)
        if not chunk:
            return b"", b""
        data += chunk
        if len(data) > HEADER_LIMIT:
            raise OSError("headers too large")
    header, _, rest = data.partition(b"\r\n\r\n")
    return header, rest


def _send_error(conn: socket.socket, status: int, message: str) -> None:
    body = message.encode("ascii")
    try:
        conn.sendall(
            f"HTTP/1.1 {status} {message}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n".encode("ascii") + body
        )
    except OSError:
        pass


def _tunnel(a: socket.socket, b: socket.socket) -> None:
    sockets = [a, b]
    a.settimeout(None)
    b.settimeout(None)
    while True:
        readable, _, exceptional = select.select(sockets, [], sockets, 60)
        if exceptional or not readable:
            return
        for sock in readable:
            other = b if sock is a else a
            try:
                data = sock.recv(BUFFER)
            except OSError:
                return
            if not data:
                return
            try:
                other.sendall(data)
            except OSError:
                return
