"""Who is asking: the identity every request carries."""

import re
from dataclasses import dataclass
from importlib import metadata

_NAME = re.compile(r"[A-Za-z0-9._-]+")


def _own_version() -> str:
    try:
        return metadata.version("pagekeep")
    except metadata.PackageNotFoundError:
        return "0+unknown"


def _plain(text: str) -> bool:
    """True for printable ASCII, so a field cannot split a header line."""
    return text.isascii() and text.isprintable()


@dataclass(frozen=True)
class Client:
    """The calling tool, as a server sees it.

    The User-Agent is always built from this record. There is no browser
    preset and no free-form User-Agent parameter: a caller that wants to send
    a browser's string has to subclass and say so in its own code.
    """

    name: str = "pagekeep"
    version: str = _own_version()
    note: str | None = None
    url: str | None = None

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise ValueError(f"client name must match {_NAME.pattern}: {self.name!r}")
        for label, value in (
            ("version", self.version),
            ("note", self.note),
            ("url", self.url),
        ):
            if value is None:
                continue
            if not value or not _plain(value):
                raise ValueError(f"client {label} must be plain printable ASCII")

    @property
    def user_agent(self) -> str:
        """`name/version`, then the note and URL in parentheses when given."""
        base = f"{self.name}/{self.version}"
        parts = [part for part in (self.note, self.url) if part]
        return f"{base} ({'; '.join(parts)})" if parts else base
