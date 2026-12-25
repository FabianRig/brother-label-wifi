"""The guided setup: the ``setup`` command and the "Set up Wi-Fi" item of the main menu.

Back up the printer's settings, ask for the wanted ones, write them and wait for the printer
to join the network. A backup always exists before the first write, and the Wi-Fi password
only travels inside `Secret`.
"""

from contextlib import ExitStack
from dataclasses import replace

from rich.console import Console

from brother_label_wifi import session as sessions
from brother_label_wifi.errors import report_error
from brother_label_wifi.exitcodes import EXIT_DONE, EXIT_ERROR
from brother_label_wifi.pjl import Assignment
from brother_label_wifi.security import offered
from brother_label_wifi.snapshot import Snapshot, save_backup
from brother_label_wifi.ui.access import open_printer
from brother_label_wifi.ui.outcome import Progress, guarded, nothing_changed
from brother_label_wifi.ui.prompter import Prompter
from brother_label_wifi.ui.render import backed_up, found_on_usb, say
from brother_label_wifi.ui.restore import Stopped, restore_snapshot
from brother_label_wifi.ui.wizard import WizardOptions, WizardResult, run_wizard
from brother_label_wifi.ui.writeflow import AfterWrite, accept_untested, send
from brother_label_wifi.writeplan import (
    PasswordRequired,
    build_assignments,
    node_name_assignments,
    restart_advised,
)


def run_setup(console: Console, prompter: Prompter, device: str | None) -> int:
    """Find and open the printer, then run the guided setup on it.

    Returns the exit code (0 done, 1 stopped or not connected, 2 error).
    """

    def body(progress: Progress) -> int:
        with ExitStack() as stack:
            session = open_printer(stack, console, prompter, device)
            if session is None:
                return EXIT_ERROR
            say(console, found_on_usb(session.profile.name), "green")
            return setup_on(console, prompter, session)

    return guarded(console, body)


def setup_on(console: Console, prompter: Prompter, session: sessions.Session) -> int:
    """Run the guided setup on the opened printer; return the exit code as `run_setup` does."""
    return guarded(console, lambda progress: _setup(console, prompter, session, progress))


def _setup(
    console: Console, prompter: Prompter, session: sessions.Session, progress: Progress
) -> int:
    """Confirm an untested model, back up, ask, then write and wait."""
    if not session.profile.tested and not accept_untested(console, prompter):
        return nothing_changed(console)
    snapshot = sessions.read_snapshot(session)
    progress.backup = save_backup(snapshot)
    backed_up(console, progress.backup)
    options = WizardOptions(
        offered(
            session.profile.table,
            session.printer.supports_auth,
            snapshot.settings.get("wifi.security"),
        ),
        extended=session.profile.tested,
    )
    result = run_wizard(snapshot.settings, options, prompter, console)
    if result is None:
        return nothing_changed(console)
    if result.nothing_to_write:
        return EXIT_DONE
    return _write_and_follow(console, prompter, session, snapshot, result, progress)


def _write_and_follow(
    console: Console,
    prompter: Prompter,
    session: sessions.Session,
    backup: Snapshot,
    result: WizardResult,
    progress: Progress,
) -> int:
    """Send the changes, then follow up as `_follow` does.

    ``backup`` is the state read before the write. A new node name is not part of the write;
    `AfterWrite` sends it on its own and restarts.
    """
    try:
        assignments = build_assignments(
            backup.settings, result.target, session.profile.table, result.password
        )
    except (PasswordRequired, ValueError) as error:
        report_error(error)
        nothing_changed(console)
        return EXIT_ERROR
    node_name = node_name_assignments(backup.settings, result.target)
    if not (assignments or node_name):
        say(console, "No changes.")
        return EXIT_DONE
    if assignments:
        send(session, assignments, progress)
    return _follow(console, prompter, session, backup, result, progress, node_name)


def _follow(
    console: Console,
    prompter: Prompter,
    session: sessions.Session,
    backup: Snapshot,
    result: WizardResult,
    progress: Progress,
    node_name: list[Assignment],
) -> int:
    """After the write: send a new node name and restart, or wait for the network; report.

    The not-connected menu can restore ``backup``, the state read before the write.
    """

    def restore_backup() -> int | None:
        # Until the restore has its own backup, an interruption must name what was written.
        outcome = guarded(
            console,
            lambda own: restore_snapshot(console, prompter, session, backup, own),
            replace(progress),
        )
        return None if isinstance(outcome, Stopped) else outcome

    return AfterWrite(
        console,
        prompter,
        session,
        progress,
        result.target,
        restore_backup,
        restart_advised(result.changes),
        node_name,
    ).run()
