"""Reporting expected errors as one red line (plus hints) on stderr."""

from rich.console import Console
from rich.text import Text

from brother_label_wifi import udev
from brother_label_wifi.models import UnsupportedModel
from brother_label_wifi.sanitize import safe
from brother_label_wifi.snapshot import ExportError, SnapshotError
from brother_label_wifi.transport import (
    AccessDenied,
    AmbiguousPrinter,
    NoMatchingPrinter,
    TransportError,
)


def _describe(error: Exception) -> tuple[str, list[str]]:
    """Return the headline of an expected error and optional follow-up lines."""
    if isinstance(error, AccessDenied):
        return str(error), udev.access_hint(error.device.dev_path)
    if isinstance(error, (AmbiguousPrinter, NoMatchingPrinter)):
        return str(error), [
            f"  {d.product}  serial {d.serial or '-'}  {d.id}" for d in error.devices
        ]
    if isinstance(error, FileExistsError):
        return f"{error.filename} already exists; use --force to overwrite it", []
    if isinstance(error, OSError):
        where = f": {error.filename}" if error.filename else ""
        return f"{error.strerror or error}{where}", []
    return str(error), []


EXPECTED_ERRORS = (TransportError, UnsupportedModel, SnapshotError, ExportError, OSError)


def report_error(error: Exception) -> None:
    """Show an expected error as a red line on stderr, followed by its hint or details.

    Device names and keys from files can be part of the text, so control characters are
    neutralised.
    """
    headline, details = _describe(error)
    console = Console(stderr=True)
    console.print(Text(safe(f"Error: {headline}"), style="red"), soft_wrap=True)
    if isinstance(error, TransportError) and error.hint:
        details.append(error.hint)
    for line in details:
        console.print(Text(safe(line)), soft_wrap=True)
