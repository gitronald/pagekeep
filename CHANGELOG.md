# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- `fetch` makes one guarded request and returns a `Fetched` record with an `Outcome`: http and https only, global addresses only (checked again on every redirect), byte caps on the raw read and on gzip or deflate output, `expect` for documents and HTML, and an opt-in `robots.txt` check.
- `Client` builds the User-Agent from a tool name, version, note, and project URL. There is no browser preset.
- `RetryPolicy`, `NO_RETRY`, and `retry_after_seconds` retry 429, 503, and connection errors with backoff and `Retry-After`. 401 and 403 are never retried.
- `Pacer` keeps a global gap and a per-host gap, seeded from the event log so a new run keeps the last run's pace. `PacerLike` is the protocol for sharing a pace.
- `EventLog` writes one JSONL line per event, with URLs cut to scheme, host, and path.
- `StopAfter` tells a batch loop to give up after a run of blocked or failed fetches.
- `Index`, `FileBodies`, and `JsonlBodies` keep an append-only JSONL index and the bodies, with a redaction hook that records `stored_sha256`.
- `download` streams a pinned file to `<dest>.part`, checks its SHA-256, and renames it into place.

### Changed

### Deprecated

### Removed

- The scaffold's `typer` dependency, the `pagekeep` command, and its `hello` and `--version` stubs. The package has no runtime dependencies.

### Fixed

### Security
