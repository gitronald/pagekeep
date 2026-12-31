"""The network layer: the address guard, and the standard-library transport."""

import ipaddress
import socket
import ssl
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPMessage, HTTPResponse, HTTPSConnection
from typing import IO, Any, cast
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPHandler,
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)


class Refused(Exception):
    """The address guard stopped a request before it was sent."""


def resolve_addresses(host: str, port: int) -> list[str]:
    """Every address `host` resolves to, in the resolver's order.

    Raises OSError when it does not resolve.
    """
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def address_allowed(address: str) -> bool:
    """True for a globally routable address; false for private, loopback, and so on."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


def checked_addresses(host: str, port: int) -> list[str]:
    """The addresses `host` resolves to, once every one of them has passed.

    Raises `Refused` when there is none or when any is not global, and OSError
    when the host does not resolve.
    """
    addresses = resolve_addresses(host, port)
    if not addresses:
        raise Refused(f"{host} resolves to no address")
    for address in addresses:
        if not address_allowed(address):
            raise Refused(f"{host} resolves to a non-global address")
    return addresses


def connect_checked(host: str, port: int, timeout: float | None) -> socket.socket:
    """Open a connection to `host` at an address that has just passed the guard.

    The host is resolved once here, every address is checked, and the socket
    goes to one of those addresses, never to a second lookup of the name. So
    an answer that changes between the check and the connection cannot reach
    an address the guard would refuse.
    """
    last: OSError | None = None
    for address in checked_addresses(host, port):
        try:
            sock = socket.create_connection((address, port), timeout)
        except OSError as error:
            last = error
            continue
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return sock
    assert last is not None  # checked_addresses returned at least one address
    raise last


def check_url(url: str) -> None:
    """Raise `Refused` unless `url` is http or https, to a global address.

    Needs a host and a valid port, and every address the host resolves to must
    be global. A host that does not resolve raises OSError, not `Refused`.

    This is the early check, made before any request. The default transport
    checks again as it connects (`connect_checked`), and that check is the
    one the connection is bound to.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise Refused(f"scheme {parts.scheme!r} is not http or https")
    host = parts.hostname
    if not host:
        raise Refused("no host")
    try:
        port = parts.port
    except ValueError:
        raise Refused("invalid port") from None
    if port == 0:
        raise Refused("invalid port")
    checked_addresses(host, port or (443 if parts.scheme == "https" else 80))


@dataclass
class TransportRequest:
    """One request for a transport. `redirects` is filled in by the transport."""

    url: str
    headers: dict[str, str]
    timeout: float
    max_bytes: int
    max_redirects: int
    guard: Callable[[str], None] = check_url
    redirects: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class TransportResponse:
    """What a transport hands back: the final answer, with the body decoded.

    `headers` has lower-case names. `body` is at most `max_bytes` long, and
    `truncated` says it was cut.
    """

    status: int
    headers: dict[str, str]
    body: bytes
    truncated: bool
    final_url: str


Transport = Callable[[TransportRequest], TransportResponse]


class _GuardedRedirects(HTTPRedirectHandler):
    """Runs the guard on every hop and records it."""

    def __init__(
        self, guard: Callable[[str], None], hops: list[str], limit: int
    ) -> None:
        super().__init__()
        setattr(self, "max_redirections", limit)  # a ClassVar in the stubs
        self._guard = guard
        self._hops = hops

    def redirect_request(  # pyrefly: ignore[missing-override-decorator]
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        self._guard(newurl)
        self._hops.append(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _CheckedHTTPConnection(HTTPConnection):
    """Connects to an address the guard has just passed."""

    def connect(self) -> None:  # pyrefly: ignore[missing-override-decorator]
        self.sock = connect_checked(self.host, self.port, self.timeout)


class _CheckedHTTPSConnection(HTTPSConnection):
    """The same, with the certificate still checked against the host name."""

    def __init__(self, host: str, **kwargs: Any) -> None:
        self._tls = ssl.create_default_context()
        super().__init__(host, context=self._tls, **kwargs)

    def connect(self) -> None:  # pyrefly: ignore[missing-override-decorator]
        sock = connect_checked(self.host, self.port, self.timeout)
        try:
            self.sock = self._tls.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


class _CheckedHTTPHandler(HTTPHandler):
    def http_open(  # pyrefly: ignore[missing-override-decorator]
        self, req: Request
    ) -> HTTPResponse:
        return self.do_open(_CheckedHTTPConnection, req)


class _CheckedHTTPSHandler(HTTPSHandler):
    def https_open(  # pyrefly: ignore[missing-override-decorator]
        self, req: Request
    ) -> HTTPResponse:
        return self.do_open(_CheckedHTTPSConnection, req)


def open_url(
    url: str,
    *,
    headers: dict[str, str],
    timeout: float,
    max_redirects: int,
    guard: Callable[[str], None],
    redirects: list[str],
) -> HTTPResponse | HTTPError:
    """Open `url`, following redirects through the guard, never via a proxy.

    Every connection, for the first URL and for each redirect, goes to an
    address checked as it connects. An HTTP error status is returned like any
    response, not raised.
    """
    opener = build_opener(
        ProxyHandler({}),
        _CheckedHTTPHandler(),
        _CheckedHTTPSHandler(),
        _GuardedRedirects(guard, redirects, max_redirects),
    )
    try:
        return cast(
            HTTPResponse, opener.open(Request(url, headers=headers), timeout=timeout)
        )
    except HTTPError as error:
        return error


def decode_body(raw: bytes, encoding: str | None, cap: int) -> tuple[bytes, bool]:
    """Undo gzip or deflate, stopping at `cap` bytes of output.

    Returns the bytes and whether the output was cut. `raw` is the body as
    read, already limited to `cap` plus one byte by the caller.
    """
    name = (encoding or "").strip().lower()
    if name in ("gzip", "x-gzip"):
        decoder = zlib.decompressobj(31)
    elif name == "deflate":
        decoder = zlib.decompressobj(15)
        try:
            out = decoder.decompress(raw, cap + 1)
        except zlib.error:
            decoder = zlib.decompressobj(-15)
        else:
            return out[:cap], len(out) > cap
    else:
        return raw[:cap], len(raw) > cap
    out = decoder.decompress(raw, cap + 1)
    return out[:cap], len(out) > cap


def urllib_transport(request: TransportRequest) -> TransportResponse:
    """The default transport: `urllib`, with the redirect guard and the byte caps."""
    cap = request.max_bytes
    response = open_url(
        request.url,
        headers=request.headers,
        timeout=request.timeout,
        max_redirects=request.max_redirects,
        guard=request.guard,
        redirects=request.redirects,
    )
    with response:
        status = response.code if isinstance(response, HTTPError) else response.status
        headers = {name.lower(): value for name, value in response.headers.items()}
        raw = response.read(cap + 1)
        raw_cut = len(raw) > cap
        body, decoded_cut = decode_body(raw[:cap], headers.get("content-encoding"), cap)
        return TransportResponse(
            status=status,
            headers=headers,
            body=body,
            truncated=raw_cut or decoded_cut,
            final_url=response.url or request.url,
        )
