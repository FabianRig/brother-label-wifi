"""Sending a write job and waiting for the printer to join the network afterwards.

Setup and restore share this: what stops the work is reported by `outcome`. Both end once
the outcome is reported; the main menu offers what can be done next.
"""

import time
from collections.abc import Callable
from functools import partial

from rich.console import Console

from brother_label_wifi import connection
from brother_label_wifi import session as sessions
from brother_label_wifi.codecs import Value
from brother_label_wifi.errors import report_error
from brother_label_wifi.exitcodes import EXIT_DONE, EXIT_ERROR, EXIT_STOPPED
from brother_label_wifi.pjl import Assignment
from brother_label_wifi.printer import Printer
from brother_label_wifi.sanitize import safe
from brother_label_wifi.transport import AccessDenied, TransportError
from brother_label_wifi.ui.access import MAX_OFFERS, grant_again
from brother_label_wifi.ui.ipv4 import STATIC
from brother_label_wifi.ui.outcome import Progress, Stage, restore_command, stopped
from brother_label_wifi.ui.prompter import Prompter, or_back
from brother_label_wifi.ui.render import CHECK, DASH, home_relative, say, section

clock = time.monotonic
sleep = time.sleep


def accept_untested(console: Console, prompter: Prompter) -> bool:
    """Warn about a model that was not tested; ask whether to go on."""
    say(
        console,
        f"Untested model {DASH} only settings that mean the same on all models are offered.",
        "yellow",
    )
    return prompter.confirm("Continue anyway?", default=False)


def send(session: sessions.Session, assignments: list[Assignment], progress: Progress) -> None:
    """Send the job. A USB problem while the answer is read still means the job was written."""
    if not assignments:
        raise ValueError("There is nothing to send")

    def delivered() -> None:
        progress.stage = Stage.SENT

    progress.stage = Stage.WRITING
    try:
        session.printer.send(assignments, on_delivered=delivered)
    except TransportError:
        if progress.stage is not Stage.SENT:
            raise


_KEEP = ("keep", "Keep waiting")
_RESTART = ("restart", "Restart printer")
_RESTORE = ("restore", "Restore backup")
_LEAVE = ("leave", "Leave as is")
_NOT_CONNECTED_HINT = (
    "The printer has not reported an address yet. This is expected if the network is out of reach."
)


class AfterWrite:
    """Waiting for the printer to join the network after the write, and what to do next."""

    def __init__(
        self,
        console: Console,
        prompter: Prompter,
        session: sessions.Session,
        progress: Progress,
        target: dict[str, Value],
        on_restore: Callable[[], int | None] | None = None,
        restart_advised: bool = False,
    ) -> None:
        """``target`` holds the settings that were written. ``on_restore``, if given, offers to
        restore a backup while there is no address; its result is the exit code, or None if the
        user declined and the menu should come back. ``restart_advised`` says that the changes only
        take full effect after a restart; it is offered once, when the printer has an address."""
        self.console, self.prompter, self.session = console, prompter, session
        self.progress, self.on_restore = progress, on_restore
        self._restart_pending = restart_advised
        self.ssid = safe(str(target["wifi.ssid"]))
        # A static address is reported whether or not the printer joined the network.
        self.static = target.get("ipv4.method") == STATIC
        self.denied: AccessDenied | None = None  # why the last attempt to reopen failed
        self.grants = 0  # how often access was offered again after a lost grant

    def run(self) -> int:
        """Wait, offer a restart (if advised) or what to do while there is no address, then
        report the outcome: 0 joined, 1 left without an address, 2 an error."""
        section(self.console, "Network")
        ip = self._wait(f"Waiting for the printer to join {self.ssid}…")
        if ip is not None and self._restart_accepted():
            ip = self._wait(None)
        while ip is None:
            if self.denied is not None:
                if not self._regrant(self.denied):
                    return self._access_refused()
                ip = self._wait("Waiting for the printer…")
                continue
            if not self._reachable():
                if self.denied is not None:  # it is back but may not be opened
                    continue
                return self._unreachable()
            choice = self._ask_not_connected()
            if choice == "restore" and self.on_restore is not None:
                if (code := self.on_restore()) is not None:
                    return code
                continue
            if choice == "leave":
                backup = home_relative(self.progress.backup_file)
                say(self.console, f"Not connected. Settings are written. Backup: {backup}")
                break
            if choice == "keep":
                ip = self._wait(None)
                continue
            self._restart()  # if this fails, the wait below decides whether the printer is back
            ip = self._wait(None)
        if ip is not None:
            return self._joined(ip)
        return EXIT_STOPPED

    def _joined(self, ip: str) -> int:
        """Say what the address tells; the setup is done."""
        if self.static:
            say(
                self.console,
                f"The printer reports its Wi-Fi radio on with the static address {ip}; "
                f"joining {self.ssid} could not be confirmed.",
                "yellow",
            )
            restore = restore_command(self.progress.backup_file)
            say(self.console, f"Ping it to check. If it does not answer, run {restore}.")
        else:
            say(self.console, f"{CHECK} Connected, IP {ip}", "green")
        return EXIT_DONE

    def _restart_accepted(self) -> bool:
        """Offer once to restart the printer; if accepted, restart it. True if it was sent."""
        if not self._restart_pending:
            return False
        self._restart_pending = False
        question = "Restart the printer now so it takes the new network settings?"
        if not or_back(partial(self.prompter.confirm, question, default=True), False):
            return False  # declined, or Ctrl+C
        return self._restart()

    def _ask_not_connected(self) -> str:
        """Say that there is no address yet and ask what to do; Ctrl+C means "Leave as is"."""
        say(self.console, _NOT_CONNECTED_HINT, "yellow")
        choices = [_KEEP, _RESTART, *([_RESTORE] if self.on_restore else []), _LEAVE]
        return or_back(partial(self.prompter.select, "What now?", choices), _LEAVE[0])

    def _wait(self, announcement: str | None) -> str | None:
        """Wait until the printer has an address; None if it has none by the deadline."""
        if announcement:
            say(self.console, announcement)
        self.denied = None
        try:
            with self.console.status("Checking the connection…") as status:
                return connection.wait_for_connection(
                    self.session.printer,
                    clock=clock,
                    sleep=sleep,
                    reopen=self._reopen,
                    on_remaining=lambda n: status.update(f"Checking the connection… {n} s left"),
                )
        except AccessDenied as error:  # no use waiting on: the device may not be opened
            self.denied = error
            return None

    def _reopen(self) -> Printer | None:
        """The printer after it came back on USB, or None while it is not."""
        return self.session.printer if sessions.reopen_session(self.session) else None

    def _reachable(self) -> bool:
        """Whether the printer answers over USB, if need be after opening it once more.

        If it is back but may not be opened, ``denied`` says why.
        """
        if self._answers():
            return True
        try:
            reopened = sessions.reopen_session(self.session)
        except AccessDenied as error:
            self.denied = error
            return False
        return reopened and self._answers()

    def _answers(self) -> bool:
        """Whether the printer answers over USB right now."""
        try:
            self.session.printer.radio_on()
        except TransportError:
            return False
        return True

    def _restart(self) -> bool:
        """Restart the printer; True if the command could be sent, else say that it was not."""
        try:
            self.session.printer.restart()
        except TransportError:
            say(self.console, "Could not restart the printer.", "yellow")
            return False
        say(self.console, "Restarting the printer…")
        return True

    def _unreachable(self) -> int:
        """Report that the printer cannot be reached over USB; what was written is unclear."""
        where = self.session.info.dev_path
        note = f"The printer is not reachable over USB (last seen at {where})."
        say(self.console, note, "red")
        stopped(self.console, self.progress, "gone")
        return EXIT_ERROR

    def _regrant(self, denied: AccessDenied) -> bool:
        """Offer to grant access again (at most `MAX_OFFERS` times); True if it was done."""
        if self.grants >= MAX_OFFERS:
            return False
        self.grants += 1
        return grant_again(self.console, self.prompter, denied.device.dev_path)

    def _access_refused(self) -> int:
        """Report that the reopened device may not be opened, with the backup."""
        if self.denied is not None:
            report_error(self.denied)
        stopped(self.console, self.progress, "denied")
        return EXIT_ERROR
