"""Tests for pagekeep.store."""

import dataclasses
import hashlib
import json
from pathlib import Path

import pytest

from pagekeep import Fetched, Outcome, _jsonl
from pagekeep.store import (
    BodyStore,
    FileBodies,
    Index,
    JsonlBodies,
    storable,
    suffix_for,
)

PDF = b"%PDF-1.7 synthetic"


def make(
    body: bytes = PDF,
    *,
    outcome: Outcome = "ok",
    content_type: str | None = "application/pdf",
    url: str = "https://example.org/a.pdf",
) -> Fetched:
    return Fetched(
        requested_url=url,
        final_url=url,
        redirects=("https://example.org/hop",),
        status=200,
        outcome=outcome,
        content_type=content_type,
        fetched_at="2026-01-05T12:00:00-08:00",
        elapsed_ms=12,
        attempts=1,
        bytes=len(body),
        sha256=hashlib.sha256(body).hexdigest(),
        truncated=False,
        error=None,
        body=body,
    )


@pytest.mark.parametrize(
    ("body", "content_type", "suffix"),
    [
        (b"%PDF-1.4", "text/html", ".pdf"),
        (b"PK\x03\x04rest", "application/zip", ".docx"),
        (b"<html>", "text/html; charset=utf-8", ".html"),
        (b"hi", "text/plain", ".txt"),
        (b"{}", "application/json", ".json"),
        (b"\x00", None, ".bin"),
        (b"\x00", "application/x-unknown", ".bin"),
    ],
)
def test_suffix_comes_from_the_bytes_first(
    body: bytes, content_type: str | None, suffix: str
) -> None:
    assert suffix_for(body, content_type) == suffix


def test_storable() -> None:
    assert storable(make())
    assert storable(make(outcome="moved"))
    for outcome in ("blocked", "missing", "not-a-document", "failed", "refused"):
        assert not storable(make(outcome=outcome))  # type: ignore[arg-type]
    assert not storable(make(b""))


def test_file_bodies_roundtrip_and_naming(tmp_path: Path) -> None:
    bodies = FileBodies(tmp_path / "bodies")
    ref = bodies.put(make())
    assert ref == hashlib.sha256(PDF).hexdigest()[:16] + ".pdf"
    assert (tmp_path / "bodies" / ref).read_bytes() == PDF
    assert bodies.get(ref) == PDF
    assert list((tmp_path / "bodies").iterdir()) == [tmp_path / "bodies" / ref]


def test_file_bodies_do_not_rewrite_the_same_content(tmp_path: Path) -> None:
    bodies = FileBodies(tmp_path)
    ref = bodies.put(make())
    assert ref is not None
    before = (tmp_path / ref).stat().st_mtime_ns
    assert bodies.put(make(url="https://example.org/other.pdf")) == ref
    assert (tmp_path / ref).stat().st_mtime_ns == before
    assert len(list(tmp_path.iterdir())) == 1


def test_file_bodies_skip_what_is_not_a_document(tmp_path: Path) -> None:
    bodies = FileBodies(tmp_path / "bodies")
    assert bodies.put(make(b"<html>", outcome="not-a-document")) is None
    assert not (tmp_path / "bodies").exists()


@pytest.mark.parametrize("ref", ["", "..", "../x", "a/b"])
def test_file_bodies_refuse_paths_as_refs(tmp_path: Path, ref: str) -> None:
    with pytest.raises(ValueError):
        FileBodies(tmp_path).get(ref)


def test_jsonl_bodies_text_and_binary(tmp_path: Path) -> None:
    bodies = JsonlBodies(tmp_path / "bodies.jsonl")
    text_ref = bodies.put(make(b"plain text", content_type="text/plain"))
    bin_ref = bodies.put(make(b"%PDF\xff\xfe\x00"))
    assert text_ref and bin_ref
    rows = list(_jsonl.read(tmp_path / "bodies.jsonl"))
    assert rows[0] == {"ref": text_ref, "text": "plain text"}
    assert set(rows[1]) == {"ref", "body_b64"}
    assert bodies.get(text_ref) == b"plain text"
    assert bodies.get(bin_ref) == b"%PDF\xff\xfe\x00"


def test_jsonl_bodies_dedupe_across_instances(tmp_path: Path) -> None:
    path = tmp_path / "bodies.jsonl"
    first = JsonlBodies(path).put(make())
    again = JsonlBodies(path)
    assert again.put(make()) == first
    assert again.put(make()) == first
    assert len(path.read_text().splitlines()) == 1


def test_jsonl_bodies_skip_and_missing(tmp_path: Path) -> None:
    bodies = JsonlBodies(tmp_path / "bodies.jsonl")
    assert bodies.put(make(outcome="missing")) is None
    with pytest.raises(KeyError):
        bodies.get("nope")


def test_stores_satisfy_the_protocol(tmp_path: Path) -> None:
    stores: list[BodyStore] = [FileBodies(tmp_path), JsonlBodies(tmp_path / "b.jsonl")]
    assert len(stores) == 2


def test_index_line_shape(tmp_path: Path) -> None:
    index = Index(tmp_path / "index.jsonl", FileBodies(tmp_path / "bodies"))
    line = index.add("smith2026", make(), note="first try")
    assert line["key"] == "smith2026"
    assert line["outcome"] == "ok"
    assert line["redirects"] == ["https://example.org/hop"]
    assert line["body_ref"] == hashlib.sha256(PDF).hexdigest()[:16] + ".pdf"
    assert line["note"] == "first try"
    assert "body" not in line
    assert "stored_sha256" not in line
    (row,) = _jsonl.read(tmp_path / "index.jsonl")
    assert row == line
    assert index.latest("smith2026") == line


def test_index_without_bodies(tmp_path: Path) -> None:
    index = Index(tmp_path / "index.jsonl", None)
    assert index.add("k", make())["body_ref"] is None


def test_index_not_a_document_has_no_body_ref(tmp_path: Path) -> None:
    index = Index(tmp_path / "index.jsonl", FileBodies(tmp_path / "bodies"))
    line = index.add("k", make(b"<html>", outcome="not-a-document"))
    assert line["body_ref"] is None


def test_extra_cannot_overwrite_index_fields(tmp_path: Path) -> None:
    index = Index(tmp_path / "index.jsonl", None)
    with pytest.raises(ValueError):
        index.add("k", make(), outcome="ok")
    with pytest.raises(ValueError):
        index.add("k", make(), body_ref="x")


def test_latest_line_wins_and_file_is_append_only(tmp_path: Path) -> None:
    path = tmp_path / "index.jsonl"
    index = Index(path, None)
    index.add("k", make(outcome="blocked"))
    index.add("k", make())
    assert len(path.read_text().splitlines()) == 2
    latest = Index(path, None).latest("k")
    assert latest is not None and latest["outcome"] == "ok"
    assert index.latest("absent") is None


def test_pending_skips_done_keys_and_retries_asked_outcomes(tmp_path: Path) -> None:
    index = Index(tmp_path / "index.jsonl", None)
    index.add("done", make())
    index.add("blocked", make(outcome="blocked"))
    index.add("failed", make(outcome="failed"))
    keys = ["done", "blocked", "failed", "new"]
    assert index.pending(keys) == ["new"]
    assert index.pending(keys, retry=["blocked"]) == ["blocked", "new"]
    assert index.pending(keys, retry=("blocked", "failed")) == [
        "blocked",
        "failed",
        "new",
    ]
    assert Index(tmp_path / "index.jsonl", None).pending(keys) == ["new"]


def test_torn_last_line_is_healed(tmp_path: Path) -> None:
    path = tmp_path / "index.jsonl"
    index = Index(path, None)
    index.add("a", make())
    with path.open("a") as handle:
        handle.write('{"key": "b", "outcome": "o')
    reopened = Index(path, None)
    assert reopened.latest("b") is None
    reopened.add("c", make())
    lines = path.read_text().splitlines()
    assert len(lines) == 3
    assert json.loads(lines[2])["key"] == "c"
    assert Index(path, None).latest("c") is not None


def test_redaction_runs_before_put_and_adds_stored_sha256(tmp_path: Path) -> None:
    seen: list[tuple[bytes, str]] = []

    def redact(body: bytes, content_type: str) -> bytes:
        seen.append((body, content_type))
        return body.replace(b"synthetic", b"[redacted]")

    bodies = FileBodies(tmp_path / "bodies")
    index = Index(tmp_path / "index.jsonl", bodies, redact=redact)
    line = index.add("k", make())
    kept = b"%PDF-1.7 [redacted]"
    assert seen == [(PDF, "application/pdf")]
    assert line["sha256"] == hashlib.sha256(PDF).hexdigest()
    assert line["stored_sha256"] == hashlib.sha256(kept).hexdigest()
    ref = line["body_ref"]
    assert isinstance(ref, str)
    assert bodies.get(ref) == kept


def test_redaction_skips_what_is_not_stored(tmp_path: Path) -> None:
    def redact(body: bytes, content_type: str) -> bytes:
        raise AssertionError("not called")

    index = Index(tmp_path / "index.jsonl", None, redact=redact)
    line = index.add("k", make(outcome="missing"))
    assert line["stored_sha256"] is None


def test_jsonl_bodies_get_reads_one_line_not_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "bodies.jsonl"
    bodies = JsonlBodies(path)
    refs = [
        bodies.put(make(f"body {n}".encode(), content_type="text/plain"))
        for n in range(5)
    ]
    scans: list[int] = []
    real = JsonlBodies._scan

    def counting(self: JsonlBodies) -> dict[str, int]:
        scans.append(1)
        return real(self)

    monkeypatch.setattr(JsonlBodies, "_scan", counting)
    assert [bodies.get(ref or "") for ref in refs] == [
        f"body {n}".encode() for n in range(5)
    ]
    assert scans == []  # every put recorded where its own line starts
    fresh = JsonlBodies(path)
    assert fresh.get(refs[3] or "") == b"body 3"
    assert fresh.get(refs[0] or "") == b"body 0"
    assert scans == [1]


def test_jsonl_bodies_find_a_line_written_after_a_torn_one(tmp_path: Path) -> None:
    path = tmp_path / "bodies.jsonl"
    bodies = JsonlBodies(path)
    first = bodies.put(make(b"first", content_type="text/plain"))
    with path.open("ab") as handle:
        handle.write(b'{"ref": "torn", "te')  # a write cut off mid-line
    second = bodies.put(make(b"second", content_type="text/plain"))
    assert bodies.get(second or "") == b"second"
    assert bodies.get(first or "") == b"first"
    assert JsonlBodies(path).get(second or "") == b"second"
    with pytest.raises(KeyError):
        bodies.get("torn")


def test_the_same_bytes_under_two_content_types_get_two_names() -> None:
    assert suffix_for(b"hi", "text/plain") == ".txt"
    assert suffix_for(b"hi", "application/octet-stream") == ".bin"
    assert suffix_for(b"hi", "TEXT/Plain; charset=utf-8") == ".txt"


def test_the_index_does_not_store_response_headers(tmp_path: Path) -> None:
    index = Index(tmp_path / "index.jsonl", FileBodies(tmp_path / "bodies"))
    line = index.add("k", dataclasses.replace(make(), headers={"set-cookie": "a=b"}))
    assert "headers" not in line
