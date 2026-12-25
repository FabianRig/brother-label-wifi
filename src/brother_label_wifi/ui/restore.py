"""Writing a saved backup or export back to the printer.

The file is loaded and checked before anything else (by the ``restore`` command, before the
printer is opened). Then the same care as the guided setup applies: the current state is
backed up first, the changes are shown and confirmed, and what happens after the write is
reported by the shared machinery.
"""

from contextlib import ExitStack
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path

from rich.console import Console

from brother_label_wifi import session as sessions
from brother_label_wifi.codecs import Value
from brother_label_wifi.errors import report_error
from brother_label_wifi.exitcodes import EXIT_DONE, EXIT_ERROR
from brother_label_wifi.fields import field as setting
from brother_label_wifi.pjl import Assignment
from brother_label_wifi.sanitize import safe
from brother_label_wifi.secret import Secret
from brother_label_wifi.security import Security, offered
from brother_label_wifi.snapshot import (
    ORDERED_KEYS,
    SECURITY_KEY,
    Snapshot,
    SnapshotError,
    from_json,
    key_label,
    save_backup,
)
from brother_label_wifi.ui.access import open_printer
from brother_label_wifi.ui.ipv4 import AUTOMATIC, STATIC
from brother_label_wifi.ui.outcome import Progress, guarded, nothing_changed
from brother_label_wifi.ui.prompter import Prompter
from brother_label_wifi.ui.render import backed_up, found_on_usb, say, section
from brother_label_wifi.ui.wizard import ask_password, confirm_changes
from brother_label_wifi.ui.writeflow import AfterWrite, accept_untested, send
from brother_label_wifi.writeplan import (
    PasswordRequired,
    build_assignments,
    node_name_assignments,
    planned_changes,
    restart_advised,
    usable,
)


class Stopped(Enum):
    """A restore that ended without writing anything."""

    NOTHING = auto()  # the printer already has the settings
    DECLINED = auto()  # the user said no or gave up on the password
    FAILED = auto()  # the plan was impossible; the error was reported


def run_restore(console: Console, prompter: Prompter, file: Path, device: str | None) -> int:
    """Restore the settings in ``file``; return the exit code (0 done, 1 stopped, 2 error).

    A file that cannot be read or is not a valid backup ends the command before any printer
    is opened.
    """
    if (snapshot := load_backup(file)) is None:
        return EXIT_ERROR

    def body(progress: Progress) -> int:
        with ExitStack() as stack:
            session = open_printer(stack, console, prompter, device)
            if session is None:
                return EXIT_ERROR
            say(console, found_on_usb(session.profile.name), "green")
            return restore_on(console, prompter, session, snapshot)

    return guarded(console, body)


def load_backup(file: Path) -> Snapshot | None:
    """Read and validate a backup or export file; None if it is unusable (that is reported)."""
    try:
        return _load(file)
    except (OSError, SnapshotError) as error:
        report_error(error)
        return None


def _load(file: Path) -> Snapshot:
    """Read and validate a backup file."""
    try:
        text = file.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise SnapshotError("Not a text file") from error
    return from_json(text)


def restore_on(
    console: Console, prompter: Prompter, session: sessions.Session, snapshot: Snapshot
) -> int:
    """Restore ``snapshot`` to the opened printer; return the exit code (0, 1 or 2).

    An untested model and a backup of another printer are confirmed first.
    """

    def body(progress: Progress) -> int | Stopped:
        if not session.profile.tested and not accept_untested(console, prompter):
            return Stopped.DECLINED
        if not _same_printer(console, prompter, session, snapshot):
            return Stopped.DECLINED
        return restore_snapshot(console, prompter, session, snapshot, progress)

    result = guarded(console, body)
    match result:
        case Stopped.NOTHING:
            return EXIT_DONE
        case Stopped.DECLINED:
            return nothing_changed(console)
        case Stopped.FAILED:
            say(console, "Nothing was changed.")
            return EXIT_ERROR
        case _:
            return result


def restore_snapshot(
    console: Console,
    prompter: Prompter,
    session: sessions.Session,
    snapshot: Snapshot,
    progress: Progress,
) -> int | Stopped:
    """Bring the opened printer to the settings of ``snapshot``.

    Returns the exit code, or a `Stopped` reason if nothing was written. The current
    state is backed up after the confirmation and before anything is sent; until then
    ``progress`` keeps what an earlier write left in it.
    """
    current = sessions.read_snapshot(session)
    kinds = offered(
        session.profile.table, session.printer.supports_auth, current.settings.get(SECURITY_KEY)
    )
    split = _split(snapshot.settings, current.settings, kinds, session.profile.tested)
    target = current.settings | split.restorable
    skipped = _say_skipped(console, split)
    if not (changes := planned_changes(current.settings, target)):
        return _nothing_to_restore(console, skipped)
    try:
        assignments, password = _plan(console, prompter, session, current.settings, target)
    except _Declined:
        return Stopped.DECLINED
    except ValueError as error:
        report_error(error)
        return Stopped.FAILED
    if confirm_changes(prompter, console, current.settings, target, password) is None:
        return Stopped.DECLINED
    progress.backup = save_backup(current)
    backed_up(console, progress.backup)
    if assignments:
        send(session, assignments, progress)
    advised, node_name = restart_advised(changes), node_name_assignments(current.settings, target)
    after = AfterWrite(console, prompter, session, progress, target, None, advised, node_name)
    return after.run()


class _Declined(Exception):
    """The user gave up on the password."""


def _plan(
    console: Console,
    prompter: Prompter,
    session: sessions.Session,
    current: dict[str, Value],
    target: dict[str, Value],
) -> tuple[list[Assignment], Secret | None]:
    """The assignments for the target; if they need a password, ask for it (once) and retry."""
    table = session.profile.table
    try:
        return build_assignments(current, target, table, None), None
    except PasswordRequired:
        ssid = safe(str(target["wifi.ssid"]))
        say(
            console,
            f"The backup does not contain the Wi-Fi password. Enter the password for {ssid}.",
        )
        if (password := ask_password(prompter, console, required=True)) is None:
            raise _Declined from None
        return build_assignments(current, target, table, password), password


def _nothing_to_restore(console: Console, said_why: bool) -> Stopped:
    """Say that there is nothing to write; ``said_why`` if skipped settings were named."""
    section(console, "Review")
    if said_why:
        say(console, "Nothing else to restore.")
    else:
        say(console, "Nothing to restore \u2013 the printer already has these settings.")
    return Stopped.NOTHING


def _same_printer(
    console: Console, prompter: Prompter, session: sessions.Session, snapshot: Snapshot
) -> bool:
    """Whether the backup is for this printer, or the user accepts that it is not."""
    model = session.profile.name
    if snapshot.model != model:
        say(
            console,
            safe(f"This backup is from a {snapshot.model}; the printer is a {model}.")
            + " Settings it cannot take are skipped.",
            "yellow",
        )
    elif snapshot.serial and session.info.serial and snapshot.serial != session.info.serial:
        say(
            console,
            safe(
                f"This backup is from another {model} (serial {snapshot.serial});"
                f" this printer has serial {session.info.serial}."
            ),
            "yellow",
        )
    else:
        return True
    return prompter.confirm("Restore anyway?", default=False)


_IPV4_ADDRESSING = ("ipv4.address", "ipv4.netmask", "ipv4.gateway")


@dataclass
class _Split:
    """Backup settings sorted by whether they are written."""

    restorable: dict[str, Value] = field(default_factory=dict)
    unwritable: list[str] = field(default_factory=list)  # the tool cannot write the value
    cautious: list[str] = field(default_factory=list)  # not offered on an untested model


def _split(
    wanted: dict[str, Value], current: dict[str, Value], kinds: list[Security], tested: bool
) -> _Split:
    """Sort backup settings into those that may be written and those that are skipped.

    A missing value is skipped silently. A value the tool cannot write (an ``unknown`` marker,
    a value that breaks the rules for writing it, a security kind the printer does not offer)
    is named, and so is a setting an untested model is not offered; but only if the printer has
    a known value of its own that differs.
    """
    allowed = {kind.value for kind in kinds}
    split = _Split()
    for key, value in wanted.items():
        if value is None or key == "wifi.encryption":  # the encryption follows the security
            continue
        if not tested and _beyond_cautious(key, wanted):
            skipped = split.cautious
        elif _writable(key, value, allowed):
            split.restorable[key] = value
            continue
        else:
            skipped = split.unwritable
        if value != current.get(key) and usable(current.get(key)):
            skipped.append(key)
    return split


def _writable(key: str, value: Value, allowed: set[str]) -> bool:
    """Whether ``value`` can be written to ``key``; ``allowed`` are the offered security kinds."""
    if not usable(value):
        return False
    if key == SECURITY_KEY:
        return value in allowed
    return setting(key).codec.validate(value) is None


def _beyond_cautious(key: str, wanted: dict[str, Value]) -> bool:
    """Whether an untested model is not offered the wanted value of ``key``, as in the wizard.

    The address, mask and gateway belong to the address method: they are not offered either
    when the method is not.
    """
    if key == "ipv4.method" or key in _IPV4_ADDRESSING:
        method = wanted.get("ipv4.method")
        return method is not None and method not in (AUTOMATIC, STATIC)
    return key != SECURITY_KEY and setting(key).group != "main"


def _say_skipped(console: Console, split: _Split) -> bool:
    """Name the settings that are not restored; True if there were any."""
    for keys, intro in (
        (split.unwritable, "These settings could not be restored"),
        (split.cautious, "Not restored (not offered on untested models)"),
    ):
        if keys:
            names = ", ".join(key_label(key) for key in sorted(keys, key=ORDERED_KEYS.index))
            say(console, f"{intro}: {names}", "yellow")
    return bool(split.unwritable or split.cautious)
