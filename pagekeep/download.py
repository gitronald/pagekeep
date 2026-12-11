"""A pinned file: streamed to disk, checked against a hash, then renamed into place."""

import hashlib
from pathlib import Path
from urllib.error import HTTPError

from pagekeep.client import Client
from pagekeep.transport import check_url, open_url

_CHUNK = 64 * 1024


class DownloadError(Exception):
    """The download did not produce the pinned file."""


class HashMismatch(DownloadError):
    """The bytes received do not match the pinned hash."""


def download(
    url: str,
    dest: Path,
    *,
    sha256: str,
    client: Client,
    timeout: float = 60.0,
    max_redirects: int = 10,
) -> Path:
    """Fetch `url` to `dest`, only if its SHA-256 equals `sha256`.

    The bytes stream to `<dest>.part`, are hashed on the way, and the file is
    renamed into place after the check. On any failure the `.part` file is
    removed and `dest` is left as it was. The URL passes the same address
    guard as `fetch`, on every redirect (`Refused` is raised when it fails).
    A non-2xx status raises `DownloadError`.
    """
    expected = sha256.strip().lower()
    if len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected):
        raise ValueError("sha256 must be 64 hex characters")
    check_url(url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".part")
    digest = hashlib.sha256()
    try:
        response = open_url(
            url,
            headers={"User-Agent": client.user_agent, "Accept": "*/*"},
            timeout=timeout,
            max_redirects=max_redirects,
            guard=check_url,
            redirects=[],
        )
        with response, partial.open("wb") as out:
            status = (
                response.code if isinstance(response, HTTPError) else response.status
            )
            if not 200 <= status < 300:
                raise DownloadError(f"{url} answered {status}")
            while chunk := response.read(_CHUNK):
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != expected:
            raise HashMismatch(
                f"{url} has sha256 {digest.hexdigest()}, expected {expected}"
            )
        partial.replace(dest)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return dest
