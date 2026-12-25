"""Command line interface: the main menu (no command) and the commands ``setup``, ``list``,
``show``, ``export``, ``restore``, ``status``, ``udev`` and ``help``.

Expected problems end as one red line and exit code 2.
"""

import functools
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from rich.text import Text

from brother_label_wifi import session as sessions
from brother_label_wifi.errors import EXPECTED_ERRORS, report_error
from brother_label_wifi.exitcodes import EXIT_ERROR, EXIT_STOPPED
from brother_label_wifi.sanitize import safe
from brother_label_wifi.session import open_session, read_snapshot
from brother_label_wifi.snapshot import save_backup, write_export
from brother_label_wifi.transport import find_printers, ignored_brother_devices
from brother_label_wifi.ui.access import run_udev
from brother_label_wifi.ui.actions import NO_ADDRESS, show_network_status, show_settings
from brother_label_wifi.ui.flow import run_setup
from brother_label_wifi.ui.menu import run_menu
from brother_label_wifi.ui.prompter import QuestionaryPrompter
from brother_label_wifi.ui.render import exported, say
from brother_label_wifi.ui.restore import run_restore

app = typer.Typer(
    help="Guide Brother label printers through Wi-Fi and network setup over USB.",
    add_completion=False,
    pretty_exceptions_show_locals=False,  # locals could hold the write job with the password
)

DeviceOption = Annotated[
    str | None,
    typer.Option(
        "--device", "-d", help="Serial number or bus:address of the printer (see 'list')."
    ),
]


def reporting_errors[**P](command: Callable[P, None]) -> Callable[P, None]:
    """Decorator: show expected errors as one red line on stderr and exit with code 2."""

    @functools.wraps(command)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> None:
        try:
            command(*args, **kwargs)
        except EXPECTED_ERRORS as error:
            report_error(error)
            raise typer.Exit(EXIT_ERROR) from error

    return wrapper


def chosen_device(ctx: typer.Context, device: str | None) -> str | None:
    """The printer wanted by ``--device`` before and/or after the command name.

    Two different values are refused instead of silently preferring one.
    """
    before = ctx.obj
    if before and device and before != device:
        raise typer.BadParameter(
            f"given twice with different values ({before!r} and {device!r})", param_hint="--device"
        )
    return device or before


# --- commands ----------------------------------------------------------------------------------


@app.callback(invoke_without_command=True)
def start(ctx: typer.Context, device: DeviceOption = None) -> None:
    """Open the main menu (run without a command)."""
    if ctx.invoked_subcommand is not None:
        ctx.obj = device  # the commands use it when they get no --device of their own
        return
    code = run_menu(Console(), QuestionaryPrompter(), device)
    if code:
        raise typer.Exit(code)


@app.command()
def setup(ctx: typer.Context, device: DeviceOption = None) -> None:
    """Guide the printer through Wi-Fi setup, without the main menu."""
    code = run_setup(Console(), QuestionaryPrompter(), chosen_device(ctx, device))
    if code:
        raise typer.Exit(code)


@app.command("list")
@reporting_errors
def list_printers() -> None:
    """List connected Brother label printers (no device access needed)."""
    console = Console()
    printers = find_printers(sessions.sysfs_root)
    if not printers:
        console.print("No Brother label printer found.")
    else:
        table = Table("Model", "Serial", "Bus:Address", "Device")
        for info in printers:
            table.add_row(
                Text(safe(info.product)),
                Text(safe(info.serial or "–")),
                Text(info.id),
                Text(info.dev_path),
            )
        console.print(table)
    for name in ignored_brother_devices(sessions.sysfs_root):
        console.print(Text(safe(f"Ignored (not a label printer): {name}"), style="dim"))


@app.command()
@reporting_errors
def show(ctx: typer.Context, device: DeviceOption = None) -> None:
    """Show the printer's current network settings."""
    console = Console()
    with open_session(chosen_device(ctx, device), console) as session:
        snapshot = read_snapshot(session)
    show_settings(console, snapshot)


@app.command()
@reporting_errors
def export(
    ctx: typer.Context,
    file: Annotated[Path | None, typer.Argument(help="Target file; omit to make a backup.")] = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite an existing file.")] = False,
    device: DeviceOption = None,
) -> None:
    """Save the printer's settings (never the password) to a file or the backup folder."""
    console = Console()
    with open_session(chosen_device(ctx, device), console) as session:
        snapshot = read_snapshot(session)
    if file is None:
        file = save_backup(snapshot)
    else:
        write_export(snapshot, file, force)
    exported(console, file)


@app.command()
def restore(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument(help="A backup or export file.")],
    device: DeviceOption = None,
) -> None:
    """Write the settings of a backup or export file back to the printer."""
    code = run_restore(Console(), QuestionaryPrompter(), file, chosen_device(ctx, device))
    if code:
        raise typer.Exit(code)


@app.command()
@reporting_errors
def status(
    ctx: typer.Context,
    host: Annotated[
        str | None,
        typer.Argument(help="Address of the printer; omit to read it over USB."),
    ] = None,
    device: DeviceOption = None,
) -> None:
    """Show the printer's status (tape, errors) over the network using SNMP."""
    console = Console()
    if host is None:
        with open_session(chosen_device(ctx, device), console) as session:
            host = session.printer.current_ip()  # USB is closed before the network query
        if host is None:
            say(console, NO_ADDRESS, "yellow")
            raise typer.Exit(EXIT_STOPPED)
    if not show_network_status(console, host):
        raise typer.Exit(EXIT_STOPPED)


@app.command()
@reporting_errors
def udev(
    install: Annotated[
        bool, typer.Option("--install", help="Install the rule (asks first, uses sudo).")
    ] = False,
) -> None:
    """Show how to give your user access to the printer over USB (the udev rule)."""
    code = run_udev(Console(), QuestionaryPrompter(), install)
    if code:
        raise typer.Exit(code)


@app.command(name="help")
def show_help(
    ctx: typer.Context,
    command: Annotated[
        str | None, typer.Argument(metavar="COMMAND", help="Command to describe.")
    ] = None,
) -> None:
    """Show help for the tool or one command."""
    root = ctx.parent
    assert root is not None  # ``help`` is always a subcommand
    if command is None:
        typer.echo(root.get_help())
        return
    found = root.command.get_command(root, command)  # type: ignore[attr-defined]
    if found is None:
        root.fail(f"No such command {command!r}.")
    typer.echo(typer.Context(found, info_name=command, parent=root).get_help())


def main() -> None:
    """Entry point of the ``brother-label-wifi`` command."""
    app()
