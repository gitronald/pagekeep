"""Tests for pagekeep.download, against the local server."""

import hashlib
from pathlib import Path

import pytest

from pagekeep.client import Client
from pagekeep.download import DownloadError, HashMismatch, download
from pagekeep.transport import Refused

CLIENT = Client(name="mytool", version="1.0")
CONTENT = b"pinned contents"
GOOD = hashlib.sha256(CONTENT).hexdigest()


def test_download_checks_and_renames(
    allow_loopback: None, server: str, tmp_path: Path
) -> None:
    dest = tmp_path / "out" / "file.bin"
    assert download(f"{server}/file.bin", dest, sha256=GOOD, client=CLIENT) == dest
    assert dest.read_bytes() == CONTENT
    assert list(dest.parent.iterdir()) == [dest]


def test_hash_is_compared_case_insensitively(
    allow_loopback: None, server: str, tmp_path: Path
) -> None:
    dest = tmp_path / "file.bin"
    download(f"{server}/file.bin", dest, sha256=GOOD.upper(), client=CLIENT)
    assert dest.exists()


def test_mismatch_leaves_nothing_behind(
    allow_loopback: None, server: str, tmp_path: Path
) -> None:
    dest = tmp_path / "file.bin"
    with pytest.raises(HashMismatch):
        download(f"{server}/file.bin", dest, sha256="0" * 64, client=CLIENT)
    assert list(tmp_path.iterdir()) == []


def test_mismatch_keeps_an_existing_file(
    allow_loopback: None, server: str, tmp_path: Path
) -> None:
    dest = tmp_path / "file.bin"
    dest.write_bytes(b"old")
    with pytest.raises(DownloadError):
        download(f"{server}/file.bin", dest, sha256="0" * 64, client=CLIENT)
    assert dest.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["file.bin"]


def test_error_status_leaves_nothing_behind(
    allow_loopback: None, server: str, tmp_path: Path
) -> None:
    with pytest.raises(DownloadError, match="404"):
        download(f"{server}/missing", tmp_path / "f", sha256=GOOD, client=CLIENT)
    assert list(tmp_path.iterdir()) == []


def test_connection_failure_leaves_nothing_behind(
    allow_loopback: None, tmp_path: Path
) -> None:
    with pytest.raises(OSError):
        download("http://127.0.0.1:1/x", tmp_path / "f", sha256=GOOD, client=CLIENT)
    assert list(tmp_path.iterdir()) == []


def test_private_address_is_refused(server: str, tmp_path: Path) -> None:
    with pytest.raises(Refused):
        download(f"{server}/file.bin", tmp_path / "f", sha256=GOOD, client=CLIENT)
    assert list(tmp_path.iterdir()) == []


def test_redirect_to_a_refused_target_is_refused(
    allow_loopback: None, server: str, tmp_path: Path
) -> None:
    with pytest.raises(Refused):
        download(f"{server}/redir-ftp", tmp_path / "f", sha256=GOOD, client=CLIENT)
    assert list(tmp_path.iterdir()) == []


def test_bad_pin_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        download("https://example.org/f", tmp_path / "f", sha256="abc", client=CLIENT)
