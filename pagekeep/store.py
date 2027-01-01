"""Records and bodies: a JSONL index, with the bodies behind `BodyStore`."""

import base64
import dataclasses
import hashlib
import json
import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Protocol

from pagekeep import _jsonl
from pagekeep._fetch import Fetched, Outcome, mime_type

# A body is kept as the document only when the fetch got one.
STORED_OUTCOMES: frozenset[str] = frozenset({"ok", "moved"})

_CONTENT_SUFFIXES = {
    "application/pdf": ".pdf",
    "application/json": ".json",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "text/html": ".html",
    "application/xhtml+xml": ".html",
    "text/plain": ".txt",
    "text/csv": ".csv",
}


def storable(record: Fetched) -> bool:
    """True when `record` carries a body worth keeping as the document."""
    return record.outcome in STORED_OUTCOMES and bool(record.body)


def suffix_for(body: bytes, content_type: str | None) -> str:
    """A file suffix: `%PDF` bytes are `.pdf`, and zip magic is `.docx`.

    Anything else takes its suffix from the content type, then falls back to
    `.bin`. So the same bytes served under two content types get two names.
    """
    if body.startswith(b"%PDF"):
        return ".pdf"
    if body.startswith(b"PK\x03\x04"):
        return ".docx"
    return _CONTENT_SUFFIXES.get(mime_type(content_type) or "", ".bin")


def _ref_for(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()[:16]


class BodyStore(Protocol):
    """Somewhere to keep bodies, addressed by a reference it hands out."""

    def put(self, record: Fetched) -> str | None:
        """Keep the record's body. Returns its reference, or None if not kept."""
        ...

    def get(self, ref: str) -> bytes: ...


class FileBodies(BodyStore):
    """One file per body: `<dir>/<sha256[:16]><suffix>` (see `suffix_for`).

    Bodies are named by hash, so a refetch of the same content writes no new
    file, and a synced folder does not upload it again.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def put(self, record: Fetched) -> str | None:
        if not storable(record):
            return None
        name = _ref_for(record.body) + suffix_for(record.body, record.content_type)
        target = self.directory / name
        if target.exists():
            return name
        self.directory.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(name + ".part")
        partial.write_bytes(record.body)
        os.replace(partial, target)
        return name

    def get(self, ref: str) -> bytes:
        if Path(ref).name != ref or ref in ("", ".", ".."):
            raise ValueError(f"not a body reference: {ref!r}")
        return (self.directory / ref).read_bytes()


class JsonlBodies(BodyStore):
    """All bodies in one JSONL file: `{"ref", "text"}` or `{"ref", "body_b64"}`."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._offsets: dict[str, int] | None = None

    def _scan(self) -> dict[str, int]:
        """Where each reference's line starts. The last line for a ref wins."""
        offsets: dict[str, int] = {}
        if self.path.exists():
            with self.path.open("rb") as handle:
                start = 0
                for raw in handle:
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        row = None
                    if isinstance(row, dict):
                        ref = row.get("ref")  # type: ignore[misc]
                        if isinstance(ref, str):
                            offsets[ref] = start
                    start += len(raw)
        return offsets

    def _known(self) -> dict[str, int]:
        if self._offsets is None:
            self._offsets = self._scan()
        return self._offsets

    def put(self, record: Fetched) -> str | None:
        if not storable(record):
            return None
        ref = _ref_for(record.body)
        if ref in self._known():
            return ref
        row: dict[str, object] = {"ref": ref}
        try:
            row["text"] = record.body.decode("utf-8")
        except UnicodeDecodeError:
            row["body_b64"] = base64.b64encode(record.body).decode("ascii")
        known = self._known()
        known[ref] = _jsonl.append(self.path, row)
        return ref

    def get(self, ref: str) -> bytes:
        """The body for `ref`, read from its own line, not the whole file."""
        offset = self._known().get(ref)
        if offset is None:
            raise KeyError(ref)
        with self.path.open("rb") as handle:
            handle.seek(offset)
            row = json.loads(handle.readline())
        text, packed = row.get("text"), row.get("body_b64")
        if isinstance(text, str):
            return text.encode("utf-8")
        if isinstance(packed, str):
            return base64.b64decode(packed)
        raise KeyError(ref)


_FETCHED_FIELDS = tuple(
    field.name
    for field in dataclasses.fields(Fetched)
    if field.name not in ("body", "headers")
)
_RESERVED = frozenset(_FETCHED_FIELDS) | {"key", "body_ref", "stored_sha256"}


class Index:
    """An append-only JSONL index of fetches, the latest line per key winning.

    A line is the `Fetched` fields without `body`, plus `key` (the caller's: a
    cite key, an id, a URL), `body_ref`, and the caller's `extra` fields. A
    line is never rewritten, and a torn last line is healed before the next
    append.

    With `redact`, the body goes through `redact(body, content_type)` before
    `bodies.put`, and the line carries `stored_sha256` beside `sha256`, so the
    raw hash still describes what the server sent.
    """

    def __init__(
        self,
        path: Path,
        bodies: BodyStore | None,
        *,
        redact: Callable[[bytes, str], bytes] | None = None,
    ) -> None:
        self.path = path
        self.bodies = bodies
        self.redact = redact
        self._latest: dict[str, dict[str, object]] | None = None

    def _lines(self) -> dict[str, dict[str, object]]:
        if self._latest is None:
            self._latest = {}
            for row in _jsonl.read(self.path):
                key = row.get("key")
                if isinstance(key, str):
                    self._latest[key] = row
        return self._latest

    def add(self, key: str, fetched: Fetched, **extra: object) -> dict[str, object]:
        """Keep the body, append one line, and return the line."""
        clash = _RESERVED & extra.keys()
        if clash:
            raise ValueError(f"extra fields clash with index fields: {sorted(clash)}")
        stored = fetched
        if self.redact is not None and storable(fetched):
            content_type = fetched.content_type or ""
            stored = dataclasses.replace(
                fetched, body=self.redact(fetched.body, content_type)
            )
        ref = self.bodies.put(stored) if self.bodies is not None else None
        line: dict[str, object] = {"key": key}
        for name in _FETCHED_FIELDS:
            value = getattr(fetched, name)
            line[name] = list(value) if isinstance(value, tuple) else value
        line["body_ref"] = ref
        if self.redact is not None:
            line["stored_sha256"] = (
                hashlib.sha256(stored.body).hexdigest() if ref is not None else None
            )
        line.update(extra)
        _jsonl.append(self.path, line)
        self._lines()[key] = line
        return line

    def latest(self, key: str) -> dict[str, object] | None:
        """The newest line for `key`, or None."""
        return self._lines().get(key)

    def pending(
        self, keys: Iterable[str], *, retry: Iterable[Outcome] = ()
    ) -> list[str]:
        """The keys with no line yet, plus those whose latest outcome is in `retry`."""
        again = set(retry)
        lines = self._lines()
        return [
            key
            for key in keys
            if key not in lines or lines[key].get("outcome") in again
        ]
