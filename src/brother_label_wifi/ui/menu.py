"""The main menu, shown when the tool starts without a command.

The printer is opened once. Before every menu its address is read again over USB, so that the
header stays true after a write or a restart, when the printer may have come back under a new
USB address. Setup and restore make their backup only when chosen, before they write.

Ctrl+C in the menu quits; in an action it goes back to the menu. Setup and restore say
themselves what an interruption means for the printer.
"""

from contextlib import ExitStack
from functools import partial

from rich.console import Console

from brother_label_wifi import session as sessions
from brother_label_wifi.errors import EXPECTED_ERRORS, report_error
from brother_label_wifi.exitcodes import EXIT_DONE, EXIT_ERROR
from brother_label_wifi.printer import discard_pending
from brother_label_wifi.session import UNTESTED_NOTE, read_snapshot
from brother_label_wifi.transport import AccessDenied, TransportError
from brother_label_wifi.ui import actions
from brother_label_wifi.ui.access import open_printer
from brother_label_wifi.ui.flow import setup_on
from brother_label_wifi.ui.prompter import Prompter, or_back
from brother_label_wifi.ui.render import found_on_usb, say
from brother_label_wifi.ui.restore import load_backup, restore_on

QUESTION = "What do you want to do?"
NOT_REACHABLE = "The printer is not reachable over USB."
_SETUP = ("setup", "Set up Wi-Fi")
_SHOW = ("show", "Show settings")
_PING = ("ping", "Ping printer")
_STATUS = ("status", "Read status (SNMP)")
_EXPORT = ("export", "Export settings")
_RESTORE = ("restore", "Restore a backup…")
_QUIT = ("quit", "Quit")
_GONE_CHOICES = [("again", "Try again"), _QUIT]


def run_menu(console: Console, prompter: Prompter, device: str | None) -> int:
    """Find and open the printer, then offer the menu until the user quits.

    Returns the exit code: 0 after "Quit" (or Ctrl+C while starting), 2 if the printer cannot be
    opened or is gone.
    """
    with ExitStack() as stack:
        opened = or_back(partial(_start, stack, console, prompter, device), EXIT_DONE)
        if isinstance(opened, int):
            return opened
        return MainMenu(console, prompter, opened).run()


def _start(
    stack: ExitStack, console: Console, prompter: Prompter, device: str | None
) -> sessions.Session | int:
    """Open the printer (closed with ``stack``) and warn about an untested model.

    Returns the session, or the exit code if it cannot be opened.
    """
    try:
        session = open_printer(stack, console, prompter, device)
    except EXPECTED_ERRORS as error:
        report_error(error)
        return EXIT_ERROR
    if session is None:
        return EXIT_ERROR
    if not session.profile.tested:
        say(console, UNTESTED_NOTE.format(name=session.profile.name), "yellow")
    return session


class _Unreachable(Exception):
    """The printer does not answer over USB, even after opening it again."""


class _Quit(Exception):
    """The user chose to quit while the printer was not reachable."""


class MainMenu:
    """The menu loop on one opened printer."""

    def __init__(self, console: Console, prompter: Prompter, session: sessions.Session) -> None:
        """``session`` is the opened printer; it is reopened in place when it re-enumerates."""
        self.console, self.prompter, self.session = console, prompter, session

    def run(self) -> int:
        """Show the header and the menu, do the chosen action, again until the user quits."""
        first = True
        while True:
            if not first:
                self.console.print()  # set the header apart from what the last action printed
            first = False
            try:
                choice, ip = or_back(self._choose, (_QUIT[0], None))  # Ctrl+C here quits
            except _Quit:
                return EXIT_ERROR
            if choice == _QUIT[0]:
                return EXIT_DONE
            try:
                or_back(partial(self._do, choice, ip), None)  # Ctrl+C: back to the menu
            except EXPECTED_ERRORS as error:
                report_error(error)

    def _choose(self) -> tuple[str, str | None]:
        """Read the address, show it in the header and ask what to do; return both."""
        ip = self._address()
        name = self.session.profile.name
        where = f"IP {ip}" if ip else "no network address"
        say(self.console, f"{found_on_usb(name)} · {where}", "green")
        return self.prompter.select(QUESTION, _choices(ip)), ip

    def _do(self, choice: str, ip: str | None) -> None:
        """Carry out one menu item; setup and restore report their own outcome."""
        match choice:
            case "setup":
                setup_on(self.console, self.prompter, self.session)
            case "show":
                actions.show_settings(self.console, read_snapshot(self.session))
            case "ping" if ip:
                actions.ping(self.console, ip)
            case "status" if ip:
                actions.show_network_status(self.console, ip)
            case "export":
                actions.export_settings(self.console, self.prompter, self.session)
            case "restore":
                self._restore()

    def _restore(self) -> None:
        """Let the user pick a backup and restore it; an unusable file is reported."""
        file = actions.choose_backup(self.prompter, self.session.profile.name)
        if (snapshot := load_backup(file)) is not None:
            restore_on(self.console, self.prompter, self.session, snapshot)

    def _address(self) -> str | None:
        """The printer's address; while it is not reachable, offer to try again or quit."""
        while True:
            try:
                return self._read_address()
            except _Unreachable:
                say(self.console, NOT_REACHABLE, "red")
            # Ctrl+C means "Quit".
            choice = or_back(partial(self.prompter.select, "What now?", _GONE_CHOICES), _QUIT[0])
            if choice == _QUIT[0]:
                raise _Quit

    def _read_address(self) -> str | None:
        """Read the address over USB; if that fails, open the printer again once and retry."""
        try:
            return self._current_ip()
        except TransportError:
            pass
        try:
            reopened = sessions.reopen_session(self.session)
        except AccessDenied as error:
            report_error(error)
            raise _Unreachable from error
        if not reopened:
            raise _Unreachable
        try:
            return self._current_ip()
        except TransportError as error:
            raise _Unreachable from error

    def _current_ip(self) -> str | None:
        """The address, read after dropping what an action interrupted by Ctrl+C left unread."""
        discard_pending(self.session.transport)
        return self.session.printer.current_ip()


def _choices(ip: str | None) -> list[tuple[str, str]]:
    """The menu items; ping and status need an address."""
    network = [_PING, _STATUS] if ip else []
    return [_SETUP, _SHOW, *network, _EXPORT, _RESTORE, _QUIT]
