"""One guarded request, and the record of what it could vouch for."""

import hashlib
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from http.client import HTTPException
from typing import Literal
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

from pagekeep.client import Client
from pagekeep.events import EventLog
from pagekeep.pace import PacerLike
from pagekeep.retry import RetryPolicy, retry_after_seconds
from pagekeep.transport import (
    Refused,
    Transport,
    TransportRequest,
    TransportResponse,
    check_url,
    urllib_transport,
)

Outcome = Literal[
    "ok",
    "blocked",
    "missing",
    "not-a-document",
    "failed",
    "refused",
    "disallowed",
    "moved",
]

Expect = Literal["any", "document", "html"]
SameSite = Callable[[str, str], bool]

_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_ROBOTS_MAX_BYTES = 512 * 1024


@dataclass(frozen=True)
class Fetched:
    """One fetch, as a record. Every field is present, None when unknown.

    `redirects` lists the URL each redirect led to, in order, so `final_url`
    is its last entry when there are any. `bytes` and `sha256` describe the
    body as received (after gzip or deflate), before any redaction.
    """

    requested_url: str
    final_url: str | None
    redirects: tuple[str, ...]
    status: int | None
    outcome: Outcome
    content_type: str | None
    fetched_at: str
    elapsed_ms: int
    attempts: int
    bytes: int | None
    sha256: str | None
    truncated: bool
    error: str | None
    body: bytes = field(repr=False, default=b"")


_robots_cache: dict[tuple[str, str], RobotFileParser] = {}


def clear_robots_cache() -> None:
    """Forget every robots.txt read so far in this process."""
    _robots_cache.clear()


def _mime(content_type: str | None) -> str | None:
    if not content_type:
        return None
    return content_type.split(";", 1)[0].strip().lower() or None


def _is_not_document(url: str, response: TransportResponse, expect: Expect) -> bool:
    mime = _mime(response.headers.get("content-type"))
    if expect == "html":
        return mime not in _HTML_TYPES
    if expect == "document":
        if mime in _HTML_TYPES:
            return True
        if urlsplit(url).path.lower().endswith(".pdf"):
            is_pdf = mime == "application/pdf" or response.body.startswith(b"%PDF")
            return not is_pdf
    return False


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def same_host(requested_url: str, final_url: str) -> bool:
    """True when both URLs name one host, ignoring case and a leading `www.`.

    The default for `fetch`'s `same_site`. It reads no list of public
    suffixes, so any other subdomain is another host.
    """
    return _host(requested_url).removeprefix("www.") == _host(final_url).removeprefix(
        "www."
    )


def _classify(
    url: str,
    response: TransportResponse,
    expect: Expect,
    final_url: str,
    same_site: SameSite,
) -> Outcome:
    status = response.status
    if 200 <= status < 300:
        if _is_not_document(url, response, expect):
            return "not-a-document"
        if not same_site(url, final_url):
            return "moved"
        return "ok"
    if status in (401, 403, 429, 503):
        return "blocked"
    if status in (404, 410):
        return "missing"
    return "failed"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _robots_allows(
    url: str,
    *,
    client: Client,
    timeout: float,
    max_bytes: int,
    retry: RetryPolicy,
    pacer: PacerLike | None,
    events: EventLog | None,
    transport: Transport,
    sleep: Callable[[float], None],
) -> bool:
    parts = urlsplit(url)
    key = (parts.scheme, parts.netloc.lower())
    parser = _robots_cache.get(key)
    if parser is None:
        got = fetch(
            f"{parts.scheme}://{parts.netloc}/robots.txt",
            client=client,
            timeout=timeout,
            max_bytes=min(max_bytes, _ROBOTS_MAX_BYTES),
            retry=retry,
            pacer=pacer,
            events=events,
            transport=transport,
            sleep=sleep,
        )
        parser = RobotFileParser()
        if got.outcome in ("ok", "moved"):
            parser.parse(got.body.decode("utf-8", errors="replace").splitlines())
        elif got.status in (401, 403):
            parser.parse(["User-agent: *", "Disallow: /"])
        else:
            parser.parse([])
        parser.modified()
        _robots_cache[key] = parser
    return parser.can_fetch(client.name, url)


def fetch(
    url: str,
    *,
    client: Client,
    timeout: float = 20.0,
    max_bytes: int = 5 * 2**20,
    max_redirects: int = 10,
    expect: Expect = "any",
    robots: bool = False,
    same_site: SameSite = same_host,
    retry: RetryPolicy = RetryPolicy(),
    pacer: PacerLike | None = None,
    events: EventLog | None = None,
    transport: Transport = urllib_transport,
    sleep: Callable[[float], None] = time.sleep,
) -> Fetched:
    """Fetch `url` once, with retries, and say what happened.

    Never raises for a network or HTTP problem: the outcome says what went
    wrong. `sleep` waits between retries; pacing sleeps belong to the pacer.

    `same_site(requested_url, final_url)` decides whether a 2xx answer that
    arrived after redirects is still the site that was asked for; when it
    returns false the outcome is `moved`. The default is `same_host`.

    With `robots=True`, a `robots.txt` that answers 401 or 403 forbids every
    URL on its host. One that is missing, or that fails any other way (a
    server error, a timeout), allows every URL.
    """
    started = time.monotonic()
    fetched_at = _now()
    host = _host(url)
    redirects: list[str] = []

    def record(
        outcome: Outcome,
        *,
        attempts: int,
        response: TransportResponse | None = None,
        error: str | None = None,
    ) -> Fetched:
        body = response.body if response is not None else b""
        return Fetched(
            requested_url=url,
            final_url=(response.final_url if response is not None else None),
            redirects=tuple(redirects),
            status=response.status if response is not None else None,
            outcome=outcome,
            content_type=(
                response.headers.get("content-type") if response is not None else None
            ),
            fetched_at=fetched_at,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            attempts=attempts,
            bytes=len(body) if response is not None else None,
            sha256=hashlib.sha256(body).hexdigest() if response is not None else None,
            truncated=response.truncated if response is not None else False,
            error=error,
            body=body,
        )

    def log_request(
        done: Fetched, *, attempt: int, slept: float, outcome: Outcome | None
    ) -> None:
        if events is not None:
            events(
                "request",
                host=host,
                url=url,
                attempt=attempt,
                slept=round(slept, 3),
                elapsed=done.elapsed_ms,
                status=done.status,
                outcome=outcome,
                bytes=done.bytes,
                error=done.error,
            )

    try:
        check_url(url)
    except Refused as refusal:
        done = record("refused", attempts=0, error=f"Refused: {refusal}")
        log_request(done, attempt=0, slept=0.0, outcome="refused")
        return done
    except OSError:
        pass  # an address that does not resolve fails at the transport, and may retry

    if robots and not _robots_allows(
        url,
        client=client,
        timeout=timeout,
        max_bytes=max_bytes,
        retry=retry,
        pacer=pacer,
        events=events,
        transport=transport,
        sleep=sleep,
    ):
        done = record("disallowed", attempts=0, error="robots.txt forbids this URL")
        log_request(done, attempt=0, slept=0.0, outcome="disallowed")
        return done

    headers = {
        "User-Agent": client.user_agent,
        "Accept": "*/*",
        "Accept-Encoding": "gzip, deflate",
    }
    attempt = 0
    while True:
        slept = pacer.wait(host) if pacer is not None else 0.0
        attempt += 1
        request = TransportRequest(
            url=url,
            headers=headers,
            timeout=timeout,
            max_bytes=max_bytes,
            max_redirects=max_redirects,
            guard=check_url,
            redirects=redirects,
        )
        response: TransportResponse | None = None
        error: str | None = None
        try:
            response = transport(request)
        except Refused as refusal:
            done = record("refused", attempts=attempt, error=f"Refused: {refusal}")
            log_request(done, attempt=attempt, slept=slept, outcome="refused")
            return done
        except (OSError, HTTPException, zlib.error, ValueError) as caught:
            error = f"{type(caught).__name__}: {caught}"

        can_retry = attempt <= retry.max_retries
        wait: float | None = None
        too_long = False
        if response is None:
            if retry.connection_errors and can_retry:
                wait = retry.backoff(attempt - 1)
        elif response.status in retry.statuses:
            asked = retry_after_seconds(response.headers.get("retry-after"))
            if asked is not None and asked > retry.max_wait:
                too_long = True
            elif can_retry:
                wait = min(
                    asked if asked is not None else retry.backoff(attempt - 1),
                    retry.max_wait,
                )

        if wait is not None:
            interim = record("failed", attempts=attempt, response=response, error=error)
            log_request(interim, attempt=attempt, slept=slept, outcome=None)
            if events is not None:
                events(
                    "retry",
                    host=host,
                    url=url,
                    attempt=attempt,
                    wait=round(wait, 3),
                    status=interim.status,
                    error=error,
                )
            sleep(wait)
            continue

        if response is None:
            outcome: Outcome = "failed"
        elif too_long:
            outcome = "blocked"
        else:
            final = response.final_url or url
            outcome = _classify(url, response, expect, final, same_site)
        done = record(outcome, attempts=attempt, response=response, error=error)
        log_request(done, attempt=attempt, slept=slept, outcome=outcome)
        if pacer is not None:
            for hop in redirects:
                hop_host = _host(hop)
                if hop_host and hop_host != host:
                    pacer.note(hop_host)
        return done
