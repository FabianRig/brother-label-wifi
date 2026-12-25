"""``help [COMMAND]`` shows the same text as ``--help`` and never starts the menu."""

import pytest
from typer.testing import CliRunner

from brother_label_wifi import cli
from brother_label_wifi.cli import app

runner = CliRunner()


def test_help_without_command_equals_root_help():
    expected = runner.invoke(app, ["--help"])
    result = runner.invoke(app, ["help"])
    assert result.exit_code == 0
    assert result.output == expected.output


@pytest.mark.parametrize("name", ["restore", "show", "status"])
def test_help_command_equals_command_help(name):
    expected = runner.invoke(app, [name, "--help"])
    result = runner.invoke(app, ["help", name])
    assert result.exit_code == 0
    assert result.output == expected.output


def test_help_unknown_command_fails():
    result = runner.invoke(app, ["help", "nonsense"])
    assert result.exit_code == 2
    assert "No such command" in result.output
    assert "nonsense" in result.output


def test_help_is_listed_in_root_help():
    result = runner.invoke(app, ["--help"])
    assert "Show help for the tool or one command." in result.output


def _refuse(*args: object, **kwargs: object) -> None:
    raise AssertionError("help must not start the menu or open the printer")


@pytest.mark.parametrize("args", [["help"], ["help", "show"]])
def test_help_neither_starts_menu_nor_opens_usb(monkeypatch, args):
    monkeypatch.setattr(cli, "run_menu", _refuse)
    monkeypatch.setattr(cli, "open_session", _refuse)
    monkeypatch.setattr(cli, "find_printers", _refuse)
    assert runner.invoke(app, args).exit_code == 0


def test_help_help_shows_usage_of_help_command():
    result = runner.invoke(app, ["help", "help"])
    assert result.exit_code == 0
    assert "help [OPTIONS] [COMMAND]" in result.output
    assert result.output == runner.invoke(app, ["help", "--help"]).output


def test_help_with_extra_argument_fails():
    assert runner.invoke(app, ["help", "show", "extra"]).exit_code == 2
