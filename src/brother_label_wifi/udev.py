"""The udev rule that lets the logged-in user open Brother USB devices, and the commands to
install it or to grant access once.

Nothing here runs a command; it only builds texts and argument lists.
"""

import getpass
import os
import pwd
import shlex
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

RULE_FILE = "70-brother-label-wifi.rules"  # must sort before 73-seat-late, which applies uaccess
RULE_PATH = Path("/etc/udev/rules.d") / RULE_FILE
RULE = (
    "# brother-label-wifi: USB access to Brother devices for the logged-in user and group lp\n"
    'SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="04f9", '
    'TAG+="uaccess", GROUP="lp", MODE="0660"\n'
)
UDEV_COMMAND = "brother-label-wifi udev"
GRANT_NOTE = "until the printer is unplugged or restarted"


def install_commands(rule_file: Path) -> list[list[str]]:
    """Commands that install the rule from ``rule_file`` and make udev apply it right away."""
    return [
        ["sudo", "install", "-m", "0644", str(rule_file), str(RULE_PATH)],
        ["sudo", "udevadm", "control", "--reload-rules"],
        [
            "sudo",
            "udevadm",
            "trigger",
            "--action=add",
            "--subsystem-match=usb",
            "--attr-match=idVendor=04f9",
        ],
    ]


@contextmanager
def staged_rule() -> Iterator[Path]:
    """A temporary file holding the rule, for `install_commands`; removed afterwards."""
    with tempfile.TemporaryDirectory(prefix="brother-label-wifi-") as folder:
        path = Path(folder) / RULE_FILE
        path.write_text(RULE, encoding="utf-8")
        yield path


def current_user() -> str | None:
    """The name of the user that runs the tool, or None if it cannot be determined.

    The user database comes first: it names the process owner, who needs the access, while
    the login name from the environment can be another user's (after ``su``, for instance).
    """
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        pass
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return None


def grant_command(dev_path: str, user: str | None = None) -> list[str]:
    """The command that hands the device to the current user, until it is re-enumerated.

    If the user name is unknown it reads ``$USER``: fine to show, not to run (see `current_user`).
    """
    return ["sudo", "chown", user or current_user() or "$USER", dev_path]


def access_hint(dev_path: str) -> list[str]:
    """The two ways to get access as lines of text: a quick one and the permanent one."""
    grant = shlex.join(grant_command(dev_path)).replace("'$USER'", "$USER")  # unquoted: a hint
    return [
        f"Quick fix ({GRANT_NOTE}):",
        f"  {grant}",
        "Permanent fix:",
        f"  {UDEV_COMMAND}    shows the rule and how to install it",
    ]


def nixos_snippet() -> str:
    """The NixOS configuration that installs the rule.

    It is a udev package, not ``extraRules``: those end up after the step that applies
    ``uaccess``.
    """
    body = "".join(f"    {line}\n" for line in RULE.splitlines())
    return (
        "services.udev.packages = [\n"
        f"  (pkgs.writeTextDir \"lib/udev/rules.d/{RULE_FILE}\" ''\n"
        f"{body}"
        "  '')\n"
        "];"
    )


def nixos_steps() -> list[str]:
    """What to do with the snippet on NixOS."""
    return [
        "Add the snippet to your configuration.nix.",
        "Run: sudo nixos-rebuild switch",
        "Unplug the printer and plug it in again.",
    ]
