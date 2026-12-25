"""Printer model profiles: which security table a model uses and whether it is tested."""

from dataclasses import dataclass

from brother_label_wifi.sanitize import safe
from brother_label_wifi.security import COMMON, LEGACY, WPA3, SecurityTable
from brother_label_wifi.status import PrinterStatus


@dataclass(frozen=True)
class ModelProfile:
    """What is known about a printer model."""

    name: str
    tested: bool  # True if this tool was verified on the model
    table: SecurityTable


class UnsupportedModel(Exception):
    """The printer model is refused or cannot be identified."""


KNOWN = {"PT-P750W": ModelProfile("PT-P750W", True, LEGACY)}

# Printer series codes (status byte 3) that must not be configured by this tool.
REJECTED_SERIES = {0x36, 0x37}

_VENDOR_PREFIX = "Brother "


def model_name(product: str) -> str:
    """Return the model name of a USB product name, without the vendor prefix."""
    return product.removeprefix(_VENDOR_PREFIX).strip()


def resolve_profile(product: str, status: PrinterStatus | None, wpa3: bool | None) -> ModelProfile:
    """Choose the profile for a USB product name.

    Known models get their profile. Unknown models need a status to be identified, are refused
    if their series is rejected, and get the WPA3 table if the printer reports WPA3 support,
    otherwise only the codes common to all generations.
    """
    name = safe(model_name(product))
    if name in KNOWN:
        return KNOWN[name]
    if status is None:
        raise UnsupportedModel(f"Cannot identify {name}: no status received from the printer")
    if status.series in REJECTED_SERIES:
        raise UnsupportedModel(f"{name} is not supported (printer series {status.series:#04x})")
    return ModelProfile(name, False, WPA3 if wpa3 is True else COMMON)
