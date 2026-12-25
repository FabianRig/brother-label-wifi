"""Shared building blocks for asking: validators from the setting codecs, prefill text."""

import ipaddress
from collections.abc import Callable

from brother_label_wifi.codecs import Value
from brother_label_wifi.fields import UNSET_IP, UNSET_IPV6
from brother_label_wifi.fields import field as setting
from brother_label_wifi.ui.prompter import Prompter

_UNSET = (UNSET_IP, UNSET_IPV6)


def contiguous_mask(mask: str) -> bool:
    """Whether ``mask`` is a valid subnet mask (ones followed by zeros)."""
    try:
        ipaddress.IPv4Network(f"0.0.0.0/{mask}")
    except ValueError:
        return False
    return True


def validator(
    key: str, *, blank_ok: bool = False, trim: bool = True
) -> Callable[[str], str | None]:
    """A text validator that applies the codec of setting ``key``.

    The input is trimmed unless ``trim`` is false (names may contain spaces). A message starts
    with the setting's label so that it reads as a sentence.
    """
    label = setting(key).label

    def validate(value: str) -> str | None:
        text = value.strip() if trim else value
        if blank_ok and not text:
            return None
        message = setting(key).codec.validate(text)
        if message is None and key == "ipv4.netmask" and not contiguous_mask(text):
            message = "not a valid subnet mask"
        return None if message is None else f"{label}: {message}"

    return validate


def shown(value: Value) -> str:
    """Prefill text for a current value; nothing for a missing or unknown one."""
    if not isinstance(value, str) or value.startswith("unknown") or value in _UNSET:
        return ""
    return value


def ask_value(prompter: Prompter, current: dict[str, Value], key: str, hint: str = "") -> str:
    """Ask for one value, prefilled with the current one.

    A ``hint`` such as " (optional)" is appended to the question and makes an empty answer valid.
    """
    return prompter.text(
        setting(key).label + hint,
        default=shown(current.get(key)),
        validate=validator(key, blank_ok=bool(hint)),
    ).strip()
