"""Tests for pagekeep."""

from importlib import metadata

import pytest
from typer.testing import CliRunner

from pagekeep.cli import app

runner = CliRunner()


def test_hello() -> None:
    result = runner.invoke(app, ["hello"])
    assert result.exit_code == 0
    assert "Hello from pagekeep!" in result.output


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_version_flag(flag: str) -> None:
    result = runner.invoke(app, [flag])
    assert result.exit_code == 0
    assert result.output == f"pagekeep {metadata.version('pagekeep')}\n"


def test_version_flag_is_eager() -> None:
    result = runner.invoke(app, ["--version", "no-such-command"])
    assert result.exit_code == 0
    assert result.output.startswith("pagekeep ")
