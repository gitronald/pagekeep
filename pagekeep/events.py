"""The request log: one JSON line per event, with URLs redacted at write."""

import re
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from pagekeep import _jsonl

# Brackets and parentheses are part of the match: an IPv6 host has brackets,
# and a query can hold either, so stopping at one would leave the rest of the
# query in the log.
_URL = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


def redact_url(url: str) -> str:
    """Keep scheme, host, port, and path. Drop userinfo, query, and fragment."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return re.split(r"[?#]", url, maxsplit=1)[0]
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}{port}{parts.path}"


def _redact(value: object) -> object:
    if isinstance(value, str):
        return _URL.sub(lambda match: redact_url(match.group(0)), value)
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]  # type: ignore[misc]
    if isinstance(value, dict):
        return {str(k): _redact(v) for k, v in value.items()}  # type: ignore[misc]
    return value


class EventLog:
    """A JSONL log of what a run asked for.

    Events used: `run_start`, `request`, `retry`, `stop`, and `run_end`. Each
    line carries `ts` (ISO 8601 with offset), `run_id`, and `script`. Every
    URL in a field is redacted to scheme, host, and path before it is written,
    since a query string can carry tokens or keys.
    """

    def __init__(
        self,
        path: Path,
        *,
        run_id: str,
        script: str,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.path = path
        self.run_id = run_id
        self.script = script
        self._wall = wall

    def __call__(self, event: str, **fields: object) -> None:
        stamp = datetime.fromtimestamp(self._wall()).astimezone()
        row: dict[str, object] = {
            "ts": stamp.isoformat(timespec="milliseconds"),
            "event": event,
            "run_id": self.run_id,
            "script": self.script,
        }
        for name, value in fields.items():
            row[name] = _redact(value)
        _jsonl.append(self.path, row)

    def last_requests(self) -> tuple[float | None, dict[str, float]]:
        """The latest `request` event overall, and per host, in epoch seconds.

        One pass over the log. Hosts are lower-case. Torn or unreadable lines
        are skipped.
        """
        latest: float | None = None
        by_host: dict[str, float] = {}
        for row in _jsonl.read(self.path):
            if row.get("event") != "request":
                continue
            try:
                when = datetime.fromisoformat(str(row["ts"])).timestamp()
            except (KeyError, ValueError):
                continue
            if latest is None or when > latest:
                latest = when
            host = str(row.get("host", "")).lower()
            if when > by_host.get(host, float("-inf")):
                by_host[host] = when
        return latest, by_host

    def last_request_at(self, host: str | None = None) -> float | None:
        """Epoch seconds of the latest `request` event, for a host or any host."""
        latest, by_host = self.last_requests()
        return by_host.get(host.lower()) if host else latest
