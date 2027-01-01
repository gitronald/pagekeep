"""pagekeep: fetch a page or document politely, record it, and keep the body.

Everything public is imported from here: `from pagekeep import fetch`.
"""

from pagekeep._download import DownloadError, HashMismatch, download
from pagekeep._fetch import (
    Expect,
    Fetched,
    Outcome,
    SameSite,
    clear_robots_cache,
    fetch,
    same_host,
)
from pagekeep.client import Client
from pagekeep.events import EventLog
from pagekeep.pace import Pacer, PacerLike
from pagekeep.retry import NO_RETRY, RetryPolicy, retry_after_seconds
from pagekeep.stop import StopAfter
from pagekeep.store import BodyStore, FileBodies, Index, JsonlBodies
from pagekeep.transport import (
    Refused,
    Transport,
    TransportRequest,
    TransportResponse,
    check_url,
)

__all__ = [
    "NO_RETRY",
    "BodyStore",
    "Client",
    "DownloadError",
    "EventLog",
    "Expect",
    "Fetched",
    "FileBodies",
    "HashMismatch",
    "Index",
    "JsonlBodies",
    "Outcome",
    "Pacer",
    "PacerLike",
    "Refused",
    "RetryPolicy",
    "SameSite",
    "StopAfter",
    "Transport",
    "TransportRequest",
    "TransportResponse",
    "check_url",
    "clear_robots_cache",
    "download",
    "fetch",
    "retry_after_seconds",
    "same_host",
]
