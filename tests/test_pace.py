"""Tests for pagekeep.pace."""

from pathlib import Path

import pytest

from pagekeep.events import EventLog
from pagekeep.pace import Pacer, PacerLike


class Fake:
    """A clock whose sleep moves it."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def wall(self) -> float:
        return 1_800_000_000.0 + self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def make(fake: Fake, **kwargs: object) -> Pacer:
    return Pacer(
        clock=fake.clock,
        wall=fake.wall,
        sleep=fake.sleep,
        rand=lambda: 1.0,
        **kwargs,  # type: ignore[arg-type]
    )


def test_first_request_does_not_wait() -> None:
    fake = Fake()
    assert make(fake).wait("example.org") == 0.0
    assert fake.slept == []


def test_global_gap_between_hosts() -> None:
    fake = Fake()
    pacer = make(fake, host_gap=10.0, global_gap=2.0, jitter=0.5)
    pacer.wait("example.org")
    slept = pacer.wait("example.com")
    assert slept == 2.5
    assert fake.slept == [2.5]


def test_host_gap_for_the_same_host() -> None:
    fake = Fake()
    pacer = make(fake, host_gap=10.0, global_gap=2.0, jitter=0.5)
    pacer.wait("example.org")
    assert pacer.wait("EXAMPLE.org") == 10.5


def test_no_sleep_once_the_gap_has_passed() -> None:
    fake = Fake()
    pacer = make(fake, host_gap=10.0, global_gap=2.0)
    pacer.wait("example.org")
    fake.now += 11
    assert pacer.wait("example.org") == 0.0


def test_note_counts_as_a_request() -> None:
    fake = Fake()
    pacer = make(fake, host_gap=10.0, global_gap=2.0, jitter=0.0)
    pacer.note("example.net")
    assert pacer.wait("example.net") == 10.0


def test_log_seeds_the_pace_of_a_new_run(tmp_path: Path) -> None:
    fake = Fake()
    log = EventLog(tmp_path / "e.jsonl", run_id="r", script="s", wall=fake.wall)
    log("request", host="example.org")
    fake.now += 4
    pacer = make(fake, host_gap=10.0, global_gap=2.0, jitter=0.0, events=log)
    assert pacer.wait("example.org") == 6.0
    fake.now += 100
    log("request", host="example.com")
    fresh = make(fake, host_gap=10.0, global_gap=2.0, jitter=0.0, events=log)
    assert fresh.wait("example.org") == 2.0


def test_empty_log_seeds_nothing(tmp_path: Path) -> None:
    fake = Fake()
    log = EventLog(tmp_path / "e.jsonl", run_id="r", script="s", wall=fake.wall)
    assert make(fake, events=log).wait("example.org") == 0.0


def test_pacer_satisfies_the_protocol() -> None:
    pacer: PacerLike = Pacer()
    assert pacer.wait("example.org") == 0.0


def test_the_log_is_read_once_however_many_hosts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = Fake()
    log = EventLog(tmp_path / "e.jsonl", run_id="r", script="s", wall=fake.wall)
    for host in ("a.example.org", "b.example.org", "c.example.org"):
        log("request", host=host)
    reads: list[int] = []
    real = EventLog.last_requests

    def counting(self: EventLog) -> tuple[float | None, dict[str, float]]:
        reads.append(1)
        return real(self)

    monkeypatch.setattr(EventLog, "last_requests", counting)
    fake.now += 4
    pacer = make(fake, host_gap=10.0, global_gap=0.0, jitter=0.0, events=log)
    assert pacer.wait("a.example.org") == 6.0
    assert pacer.wait("B.example.org") == 0.0  # 6 s slept, so 10 s since the log
    assert pacer.wait("new.example.org") == 0.0
    assert reads == [1]
