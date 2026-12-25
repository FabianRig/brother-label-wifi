"""Tests for platform detection."""

import subprocess
from pathlib import Path

from brother_label_wifi import system


def test_is_nixos_follows_the_marker_file(monkeypatch, tmp_path: Path) -> None:
    marker = tmp_path / "NIXOS"
    monkeypatch.setattr(system, "NIXOS_MARKER", marker)
    assert system.is_nixos() is False
    marker.touch()
    assert system.is_nixos() is True


def test_run_command_passes_the_argument_list_and_returns_the_status(monkeypatch) -> None:
    seen = []

    def run(argv, **kwargs):
        seen.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 3)

    monkeypatch.setattr(subprocess, "run", run)
    assert system.run_command(["sudo", "true"]) == 3
    assert seen == [(["sudo", "true"], {"check": False})]


def test_run_command_reports_a_missing_program_as_127(monkeypatch) -> None:
    def run(argv, **kwargs):
        raise FileNotFoundError(2, "No such file", argv[0])

    monkeypatch.setattr(subprocess, "run", run)
    assert system.run_command(["sudo", "true"]) == 127
