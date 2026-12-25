"""The guided setup: ask for the wanted network settings and let the user confirm them.

The wizard is plain logic against a `Prompter`; it never touches the printer. Every input is
checked with the codec of its setting, so the rules exist only once.

Ctrl+C in the linear part (network, security, password, IPv4, "What next?") asks "Cancel setup?";
yes raises `SetupCancelled` for the setup flow to report. The extended settings go back one level,
and at "Write to printer?" Ctrl+C means no.
"""

from dataclasses import dataclass, field
from functools import partial

from rich.console import Console
from rich.text import Text

from brother_label_wifi.codecs import Value
from brother_label_wifi.fields import field as setting
from brother_label_wifi.secret import Secret
from brother_label_wifi.security import Security
from brother_label_wifi.snapshot import Change
from brother_label_wifi.ui.extended import EXTENDED, ask_extended, ask_next
from brother_label_wifi.ui.inputs import shown, validator
from brother_label_wifi.ui.ipv4 import ask_ipv4
from brother_label_wifi.ui.prompter import Cancellable, Prompter, or_back
from brother_label_wifi.ui.render import changes_panel, say, section
from brother_label_wifi.writeplan import NODE_NAME_KEY, planned_changes

PASSWORD_ATTEMPTS = 3
_GIVE_UP = f"Giving up after {PASSWORD_ATTEMPTS} attempts."


@dataclass
class WizardOptions:
    """What the printer offers: the security kinds that may be chosen and extended settings."""

    securities: list[Security] = field(default_factory=list)
    extended: bool = False  # offer the extended settings (only for tested models)


@dataclass
class WizardResult:
    """The wanted state: a full target (current values plus changes), a password if set."""

    target: dict[str, Value]
    password: Secret | None
    changes: list[Change]

    @property
    def nothing_to_write(self) -> bool:
        """Whether the wizard found no change and no new password."""
        return not self.changes and self.password is None


def run_wizard(
    current: dict[str, Value], options: WizardOptions, prompter: Prompter, console: Console
) -> WizardResult | None:
    """Ask for the wanted settings; None if the user declines or gives up on the password.

    If nothing changes, the result has no changes and no password. A setup cancelled with Ctrl+C
    raises `SetupCancelled`.
    """
    if not options.securities:
        raise ValueError("No security kinds are offered for this printer")
    linear = Cancellable(prompter)
    target = dict(current)
    section(console, "Wi-Fi")
    target["wifi.ssid"] = ask_ssid(linear, current)
    target["wifi.security"] = ask_security(linear, current, options)
    wifi_changed = any(target[k] != current.get(k) for k in ("wifi.ssid", "wifi.security"))
    password = None
    if Security(target["wifi.security"]).needs_password:
        password = ask_password(linear, console, required=wifi_changed)
        if wifi_changed and password is None:
            return None
    section(console, "IPv4")
    target |= ask_ipv4(linear, current)
    if options.extended and ask_next(linear) == EXTENDED:
        section(console, "Extended")
        target = ask_extended(prompter, target)
    return confirm_changes(prompter, console, current, target, password)


def ask_ssid(prompter: Prompter, current: dict[str, Value]) -> str:
    """Ask for the network name; Enter keeps the current one."""
    key = "wifi.ssid"
    return prompter.text(
        setting(key).label, default=shown(current.get(key)), validate=validator(key, trim=False)
    )


def ask_security(prompter: Prompter, current: dict[str, Value], options: WizardOptions) -> str:
    """Ask for the security kind among the offered ones; the current kind is preselected."""
    choices = [(kind.value, kind.label) for kind in options.securities]
    offered = [value for value, _ in choices]
    now = current.get("wifi.security")
    return prompter.select("Security", choices, default=now if now in offered else None)


def _password_error(password: Secret) -> str | None:
    """Why ``password`` is not acceptable, or None. The message never contains it."""
    printable = all(" " <= ch <= "~" for ch in password.reveal())
    if printable and setting("wifi.password").codec.validate(password) is None:
        return None
    return "Use 8 to 63 printable ASCII characters."


def ask_password(prompter: Prompter, console: Console, required: bool) -> Secret | None:
    """Ask for the Wi-Fi password twice; None if not wanted or all attempts failed.

    If ``required`` is false the user is first asked whether to change it at all. Both entries
    are one question (see `Prompter.as_one_question`): an interrupted pair is asked again from
    the first.
    """
    if not required and not prompter.confirm("Change Wi-Fi password?", default=False):
        return None
    for _ in range(PASSWORD_ATTEMPTS):
        password = prompter.as_one_question(partial(_password_pair, console=console))
        if password is not None:
            return password
    console.print(Text(_GIVE_UP, style="red"))
    return None


def _password_pair(prompter: Prompter, console: Console) -> Secret | None:
    """One attempt: the password and its repetition; None (with the reason said) if unusable."""
    first = prompter.password("Wi-Fi password")
    if (message := _password_error(first)) is not None:
        console.print(Text(f"Password: {message}", style="red"))
        return None
    if first != prompter.password("Repeat password"):
        console.print(Text("The passwords do not match", style="red"))
        return None
    return first


def confirm_changes(
    prompter: Prompter,
    console: Console,
    current: dict[str, Value],
    target: dict[str, Value],
    password: Secret | None,
) -> WizardResult | None:
    """Show what will be written and ask for the go; None if the user declines.

    If nothing changes, say so and return a result without changes and without password.
    """
    section(console, "Review")
    changes = planned_changes(current, target, password is not None)
    if not changes and password is None:
        console.print("No changes.")
        return WizardResult(target, None, [])
    console.print(changes_panel(changes, password_set=password is not None))
    if any(change.key == NODE_NAME_KEY for change in changes):
        say(console, "The printer restarts to save the new node name.")
    # Ctrl+C means no.
    if not or_back(partial(prompter.confirm, "Write to printer?", default=False), False):
        return None
    return WizardResult(target, password, changes)
