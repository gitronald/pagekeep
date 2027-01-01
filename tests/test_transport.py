"""Tests for pagekeep.transport, against the local server."""

import gzip
import socket
import ssl
import zlib

import pytest

from pagekeep import transport
from pagekeep.transport import (
    Refused,
    TransportRequest,
    address_allowed,
    check_url,
    decode_body,
    urllib_transport,
)


def request(url: str, **kwargs: object) -> TransportRequest:
    fields: dict[str, object] = {
        "headers": {"User-Agent": "mytool/1.0"},
        "timeout": 5.0,
        "max_bytes": 1000,
        "max_redirects": 10,
    }
    fields.update(kwargs)
    return TransportRequest(url=url, **fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.1.2.3", "192.168.0.1", "169.254.169.254", "::1", "fd00::1"]
    + ["::ffff:10.0.0.1", "0.0.0.0", "fe80::1%eth0"],
)
def test_non_global_addresses_are_not_allowed(address: str) -> None:
    assert not address_allowed(address)


def test_global_address_is_allowed() -> None:
    assert address_allowed("93.184.216.34")


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.org/file",
        "file:///etc/passwd",
        "http:///nohost",
        "http://example.org:99999/",
        "http://example.org:0/",
        "http://127.0.0.1/",
        "http://[::1]:8080/",
        "http://10.0.0.5/admin",
    ],
)
def test_check_url_refuses(url: str) -> None:
    with pytest.raises(Refused):
        check_url(url)


def test_check_url_refuses_when_any_address_is_private(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        transport, "resolve_addresses", lambda host, port: ["93.184.216.34", "10.0.0.1"]
    )
    with pytest.raises(Refused):
        check_url("http://example.org/")


def test_check_url_refuses_no_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport, "resolve_addresses", lambda host, port: [])
    with pytest.raises(Refused):
        check_url("http://example.org/")


def test_check_url_passes_a_public_host() -> None:
    check_url("https://example.org/path?q=1")


def test_check_url_lets_a_resolution_error_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(host: str, port: int) -> list[str]:
        raise OSError("no such host")

    monkeypatch.setattr(transport, "resolve_addresses", boom)
    with pytest.raises(OSError):
        check_url("http://example.org/")


def test_decode_plain_and_cap() -> None:
    assert decode_body(b"abc", None, 10) == (b"abc", False)
    assert decode_body(b"abcdef", "identity", 3) == (b"abc", True)


def test_decode_gzip_and_deflate() -> None:
    assert decode_body(gzip.compress(b"hi"), "gzip", 100) == (b"hi", False)
    assert decode_body(zlib.compress(b"hi"), "deflate", 100) == (b"hi", False)
    raw = zlib.compressobj(wbits=-15)
    packed = raw.compress(b"hi") + raw.flush()
    assert decode_body(packed, "deflate", 100) == (b"hi", False)


def test_decode_caps_output() -> None:
    assert decode_body(gzip.compress(b"a" * 5000), "gzip", 100) == (b"a" * 100, True)
    assert decode_body(zlib.compress(b"a" * 5000), "deflate", 100) == (
        b"a" * 100,
        True,
    )


def test_decode_cut_gzip_stream_gives_what_it_can() -> None:
    packed = gzip.compress(b"a" * 5000)
    body, _ = decode_body(packed[:-8], "gzip", 100000)
    assert body == b"a" * 5000


def test_transport_reads_a_response(allow_loopback: None, server: str) -> None:
    response = urllib_transport(request(f"{server}/ok"))
    assert response.status == 200
    assert response.body == b"hello"
    assert response.headers["content-type"] == "text/plain"
    assert not response.truncated
    assert response.final_url == f"{server}/ok"


def test_transport_sends_the_user_agent(allow_loopback: None, server: str) -> None:
    assert urllib_transport(request(f"{server}/ua")).body == b"mytool/1.0"


def test_transport_returns_error_statuses(allow_loopback: None, server: str) -> None:
    response = urllib_transport(request(f"{server}/missing"))
    assert (response.status, response.body) == (404, b"gone")


def test_transport_follows_redirects_and_records_hops(
    allow_loopback: None, server: str
) -> None:
    req = request(f"{server}/redir")
    response = urllib_transport(req)
    assert response.final_url == f"{server}/ok"
    assert req.redirects == [f"{server}/ok"]


def test_transport_caps_the_raw_read(allow_loopback: None, server: str) -> None:
    response = urllib_transport(request(f"{server}/big"))
    assert len(response.body) == 1000
    assert response.truncated


def test_transport_decodes_gzip_and_deflate(allow_loopback: None, server: str) -> None:
    assert urllib_transport(request(f"{server}/gzip")).body == b"y" * 500
    assert urllib_transport(request(f"{server}/deflate")).body == b"z" * 500


def test_transport_caps_decoded_output(allow_loopback: None, server: str) -> None:
    response = urllib_transport(request(f"{server}/gzbomb", max_bytes=2000))
    assert len(response.body) <= 2000
    assert response.truncated


def test_redirect_to_another_scheme_is_refused(server: str) -> None:
    # No allow_loopback: the first hop is loopback too, so use an allowing guard
    # for the first URL only, and the real check for the hop.
    def guard(url: str) -> None:
        if url.endswith("/redir-ftp"):
            return
        check_url(url)

    req = request(f"{server}/redir-ftp", guard=guard)
    with pytest.raises(Refused):
        urllib_transport(req)
    assert req.redirects == []


def test_redirect_loop_ends_as_an_error_status(
    allow_loopback: None, server: str
) -> None:
    response = urllib_transport(request(f"{server}/loop", max_redirects=3))
    assert response.status == 302


# The connection is bound to the address the guard checked.


def test_resolve_addresses_keeps_the_resolvers_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def infos(host: str, port: int, **kwargs: object) -> list[tuple[object, ...]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
            for address in ["93.184.216.34", "1.1.1.1", "93.184.216.34"]
        ]

    monkeypatch.undo()  # the real resolve_addresses, over a fake getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", infos)
    assert transport.resolve_addresses("example.org", 80) == [
        "93.184.216.34",
        "1.1.1.1",
    ]


def test_transport_connects_to_the_checked_address(
    allow_loopback: None, server: str
) -> None:
    # `pinned.localhost` is resolved by the fixture, to the loopback address.
    # The request arrives, so the socket went where the check said.
    port = server.rsplit(":", 1)[1]
    response = urllib_transport(request(f"http://pinned.localhost:{port}/ok"))
    assert response.body == b"hello"


def test_an_answer_that_changes_after_the_check_is_refused(
    monkeypatch: pytest.MonkeyPatch, server: str
) -> None:
    answers = iter([["93.184.216.34"], ["127.0.0.1"]])
    monkeypatch.setattr(
        transport, "resolve_addresses", lambda host, port: next(answers)
    )
    port = server.rsplit(":", 1)[1]
    url = f"http://rebind.example.org:{port}/ok"
    check_url(url)  # the early check sees the public address
    with pytest.raises(Refused):
        urllib_transport(request(url))  # the connection sees the loopback one


def test_connect_checked_tries_the_next_address(
    monkeypatch: pytest.MonkeyPatch, allow_loopback: None, server: str
) -> None:
    port = int(server.rsplit(":", 1)[1])
    monkeypatch.setattr(
        transport, "resolve_addresses", lambda host, port: ["127.0.0.2", "127.0.0.1"]
    )
    tried: list[str] = []
    real = socket.create_connection

    def connect(address: tuple[str, int], timeout: float | None) -> socket.socket:
        tried.append(address[0])
        if address[0] == "127.0.0.2":
            raise ConnectionRefusedError("nothing listens here")
        return real(address, timeout)

    monkeypatch.setattr(socket, "create_connection", connect)
    transport.connect_checked("example.org", port, 5.0).close()
    assert tried == ["127.0.0.2", "127.0.0.1"]


def test_connect_checked_raises_the_last_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def connect(address: tuple[str, int], timeout: float | None) -> socket.socket:
        raise ConnectionRefusedError(address[0])

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(
        transport, "resolve_addresses", lambda host, port: ["1.1.1.1", "8.8.8.8"]
    )
    with pytest.raises(ConnectionRefusedError, match=r"8\.8\.8\.8"):
        transport.connect_checked("example.org", 443, 5.0)


class _FakeTLS:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.names: list[str | None] = []

    def wrap_socket(
        self, sock: socket.socket, server_hostname: str | None = None
    ) -> socket.socket:
        self.names.append(server_hostname)
        if self.fail:
            raise ssl.SSLError("handshake failed")
        return sock


def test_https_checks_the_certificate_against_the_host_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ours, theirs = socket.socketpair()
    seen: list[tuple[str, int]] = []

    def connect(host: str, port: int, timeout: float | None) -> socket.socket:
        seen.append((host, port))
        return ours

    monkeypatch.setattr(transport, "connect_checked", connect)
    connection = transport._CheckedHTTPSConnection("example.org", timeout=5.0)
    tls = _FakeTLS()
    connection._tls = tls  # type: ignore[assignment]
    connection.connect()
    assert seen == [("example.org", 443)]
    assert tls.names == ["example.org"]
    assert connection.sock is ours
    connection.close()
    theirs.close()


def test_https_closes_the_socket_when_the_handshake_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ours, theirs = socket.socketpair()
    monkeypatch.setattr(transport, "connect_checked", lambda host, port, timeout: ours)
    connection = transport._CheckedHTTPSConnection("example.org", timeout=5.0)
    connection._tls = _FakeTLS(fail=True)  # type: ignore[assignment]
    with pytest.raises(ssl.SSLError):
        connection.connect()
    assert ours.fileno() == -1
    theirs.close()


def test_https_requires_a_certificate_that_matches() -> None:
    connection = transport._CheckedHTTPSConnection("example.org", timeout=5.0)
    assert connection._tls.check_hostname
    assert connection._tls.verify_mode == ssl.CERT_REQUIRED


# Findings from the review of the core.


@pytest.mark.parametrize(
    "address",
    ["224.0.0.1", "239.255.255.250", "ff02::1", "64:ff9b::a00:1", "2002:a00:1::1"]
    + ["64:ff9b::a9fe:a9fe"],
)
def test_multicast_and_wrapped_private_addresses_are_not_allowed(address: str) -> None:
    assert not address_allowed(address)


def test_a_wrapped_public_address_is_allowed() -> None:
    assert address_allowed("64:ff9b::5db8:d822")  # 93.184.216.34 behind NAT64


@pytest.mark.parametrize(
    "url",
    ["http://user:s3cret@example.org/", "https://user@example.org:8443/x"],
)
def test_check_url_refuses_credentials_without_repeating_them(url: str) -> None:
    with pytest.raises(Refused) as refusal:
        check_url(url)
    assert "s3cret" not in str(refusal.value)
    assert "user@" not in str(refusal.value)


def test_check_url_raises_value_error_for_a_url_that_does_not_parse() -> None:
    with pytest.raises(ValueError):
        check_url("http://[bad/x")


def test_the_real_resolve_addresses_reads_an_ip_literal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.undo()  # drop the fixture's fake: an IP literal needs no DNS
    assert transport.resolve_addresses("127.0.0.1", 80) == ["127.0.0.1"]


def test_decode_reads_every_gzip_member() -> None:
    packed = gzip.compress(b"first,") + gzip.compress(b"second")
    assert decode_body(packed, "gzip", 100) == (b"first,second", False)


def test_decode_flags_a_stream_that_stops_early() -> None:
    packed = gzip.compress(bytes(range(256)) * 50)
    body, short = decode_body(packed[:100], "gzip", 100_000)
    assert short
    assert len(body) < 12_800
    assert decode_body(zlib.compress(b"a" * 5000)[:20], "deflate", 100_000)[1]


def test_decode_refuses_an_encoding_it_cannot_undo() -> None:
    with pytest.raises(ValueError):
        decode_body(b"zzz", "br", 100)
    with pytest.raises(ValueError):
        decode_body(gzip.compress(b"a"), "gzip, gzip", 100)


def test_decode_raises_on_a_corrupt_stream() -> None:
    with pytest.raises(zlib.error):
        decode_body(b"this is not gzip", "gzip", 100)


def test_redirect_to_a_private_address_is_refused_before_any_request(
    allow_loopback: None, monkeypatch: pytest.MonkeyPatch, server: str
) -> None:
    # Loopback is let through for the local server; 10.0.0.5 is judged for real.
    monkeypatch.setattr(
        transport, "address_allowed", lambda address: address == "127.0.0.1"
    )
    req = request(f"{server}/redir-private")
    with pytest.raises(Refused):
        urllib_transport(req)
    assert req.redirects == []


@pytest.mark.parametrize(
    ("limit", "status", "hops", "final"),
    [
        (0, 302, [], "/chain1"),
        (1, 302, ["/chain2"], "/chain2"),
        (2, 302, ["/chain2", "/chain3"], "/chain3"),
        (3, 200, ["/chain2", "/chain3", "/ok"], "/ok"),
    ],
)
def test_max_redirects_is_the_number_followed(
    allow_loopback: None,
    server: str,
    limit: int,
    status: int,
    hops: list[str],
    final: str,
) -> None:
    req = request(f"{server}/chain1", max_redirects=limit)
    response = urllib_transport(req)
    assert response.status == status
    assert req.redirects == [server + hop for hop in hops]
    assert response.final_url == server + final


def test_a_redirect_body_is_not_read(
    allow_loopback: None, monkeypatch: pytest.MonkeyPatch, server: str
) -> None:
    read: list[int] = []
    real = transport.HTTPResponse.read

    def counting(self: transport.HTTPResponse, amt: int | None = None) -> bytes:
        data = real(self, amt)
        read.append(len(data))
        return data

    monkeypatch.setattr(transport.HTTPResponse, "read", counting)
    response = urllib_transport(request(f"{server}/redir-fat"))
    assert response.body == b"hello"
    assert sum(read) < 1000  # the 100,000 byte redirect body was left unread


def test_a_body_short_of_its_content_length_raises(
    allow_loopback: None, server: str
) -> None:
    with pytest.raises(transport.IncompleteRead):
        urllib_transport(request(f"{server}/short"))


def test_a_capped_read_is_not_mistaken_for_a_short_body(
    allow_loopback: None, server: str
) -> None:
    response = urllib_transport(request(f"{server}/big", max_bytes=10))
    assert (len(response.body), response.truncated) == (10, True)


def test_an_unknown_encoding_on_a_2xx_raises(allow_loopback: None, server: str) -> None:
    with pytest.raises(ValueError):
        urllib_transport(request(f"{server}/brotli"))


def test_an_error_status_survives_a_body_that_does_not_decode(
    allow_loopback: None, server: str
) -> None:
    response = urllib_transport(request(f"{server}/busy-mislabelled"))
    assert (response.status, response.body) == (503, b"busy")
    assert response.headers["retry-after"] == "7"


def test_a_path_outside_ascii_is_percent_encoded(
    allow_loopback: None, server: str
) -> None:
    assert urllib_transport(request(f"{server}/caf\u00e9")).body == b"coffee"
    assert urllib_transport(request(f"{server}/caf%C3%A9")).body == b"coffee"


def test_one_tls_context_is_shared() -> None:
    first = transport._CheckedHTTPSConnection("example.org", timeout=5.0)
    second = transport._CheckedHTTPSConnection("example.net", timeout=5.0)
    assert first._tls is second._tls


def test_an_empty_compressed_body_is_empty_not_cut() -> None:
    assert decode_body(b"", "gzip", 100) == (b"", False)
    assert decode_body(b"", "deflate", 100) == (b"", False)


def test_a_redirect_limit_above_the_standard_librarys_is_kept() -> None:
    handler = transport._GuardedRedirects(lambda url: None, [], 25)
    assert handler.max_redirections == 26


def test_check_url_is_public() -> None:
    import pagekeep

    assert pagekeep.check_url is transport.check_url
    with pytest.raises(transport.Refused):
        pagekeep.check_url("http://127.0.0.1/")
