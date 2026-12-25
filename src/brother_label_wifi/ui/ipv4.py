"""The IPv4 questions of the wizard: automatic or static, and the static settings."""

from brother_label_wifi.codecs import Value
from brother_label_wifi.fields import UNSET_IP
from brother_label_wifi.ui.inputs import ask_value
from brother_label_wifi.ui.prompter import Prompter

AUTOMATIC = "auto"
STATIC = "static"
IPV4_METHODS = (
    (AUTOMATIC, "Automatic"),
    ("dhcp", "DHCP"),
    ("bootp", "BOOTP"),
    ("rarp", "RARP"),
    (STATIC, "Static"),
)


def leaving_static(current_method: Value, new_method: str) -> dict[str, Value]:
    """DNS follows the address: leaving "static" for another method sets DNS to automatic."""
    if current_method == STATIC and new_method != STATIC:
        return {"ipv4.dns_method": AUTOMATIC}
    return {}


def ask_ipv4(prompter: Prompter, current: dict[str, Value]) -> dict[str, Value]:
    """Ask for automatic or static IPv4; return the settings that were chosen."""
    is_static = current.get("ipv4.method") == STATIC
    choices = [(AUTOMATIC, "Automatic (DHCP)"), (STATIC, "Static address")]
    method = prompter.select("IPv4 address", choices, default=STATIC if is_static else AUTOMATIC)
    if method == STATIC:
        return {"ipv4.method": STATIC} | ask_static(prompter, current)
    # A method other than "static" (for instance "dhcp") already means automatic: keep it.
    if not is_static and current.get("ipv4.method"):
        return {}
    return {"ipv4.method": AUTOMATIC} | leaving_static(current.get("ipv4.method"), AUTOMATIC)


def ask_dns_servers(prompter: Prompter, current: dict[str, Value]) -> dict[str, Value]:
    """Ask for both DNS servers (each optional, prefilled) and make DNS manual.

    An empty answer is written as "0.0.0.0", the printer's "not set".
    """
    chosen: dict[str, Value] = {"ipv4.dns_method": STATIC}
    for key in ("ipv4.dns1", "ipv4.dns2"):
        chosen[key] = ask_value(prompter, current, key, " (optional)") or UNSET_IP
    return chosen


def ask_static(prompter: Prompter, current: dict[str, Value]) -> dict[str, Value]:
    """Ask for address, mask, gateway and DNS servers of a static setup."""
    chosen: dict[str, Value] = {
        key: ask_value(prompter, current, key)
        for key in ("ipv4.address", "ipv4.netmask", "ipv4.gateway")
    }
    return chosen | ask_dns_servers(prompter, current)
