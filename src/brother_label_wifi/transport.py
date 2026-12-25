"""Find Brother label printers through sysfs and talk to them over USB.

Discovery only reads sysfs, so it works without any device permission. Opening a device
(``UsbTransport``) uses pyusb and is the only part that touches hardware.
"""

import contextlib
import errno
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Self

import usb.core
import usb.util

from brother_label_wifi.system import is_nixos

BROTHER_VENDOR = 0x04F9
LABEL_PREFIXES = ("PT-", "QL-", "TD-", "RJ-", "PJ-")
SYSFS_USB = Path("/sys/bus/usb/devices")

_PRINTER_CLASS = 0x07  # USB interface class "printer"
_READ_CHUNK = 512  # bytes requested per bulk read
_READ_SLICE_MS = 300  # one bulk read waits at most this long before it counts as "nothing yet"
_EMPTY_READ_PAUSE_S = 0.05  # pause after a zero-length read so the loop does not spin


class TransportError(Exception):
    """Base class for USB problems. Messages never contain transferred data.

    ``hint`` is an optional second line telling the user what to do about it.
    """

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


class AccessDenied(TransportError):
    """The device exists but the current user may not open it."""

    def __init__(self, device: "DeviceInfo") -> None:
        super().__init__(f"Permission denied opening {device.product} at {device.dev_path}")
        self.device = device


class DeviceGone(TransportError):
    """The device was unplugged, switched off or is no longer reachable."""


class NoPrinterFound(TransportError):
    """No (matching) Brother label printer is connected."""

    def __init__(
        self,
        message: str = (
            "No Brother label printer found "
            "(other Brother devices, such as multifunction printers, are ignored)"
        ),
    ) -> None:
        super().__init__(message)


class NoMatchingPrinter(NoPrinterFound):
    """Label printers are connected, but none matches the wanted one."""

    def __init__(self, wanted: str, devices: list["DeviceInfo"]) -> None:
        super().__init__(f"No Brother label printer matches {wanted}; connected:")
        self.devices = devices


class AmbiguousPrinter(TransportError):
    """Several label printers are connected and none was chosen."""

    def __init__(self, devices: list["DeviceInfo"]) -> None:
        super().__init__(f"Found {len(devices)} Brother label printers; choose one with --device")
        self.devices = devices


@dataclass(frozen=True)
class DeviceInfo:
    """A label printer as seen in sysfs."""

    bus: int
    address: int
    product_id: int
    product: str
    serial: str | None

    @property
    def id(self) -> str:
        """Short selector ``<bus>:<address>``."""
        return f"{self.bus}:{self.address}"

    @property
    def dev_path(self) -> str:
        """Device node, e.g. ``/dev/bus/usb/003/005``."""
        return f"/dev/bus/usb/{self.bus:03d}/{self.address:03d}"


class Transport(Protocol):
    """Raw byte channel to a printer."""

    def write(self, data: bytes) -> None:
        """Send ``data`` to the printer."""

    def read(
        self,
        timeout_s: float = 2.0,
        quiet_s: float = 0.8,
        until: bytes | None = None,
        size: int | None = None,
    ) -> bytes:
        """Collect the printer's answer; ``until`` and ``size`` end the read early."""

    def close(self) -> None:
        """Release the connection."""


# --- discovery -------------------------------------------------------------------------------


def _attr(folder: Path, name: str) -> str | None:
    """Read one stripped sysfs attribute, or None if missing, unreadable or empty."""
    try:
        return (folder / name).read_text().strip() or None
    except OSError:
        return None


def _has_printer_interface(root: Path, name: str) -> bool:
    """True if one of the device's interface directories has the printer class."""
    for folder in root.glob(f"{name}:*"):
        value = _attr(folder, "bInterfaceClass")
        if value is not None and value.lower() == f"{_PRINTER_CLASS:02x}":
            return True
    return False


def _read_device(root: Path, folder: Path) -> DeviceInfo | None:
    """Build a DeviceInfo from a Brother printer-class device dir, or None if not applicable."""
    vendor, product_id = _attr(folder, "idVendor"), _attr(folder, "idProduct")
    product, bus, address = (
        _attr(folder, "product"),
        _attr(folder, "busnum"),
        _attr(folder, "devnum"),
    )
    if None in (vendor, product_id, product, bus, address):
        return None
    try:
        if int(vendor, 16) != BROTHER_VENDOR:
            return None
        info = DeviceInfo(
            int(bus), int(address), int(product_id, 16), product, _attr(folder, "serial")
        )
    except ValueError:
        return None
    return info if _has_printer_interface(root, folder.name) else None


def _brother_devices(sysfs: Path) -> list[DeviceInfo]:
    """All Brother printer-class devices, label printer or not."""
    if not sysfs.is_dir():
        return []
    devices = (_read_device(sysfs, f) for f in sorted(sysfs.iterdir()) if ":" not in f.name)
    return [d for d in devices if d is not None]


def _is_label_printer(info: DeviceInfo) -> bool:
    """True if the product name (optionally prefixed ``Brother ``) is a label printer series."""
    name = info.product.removeprefix("Brother ")
    return name.startswith(LABEL_PREFIXES)


def find_printers(sysfs: Path = SYSFS_USB) -> list[DeviceInfo]:
    """Return all connected Brother label printers, read from sysfs without opening them."""
    return [d for d in _brother_devices(sysfs) if _is_label_printer(d)]


def ignored_brother_devices(sysfs: Path = SYSFS_USB) -> list[str]:
    """Return product names of connected Brother devices that are deliberately not used."""
    return [d.product for d in _brother_devices(sysfs) if not _is_label_printer(d)]


def select_device(devices: list[DeviceInfo], wanted: str | None) -> DeviceInfo:
    """Pick one device; ``wanted`` is a serial number or ``<bus>:<address>``."""
    if wanted is not None:
        matching = [d for d in devices if wanted in (d.serial, d.id)]
        if devices and not matching:
            raise NoMatchingPrinter(wanted, devices)
        devices = matching
    if not devices:
        raise NoPrinterFound()
    if len(devices) > 1:
        raise AmbiguousPrinter(devices)
    return devices[0]


# --- USB transport ---------------------------------------------------------------------------


def _usb_error(error: usb.core.USBError, device: DeviceInfo | None = None) -> TransportError:
    """Translate a pyusb error into our classes without echoing any data."""
    if error.errno == errno.ENODEV:
        return DeviceGone("The printer was disconnected or switched off")
    if error.errno == errno.EACCES and device is not None:
        return AccessDenied(device)
    return TransportError(f"USB error (errno {error.errno})")


def _libusb_hint() -> str:
    """What to do when pyusb finds no libusb, depending on the system."""
    if is_nixos():
        return (
            "On NixOS, run the packaged tool with `nix run`, or use `nix develop` "
            "inside the repository."
        )
    return "Install libusb 1.0, for example: sudo apt install libusb-1.0-0"


def _release(device: usb.core.Device, reattach_driver: bool) -> None:
    """Best-effort cleanup: free interface 0, optionally re-attach the kernel driver, dispose."""
    with contextlib.suppress(usb.core.USBError):  # the device may already be gone
        usb.util.release_interface(device, 0)
    if reattach_driver:
        with contextlib.suppress(usb.core.USBError):
            device.attach_kernel_driver(0)
    with contextlib.suppress(usb.core.USBError):
        usb.util.dispose_resources(device)


def _find_endpoint(interface: usb.core.Interface, direction: int) -> usb.core.Endpoint | None:
    """Return the first endpoint of ``interface`` with the given direction (OUT or IN)."""
    return usb.util.find_descriptor(
        interface,
        custom_match=lambda e: usb.util.endpoint_direction(e.bEndpointAddress) == direction,
    )


class UsbTransport:
    """Bulk transfer to one printer through pyusb."""

    def __init__(
        self,
        device: usb.core.Device,
        ep_out: usb.core.Endpoint,
        ep_in: usb.core.Endpoint,
        reattach_driver: bool = False,
    ) -> None:
        self._device = device
        self._out = ep_out
        self._in = ep_in
        self._reattach_driver = reattach_driver

    @classmethod
    def open(cls, info: DeviceInfo) -> Self:
        """Open the printer, taking over interface 0 from the kernel driver if needed."""
        try:
            device = usb.core.find(
                custom_match=lambda d: d.bus == info.bus and d.address == info.address
            )
        except usb.core.NoBackendError as error:
            raise TransportError("The libusb library was not found.", _libusb_hint()) from error
        if device is None:
            raise DeviceGone("The printer is no longer connected")
        try:
            detached = bool(device.is_kernel_driver_active(0))
            if detached:
                device.detach_kernel_driver(0)
        except usb.core.USBError as error:
            raise _usb_error(error, info) from error
        try:
            interface = device.get_active_configuration()[(0, 0)]
        except usb.core.USBError as error:
            _release(device, detached)
            raise _usb_error(error, info) from error
        ep_out = _find_endpoint(interface, usb.util.ENDPOINT_OUT)
        ep_in = _find_endpoint(interface, usb.util.ENDPOINT_IN)
        if ep_out is None or ep_in is None:
            _release(device, detached)
            raise TransportError("The printer has no bulk endpoints")
        return cls(device, ep_out, ep_in, reattach_driver=detached)

    def write(self, data: bytes) -> None:
        """Send ``data`` to the printer."""
        try:
            self._out.write(data)
        except usb.core.USBError as error:
            raise _usb_error(error) from error

    def read(
        self,
        timeout_s: float = 2.0,
        quiet_s: float = 0.8,
        until: bytes | None = None,
        size: int | None = None,
    ) -> bytes:
        """Collect data until it ends with ``until`` or has ``size`` bytes.

        Without either (or if it never happens) the read ends when ``quiet_s`` passes without
        data, or after ``timeout_s`` in total. Before the first byte arrives the printer gets
        the whole ``timeout_s`` to answer.
        """
        data = b""
        start = last_data = time.monotonic()
        while (elapsed := time.monotonic() - start) < timeout_s:
            if data and time.monotonic() - last_data >= quiet_s:
                break
            if (until is not None and data.endswith(until)) or (size and len(data) >= size):
                break
            # Never wait past the overall deadline, even inside one bulk read.
            wait_ms = max(1, min(_READ_SLICE_MS, int((timeout_s - elapsed) * 1000)))
            try:
                chunk = bytes(self._in.read(_READ_CHUNK, timeout=wait_ms))
            except usb.core.USBTimeoutError:
                continue  # nothing yet
            except usb.core.USBError as error:
                raise _usb_error(error) from error
            if chunk:
                data += chunk
                last_data = time.monotonic()
            else:
                time.sleep(_EMPTY_READ_PAUSE_S)
        return data

    def close(self) -> None:
        """Release the interface and give it back to the kernel driver we took it from.

        Without the re-attach the system's printer driver stays detached until replug.
        """
        _release(self._device, self._reattach_driver)
