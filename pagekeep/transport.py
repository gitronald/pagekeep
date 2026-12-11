"""The network layer: the address guard, and the standard-library transport."""

import ipaddress
import socket
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from http.client import HTTPMessage, HTTPResponse
from typing import IO, cast
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)


class Refused(Exception):
    """The address guard stopped a request before it was sent."""


def resolve_addresses(host: str, port: int) -> list[str]:
    """Every address `host` resolves to. Raises OSError when it does not resolve."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def address_allowed(address: str) -> bool:
    """True for a globally routable address; false for private, loopback, and so on."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


def check_url(url: str) -> None:
    """Raise `Refused` unless `url` is http or https, to a global address.

    Needs a host and a valid port, and every address the host resolves to must
    be global. A host that does not resolve raises OSError, not `Refused`.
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
    addresses = resolve_addresses(
        host, port or (443 if parts.scheme == "https" else 80)
    )
    if not addresses:
        raise Refused(f"{host} resolves to no address")
    for address in addresses:
        if not address_allowed(address):
            raise Refused(f"{host} resolves to a non-global address")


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

    An HTTP error status is returned like any response, not raised.
    """
    opener = build_opener(
        ProxyHandler({}), _GuardedRedirects(guard, redirects, max_redirects)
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
