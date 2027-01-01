"""How often to ask: a global gap and a per-host gap, kept across runs."""

import random
import time
from collections.abc import Callable
from typing import Protocol

from pagekeep.events import EventLog


class PacerLike(Protocol):
    """What `fetch` needs from a pacer, so another package can share a pace."""

    def wait(self, host: str) -> float: ...

    def note(self, host: str) -> None: ...


class Pacer:
    """Sleeps so requests keep a gap overall and per host.

    With `events`, the last request in the log seeds the gaps, so a new run
    keeps the pace of the last one. The log is read once, when the pacer is
    made. One process, one thread.
    """

    def __init__(
        self,
        *,
        host_gap: float = 10.0,
        global_gap: float = 2.0,
        jitter: float = 0.5,
        events: EventLog | None = None,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self.host_gap = host_gap
        self.global_gap = global_gap
        self.jitter = jitter
        self._events = events
        self._clock = clock
        self._wall = wall
        self._sleep = sleep
        self._rand = rand
        self._last_host: dict[str, float] = {}
        logged, self._logged_hosts = (
            events.last_requests() if events is not None else (None, {})
        )
        self._last_global: float | None = self._on_clock(logged)

    def _on_clock(self, when: float | None) -> float | None:
        """A log timestamp, as a reading of this pacer's own clock."""
        if when is None:
            return None
        return self._clock() - max(0.0, self._wall() - when)

    def _last_for(self, host: str) -> float | None:
        if host not in self._last_host:
            seeded = self._on_clock(self._logged_hosts.pop(host, None))
            if seeded is not None:
                self._last_host[host] = seeded
        return self._last_host.get(host)

    def wait(self, host: str) -> float:
        """Sleep until `host` may be asked, record the request, return the sleep."""
        host = host.lower()
        now = self._clock()
        due = now
        last_global = self._last_global
        if last_global is not None:
            due = max(due, last_global + self.global_gap)
        last_host = self._last_for(host)
        if last_host is not None:
            due = max(due, last_host + self.host_gap)
        slept = due - now
        if slept > 0:
            slept += self._rand() * self.jitter
            self._sleep(slept)
        else:
            slept = 0.0
        self.note(host)
        return slept

    def note(self, host: str) -> None:
        """Record a request made now, including one made outside `fetch`."""
        now = self._clock()
        self._last_host[host.lower()] = now
        self._last_global = now
