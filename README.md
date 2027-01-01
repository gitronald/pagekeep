# pagekeep

Fetch a web page or document politely and safely, record what the fetch can
vouch for, keep the body in a store, and remember the pace across runs. The
core uses only the standard library.

## Usage

```python
from pathlib import Path

from pagekeep import Client, EventLog, FileBodies, Index, Pacer, StopAfter, fetch

client = Client(
    name="mytool",
    version="1.4",
    note="source check",
    url="https://example.org/mytool",
)  # User-Agent: mytool/1.4 (source check; https://example.org/mytool)

events = EventLog(Path("runs/events.jsonl"), run_id="2026-01-05", script="check")
pacer = Pacer(events=events)  # keeps the last run's pace
index = Index(Path("runs/index.jsonl"), FileBodies(Path("runs/bodies")))
stop = StopAfter(3)

events("run_start")
for key, url in {"smith2026": "https://example.org/paper.pdf"}.items():
    if key not in index.pending([key]):
        continue
    result = fetch(url, client=client, expect="document", pacer=pacer, events=events)
    index.add(key, result)
    if reason := stop.see(result):
        events("stop", reason=reason)
        break
events("run_end")
```

Each caller keeps its own loop. `fetch` never raises for a network or HTTP
problem: the `outcome` says what happened.

| Outcome | When |
|---|---|
| `ok` | 2xx, and the type passes `expect` |
| `blocked` | 401, 403, 429, or 503 left after retries |
| `missing` | 404 or 410 |
| `not-a-document` | `expect="document"` got HTML, or a `.pdf` URL answered with something else; `expect="html"` got anything but HTML |
| `failed` | a transport error, a timeout, a 2xx body cut short of its declared length, a URL or an encoding that cannot be handled, or any other status |
| `refused` | the address guard stopped it: before any request for the URL itself, or at a redirect that led to a refused address |
| `disallowed` | `robots=True` and `robots.txt` forbids the URL |
| `moved` | 2xx at a final URL that `same_site` says is another site |

## What it guards

- Only http and https, to hosts whose every address is globally routable. The
  check runs again on every redirect. Multicast addresses are refused, and an
  IPv6 address that stands for an IPv4 one is judged by that one.
- A URL that carries a user name or a password is refused, so a credential
  never reaches a resolver, a log, or an error message.
- Each connection goes to an address that was checked as it connected, so a
  name that resolves differently a moment later cannot reach a private
  address.
- The raw read and any gzip or deflate output are capped at `max_bytes`. A cut
  body is kept and flagged `truncated`, and so is a compressed body that stops
  before its end. A redirect's own body is never read. At most
  `max_redirects` redirects are followed.
- The User-Agent is always built from a `Client`. There is no browser preset.
- `headers` adds request headers such as `Accept` or `Accept-Language`.
  `User-Agent` and `Accept-Encoding` are not the caller's to set.
- A cookie that a redirect sets is sent on the hops after it, then dropped.
  No cookie is carried to a retry or to another fetch.
- `robots.txt` is opt-in (`robots=True`), read once per host per process. A
  `robots.txt` that answers 401 or 403 forbids its whole host. One that is
  missing, or that fails with a server error or a timeout, allows everything.
  Only the URL asked for is checked, not the URLs a redirect leads to.
- Retries cover 429, 503, and connection errors, with backoff. 401 and 403 are
  never retried, and neither is an error that asking again cannot change. A
  `Retry-After` longer than `max_wait` ends the retries at once as `blocked`.
- The event log keeps only scheme, host, and path of each URL, never the query.

`fetch` raises only for a setting that makes no sense: `max_bytes` below 1,
a `timeout` not above 0, a negative `max_redirects`, or a header the caller
may not set.

`check_url(url)` is the address check on its own, for a caller that hands a
URL to something else (a headless browser, say): it raises `Refused` unless
the URL is http or https to a global address.

## Moved

A 2xx answer that ended at another URL is `moved` when that URL is on another
site. By default that means another host, ignoring case and a leading `www.`,
so `example.org` and `www.example.org` are one site and `files.example.org` is
another. Pass `same_site=` to decide for yourself; it is called with the
requested URL and the final URL and returns whether they are the same site.

## Store

`Index` appends one JSON line per fetch (the `Fetched` fields without the
body, plus your `key`, `body_ref`, and extra fields); the latest line per key
wins. `FileBodies` names each body by hash, with a suffix taken from the bytes
for a PDF or a zip file and from the content type otherwise, so a refetch of
the same content under the same type writes nothing new. `JsonlBodies` keeps
bodies in one JSONL file. Pass `redact=` to `Index` to transform a body before
it is stored; the line then carries `stored_sha256` beside `sha256`.

`download(url, dest, sha256=..., client=...)` streams a file to `<dest>.part`,
checks the pinned hash, and renames it into place. It raises `Refused` when
the address guard stops it, `DownloadError` for a status that is not 2xx or a
hash that does not match, and `OSError` for a connection problem or a timeout.

Everything above is imported from the top level: `from pagekeep import fetch, download`.
So are `Transport`, `TransportRequest`, and `TransportResponse`, the types for
writing your own `transport=`.

## Development

```
uv sync --all-groups
uv run pytest
```
