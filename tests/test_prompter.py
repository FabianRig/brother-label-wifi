"""Tests for the parts of the questionary adapter that need no terminal."""

import getpass

import pytest
import questionary
from fakes import ScriptedPrompter

from brother_label_wifi.secret import Secret
from brother_label_wifi.ui.prompter import (
    Cancellable,
    QuestionaryPrompter,
    SetupCancelled,
    inline_validator,
    or_back,
    unless_cancelled,
)


def test_inline_validator_returns_true_when_valid() -> None:
    assert inline_validator(lambda value: None)("x") is True


def test_inline_validator_returns_the_message_when_invalid() -> None:
    assert inline_validator(lambda value: "too short")("x") == "too short"


def test_password_prompt_echoes_nothing(monkeypatch, capsys) -> None:
    asked: list[tuple] = []

    def fake_getpass(*args, **kwargs) -> str:
        asked.append((args, kwargs))
        return "s3cret-pass"

    monkeypatch.setattr(getpass, "getpass", fake_getpass)
    assert QuestionaryPrompter().password("Wi-Fi [password]") == Secret("s3cret-pass")
    out = capsys.readouterr().out
    assert "Wi-Fi [password]" in out
    assert "*" not in out and "s3cret-pass" not in out
    # rich prints the prompt itself and hands getpass an empty one
    assert len(asked) == 1 and asked[0][0][0] == ""


def test_password_prompt_ctrl_c_raises_keyboard_interrupt(monkeypatch) -> None:
    def interrupted(*args, **kwargs) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(getpass, "getpass", interrupted)
    with pytest.raises(KeyboardInterrupt):
        QuestionaryPrompter().password("Wi-Fi password")


def test_password_prompt_ctrl_d_is_treated_like_ctrl_c(monkeypatch) -> None:
    def end_of_input(*args, **kwargs) -> str:
        raise EOFError

    monkeypatch.setattr(getpass, "getpass", end_of_input)
    with pytest.raises(KeyboardInterrupt):
        QuestionaryPrompter().password("Wi-Fi password")


@pytest.mark.parametrize("stop", [KeyboardInterrupt, EOFError])
def test_password_prompt_ends_its_line_when_interrupted(monkeypatch, capsys, stop) -> None:
    def interrupted(*args, **kwargs) -> str:
        raise stop

    monkeypatch.setattr(getpass, "getpass", interrupted)
    with pytest.raises(KeyboardInterrupt):
        QuestionaryPrompter().password("Wi-Fi password")
    out = capsys.readouterr().out
    assert "Wi-Fi password" in out and out.endswith("\n")  # the next question starts on its own


class _EndOfInput:
    """A questionary question whose answer is Ctrl+D on an empty line."""

    def unsafe_ask(self) -> str:
        raise EOFError


@pytest.mark.parametrize(
    ("kind", "ask"),
    [
        ("text", lambda prompter: prompter.text("Export to")),
        ("confirm", lambda prompter: prompter.confirm("Overwrite?")),
        ("select", lambda prompter: prompter.select("Security", [("open", "Open")])),
    ],
)
def test_ctrl_d_in_a_question_is_treated_like_ctrl_c(monkeypatch, kind, ask) -> None:
    monkeypatch.setattr(questionary, kind, lambda *args, **kwargs: _EndOfInput())
    with pytest.raises(KeyboardInterrupt):
        ask(QuestionaryPrompter())


def _interrupted() -> str:
    raise KeyboardInterrupt


def test_or_back_returns_the_answer_or_on_ctrl_c_the_way_back() -> None:
    assert or_back(lambda: "answer", "back") == "answer"
    assert or_back(_interrupted, "back") == "back"


def test_unless_cancelled_asks_again_after_no() -> None:
    prompter = ScriptedPrompter([KeyboardInterrupt(), False, "MyWifi"])
    assert unless_cancelled(prompter, lambda: prompter.text("SSID")) == "MyWifi"
    assert [call.message for call in prompter.calls] == ["SSID", "Cancel setup?", "SSID"]
    assert prompter.calls[1].kind == "confirm" and prompter.calls[1].default is False


@pytest.mark.parametrize("answer", [True, KeyboardInterrupt()], ids=["yes", "ctrl-c"])
def test_unless_cancelled_cancels_on_yes_or_a_second_ctrl_c(answer) -> None:
    prompter = ScriptedPrompter([KeyboardInterrupt(), answer])
    with pytest.raises(SetupCancelled):
        unless_cancelled(prompter, lambda: prompter.text("SSID"))
    assert prompter.exhausted and prompter.calls[-1].message == "Cancel setup?"


def _pair(prompter) -> tuple[str, str]:
    return prompter.text("First"), prompter.text("Second")


def test_as_one_question_of_a_cancellable_starts_again_from_the_first() -> None:
    inner = ScriptedPrompter(["a", KeyboardInterrupt(), False, "b", "c"])
    assert Cancellable(inner).as_one_question(_pair) == ("b", "c")
    messages = [call.message for call in inner.calls]
    assert messages == ["First", "Second", "Cancel setup?", "First", "Second"]


def test_as_one_question_of_a_plain_prompter_asks_plainly() -> None:
    prompter = ScriptedPrompter(["a", "b"])
    assert prompter.as_one_question(_pair) == ("a", "b")
    interrupted = ScriptedPrompter(["a", KeyboardInterrupt()])
    with pytest.raises(KeyboardInterrupt):
        interrupted.as_one_question(_pair)
