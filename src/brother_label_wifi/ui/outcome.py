"""What is known when a setup or restore stops: how far the write got, and what to say.

The write is always preceded by a backup (named in `Progress`). Whatever stops the work, the
messages say truthfully how far the write got.
"""

import shlex
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path
from typing import Literal

from rich.console import Console

from brother_label_wifi.errors import EXPECTED_ERRORS, report_error
from brother_label_wifi.exitcodes import EXIT_ERROR, EXIT_STOPPED
from brother_label_wifi.transport import DeviceGone
from brother_label_wifi.ui.prompter import SetupCancelled
from brother_label_wifi.ui.render import DASH, home_relative, say


class Stage(Enum):
    """How far the write got."""

    BEFORE = auto()  # nothing was sent
    WRITING = auto()  # the write job is being sent; the printer may have part of it
    SENT = auto()  # the whole job was written to the printer


@dataclass
class Progress:
    """How far a setup or restore got, so that an interruption can say what state to expect."""

    backup: Path | None = None
    stage: Stage = Stage.BEFORE

    @property
    def backup_file(self) -> Path:
        """The backup; only asked for once something may have been written, so it exists."""
        assert self.backup is not None, "a backup is always made before the first write"
        return self.backup


type _Cause = Literal["cancel", "gone", "denied", "error"]

# What is known when the setup stops, by cause and by how far the write got.
_STOPPED: dict[tuple[_Cause, Stage], str] = {
    ("cancel", Stage.BEFORE): f"\nCancelled {DASH} nothing was changed.",
    ("cancel", Stage.WRITING): f"\nCancelled {DASH} the settings may be incomplete.",
    ("cancel", Stage.SENT): f"\nCancelled {DASH} settings were already written.",
    ("gone", Stage.BEFORE): f"Printer disconnected {DASH} nothing was changed.",
    ("gone", Stage.WRITING): (
        f"Printer disconnected while writing {DASH} the settings may be incomplete."
    ),
    ("gone", Stage.SENT): (
        f"Printer disconnected after the settings were sent {DASH} their state is unclear."
    ),
    ("denied", Stage.SENT): (
        f"Could not reopen the printer after the settings were sent {DASH} their state is unclear."
    ),
    ("error", Stage.WRITING): "The settings may be incomplete.",
    ("error", Stage.SENT): "The state of the settings is unclear.",
}


# Added to an unexpected exception once its meaning for the settings was shown.
_REPORTED = "What this means for the printer's settings is shown above."


def restore_command(backup: Path) -> str:
    """The command that restores ``backup``, quoted for pasting into a shell."""
    return f"`brother-label-wifi restore {shlex.quote(str(backup))}`"


def stopped(console: Console, progress: Progress, cause: _Cause) -> None:
    """Say why the setup stopped and what that means; once something was written, name the backup.

    ``cause`` is "cancel", "gone", "denied" or "error" (an error that was reported already).
    """
    text = _STOPPED.get((cause, progress.stage))
    if text is None:
        return
    if progress.stage is Stage.BEFORE:
        say(console, text)
        return
    say(console, f"{text} Backup: {home_relative(progress.backup_file)}")
    if (cause, progress.stage) != ("cancel", Stage.SENT):
        restore = restore_command(progress.backup_file)
        if cause == "denied":  # restoring needs the same access that was just refused
            note = f"Please grant access first (see `brother-label-wifi udev`), then run {restore}."
            say(console, note)
        else:
            say(console, f"Reconnect it and run {restore}.")


def nothing_changed(console: Console) -> int:
    """Say that nothing was written and stop."""
    say(console, "Nothing was changed.")
    return EXIT_STOPPED


def guarded[T](
    console: Console, body: Callable[[Progress], T], progress: Progress | None = None
) -> T | int:
    """Run ``body`` with a fresh `Progress` (or the given one); turn Ctrl+C, a cancelled setup, a
    vanished device and expected errors into a truthful message and an exit code (1 cancelled,
    2 error).

    Any other exception is raised again; once something was sent, the message about the state
    of the settings and the backup comes first.
    """
    progress = progress or Progress()
    try:
        return body(progress)
    except (KeyboardInterrupt, SetupCancelled):
        stopped(console, progress, "cancel")
        return EXIT_STOPPED
    except DeviceGone:
        stopped(console, progress, "gone")
        return EXIT_ERROR
    except EXPECTED_ERRORS as error:
        report_error(error)
        stopped(console, progress, "error")
        return EXIT_ERROR
    except Exception as error:  # a bug: say what it means for the settings, then let it show
        if progress.stage is not Stage.BEFORE and _REPORTED not in getattr(error, "__notes__", []):
            stopped(console, progress, "error")
            error.add_note(_REPORTED)  # an outer guard must not say it again
        raise
