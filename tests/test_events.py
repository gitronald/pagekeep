"""Tests for pagekeep.events."""

import json
from pathlib import Path

import pytest

from pagekeep import _jsonl
from pagekeep.events import EventLog, redact_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.org/a/b?token=abc#frag", "https://example.org/a/b"),
        ("https://user:pw@example.org:8443/x", "https://example.org:8443/x"),
        ("http://example.org", "http://example.org"),
        ("http://[2001:db8::1]/p?q=1", "http://[2001:db8::1]/p"),
        ("http://example.org:99999/p?q=1", "http://example.org:99999/p"),
    ],
)
def test_redact_url(url: str, expected: str) -> None:
    assert redact_url(url) == expected


def make_log(tmp_path: Path, clock: list[float]) -> EventLog:
    return EventLog(
        tmp_path / "events.jsonl",
        run_id="run-1",
        script="demo",
        wall=lambda: clock[0],
    )


def rows(log: EventLog) -> list[dict[str, object]]:
    return list(_jsonl.read(log.path))


def test_line_carries_ts_run_id_and_script(tmp_path: Path) -> None:
    log = make_log(tmp_path, [1_800_000_000.0])
    log("run_start", n=2)
    (row,) = rows(log)
    assert row["event"] == "run_start"
    assert row["run_id"] == "run-1"
    assert row["script"] == "demo"
    assert row["n"] == 2
    assert isinstance(row["ts"], str) and "T" in row["ts"]


def test_urls_are_redacted_at_write(tmp_path: Path) -> None:
    log = make_log(tmp_path, [1_800_000_000.0])
    log(
        "request",
        url="https://example.org/p?api_key=SECRET",
        error="URLError: failed https://example.org/q?token=SECRET2 twice",
        hops=["https://example.org/r?k=SECRET3"],
        nested={"u": "https://example.org/s?k=SECRET4"},
    )
    text = log.path.read_text()
    assert "SECRET" not in text
    (row,) = rows(log)
    assert row["url"] == "https://example.org/p"
    assert row["hops"] == ["https://example.org/r"]
    assert row["nested"] == {"u": "https://example.org/s"}


def test_last_request_at_by_host_and_overall(tmp_path: Path) -> None:
    clock = [1_800_000_000.0]
    log = make_log(tmp_path, clock)
    assert log.last_request_at() is None
    log("request", host="example.org")
    clock[0] += 30
    log("request", host="example.com")
    clock[0] += 30
    log("retry", host="example.org")
    assert log.last_request_at("example.org") == pytest.approx(1_800_000_000.0, abs=1)
    assert log.last_request_at("EXAMPLE.com") == pytest.approx(1_800_000_030.0, abs=1)
    assert log.last_request_at() == pytest.approx(1_800_000_030.0, abs=1)
    assert log.last_request_at("example.net") is None


def test_torn_last_line_is_survived_and_healed(tmp_path: Path) -> None:
    clock = [1_800_000_000.0]
    log = make_log(tmp_path, clock)
    log("request", host="example.org")
    with log.path.open("a") as handle:
        handle.write('{"event": "request", "host": "exam')
    assert log.last_request_at("example.org") is not None
    clock[0] += 10
    log("request", host="example.org")
    lines = log.path.read_text().splitlines()
    assert len(lines) == 3
    assert json.loads(lines[2])["event"] == "request"
    assert log.last_request_at("example.org") == pytest.approx(1_800_000_010.0, abs=1)


def test_bad_timestamps_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_text(
        '{"event": "request", "host": "example.org", "ts": "nope"}\n'
        '{"event": "request", "host": "example.org"}\n'
        "[1, 2]\n"
    )
    log = EventLog(path, run_id="r", script="s")
    assert log.last_request_at("example.org") is None


def test_creates_parent_directory(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "deep" / "e.jsonl", run_id="r", script="s")
    log("run_end")
    assert log.path.exists()


@pytest.mark.parametrize(
    "url",
    [
        "HTTPS://example.org/p?token=SECRET",
        "Http://Example.org/p?token=SECRET",
        "http://[2001:db8::1]/p?token=SECRET",
        "https://example.org/p?a[]=1&token=SECRET",
        "https://example.org/p?q=(a)&token=SECRET",
    ],
)
def test_no_query_survives_in_the_log(tmp_path: Path, url: str) -> None:
    log = make_log(tmp_path, [1_800_000_000.0])
    log("request", url=url, error=f"failed for {url} twice")
    text = log.path.read_text()
    assert "SECRET" not in text
    assert "token" not in text


def test_last_requests_is_one_pass_over_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1_800_000_000.0]
    log = make_log(tmp_path, clock)
    log("request", host="Example.org")
    clock[0] += 30
    log("request", host="example.com")
    reads: list[Path] = []
    real = _jsonl.read

    def counting(path: Path):  # noqa: ANN202
        reads.append(path)
        return real(path)

    monkeypatch.setattr(_jsonl, "read", counting)
    latest, by_host = log.last_requests()
    assert latest == pytest.approx(1_800_000_030.0, abs=1)
    assert set(by_host) == {"example.org", "example.com"}
    assert len(reads) == 1
