---
id: 0
slug: core-fetch-and-store
status: done
branch: feature/000-core-fetch-and-store
created: 2026-11-23T18:07:02-08:00
concluded: 2027-01-01T11:29:17-08:00
pr: https://github.com/gitronald/pagekeep/pull/4
---

# Build the fetch, pace, and store core

## Plan

### Goal

pagekeep fetches a web page or document politely and safely, records what
the fetch can vouch for, keeps the body in a store, and remembers the pace
across runs. This plan builds its core, in the standard library only.
Anything heavier (HTML metadata, browser capture) is an optional extra, in a
plan of its own.

### Modules

#### `pagekeep.client`: who is asking

```python
@dataclass(frozen=True)
class Client:
    name: str                 # the calling tool, "pagekeep" by default
    version: str
    note: str | None = None   # what the requests are for
    url: str | None = None    # a project URL, never a personal contact

    @property
    def user_agent(self) -> str: ...  # "mytool/1.4 (source check; https://example.org/mytool)"
```

- The User-Agent is always built from a `Client`. There is no browser preset
  and no free-form User-Agent parameter: a caller that wants to send a
  browser's string has to subclass and say so in its own code.

#### `pagekeep.fetch`: one guarded request

```python
def fetch(
    url: str,
    *,
    client: Client,
    timeout: float = 20.0,
    max_bytes: int = 5 * 2**20,
    max_redirects: int = 10,
    expect: Literal["any", "document", "html"] = "any",
    robots: bool = False,
    retry: RetryPolicy = RetryPolicy(),
    pacer: Pacer | None = None,
    events: EventLog | None = None,
    transport: Transport = urllib_transport,   # injectable, for tests
) -> Fetched
```

- **Guards**: http or https only; a host and a valid port; every resolved
  address `is_global`; the same check on every redirect, in the redirect
  handler. A refusal is outcome `refused`, with no request sent.
- **Caps**: the raw read and any gzip or deflate output are capped at
  `max_bytes`. A cut body is kept and flagged `truncated`, not dropped.
- **`expect="document"`**: a response that is HTML, or a `.pdf` URL that
  answered with something else, is `not-a-document`. Its body is kept as
  evidence but never stored as the document.
- **`robots.txt` is opt-in.** With `robots=True`, a host's `robots.txt` is
  read once per process with `urllib.robotparser` and matched against the
  client's name. A disallowed URL gets outcome `disallowed`, with no request.
  The `robots.txt` fetch is paced like any other.

```python
@dataclass(frozen=True)
class Fetched:
    requested_url: str
    final_url: str | None          # after redirects; None when nothing answered
    redirects: tuple[str, ...]     # each hop's URL, in order
    status: int | None
    outcome: Outcome
    content_type: str | None
    fetched_at: str                # ISO 8601 with offset, to the second
    elapsed_ms: int
    attempts: int
    bytes: int | None              # body length received, after decoding
    sha256: str | None             # of those bytes, before any redaction
    truncated: bool
    error: str | None              # "<ExcType>: <reason>"
    body: bytes = field(repr=False, default=b"")
```

`Outcome` is one of:

| Outcome | When |
|---|---|
| `ok` | 2xx, and the type passes `expect` |
| `blocked` | 401, 403, 429, or 503 left after retries |
| `missing` | 404 or 410 |
| `not-a-document` | as above |
| `failed` | a transport error, a timeout, or any other status |
| `refused` | the address guard stopped it before any request |
| `disallowed` | `robots=True` and `robots.txt` forbids the URL |
| `moved` | 2xx at a final URL on another site; the caller decides what counts as the same site |

Every field is present on every record, `None` when unknown.

#### `pagekeep.retry`: when to ask again

```python
@dataclass(frozen=True)
class RetryPolicy:
    statuses: frozenset[int] = frozenset({429, 503})
    connection_errors: bool = True
    max_retries: int = 3
    backoff_base: float = 2.0      # base * 2**attempt, plus up to half a step of jitter
    max_wait: float = 60.0         # caps backoff and Retry-After alike

NO_RETRY = RetryPolicy(statuses=frozenset(), connection_errors=False, max_retries=0)

def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None: ...
```

- A `Retry-After` above `max_wait` ends the retries at once, as `blocked`,
  rather than sleeping: a server can ask for a day.
- Building a policy with 401 or 403 in `statuses` raises.
- `retry_after_seconds` and the backoff come from citefinder's `_base.py`,
  with their tests, so citefinder can later import them from here.

#### `pagekeep.pace`: how often, across runs

```python
class Pacer:
    def __init__(
        self,
        *,
        host_gap: float = 10.0,
        global_gap: float = 2.0,
        jitter: float = 0.5,
        events: EventLog | None = None,   # seeds each host's last request from the log
        clock=time.monotonic, wall=time.time, sleep=time.sleep, rand=random.random,
    ): ...
    def wait(self, host: str) -> float: ...     # seconds slept
    def note(self, host: str) -> None: ...      # record a request made outside fetch()
```

- A global gap plus a per-host gap. `fetch` calls `wait` for the requested
  host and `note` for each host a redirect lands on.
- The 10 s per-host default suits the Internet Archive; a caller sets less
  for a host it knows.
- `PacerLike` is the protocol (`wait(host)`, `note(host)`), so another
  package can share a pace with pagekeep's fetches without depending on it.
- One process, one thread. Several workers are out of scope.

#### `pagekeep.events`: the request log

```python
class EventLog:
    def __init__(self, path: Path, *, run_id: str, script: str): ...
    def __call__(self, event: str, **fields) -> None: ...   # one JSONL line, flushed
    def last_request_at(self, host: str | None = None) -> float | None: ...
```

- Events: `run_start`, `request` (host, URL, attempt, slept, elapsed,
  status, outcome, bytes), `retry`, `stop`, and `run_end`. Each line carries
  `ts`, `run_id`, and `script`.
- **Redacted at write**: a URL is logged as scheme, host, and path. The query
  string is dropped, since it can carry tokens or keys.
- Reading the last line per host survives a torn last line.

#### `pagekeep.stop`: when a batch should give up

```python
class StopAfter:
    def __init__(self, n: int = 3, outcomes: Iterable[Outcome] = ("blocked", "failed")): ...
    def see(self, fetched: Fetched) -> str | None: ...   # a reason once n in a row match, else None
```

- A host that refuses everything for a while should end a run, not be
  retried through. The caller owns the loop and calls `see` after each
  fetch. Any outcome outside the set resets the count. When `see` returns a
  reason, the caller logs a `stop` event and ends the run.

#### `pagekeep.store`: records and bodies

```python
class BodyStore(Protocol):
    def put(self, record: Fetched) -> str | None: ...   # returns a body reference
    def get(self, ref: str) -> bytes: ...

class FileBodies(BodyStore): ...    # <dir>/<sha256[:16]><suffix>; suffix from the bytes
class JsonlBodies(BodyStore): ...   # one {"ref", "body_b64" | "text"} line per body

class Index:
    def __init__(self, path: Path, bodies: BodyStore | None): ...
    def add(self, key: str, fetched: Fetched, **extra) -> dict: ...  # appends one line
    def latest(self, key: str) -> dict | None: ...
    def pending(self, keys: Iterable[str], *, retry: Iterable[Outcome] = ()) -> list[str]: ...
```

- One record format, a JSONL index, for every store; the body sits behind
  `BodyStore`.
- An index line is the `Fetched` fields without `body`, plus `key` (the
  caller's: a cite key, an id, a URL), `body_ref`, and the caller's `extra`
  fields.
- Append-only, the latest line per key winning, never rewritten in place. A
  torn last line is healed before the next append. `pending` skips keys that
  already have a line and retries only the outcomes asked for.
- **The suffix comes from the bytes**: `%PDF` gives `.pdf`, zip magic
  `.docx`, else the content type. Bodies are named by hash, so a refetch of
  the same content writes no new file, and a synced folder does not upload
  it again.
- A redaction hook, `redact: Callable[[bytes, str], bytes] | None`, runs
  before `put`. The line then carries `stored_sha256` beside `sha256`, so the
  raw hash still describes what the server sent.

#### `pagekeep.download`: a pinned file

`download(url, dest, *, sha256, client)` streams to `<dest>.part`, checks a
pinned hash, renames into place, and cleans up on any failure.

### Package shape

- Python 3.11 and up. No runtime dependencies in core: the scaffold's
  `typer` dependency and its `hello` CLI stub are removed, and a CLI, if one
  is wanted, comes later as an extra.
- Tests are offline. `transport`, `clock`, and `sleep` are injected, and one
  test runs against a local `http.server` for redirects and the byte cap.
- Fixtures are synthetic: example hosts (`example.org`), invented records.

### Implementation order

1. `client`, `retry`, and `Fetched` with `Outcome`, with tests.
2. `fetch` with the guards, caps, `expect`, and retries, against the
   injected transport and the local server.
3. `events` and `pace`, then `fetch`'s use of them.
4. `store`: `FileBodies`, `JsonlBodies`, `Index`, and the redaction hook.
5. `stop` and `download`.
6. `robots=True`.
7. README usage, changelog, and the first prerelease.

### Out of scope

- HTML metadata extraction and browser capture (later extras).
- Wayback lookups, which stay in the wayback package.
- Site discovery (robots and sitemap walks).
- The batch loop itself: each caller keeps its own loop and order.
- Several workers sharing one pace.

## Log

- **2026-12-11T15:45:43-08:00** — Activated.
  - Branch: `feature/000-core-fetch-and-store`
  - Base: `dev` at `dee6a6a`
  - Worktree: `.worktrees/000-core-fetch-and-store`
  - PR: pending
- **2026-12-11T15:50:51-08:00** — Added pagekeep.client with tests.
- **2026-12-11T15:51:03-08:00** — Removed the typer dependency, the CLI stub, and its tests.
- **2026-12-11T15:51:27-08:00** — Added pagekeep.retry (policy, backoff, Retry-After) with tests.
- **2026-12-11T15:52:03-08:00** — Added pagekeep.events and a private JSONL helper with tests.
- **2026-12-11T15:52:08-08:00** — Added pagekeep.pace (global and per-host gaps, seeded from the event log) with tests.
- **2026-12-11T15:56:51-08:00** — Added pagekeep.transport (address guard, urllib transport) and pagekeep.fetch (guards, caps, expect, retries, pacer and event use, robots opt-in) with tests, including a local-server test.
- **2026-12-11T15:57:44-08:00** — Added pagekeep.store (FileBodies, JsonlBodies, Index, redaction hook) with tests.
- **2026-12-11T15:58:36-08:00** — Added pagekeep.stop and pagekeep.download with tests.
- **2026-12-11T15:59:41-08:00** — Added README usage, changelog entries, and package exports.
- **2026-12-11T15:59:59-08:00** — Final checks at 7c3d51b: ruff check, ruff format --check, pyrefly check, and pytest all exit 0 (199 passed, 98.5 percent coverage).
- **2026-12-11T16:01:19-08:00** — PR opened: https://github.com/gitronald/pagekeep/pull/4
- **2026-12-11T16:01:38-08:00** — The core is built and the draft PR is open. A second session re-ran the four checks on the branch (ruff check, ruff format, pyrefly, and pytest: 199 passed, 98.5 percent coverage, on Python 3.14 only) and read the transport. Not done: the first prerelease of step 7, and a run on Python 3.11 to 3.13. Held for the owner before the plan is marked implemented:
    - 1. `fetch` and `download` are not exported from the package's top level, since each shares its module's name. Keep `from pagekeep.fetch import fetch`, or rename the modules so the top level can export the functions?
    - 2. `moved` compares exact hostnames, so `www.example.org` against `example.org` counts as moved. Keep that, or compare the registrable domain?
    - 3. With `robots=True`, a `robots.txt` that fails with a server error or a timeout allows everything. Keep that, or disallow?
    - 4. The address guard resolves a host and the standard library resolves it again to connect, so a DNS answer that changes between the two is not caught. Close it by connecting to the checked address, or record it as a known limit?
    - 5. The retry backoff and the Retry-After parsing were written from this plan's description alone. Compare them against the existing implementation the plan names before a consumer swaps one for the other?
- **2026-12-31T15:45:04-08:00** — The owner answered the five held questions on 2026-12-31, and each answer is built on the branch, after dev was merged in.
  - 1 (exports): better practice was asked for. Every public name is now imported from the top level (`from pagekeep import fetch, download`). The two modules that shared a function's name are private (`_fetch`, `_download`).
  - 2 (what counts as moved): better practice was asked for, and the plan's own table already left it to the caller. `fetch` takes `same_site(requested_url, final_url)`. The default, `same_host`, compares hosts and ignores case and a leading `www.`; it reads no public suffix list, so any other subdomain is another site.
  - 3 (a failing `robots.txt`): kept. A 401 or 403 forbids the host; a missing file, a server error, or a timeout allows everything. Now stated in the docstring and the README, with a test for the timeout.
  - 4 (the DNS gap): closed. The default transport resolves the host as it connects, checks every address, and connects to one of those addresses, for the first URL and each redirect. TLS still checks the certificate against the host name. `resolve_addresses` now keeps the resolver's order.
  - 5 (the retry code): compared with the existing implementation and corrected. `retry_after_seconds` now takes fractional seconds, reads a negative number as 0, rejects `inf` and `nan`, and takes `now` as seconds since the epoch. The backoff's exponent is capped, and `backoff_base` and `max_wait` must be finite.
  - Checks at the tip: ruff check, ruff format --check, pyrefly check, and pytest all exit 0 (219 passed, 98.95 percent coverage, Python 3.14). One live request each to an https and an http page returned `ok` through the new connection path.
  - Not done: the first prerelease of step 7, which waits on the owner.
- **2026-12-31T15:45:15-08:00** — Implemented: 19 commits ahead of `dev`.
- **2027-01-01T11:30:28-08:00** — The review gate ran on the whole branch and its fixes are committed: seven commits from the transport fixes to the last two edge cases, with the README and the changelog brought into line.
  - Review follow-up: a review at high effort (four read-only passes: correctness, simplification, test coverage, and docs) raised 23 findings. Each was checked by a probe before it was changed. The review is posted on the PR.
  - Actioned, each with a regression test (20): queries left in the event log; `fetch` raising on a URL that does not parse; a URL with a password passing the guard; a body short of its Content-Length recorded as complete; gzip members after the first dropped, and a short compressed stream not flagged; a redirect's body read without a cap; `max_redirects` off by one; redirect hops shared across retries; a byte order mark hiding `robots.txt` rules; an unknown Content-Encoding passed through as decoded, and a decode error discarding the status; multicast, NAT64, and 6to4 addresses passing the guard; settings not validated; errors that cannot change being retried; the event log re-read per host; `JsonlBodies.get` parsing the whole file; the transport types not exported; README text that did not match the code; an empty package description; and two tests that did not test what they named.
  - Conscious no-ops (3): `robots.txt` is checked for the URL asked for only, not for redirect targets, now stated as a known limit; the test workflow's `TERM: dumb` comment about a command line that is gone, left for the repo template; and the full record built per retry for the event log, whose cost is bounded by `max_bytes`.
  - Checks at the tip: ruff check, ruff format --check, pyrefly check, and pytest all exit 0 on Python 3.11 to 3.14 (278 passed, 98.78 percent coverage on 3.14), locally and in CI.
  - Not done: the first prerelease of step 7. It waits on the owner, since it is the package's first release.

## Retrospective

- The module list and the order in the plan held: every module was built as specified, and the only structural change was making `fetch` and `download` importable from the top level, which turned their two modules private.
- Code written from a description drifted from the implementation the description was taken from. The Retry-After parsing differed in three ways that only a side-by-side read found. When a plan says a piece comes from existing code, the build should have that code in front of it, or the plan should carry its test cases.
- The first pass over the branch ran the checks and read one module, and it passed. The review at close found 20 real defects, several in the guard and the event log, which exist to be trusted. For a package whose point is safety, the full review belongs before the plan is marked implemented, not at close.
- The defects clustered where the standard library does something quietly: it reads a redirect's whole body, returns a short read without an error, decodes one gzip member, and keeps a password in the connection's host. Each needs a test against a real local server, since a fake transport cannot show them.
- Checking the address once and connecting by name left a gap that only connecting to the checked address closes. A guard should be bound to the action it guards.
- Still open: `robots.txt` is not checked for redirect targets, and the first release has not been cut.
