"""Tests for fetch: a fake transport, plus the local server."""

import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from pagekeep import Fetched, _jsonl, clear_robots_cache, fetch, same_host
from pagekeep.client import Client
from pagekeep.events import EventLog
from pagekeep.retry import NO_RETRY, RetryPolicy
from pagekeep.transport import Refused, TransportRequest, TransportResponse

CLIENT = Client(name="mytool", version="1.0", url="https://example.org/mytool")
URL = "https://example.org/paper.pdf"
FAST = RetryPolicy(backoff_base=0.0)


def reply(
    status: int = 200,
    body: bytes = b"%PDF-1.7 body",
    *,
    content_type: str | None = "application/pdf",
    final_url: str = URL,
    truncated: bool = False,
    **headers: str,
) -> TransportResponse:
    out = {name.replace("_", "-"): value for name, value in headers.items()}
    if content_type is not None:
        out["content-type"] = content_type
    return TransportResponse(status, out, body, truncated, final_url)


class Script:
    """A transport that plays back replies and exceptions in order."""

    def __init__(self, *steps: TransportResponse | Exception) -> None:
        self.steps = list(steps)
        self.requests: list[TransportRequest] = []

    def __call__(self, request: TransportRequest) -> TransportResponse:
        self.requests.append(request)
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, Exception):
            raise step
        return step


def run(
    *steps: TransportResponse | Exception, url: str = URL, **kwargs: object
) -> tuple[Fetched, Script, list[float]]:
    script = Script(*steps)
    slept: list[float] = []
    kwargs.setdefault("retry", FAST)
    result = fetch(
        url,
        client=CLIENT,
        transport=script,
        sleep=slept.append,
        **kwargs,  # type: ignore[arg-type]
    )
    return result, script, slept


def test_ok_record_has_every_field() -> None:
    result, script, _ = run(reply())
    assert result.outcome == "ok"
    assert result.status == 200
    assert result.requested_url == URL
    assert result.final_url == URL
    assert result.redirects == ()
    assert result.content_type == "application/pdf"
    assert result.attempts == 1
    assert result.bytes == len(b"%PDF-1.7 body")
    assert result.sha256 == hashlib.sha256(b"%PDF-1.7 body").hexdigest()
    assert not result.truncated
    assert result.error is None
    assert result.body == b"%PDF-1.7 body"
    assert "T" in result.fetched_at and result.fetched_at[-6] in "+-"
    assert result.elapsed_ms >= 0
    assert "body" not in repr(result)
    (request,) = script.requests
    assert request.headers["User-Agent"] == CLIENT.user_agent
    assert request.timeout == 20.0
    assert request.max_bytes == 5 * 2**20


def test_parameters_reach_the_transport() -> None:
    _, script, _ = run(reply(), timeout=3.0, max_bytes=99, max_redirects=2)
    request = script.requests[0]
    assert (request.timeout, request.max_bytes, request.max_redirects) == (3.0, 99, 2)


@pytest.mark.parametrize(
    ("status", "outcome"),
    [(404, "missing"), (410, "missing"), (401, "blocked"), (403, "blocked")]
    + [(500, "failed"), (418, "failed"), (302, "failed")],
)
def test_status_outcomes(status: int, outcome: str) -> None:
    result, _, slept = run(reply(status, b"nope"), retry=NO_RETRY)
    assert result.outcome == outcome
    assert result.status == status
    assert result.body == b"nope"
    assert slept == []


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.org/x",
        "http://127.0.0.1/x",
        "http://10.0.0.1/x",
        "http://example.org:99999/x",
        "file:///etc/passwd",
    ],
)
def test_refused_sends_no_request(url: str) -> None:
    result, script, _ = run(reply(), url=url)
    assert result.outcome == "refused"
    assert result.attempts == 0
    assert result.status is None
    assert result.final_url is None
    assert result.bytes is None
    assert result.sha256 is None
    assert result.error is not None and result.error.startswith("Refused:")
    assert script.requests == []


def test_refused_redirect_hop() -> None:
    result, script, _ = run(Refused("10.0.0.1 is not global"))
    assert result.outcome == "refused"
    assert result.attempts == 1
    assert len(script.requests) == 1


def test_redirects_are_recorded() -> None:
    def transport(request: TransportRequest) -> TransportResponse:
        request.redirects.extend(["https://example.org/a", "https://example.org/b"])
        return reply(final_url="https://example.org/b", content_type="text/plain")

    result = fetch(URL, client=CLIENT, transport=transport)
    assert result.redirects == ("https://example.org/a", "https://example.org/b")
    assert result.final_url == "https://example.org/b"
    assert result.outcome == "ok"


def test_final_url_on_another_host_is_moved() -> None:
    result, _, _ = run(reply(final_url="https://example.net/x.pdf"))
    assert result.outcome == "moved"
    assert result.body


@pytest.mark.parametrize(
    ("requested", "final"),
    [
        ("https://example.org/a.pdf", "https://www.example.org/a.pdf"),
        ("https://www.example.org/a.pdf", "https://example.org/a.pdf"),
        ("https://example.org/a.pdf", "https://EXAMPLE.org/b.pdf"),
        ("http://example.org/a.pdf", "https://example.org/a.pdf"),
    ],
)
def test_a_leading_www_is_the_same_site(requested: str, final: str) -> None:
    result, _, _ = run(reply(final_url=final), url=requested)
    assert result.outcome == "ok"


def test_another_subdomain_is_another_site() -> None:
    result, _, _ = run(reply(final_url="https://files.example.org/x.pdf"))
    assert result.outcome == "moved"


def test_same_site_is_the_callers_to_decide() -> None:
    seen: list[tuple[str, str]] = []

    def one_domain(requested_url: str, final_url: str) -> bool:
        seen.append((requested_url, final_url))
        return final_url.split("/")[2].endswith("example.org")

    final = "https://files.example.org/x.pdf"
    result, _, _ = run(reply(final_url=final), same_site=one_domain)
    assert result.outcome == "ok"
    assert seen == [(URL, final)]
    strict, _, _ = run(
        reply(final_url="https://www.example.org/x.pdf"),
        same_site=lambda requested_url, final_url: False,
    )
    assert strict.outcome == "moved"


def test_same_host() -> None:
    assert same_host("https://example.org/a", "https://www.example.org/b")
    assert not same_host("https://example.org/a", "https://example.net/a")
    assert not same_host("https://example.org/a", "not a url")


def test_truncated_body_is_kept_and_flagged() -> None:
    result, _, _ = run(reply(body=b"%PDF-1.7 ab", truncated=True))
    assert result.outcome == "ok"
    assert result.truncated
    assert result.body == b"%PDF-1.7 ab"


@pytest.mark.parametrize(
    ("url", "content_type", "body", "expect", "outcome"),
    [
        ("https://example.org/a", "text/html", b"<html>", "any", "ok"),
        ("https://example.org/a", "text/html; charset=utf-8", b"<", "html", "ok"),
        ("https://example.org/a", "application/pdf", b"%PDF", "html", "not-a-document"),
        ("https://example.org/a", "text/html", b"<html>", "document", "not-a-document"),
        (
            "https://example.org/a",
            "text/HTML;x=1",
            b"<html>",
            "document",
            "not-a-document",
        ),
        (
            "https://example.org/a",
            "application/xhtml+xml",
            b"<",
            "document",
            "not-a-document",
        ),
        ("https://example.org/a", "application/pdf", b"%PDF", "document", "ok"),
        ("https://example.org/a", None, b"data", "document", "ok"),
        ("https://example.org/a.PDF", "application/pdf", b"x", "document", "ok"),
        (
            "https://example.org/a.pdf",
            "application/octet-stream",
            b"%PDF-1",
            "document",
            "ok",
        ),
        (
            "https://example.org/a.pdf",
            "application/octet-stream",
            b"zip",
            "document",
            "not-a-document",
        ),
        ("https://example.org/a.pdf", None, b"login", "document", "not-a-document"),
    ],
)
def test_expect(
    url: str, content_type: str | None, body: bytes, expect: str, outcome: str
) -> None:
    result, _, _ = run(
        reply(body=body, content_type=content_type, final_url=url),
        url=url,
        expect=expect,
    )
    assert result.outcome == outcome
    assert result.body == body


def test_connection_error_retried_then_ok() -> None:
    result, script, slept = run(OSError("reset"), reply())
    assert result.outcome == "ok"
    assert result.attempts == 2
    assert len(script.requests) == 2
    assert slept == [0.0]


def test_connection_error_exhausted_is_failed() -> None:
    result, script, _ = run(
        TimeoutError("timed out"), retry=RetryPolicy(max_retries=2, backoff_base=0)
    )
    assert result.outcome == "failed"
    assert result.attempts == 3
    assert result.error == "TimeoutError: timed out"
    assert result.status is None
    assert result.body == b""


def test_connection_error_not_retried_when_off() -> None:
    result, script, _ = run(OSError("reset"), retry=NO_RETRY)
    assert result.attempts == 1 and result.outcome == "failed"


def test_bad_encoding_is_a_failure_not_a_crash() -> None:
    import zlib

    result, _, _ = run(zlib.error("bad data"), retry=NO_RETRY)
    assert result.outcome == "failed"
    assert result.error == "error: bad data"


def test_503_retried_then_ok() -> None:
    result, _, slept = run(reply(503, b""), reply())
    assert result.outcome == "ok"
    assert result.attempts == 2
    assert len(slept) == 1


def test_429_exhausted_is_blocked() -> None:
    result, script, slept = run(reply(429, b"slow"))
    assert result.outcome == "blocked"
    assert result.attempts == 4
    assert len(slept) == 3


def test_retry_after_sets_the_wait() -> None:
    result, _, slept = run(reply(429, b"", retry_after="7"), reply())
    assert result.outcome == "ok"
    assert slept == [7.0]


def test_retry_after_is_capped_at_max_wait() -> None:
    policy = RetryPolicy(max_wait=30.0, backoff_base=0.0)
    _, _, slept = run(reply(429, b"", retry_after="45"), reply(), retry=policy)
    assert slept == []  # 45 > 30: no sleeping at all
    _, _, slept = run(reply(429, b"", retry_after="30"), reply(), retry=policy)
    assert slept == [30.0]


def test_retry_after_above_max_wait_ends_at_once() -> None:
    result, script, slept = run(reply(503, b"", retry_after="86400"), reply())
    assert result.outcome == "blocked"
    assert result.attempts == 1
    assert slept == []
    assert len(script.requests) == 1


def test_401_and_403_are_never_retried() -> None:
    for status in (401, 403):
        result, script, _ = run(reply(status, b""))
        assert result.outcome == "blocked"
        assert len(script.requests) == 1


def test_custom_status_retried_and_exhausted_is_failed() -> None:
    policy = RetryPolicy(statuses=frozenset({500}), max_retries=1, backoff_base=0)
    result, _, _ = run(reply(500, b""), retry=policy)
    assert result.outcome == "failed"
    assert result.attempts == 2


class FakePacer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def wait(self, host: str) -> float:
        self.calls.append(("wait", host))
        return 0.0

    def note(self, host: str) -> None:
        self.calls.append(("note", host))


def test_pacer_waits_per_attempt_and_notes_redirect_hosts() -> None:
    pacer = FakePacer()

    def transport(request: TransportRequest) -> TransportResponse:
        request.redirects.extend(["https://example.org/a", "https://cdn.example.net/b"])
        return reply(final_url="https://cdn.example.net/b")

    result = fetch(URL, client=CLIENT, transport=transport, pacer=pacer)
    assert result.outcome == "moved"
    assert pacer.calls == [("wait", "example.org"), ("note", "cdn.example.net")]


def test_pacer_waits_before_each_retry() -> None:
    pacer = FakePacer()
    script = Script(reply(503, b""), reply())
    fetch(
        URL,
        client=CLIENT,
        transport=script,
        pacer=pacer,
        retry=FAST,
        sleep=lambda s: None,
    )
    assert pacer.calls == [("wait", "example.org")] * 2


def test_events_log_requests_retries_and_redact(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "e.jsonl", run_id="r1", script="demo")
    url = "https://example.org/paper.pdf?token=SECRET"
    script = Script(reply(503, b""), reply(final_url=url))
    result = fetch(
        url,
        client=CLIENT,
        transport=script,
        retry=FAST,
        events=log,
        sleep=lambda s: None,
    )
    assert result.outcome == "ok"
    assert "SECRET" not in log.path.read_text()
    rows = list(_jsonl.read(log.path))
    assert [row["event"] for row in rows] == ["request", "retry", "request"]
    first, retried, last = rows
    assert first["outcome"] is None and first["status"] == 503
    assert retried["attempt"] == 1
    assert last["outcome"] == "ok" and last["attempt"] == 2
    assert last["host"] == "example.org"
    assert last["url"] == "https://example.org/paper.pdf"
    assert last["bytes"] == len(b"%PDF-1.7 body")
    assert log.last_request_at("example.org") is not None


def test_events_log_a_refusal(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "e.jsonl", run_id="r1", script="demo")
    fetch("http://10.0.0.1/x", client=CLIENT, transport=Script(reply()), events=log)
    (row,) = _jsonl.read(log.path)
    assert row["outcome"] == "refused"


def robots_transport(
    robots: TransportResponse, page: TransportResponse | None = None
) -> tuple[Callable[[TransportRequest], TransportResponse], list[str]]:
    seen: list[str] = []

    def transport(request: TransportRequest) -> TransportResponse:
        seen.append(request.url)
        if request.url.endswith("/robots.txt"):
            return robots
        return page or reply()

    return transport, seen


def robots_reply(text: str, status: int = 200) -> TransportResponse:
    return reply(
        status,
        text.encode(),
        content_type="text/plain",
        final_url="https://example.org/robots.txt",
    )


def test_robots_off_by_default() -> None:
    transport, seen = robots_transport(robots_reply("User-agent: *\nDisallow: /"))
    result = fetch(URL, client=CLIENT, transport=transport)
    assert result.outcome == "ok"
    assert seen == [URL]


def test_robots_disallow_sends_no_request_for_the_page() -> None:
    transport, seen = robots_transport(robots_reply("User-agent: *\nDisallow: /"))
    result = fetch(URL, client=CLIENT, transport=transport, robots=True)
    assert result.outcome == "disallowed"
    assert result.attempts == 0
    assert seen == ["https://example.org/robots.txt"]


def test_robots_allow_and_read_once_per_host() -> None:
    transport, seen = robots_transport(
        robots_reply("User-agent: *\nDisallow: /private")
    )
    first = fetch(URL, client=CLIENT, transport=transport, robots=True)
    second = fetch(
        "https://example.org/other", client=CLIENT, transport=transport, robots=True
    )
    blocked = fetch(
        "https://example.org/private/x", client=CLIENT, transport=transport, robots=True
    )
    assert (first.outcome, second.outcome, blocked.outcome) == (
        "ok",
        "ok",
        "disallowed",
    )
    assert seen.count("https://example.org/robots.txt") == 1


def test_robots_matches_the_client_name() -> None:
    text = "User-agent: mytool\nDisallow: /\n\nUser-agent: *\nAllow: /"
    transport, _ = robots_transport(robots_reply(text))
    assert (
        fetch(URL, client=CLIENT, transport=transport, robots=True).outcome
        == "disallowed"
    )
    clear_robots_cache()
    other = Client(name="othertool", version="1")
    assert fetch(URL, client=other, transport=transport, robots=True).outcome == "ok"


def test_robots_missing_allows_everything() -> None:
    transport, _ = robots_transport(robots_reply("", status=404))
    assert fetch(URL, client=CLIENT, transport=transport, robots=True).outcome == "ok"


def test_robots_forbidden_disallows_everything() -> None:
    transport, _ = robots_transport(robots_reply("", status=403))
    assert (
        fetch(URL, client=CLIENT, transport=transport, robots=True).outcome
        == "disallowed"
    )


def test_robots_server_error_allows_everything() -> None:
    transport, _ = robots_transport(robots_reply("", status=500))
    assert (
        fetch(
            URL, client=CLIENT, transport=transport, robots=True, retry=NO_RETRY
        ).outcome
        == "ok"
    )


def test_robots_timeout_allows_everything() -> None:
    def transport(request: TransportRequest) -> TransportResponse:
        if request.url.endswith("/robots.txt"):
            raise TimeoutError("timed out")
        return reply()

    result = fetch(URL, client=CLIENT, transport=transport, robots=True, retry=NO_RETRY)
    assert result.outcome == "ok"


def test_robots_fetch_is_paced() -> None:
    transport, _ = robots_transport(robots_reply(""))
    pacer = FakePacer()
    fetch(URL, client=CLIENT, transport=transport, robots=True, pacer=pacer)
    assert pacer.calls == [("wait", "example.org")] * 2


# The local server, through the real transport.


def test_real_transport_roundtrip(allow_loopback: None, server: str) -> None:
    result = fetch(f"{server}/ok", client=CLIENT)
    assert result.outcome == "ok"
    assert result.body == b"hello"
    assert result.content_type == "text/plain"


def test_real_transport_sends_the_client_user_agent(
    allow_loopback: None, server: str
) -> None:
    assert fetch(f"{server}/ua", client=CLIENT).body == CLIENT.user_agent.encode()


def test_real_transport_redirect(allow_loopback: None, server: str) -> None:
    result = fetch(f"{server}/redir", client=CLIENT)
    assert result.outcome == "ok"
    assert result.redirects == (f"{server}/ok",)
    assert result.final_url == f"{server}/ok"


def test_real_transport_redirect_to_another_host_is_moved(
    allow_loopback: None, server: str
) -> None:
    pacer = FakePacer()
    result = fetch(f"{server}/redir-away", client=CLIENT, pacer=pacer)
    assert result.outcome == "moved"
    assert pacer.calls == [("wait", "127.0.0.1"), ("note", "localhost")]


def test_real_transport_byte_cap(allow_loopback: None, server: str) -> None:
    result = fetch(f"{server}/big", client=CLIENT, max_bytes=100)
    assert result.outcome == "ok"
    assert result.truncated
    assert result.bytes == 100
    assert result.sha256 == hashlib.sha256(b"x" * 100).hexdigest()


def test_real_transport_gzip_bomb_is_capped(allow_loopback: None, server: str) -> None:
    result = fetch(f"{server}/gzbomb", client=CLIENT, max_bytes=5000)
    assert result.truncated and result.bytes == 5000


def test_real_transport_missing(allow_loopback: None, server: str) -> None:
    assert fetch(f"{server}/missing", client=CLIENT).outcome == "missing"


def test_real_transport_loopback_is_refused_without_the_override(server: str) -> None:
    result = fetch(f"{server}/ok", client=CLIENT)
    assert result.outcome == "refused"


def test_real_transport_refuses_a_redirect_to_ftp(
    allow_loopback: None, server: str
) -> None:
    result = fetch(f"{server}/redir-ftp", client=CLIENT)
    assert result.outcome == "refused"
    assert result.error is not None and "scheme" in result.error


def test_real_transport_redirect_loop_fails(allow_loopback: None, server: str) -> None:
    result = fetch(f"{server}/loop", client=CLIENT, max_redirects=3, retry=NO_RETRY)
    assert result.outcome == "failed"


def test_loopback_literal_is_refused_before_any_socket() -> None:
    result = fetch("http://127.0.0.1:1/x", client=CLIENT, retry=NO_RETRY)
    assert result.outcome == "refused"


def test_unresolvable_host_is_left_to_the_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pagekeep import transport as transport_module

    def boom(host: str, port: int) -> list[str]:
        raise OSError("no such host")

    monkeypatch.setattr(transport_module, "resolve_addresses", boom)
    result, script, _ = run(OSError("no such host"), retry=NO_RETRY)
    assert result.outcome == "failed"
    assert result.error == "OSError: no such host"
    assert len(script.requests) == 1


# Findings from the review of the core.


@pytest.mark.parametrize(
    "url", ["http://[bad/x", "http://[", "https://example.org:port/x"]
)
def test_a_url_that_does_not_parse_is_a_failure_not_a_crash(url: str) -> None:
    result, script, _ = run(reply(), url=url)
    assert result.outcome in ("failed", "refused")
    assert result.attempts == 0
    assert script.requests == []


def test_a_host_that_cannot_be_encoded_is_a_failure_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pagekeep import transport as transport_module

    def boom(host: str, port: int) -> list[str]:
        raise UnicodeError("label empty or too long")

    monkeypatch.setattr(transport_module, "resolve_addresses", boom)
    result, script, _ = run(reply(), url="http://a..example.org/")
    assert (result.outcome, result.attempts) == ("failed", 0)
    assert "UnicodeError" in (result.error or "")
    assert script.requests == []


def test_a_url_with_a_password_is_refused_and_the_password_is_not_kept(
    tmp_path: Path,
) -> None:
    events = EventLog(tmp_path / "events.jsonl", run_id="r", script="s")
    result, script, _ = run(
        reply(), url="https://user:s3cret@example.org/x", events=events
    )
    assert result.outcome == "refused"
    assert script.requests == []
    assert "s3cret" not in (result.error or "")
    assert "s3cret" not in (tmp_path / "events.jsonl").read_text()


def test_each_attempt_has_its_own_redirects() -> None:
    hop = "https://example.org/b"

    class Hopping(Script):
        def __call__(self, request: TransportRequest) -> TransportResponse:
            if len(self.requests) < 2:  # the first two attempts redirect
                request.redirects.append(hop)
            return super().__call__(request)

    script = Hopping(reply(503, final_url=hop), reply(503, final_url=hop), reply())
    result = fetch(
        URL, client=CLIENT, transport=script, retry=FAST, sleep=lambda s: None
    )
    assert result.outcome == "ok"
    assert result.attempts == 3
    assert result.redirects == ()  # the answer that counted came with no redirect
    assert all(len(request.redirects) <= 1 for request in script.requests)


def test_redirect_hosts_are_noted_on_every_attempt_and_once_each() -> None:
    class Hopping(Script):
        def __call__(self, request: TransportRequest) -> TransportResponse:
            request.redirects.append("https://files.example.net/x.pdf")
            return super().__call__(request)

    pacer = FakePacer()
    script = Hopping(reply(503), reply(final_url="https://files.example.net/x.pdf"))
    result = fetch(
        URL,
        client=CLIENT,
        transport=script,
        retry=FAST,
        pacer=pacer,
        sleep=lambda s: None,
    )
    assert result.outcome == "moved"
    assert pacer.calls == [
        ("wait", "example.org"),
        ("note", "files.example.net"),
        ("wait", "example.org"),
    ]


def test_a_refused_redirect_still_notes_the_hosts_it_reached() -> None:
    class Hopping(Script):
        def __call__(self, request: TransportRequest) -> TransportResponse:
            request.redirects.append("https://files.example.net/a")
            return super().__call__(request)

    pacer = FakePacer()
    result = fetch(
        URL, client=CLIENT, transport=Hopping(Refused("hop")), retry=FAST, pacer=pacer
    )
    assert result.outcome == "refused"
    assert ("note", "files.example.net") in pacer.calls


def test_an_error_that_cannot_change_is_not_retried() -> None:
    result, script, slept = run(ValueError("unsupported content encoding 'br'"))
    assert (result.outcome, result.attempts) == ("failed", 1)
    assert len(script.requests) == 1
    assert slept == []


def test_same_site_is_not_asked_when_the_url_did_not_change() -> None:
    def never(requested_url: str, final_url: str) -> bool:
        raise AssertionError("not a redirected answer")

    result, _, _ = run(reply(), same_site=never)
    assert result.outcome == "ok"


@pytest.mark.parametrize(
    "kwargs",
    [{"max_bytes": 0}, {"max_bytes": -1}, {"timeout": 0}, {"timeout": -1.0}]
    + [{"max_redirects": -1}, {"timeout": float("nan")}],
)
def test_settings_that_make_no_sense_raise(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        run(reply(), **kwargs)  # type: ignore[arg-type]


def test_robots_with_a_byte_order_mark_is_still_read() -> None:
    transport, seen = robots_transport(robots_reply("\ufeffUser-agent: *\nDisallow: /"))
    result = fetch(URL, client=CLIENT, transport=transport, robots=True)
    assert result.outcome == "disallowed"
    assert seen == ["https://example.org/robots.txt"]


def test_real_transport_short_body_is_a_failure(
    allow_loopback: None, server: str
) -> None:
    result = fetch(f"{server}/short", client=CLIENT, retry=NO_RETRY)
    assert result.outcome == "failed"
    assert "IncompleteRead" in (result.error or "")
    assert result.body == b""


def test_real_transport_unknown_encoding_is_failed_once(
    allow_loopback: None, server: str
) -> None:
    result = fetch(f"{server}/brotli", client=CLIENT, retry=FAST, sleep=lambda s: None)
    assert (result.outcome, result.attempts) == ("failed", 1)


def test_real_transport_mislabelled_error_keeps_its_status(
    allow_loopback: None, server: str
) -> None:
    result = fetch(f"{server}/busy-mislabelled", client=CLIENT, retry=NO_RETRY)
    assert (result.outcome, result.status) == ("blocked", 503)


def test_real_transport_redirect_limit(allow_loopback: None, server: str) -> None:
    result = fetch(f"{server}/chain1", client=CLIENT, retry=NO_RETRY, max_redirects=1)
    assert (result.outcome, result.status) == ("failed", 302)
    assert result.redirects == (f"{server}/chain2",)
    assert result.final_url == result.redirects[-1]


def test_caller_headers_are_sent_with_pagekeeps_own() -> None:
    _, script, _ = run(
        reply(), headers={"accept": "text/html", "Accept-Language": "en-US,en;q=0.5"}
    )
    sent = script.requests[0].headers
    assert sent == {
        "accept": "text/html",
        "Accept-Language": "en-US,en;q=0.5",
        "User-Agent": CLIENT.user_agent,
        "Accept-Encoding": "gzip, deflate",
    }


def test_the_default_accept_header_stays_without_caller_headers() -> None:
    _, script, _ = run(reply())
    assert script.requests[0].headers["Accept"] == "*/*"


@pytest.mark.parametrize(
    "headers",
    [
        {"User-Agent": "Mozilla/5.0"},
        {"user-agent": "Mozilla/5.0"},
        {"Accept-Encoding": "br"},
        {"X-Note": "one\r\nX-Other: two"},
        {"Bad Name": "value"},
        {"": "value"},
    ],
)
def test_headers_the_caller_may_not_set_raise(headers: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        run(reply(), headers=headers)


def test_caller_headers_are_not_sent_for_robots_txt() -> None:
    _, script, _ = run(
        reply(404, b"", content_type=None),
        reply(),
        robots=True,
        headers={"Accept-Language": "en"},
    )
    assert "Accept-Language" not in script.requests[0].headers
    assert script.requests[1].headers["Accept-Language"] == "en"


def test_real_transport_sends_caller_headers(allow_loopback: None, server: str) -> None:
    result = fetch(
        f"{server}/sent", client=CLIENT, headers={"Accept-Language": "en-US"}
    )
    sent = json.loads(result.body)
    assert sent["accept-language"] == "en-US"
    assert sent["user-agent"] == CLIENT.user_agent


def test_a_cookie_set_by_a_redirect_is_sent_on_the_next_hop(
    allow_loopback: None, server: str
) -> None:
    result = fetch(f"{server}/set-cookie", client=CLIENT)
    assert result.outcome == "ok"
    assert json.loads(result.body)["cookie"] == "session=abc"


def test_a_cookie_is_not_carried_to_the_next_fetch(
    allow_loopback: None, server: str
) -> None:
    fetch(f"{server}/set-cookie", client=CLIENT)
    result = fetch(f"{server}/sent", client=CLIENT)
    assert "cookie" not in json.loads(result.body)


def test_the_answers_headers_are_on_the_record() -> None:
    result, _, _ = run(reply(etag='"abc"'))
    assert result.headers == {"etag": '"abc"', "content-type": "application/pdf"}


def test_a_fetch_with_no_answer_has_no_headers() -> None:
    result, _, _ = run(OSError("down"), retry=NO_RETRY)
    assert result.headers == {}


def test_a_short_body_on_an_error_status_keeps_the_status(
    allow_loopback: None, server: str
) -> None:
    result = fetch(f"{server}/short-404", client=CLIENT, retry=NO_RETRY)
    assert (result.outcome, result.status, result.body) == ("missing", 404, b"gone")
    assert result.truncated and result.error is None
