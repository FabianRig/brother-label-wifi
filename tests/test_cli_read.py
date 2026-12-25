"""Tests for the read-only commands against a simulated printer and sysfs."""

import json
from pathlib import Path

import pytest
from fakes import SAMPLE_VALUES, FakePrinter, make_sysfs
from rich.console import Console
from typer.testing import CliRunner

from brother_label_wifi import cli, fields, session
from brother_label_wifi import snapshot as snapshot_module
from brother_label_wifi.models import KNOWN
from brother_label_wifi.pjl import inquire_job
from brother_label_wifi.printer import Printer, take_snapshot
from brother_label_wifi.transport import DeviceGone, DeviceInfo

INFO = DeviceInfo(3, 5, 0x2062, "PT-P750W", "ABC123")
runner = CliRunner()
ENV = {"COLUMNS": "120", "NO_COLOR": "1"}

P750W = {
    "name": "3-1",
    "vendor": "04f9",
    "product_id": "2062",
    "product": "PT-P750W",
    "bus": 3,
    "address": 5,
    "serial": "ABC123",
}
SECOND = P750W | {"name": "3-2", "address": 6, "serial": "XYZ789"}
MFC = {
    "name": "1-4",
    "vendor": "04f9",
    "product_id": "0100",
    "product": "MFC-L2710DW",
    "bus": 1,
    "address": 4,
    "serial": "MFC1",
}


@pytest.fixture
def printer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakePrinter:
    """One P750W in sysfs, one multifunction device, a fake transport."""
    fake = FakePrinter(SAMPLE_VALUES)
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [P750W, MFC]))
    monkeypatch.setattr(session, "transport_factory", lambda info: fake)
    return fake


def run(*args: str):
    return runner.invoke(cli.app, list(args), env=ENV)


def test_list_shows_printer_and_ignored_mfc(printer: FakePrinter) -> None:
    result = run("list")
    assert result.exit_code == 0
    assert "PT-P750W" in result.output and "ABC123" in result.output
    assert "3:5" in result.output
    assert "MFC-L2710DW" in result.output
    assert printer.jobs == []  # list never talks to the device


def test_show_has_ssid_and_no_password_row_value(printer: FakePrinter) -> None:
    result = run("show")
    assert result.exit_code == 0
    assert "MyWifi" in result.output and "192.168.1.50" in result.output
    assert "Password" not in result.output
    assert printer.closed


def test_export_writes_file(printer: FakePrinter, tmp_path: Path) -> None:
    target = tmp_path / "out.json"
    result = run("export", str(target))
    assert result.exit_code == 0
    data = json.loads(target.read_text())
    assert data["settings"]["wifi.ssid"] == "MyWifi"
    assert "password" not in target.read_text().lower()


def test_export_without_file_makes_a_backup(
    printer: FakePrinter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    result = run("export")
    assert result.exit_code == 0
    [saved] = (tmp_path / "state" / "brother-label-wifi").glob("*.json")
    assert saved.name in result.output.replace("\n", "")


def test_export_refuses_overwrite_and_force_replaces(printer: FakePrinter, tmp_path: Path) -> None:
    target = tmp_path / "out.json"
    target.write_text("old")
    result = run("export", str(target))
    assert result.exit_code == 2
    assert "already exists" in result.output and "--force" in result.output
    assert "Traceback" not in result.output
    assert target.read_text() == "old"
    assert run("export", str(target), "--force").exit_code == 0
    assert "MyWifi" in target.read_text()


def test_no_printer_message(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [MFC]))
    result = run("show")
    assert result.exit_code == 2
    assert "Error: No Brother label printer found" in result.output
    assert "ignored" in result.output


def test_ambiguous_without_device_option_lists_choices(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fake = FakePrinter(SAMPLE_VALUES)
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [P750W, SECOND]))
    monkeypatch.setattr(session, "transport_factory", lambda info: fake)
    result = run("show")
    assert result.exit_code == 2
    assert "ABC123" in result.output and "XYZ789" in result.output and "--device" in result.output
    assert run("show", "--device", "XYZ789").exit_code == 0
    assert run("show", "-d", "3:6").exit_code == 0


def test_access_denied_suggests_udev(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from brother_label_wifi.transport import AccessDenied, DeviceInfo

    def denied(info: DeviceInfo):
        raise AccessDenied(info)

    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [P750W]))
    monkeypatch.setattr(session, "transport_factory", denied)
    result = run("show")
    assert result.exit_code == 2
    assert "/dev/bus/usb/003/005" in result.output
    assert "brother-label-wifi udev" in result.output


def test_device_gone_is_a_calm_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = FakePrinter(SAMPLE_VALUES, gone_after_writes=1)
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [P750W]))
    monkeypatch.setattr(session, "transport_factory", lambda info: fake)
    result = run("show")
    assert result.exit_code == 2
    assert "Error: fake printer is gone" in result.output
    assert "Traceback" not in result.output
    assert fake.closed


def test_unsupported_model_is_a_calm_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    other = P750W | {"product": "PT-X999"}
    fake = FakePrinter(SAMPLE_VALUES, status=None)
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [other]))
    monkeypatch.setattr(session, "transport_factory", lambda info: fake)
    result = run("show")
    assert result.exit_code == 2
    assert "Error: Cannot identify" in result.output
    assert fake.closed


def test_help_lists_read_commands() -> None:
    output = run("--help").output
    for name in ("list", "show", "export"):
        assert name in output


def test_list_without_printer_says_so_and_succeeds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, []))
    result = run("list")
    assert result.exit_code == 0
    assert "No Brother label printer found." in result.output
    assert "Ignored" not in result.output


def test_list_with_only_an_ignored_device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [MFC]))
    result = run("list")
    assert result.exit_code == 0
    assert "No Brother label printer found." in result.output
    assert "Ignored (not a label printer): MFC-L2710DW" in result.output


def test_read_side_os_error_has_a_fitting_message(
    printer: FakePrinter, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_: object) -> list:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(cli, "find_printers", broken)
    result = run("list")
    assert result.exit_code == 2
    assert "Error: Permission denied" in result.output
    assert "Cannot write" not in result.output and "None" not in result.output


def test_export_write_failure_names_the_file(printer: FakePrinter, tmp_path: Path) -> None:
    target = tmp_path / "missing" / "out.json"
    result = run("export", str(target))
    assert result.exit_code == 2
    assert "Cannot write" in result.output and "out.json" in result.output
    assert "No such file" in result.output


def test_failing_close_does_not_mask_the_original_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class BadClose(FakePrinter):
        def close(self) -> None:
            raise DeviceGone("close failed")

    fake = BadClose(SAMPLE_VALUES, status=None)
    other = P750W | {"product": "PT-X999"}
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [other]))
    monkeypatch.setattr(session, "transport_factory", lambda info: fake)
    result = run("show")
    assert result.exit_code == 2
    assert "Error: Cannot identify" in result.output and "close failed" not in result.output


def test_control_characters_from_the_device_are_neutralised(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    evil = P750W | {"serial": "A\x1b[31mB"}
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [evil]))
    monkeypatch.setattr(session, "transport_factory", lambda info: FakePrinter(SAMPLE_VALUES))
    assert "\x1b" not in run("list").output
    assert "\x1b" not in run("show").output


def test_export_write_failure_raises_export_error(printer: FakePrinter, tmp_path: Path) -> None:
    snapshot = take_snapshot(Printer(printer, KNOWN["PT-P750W"]), INFO, KNOWN["PT-P750W"])
    with pytest.raises(snapshot_module.ExportError, match="Cannot write"):
        snapshot_module.write_export(snapshot, tmp_path / "missing" / "out.json", force=False)


def test_export_write_failure_without_strerror_never_prints_none(
    printer: FakePrinter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise OSError("disk exploded")

    monkeypatch.setattr(snapshot_module, "export_snapshot", broken)
    result = run("export", str(tmp_path / "out.json"))
    assert result.exit_code == 2
    assert "disk exploded" in result.output and "None" not in result.output


def test_error_hint_follows_the_error_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from brother_label_wifi.transport import TransportError

    def failing(info: DeviceInfo):
        raise TransportError("Something broke", hint="Try turning it off and on.")

    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [P750W]))
    monkeypatch.setattr(session, "transport_factory", failing)
    result = run("show")
    assert result.exit_code == 2
    lines = result.output.splitlines()
    assert lines[lines.index("Error: Something broke") + 1] == "Try turning it off and on."


def test_export_says_exported_to(printer: FakePrinter, tmp_path: Path) -> None:
    target = tmp_path / "out.json"
    result = run("export", str(target))
    assert f"Exported to {target}" in result.output.replace("\n", "")
    assert "Saved" not in result.output


def test_list_shows_the_device_path(printer: FakePrinter) -> None:
    result = run("list")
    assert "Device" in result.output and "/dev/bus/usb/003/005" in result.output
    assert "3:5" in result.output


def test_ambiguous_message_has_one_headline(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [P750W, SECOND]))
    result = run("show")
    assert "Error: Found 2 Brother label printers; choose one with --device" in result.output
    assert "with --device with --device" not in result.output


@pytest.mark.parametrize("command", [("show",), ("export", "--force")])
def test_no_progress_artefacts_without_a_terminal(
    printer: FakePrinter, tmp_path: Path, command: tuple[str, ...]
) -> None:
    args = command if command[0] == "show" else (*command, str(tmp_path / "x.json"))
    result = run(*args)
    assert result.exit_code == 0
    assert "Reading settings" not in result.output


def test_device_option_without_a_match_names_it_and_lists_the_printers(
    printer: FakePrinter,
) -> None:
    result = run("show", "--device", "NOPE42")
    assert result.exit_code == 2
    assert "Error: No Brother label printer matches NOPE42" in result.output
    assert "PT-P750W  serial ABC123  3:5" in result.output
    assert "ignored" not in result.output


def test_error_headlines_neutralise_control_characters(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from brother_label_wifi.transport import AccessDenied

    def denied(info: DeviceInfo):
        raise AccessDenied(info)

    evil = P750W | {"product": "PT-P750W\x1b[2J"}
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [evil]))
    monkeypatch.setattr(session, "transport_factory", denied)
    result = run("show")
    assert result.exit_code == 2 and "Permission denied" in result.output
    assert "\x1b" not in result.output


def test_error_details_from_a_file_neutralise_control_characters(tmp_path: Path) -> None:
    saved = tmp_path / "evil.json"
    saved.write_text(json.dumps({"format": 1, "settings": {"x\x1b[2J": "1"}, "info": {}}))
    result = run("restore", str(saved))
    assert result.exit_code == 2 and "Unknown key" in result.output
    assert "\x1b" not in result.output


def test_tracebacks_never_show_local_variables() -> None:
    assert cli.app.pretty_exceptions_show_locals is False


def test_open_session_drops_leftovers_before_identifying(printer: FakePrinter) -> None:
    printer.write(inquire_job(fields.field("wifi.ssid").number))  # an earlier run left its answer
    printer.jobs.clear()
    with session.open_session(None, Console(quiet=True)) as opened:
        assert opened.profile.name == "PT-P750W"
        assert opened.printer.current_ip() == "192.168.1.50"  # no answer is left behind
