"""The reading loader runs on the computer itself, with settings written for the containers."""

import socket
from pathlib import Path

import pytest

from scripts import load_readings

pytestmark = pytest.mark.unit


def test_the_containers_name_for_this_computer_is_this_computer(monkeypatch):
    """Docker Desktop leaves the name in the hosts file with an address that may be out of date."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [("an old address",)])
    if Path("/.dockerenv").exists():
        pytest.skip("inside a container the name is right")
    assert load_readings._reachable("host.docker.internal") == "127.0.0.1"


def test_a_name_that_only_a_container_knows_is_this_computer(monkeypatch):
    def unknown(*_a, **_k):
        raise OSError("no such name")

    monkeypatch.setattr(socket, "getaddrinfo", unknown)
    assert load_readings._reachable("mysql") == "127.0.0.1"


def test_another_computer_stays_another_computer(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [("known",)])
    assert load_readings._reachable("db.example.net") == "db.example.net"
