"""The extended settings of the wizard: node name, IPv6, the address method and DNS.

Ctrl+C in the menu acts as "Back"; in the questions of an item it goes back to the menu and
leaves that item as it was.
"""

from collections.abc import Callable
from functools import partial

from brother_label_wifi.codecs import Value
from brother_label_wifi.fields import UNSET_IPV6
from brother_label_wifi.ui.inputs import ask_value, shown
from brother_label_wifi.ui.ipv4 import (
    AUTOMATIC,
    IPV4_METHODS,
    STATIC,
    ask_dns_servers,
    ask_static,
    leaving_static,
)
from brother_label_wifi.ui.prompter import Prompter, or_back
from brother_label_wifi.ui.render import DASH
from brother_label_wifi.writeplan import NODE_NAME_KEY

REVIEW = "review"  # "What next?": go straight to the review
EXTENDED = "extended"  # "What next?": open the extended settings
NODE_NAME = "node_name"  # extended menu items
IPV6 = "ipv6"
METHOD = "ipv4_method"
DNS = "dns"
BACK = "back"


def ask_next(prompter: Prompter) -> str:
    """Ask whether to review right away (`REVIEW`) or to open the extended settings first
    (`EXTENDED`)."""
    choices = [(REVIEW, "Review and write"), (EXTENDED, "Extended settings\u2026")]
    return prompter.select("What next?", choices, default=REVIEW)


def _on_off(value: Value) -> str:
    """Display text of a switch value."""
    return (
        {True: "on", False: "off"}.get(value, "unknown") if isinstance(value, bool) else "unknown"
    )


def ask_extended(prompter: Prompter, target: dict[str, Value]) -> dict[str, Value]:
    """Let the user change extended settings until they go back; return the new full target."""
    target = dict(target)
    while True:
        item = or_back(partial(prompter.select, "Extended settings", _items(target), BACK), BACK)
        if item == BACK:
            return target
        # Ctrl+C: this item stays as it was.
        target |= or_back(partial(_ASKS[item], prompter, target), {})


def _items(target: dict[str, Value]) -> list[tuple[str, str]]:
    """The menu items, each labelled with its current value; changing the node name restarts
    the printer, so its item says so."""
    method = dict(IPV4_METHODS).get(str(target.get("ipv4.method")), "unknown")
    dns_static = target.get("ipv4.dns_method") == STATIC
    return [
        (
            NODE_NAME,
            f"Node name ({shown(target.get(NODE_NAME_KEY)) or 'unknown'}) "
            f"{DASH} changing it restarts the printer",
        ),
        (IPV6, f"IPv6 ({_on_off(target.get('ipv6.enabled'))})"),
        (METHOD, f"Address method ({method})"),
        (DNS, f"DNS servers ({'manual' if dns_static else 'automatic'})"),
        (BACK, "Back"),
    ]


def _ask_node_name(prompter: Prompter, target: dict[str, Value]) -> dict[str, Value]:
    """Ask for the node name."""
    return {NODE_NAME_KEY: ask_value(prompter, target, NODE_NAME_KEY)}


def _ask_method(prompter: Prompter, target: dict[str, Value]) -> dict[str, Value]:
    """Ask for any address method; a static one asks for the static settings as well."""
    now = target.get("ipv4.method")
    offered = [value for value, _ in IPV4_METHODS]
    method = prompter.select(
        "Address method", list(IPV4_METHODS), default=now if now in offered else None
    )
    if method == STATIC:
        return {"ipv4.method": STATIC} | ask_static(prompter, target)
    return {"ipv4.method": method} | leaving_static(now, method)


def _ask_dns(prompter: Prompter, target: dict[str, Value]) -> dict[str, Value]:
    """Ask for automatic or manual DNS; under a static address only the servers are asked."""
    if target.get("ipv4.method") == STATIC:
        return ask_dns_servers(prompter, target)
    choices = [(AUTOMATIC, "Automatic"), (STATIC, "Manual")]
    now = STATIC if target.get("ipv4.dns_method") == STATIC else AUTOMATIC
    if prompter.select("DNS servers", choices, default=now) == STATIC:
        return ask_dns_servers(prompter, target)
    return {"ipv4.dns_method": AUTOMATIC}


def _ask_ipv6(prompter: Prompter, target: dict[str, Value]) -> dict[str, Value]:
    """Ask for the IPv6 switches and, for a static address, the address and DNS servers.

    Switching IPv6 off leaves the other IPv6 values as they are.
    """
    enabled = prompter.confirm("Enable IPv6?", default=target.get("ipv6.enabled") is True)
    chosen: dict[str, Value] = {"ipv6.enabled": enabled}
    if not enabled:
        return chosen
    chosen["ipv6.preferred"] = prompter.confirm(
        "Prefer IPv6?", default=target.get("ipv6.preferred") is True
    )
    static = prompter.confirm(
        "Use a static IPv6 address?", default=target.get("ipv6.static_enabled") is True
    )
    chosen["ipv6.static_enabled"] = static
    if static:
        chosen["ipv6.static_address"] = ask_value(prompter, target, "ipv6.static_address")
        for key in ("ipv6.dns1", "ipv6.dns2"):
            chosen[key] = ask_value(prompter, target, key, " (empty = none)") or UNSET_IPV6
    return chosen


type _Ask = Callable[[Prompter, dict[str, Value]], dict[str, Value]]

# What each menu item asks; it returns the settings that were chosen.
_ASKS: dict[str, _Ask] = {
    NODE_NAME: _ask_node_name,
    IPV6: _ask_ipv6,
    METHOD: _ask_method,
    DNS: _ask_dns,
}
