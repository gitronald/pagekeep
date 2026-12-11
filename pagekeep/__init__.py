"""pagekeep: fetch a page or document politely, record it, and keep the body."""

from pagekeep.client import Client
from pagekeep.download import DownloadError, HashMismatch
from pagekeep.events import EventLog
from pagekeep.fetch import Fetched, Outcome
from pagekeep.pace import Pacer, PacerLike
from pagekeep.retry import NO_RETRY, RetryPolicy, retry_after_seconds
from pagekeep.stop import StopAfter
from pagekeep.store import BodyStore, FileBodies, Index, JsonlBodies

__all__ = [
    "NO_RETRY",
    "BodyStore",
    "Client",
    "DownloadError",
    "EventLog",
    "Fetched",
    "FileBodies",
    "HashMismatch",
    "Index",
    "JsonlBodies",
    "Outcome",
    "Pacer",
    "PacerLike",
    "RetryPolicy",
    "StopAfter",
    "retry_after_seconds",
]
