"""Tests for the shared send step."""

from pathlib import Path

import pytest
from fakes import FakePrinter
from rich.console import Console

from brother_label_wifi import fields
from brother_label_wifi.models import KNOWN
from brother_label_wifi.printer import Printer
from brother_label_wifi.session import Session
from brother_label_wifi.transport import DeviceInfo
from brother_label_wifi.ui.outcome import Progress, Stage, guarded
from brother_label_wifi.ui.writeflow import send


def test_sending_nothing_is_refused_before_any_stage_is_set() -> None:
    transport = FakePrinter({})
    profile = KNOWN["PT-P750W"]
    info = DeviceInfo(3, 5, 0x2062, "PT-P750W", "ABC")
    session = Session(info, profile, Printer(transport, profile))
    progress = Progress()
    with pytest.raises(ValueError, match="nothing to send"):
        send(session, [], progress)
    assert progress.stage is Stage.BEFORE and transport.jobs == []


def _session(transport: FakePrinter) -> Session:
    profile = KNOWN["PT-P750W"]
    info = DeviceInfo(3, 5, 0x2062, "PT-P750W", "ABC")
    return Session(info, profile, Printer(transport, profile))


def _failing_after_send(progress: Progress) -> None:
    send(_session(FakePrinter({})), [(fields.APPLY, "1")], progress)
    raise RuntimeError("unexpected")


def test_unexpected_error_after_sending_names_the_backup_and_is_raised_again() -> None:
    console = Console(record=True, width=200)
    progress = Progress(backup=Path("/state/backup.json"))
    with pytest.raises(RuntimeError, match="unexpected"):
        guarded(console, _failing_after_send, progress)
    output = console.export_text()
    assert "The state of the settings is unclear. Backup: /state/backup.json" in output
    assert "brother-label-wifi restore /state/backup.json" in output


def test_unexpected_error_in_a_nested_guard_is_reported_once() -> None:
    console = Console(record=True, width=200)
    outer = Progress(backup=Path("/state/backup.json"), stage=Stage.SENT)
    with pytest.raises(RuntimeError):
        guarded(console, lambda own: guarded(console, _failing_after_send, own), outer)
    assert console.export_text().count("Backup: /state/backup.json") == 1


def test_unexpected_error_before_sending_is_raised_without_a_message() -> None:
    console = Console(record=True, width=200)

    def failing(progress: Progress) -> None:
        raise RuntimeError("unexpected")

    with pytest.raises(RuntimeError):
        guarded(console, failing)
    assert console.export_text() == ""


def test_the_backup_of_a_progress_is_there_once_asked_for() -> None:
    assert Progress(backup=Path("/state/backup.json")).backup_file == Path("/state/backup.json")
    with pytest.raises(AssertionError, match="a backup is always made before the first write"):
        _ = Progress().backup_file
