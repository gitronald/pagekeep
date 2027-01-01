"""Tests for pagekeep.client."""

import pytest

from pagekeep.client import Client


def test_user_agent_bare() -> None:
    assert Client(name="mytool", version="1.4").user_agent == "mytool/1.4"


def test_user_agent_with_note_and_url() -> None:
    client = Client(
        name="mytool",
        version="1.4",
        note="source check",
        url="https://example.org/mytool",
    )
    assert client.user_agent == (
        "mytool/1.4 (source check; https://example.org/mytool)"
    )


def test_user_agent_url_only() -> None:
    client = Client(name="mytool", version="1.4", url="https://example.org/mytool")
    assert client.user_agent == "mytool/1.4 (https://example.org/mytool)"


def test_default_name_is_pagekeep() -> None:
    client = Client()
    assert client.name == "pagekeep"
    assert client.user_agent.startswith("pagekeep/")


@pytest.mark.parametrize("name", ["", "my tool", "my/tool", "tool\r\nX: y", "café"])
def test_bad_name_rejected(name: str) -> None:
    with pytest.raises(ValueError):
        Client(name=name)


@pytest.mark.parametrize("field", ["version", "note", "url"])
def test_header_splitting_rejected(field: str) -> None:
    with pytest.raises(ValueError):
        Client(**{field: "ok\r\nX-Injected: 1"})  # type: ignore[arg-type]


def test_empty_note_rejected() -> None:
    with pytest.raises(ValueError):
        Client(note="")
