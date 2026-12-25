"""Tests for device discovery and the USB transport."""

import time
from unittest.mock import MagicMock

import pytest
import usb.core

from brother_label_wifi import transport
from brother_label_wifi.transport import (
    AccessDenied,
    AmbiguousPrinter,
    DeviceGone,
    DeviceInfo,
    NoPrinterFound,
    UsbTransport,
    find_printers,
    ignored_brother_devices,
    select_device,
)
from tests.fakes import make_sysfs

PRINTER = {
    "name": "3-1",
    "vendor": "04f9",
    "product_id": "2062",
    "product": "PT-P750W",
    "serial": "ABC123",
    "bus": 3,
    "address": 5,
}


def info(bus: int = 3, address: int = 5, serial: str | None = "ABC123") -> DeviceInfo:
    return DeviceInfo(bus, address, 0x2062, "PT-P750W", serial)


def test_finds_label_printer(tmp_path):
    found = find_printers(make_sysfs(tmp_path, [PRINTER]))
    assert found == [DeviceInfo(3, 5, 0x2062, "PT-P750W", "ABC123")]
    assert found[0].id == "3:5"
    assert found[0].dev_path == "/dev/bus/usb/003/005"


def test_ignores_mfc(tmp_path):
    mfc = {**PRINTER, "product": "MFC-L2710DW"}
    root = make_sysfs(tmp_path, [mfc])
    assert find_printers(root) == []
    assert ignored_brother_devices(root) == ["MFC-L2710DW"]


def test_ignores_other_vendor(tmp_path):
    other = {**PRINTER, "vendor": "1234", "product": "PT-Fake"}
    root = make_sysfs(tmp_path, [other])
    assert find_printers(root) == []
    assert ignored_brother_devices(root) == []


def test_accepts_brother_prefix_in_name(tmp_path):
    ql = {**PRINTER, "product": "Brother QL-820NWB"}
    assert [d.product for d in find_printers(make_sysfs(tmp_path, [ql]))] == ["Brother QL-820NWB"]


def test_ignores_device_without_printer_interface(tmp_path):
    storage = {**PRINTER, "interface_class": "08"}
    assert find_printers(make_sysfs(tmp_path, [storage])) == []


def test_skips_device_with_missing_files(tmp_path):
    root = make_sysfs(tmp_path, [PRINTER])
    (root / "3-1" / "busnum").unlink()
    assert find_printers(root) == []


def test_serial_is_optional(tmp_path):
    no_serial = {k: v for k, v in PRINTER.items() if k != "serial"}
    assert find_printers(make_sysfs(tmp_path, [no_serial]))[0].serial is None


def test_missing_sysfs_root_gives_no_devices(tmp_path):
    assert find_printers(tmp_path / "absent") == []


def test_select_device_single():
    assert select_device([info()], None) == info()


def test_select_device_ambiguous():
    devices = [info(address=5), info(address=6, serial="XYZ")]
    with pytest.raises(AmbiguousPrinter) as caught:
        select_device(devices, None)
    assert caught.value.devices == devices


def test_select_device_by_serial_and_id():
    devices = [info(address=5), info(address=6, serial="XYZ")]
    assert select_device(devices, "XYZ").address == 6
    assert select_device(devices, "3:5").address == 5


def test_select_device_none():
    with pytest.raises(NoPrinterFound):
        select_device([], None)
    with pytest.raises(NoPrinterFound):
        select_device([info()], "nope")


def test_access_denied_maps_errno_13(monkeypatch):
    device = MagicMock()
    device.is_kernel_driver_active.side_effect = usb.core.USBError("denied", errno=13)
    monkeypatch.setattr(transport.usb.core, "find", lambda **_: device)
    with pytest.raises(AccessDenied) as caught:
        UsbTransport.open(info())
    assert caught.value.device == info()


def test_open_without_matching_device_is_gone(monkeypatch):
    monkeypatch.setattr(transport.usb.core, "find", lambda **_: None)
    with pytest.raises(DeviceGone):
        UsbTransport.open(info())


def test_write_maps_enodev_to_device_gone():
    ep_out = MagicMock()
    ep_out.write.side_effect = usb.core.USBError("gone", errno=19)
    link = UsbTransport(MagicMock(), ep_out, MagicMock())
    with pytest.raises(DeviceGone):
        link.write(b"secret-ish")


def test_write_other_usb_error_is_transport_error_without_data():
    ep_out = MagicMock()
    ep_out.write.side_effect = usb.core.USBError("broken", errno=5)
    link = UsbTransport(MagicMock(), ep_out, MagicMock())
    with pytest.raises(transport.TransportError) as caught:
        link.write(b"payload-xyz")
    assert "payload-xyz" not in str(caught.value)


def test_read_collects_chunks_until_quiet():
    chunks = iter([b"ab", b"cd"])

    def read(size, timeout):
        try:
            return next(chunks)
        except StopIteration:
            time.sleep(0.01)
            raise usb.core.USBTimeoutError("nothing yet") from None

    ep_in = MagicMock()
    ep_in.read.side_effect = read
    link = UsbTransport(MagicMock(), MagicMock(), ep_in)
    assert link.read(timeout_s=5.0, quiet_s=0.05) == b"abcd"


def _blocking_endpoint(chunks: list[bytes]) -> MagicMock:
    """An IN endpoint that yields ``chunks``, then blocks for a while like a silent device."""
    pending = iter(chunks)

    def read(size, timeout):
        try:
            return next(pending)
        except StopIteration:
            time.sleep(0.3)
            raise usb.core.USBTimeoutError("nothing yet") from None

    ep_in = MagicMock()
    ep_in.read.side_effect = read
    return ep_in


def test_read_stops_at_terminator_without_waiting():
    link = UsbTransport(MagicMock(), MagicMock(), _blocking_endpoint([b"ans", b"wer\x0c"]))
    started = time.monotonic()
    assert link.read(timeout_s=5.0, quiet_s=5.0, until=b"\x0c") == b"answer\x0c"
    assert time.monotonic() - started < 0.2


def test_read_without_terminator_falls_back_to_quiet_period():
    link = UsbTransport(MagicMock(), MagicMock(), _blocking_endpoint([b"abc"]))
    started = time.monotonic()
    assert link.read(timeout_s=5.0, quiet_s=0.05, until=b"\x0c") == b"abc"
    assert time.monotonic() - started < 1.0


def test_read_stops_at_size_without_waiting():
    link = UsbTransport(MagicMock(), MagicMock(), _blocking_endpoint([b"x" * 20, b"y" * 12]))
    started = time.monotonic()
    assert link.read(timeout_s=5.0, quiet_s=5.0, size=32) == b"x" * 20 + b"y" * 12
    assert time.monotonic() - started < 0.2


def _no_backend(monkeypatch):
    def no_backend(**_):
        raise usb.core.NoBackendError("No backend available")

    monkeypatch.setattr(transport.usb.core, "find", no_backend)


def test_missing_libusb_hint_on_nixos(monkeypatch):
    _no_backend(monkeypatch)
    monkeypatch.setattr(transport, "is_nixos", lambda: True)
    with pytest.raises(transport.TransportError) as caught:
        UsbTransport.open(info())
    assert str(caught.value) == "The libusb library was not found."
    assert caught.value.hint == (
        "On NixOS, run the packaged tool with `nix run`, or use `nix develop` "
        "inside the repository."
    )


def test_missing_libusb_hint_elsewhere(monkeypatch):
    _no_backend(monkeypatch)
    monkeypatch.setattr(transport, "is_nixos", lambda: False)
    with pytest.raises(transport.TransportError) as caught:
        UsbTransport.open(info())
    assert str(caught.value) == "The libusb library was not found."
    assert caught.value.hint == "Install libusb 1.0, for example: sudo apt install libusb-1.0-0"


def test_ambiguous_message_starts_with_a_word():
    devices = [info(address=5), info(address=6, serial="XYZ")]
    assert str(AmbiguousPrinter(devices)) == (
        "Found 2 Brother label printers; choose one with --device"
    )


def test_open_matches_bus_and_address(monkeypatch):
    captured = {}

    def find(custom_match):
        captured["match"] = custom_match

    monkeypatch.setattr(transport.usb.core, "find", find)
    with pytest.raises(DeviceGone):
        UsbTransport.open(info(bus=3, address=5))
    match = captured["match"]
    assert match(MagicMock(bus=3, address=5))
    assert not match(MagicMock(bus=3, address=6))
    assert not match(MagicMock(bus=4, address=5))


def test_empty_serial_is_none(tmp_path):
    empty = {**PRINTER, "serial": ""}
    assert find_printers(make_sysfs(tmp_path, [empty]))[0].serial is None


def test_read_without_data_returns_empty_within_timeout():
    def read(size, timeout):
        time.sleep(timeout / 1000)
        raise usb.core.USBTimeoutError("nothing yet")

    ep_in = MagicMock()
    ep_in.read.side_effect = read
    link = UsbTransport(MagicMock(), MagicMock(), ep_in)
    started = time.monotonic()
    assert link.read(timeout_s=0.2, quiet_s=0.05) == b""
    assert time.monotonic() - started < 0.4


def test_read_zero_length_chunks_do_not_busy_spin():
    ep_in = MagicMock()
    ep_in.read.return_value = b""
    link = UsbTransport(MagicMock(), MagicMock(), ep_in)
    assert link.read(timeout_s=0.3, quiet_s=0.05) == b""
    assert ep_in.read.call_count <= 10


def test_read_maps_enodev_to_device_gone():
    ep_in = MagicMock()
    ep_in.read.side_effect = usb.core.USBError("gone", errno=19)
    link = UsbTransport(MagicMock(), MagicMock(), ep_in)
    with pytest.raises(DeviceGone):
        link.read(timeout_s=0.2)


@pytest.mark.parametrize("detached", [True, False])
def test_close_reattaches_driver_only_if_detached(monkeypatch, detached):
    released = MagicMock()
    monkeypatch.setattr(transport.usb.util, "release_interface", released)
    monkeypatch.setattr(transport.usb.util, "dispose_resources", released.dispose)
    device = MagicMock()
    UsbTransport(device, MagicMock(), MagicMock(), reattach_driver=detached).close()
    assert device.attach_kernel_driver.called is detached
    released.dispose.assert_called_once_with(device)


def test_close_ignores_usb_errors(monkeypatch):
    monkeypatch.setattr(
        transport.usb.util, "release_interface", MagicMock(side_effect=usb.core.USBError("x"))
    )
    monkeypatch.setattr(transport.usb.util, "dispose_resources", MagicMock())
    device = MagicMock()
    device.attach_kernel_driver.side_effect = usb.core.USBError("x")
    UsbTransport(device, MagicMock(), MagicMock(), reattach_driver=True).close()


def _device_with_detached_driver(monkeypatch) -> MagicMock:
    device = MagicMock()
    device.is_kernel_driver_active.return_value = True
    monkeypatch.setattr(transport.usb.core, "find", lambda **_: device)
    monkeypatch.setattr(transport.usb.util, "release_interface", MagicMock())
    monkeypatch.setattr(transport.usb.util, "dispose_resources", MagicMock())
    return device


def test_open_reattaches_driver_when_configuration_fails(monkeypatch):
    device = _device_with_detached_driver(monkeypatch)
    device.get_active_configuration.side_effect = usb.core.USBError("bad", errno=5)
    with pytest.raises(transport.TransportError):
        UsbTransport.open(info())
    device.attach_kernel_driver.assert_called_once_with(0)
    transport.usb.util.dispose_resources.assert_called_once_with(device)


def test_open_reattaches_driver_when_endpoints_missing(monkeypatch):
    device = _device_with_detached_driver(monkeypatch)
    monkeypatch.setattr(transport.usb.util, "find_descriptor", lambda *_, **__: None)
    with pytest.raises(transport.TransportError, match="endpoints"):
        UsbTransport.open(info())
    device.attach_kernel_driver.assert_called_once_with(0)


def test_open_failure_without_detach_does_not_reattach(monkeypatch):
    device = _device_with_detached_driver(monkeypatch)
    device.is_kernel_driver_active.return_value = False
    device.get_active_configuration.side_effect = usb.core.USBError("bad", errno=5)
    with pytest.raises(transport.TransportError):
        UsbTransport.open(info())
    device.attach_kernel_driver.assert_not_called()


def test_close_ignores_errors_from_dispose_resources(monkeypatch):
    monkeypatch.setattr(transport.usb.util, "release_interface", MagicMock())
    monkeypatch.setattr(
        transport.usb.util,
        "dispose_resources",
        MagicMock(side_effect=usb.core.USBError("gone", errno=19)),
    )
    UsbTransport(MagicMock(), MagicMock(), MagicMock()).close()


def test_read_until_terminator_returns_all_parts_of_a_chunked_answer():
    first = b'@PJL INQUIRE OBJBRNET\r\n"458877:AA"\r\n'
    second = b'"458877:BB"\r\n\x0c'
    link = UsbTransport(MagicMock(), MagicMock(), _blocking_endpoint([first, second]))
    started = time.monotonic()
    assert link.read(timeout_s=5.0, quiet_s=5.0, until=b"\x0c") == first + second
    assert time.monotonic() - started < 0.2
