"""Tests for pagekeep.stop."""

import pytest

from pagekeep.fetch import Fetched, Outcome
from pagekeep.stop import StopAfter


def seen(outcome: Outcome) -> Fetched:
    return Fetched(
        requested_url="https://example.org/a",
        final_url=None,
        redirects=(),
        status=None,
        outcome=outcome,
        content_type=None,
        fetched_at="2026-01-05T12:00:00-08:00",
        elapsed_ms=0,
        attempts=1,
        bytes=None,
        sha256=None,
        truncated=False,
        error=None,
    )


def test_stops_after_n_in_a_row() -> None:
    stop = StopAfter(3)
    assert stop.see(seen("blocked")) is None
    assert stop.see(seen("failed")) is None
    reason = stop.see(seen("blocked"))
    assert reason is not None
    assert "3" in reason and "example.org" in reason and "blocked" in reason


def test_other_outcome_resets_the_count() -> None:
    stop = StopAfter(2)
    assert stop.see(seen("blocked")) is None
    assert stop.see(seen("ok")) is None
    assert stop.see(seen("blocked")) is None
    assert stop.see(seen("blocked")) is not None


def test_custom_outcomes() -> None:
    stop = StopAfter(1, outcomes=["missing"])
    assert stop.see(seen("blocked")) is None
    assert stop.see(seen("missing")) is not None


def test_keeps_reporting_while_the_run_continues() -> None:
    stop = StopAfter(1)
    assert stop.see(seen("failed")) is not None
    assert stop.see(seen("failed")) is not None


def test_n_must_be_positive() -> None:
    with pytest.raises(ValueError):
        StopAfter(0)
