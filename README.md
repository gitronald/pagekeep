# pagekeep

Fetch a web page or document politely and safely, record what the fetch can
vouch for, keep the body in a store, and remember the pace across runs. The
core uses only the standard library.

## Usage

```python
from pathlib import Path

from pagekeep import Client, EventLog, FileBodies, Index, Pacer, StopAfter
from pagekeep.fetch import fetch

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
| `not-a-document` | `expect="document"` got HTML, or a `.pdf` URL answered with something else |
| `failed` | a transport error, a timeout, or any other status |
| `refused` | the address guard stopped it before any request |
| `disallowed` | `robots=True` and `robots.txt` forbids the URL |
| `moved` | 2xx at a final URL on another host |

## What it guards

- Only http and https, to hosts whose every address is globally routable. The
  check runs again on every redirect.
- The raw read and any gzip or deflate output are capped at `max_bytes`. A cut
  body is kept and flagged `truncated`.
- The User-Agent is always built from a `Client`. There is no browser preset.
- `robots.txt` is opt-in (`robots=True`), read once per host per process.
- Retries cover 429, 503, and connection errors, with backoff. 401 and 403 are
  never retried. A `Retry-After` longer than `max_wait` ends the retries at
  once as `blocked`.
- The event log keeps only scheme, host, and path of each URL, never the query.

## Store

`Index` appends one JSON line per fetch (the `Fetched` fields without the
body, plus your `key`, `body_ref`, and extra fields); the latest line per key
wins. `FileBodies` names each body by hash with a suffix taken from the bytes,
so a refetch of the same content writes nothing new. `JsonlBodies` keeps
bodies in one JSONL file. Pass `redact=` to `Index` to transform a body before
it is stored; the line then carries `stored_sha256` beside `sha256`.

`pagekeep.download.download(url, dest, sha256=..., client=...)` streams a file to `<dest>.part`,
checks the pinned hash, and renames it into place.

## Development

```
uv sync --all-groups
uv run pytest
```
