"""Detect attempts to open a blocked site.

Blocked domains point to 127.0.0.1 / ::1, so the browser connects to this
machine. A small listener on the loopback interface reads just enough of
each connection to learn which site was requested:

* plain HTTP: the ``Host`` header (we answer with a short "blocked" page);
* HTTPS: the SNI server name in the TLS ClientHello. No certificate is
  presented - the connection is closed, so the browser shows its own
  connection error, but the app still knows which site was attempted.

Listening on ports 80/443 needs admin rights, which the app already has
when it can edit the hosts file. Demo mode uses high ports instead.
"""

from __future__ import annotations

import socket
import struct
import threading
from typing import Callable, Iterable, List, Optional, Tuple

BLOCK_PAGE = (
    "<!doctype html><html><head><meta charset='utf-8'><title>Blocked</title>"
    "<style>body{font-family:system-ui,sans-serif;background:#f4f5f7;color:#222;"
    "display:flex;height:100vh;margin:0;align-items:center;justify-content:center}"
    "div{background:#fff;padding:2rem 3rem;border-radius:12px;"
    "box-shadow:0 2px 12px rgba(0,0,0,.08);text-align:center}</style></head>"
    "<body><div><h1>&#128683; Site blocked</h1><p>{host} is on your block list."
    "</p><p>Open Website Blocker to change this.</p></div></body></html>"
)


def parse_http_host(data: bytes) -> Optional[str]:
    try:
        head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
    except Exception:
        return None
    lines = head.split("\r\n")
    if not lines or " " not in lines[0]:
        return None
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name.strip().lower() == "host":
            host = value.strip().lower()
            if host.startswith("["):  # IPv6 literal
                return None
            return host.split(":", 1)[0] or None
    return None


def parse_tls_sni(data: bytes) -> Optional[str]:
    """Extract the server_name from a TLS ClientHello, or None."""
    try:
        if len(data) < 5 or data[0] != 0x16:  # handshake record
            return None
        record_len = struct.unpack(">H", data[3:5])[0]
        body = data[5:5 + record_len]
        if not body or body[0] != 0x01:  # ClientHello
            return None
        pos = 4 + 2 + 32  # handshake header, client version, random
        session_len = body[pos]
        pos += 1 + session_len
        cipher_len = struct.unpack(">H", body[pos:pos + 2])[0]
        pos += 2 + cipher_len
        comp_len = body[pos]
        pos += 1 + comp_len
        ext_total = struct.unpack(">H", body[pos:pos + 2])[0]
        pos += 2
        end = min(len(body), pos + ext_total)
        while pos + 4 <= end:
            ext_type, ext_len = struct.unpack(">HH", body[pos:pos + 4])
            pos += 4
            if ext_type == 0x0000:  # server_name
                ext = body[pos:pos + ext_len]
                list_pos = 2
                while list_pos + 3 <= len(ext):
                    name_type = ext[list_pos]
                    name_len = struct.unpack(">H", ext[list_pos + 1:list_pos + 3])[0]
                    name = ext[list_pos + 3:list_pos + 3 + name_len]
                    if name_type == 0:
                        return name.decode("ascii").lower()
                    list_pos += 3 + name_len
                return None
            pos += ext_len
    except (IndexError, struct.error, UnicodeDecodeError):
        return None
    return None


class VisitMonitor:
    """Loopback listener that reports which blocked host was requested.

    ``is_blocked(host) -> Optional[str]`` maps a requested host to the
    block-list domain (or None); ``on_visit(domain)`` is called from a
    background thread when a blocked site is attempted.
    """

    def __init__(self, ports: Iterable[Tuple[int, str]],
                 is_blocked: Callable[[str], Optional[str]],
                 on_visit: Callable[[str], None],
                 hosts: Iterable[str] = ("127.0.0.1", "::1")):
        self.ports = list(ports)  # [(port, "http"|"tls")]
        self.is_blocked = is_blocked
        self.on_visit = on_visit
        self.bind_hosts = list(hosts)
        self._sockets: List[socket.socket] = []
        self._stop = threading.Event()
        self.bound: List[Tuple[str, int, str]] = []
        self.errors: List[str] = []

    def start(self) -> None:
        for port, kind in self.ports:
            for host in self.bind_hosts:
                family = socket.AF_INET6 if ":" in host else socket.AF_INET
                try:
                    sock = socket.socket(family, socket.SOCK_STREAM)
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    if family == socket.AF_INET6:
                        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                    sock.bind((host, port))
                    sock.listen(32)
                    sock.settimeout(0.5)
                except OSError as exc:
                    self.errors.append(f"{host}:{port} - {exc.strerror or exc}")
                    continue
                actual_port = sock.getsockname()[1]
                self._sockets.append(sock)
                self.bound.append((host, actual_port, kind))
                threading.Thread(target=self._accept_loop, args=(sock, kind),
                                 daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        for sock in self._sockets:
            try:
                sock.close()
            except OSError:
                pass
        self._sockets.clear()

    def _accept_loop(self, sock: socket.socket, kind: str) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn, kind), daemon=True).start()

    def _handle(self, conn: socket.socket, kind: str) -> None:
        with conn:
            conn.settimeout(2.0)
            try:
                data = conn.recv(4096)
            except OSError:
                return
            host = parse_tls_sni(data) if kind == "tls" else parse_http_host(data)
            domain = self.is_blocked(host) if host else None
            if domain:
                self.on_visit(domain)
            if kind == "http":
                shown = domain or host or "This site"
                html = BLOCK_PAGE.replace("{host}", _html_escape(shown))
                body = html.encode("utf-8")
                status = "403 Forbidden"
                response = (
                    f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + body
                try:
                    conn.sendall(response)
                except OSError:
                    pass


def _html_escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))
