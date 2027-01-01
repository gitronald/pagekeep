"""The network layer: the address guard, and the standard-library transport."""

import functools
import ipaddress
import socket
import ssl
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from http.client import (
    HTTPConnection,
    HTTPMessage,
    HTTPResponse,
    HTTPSConnection,
    IncompleteRead,
)
from http.cookiejar import CookieJar
from typing import IO, Any, cast
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import (
    HTTPCookieProcessor,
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


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 address stands for, when it stands for one."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def address_allowed(address: str) -> bool:
    """True for a globally routable address; false for private, loopback, and so on.

    Multicast addresses are refused. An IPv6 address that stands for an IPv4
    one (IPv4-mapped, 6to4, or the NAT64 prefix `64:ff9b::/96`) is judged by
    that IPv4 address.
    """
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        inner = _embedded_ipv4(ip)
        if inner is not None:
            ip = inner
    return ip.is_global and not ip.is_multicast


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
    be global. A URL that carries a user name or a password is refused, so a
    credential never reaches a resolver, a log, or an error message. A host
    that does not resolve raises OSError, not `Refused`, and a URL that cannot
    be parsed raises ValueError.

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
    if parts.username is not None or parts.password is not None:
        raise Refused("a URL with a user name or password is not fetched")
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
    """Runs the guard on every hop, records it, and stops at `limit` hops.

    `hops` must start empty: its length is the count of redirects followed.
    """

    def __init__(
        self, guard: Callable[[str], None], hops: list[str], limit: int
    ) -> None:
        super().__init__()
        # The standard library's own count stays out of the way of `limit`.
        setattr(self, "max_redirections", limit + 1)  # a ClassVar in the stubs
        self._guard = guard
        self._hops = hops
        self._limit = limit

    def redirect_request(  # pyrefly: ignore[missing-override-decorator]
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        if len(self._hops) >= self._limit:
            # Not followed: the redirect itself is the answer.
            raise HTTPError(req.full_url, code, "too many redirects", headers, fp)
        self._guard(newurl)
        following = super().redirect_request(req, fp, code, msg, headers, newurl)
        if following is not None:
            self._hops.append(newurl)
            # The standard library reads a redirect's whole body before it
            # follows. Closing the response first leaves it nothing to read,
            # so a redirect cannot get past the byte cap.
            fp.close()
        return following


class _CheckedHTTPConnection(HTTPConnection):
    """Connects to an address the guard has just passed."""

    def connect(self) -> None:  # pyrefly: ignore[missing-override-decorator]
        self.sock = connect_checked(self.host, self.port, self.timeout)


@functools.cache
def _default_tls() -> ssl.SSLContext:
    """One context for the process: the trust store is loaded once."""
    return ssl.create_default_context()


class _CheckedHTTPSConnection(HTTPSConnection):
    """The same, with the certificate still checked against the host name."""

    def __init__(self, host: str, **kwargs: Any) -> None:
        self._tls = _default_tls()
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


_KEPT = (
    "!#$%&'()*+,/:;=?@[]~"  # reserved characters, and `%` so nothing is quoted twice
)


def _ascii_url(url: str) -> str:
    """`url` with the characters a request line cannot carry percent-encoded.

    Only the path and the query are touched, and the fragment is dropped,
    since it is never sent.
    """
    parts = urlsplit(url)
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            quote(parts.path, safe=_KEPT),
            quote(parts.query, safe=_KEPT),
            "",
        )
    )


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
    address checked as it connects. At most `max_redirects` redirects are
    followed; the next one is returned as the answer, and `redirects` lists
    only the ones followed. `redirects` must be empty on entry. An HTTP error
    status is returned like any response, not raised.

    A cookie that a redirect sets is sent on the hops after it, as a browser
    would, and is forgotten when the call ends: no cookie is carried from one
    call to the next.
    """
    opener = build_opener(
        ProxyHandler({}),
        HTTPCookieProcessor(CookieJar()),
        _CheckedHTTPHandler(),
        _CheckedHTTPSHandler(context=_default_tls()),
        _GuardedRedirects(guard, redirects, max_redirects),
    )
    try:
        return cast(
            HTTPResponse,
            opener.open(Request(_ascii_url(url), headers=headers), timeout=timeout),
        )
    except HTTPError as error:
        return error


def status_of(response: HTTPResponse | HTTPError) -> int:
    """The status code of either kind of answer `open_url` returns."""
    return response.code if isinstance(response, HTTPError) else response.status


def decode_body(raw: bytes, encoding: str | None, cap: int) -> tuple[bytes, bool]:
    """Undo gzip or deflate, stopping at `cap` bytes of output.

    Returns the bytes and whether they are short of the whole body: the
    output was cut at `cap`, or the compressed stream ended before its end
    marker. Every member of a gzip stream is decoded. An encoding that is not
    gzip, deflate, or identity raises ValueError, and a corrupt stream raises
    `zlib.error`.
    """
    name = (encoding or "").strip().lower()
    if name in ("", "identity") or not raw:
        return raw[:cap], len(raw) > cap
    if name in ("gzip", "x-gzip"):
        wbits = 31
    elif name == "deflate":
        wbits = 15
        try:
            zlib.decompressobj(wbits).decompress(raw, 1)
        except zlib.error:
            wbits = -15  # a raw stream, with no zlib header
    else:
        raise ValueError(f"unsupported content encoding {name!r}")
    out = bytearray()
    data = raw
    while True:
        decoder = zlib.decompressobj(wbits)
        out += decoder.decompress(data, cap + 1 - len(out))
        if len(out) > cap:
            return bytes(out[:cap]), True
        if not decoder.eof:
            return bytes(out), True  # the stream stops before its end marker
        data = decoder.unused_data
        if not data or wbits != 31:
            return bytes(out), False


def urllib_transport(request: TransportRequest) -> TransportResponse:
    """The default transport: `urllib`, with the redirect guard and the byte caps.

    A 2xx body that ends before its declared Content-Length raises
    `IncompleteRead`, and one that cannot be decoded raises (`zlib.error`
    for a corrupt stream, ValueError for an unknown encoding). On any other
    status the body is handed back as received, so the status is not lost,
    and a short one is flagged `truncated`.
    """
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
        status = status_of(response)
        headers = {name.lower(): value for name, value in response.headers.items()}
        raw = response.read(cap + 1)
        raw_cut = len(raw) > cap
        declared = headers.get("content-length", "").strip()
        ended_early = not raw_cut and declared.isdigit() and len(raw) < int(declared)
        if ended_early and 200 <= status < 300:
            raise IncompleteRead(raw, int(declared) - len(raw))
        try:
            body, short = decode_body(raw[:cap], headers.get("content-encoding"), cap)
        except (zlib.error, ValueError):
            if 200 <= status < 300:
                raise
            body, short = raw[:cap], False
        return TransportResponse(
            status=status,
            headers=headers,
            body=body,
            truncated=raw_cut or short or ended_early,
            final_url=response.url or request.url,
        )
