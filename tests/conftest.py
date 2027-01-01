"""Shared fixtures: no test touches DNS or the network."""

import gzip
import ipaddress
import json
import threading
import zlib
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from pagekeep import clear_robots_cache, transport

PUBLIC_ADDRESS = "93.184.216.34"


def _fake_resolve(host: str, port: int) -> list[str]:
    if host == "localhost" or host.endswith(".localhost"):
        return ["127.0.0.1"]
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return [PUBLIC_ADDRESS]
    return [host]


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Names resolve to a public address; IP literals resolve to themselves.

    `localhost` and names under it resolve to the loopback address, where the
    local test server listens.
    """
    monkeypatch.setattr(transport, "resolve_addresses", _fake_resolve)
    clear_robots_cache()
    yield
    clear_robots_cache()


@pytest.fixture
def allow_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    """For the local test server only: let every address through the guard."""
    monkeypatch.setattr(transport, "address_allowed", lambda address: True)


class _Handler(BaseHTTPRequestHandler):
    def log_message(  # pyrefly: ignore[missing-override-decorator]
        self, format: str, *args: object
    ) -> None:
        pass

    def _send(
        self, status: int, body: bytes = b"", headers: dict[str, str] | None = None
    ) -> None:
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        port = int(self.headers["Host"].rsplit(":", 1)[1])
        path = self.path
        if path == "/ok":
            self._send(200, b"hello", {"Content-Type": "text/plain"})
        elif path == "/ua":
            self._send(200, self.headers.get("User-Agent", "").encode())
        elif path == "/redir":
            self._send(302, headers={"Location": "/ok"})
        elif path == "/redir-away":
            self._send(302, headers={"Location": f"http://localhost:{port}/ok"})
        elif path == "/redir-ftp":
            self._send(302, headers={"Location": "ftp://example.org/file"})
        elif path == "/loop":
            self._send(302, headers={"Location": "/loop2"})
        elif path == "/loop2":
            self._send(302, headers={"Location": "/loop"})
        elif path == "/big":
            self._send(200, b"x" * 10_000)
        elif path == "/gzip":
            self._send(200, gzip.compress(b"y" * 500), {"Content-Encoding": "gzip"})
        elif path == "/deflate":
            self._send(200, zlib.compress(b"z" * 500), {"Content-Encoding": "deflate"})
        elif path == "/gzbomb":
            self._send(
                200,
                gzip.compress(b"\0" * 1_000_000),
                {"Content-Encoding": "gzip"},
            )
        elif path == "/missing":
            self._send(404, b"gone")
        elif path == "/chain1":
            self._send(302, headers={"Location": "/chain2"})
        elif path == "/chain2":
            self._send(302, headers={"Location": "/chain3"})
        elif path == "/chain3":
            self._send(302, headers={"Location": "/ok"})
        elif path == "/redir-private":
            self._send(302, headers={"Location": "http://10.0.0.5/admin"})
        elif path == "/redir-fat":
            self._send(302, b"x" * 100_000, {"Location": "/ok"})
        elif path == "/short":
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"%PDF-1.7 ")
        elif path == "/short-404":
            self.send_response(404)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"gone")
        elif path == "/brotli":
            self._send(200, b"not really", {"Content-Encoding": "br"})
        elif path == "/busy-mislabelled":
            self._send(503, b"busy", {"Content-Encoding": "gzip", "Retry-After": "7"})
        elif path == "/caf%C3%A9":
            self._send(200, b"coffee")
        elif path == "/sent":
            sent = {name.lower(): value for name, value in self.headers.items()}
            self._send(200, json.dumps(sent).encode())
        elif path == "/set-cookie":
            self._send(
                302, headers={"Location": "/sent", "Set-Cookie": "session=abc; Path=/"}
            )
        elif path == "/file.bin":
            self._send(200, b"pinned contents")
        else:
            self._send(500)


@pytest.fixture
def server() -> Iterator[str]:
    """A local HTTP server; yields its base URL."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
