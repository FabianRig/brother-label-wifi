"""The actions of the main menu that do not write: show, ping, status, export, pick a backup.

Ctrl+C in an action goes back to the main menu (see `menu`).
"""

from pathlib import Path

from rich.console import Console
from rich.text import Text

from brother_label_wifi import connection, snmp
from brother_label_wifi import session as sessions
from brother_label_wifi.errors import EXPECTED_ERRORS, report_error
from brother_label_wifi.sanitize import safe
from brother_label_wifi.snapshot import (
    Snapshot,
    file_model_name,
    parse_backup_name,
    recent_backups,
    write_export,
)
from brother_label_wifi.ui.prompter import Prompter
from brother_label_wifi.ui.render import CHECK, DASH, exported, say, settings_table, status_panel

NO_ADDRESS = f"The printer has no network address {DASH} is it connected to Wi-Fi?"
NO_SNMP_ANSWER = f"No SNMP answer from {{host}} {DASH} is this computer in the same network?"
_OTHER = ("other", "Other file…")


def show_settings(console: Console, snapshot: Snapshot) -> None:
    """Print the model, serial number and settings of ``snapshot``."""
    console.print(Text(safe(f"{snapshot.model}  serial {snapshot.serial or '–'}"), style="bold"))
    console.print(settings_table(snapshot.settings, snapshot.info))


def ping(console: Console, ip: str) -> None:
    """Ping the printer once and say whether it answered."""
    if connection.ping(ip):
        say(console, f"{CHECK} {ip} answers", "green")
    else:
        say(console, f"No answer from {ip}", "yellow")


def show_network_status(console: Console, host: str) -> bool:
    """Read the printer's status over SNMP and show it; say so if there is no answer."""
    status = snmp.read_network_status(host)
    if status is None:
        say(console, NO_SNMP_ANSWER.format(host=host), "yellow")
        return False
    console.print(status_panel(status, host))
    return True


def export_settings(console: Console, prompter: Prompter, session: sessions.Session) -> None:
    """Export the printer's current settings, by default to the home folder.

    Asks before replacing a file and reports failures.
    """
    answer = prompter.text(
        "Export to",
        default=f"~/{file_model_name(session.profile.name)}-settings.json",
        validate=_export_target,
    )
    path = _typed_path(answer)
    overwrite = path.exists()
    if overwrite and not prompter.confirm("Overwrite?", default=False):
        return
    try:
        write_export(sessions.read_snapshot(session), path, overwrite)
    except FileExistsError:
        say(
            console,
            f"{path} already exists now (created in the meantime); nothing was exported.",
            "yellow",
        )
    except EXPECTED_ERRORS as error:
        report_error(error)
    else:
        exported(console, path)


def choose_backup(prompter: Prompter, model: str) -> Path:
    """Let the user pick one of the newest backups of ``model``, or name another file."""
    backups = recent_backups(model)
    if backups:
        choices = [(str(path), _backup_title(path, model)) for path in backups]
        choice = prompter.select("Restore which backup?", [*choices, _OTHER])
        if choice != _OTHER[0]:
            return Path(choice)
    answer = prompter.text("Backup or export file", validate=_existing_file)
    return _typed_path(answer)


def _typed_path(value: str) -> Path:
    """The path the user typed, with ``~`` expanded."""
    return Path(value.strip()).expanduser()


def _export_target(value: str) -> str | None:
    """Inline check of an export path: it must be given and must not be a folder."""
    if not value.strip():
        return "Enter a file name"
    return "That is a folder" if _typed_path(value).is_dir() else None


def _existing_file(value: str) -> str | None:
    """Inline check of a path: it must name an existing file."""
    return None if _typed_path(value).is_file() else "File not found"


def _backup_title(path: Path, model: str) -> str:
    """When a backup was taken, e.g. "2026-12-25 08:16:22", with its number if not the first."""
    parsed = parse_backup_name(path.name, model)
    if parsed is None:  # recent_backups only returns names it could parse
        return path.name
    taken, number = parsed
    title = taken.strftime("%Y-%m-%d %H:%M:%S")
    return title if number == 1 else f"{title} ({number})"
