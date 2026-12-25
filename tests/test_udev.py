"""Tests for the udev rule, the access grant and the access dialogs. No command is ever run."""

import getpass
import itertools
import pwd
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest
from bench import P750W, Bench, change_ssid
from fakes import KEEP, ScriptedPrompter
from rich.console import Console
from typer.testing import CliRunner

from brother_label_wifi import cli, session, system, udev
from brother_label_wifi.transport import AccessDenied, DeviceInfo
from brother_label_wifi.ui import flow
from brother_label_wifi.ui.extended import REVIEW

DEV = "/dev/bus/usb/003/005"
CHOWN = ["sudo", "chown", "tester", DEV]
NO_CHANGES = [KEEP, KEEP, KEEP, KEEP, REVIEW]  # keep every setting, so nothing is written
runner = CliRunner()


def as_user(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Let the process owner be ``name``."""
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name=name))


@pytest.fixture(autouse=True)
def user(monkeypatch: pytest.MonkeyPatch) -> None:
    as_user(monkeypatch, "tester")
    monkeypatch.setattr(getpass, "getuser", lambda: "from-the-environment")


class Commands:
    """Stands in for `system.run_command`: records argument lists, answers with set statuses."""

    def __init__(self, bench: Bench | None = None, statuses: list[int] | None = None) -> None:
        self.bench, self.statuses = bench, list(statuses or [])
        self.argvs: list[list[str]] = []
        self.staged: list[str] = []  # content of the staged rule file when the install ran

    def __call__(self, argv: list[str]) -> int:
        self.argvs.append(list(argv))
        if argv[:2] == ["sudo", "install"]:
            self.staged.append(Path(argv[4]).read_text())
        status = self.statuses.pop(0) if self.statuses else 0
        if status == 0 and self.bench is not None:
            self.bench.granted = True
        return status


@pytest.fixture
def nixos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(system, "is_nixos", lambda: True)


@pytest.fixture
def other_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(system, "is_nixos", lambda: False)


def run_flow(prompter: ScriptedPrompter) -> tuple[int, str]:
    console = Console(record=True, width=200)
    code = flow.run_setup(console, prompter, None)
    return code, console.export_text()


def run_cli(*args: str):
    return runner.invoke(cli.app, list(args), env={"COLUMNS": "200", "NO_COLOR": "1"})


# --- rule and commands -------------------------------------------------------------------------


def test_rule_text() -> None:
    lines = udev.RULE.splitlines()
    assert lines[0] == (
        "# brother-label-wifi: USB access to Brother devices for the logged-in user and group lp"
    )
    assert lines[1] == (
        'SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="04f9", '
        'TAG+="uaccess", GROUP="lp", MODE="0660"'
    )
    assert len(lines) == 2


def test_rule_file_sorts_before_the_uaccess_step() -> None:
    assert udev.RULE_PATH == Path("/etc/udev/rules.d/70-brother-label-wifi.rules")
    assert udev.RULE_PATH.name < "73-seat-late.rules"


def test_install_commands(tmp_path: Path) -> None:
    staged = tmp_path / "rule"
    assert udev.install_commands(staged) == [
        ["sudo", "install", "-m", "0644", str(staged), str(udev.RULE_PATH)],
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


def test_grant_command_names_the_current_user() -> None:
    assert udev.grant_command(DEV) == CHOWN


def test_nixos_snippet_installs_the_rule_as_a_package() -> None:
    snippet = udev.nixos_snippet()
    assert snippet.startswith("services.udev.packages = [")
    assert "(pkgs.writeTextDir \"lib/udev/rules.d/70-brother-label-wifi.rules\" ''" in snippet
    assert 'ATTR{idVendor}=="04f9", TAG+="uaccess"' in snippet
    assert "extraRules" not in snippet
    steps = " ".join(udev.nixos_steps())
    assert "configuration.nix" in steps and "sudo nixos-rebuild switch" in steps
    assert "Unplug the printer" in steps


# --- the udev command --------------------------------------------------------------------------


def test_udev_command_prints_rule_and_install_commands(other_linux) -> None:
    result = run_cli("udev")
    assert result.exit_code == 0
    assert 'TAG+="uaccess"' in result.output
    assert "sudo udevadm control --reload-rules" in result.output
    assert f"sudo install -m 0644 70-brother-label-wifi.rules {udev.RULE_PATH}" in result.output


def test_nixos_prints_snippet_only(nixos) -> None:
    result = run_cli("udev")
    assert result.exit_code == 0
    assert "services.udev.packages" in result.output and "nixos-rebuild switch" in result.output
    assert "sudo install" not in result.output and "udevadm" not in result.output


def test_udev_install_on_nixos_only_explains(nixos, monkeypatch: pytest.MonkeyPatch) -> None:
    commands = Commands()
    monkeypatch.setattr(system, "run_command", commands)
    result = run_cli("udev", "--install")
    assert result.exit_code == 0 and commands.argvs == []
    assert "NixOS manages udev rules in its configuration" in result.output
    assert "services.udev.packages" in result.output


def install_with(monkeypatch: pytest.MonkeyPatch, answers: list, statuses=None):
    commands = Commands(statuses=statuses)
    monkeypatch.setattr(system, "run_command", commands)
    prompter = ScriptedPrompter(answers)
    monkeypatch.setattr(cli, "QuestionaryPrompter", lambda: prompter)
    return commands, prompter, run_cli("udev", "--install")


def test_udev_install_shows_asks_runs_and_reports(other_linux, monkeypatch) -> None:
    commands, prompter, result = install_with(monkeypatch, [True])
    assert result.exit_code == 0
    assert [a[:3] for a in commands.argvs] == [
        ["sudo", "install", "-m"],
        ["sudo", "udevadm", "control"],
        ["sudo", "udevadm", "trigger"],
    ]
    assert commands.staged == [udev.RULE]  # the rule file existed with the rule's text
    assert not Path(commands.argvs[0][4]).exists()  # and is removed afterwards
    assert "sudo udevadm trigger" in result.output  # commands were shown in full first
    assert prompter.calls[0].default is False
    assert "installed" in result.output.lower()


def test_udev_install_declined_runs_nothing(other_linux, monkeypatch) -> None:
    commands, _, result = install_with(monkeypatch, [False])
    assert commands.argvs == [] and result.exit_code == 1


def test_udev_install_stops_at_the_first_failing_command(other_linux, monkeypatch) -> None:
    commands, _, result = install_with(monkeypatch, [True], statuses=[0, 1])
    assert len(commands.argvs) == 2 and result.exit_code == 2
    assert "failed" in result.output.lower()


# --- single commands: text error with a two-stage hint -----------------------------------------


@pytest.mark.parametrize("command", ["show", "export"])
def test_single_command_gives_a_two_stage_hint(
    command: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from fakes import make_sysfs

    def denied(info: DeviceInfo):
        raise AccessDenied(info)

    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [P750W]))
    monkeypatch.setattr(session, "transport_factory", denied)
    result = run_cli(command)
    assert result.exit_code == 2
    lines = result.output.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("Error:"))
    assert lines[first].startswith("Error: Permission denied opening") and DEV in lines[first]
    assert lines[first + 1 :] == [
        "Quick fix (until the printer is unplugged or restarted):",
        f"  sudo chown tester {DEV}",
        "Permanent fix:",
        "  brother-label-wifi udev    shows the rule and how to install it",
    ]


# --- guided flow: access refused when opening --------------------------------------------------


@pytest.fixture
def denied(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path, deny_initially=True)


def test_grant_now_runs_the_shown_command_and_continues(
    denied: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(denied)
    monkeypatch.setattr(system, "run_command", commands)
    prompter = ScriptedPrompter(["grant", True, *NO_CHANGES])
    code, output = run_flow(prompter)
    assert code == 0 and prompter.exhausted
    assert commands.argvs == [CHOWN]
    select, confirm = prompter.calls[0], prompter.calls[1]
    assert select.message == "How do you want to continue?"
    assert [v for v, _ in select.choices] == ["grant", "permanent", "cancel"]
    assert dict(select.choices)["grant"] == "Grant access now (until the printer is unplugged)"
    assert dict(select.choices)["permanent"] == "Set up permanent access (udev rule)"
    assert confirm.message == "Run it?" and confirm.default is False
    assert f"This runs:\n  sudo chown tester {DEV}" in output
    assert "No changes." in output


def test_declining_the_command_prints_both_commands_and_exits(
    denied: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(denied)
    monkeypatch.setattr(system, "run_command", commands)
    code, output = run_flow(ScriptedPrompter(["grant", False]))
    assert code == 2 and commands.argvs == []
    assert f"sudo chown tester {DEV}" in output and "brother-label-wifi udev" in output


def test_cancel_prints_both_commands_and_exits(
    denied: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(denied)
    monkeypatch.setattr(system, "run_command", commands)
    code, output = run_flow(ScriptedPrompter(["cancel"]))
    assert code == 2 and commands.argvs == []
    assert f"sudo chown tester {DEV}" in output and "brother-label-wifi udev" in output
    assert "until the printer is unplugged" in output


def test_failed_command_is_reported_and_the_dialog_comes_back(
    denied: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(denied, statuses=[1, 0])
    monkeypatch.setattr(system, "run_command", commands)
    prompter = ScriptedPrompter(["grant", True, "grant", True, *NO_CHANGES])
    code, output = run_flow(prompter)
    assert code == 0 and prompter.exhausted and len(commands.argvs) == 2
    assert "The command failed (exit status 1)." in output


def test_the_dialog_is_offered_at_most_three_times(
    denied: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(denied, statuses=[1, 1, 1])
    monkeypatch.setattr(system, "run_command", commands)
    prompter = ScriptedPrompter(["grant", True] * 3)
    code, output = run_flow(prompter)
    assert code == 2 and prompter.exhausted and len(commands.argvs) == 3
    assert "brother-label-wifi udev" in output


def test_access_that_does_not_arrive_within_five_seconds_offers_again(
    denied: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands()  # succeeds, but the bench stays denied
    monkeypatch.setattr(system, "run_command", commands)
    code, _ = run_flow(ScriptedPrompter(["grant", True, "cancel"]))
    assert code == 2 and 5 <= denied.clock.now < 6


def test_permanent_access_installs_the_rule_and_continues(
    denied: Bench, other_linux, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(denied)
    monkeypatch.setattr(system, "run_command", commands)
    prompter = ScriptedPrompter(["permanent", True, *NO_CHANGES])
    code, output = run_flow(prompter)
    assert code == 0 and prompter.exhausted
    assert [a[1] for a in commands.argvs] == ["install", "udevadm", "udevadm"]
    assert commands.staged == [udev.RULE]
    assert prompter.calls[1].default is False
    assert "sudo udevadm control --reload-rules" in output


def test_permanent_access_declined_prints_commands_and_exits(
    denied: Bench, other_linux, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(denied)
    monkeypatch.setattr(system, "run_command", commands)
    code, output = run_flow(ScriptedPrompter(["permanent", False]))
    assert code == 2 and commands.argvs == []
    assert "brother-label-wifi udev" in output


def test_permanent_access_on_nixos_shows_the_snippet_and_can_grant_now(
    denied: Bench, nixos, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(denied)
    monkeypatch.setattr(system, "run_command", commands)
    prompter = ScriptedPrompter(["permanent", True, True, *NO_CHANGES])
    code, output = run_flow(prompter)
    assert code == 0 and prompter.exhausted and commands.argvs == [CHOWN]
    assert "services.udev.packages" in output and "sudo nixos-rebuild switch" in output
    assert prompter.calls[1].message == "Grant access now as well, to continue right away?"
    assert prompter.calls[1].default is False
    assert prompter.calls[2].message == "Run it?"


def test_permanent_access_on_nixos_without_granting_exits_with_a_note(
    denied: Bench, nixos, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(denied)
    monkeypatch.setattr(system, "run_command", commands)
    code, output = run_flow(ScriptedPrompter(["permanent", False]))
    assert code == 2 and commands.argvs == []
    assert "run this tool again" in output


# --- guided flow: access lost after a write ----------------------------------------------------


def test_lost_access_after_a_restart_can_be_granted_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, replug_after_polls=1, deny_reopen=True)
    commands = Commands(bench)
    monkeypatch.setattr(system, "run_command", commands)
    prompter = ScriptedPrompter(change_ssid(then=["restart", True]))
    code, output = run_flow(prompter)
    assert code == 0 and prompter.exhausted
    assert commands.argvs == [CHOWN]
    assert "earlier access grant was lost" in output
    assert "✓ Connected, IP 192.168.1.50" in output


def test_lost_access_declined_keeps_the_backup_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, replug_after_polls=1, deny_reopen=True)
    commands = Commands(bench)
    monkeypatch.setattr(system, "run_command", commands)
    code, output = run_flow(ScriptedPrompter(change_ssid(then=["restart", False])))
    backup = next(bench.state.rglob("*.json"))
    assert code == 2 and commands.argvs == []
    assert "Permission denied opening PT-P750W" in capsys.readouterr().err
    assert f"Backup: {backup}" in output and f"restore {backup}" in output


# --- fixes after review ------------------------------------------------------------------------

HINT = [
    "Quick fix (until the printer is unplugged or restarted):",
    f"  sudo chown tester {DEV}",
    "Permanent fix:",
    "  brother-label-wifi udev    shows the rule and how to install it",
]


def test_grant_now_shows_the_command_it_runs(denied: Bench, monkeypatch) -> None:
    names = itertools.count()  # every lookup of the user name gives another name
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name=f"user{next(names)}"))
    commands = Commands(denied)
    monkeypatch.setattr(system, "run_command", commands)
    _, output = run_flow(ScriptedPrompter(["grant", True, *NO_CHANGES]))
    (argv,) = commands.argvs
    assert f"  {shlex.join(argv)}" in output  # the shown command is the one that ran


def test_cancel_prints_the_same_hint_as_the_single_commands(denied: Bench) -> None:
    _, output = run_flow(ScriptedPrompter(["cancel"]))
    assert output.splitlines()[-4:] == HINT


def test_restore_command_offers_access_and_ends_with_the_two_stage_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path)
    backup = tmp_path / "backup.json"
    assert run_cli("export", str(backup)).exit_code == 0
    bench.deny_initially = True
    prompter = ScriptedPrompter(["cancel"])
    monkeypatch.setattr(cli, "QuestionaryPrompter", lambda: prompter)
    result = run_cli("restore", str(backup))
    assert result.exit_code == 2 and prompter.exhausted
    assert result.output.splitlines()[-4:] == HINT


def test_udev_install_reports_a_file_error_as_one_line(
    other_linux, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken():
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(udev, "staged_rule", broken)
    prompter = ScriptedPrompter([])
    monkeypatch.setattr(cli, "QuestionaryPrompter", lambda: prompter)
    result = run_cli("udev", "--install")
    assert result.exit_code == 2
    assert "Error: No space left on device" in result.output
    assert "Traceback" not in result.output


def no_user(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_entry(uid: int):
        raise KeyError(uid)

    def fail():
        raise OSError("no user")

    monkeypatch.setattr(pwd, "getpwuid", no_entry)
    monkeypatch.setattr(getpass, "getuser", fail)


def test_user_name_is_the_process_owner_not_the_environment() -> None:
    assert udev.current_user() == "tester"


def test_user_name_falls_back_to_the_login_name(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_entry(uid: int):
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwuid", no_entry)
    assert udev.current_user() == "from-the-environment"


def test_the_access_dialog_neutralises_control_characters(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    evil = P750W | {"product": "PT-P750W\x1b[2J"}
    Bench(monkeypatch, tmp_path, devices=[evil], deny_initially=True)
    code, output = run_flow(ScriptedPrompter(["cancel"]))
    assert code == 2 and "Permission denied" in output and "\x1b" not in output


def test_unknown_user_name_still_gives_the_hint_with_a_placeholder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, deny_initially=True)
    no_user(monkeypatch)
    result = run_cli("show")
    assert result.exit_code == 2
    assert f"  sudo chown $USER {DEV}" in result.output
    assert bench.opened == []


def test_unknown_user_name_does_not_offer_the_grant(
    denied: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_user(monkeypatch)
    prompter = ScriptedPrompter(["cancel"])
    code, output = run_flow(prompter)
    assert code == 2
    assert [v for v, _ in prompter.calls[0].choices] == ["permanent", "cancel"]
    assert "user name could not be determined" in output


def test_unknown_user_name_on_nixos_skips_the_grant_question(
    denied: Bench, nixos, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_user(monkeypatch)
    prompter = ScriptedPrompter(["permanent"])
    code, _ = run_flow(prompter)
    assert code == 2 and prompter.exhausted


def test_grants_after_a_write_are_limited_like_the_dialog(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = Bench(monkeypatch, tmp_path, ip_on_apply=False, replug_after_polls=1, deny_reopen=True)
    commands = Commands()  # succeeds, but the printer stays denied
    monkeypatch.setattr(system, "run_command", commands)
    prompter = ScriptedPrompter(change_ssid(then=["restart", True, True, True]))
    code, output = run_flow(prompter)
    backup = next(bench.state.rglob("*.json"))
    assert code == 2 and prompter.exhausted and len(commands.argvs) == 3
    assert f"Backup: {backup}" in output and f"restore {backup}" in output
