"""Tests for pagekeep.retry."""

from datetime import UTC, datetime
from email.utils import formatdate

import pytest

from pagekeep.retry import NO_RETRY, RetryPolicy, retry_after_seconds

NOW = datetime(2026, 1, 5, 12, 0, 0, tzinfo=UTC).timestamp()


def test_defaults() -> None:
    policy = RetryPolicy()
    assert policy.statuses == {429, 503}
    assert policy.connection_errors
    assert policy.max_retries == 3


def test_no_retry() -> None:
    assert NO_RETRY.max_retries == 0
    assert not NO_RETRY.statuses
    assert not NO_RETRY.connection_errors


@pytest.mark.parametrize("status", [401, 403])
def test_refusal_statuses_raise(status: int) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(statuses=frozenset({429, status}))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_retries": -1},
        {"backoff_base": -1.0},
        {"max_wait": -1.0},
        {"backoff_base": float("nan")},
        {"max_wait": float("inf")},
    ],
)
def test_negative_values_raise(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)  # type: ignore[arg-type]


def test_backoff_doubles_with_jitter_up_to_half_a_step() -> None:
    policy = RetryPolicy(backoff_base=2.0, max_wait=1000.0)
    assert policy.backoff(0, rand=lambda: 0.0) == 2.0
    assert policy.backoff(1, rand=lambda: 0.0) == 4.0
    assert policy.backoff(2, rand=lambda: 0.0) == 8.0
    assert policy.backoff(2, rand=lambda: 1.0) == 12.0


def test_backoff_is_capped() -> None:
    policy = RetryPolicy(backoff_base=2.0, max_wait=5.0)
    assert policy.backoff(10, rand=lambda: 1.0) == 5.0


def test_backoff_survives_a_huge_attempt_number() -> None:
    policy = RetryPolicy(backoff_base=2.0, max_wait=30.0)
    assert policy.backoff(5000, rand=lambda: 1.0) == 30.0


def test_default_rand_stays_in_range() -> None:
    policy = RetryPolicy(backoff_base=2.0)
    for _ in range(20):
        assert 2.0 <= policy.backoff(0) <= 3.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        ("0", 0.0),
        ("120", 120.0),
        (" 7 ", 7.0),
        ("1.5", 1.5),
        ("-5", 0.0),
        ("soon", None),
        ("nan", None),
        ("inf", None),
    ],
)
def test_retry_after_numbers(value: str | None, expected: float | None) -> None:
    assert retry_after_seconds(value, NOW) == expected


def test_retry_after_http_date() -> None:
    assert retry_after_seconds(formatdate(NOW + 90, usegmt=True), NOW) == 90.0


def test_retry_after_past_date_is_zero() -> None:
    assert retry_after_seconds(formatdate(NOW - 3600, usegmt=True), NOW) == 0.0


def test_retry_after_date_with_no_zone_is_read_as_utc() -> None:
    when = formatdate(NOW + 90, usegmt=False)
    assert when.endswith("-0000")
    assert retry_after_seconds(when, NOW) == 90.0


def test_retry_after_date_without_now_uses_the_clock() -> None:
    assert retry_after_seconds("Mon, 05 Jan 2099 12:00:00 GMT") is not None
