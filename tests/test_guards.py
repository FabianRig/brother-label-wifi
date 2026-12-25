"""Tests for the shared safety net in conftest: no test reaches a real device or the network.

Each test first checks that the guarded object is not the real one, so that an inactive guard
fails the test without touching the USB stack or the network.
"""

import socket

import pytest
import usb.core

from brother_label_wifi import session
from brother_label_wifi.transport import SYSFS_USB, DeviceInfo, UsbTransport

# The real objects, taken when this module is imported, before any fixture replaces them.
REAL_OPEN = UsbTransport.open
REAL_FIND = usb.core.find
REAL_SOCKET = socket.socket
REAL_GETADDRINFO = socket.getaddrinfo


def test_device_lookup_sees_no_real_devices() -> None:
    assert session.sysfs_root != SYSFS_USB
    assert list(session.sysfs_root.iterdir()) == []


def test_opening_a_device_is_refused() -> None:
    assert session.transport_factory != REAL_OPEN
    info = DeviceInfo(bus=1, address=2, product_id=0x2062, product="PT-P750W", serial=None)
    with pytest.raises(AssertionError, match="USB device"):
        session.transport_factory(info)


def test_usb_lookup_is_refused() -> None:
    assert usb.core.find is not REAL_FIND
    with pytest.raises(AssertionError, match="USB device"):
        usb.core.find(idVendor=0x04F9)


def test_opening_a_socket_is_refused() -> None:
    assert socket.socket is not REAL_SOCKET
    with pytest.raises(AssertionError, match="network"):
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def test_name_lookup_is_refused() -> None:
    assert socket.getaddrinfo is not REAL_GETADDRINFO
    with pytest.raises(AssertionError, match="network"):
        socket.getaddrinfo("printer.example", 161)


@pytest.mark.allow_sockets
def test_a_marked_test_may_use_sockets() -> None:
    assert socket.socket is REAL_SOCKET and socket.getaddrinfo is REAL_GETADDRINFO
