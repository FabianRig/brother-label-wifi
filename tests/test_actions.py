"""Tests for the actions of the main menu: choosing a backup to restore and exporting."""

import json
from pathlib import Path

import pytest
from bench import ONLINE, Bench, menus, run_menu
from fakes import KEEP, ScriptedPrompter
from rich.console import Console
from typer.testing import CliRunner

from brother_label_wifi import cli, fields
from brother_label_wifi import session as sessions
from brother_label_wifi.snapshot import to_json
from brother_label_wifi.ui import actions

NODE = fields.field("node_name").number
PICK = "Restore which backup?"
ASK_PATH = "Backup or export file"
OTHER_FILE = "Other file\u2026"


@pytest.fixture
def online(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    """A printer with a network address; the home folder is in tmp."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    return Bench(monkeypatch, tmp_path, values=ONLINE)


def backup_text(node_name: str) -> str:
    """A backup of the printer's present state, with another node name."""
    with sessions.open_session(None, Console(quiet=True)) as session:
        snapshot = sessions.read_snapshot(session)
    document = json.loads(to_json(snapshot))
    document["settings"]["node_name"] = node_name
    return json.dumps(document)


def place_backups(bench: Bench, names: dict[str, str]) -> Path:
    """Write backups (file name: node name) to the backup folder; return the folder."""
    folder = bench.state / "brother-label-wifi"
    folder.mkdir(parents=True)
    for name, node_name in names.items():
        (folder / name).write_text(backup_text(node_name))
    return folder


def node_name(bench: Bench) -> str:
    """The node name the printer stores now, as the printer stores it."""
    return bench.current.values[NODE]


def test_restore_choice_lists_backups_and_other_file(online: Bench) -> None:
    folder = place_backups(
        online,
        {
            "2026-12-25_081211_PT-P750W.json": "BRWOLDEST",
            "2026-12-25_081622_PT-P750W.json": "BRWMIDDLE",
            "2026-12-25_081622_PT-P750W-2.json": "BRWNEWEST",
            "2026-12-25_090000_QL-820NWB.json": "BRWOTHER",
        },
    )
    (folder / "notes.txt").write_text("not a backup")
    chosen = folder / "2026-12-25_081622_PT-P750W.json"
    prompter = ScriptedPrompter(["restore", str(chosen), True, "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted
    pick = next(call for call in prompter.calls if call.message == PICK)
    assert pick.kind == "select" and pick.choices == (
        (str(folder / "2026-12-25_081622_PT-P750W-2.json"), "2026-12-25 08:16:22 (2)"),
        (str(chosen), "2026-12-25 08:16:22"),
        (str(folder / "2026-12-25_081211_PT-P750W.json"), "2026-12-25 08:12:11"),
        ("other", OTHER_FILE),
    )
    assert node_name(online) == "BRWMIDDLE"  # exactly the chosen backup was restored
    assert "✓ Connected, IP 192.168.1.50" in output and len(menus(prompter)) == 2


def test_restore_choice_offers_the_five_newest(online: Bench) -> None:
    folder = place_backups(
        online, {f"2026-12-2{day}_080000_PT-P750W.json": "BRWX" for day in range(1, 8)}
    )
    newest = folder / "2026-12-27_080000_PT-P750W.json"
    prompter = ScriptedPrompter(["restore", str(newest), False, "quit"])  # then not written
    code, _ = run_menu(prompter)
    pick = next(call for call in prompter.calls if call.message == PICK)
    assert code == 0 and prompter.exhausted
    assert [title for _, title in pick.choices] == [
        *(f"2026-12-2{day} 08:00:00" for day in range(7, 2, -1)),
        OTHER_FILE,
    ]


def test_restore_choice_other_file_asks_for_the_path(online: Bench, tmp_path: Path) -> None:
    place_backups(online, {"2026-12-25_081211_PT-P750W.json": "BRWOLD"})
    (tmp_path / "home" / "saved.json").write_text(backup_text("BRWSAVED"))
    prompter = ScriptedPrompter(["restore", "other", "~/saved.json", True, "quit"])
    code, _ = run_menu(prompter)
    assert code == 0 and prompter.exhausted and node_name(online) == "BRWSAVED"


def test_restore_choice_without_backups_asks_path(online: Bench, tmp_path: Path) -> None:
    (tmp_path / "home" / "saved.json").write_text(backup_text("BRWSAVED"))
    prompter = ScriptedPrompter(["restore", "~/saved.json", True, "quit"])
    code, _ = run_menu(prompter)
    assert code == 0 and prompter.exhausted and node_name(online) == "BRWSAVED"
    ask = next(call for call in prompter.calls if call.message == ASK_PATH)
    assert ask.kind == "text" and all(call.message != PICK for call in prompter.calls)
    assert ask.validate is not None
    assert ask.validate(str(tmp_path / "nowhere.json")) == "File not found"
    assert ask.validate(str(tmp_path / "home")) == "File not found"  # a folder is no file
    assert ask.validate("~/saved.json") is None


def test_restore_choice_of_a_broken_file_is_reported_and_back_to_the_menu(
    online: Bench, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "home" / "broken.json").write_text("{not json")
    prompter = ScriptedPrompter(["restore", "~/broken.json", "quit"])
    code, _ = run_menu(prompter)
    assert code == 0 and prompter.exhausted and len(menus(prompter)) == 2
    assert "Error: Not valid JSON" in capsys.readouterr().err
    assert list(online.state.rglob("*.json")) == []  # no backup: nothing was about to be written


@pytest.mark.parametrize(
    ("backups", "answers"),
    [
        (False, ["export", KeyboardInterrupt()]),
        (False, ["export", KEEP, KeyboardInterrupt()]),
        (True, ["restore", KeyboardInterrupt()]),
        (True, ["restore", "other", KeyboardInterrupt()]),
        (False, ["restore", KeyboardInterrupt()]),
    ],
    ids=["export path", "overwrite", "backup choice", "other file", "file path"],
)
def test_ctrl_c_in_export_or_restore_choice_returns_to_main_menu(
    online: Bench, tmp_path: Path, backups: bool, answers: list
) -> None:
    existing = tmp_path / "home" / "PT-P750W-settings.json"
    existing.write_text("old")
    if backups:
        place_backups(online, {"2026-12-25_081211_PT-P750W.json": "BRWOLD"})
    prompter = ScriptedPrompter([*answers, "quit"])
    code, output = run_menu(prompter)
    assert code == 0 and prompter.exhausted and len(menus(prompter)) == 2
    assert "Cancelled" not in output and "Nothing was changed" not in output
    assert existing.read_text() == "old"
    assert online.backups_at_apply == []


def test_export_default_is_home(online: Bench, tmp_path: Path) -> None:
    prompter = ScriptedPrompter(["export", KEEP, "quit"])
    code, output = run_menu(prompter)
    target = tmp_path / "home" / "PT-P750W-settings.json"
    ask = next(call for call in prompter.calls if call.message == "Export to")
    assert code == 0 and ask.default == "~/PT-P750W-settings.json"
    assert target.exists() and "MyWifi" in target.read_text()
    assert "Exported to ~/PT-P750W-settings.json" in output


def test_export_refuses_a_folder_while_typing(online: Bench, tmp_path: Path) -> None:
    prompter = ScriptedPrompter(["export", KEEP, "quit"])
    run_menu(prompter)
    ask = next(call for call in prompter.calls if call.message == "Export to")
    assert ask.validate is not None
    assert ask.validate("~") == "That is a folder"
    assert ask.validate(f" {tmp_path} ") == "That is a folder"
    assert ask.validate("  ") == "Enter a file name"
    assert ask.validate("~/saved.json") is None


def test_export_asks_before_overwriting(online: Bench, tmp_path: Path) -> None:
    target = tmp_path / "home" / "PT-P750W-settings.json"
    target.write_text("old")
    prompter = ScriptedPrompter(["export", KEEP, False, "export", KEEP, True, "quit"])
    code, output = run_menu(prompter)
    overwrite = [call for call in prompter.calls if call.message == "Overwrite?"]
    assert code == 0 and prompter.exhausted
    assert len(overwrite) == 2 and all(call.default is False for call in overwrite)
    assert output.count("Exported to") == 1 and "MyWifi" in target.read_text()


def test_export_file_appearing_meanwhile_does_not_suggest_force(
    online: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def racing(snapshot, path, overwrite):
        raise FileExistsError(17, "File exists", str(path))

    monkeypatch.setattr(actions, "write_export", racing)
    code, output = run_menu(ScriptedPrompter(["export", KEEP, "quit"]))
    assert code == 0
    assert "already exists" in output and "--force" not in output
    assert "Exported to" not in output


def _refuse(*args: object) -> int:
    raise AssertionError("the wrong flow was started")


@pytest.mark.parametrize("code", [0, 1, 2])
def test_cli_setup_command_runs_wizard_directly(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    seen: list[str | None] = []

    def fake_setup(console, prompter, device):
        seen.append(device)
        return code

    monkeypatch.setattr(cli, "run_setup", fake_setup)
    monkeypatch.setattr(cli, "run_menu", _refuse)
    runner = CliRunner()
    assert runner.invoke(cli.app, ["setup"]).exit_code == code
    assert runner.invoke(cli.app, ["setup", "--device", "ABC123"]).exit_code == code
    assert runner.invoke(cli.app, ["--device", "XYZ789", "setup"]).exit_code == code
    assert seen == [None, "ABC123", "XYZ789"]


def test_cli_no_command_runs_menu(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    def fake_menu(console, prompter, device):
        seen.append(device)
        return 2

    monkeypatch.setattr(cli, "run_menu", fake_menu)
    monkeypatch.setattr(cli, "run_setup", _refuse)
    runner = CliRunner()
    assert runner.invoke(cli.app, []).exit_code == 2
    assert runner.invoke(cli.app, ["--device", "ABC123"]).exit_code == 2
    assert seen == [None, "ABC123"]
    help_text = runner.invoke(cli.app, ["--help"]).output
    assert "setup" in help_text


def test_cli_setup_cancel_exits_1(online: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    prompter = ScriptedPrompter([KeyboardInterrupt(), True])
    monkeypatch.setattr(cli, "QuestionaryPrompter", lambda: prompter)
    result = CliRunner().invoke(cli.app, ["setup"])
    assert result.exit_code == 1 and prompter.exhausted
    assert "Cancelled \u2013 nothing was changed." in result.output
    assert "Aborted" not in result.output


def test_cli_menu_ctrl_c_quits_without_aborting(
    online: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompter = ScriptedPrompter(["export", KeyboardInterrupt(), KeyboardInterrupt()])
    monkeypatch.setattr(cli, "QuestionaryPrompter", lambda: prompter)
    result = CliRunner().invoke(cli.app, [])
    assert result.exit_code == 0 and prompter.exhausted
    assert "Aborted" not in result.output
