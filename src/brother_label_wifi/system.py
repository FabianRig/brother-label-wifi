"""Facts about the operating system the tool runs on, and the one place that runs commands."""

import subprocess
from pathlib import Path

NIXOS_MARKER = Path("/etc/NIXOS")  # exists on NixOS only
_NOT_FOUND = 127  # exit status shells use for a program that does not exist


def is_nixos() -> bool:
    """True if the tool runs on NixOS."""
    return NIXOS_MARKER.exists()


def run_command(argv: list[str]) -> int:
    """Run a command with the terminal as its input and output; return its exit status.

    The argument list is run as is, without a shell. A program that does not exist gives 127.
    """
    try:
        return subprocess.run(argv, check=False).returncode
    except FileNotFoundError:
        return _NOT_FOUND
