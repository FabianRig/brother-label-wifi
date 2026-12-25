"""Shared safety net: no test may run a real command, reach a real USB device or the network.

A test that needs a fake replaces the guarded function itself (its monkeypatch runs after these
fixtures); a test that needs real sockets is marked ``allow_sockets``.
"""

import socket
import subprocess

import pytest
import usb.core

from brother_label_wifi import session


def _refuse(*args: object, **kwargs: object) -> None:
    raise AssertionError(f"a test tried to run a real command: {args!r}")


def _refuse_usb(*args: object, **kwargs: object) -> None:
    raise AssertionError("a test tried to open a real USB device")


def _refuse_network(*args: object, **kwargs: object) -> None:
    raise AssertionError("a test tried to use the real network")


@pytest.fixture(autouse=True)
def no_real_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make running a command fail unless the test replaces `subprocess.run`."""
    monkeypatch.setattr(subprocess, "run", _refuse)


@pytest.fixture(autouse=True)
def no_real_devices(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Look devices up in an empty folder and make opening a real USB device fail."""
    monkeypatch.setattr(session, "sysfs_root", tmp_path_factory.mktemp("no-devices"))
    monkeypatch.setattr(session, "transport_factory", _refuse_usb)
    monkeypatch.setattr(usb.core, "find", _refuse_usb)


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Make opening a socket or looking up a name fail unless the test is marked
    ``allow_sockets``."""
    if request.node.get_closest_marker("allow_sockets") is None:
        monkeypatch.setattr(socket, "socket", _refuse_network)
        monkeypatch.setattr(socket, "getaddrinfo", _refuse_network)
