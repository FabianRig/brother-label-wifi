"""Opening the printer and getting USB access: the choice among several printers, the access
dialog of the guided flow, the grant after a lost access and the installation of the udev rule.

Every command goes through `system.run_command` and is shown in full before it runs; nothing
runs without a yes (the default is no). NixOS manages udev rules in its configuration, so
there the rule is only shown, never installed.
"""

import shlex
import time
from contextlib import ExitStack
from enum import Enum, auto
from pathlib import Path

from rich.console import Console

from brother_label_wifi import session as sessions
from brother_label_wifi import system, udev
from brother_label_wifi.exitcodes import EXIT_DONE, EXIT_ERROR, EXIT_STOPPED
from brother_label_wifi.sanitize import safe
from brother_label_wifi.transport import AccessDenied, find_printers
from brother_label_wifi.ui.prompter import Prompter
from brother_label_wifi.ui.render import say

clock = time.monotonic
sleep = time.sleep

MAX_OFFERS = 3  # how often the dialog is offered in total
PATIENCE = 5.0  # seconds to wait for access after a command succeeded
POLL = 0.25
TITLE = "Brother Label Wi-Fi"

_GRANT = ("grant", "Grant access now (until the printer is unplugged)")
_PERMANENT = ("permanent", "Set up permanent access (udev rule)")
_CANCEL = ("cancel", "Cancel")
NO_USER_NOTE = "The user name could not be determined, so access cannot be granted from here."


class Outcome(Enum):
    """How a step towards access ended."""

    DONE = auto()  # the commands ran and succeeded
    FAILED = auto()  # a command failed; it was reported
    CANCELLED = auto()  # the user declined; the commands are still to be shown
    STOPPED = auto()  # the user declined and was told what to do instead


def _show(console: Console, command: list[str]) -> None:
    """Print a command as it would be typed in a shell, indented."""
    say(console, f"  {shlex.join(command)}")


def _show_rule(console: Console) -> None:
    """Print the udev rule and where it belongs."""
    say(console, f"The rule (installed as {udev.RULE_PATH}):")
    say(console, udev.RULE.rstrip("\n"))


def _run_all(console: Console, commands: list[list[str]]) -> Outcome:
    """Run the commands one after the other; stop at the first that fails."""
    for command in commands:
        if (status := system.run_command(command)) != 0:
            say(console, f"The command failed (exit status {status}).", "red")
            return Outcome.FAILED
    return Outcome.DONE


def show_commands_to_copy(console: Console, dev_path: str) -> None:
    """Name both ways to get access, for the user to run on their own."""
    for line in udev.access_hint(dev_path):
        say(console, line)


def show_rule_setup(console: Console) -> None:
    """Show how to get the rule installed: the snippet on NixOS, else the rule and commands."""
    if system.is_nixos():
        say(console, "NixOS manages udev rules in its configuration. Add this to it:")
        say(console, udev.nixos_snippet())
        for number, step in enumerate(udev.nixos_steps(), 1):
            say(console, f"{number}. {step}")
        return
    _show_rule(console)
    say(console, f"To install it, save it as {udev.RULE_FILE} and run:")
    for command in udev.install_commands(Path(udev.RULE_FILE)):
        _show(console, command)


def grant_now(
    console: Console, prompter: Prompter, dev_path: str, note: str | None = None
) -> Outcome:
    """Offer the one-off grant: show the command, ask, run it exactly as shown."""
    if note:
        say(console, note, "yellow")
    if (user := udev.current_user()) is None:
        say(console, NO_USER_NOTE, "yellow")
        return Outcome.CANCELLED
    command = udev.grant_command(dev_path, user)
    say(console, "This runs:")
    _show(console, command)
    say(console, f"The access lasts {udev.GRANT_NOTE}.")
    if not prompter.confirm("Run it?", default=False):
        return Outcome.CANCELLED
    return _run_all(console, [command])


def grant_again(console: Console, prompter: Prompter, dev_path: str) -> bool:
    """After the printer reconnected: offer the grant again; True if it was done."""
    note = "The earlier access grant was lost because the printer reconnected."
    return grant_now(console, prompter, dev_path, note) is Outcome.DONE


def install_rule(console: Console, prompter: Prompter) -> Outcome:
    """Show the rule and the commands that install it, ask, run them (not for NixOS)."""
    _show_rule(console)
    with udev.staged_rule() as staged:
        commands = udev.install_commands(staged)
        say(console, "This runs:")
        for command in commands:
            _show(console, command)
        if not prompter.confirm("Run them?", default=False):
            return Outcome.CANCELLED
        outcome = _run_all(console, commands)
    if outcome is Outcome.DONE:
        say(console, "Rule installed.", "green")
    return outcome


def _permanent(console: Console, prompter: Prompter, dev_path: str) -> Outcome:
    """The permanent way: install the rule, or on NixOS show the configuration to add."""
    if not system.is_nixos():
        return install_rule(console, prompter)
    show_rule_setup(console)
    if udev.current_user() is None:
        say(console, NO_USER_NOTE, "yellow")
        return Outcome.STOPPED
    if not prompter.confirm("Grant access now as well, to continue right away?", default=False):
        say(console, "Once that is done, run this tool again.")
        return Outcome.STOPPED
    return grant_now(console, prompter, dev_path)


def offer_access(console: Console, prompter: Prompter, dev_path: str) -> Outcome:
    """Ask how to get access and carry it out."""
    if udev.current_user() is None:
        say(console, NO_USER_NOTE, "yellow")
        choices = [_PERMANENT, _CANCEL]
    else:
        choices = [_GRANT, _PERMANENT, _CANCEL]
    choice = prompter.select("How do you want to continue?", choices)
    if choice == "grant":
        return grant_now(console, prompter, dev_path)
    if choice == "permanent":
        return _permanent(console, prompter, dev_path)
    return Outcome.CANCELLED


def _open(
    stack: ExitStack, console: Console, device: str | None, patience: float
) -> sessions.Session:
    """Open the printer; while access is denied, try again for ``patience`` seconds."""
    deadline = clock() + patience
    while True:
        try:
            return stack.enter_context(sessions.open_session(device, console, warn_untested=False))
        except AccessDenied:
            if clock() >= deadline:
                raise
            sleep(POLL)


def open_granted(
    stack: ExitStack, console: Console, prompter: Prompter, device: str | None
) -> sessions.Session | None:
    """Open the printer; if access is denied, offer ways to get it (at most `MAX_OFFERS`).

    The session is closed with ``stack``. None means the user got no access and was told
    what to do; the caller ends the flow.
    """
    patience, offers = 0.0, 0
    while True:
        try:
            return _open(stack, console, device, patience)
        except AccessDenied as denied:
            error = denied
        if offers == MAX_OFFERS:
            show_commands_to_copy(console, error.device.dev_path)
            return None
        offers += 1
        say(console, safe(str(error)), "yellow")
        match offer_access(console, prompter, error.device.dev_path):
            case Outcome.DONE:
                patience = PATIENCE
            case Outcome.FAILED:
                patience = 0.0
            case Outcome.CANCELLED:
                show_commands_to_copy(console, error.device.dev_path)
                return None
            case Outcome.STOPPED:
                return None


def run_udev(console: Console, prompter: Prompter, install: bool) -> int:
    """The ``udev`` command: show how to install the rule, or with ``install`` do it.

    Returns the exit code (done, declined, or a command failed).
    """
    if not install or system.is_nixos():
        show_rule_setup(console)
        return EXIT_DONE
    match install_rule(console, prompter):
        case Outcome.DONE:
            return EXIT_DONE
        case Outcome.FAILED:
            return EXIT_ERROR
        case _:
            return EXIT_STOPPED


def open_printer(
    stack: ExitStack, console: Console, prompter: Prompter, device: str | None
) -> sessions.Session | None:
    """Show the title, let the user pick among several printers and open the chosen one.

    As with `open_granted`, the session is closed with ``stack`` and None means no access.
    """
    say(console, TITLE, "bold")
    return open_granted(stack, console, prompter, _choose_printer(prompter, device))


def _choose_printer(prompter: Prompter, device: str | None) -> str | None:
    """With several printers and no wanted one, let the user pick; else keep ``device``."""
    printers = find_printers(sessions.sysfs_root)
    if device is not None or len(printers) < 2:
        return device
    choices = [(d.id, safe(f"{d.product}  serial {d.serial or '-'}  ({d.id})")) for d in printers]
    return prompter.select("Several printers found. Which one?", choices)
