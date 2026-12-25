"""Tests for the main menu against a simulated printer, sysfs and prompter."""

import shutil
from pathlib import Path

import pytest
from bench import ONLINE, P750W, SECOND, Bench, change_ssid, menus, run_menu
from fakes import KEEP, ScriptedPrompter
from test_snmp import FRAME

from brother_label_wifi import connection, fields, session, snmp
from brother_label_wifi.models import ModelProfile
from brother_label_wifi.pjl import inquire_job
from brother_label_wifi.printer import Printer
from brother_label_wifi.security import LEGACY
from brother_label_wifi.snapshot import Snapshot
from brother_label_wifi.transport import DeviceGone, TransportError
from brother_label_wifi.ui import menu

ALL_CHOICES = (
    ("setup", "Set up Wi-Fi"),
    ("show", "Show settings"),
    ("ping", "Ping printer"),
    ("status", "Read status (SNMP)"),
    ("export", "Export settings"),
    ("restore", "Restore a backup…"),
    ("quit", "Quit"),
)
WITH_ADDRESS = "✓ PT-P750W found on USB · IP 192.168.1.50"
WITHOUT_ADDRESS = "✓ PT-P750W found on USB · no network address"
NOT_REACHABLE = "The printer is not reachable over USB."


@pytest.fixture
def online(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    """A printer that has a network address."""
    return Bench(monkeypatch, tmp_path, values=ONLINE)


def test_menu_header_and_choices_with_address(online: Bench) -> None:
    prompter = ScriptedPrompter(["quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    assert WITH_ADDRESS in output
    (shown,) = menus(prompter)
    assert shown.kind == "select" and shown.choices == ALL_CHOICES


def test_menu_without_address_hides_ping_and_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Bench(monkeypatch, tmp_path)
    prompter = ScriptedPrompter(["quit"])
    code, output = run_menu(prompter)
    assert code == 0 and WITHOUT_ADDRESS in output
    (shown,) = menus(prompter)
    assert [value for value, _ in shown.choices] == ["setup", "show", "export", "restore", "quit"]


def test_menu_untested_model_header_warns(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "brother_label_wifi.models.KNOWN", {"PT-P750W": ModelProfile("PT-P750W", False, LEGACY)}
    )
    Bench(monkeypatch, tmp_path, values=ONLINE)
    code, output = run_menu(ScriptedPrompter(["show", "quit"]), styles=True)
    note = "PT-P750W has not been tested with this tool."
    assert code == 0 and output.count(note) == 1
    assert f"\x1b[33m{note}\x1b[0m" in output  # yellow
    assert output.index(note) < output.index("found on USB")


def test_menu_show_settings_prints_table_and_returns_to_menu(online: Bench) -> None:
    prompter = ScriptedPrompter(["show", "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted and len(menus(prompter)) == 2
    assert "PT-P750W  serial ABC123" in output
    assert "Network name (SSID)" in output and "MyWifi" in output
    assert output.count(WITH_ADDRESS) == 2  # the header comes again before the menu


@pytest.mark.parametrize(
    "answers",
    [["show"], ["export", KEEP], ["ping"], ["status"]],
    ids=["show", "export", "ping", "status"],
)
def test_menu_actions_other_than_setup_make_no_backup(
    online: Bench, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: list
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(connection, "ping", lambda ip: True)
    monkeypatch.setattr(snmp, "get", lambda host, oids, **kwargs: {snmp.STATUS_OID: FRAME})
    prompter = ScriptedPrompter([*answers, "quit"])
    code, _ = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    assert list(online.state.rglob("*.json")) == []


def test_menu_setup_backs_up_only_when_chosen(online: Bench) -> None:
    prompter = ScriptedPrompter(["setup", *change_ssid()[:-1], False, "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    assert "Nothing was changed." in output
    assert len(list(online.state.rglob("*.json"))) == 1


def test_menu_returns_after_setup_and_rereads_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path)  # no address until the settings are applied
    prompter = ScriptedPrompter(["setup", *change_ssid(), "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    assert "✓ Connected, IP 192.168.1.50" in output
    first, second = menus(prompter)
    assert "ping" not in [value for value, _ in first.choices]
    assert second.choices == ALL_CHOICES
    assert output.index(WITHOUT_ADDRESS) < output.index("Connected") < output.index(WITH_ADDRESS)
    assert bench.current.values[fields.field("wifi.ssid").number] == "4E-65-77-4E-65-74"
    assert all(call.message != "Next" for call in prompter.calls)


def test_menu_uses_the_session_the_wait_reopened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, replug_after_polls=3)
    prompter = ScriptedPrompter(["setup", *change_ssid(then=["restart"]), "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    assert len(bench.opened) == 2 and bench.fakes[0].closed  # reopened once, by the wait
    assert output.index("Connected") < output.index(WITH_ADDRESS)
    assert NOT_REACHABLE not in output


def test_menu_reopens_after_reenumeration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = Bench(monkeypatch, tmp_path)
    wait = connection.wait_for_connection

    def wait_then_reenumerate(*args: object, **kwargs: object) -> str | None:
        address = wait(*args, **kwargs)
        bench.current.gone_after_writes = len(bench.current.jobs)  # the old handle is dead
        (bench.root / "3-1" / "devnum").write_text("9\n")  # back under a new USB address
        return address

    monkeypatch.setattr(connection, "wait_for_connection", wait_then_reenumerate)
    prompter = ScriptedPrompter(["setup", *change_ssid(), "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    assert WITH_ADDRESS in output and NOT_REACHABLE not in output
    assert [info.address for info in bench.opened] == [5, 9]
    assert bench.fakes[0].closed


def _usb_reads_fail(
    monkeypatch: pytest.MonkeyPatch, times: int, unplug: Path | None = None
) -> None:
    """Let reading the address over USB fail ``times`` times, as if the printer had gone.

    With ``unplug`` (a sysfs entry), the first failure also takes the printer off the bus.
    """
    read = Printer.current_ip
    failures = [times]

    def failing(self: Printer) -> str | None:
        if failures[0] == 0:
            return read(self)
        failures[0] -= 1
        if unplug is not None and unplug.exists():
            shutil.move(unplug, unplug.parent.parent / "unplugged")
        raise DeviceGone("fake printer is gone")

    monkeypatch.setattr(Printer, "current_ip", failing)


def test_menu_printer_gone_offers_try_again_or_quit(
    online: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _usb_reads_fail(monkeypatch, 10, unplug=online.root / "3-1")  # it cannot be reopened either
    prompter = ScriptedPrompter(["again", "quit"])
    code, output = run_menu(prompter)
    assert code == 2 and prompter.exhausted
    assert output.count(NOT_REACHABLE) == 2 and menus(prompter) == []
    question = prompter.calls[-1]
    assert question.message == "What now?"
    assert question.choices == (("again", "Try again"), ("quit", "Quit"))


def test_menu_try_again_finds_the_printer_back(
    online: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _usb_reads_fail(monkeypatch, 2)  # the first read and the read after reopening
    prompter = ScriptedPrompter(["again", "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    assert output.count(NOT_REACHABLE) == 1 and WITH_ADDRESS in output


def test_menu_reopen_without_access_is_reported_and_not_reachable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    Bench(monkeypatch, tmp_path, values=ONLINE, deny_reopen=True)
    _usb_reads_fail(monkeypatch, 1)
    code, output = run_menu(ScriptedPrompter(["quit"]))
    assert code == 2 and NOT_REACHABLE in output
    assert "Permission denied opening PT-P750W" in capsys.readouterr().err


def test_ctrl_c_in_main_menu_quits_with_0(online: Bench) -> None:
    code, output = run_menu(ScriptedPrompter([KeyboardInterrupt()]))
    assert code == 0 and "Cancelled" not in output


def test_menu_setup_cancel_returns_to_menu(online: Bench) -> None:
    prompter = ScriptedPrompter(["setup", KeyboardInterrupt(), True, "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted and len(menus(prompter)) == 2
    assert "Cancelled \u2013 nothing was changed." in output
    assert all(fields.APPLY not in job.decode("latin-1") for job in online.jobs)


def test_ctrl_c_during_an_action_returns_to_the_menu(
    online: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(ip: str) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(connection, "ping", interrupted)
    prompter = ScriptedPrompter(["ping", "quit"])
    code, _ = run_menu(prompter)
    assert code == 0 and prompter.exhausted and len(menus(prompter)) == 2


def test_menu_after_an_interrupted_query_reads_true_values_again(
    online: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0

    def interrupted_once(opened: session.Session) -> Snapshot:
        nonlocal calls
        calls += 1
        if calls == 1:  # Ctrl+C after the query was sent, before its answer was read
            opened.transport.write(inquire_job(fields.field("wifi.ssid").number))
            raise KeyboardInterrupt
        return session.read_snapshot(opened)

    monkeypatch.setattr(menu, "read_snapshot", interrupted_once)
    prompter = ScriptedPrompter(["show", "show", "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    assert output.count(WITH_ADDRESS) == 3 and WITHOUT_ADDRESS not in output
    assert "MyWifi" in output and "192.168.1.50" in output.split(WITH_ADDRESS)[2]


def test_ctrl_c_while_the_printer_is_not_reachable_quits(
    online: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    _usb_reads_fail(monkeypatch, 10, unplug=online.root / "3-1")
    prompter = ScriptedPrompter([KeyboardInterrupt()])
    code, output = run_menu(prompter)
    assert code == 2 and prompter.exhausted and menus(prompter) == []
    assert prompter.calls[-1].message == "What now?"


def test_ctrl_c_while_the_address_is_read_quits(
    online: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(self: Printer) -> str | None:
        raise KeyboardInterrupt

    monkeypatch.setattr(Printer, "current_ip", interrupted)
    prompter = ScriptedPrompter([])
    code, _ = run_menu(prompter)
    assert code == 0 and prompter.calls == []


def test_ctrl_c_at_the_printer_choice_quits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, [P750W, SECOND], values=ONLINE)
    prompter = ScriptedPrompter([KeyboardInterrupt()])
    code, _ = run_menu(prompter)
    assert code == 0 and prompter.exhausted and bench.opened == []


def test_menu_without_access_ends_with_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Bench(monkeypatch, tmp_path, deny_initially=True)
    prompter = ScriptedPrompter(["cancel"])
    code, output = run_menu(prompter)
    assert code == 2 and prompter.exhausted and menus(prompter) == []
    assert "Permission denied opening PT-P750W" in output


def test_menu_without_printer_ends_with_an_error(
    online: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.rmtree(online.root / "3-1")
    code, _ = run_menu(ScriptedPrompter([]))
    assert code == 2 and "No Brother label printer found" in capsys.readouterr().err


def test_menu_reports_an_action_error_and_goes_on(
    online: Bench, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*args: object) -> None:
        raise TransportError("USB error (errno 5)")

    monkeypatch.setattr(menu, "read_snapshot", broken)
    prompter = ScriptedPrompter(["show", "quit"])
    code, _ = run_menu(prompter)
    assert code == 0 and prompter.exhausted and len(menus(prompter)) == 2
    assert "Error: USB error (errno 5)" in capsys.readouterr().err


def test_menu_setup_ending_with_an_error_returns_to_the_menu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    Bench(monkeypatch, tmp_path, values=ONLINE, apply_error=TransportError("USB error (errno 5)"))
    prompter = ScriptedPrompter(["setup", *change_ssid(), "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted and len(menus(prompter)) == 2
    assert "The settings may be incomplete." in output
    assert "USB error (errno 5)" in capsys.readouterr().err


def test_menu_ping(online: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    pinged: list[str] = []
    monkeypatch.setattr(connection, "ping", lambda ip: pinged.append(ip) or True)
    code, output = run_menu(ScriptedPrompter(["ping", "quit"]))
    assert code == 0 and pinged == ["192.168.1.50"]
    assert "192.168.1.50 answers" in output


def test_menu_status(online: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def get(host: str, oids: list[str], **kwargs: object) -> dict[str, bytes]:
        asked.append(host)
        return {snmp.STATUS_OID: FRAME} if len(asked) == 1 else {}

    monkeypatch.setattr(snmp, "get", get)
    code, output = run_menu(ScriptedPrompter(["status", "status", "quit"]))
    assert code == 0 and asked == ["192.168.1.50"] * 2
    assert "12 mm tape" in output
    assert "No SNMP answer from 192.168.1.50" in output


def test_menu_with_two_printers_asks_which_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, [P750W, SECOND], values=ONLINE)
    prompter = ScriptedPrompter(["3:6", "quit"])
    code, _ = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    assert prompter.calls[0].message == "Several printers found. Which one?"
    assert [info.serial for info in bench.opened] == ["XYZ789"]


def test_repeated_menu_header_follows_a_blank_line(online: Bench) -> None:
    _, output = run_menu(ScriptedPrompter(["show", "quit"]))
    lines = output.splitlines()
    headers = [i for i, line in enumerate(lines) if "found on USB" in line]
    assert len(headers) == 2 and lines[headers[1] - 1] == ""
