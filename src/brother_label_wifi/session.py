"""Opening printers: device lookup, sessions that can be reopened, reading a snapshot.

Every command that talks to a printer goes through `open_session`, which selects the device,
opens it and identifies the model.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass

from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn
from rich.text import Text

from brother_label_wifi.models import ModelProfile
from brother_label_wifi.printer import Printer, discard_pending, identify, take_snapshot
from brother_label_wifi.snapshot import Snapshot
from brother_label_wifi.transport import (
    SYSFS_USB,
    AccessDenied,
    DeviceInfo,
    Transport,
    TransportError,
    UsbTransport,
    find_printers,
    select_device,
)

UNTESTED_NOTE = "{name} has not been tested with this tool."  # shown once for such a model

# Replaceable by tests: where devices are looked up and how a device is opened.
sysfs_root = SYSFS_USB
transport_factory: Callable[[DeviceInfo], Transport] = UsbTransport.open


@dataclass
class Session:
    """An open connection to one identified printer."""

    info: DeviceInfo
    profile: ModelProfile
    printer: Printer

    @property
    def transport(self) -> Transport:
        """The transport the printer currently uses."""
        return self.printer.transport


@contextmanager
def open_session(
    device: str | None, console: Console, warn_untested: bool = True
) -> Iterator[Session]:
    """Select, open and identify a printer; the transport is closed when the block ends.

    The session may be reopened meanwhile (see `reopen_session`); the current transport is the
    one that gets closed. ``warn_untested`` prints a note for models that were not tested.
    """
    info = select_device(find_printers(sysfs_root), device)
    transport = transport_factory(info)
    session: Session | None = None
    try:
        discard_pending(transport)  # an earlier run may have left an answer unread
        profile = identify(transport, info)
        session = Session(info, profile, Printer(transport, profile))
        if warn_untested and not profile.tested:
            console.print(Text(UNTESTED_NOTE.format(name=profile.name), style="yellow"))
        yield session
    finally:
        with suppress(TransportError):  # best effort: must not hide the original error
            (session.transport if session else transport).close()


def reopen_session(session: Session) -> bool:
    """Open the session's printer again after it restarted; False while it is not back.

    The old transport is closed. The printer is found again by serial number, as its USB
    address changes when it re-enumerates; the session is updated in place. A device that
    may not be opened raises `AccessDenied`; other USB problems count as "not back yet".
    """
    with suppress(TransportError):
        session.transport.close()
    info = session.info
    found = find_printers(sysfs_root)
    same = [d for d in found if (d.product, d.serial) == (info.product, info.serial)]
    if len(same) != 1:
        return False
    try:
        transport = transport_factory(same[0])
    except AccessDenied:
        raise
    except TransportError:
        return False
    session.info, session.printer = same[0], Printer(transport, session.profile)
    return True


def read_snapshot(session: Session) -> Snapshot:
    """Read the printer into a snapshot, with a progress line on stderr while it runs.

    The line is transient, and rich shows nothing when stderr is not a terminal.
    """
    progress = Progress(
        SpinnerColumn(),
        TextColumn("Reading settings"),
        BarColumn(),
        MofNCompleteColumn(),
        console=Console(stderr=True),
        transient=True,
    )
    with progress:
        task = progress.add_task("", total=None)
        return take_snapshot(
            session.printer,
            session.info,
            session.profile,
            on_progress=lambda done, total: progress.update(task, completed=done, total=total),
        )
