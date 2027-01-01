# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.1] - 2027-01-01

### Fixed

- A body that ends short of its declared length on a status outside 2xx no longer loses the status: the answer comes back with what was received, flagged `truncated`. A short 2xx body is still a failure.

## [0.2.0] - 2027-01-01

### Added

- `fetch` takes `headers`, for request headers such as `Accept` and `Accept-Language`. `User-Agent` and `Accept-Encoding` stay pagekeep's to set.
- A cookie that a redirect sets is sent on the later hops of the same request, for `fetch` and `download`, and dropped when the request ends.
- `Fetched.headers` holds the final answer's headers, with lower-case names. An `Index` does not store them.
- `check_url` is public: the address check on its own, for a URL that is handed to something other than `fetch`.

## [0.1.0] - 2027-01-01

### Added

- `fetch` makes one guarded request and returns a `Fetched` record with an `Outcome`: http and https only, global addresses only (checked again on every redirect, and each connection goes to an address checked as it connects), byte caps on the raw read and on gzip or deflate output, `expect` for documents and HTML, and an opt-in `robots.txt` check.
- `same_site` lets the caller decide when a redirected answer counts as `moved`. The default, `same_host`, compares hosts and ignores case and a leading `www.`.
- `Client` builds the User-Agent from a tool name, version, note, and project URL. There is no browser preset.
- `RetryPolicy`, `NO_RETRY`, and `retry_after_seconds` retry 429, 503, and connection errors with backoff and `Retry-After` (a number of seconds or an HTTP date). 401 and 403 are never retried.
- `Pacer` keeps a global gap and a per-host gap, seeded from the event log so a new run keeps the last run's pace. `PacerLike` is the protocol for sharing a pace.
- `EventLog` writes one JSONL line per event, with URLs cut to scheme, host, and path.
- The address guard refuses multicast addresses, private addresses wrapped in IPv6 (IPv4-mapped, 6to4, and NAT64), and any URL that carries a user name or a password.
- `StopAfter` tells a batch loop to give up after a run of blocked or failed fetches.
- `Index`, `FileBodies`, and `JsonlBodies` keep an append-only JSONL index and the bodies, with a redaction hook that records `stored_sha256`.
- `download` streams a pinned file to `<dest>.part`, checks its SHA-256, and renames it into place.
- Every public name is imported from the top level (`from pagekeep import fetch, download`).

### Changed

### Deprecated

### Removed

- The scaffold's `typer` dependency, the `pagekeep` command, and its `hello` and `--version` stubs. The package has no runtime dependencies.

### Fixed

### Security
