"""Tests for `restore`: writing a saved backup back to a simulated printer."""

import json
import shutil
from pathlib import Path

import pytest
from bench import (
    IP_NUMBER,
    ONLINE,
    P750W,
    PASSWORD,
    SECOND,
    SEPARATOR,
    Bench,
    change_ssid,
    interrupt_the_wait,
    job_kinds,
    line_start,
)
from fakes import ScriptedPrompter
from rich.console import Console
from typer.testing import CliRunner

from brother_label_wifi import cli, fields
from brother_label_wifi import session as sessions
from brother_label_wifi.snapshot import to_json
from brother_label_wifi.ui import flow, restore

SSID = fields.field("wifi.ssid").number
NODE = fields.field("node_name").number
OTHER_SSID_HEX = "4F-74-68-65-72"  # "Other"
OTHER_NODE_HEX = "BRWOTHER"
IPV6 = fields.field("ipv6.enabled").number  # a drift here is written in the frame
PASSWORD_NUMBER = fields.field("wifi.password").number
PASSWORD_HEX = PASSWORD.encode()[:4].hex("-").upper()  # the first four bytes, as sent
EXPLANATION = "The backup does not contain the Wi-Fi password. Enter the password for MyWifi."


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path, values=ONLINE)


def save_current(bench: Bench, tmp_path: Path, **edits: object) -> Path:
    """Write the printer's present state as a backup file, after changing ``edits`` in it."""
    with sessions.open_session(None, Console(quiet=True)) as session:
        snapshot = sessions.read_snapshot(session)
    document = json.loads(to_json(snapshot))
    for key, value in edits.items():
        document["settings"][key.replace("__", ".")] = value
    path = tmp_path / "saved.json"
    path.write_text(json.dumps(document))
    return path


def drift(bench: Bench, **numbers: str) -> None:
    """Change what the printer stores, as if somebody had configured it since the backup."""
    bench.current.values |= numbers


def run(prompter: ScriptedPrompter, file: Path, *, device: str | None = None) -> tuple[int, str]:
    """Run restore with a recording console; return the exit code and what was printed."""
    console = Console(record=True, width=200)
    code = restore.run_restore(console, prompter, file, device)
    return code, console.export_text()


def applied(bench: Bench) -> list[str]:
    return [j.decode("latin-1") for j in bench.jobs if f'"{fields.APPLY}:1"' in j.decode("latin-1")]


def test_restore_roundtrip(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path)
    old = dict(bench.current.values)
    drift(bench, **{SSID: OTHER_SSID_HEX, NODE: OTHER_NODE_HEX})
    prompter = ScriptedPrompter([PASSWORD, PASSWORD, True])
    code, output = run(prompter, saved)
    assert code == 0 and prompter.exhausted
    assert job_kinds(bench) == ["frame", "node name", "restart"]
    assert bench.current.values[SSID] == old[SSID] and bench.current.values[NODE] == old[NODE]
    assert "✓ Connected, IP 192.168.1.50" in output


def test_restore_asks_password_only_when_needed(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path)
    drift(bench, **{IPV6: "1"})  # the Wi-Fi network is unchanged
    prompter = ScriptedPrompter([True])
    code, output = run(prompter, saved)
    assert code == 0 and prompter.exhausted
    assert not [c for c in prompter.calls if c.kind == "password"]
    assert "does not contain the Wi-Fi password" not in output  # no explanation either
    assert f'"{PASSWORD_NUMBER}:' not in "".join(j.decode("latin-1") for j in bench.jobs)


def test_restore_explains_the_missing_password_in_one_line(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path)
    drift(bench, **{SSID: OTHER_SSID_HEX})
    code, output = run(ScriptedPrompter([PASSWORD, PASSWORD, True]), saved)
    assert code == 0 and output.count(EXPLANATION) == 1
    assert PASSWORD not in output and PASSWORD not in "".join(
        j.decode("latin-1") for j in bench.jobs
    )


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        '{"format": 99, "settings": {}, "info": {}}',
        json.dumps({"format": 1, "settings": {"wifi.password": "x"}, "info": {}}),
        json.dumps({"format": 1, "settings": {"surprise": "x"}, "info": {}}),
    ],
)
def test_restore_rejects_corrupt_file_writes_nothing(
    bench: Bench, tmp_path: Path, content: str, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = tmp_path / "bad.json"
    saved.write_text(content)
    prompter = ScriptedPrompter([])
    code, _ = run(prompter, saved)
    assert code == 2 and prompter.calls == []
    assert bench.opened == [] and bench.jobs == []  # the device was never opened
    assert capsys.readouterr().err.startswith("Error:")
    assert not list(bench.state.rglob("*.json"))


def test_restore_missing_file_is_an_error_before_opening(bench: Bench, tmp_path: Path) -> None:
    code, _ = run(ScriptedPrompter([]), tmp_path / "nowhere.json")
    assert code == 2 and bench.opened == []


def test_restore_command_rejects_corrupt_file_with_exit_two(bench: Bench, tmp_path: Path) -> None:
    saved = tmp_path / "bad.json"
    saved.write_text("{not json")
    result = CliRunner().invoke(cli.app, ["restore", str(saved)])
    assert result.exit_code == 2 and bench.opened == []


def test_restore_other_model_warns_and_skips_unsupported(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path, node_name="BRWNEW", wifi__security="wpa3-sae")
    document = json.loads(saved.read_text())
    document["model"] = "PT-P950NW"
    saved.write_text(json.dumps(document))
    prompter = ScriptedPrompter([True, True])
    code, output = run(prompter, saved)
    warning = prompter.calls[0]
    assert warning.kind == "confirm" and warning.default is False
    assert "PT-P950NW" in output and "PT-P750W" in output
    assert "could not be restored: Security" in output
    assert code == 0 and bench.current.values[NODE] == "BRWNEW"
    assert bench.current.values[fields.AUTH] == "19"  # the security was left alone


def test_restore_other_model_declined_changes_nothing(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path, node_name="BRWNEW")
    document = json.loads(saved.read_text())
    document["model"] = "PT-P950NW"
    saved.write_text(json.dumps(document))
    code, output = run(ScriptedPrompter([False]), saved)
    assert code == 1 and "Nothing was changed." in output and applied(bench) == []


def test_restore_other_serial_of_the_same_model_warns(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path, node_name="BRWNEW")
    document = json.loads(saved.read_text())
    document["serial"] = "OTHER999"
    saved.write_text(json.dumps(document))
    prompter = ScriptedPrompter([False])
    code, output = run(prompter, saved)
    assert code == 1 and prompter.calls[0].default is False
    assert "OTHER999" in output and "ABC123" in output and applied(bench) == []


def test_restore_names_only_unwritable_values_that_differ(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(
        bench,
        tmp_path,
        node_name="BRWNEW",
        ipv4__dns1="unknown",  # differs from what the printer has
        ipv4__dns2="unknown",  # the printer has nothing either
        ipv6__static_address=None,  # missing in the backup: skipped silently
    )
    drift(bench, **{fields.field("ipv4.dns1").number: "C0-A8-01-02"})
    code, output = run(ScriptedPrompter([True]), saved)
    assert code == 0
    assert "could not be restored: DNS server 1" in output
    assert "DNS server 2" not in output.split("could not be restored")[1].split("\n")[0]
    assert "Static IPv6 address" not in output and "unknown in the backup" not in output


def test_restore_dhcp_difference_alone_is_nothing_to_restore(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path, ipv4__address="192.168.1.99", wifi__encryption="tkip")
    prompter = ScriptedPrompter([])
    code, output = run(prompter, saved)
    assert code == 0 and prompter.calls == []
    assert "Nothing to restore \u2013 the printer already has these settings." in output
    assert all(fields.APPLY not in j.decode("latin-1") for j in bench.jobs)
    assert not list(bench.state.rglob("*.json"))  # no backup either


def test_restore_panel_lists_only_what_is_written(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path, ipv4__address="192.168.1.99", node_name="BRWNEW")
    code, output = run(ScriptedPrompter([True]), saved)
    assert code == 0 and "Node name" in output
    assert "IP address" not in output  # the address under DHCP is not written


def test_restore_backup_is_made_after_the_confirmation(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path, node_name="BRWNEW")
    code, _ = run(ScriptedPrompter([False]), saved)
    assert code == 1 and not list(bench.state.rglob("*.json"))


def test_restore_backs_up_current_first(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path)
    drift(bench, **{IPV6: "1"})
    code, output = run(ScriptedPrompter([True]), saved)
    (backup,) = bench.backups_at_apply[0]  # it existed when the job arrived
    assert code == 0 and json.loads(backup.read_text())["settings"]["ipv6.enabled"] is True
    assert f"Current settings backed up  {backup}" in output


def test_restore_with_nothing_to_change_sends_nothing(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path)
    prompter = ScriptedPrompter([])
    code, output = run(prompter, saved)
    assert code == 0 and prompter.calls == []
    assert "Nothing to restore – the printer already has these settings." in output
    assert bench.jobs and all(fields.APPLY not in j.decode("latin-1") for j in bench.jobs)


def test_restore_declined_confirmation_exits_one(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path)
    drift(bench, **{IPV6: "1"})
    code, output = run(ScriptedPrompter([False]), saved)
    assert code == 1 and "Nothing was changed." in output and applied(bench) == []


def test_restore_password_give_up_exits_one(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path)
    drift(bench, **{SSID: OTHER_SSID_HEX})
    code, output = run(ScriptedPrompter(["short"] * 3), saved)
    assert code == 1 and "Nothing was changed." in output and applied(bench) == []


def test_restore_ctrl_c_after_write_names_the_restore_backup(
    monkeypatch: pytest.MonkeyPatch, bench: Bench, tmp_path: Path
) -> None:
    saved = save_current(bench, tmp_path)
    drift(bench, **{IPV6: "1", IP_NUMBER: "00-00-00-00"})
    bench.ip_on_apply = False
    interrupt_the_wait(monkeypatch)
    code, output = run(ScriptedPrompter([True]), saved)
    (backup,) = bench.backups_at_apply[0]
    assert code == 1
    assert f"Cancelled {SEPARATOR} settings were already written. Backup: {backup}" in output


def test_restore_device_gone_while_writing_names_the_restore_backup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from brother_label_wifi.transport import DeviceGone

    bench = Bench(monkeypatch, tmp_path, apply_error=DeviceGone("gone"))
    saved = save_current(bench, tmp_path)
    drift(bench, **{IPV6: "1"})
    code, output = run(ScriptedPrompter([True]), saved)
    (backup,) = bench.backups_at_apply[0]
    assert code == 2 and "Printer disconnected while writing" in output
    assert f"Backup: {backup}" in output and "Traceback" not in output


def test_restore_honours_the_device_option(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = Bench(monkeypatch, tmp_path, devices=[P750W, SECOND])
    saved = save_current_of(bench, tmp_path, "XYZ789")
    drift(bench, **{IPV6: "1"})
    code, _ = run(ScriptedPrompter([True]), saved, device="XYZ789")
    assert code == 0 and [i.serial for i in bench.opened][-1] == "XYZ789"


def test_restore_lets_the_user_pick_one_of_several_printers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, devices=[P750W, SECOND])
    saved = save_current_of(bench, tmp_path, "XYZ789")
    drift(bench, **{IPV6: "1"})
    prompter = ScriptedPrompter(["3:6", True])
    code, _ = run(prompter, saved)
    assert code == 0 and prompter.exhausted
    assert prompter.calls[0].message == "Several printers found. Which one?"
    assert [i.serial for i in bench.opened][-1] == "XYZ789"


def test_restore_offers_access_when_it_is_denied(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path)
    bench.deny_initially = True
    prompter = ScriptedPrompter(["cancel"])
    code, output = run(prompter, saved)
    assert code == 2 and prompter.exhausted
    assert prompter.calls[0].message == "How do you want to continue?"
    assert "brother-label-wifi udev" in output and applied(bench) == []


def test_restore_without_a_printer_exits_with_an_error(
    bench: Bench, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    saved = save_current(bench, tmp_path)
    shutil.rmtree(bench.root / "3-1")
    code, _ = run(ScriptedPrompter([]), saved)
    assert code == 2
    assert "Error: No Brother label printer found" in capsys.readouterr().err


def save_current_of(bench: Bench, tmp_path: Path, serial: str) -> Path:
    """Like `save_current`, for the device with ``serial``."""
    with sessions.open_session(serial, Console(quiet=True)) as session:
        snapshot = sessions.read_snapshot(session)
    path = tmp_path / "saved.json"
    path.write_text(to_json(snapshot))
    return path


def test_restore_encryption_is_derived_from_the_security_kind(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path, wifi__ssid="Other", wifi__encryption="tkip")
    code, output = run(ScriptedPrompter([PASSWORD, PASSWORD, True]), saved)
    (job,) = applied(bench)
    assert code == 0 and "Encryption" not in output and "could not be restored" not in output
    assert f'"{fields.field("wifi.encryption").number}:4"' in job  # derived: AES for WPA2
    assert f'"{PASSWORD_NUMBER}:{PASSWORD_HEX}' in job


def test_restore_with_only_unrestorable_differences_says_nothing_else(
    bench: Bench, tmp_path: Path
) -> None:
    saved = save_current(bench, tmp_path, wifi__security="wpa3-sae")
    code, output = run(ScriptedPrompter([]), saved)
    assert code == 0 and "could not be restored: Security" in output
    assert "Nothing else to restore." in output and "already has" not in output
    assert all(fields.APPLY not in j.decode("latin-1") for j in bench.jobs)


def _static_without_gateway(bench: Bench, tmp_path: Path) -> Path:
    saved = save_current(bench, tmp_path, ipv4__method="static", ipv4__gateway=None)
    bench.current.values.pop(fields.field("ipv4.gateway").number)
    return saved


def test_restore_planning_error_says_nothing_was_changed(
    bench: Bench, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, output = run(ScriptedPrompter([]), _static_without_gateway(bench, tmp_path))
    assert code == 2 and output.count("Nothing was changed.") == 1
    assert "Static settings need a value for" in capsys.readouterr().err
    assert applied(bench) == []


@pytest.mark.parametrize(
    ("outcome", "code"),
    [(restore.Stopped.NOTHING, 0), (restore.Stopped.DECLINED, 1), (restore.Stopped.FAILED, 2)],
)
def test_restore_command_maps_stopped_outcomes_to_exit_codes(
    bench: Bench, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome, code: int
) -> None:
    monkeypatch.setattr(restore, "restore_snapshot", lambda *args: outcome)
    result, _ = run(ScriptedPrompter([]), save_current(bench, tmp_path))
    assert result == code


@pytest.mark.parametrize(
    ("edits", "label"),
    [
        ({"wifi__ssid": ""}, "Network name (SSID)"),
        ({"node_name": "BRW_NEW"}, "Node name"),
        ({"node_name": "BRW-A-VERY-LONG-NAME"}, "Node name"),
    ],
)
def test_restore_names_values_it_cannot_write_and_writes_the_rest(
    bench: Bench, tmp_path: Path, edits: dict, label: str
) -> None:
    saved = save_current(bench, tmp_path, ipv4__dns_method="static", ipv4__dns1="192.168.1.9")
    document = json.loads(saved.read_text())
    document["settings"] |= {key.replace("__", "."): value for key, value in edits.items()}
    document["info"]["info.channel"] = "Kanal ü"  # read-only, never checked for writing
    saved.write_text(json.dumps(document))
    code, output = run(ScriptedPrompter([True, False]), saved)
    (job,) = applied(bench)
    assert code == 0 and f"These settings could not be restored: {label}" in output
    assert f'"{fields.field("ipv4.dns1").number}:C0-A8-01-09"' in job
    assert f'"{SSID}:' not in job and f'"{NODE}:' not in job


def test_restore_on_an_untested_model_writes_only_the_main_settings(
    monkeypatch: pytest.MonkeyPatch, bench: Bench, tmp_path: Path
) -> None:
    from brother_label_wifi.models import ModelProfile
    from brother_label_wifi.security import LEGACY

    saved = save_current(
        bench, tmp_path, node_name="BRWNEW", ipv6__enabled=True, ipv4__dns1="192.168.1.9"
    )
    document = json.loads(saved.read_text())
    document["settings"] |= {"ipv4.dns_method": "static"}
    saved.write_text(json.dumps(document))
    monkeypatch.setattr(
        "brother_label_wifi.models.KNOWN", {"PT-P750W": ModelProfile("PT-P750W", False, LEGACY)}
    )
    code, output = run(ScriptedPrompter([True, True, False]), saved)
    (job,) = applied(bench)
    assert code == 0
    assert "Not restored (not offered on untested models): Node name, IPv6" in output
    assert f'"{fields.field("ipv4.dns1").number}:C0-A8-01-09"' in job
    assert f'"{NODE}:' not in job and f'"{fields.field("ipv6.enabled").number}:' not in job


def test_restore_on_an_untested_model_keeps_only_automatic_or_static_addressing(
    monkeypatch: pytest.MonkeyPatch, bench: Bench, tmp_path: Path
) -> None:
    from brother_label_wifi.models import ModelProfile
    from brother_label_wifi.security import LEGACY

    saved = save_current(bench, tmp_path, ipv4__method="bootp")
    monkeypatch.setattr(
        "brother_label_wifi.models.KNOWN", {"PT-P750W": ModelProfile("PT-P750W", False, LEGACY)}
    )
    code, output = run(ScriptedPrompter([True]), saved)
    assert code == 0 and "not offered on untested models): IPv4 method" in output
    assert "Nothing else to restore." in output and applied(bench) == []


def test_restore_of_a_static_address_does_not_claim_a_connection(
    bench: Bench, tmp_path: Path
) -> None:
    saved = save_current(
        bench,
        tmp_path,
        ipv4__method="static",
        ipv4__address="192.168.1.77",
        ipv4__netmask="255.255.255.0",
        ipv4__gateway="192.168.1.1",
    )
    bench.ip_on_apply = False
    code, output = run(ScriptedPrompter([True, False]), saved)
    assert code == 0 and "Connected" not in output
    assert "static address 192.168.1.77; joining MyWifi could not be confirmed" in output


def test_restore_on_an_untested_model_skips_the_addresses_of_a_skipped_method(
    monkeypatch: pytest.MonkeyPatch, bench: Bench, tmp_path: Path
) -> None:
    from brother_label_wifi.models import ModelProfile
    from brother_label_wifi.security import LEGACY

    saved = save_current(bench, tmp_path, ipv4__method="bootp", ipv4__address="192.168.1.99")
    drift(bench, **{fields.field("ipv4.method").number: "7"})  # the printer is static now
    monkeypatch.setattr(
        "brother_label_wifi.models.KNOWN", {"PT-P750W": ModelProfile("PT-P750W", False, LEGACY)}
    )
    code, output = run(ScriptedPrompter([True]), saved)
    assert code == 0 and applied(bench) == []
    assert "not offered on untested models): IPv4 method, IP address" in output
    assert "Nothing else to restore." in output


def test_restore_offers_a_restart_after_a_method_change(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path, ipv4__dns_method="static", ipv4__dns1="192.168.1.9")
    prompter = ScriptedPrompter([True, True])
    code, _ = run(prompter, saved)
    assert code == 0 and prompter.exhausted
    assert any("Restart the printer now" in c.message for c in prompter.calls)
    assert sum(fake.restarts for fake in bench.fakes) == 1


def test_restore_without_a_method_change_does_not_offer_a_restart(
    bench: Bench, tmp_path: Path
) -> None:
    saved = save_current(bench, tmp_path)
    drift(bench, **{IPV6: "1"})
    prompter = ScriptedPrompter([True])
    code, _ = run(prompter, saved)
    assert code == 0 and not any("Restart the printer now" in c.message for c in prompter.calls)


def test_setup_and_restore_end_without_follow_up_menu(bench: Bench) -> None:
    setup = ScriptedPrompter(change_ssid())
    console = Console(record=True, width=200)
    assert flow.run_setup(console, setup, None) == 0 and setup.exhausted
    assert console.export_text().rstrip().endswith("\u2713 Connected, IP 192.168.1.50")
    (backup,) = bench.state.rglob("*.json")
    back = ScriptedPrompter([PASSWORD, PASSWORD, True])
    code, output = run(back, backup)
    assert code == 0 and back.exhausted
    assert output.rstrip().endswith("\u2713 Connected, IP 192.168.1.50")
    assert bench.current.values[SSID] == "4D-79-57-69-66-69"  # MyWifi again
    assert all(call.message != "Next" for call in [*setup.calls, *back.calls])


def test_restore_has_review_before_the_changes_and_network_before_the_wait(
    bench: Bench, tmp_path: Path
) -> None:
    saved = save_current(bench, tmp_path)
    drift(bench, **{IPV6: "1"})
    _, output = run(ScriptedPrompter([True]), saved)
    review, panel = line_start(output, "Review"), output.index("Changes")
    network, waiting = (
        line_start(output, "Network"),
        output.index("Waiting for the printer"),
    )
    assert review < panel < network < waiting


def test_restore_with_nothing_to_change_has_a_review_section(bench: Bench, tmp_path: Path) -> None:
    _, output = run(ScriptedPrompter([]), save_current(bench, tmp_path))
    assert line_start(output, "Review") < output.index("Nothing to restore")


def test_restore_backup_message_uses_tilde(
    bench: Bench, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = save_current(bench, tmp_path)
    drift(bench, **{IPV6: "1"})
    monkeypatch.setenv("HOME", str(tmp_path))
    _, output = run(ScriptedPrompter([True]), saved)
    assert "backed up  ~/state/" in output


RESTART_NOTE = "The printer restarts to save the new node name."


def test_restore_of_another_node_name_sends_it_after_the_frame_and_restarts(
    bench: Bench, tmp_path: Path
) -> None:
    saved = save_current(bench, tmp_path, node_name="BRWNEW", ipv6__enabled=True)
    prompter = ScriptedPrompter([True])
    code, output = run(prompter, saved)
    assert code == 0 and prompter.exhausted
    assert job_kinds(bench) == ["frame", "node name", "restart"]
    (frame,) = applied(bench)
    assert f'"{NODE}:' not in frame and bench.current.values[NODE] == "BRWNEW"
    assert RESTART_NOTE in output and "\u2713 Connected, IP 192.168.1.50" in output


def test_restore_of_only_another_node_name_sends_no_frame(bench: Bench, tmp_path: Path) -> None:
    saved = save_current(bench, tmp_path, node_name="BRWNEW")
    prompter = ScriptedPrompter([True])
    code, output = run(prompter, saved)
    assert code == 0 and prompter.exhausted and applied(bench) == []
    assert job_kinds(bench) == ["node name", "restart"]
    assert "\u2713 Connected, IP 192.168.1.50" in output


def test_restore_without_another_node_name_says_nothing_of_a_restart(
    bench: Bench, tmp_path: Path
) -> None:
    saved = save_current(bench, tmp_path, ipv6__enabled=True)
    code, output = run(ScriptedPrompter([True]), saved)
    assert code == 0 and "Changes" in output and RESTART_NOTE not in output
    assert job_kinds(bench) == ["frame"]
