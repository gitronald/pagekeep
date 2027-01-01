"""Append-only JSON Lines files that survive a torn last line."""

import json
from collections.abc import Iterator
from pathlib import Path


def append(path: Path, row: dict[str, object]) -> int:
    """Append one line, first ending a torn last line so the two do not merge.

    Returns the offset in the file where the new line starts.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(row, separators=(",", ":"), ensure_ascii=True) + "\n"
    with path.open("ab") as handle:
        if handle.tell() > 0:
            with path.open("rb") as probe:
                probe.seek(-1, 2)
                if probe.read(1) != b"\n":
                    handle.write(b"\n")
        start = handle.tell()
        handle.write(line.encode("ascii"))
        handle.flush()
    return start


def read(path: Path) -> Iterator[dict[str, object]]:
    """Yield each readable line as a dict, skipping torn or foreign lines."""
    if not path.exists():
        return
    with path.open("rb") as handle:
        for raw in handle:
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row  # type: ignore[misc]
