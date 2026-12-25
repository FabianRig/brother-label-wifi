"""Tests for the guided setup flow against a simulated printer, sysfs and prompter."""

import re
import shutil
from pathlib import Path

import pytest
from bench import (
    IP_HEX,
    IP_NUMBER,
    NEVER,
    NODE_NUMBER,
    P750W,
    PASSWORD,
    SECOND,
    SEPARATOR,
    Bench,
    change_ssid,
    interrupt_the_wait,
    is_node_name_job,
    job_kinds,
    line_start,
    with_node_name,
)
from fakes import KEEP, ScriptedPrompter
from rich.console import Console

from brother_label_wifi import binary, cli, connection, fields, session
from brother_label_wifi.codecs import join_parts, split_parts
from brother_label_wifi.models import ModelProfile
from brother_label_wifi.secret import Secret
from brother_label_wifi.security import LEGACY
from brother_label_wifi.transport import AccessDenied, DeviceGone, DeviceInfo, TransportError
from brother_label_wifi.ui import flow, writeflow
from brother_label_wifi.ui.extended import BACK, EXTENDED, NODE_NAME, REVIEW
from brother_label_wifi.ui.restore import Stopped


def run(
    prompter: ScriptedPrompter, *, device: str | None = None, styles: bool = False
) -> tuple[int, str]:
    """Run the flow with a recording console; return the exit code and what was printed."""
    console = Console(record=True, width=200)
    code = flow.run_setup(console, prompter, device)
    return code, console.export_text(styles=styles)


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


def test_full_flow_changes_ssid_and_connects(bench: Bench) -> None:
    prompter = ScriptedPrompter(change_ssid())
    code, output = run(prompter)
    assert code == 0 and prompter.exhausted
    assert "Brother Label Wi-Fi" in output
    assert "\u2713 PT-P750W found on USB" in output
    assert "\u2713 Current settings backed up" in output
    assert "Waiting for the printer to join NewNet" in output
    assert "\u2713 Connected, IP 192.168.1.50" in output
    (job,) = (
        j.decode("latin-1") for j in bench.jobs if f'"{fields.APPLY}:1"' in j.decode("latin-1")
    )
    assert f'"{fields.RADIO}:0"' in job and job.index(fields.RADIO) < job.index(fields.APPLY)
    assert bench.current.values[fields.field("wifi.ssid").number] == "4E-65-77-4E-65-74"
    assert len(list(bench.state.rglob("*.json"))) == 1  # only the one backup, never a second


def test_backup_written_before_any_write(bench: Bench) -> None:
    code, output = run(ScriptedPrompter(change_ssid()))
    assert code == 0 and len(bench.backups_at_apply) == 1
    (backup,) = bench.backups_at_apply[0]  # the file existed when the write job arrived
    assert "NewNet" not in backup.read_text() and "MyWifi" in backup.read_text()
    assert f"\u2713 Current settings backed up  {backup}" in output


CANCELLED = f"Cancelled {SEPARATOR} nothing was changed."


def _nothing_applied(bench: Bench) -> bool:
    return bench.backups_at_apply == [] and all(
        fields.APPLY not in job.decode("latin-1") for job in bench.jobs
    )


@pytest.mark.parametrize(
    "answers",
    [
        [KeyboardInterrupt(), True],
        ["NewNet", KEEP, "partial-secret", KeyboardInterrupt(), True],
        ["NewNet", KEEP, PASSWORD, PASSWORD, "static", "192.168.1.77", KeyboardInterrupt(), True],
    ],
    ids=["ssid", "password repeat", "static field"],
)
def test_ctrl_c_then_yes_cancels_setup(bench: Bench, answers: list) -> None:
    prompter = ScriptedPrompter(answers)
    code, output = run(prompter)
    assert code == 1 and prompter.exhausted and prompter.calls[-1].message == "Cancel setup?"
    assert CANCELLED in output and output.lower().count("nothing was changed") == 1
    assert "partial-secret" not in output and "Aborted" not in output
    assert _nothing_applied(bench)


def test_ctrl_c_in_cancel_question_cancels(bench: Bench) -> None:
    prompter = ScriptedPrompter([KeyboardInterrupt(), KeyboardInterrupt()])
    code, output = run(prompter)
    assert code == 1 and prompter.exhausted
    assert [call.message for call in prompter.calls] == ["Network name (SSID)", "Cancel setup?"]
    assert CANCELLED in output and _nothing_applied(bench)


def test_ctrl_c_at_write_confirmation_means_no(bench: Bench) -> None:
    answers = ["NewNet", KEEP, PASSWORD, PASSWORD, KEEP, REVIEW, KeyboardInterrupt()]
    prompter = ScriptedPrompter(answers)
    code, output = run(prompter)
    assert code == 1 and prompter.exhausted
    assert "Nothing was changed." in output and "Cancelled" not in output
    assert _nothing_applied(bench)


def test_ctrl_c_while_waiting_after_write_names_the_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False)
    interrupt_the_wait(monkeypatch)
    code, output = run(ScriptedPrompter(change_ssid()))
    (backup,) = bench.backups_at_apply[0]
    assert code == 1
    assert f"Cancelled {SEPARATOR} settings were already written. Backup: {backup}" in output


def test_ctrl_c_in_not_connected_menu_acts_as_leave(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False)
    prompter = ScriptedPrompter(change_ssid(then=[KeyboardInterrupt()]))
    code, output = run(prompter)
    (backup,) = bench.backups_at_apply[0]
    assert code == 1 and prompter.exhausted and prompter.calls[-1].message == "What now?"
    assert f"Not connected. Settings are written. Backup: {backup}" in output
    assert "Cancelled" not in output


def test_ctrl_c_at_the_restart_offer_means_no(bench: Bench) -> None:
    prompter = ScriptedPrompter(change_to_static(then=[KeyboardInterrupt()]))
    code, output = run(prompter)
    assert code == 0 and prompter.exhausted and "Cancelled" not in output
    offer = "Restart the printer now so it takes the new network settings?"
    assert prompter.calls[-1].message == offer
    assert sum(fake.restarts for fake in bench.fakes) == 0


STATIC_IP = "192.168.1.77"


def change_to_static(then: list) -> list:
    """Answers: keep network and security, change the password, a static address, write."""
    static = ["static", STATIC_IP, "255.255.255.0", "192.168.1.1", "", ""]
    return [KEEP, KEEP, True, PASSWORD, PASSWORD, *static, REVIEW, True, *then]


def test_static_address_after_the_write_is_not_claimed_as_connected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Bench(monkeypatch, tmp_path, ip_on_apply=False)
    prompter = ScriptedPrompter(change_to_static(then=[False]))
    code, output = run(prompter)
    assert code == 0 and prompter.exhausted
    assert "Connected" not in output
    assert f"The printer reports its Wi-Fi radio on with the static address {STATIC_IP}" in output
    assert "joining MyWifi could not be confirmed" in output


def _drop_after_waiting(monkeypatch: pytest.MonkeyPatch, bench: Bench) -> None:
    """Let the printer drop off USB right after the wait, while it stays in sysfs."""
    wait = connection.wait_for_connection

    def wait_then_drop(*args: object, **kwargs: object) -> str | None:
        address = wait(*args, **kwargs)
        bench.current.gone_after_writes = len(bench.current.jobs)
        return address

    monkeypatch.setattr(connection, "wait_for_connection", wait_then_drop)


def test_printer_that_answers_after_reopening_is_still_reachable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False)
    _drop_after_waiting(monkeypatch, bench)
    prompter = ScriptedPrompter(change_ssid(then=["leave"]))
    code, output = run(prompter)
    assert code == 1 and prompter.exhausted and len(bench.fakes) == 2
    assert "not reachable over USB" not in output
    assert "The printer has not reported an address yet." in output


def test_access_refused_on_reopening_offers_to_grant_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, deny_reopen=True)
    _drop_after_waiting(monkeypatch, bench)
    code, output = run(ScriptedPrompter(change_ssid(then=[False])))
    assert code == 2 and "not reachable over USB" not in output
    assert f"Could not reopen the printer after the settings were sent {SEPARATOR}" in output


def _restore_hint(backup: Path) -> str:
    return f"Reconnect it and run `brother-label-wifi restore {backup}`."


def test_device_gone_while_writing_names_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, apply_error=DeviceGone("fake printer is gone"))
    code, output = run(ScriptedPrompter(change_ssid()))
    (backup,) = bench.backups_at_apply[0]
    assert code == 2
    assert (
        f"Printer disconnected while writing {SEPARATOR} the settings may be incomplete." in output
    )
    assert f"Backup: {backup}" in output and _restore_hint(backup) in output
    assert "Traceback" not in output


def test_other_usb_error_while_writing_names_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    error = TransportError("USB error (errno 5)")
    bench = Bench(monkeypatch, tmp_path, apply_error=error)
    code, output = run(ScriptedPrompter(change_ssid()))
    (backup,) = bench.backups_at_apply[0]
    assert code == 2
    assert "USB error (errno 5)" in capsys.readouterr().err
    assert f"may be incomplete. Backup: {backup}" in output and f"restore {backup}" in output


def test_device_gone_while_reading_the_answer_continues_when_it_comes_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, answer_error=DeviceGone("gone"), replug_after_polls=2)
    code, output = run(ScriptedPrompter(change_ssid()))
    assert code == 0 and "disconnected" not in output
    assert "\u2713 Connected, IP 192.168.1.50" in output
    assert len(bench.fakes) == 2


def test_device_gone_after_sending_and_never_back_says_state_is_unclear(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, answer_error=DeviceGone("gone"), replug_after_polls=NEVER)
    code, output = run(ScriptedPrompter(change_ssid()))
    (backup,) = bench.backups_at_apply[0]
    assert code == 2
    assert (
        f"Printer disconnected after the settings were sent {SEPARATOR} "
        f"their state is unclear. Backup: {backup}"
    ) in output
    assert _restore_hint(backup) in output
    assert "may be incomplete" not in output


def test_ctrl_c_during_the_write_says_settings_may_be_incomplete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, apply_error=KeyboardInterrupt())
    code, output = run(ScriptedPrompter(change_ssid()))
    (backup,) = bench.backups_at_apply[0]
    assert code == 1
    assert f"Cancelled {SEPARATOR} the settings may be incomplete. Backup: {backup}" in output
    assert f"restore {backup}" in output


def test_restart_when_the_device_never_comes_back_says_not_reachable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, replug_after_polls=NEVER)
    bench.ip_on_restart = False
    prompter = ScriptedPrompter(change_ssid(then=["restart"]))
    code, output = run(prompter)
    backup = next(bench.state.rglob("*.json"))
    assert code == 2
    assert "not reachable over USB" in output and f"Backup: {backup}" in output
    assert "has not reported an address yet" not in output.split("Restarting")[-1]


def test_restart_that_cannot_be_sent_waits_before_giving_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(
        monkeypatch, tmp_path, ip_on_apply=False, gone_before_restart=True, replug_after_polls=NEVER
    )
    code, output = run(ScriptedPrompter(change_ssid(then=["restart"])))
    assert code == 2
    assert "Restarting the printer" not in output
    assert "not reachable over USB (last seen at /dev/bus/usb/003/005)" in output
    assert f"Backup: {next(bench.state.rglob('*.json'))}" in output


def test_restart_that_cannot_be_sent_still_connects_when_the_printer_returns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Bench(monkeypatch, tmp_path, ip_on_apply=False, gone_before_restart=True, replug_after_polls=2)
    code, output = run(ScriptedPrompter(change_ssid(then=["restart"])))
    assert code == 0
    assert "Restarting the printer" not in output
    assert "\u2713 Connected, IP 192.168.1.50" in output


def test_usb_error_while_reading_the_answer_continues_with_waiting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, answer_error=TransportError("USB error (errno 5)"))
    code, output = run(ScriptedPrompter(change_ssid()))
    assert code == 0 and len(bench.fakes) == 2
    assert "\u2713 Connected, IP 192.168.1.50" in output


def test_usb_error_on_the_answer_and_never_back_says_state_is_unclear(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Bench(
        monkeypatch,
        tmp_path,
        answer_error=TransportError("USB error (errno 5)"),
        replug_after_polls=NEVER,
    )
    code, output = run(ScriptedPrompter(change_ssid()))
    assert code == 2
    assert "their state is unclear. Backup:" in output
    assert "not reachable over USB (last seen at /dev/bus/usb/003/005)" in output


def test_backup_path_with_a_space_is_quoted_in_the_restore_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, apply_error=DeviceGone("gone"), state_name="my state")
    _, output = run(ScriptedPrompter(change_ssid()))
    (backup,) = bench.backups_at_apply[0]
    assert " " in str(backup)
    assert f"Backup: {backup}" in output  # shown plainly
    assert f"restore '{backup}'`" in output  # quoted where it is meant to be pasted


def test_access_denied_after_restart_stops_waiting_and_names_the_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, replug_after_polls=1, deny_reopen=True)
    code, output = run(ScriptedPrompter(change_ssid(then=["restart", False])))
    backup = next(bench.state.rglob("*.json"))
    assert code == 2
    assert "Permission denied opening PT-P750W" in capsys.readouterr().err
    assert f"Could not reopen the printer after the settings were sent {SEPARATOR}" in output
    assert f"Backup: {backup}" in output
    assert "grant access first" in output and "brother-label-wifi udev" in output
    assert f"restore {backup}" in output
    assert bench.clock.now < 90  # first wait ends at 73 s; the second stops after its settle time


def test_device_gone_before_write_changes_nothing(bench: Bench) -> None:
    prompter = ScriptedPrompter(
        ["NewNet", KEEP, PASSWORD, PASSWORD, KEEP, REVIEW, DeviceGone("gone")]
    )
    code, output = run(prompter)
    assert code == 2
    assert f"Printer disconnected {SEPARATOR} nothing was changed." in output


def test_two_printers_prompt_selection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = Bench(monkeypatch, tmp_path, [P750W, SECOND])
    prompter = ScriptedPrompter(["3:6", KEEP, KEEP, KEEP, KEEP, REVIEW])
    code, output = run(prompter)
    assert code == 0 and "No changes." in output
    assert prompter.calls[0].kind == "select"
    assert [value for value, _ in prompter.calls[0].choices] == ["3:5", "3:6"]
    assert [info.serial for info in bench.opened] == ["XYZ789"]


def test_device_option_skips_the_selection(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = Bench(monkeypatch, tmp_path, [P750W, SECOND])
    prompter = ScriptedPrompter([KEEP, KEEP, KEEP, KEEP, REVIEW])
    code, _ = run(prompter, device="ABC123")
    assert code == 0
    assert not any(call.message.startswith("Several printers") for call in prompter.calls)
    assert [info.serial for info in bench.opened] == ["ABC123"]


def test_no_printer_found_exits_with_an_error(
    bench: Bench, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.rmtree(bench.root / "3-1")
    code, _ = run(ScriptedPrompter([]))
    assert code == 2
    assert "Error: No Brother label printer found" in capsys.readouterr().err


def test_access_denied_when_opening_ends_with_the_commands_when_cancelled(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:

    def deny(info: DeviceInfo):
        raise AccessDenied(info)

    monkeypatch.setattr(session, "transport_factory", deny)
    code, output = run(ScriptedPrompter(["cancel"]))
    assert code == 2
    assert "Permission denied opening PT-P750W" in output


def test_untested_model_is_confirmed_and_can_be_declined(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Bench(monkeypatch, tmp_path, [P750W | {"product": "PT-P900W"}])
    prompter = ScriptedPrompter([False])
    code, output = run(prompter)
    assert code == 1
    assert "Untested model" in output and "settings that mean the same on all models" in output
    assert output.count("Nothing was changed.") == 1


def test_no_changes_exits_zero(bench: Bench) -> None:
    code, output = run(ScriptedPrompter([KEEP, KEEP, KEEP, KEEP, REVIEW]))
    assert code == 0
    assert "No changes." in output and "Nothing was changed" not in output
    assert bench.backups_at_apply == []


def test_declined_confirmation_exits_one_with_one_message(bench: Bench) -> None:
    answers = ["NewNet", KEEP, PASSWORD, PASSWORD, KEEP, REVIEW, False]
    code, output = run(ScriptedPrompter(answers))
    assert code == 1
    assert output.count("Nothing was changed.") == 1
    assert all(fields.APPLY not in job.decode("latin-1") for job in bench.jobs)


def test_password_give_up_exits_one_with_one_message(bench: Bench) -> None:
    answers = ["NewNet", KEEP, "short", "short", "short"]
    code, output = run(ScriptedPrompter(answers))
    assert code == 1
    assert output.count("Nothing was changed.") == 1


def test_not_connected_offers_restart(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False)
    prompter = ScriptedPrompter(change_ssid(then=["restart"]))
    code, output = run(prompter)
    assert code == 0
    assert "The printer has not reported an address yet." in output
    assert "This is expected if the network is out of reach." in output
    menu = next(c for c in prompter.calls if c.message == "What now?")
    assert [value for value, _ in menu.choices] == ["keep", "restart", "restore", "leave"]
    assert sum(fake.restarts for fake in bench.fakes) == 1
    assert "\u2713 Connected, IP 192.168.1.50" in output


def _record_waits(monkeypatch: pytest.MonkeyPatch, bench: Bench) -> list[list[int]]:
    """Record the remaining seconds of every wait; from the second wait on, the address is there."""
    waits: list[list[int]] = []
    wait = connection.wait_for_connection

    def recording(*args: object, on_remaining=None, **kwargs: object) -> str | None:
        if waits:
            bench.current.values[IP_NUMBER] = IP_HEX
        waits.append([])

        def both(left: int) -> None:
            waits[-1].append(left)
            on_remaining(left)

        return wait(*args, on_remaining=both, **kwargs)

    monkeypatch.setattr(connection, "wait_for_connection", recording)
    return waits


def test_keep_waiting_waits_again_with_the_full_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False)
    waits = _record_waits(monkeypatch, bench)
    prompter = ScriptedPrompter(change_ssid(then=["keep"]))
    code, output = run(prompter)
    assert code == 0 and prompter.exhausted
    assert [wait[0] for wait in waits] == [40, 40] and waits[0][-1] == 0
    assert "\u2713 Connected, IP 192.168.1.50" in output


def test_the_wait_after_an_accepted_restart_takes_longer(
    monkeypatch: pytest.MonkeyPatch, bench: Bench
) -> None:
    waits = _record_waits(monkeypatch, bench)
    code, _ = run(ScriptedPrompter(change_to_static(then=[True])))
    assert code == 0 and [wait[0] for wait in waits] == [40, 70]


def test_the_wait_after_a_restart_from_the_menu_takes_longer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False)
    waits = _record_waits(monkeypatch, bench)
    code, _ = run(ScriptedPrompter(change_ssid(then=["restart"])))
    assert code == 0 and [wait[0] for wait in waits] == [40, 70]


def test_the_wait_after_the_node_name_restart_takes_longer(
    monkeypatch: pytest.MonkeyPatch, bench: Bench
) -> None:
    waits = _record_waits(monkeypatch, bench)
    code, _ = run(ScriptedPrompter(ONLY_NODE_NAME))
    assert code == 0 and [wait[0] for wait in waits] == [70]


def test_restart_is_offered_after_a_method_change(bench: Bench) -> None:
    prompter = ScriptedPrompter(change_to_static(then=[True]))
    code, output = run(prompter)
    assert code == 0 and prompter.exhausted
    offer = next(c for c in prompter.calls if "Restart the printer now" in c.message)
    assert offer.message == "Restart the printer now so it takes the new network settings?"
    assert offer.kind == "confirm" and offer.default is True
    assert sum(fake.restarts for fake in bench.fakes) == 1
    assert "Restarting the printer\u2026" in output and STATIC_IP in output


def test_restart_that_cannot_be_sent_is_said_and_not_waited_for(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, gone_before_restart=True)
    waits = _record_waits(monkeypatch, bench)
    prompter = ScriptedPrompter(change_to_static(then=[True]))
    code, output = run(prompter)
    assert code == 0 and prompter.exhausted and len(waits) == 1
    assert "Could not restart the printer." in output
    assert "Restarting the printer" not in output and STATIC_IP in output


def test_menu_restart_that_cannot_be_sent_is_said_and_the_wait_goes_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, gone_before_restart=True)
    waits = _record_waits(monkeypatch, bench)
    code, output = run(ScriptedPrompter(change_ssid(then=["restart"])), styles=True)
    assert code == 0 and len(waits) == 2  # the wait after the failed restart
    assert "\x1b[33mCould not restart the printer.\x1b[0m" in output  # yellow
    assert "\u2713 Connected, IP 192.168.1.50" in output


def test_access_denied_after_an_accepted_restart_offers_to_grant_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    Bench(monkeypatch, tmp_path, replug_after_polls=1, deny_reopen=True)
    prompter = ScriptedPrompter(change_to_static(then=[True, False]))
    code, output = run(prompter)
    assert code == 2 and prompter.exhausted
    assert "Restarting the printer" in output
    assert f"Could not reopen the printer after the settings were sent {SEPARATOR}" in output


def test_spinner_shows_the_seconds_left(monkeypatch: pytest.MonkeyPatch, bench: Bench) -> None:
    texts: list[str] = []

    class Spinner:
        def __enter__(self) -> "Spinner":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def update(self, text: str) -> None:
            texts.append(text)

    monkeypatch.setattr(Console, "status", lambda self, *args, **kwargs: Spinner())
    code, _ = run(ScriptedPrompter(change_ssid()))
    assert code == 0
    assert texts[0] == "Checking the connection\u2026 40 s left"
    assert all(
        t.startswith("Checking the connection\u2026 ") and t.endswith(" s left") for t in texts
    )


def test_restart_is_not_offered_without_a_method_change(bench: Bench) -> None:
    prompter = ScriptedPrompter(change_ssid())
    code, _ = run(prompter)
    assert code == 0 and not any("Restart the printer now" in c.message for c in prompter.calls)
    assert sum(fake.restarts for fake in bench.fakes) == 0


def test_declined_restart_is_asked_only_once(bench: Bench) -> None:
    prompter = ScriptedPrompter(change_to_static(then=[False]))
    code, _ = run(prompter)
    assert code == 0 and sum(fake.restarts for fake in bench.fakes) == 0


def test_leaving_an_unconnected_printer_ends_the_setup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False)
    prompter = ScriptedPrompter(change_ssid(then=["leave"]))
    code, output = run(prompter)
    assert code == 1 and prompter.exhausted
    assert "Connected" not in output
    assert str(next(bench.state.rglob("*.json"))) in output
    assert prompter.calls[-1].message == "What now?"


def test_restart_reconnects_when_the_printer_comes_back_on_usb(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, replug_after_polls=3)
    code, output = run(ScriptedPrompter(change_ssid(then=["restart"])))
    assert code == 0
    assert bench.lookups >= 3
    assert len(bench.fakes) == 2 and bench.fakes[0].closed
    assert "\u2713 Connected, IP 192.168.1.50" in output


LEAK_PASSWORD = "Aa1\"'\\$%[]=;{}`~!@#^&*()_+-<>?,.|:/ xyz0123456789ABCDEFGHIJKLMNOP"[:63]


@pytest.mark.parametrize("failing", [False, True])
def test_password_63_special_chars_never_leaks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    failing: bool,
) -> None:
    assert len(LEAK_PASSWORD) == 63
    error = TransportError("USB error (errno 5)") if failing else None
    bench = Bench(monkeypatch, tmp_path, apply_error=error)
    answers = change_ssid(password=Secret(LEAK_PASSWORD))
    raised: list[BaseException] = []
    code, output = 0, ""
    try:
        code, output = run(ScriptedPrompter(answers))
    except Exception as error:  # noqa: BLE001 - the test inspects whatever escapes
        raised.append(error)
    captured = capsys.readouterr()
    codec = fields.field("wifi.password").codec
    secrets = [
        LEAK_PASSWORD,
        *codec.encode(Secret(LEAK_PASSWORD)),
        join_parts(codec.encode(Secret(LEAK_PASSWORD))),
    ]
    for text in (output, captured.out, captured.err, *(f"{e!r} {e}" for e in raised)):
        assert not any(secret in text for secret in secrets)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert not any(secret.encode() in path.read_bytes() for secret in secrets)
    if not failing:
        stored = bench.current.values[fields.field("wifi.password").number]
        assert fields.field("wifi.password").codec.decode(stored) == LEAK_PASSWORD
        assert len(split_parts(stored, 32)) == 2
    assert code == (2 if failing else 0)


def test_build_failure_goes_through_the_error_reporter(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*args: object, **kwargs: object) -> list:
        raise ValueError("Static settings need a value for: ipv4.address")

    monkeypatch.setattr(flow, "build_assignments", broken)
    code, output = run(ScriptedPrompter(change_ssid()))
    assert code == 2
    assert "Error: Static settings need a value for: ipv4.address" in capsys.readouterr().err
    assert "Nothing was changed." in output and "Error" not in output


def _opened_by(bench: Bench, *args: str) -> tuple[int, str]:
    """Run the CLI; return the exit code and the output as plain text.

    typer forces styled output when it detects CI (``GITHUB_ACTIONS``, ``FORCE_COLOR``), and
    ``NO_COLOR`` drops only the colors, so the styles are stripped here.
    """
    from rich.text import Text
    from typer.testing import CliRunner

    result = CliRunner().invoke(cli.app, list(args), env={"COLUMNS": "120", "NO_COLOR": "1"})
    return result.exit_code, Text.from_ansi(result.output).plain


def test_device_before_a_subcommand_selects_the_printer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, [P750W, SECOND])
    code, _ = _opened_by(bench, "--device", "XYZ789", "show")
    assert code == 0 and [info.serial for info in bench.opened] == ["XYZ789"]


def test_conflicting_device_options_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, [P750W, SECOND])
    code, output = _opened_by(bench, "--device", "ABC123", "show", "--device", "XYZ789")
    assert code != 0 and bench.opened == []
    assert "--device" in output


def test_not_connected_menu_offers_restoring_the_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False)
    answers = change_ssid(then=["restore", PASSWORD, PASSWORD, True, "leave"])
    prompter = ScriptedPrompter(answers)
    code, output = run(prompter)
    menu = next(c for c in prompter.calls if c.message == "What now?")
    assert menu.choices == (
        ("keep", "Keep waiting"),
        ("restart", "Restart printer"),
        ("restore", "Restore backup"),
        ("leave", "Leave as is"),
    )
    assert code == 1 and prompter.exhausted
    assert bench.current.values[fields.field("wifi.ssid").number] == "4D-79-57-69-66-69"
    first, second = bench.backups_at_apply  # the restore made its own backup of the new state
    assert [path.name for path in second] != [path.name for path in first]
    (made_by_restore,) = set(second) - set(first)
    assert "NewNet" in made_by_restore.read_text()
    assert f"Settings are written. Backup: {made_by_restore}" in output


def test_menu_restore_names_a_backup_value_it_cannot_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from bench import OFFLINE

    ssid = fields.field("wifi.ssid").number
    bench = Bench(monkeypatch, tmp_path, values=OFFLINE | {ssid: ""}, ip_on_apply=False)
    prompter = ScriptedPrompter(change_ssid(then=["restore", "leave"]))
    code, output = run(prompter)
    assert code == 1 and prompter.exhausted
    assert "These settings could not be restored: Network name (SSID)" in output
    assert "Nothing else to restore." in output and "Error" not in output
    assert bench.current.values[ssid] == "4E-65-77-4E-65-74"  # NewNet stays


def _menu_restore(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, then: list):
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False)
    prompter = ScriptedPrompter(change_ssid(then=["restore", *then]))
    code, output = run(prompter)
    return bench, prompter, code, output


@pytest.mark.parametrize(
    "answers",
    [[PASSWORD, PASSWORD, False], ["short"] * 3],
    ids=["declined", "password given up"],
)
def test_declining_a_menu_restore_returns_to_the_menu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answers: list
) -> None:
    bench, prompter, code, output = _menu_restore(monkeypatch, tmp_path, [*answers, "leave"])
    menus = [c for c in prompter.calls if c.message == "What now?"]
    assert len(menus) == 2 and code == 1 and prompter.exhausted
    assert bench.current.values[fields.field("wifi.ssid").number] == "4E-65-77-4E-65-74"


def test_ctrl_c_at_the_menu_restore_names_the_setup_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench, _, code, output = _menu_restore(monkeypatch, tmp_path, [KeyboardInterrupt()])
    (backup,) = bench.backups_at_apply[0]
    assert code == 1 and "nothing was changed" not in output
    assert f"Cancelled {SEPARATOR} settings were already written. Backup: {backup}" in output


def test_menu_restore_on_an_untested_model_does_not_ask_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "brother_label_wifi.models.KNOWN",
        {"PT-P750W": ModelProfile("PT-P750W", False, LEGACY)},
    )
    Bench(monkeypatch, tmp_path, ip_on_apply=False)
    answers = ["NewNet", KEEP, PASSWORD, PASSWORD, KEEP, True, "restore"]
    prompter = ScriptedPrompter([True, *answers, PASSWORD, PASSWORD, True, "leave"])
    code, _ = run(prompter)
    asked = [c.message for c in prompter.calls if c.message == "Continue anyway?"]
    assert code == 1 and len(asked) == 1 and prompter.exhausted


@pytest.mark.parametrize("outcome", list(Stopped))
def test_any_restore_that_wrote_nothing_returns_to_the_menu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: Stopped
) -> None:
    Bench(monkeypatch, tmp_path, ip_on_apply=False)
    monkeypatch.setattr(flow, "restore_snapshot", lambda *args: outcome)
    prompter = ScriptedPrompter(change_ssid(then=["restore", "leave"]))
    code, _ = run(prompter)
    menus = [c for c in prompter.calls if c.message == "What now?"]
    assert len(menus) == 2 and code == 1 and prompter.exhausted


def test_failed_restore_plan_from_the_menu_does_not_claim_nothing_changed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from brother_label_wifi.ui import restore

    Bench(monkeypatch, tmp_path, ip_on_apply=False)

    def broken(*args: object, **kwargs: object) -> list:
        raise ValueError("Static settings need a value for: ipv4.address")

    monkeypatch.setattr(restore, "build_assignments", broken)
    prompter = ScriptedPrompter(change_ssid(then=["restore", "leave"]))
    code, output = run(prompter)
    assert code == 1 and prompter.exhausted
    assert "Nothing was changed" not in output


ONLY_NODE_NAME = [KEEP, KEEP, KEEP, KEEP, EXTENDED, NODE_NAME, "NEWNAME", BACK, True]
RESTART_NOTE = "The printer restarts to save the new node name."


def _restarts(bench: Bench) -> int:
    return sum(fake.restarts for fake in bench.fakes)


def _node_name_job(bench: Bench) -> int:
    """The position of the one node name job among all jobs."""
    (position,) = [i for i, job in enumerate(bench.jobs) if is_node_name_job(job)]
    return position


def _record_sleeps(monkeypatch: pytest.MonkeyPatch, bench: Bench) -> list[tuple[float, int]]:
    """Record every sleep of the write flow with the number of jobs sent before it."""
    sleeps: list[tuple[float, int]] = []

    def recording(seconds: float) -> None:
        sleeps.append((seconds, len(bench.jobs)))
        bench.clock.sleep(seconds)

    monkeypatch.setattr(writeflow, "sleep", recording)
    return sleeps


def _asked_to_restart(prompter: ScriptedPrompter) -> bool:
    return any(c.message.startswith("Restart the printer") for c in prompter.calls)


def test_new_node_name_is_sent_after_the_frame_and_saved_by_a_restart(
    monkeypatch: pytest.MonkeyPatch, bench: Bench
) -> None:
    sleeps = _record_sleeps(monkeypatch, bench)
    waits = _record_waits(monkeypatch, bench)
    prompter = ScriptedPrompter(with_node_name(change_ssid()))
    code, output = run(prompter)
    assert code == 0 and prompter.exhausted and not _asked_to_restart(prompter)
    assert job_kinds(bench) == ["frame", "node name", "restart"]
    (frame,) = (j.decode("latin-1") for j in bench.jobs if f'"{fields.APPLY}:1"' in j.decode())
    assert f'"{NODE_NUMBER}:' not in frame
    named = _node_name_job(bench)
    assert f'"{NODE_NUMBER}:NEWNAME"' in bench.jobs[named].decode("latin-1")
    assert sleeps[0] == (writeflow.NODE_NAME_PAUSE_S, named + 1)  # paused before the restart
    assert bench.jobs[named + 1] == binary.RESTART
    assert len(waits) == 1 and "Restarting the printer\u2026" in output
    assert RESTART_NOTE in output and "\u2713 Connected, IP 192.168.1.50" in output


def test_only_a_new_node_name_sends_no_frame_and_restarts_to_save_it(
    monkeypatch: pytest.MonkeyPatch, bench: Bench
) -> None:
    waits = _record_waits(monkeypatch, bench)
    prompter = ScriptedPrompter(ONLY_NODE_NAME)
    code, output = run(prompter)
    assert code == 0 and prompter.exhausted and not _asked_to_restart(prompter)
    assert all(f'"{fields.RADIO}:' not in job.decode("latin-1") for job in bench.jobs)
    assert job_kinds(bench) == ["node name", "restart"]
    assert "No changes" not in output and len(waits) == 1
    assert "\u2713 Connected, IP 192.168.1.50" in output


def test_a_method_change_and_a_new_node_name_share_one_restart(bench: Bench) -> None:
    prompter = ScriptedPrompter(with_node_name(change_to_static(then=[])))
    code, _ = run(prompter)
    assert code == 0 and prompter.exhausted and not _asked_to_restart(prompter)
    assert job_kinds(bench) == ["frame", "node name", "restart"] and _restarts(bench) == 1


def test_review_without_a_new_node_name_says_nothing_of_a_restart(bench: Bench) -> None:
    _, output = run(ScriptedPrompter(change_ssid()))
    assert "Changes" in output and RESTART_NOTE not in output and _restarts(bench) == 0


def test_no_address_after_the_node_name_restart_offers_the_usual_menu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, ip_on_restart=False)
    prompter = ScriptedPrompter([*with_node_name(change_ssid()), "leave"])
    code, output = run(prompter)
    menu = next(c for c in prompter.calls if c.message == "What now?")
    assert code == 1 and prompter.exhausted
    assert [value for value, _ in menu.choices] == ["keep", "restart", "restore", "leave"]
    assert job_kinds(bench) == ["frame", "node name", "restart"]
    assert "Not connected. Settings are written." in output


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (TransportError("USB error (errno 5)"), "The settings may be incomplete."),
        (DeviceGone("gone"), f"Printer disconnected while writing {SEPARATOR} the settings may"),
    ],
)
def test_usb_error_while_sending_the_node_name_is_reported_truthfully(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception, message: str
) -> None:
    bench = Bench(monkeypatch, tmp_path, node_name_error=error)
    prompter = ScriptedPrompter(with_node_name(change_ssid()))
    code, output = run(prompter)
    (backup,) = bench.backups_at_apply[0]
    assert code == 2 and prompter.exhausted
    assert job_kinds(bench) == ["frame"] and _restarts(bench) == 0
    assert message in output and f"Backup: {backup}" in output
    assert f"restore {backup}" in output and "Connected" not in output


def test_restart_after_the_node_name_that_cannot_be_sent_says_the_name_is_not_saved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, gone_before_restart=True)
    waits = _record_waits(monkeypatch, bench)
    prompter = ScriptedPrompter(with_node_name(change_ssid()))
    code, output = run(prompter, styles=True)
    assert code == 0 and prompter.exhausted and len(waits) == 1  # the wait decides
    assert job_kinds(bench) == ["frame", "node name"]
    advice = "Restart the printer, or switch it off and on, to save the new node name."
    failed = "\x1b[33mCould not restart the printer.\x1b[0m\n"
    assert f"{failed}\x1b[33m{advice}\x1b[0m" in output  # yellow, right below
    assert output.count(advice) == 1 and "Restarting the printer" not in output


def test_untested_model_sees_no_what_next_in_the_full_flow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "brother_label_wifi.models.KNOWN",
        {"PT-P750W": ModelProfile("PT-P750W", False, LEGACY)},
    )
    Bench(monkeypatch, tmp_path)
    prompter = ScriptedPrompter([True, KEEP, KEEP, KEEP, KEEP])
    code, _ = run(prompter)
    assert code == 0
    assert all(c.message != "What next?" for c in prompter.calls)


def test_line_start_names_a_missing_title() -> None:
    assert line_start("Intro\nReview ────\n", "Review") == len("Intro\n")
    with pytest.raises(AssertionError, match="No line starts with 'Network'"):
        line_start("Review ────\n", "Network")


def test_setup_output_has_sections_in_order(bench: Bench) -> None:
    _, output = run(ScriptedPrompter(change_ssid()))
    positions = [line_start(output, title) for title in ("Wi-Fi", "IPv4", "Review", "Network")]
    assert positions == sorted(positions)
    assert "Extended" not in output
    assert len(re.findall(r"^Network\b", output, re.M)) == 1


def test_extended_section_appears_when_extended_is_opened(bench: Bench) -> None:
    answers = change_ssid()
    answers[answers.index(REVIEW)] = EXTENDED
    answers.insert(answers.index(EXTENDED) + 1, BACK)
    _, output = run(ScriptedPrompter(answers))
    assert len(re.findall(r"^Extended\b", output, re.M)) == 1


def test_backup_message_uses_tilde(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    Bench(monkeypatch, tmp_path)
    _, output = run(ScriptedPrompter(change_ssid()))
    assert "backed up  ~/state/" in output and str(tmp_path) not in output


def test_stopped_message_is_short_but_restore_command_has_the_full_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    bench = Bench(monkeypatch, tmp_path, apply_error=DeviceGone("gone"))
    _, output = run(ScriptedPrompter(change_ssid()))
    (backup,) = bench.backups_at_apply[0]
    assert "Backup: ~/state/" in output
    assert f"restore {backup}`" in output


def test_cancel_setup_no_retries_without_a_second_wi_fi_section(bench: Bench) -> None:
    prompter = ScriptedPrompter([KeyboardInterrupt(), False, *change_ssid()])
    code, output = run(prompter)
    assert code == 0 and prompter.exhausted
    assert len(re.findall(r"^Wi-Fi ", output, re.M)) == 1
