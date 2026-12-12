"""Tests for pagekeep.transport, against the local server."""

import gzip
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


def test_resolve_addresses_reads_an_ip_literal() -> None:
    assert transport.resolve_addresses("127.0.0.1", 80) == ["127.0.0.1"]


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


def test_redirect_to_a_private_address_is_refused(server: str) -> None:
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
