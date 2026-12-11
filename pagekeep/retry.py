"""When to ask again: the retry policy, backoff, and Retry-After."""

import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

_DIGITS = re.compile(r"\d+")
_NEVER_RETRIED = frozenset({401, 403})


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
        if self.backoff_base < 0 or self.max_wait < 0:
            raise ValueError("backoff_base and max_wait must be 0 or more")

    def backoff(self, attempt: int, rand: Callable[[], float] = random.random) -> float:
        """Seconds to wait before retry number `attempt` (0 for the first)."""
        step = self.backoff_base * 2**attempt
        return min(self.max_wait, step + rand() * step / 2)


NO_RETRY = RetryPolicy(statuses=frozenset(), connection_errors=False, max_retries=0)


def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None:
    """Parse a Retry-After header, as whole seconds or an HTTP date.

    Returns seconds to wait (never negative), or None when the header is absent
    or cannot be read. `now` is only used for the date form.
    """
    if value is None:
        return None
    text = value.strip()
    if _DIGITS.fullmatch(text):
        return float(text)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    current = now if now is not None else datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return max(0.0, (when - current).total_seconds())
