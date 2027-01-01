"""When a batch should give up."""

from collections.abc import Iterable
from urllib.parse import urlsplit

from pagekeep._fetch import Fetched, Outcome


class StopAfter:
    """Counts fetches in a row whose outcome is in a set.

    A host that refuses everything for a while should end a run, not be
    retried through. The caller owns the loop and calls `see` after each
    fetch. Any outcome outside the set resets the count. When `see` returns a
    reason, the caller logs a `stop` event and ends the run.
    """

    def __init__(
        self,
        n: int = 3,
        outcomes: Iterable[Outcome] = ("blocked", "failed"),
    ) -> None:
        if n < 1:
            raise ValueError("n must be 1 or more")
        self.n = n
        self.outcomes = frozenset(outcomes)
        self.count = 0

    def see(self, fetched: Fetched) -> str | None:
        """A reason once `n` in a row match, else None."""
        if fetched.outcome not in self.outcomes:
            self.count = 0
            return None
        self.count += 1
        if self.count < self.n:
            return None
        host = urlsplit(fetched.requested_url).hostname or "unknown host"
        names = "/".join(sorted(self.outcomes))
        return (
            f"{self.count} {names} outcomes in a row,"
            f" the last {fetched.outcome} at {host}"
        )
