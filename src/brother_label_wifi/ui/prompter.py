"""Asking the user questions: the `Prompter` protocol, its questionary implementation and what
Ctrl+C means.

The wizard only talks to `Prompter`, so it can be tested without a terminal. Ctrl+C (and Ctrl+D)
in any question raises `KeyboardInterrupt`. Only the helpers here turn it into "one level back":
`or_back` for menus and the questions of an action, `unless_cancelled` (and `Cancellable`) for the
linear part of the setup, which asks "Cancel setup?" first.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Protocol

import questionary
from rich.console import Console
from rich.text import Text

from brother_label_wifi.secret import Secret

type Validator = Callable[[str], str | None]  # error message, or None if the input is fine

STYLE = questionary.Style(
    [
        ("qmark", "fg:ansicyan bold"),
        ("question", "bold"),
        ("answer", "fg:ansicyan bold"),
        ("pointer", "fg:ansicyan bold"),
        ("highlighted", "fg:ansicyan bold"),
        ("instruction", "fg:ansibrightblack"),
    ]
)


class Prompter(Protocol):
    """The questions the wizard can ask.

    A class that subclasses it gets the plain `as_one_question`.
    """

    def select(
        self, message: str, choices: list[tuple[str, str]], default: str | None = None
    ) -> str:
        """Pick one of ``choices`` (value, display text pairs); return its value."""
        ...

    def text(self, message: str, default: str = "", validate: Validator | None = None) -> str:
        """Ask for a line of text; ``validate`` messages are shown while typing."""
        ...

    def password(self, message: str) -> Secret:
        """Ask for a secret without echoing it."""
        ...

    def confirm(self, message: str, default: bool = False) -> bool:
        """Ask a yes/no question."""
        ...

    def as_one_question[T](self, ask: Callable[["Prompter"], T]) -> T:
        """Let ``ask`` put several questions as one, such as a password and its repetition.

        Here they are asked plainly; `Cancellable` restarts them after "Cancel setup?".
        """
        return ask(self)


def inline_validator(validate: Validator) -> Callable[[str], bool | str]:
    """Adapt ``validate`` to questionary: True if valid, otherwise the error message."""

    def check(value: str) -> bool | str:
        message = validate(value)
        return True if message is None else message

    return check


@contextmanager
def _ctrl_d_as_ctrl_c() -> Iterator[None]:
    """Treat Ctrl+D on an empty line (end of input) like Ctrl+C."""
    try:
        yield
    except EOFError:
        raise KeyboardInterrupt from None


class QuestionaryPrompter(Prompter):
    """A `Prompter` that asks in the terminal with questionary."""

    def select(
        self, message: str, choices: list[tuple[str, str]], default: str | None = None
    ) -> str:
        """Pick one of ``choices`` with the arrow keys."""
        items = [questionary.Choice(title=title, value=value) for value, title in choices]
        with _ctrl_d_as_ctrl_c():
            return questionary.select(
                message, choices=items, default=default, style=STYLE
            ).unsafe_ask()

    def text(self, message: str, default: str = "", validate: Validator | None = None) -> str:
        """Ask for a line of text, with the default prefilled."""
        check = inline_validator(validate) if validate is not None else None
        with _ctrl_d_as_ctrl_c():
            return questionary.text(
                message, default=default, validate=check, style=STYLE
            ).unsafe_ask()

    def password(self, message: str) -> Secret:
        """Ask for a secret; nothing is echoed, not even one mark per character."""
        prompt = Text.assemble(("?", "bold cyan"), " ", (message, "bold"), " ")
        console = Console()
        with _ctrl_d_as_ctrl_c():
            try:
                return Secret(console.input(prompt, password=True))
            except (KeyboardInterrupt, EOFError):
                console.print()  # getpass ends the line only after an answer
                raise

    def confirm(self, message: str, default: bool = False) -> bool:
        """Ask a yes/no question."""
        with _ctrl_d_as_ctrl_c():
            return questionary.confirm(message, default=default, style=STYLE).unsafe_ask()


CANCEL_SETUP = "Cancel setup?"


class SetupCancelled(Exception):
    """The user cancelled the setup: Ctrl+C, then yes (or Ctrl+C again) at "Cancel setup?"."""


def or_back[T](ask: Callable[[], T], back: T) -> T:
    """Ask; on Ctrl+C return ``back``, the answer that goes one level back."""
    try:
        return ask()
    except KeyboardInterrupt:
        return back


def unless_cancelled[T](prompter: Prompter, ask: Callable[[], T]) -> T:
    """Ask; on Ctrl+C ask "Cancel setup?" (default no).

    No asks again; yes or another Ctrl+C raises `SetupCancelled`.
    """
    while True:
        try:
            return ask()
        except KeyboardInterrupt:
            pass  # ask below, once the interrupted question and its input are let go
        if or_back(partial(prompter.confirm, CANCEL_SETUP, default=False), True):
            raise SetupCancelled


class Cancellable(Prompter):
    """A `Prompter` for the linear part of the setup: each question goes through
    `unless_cancelled`, so Ctrl+C asks "Cancel setup?" and no asks the same question again."""

    def __init__(self, prompter: Prompter) -> None:
        """``prompter`` asks the questions, "Cancel setup?" included."""
        self.inner = prompter

    def select(
        self, message: str, choices: list[tuple[str, str]], default: str | None = None
    ) -> str:
        """Pick one of ``choices``."""
        return unless_cancelled(self.inner, partial(self.inner.select, message, choices, default))

    def text(self, message: str, default: str = "", validate: Validator | None = None) -> str:
        """Ask for a line of text."""
        return unless_cancelled(self.inner, partial(self.inner.text, message, default, validate))

    def password(self, message: str) -> Secret:
        """Ask for a secret; see `as_one_question` for a pair that belongs together."""
        return unless_cancelled(self.inner, partial(self.inner.password, message))

    def confirm(self, message: str, default: bool = False) -> bool:
        """Ask a yes/no question."""
        return unless_cancelled(self.inner, partial(self.inner.confirm, message, default))

    def as_one_question[T](self, ask: Callable[[Prompter], T]) -> T:
        """Ask the questions of ``ask`` as one: Ctrl+C in any of them asks "Cancel setup?" once,
        and no starts again from the first, so nothing typed before is kept."""
        return unless_cancelled(self.inner, partial(ask, self.inner))
