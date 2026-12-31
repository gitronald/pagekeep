"""When to ask again: the retry policy, backoff, and Retry-After."""

import math
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime

_NEVER_RETRIED = frozenset({401, 403})
_MAX_EXPONENT = 60  # keeps the doubling inside a float


@dataclass(frozen=True)
class RetryPolicy:
    """Which failures are worth another try, and how long to wait."""

    statuses: frozenset[int] = frozenset({429, 503})
    connection_errors: bool = True
    max_retries: int = 3
    backoff_base: float = 2.0  # base * 2**attempt, plus up to half a step of jitter
    max_wait: float = 60.0  # caps backoff and Retry-After alike

    def __post_init__(self) -> None:
        refused = self.statuses & _NEVER_RETRIED
        if refused:
            raise ValueError(
                f"statuses {sorted(refused)} are refusals and are never retried"
            )
        if self.max_retries < 0:
            raise ValueError("max_retries must be 0 or more")
        for name, value in (
            ("backoff_base", self.backoff_base),
            ("max_wait", self.max_wait),
        ):
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite number >= 0, got {value!r}")

    def backoff(self, attempt: int, rand: Callable[[], float] = random.random) -> float:
        """Seconds to wait before retry number `attempt` (0 for the first)."""
        step = self.backoff_base * 2 ** min(attempt, _MAX_EXPONENT)
        return min(self.max_wait, step + rand() * step / 2)


NO_RETRY = RetryPolicy(statuses=frozenset(), connection_errors=False, max_retries=0)


def retry_after_seconds(value: str | None, now: float | None = None) -> float | None:
    """Parse a Retry-After header, as a number of seconds or an HTTP date.

    Returns seconds to wait (never negative), or None when the header is absent
    or cannot be read. A date is measured from `now`, a time in seconds since
    the epoch (default `time.time()`), and a date with no zone is read as UTC.
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        pass
    else:
        return max(0.0, seconds) if math.isfinite(seconds) else None
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    current = time.time() if now is None else now
    return max(0.0, when.timestamp() - current)
