"""Tests for the extended settings of the setup wizard (node name, IPv6, address method)."""

import pytest
from fakes import KEEP, ScriptedPrompter
from rich.console import Console

from brother_label_wifi.codecs import Value
from brother_label_wifi.security import Security
from brother_label_wifi.ui.extended import BACK, DNS, EXTENDED, IPV6, METHOD, NODE_NAME, REVIEW
from brother_label_wifi.ui.wizard import WizardOptions, run_wizard

OPTIONS = WizardOptions(securities=[Security.OPEN, Security.WPA2_PSK], extended=True)
MAIN = [KEEP, KEEP, KEEP, KEEP]  # SSID, security, "Change Wi-Fi password?", IPv4 method

# SSID, security, password question, IPv4 method (static kept), then address, mask, gateway, DNS 1+2
STATIC_MAIN = [KEEP] * 9


def _current() -> dict[str, Value]:
    return {
        "wifi.ssid": "MyWifi",
        "wifi.security": "wpa2-psk",
        "ipv4.method": "auto",
        "ipv4.address": "192.168.1.50",
        "ipv4.netmask": "255.255.255.0",
        "ipv4.gateway": "192.168.1.1",
        "ipv4.dns_method": "auto",
        "ipv4.dns1": "192.168.1.2",
        "ipv4.dns2": "192.168.1.3",
        "node_name": "BRW00005E005301",
        "ipv6.enabled": False,
        "ipv6.preferred": False,
        "ipv6.static_enabled": True,
        "ipv6.static_address": "::",
        "ipv6.dns1": "::",
        "ipv6.dns2": "::",
    }


def _run(answers: list, options: WizardOptions = OPTIONS):
    prompter = ScriptedPrompter(answers)
    console = Console(record=True, width=100)
    result = run_wizard(_current(), options, prompter, console)
    return result, prompter, console


def _keys(result) -> list[str]:
    return [change.key for change in result.changes]


def test_what_next_offers_review_first_and_extended() -> None:
    _, prompter, _ = _run([*MAIN, REVIEW, False])
    call = next(c for c in prompter.calls if c.message == "What next?")
    assert [value for value, _ in call.choices] == [REVIEW, EXTENDED]
    assert call.default == REVIEW


def test_untested_model_never_sees_what_next() -> None:
    plain = WizardOptions(securities=OPTIONS.securities)
    _, prompter, _ = _run([*MAIN, False], plain)
    assert all(c.message != "What next?" for c in prompter.calls)


def test_menu_labels_show_current_values_and_back_returns_to_review() -> None:
    _, prompter, _ = _run([*MAIN, EXTENDED, NODE_NAME, "NEW", BACK, False])
    menu = next(c for c in prompter.calls if c.message == "Extended settings")
    labels = [label for _, label in menu.choices]
    assert "Node name (BRW00005E005301) \u2013 changing it restarts the printer" in labels
    assert any(label.startswith("IPv6") for label in labels)
    assert [value for value, _ in menu.choices][-1] == BACK
    assert prompter.calls[-1].message == "Write to printer?"


RESTART_NOTE = "The printer restarts to save the new node name."


def test_review_says_that_a_new_node_name_restarts_the_printer() -> None:
    _, _, console = _run([*MAIN, EXTENDED, NODE_NAME, "NEWNAME", BACK, False])
    output = console.export_text()
    assert RESTART_NOTE in output and output.index("Changes") < output.index(RESTART_NOTE)


def test_review_without_a_new_node_name_says_nothing_of_a_restart() -> None:
    _, _, console = _run([*MAIN, EXTENDED, IPV6, True, False, False, BACK, False])
    assert "Changes" in console.export_text() and RESTART_NOTE not in console.export_text()


def test_no_hotspot_item_in_extended_menu() -> None:
    _, prompter, _ = _run([*MAIN, EXTENDED, BACK, False])
    menu = next(c for c in prompter.calls if c.message == "Extended settings")
    text = " ".join(label.lower() for _, label in menu.choices)
    assert "hotspot" not in text and "wireless direct" not in text


def test_node_name_change() -> None:
    result, prompter, _ = _run([*MAIN, EXTENDED, NODE_NAME, "LABELS-1", BACK, True])
    assert result is not None
    assert result.target["node_name"] == "LABELS-1"
    assert _keys(result) == ["node_name"]
    ask = next(c for c in prompter.calls if c.message == "Node name")
    assert ask.default == "BRW00005E005301"
    assert ask.validate is not None and ask.validate("bad name!") is not None


def test_node_name_kept_means_no_change() -> None:
    result, _, _ = _run([*MAIN, EXTENDED, NODE_NAME, KEEP, BACK])
    assert result is not None and result.changes == []


def test_ipv6_static_address_parts() -> None:
    answers = [*MAIN, EXTENDED, IPV6, True, True, True, "fd00::5", "fd00::1", "", BACK, True]
    result, prompter, _ = _run(answers)
    assert result is not None
    assert result.target["ipv6.enabled"] is True
    assert result.target["ipv6.preferred"] is True
    assert result.target["ipv6.static_address"] == "fd00::5"
    assert result.target["ipv6.dns1"] == "fd00::1"
    assert result.target["ipv6.dns2"] == "::"
    assert set(_keys(result)) == {
        "ipv6.enabled",
        "ipv6.preferred",
        "ipv6.static_address",
        "ipv6.dns1",
    }
    address = next(c for c in prompter.calls if c.message.startswith("Static IPv6 address"))
    assert address.default == "" and address.validate("not-an-address") is not None


def test_ipv6_off_leaves_other_values_unchanged() -> None:
    current = _current() | {"ipv6.enabled": True, "ipv6.preferred": True}
    prompter = ScriptedPrompter([*MAIN, EXTENDED, IPV6, False, BACK, True])
    result = run_wizard(current, OPTIONS, prompter, Console(record=True, width=100))
    assert result is not None
    assert result.target["ipv6.preferred"] is True
    assert _keys(result) == ["ipv6.enabled"]


def test_ipv6_without_static_address_asks_no_address() -> None:
    result, prompter, _ = _run([*MAIN, EXTENDED, IPV6, True, False, False, BACK, True])
    assert result is not None
    assert result.target["ipv6.static_enabled"] is False
    assert all(not c.message.startswith("Static IPv6") for c in prompter.calls)


def test_address_method_bootp() -> None:
    result, _, _ = _run([*MAIN, EXTENDED, METHOD, "bootp", BACK, True])
    assert result is not None
    assert result.target["ipv4.method"] == "bootp"
    assert _keys(result) == ["ipv4.method"]


def test_address_method_offers_all_methods() -> None:
    _, prompter, _ = _run([*MAIN, EXTENDED, METHOD, KEEP, BACK, False])
    ask = next(c for c in prompter.calls if c.message == "Address method")
    assert [value for value, _ in ask.choices] == ["auto", "dhcp", "bootp", "rarp", "static"]
    assert ask.default == "auto"


def test_address_method_static_reuses_the_static_questions() -> None:
    answers = [*MAIN, EXTENDED, METHOD, "static", "192.168.1.77", KEEP, KEEP, "", "", BACK, True]
    result, _, _ = _run(answers)
    assert result is not None
    assert result.target["ipv4.method"] == "static"
    assert result.target["ipv4.address"] == "192.168.1.77"
    assert result.target["ipv4.dns_method"] == "static"
    assert "ipv4.method" in _keys(result) and "ipv4.address" in _keys(result)


def test_several_items_in_one_visit() -> None:
    answers = [*MAIN, EXTENDED, NODE_NAME, "AAA", METHOD, "dhcp", BACK, True]
    result, _, _ = _run(answers)
    assert result is not None
    assert set(_keys(result)) == {"node_name", "ipv4.method"}


def test_blank_node_name_is_rejected() -> None:
    _, prompter, _ = _run([*MAIN, EXTENDED, NODE_NAME, KEEP, BACK, False])
    ask = next(c for c in prompter.calls if c.message == "Node name")
    assert ask.validate is not None and ask.validate("") is not None


def test_unspecified_static_ipv6_address_is_accepted_by_the_codec() -> None:
    answers = [*MAIN, EXTENDED, IPV6, True, False, True, "::", "", "", BACK, True]
    result, prompter, _ = _run(answers)
    assert result is not None and result.target["ipv6.static_address"] == "::"
    ask = next(c for c in prompter.calls if c.message.startswith("Static IPv6 address"))
    assert ask.validate is not None and ask.validate("::") is None


def test_ipv6_label_says_unknown_when_not_read() -> None:
    current = _current() | {"ipv6.enabled": None}
    prompter = ScriptedPrompter([*MAIN, EXTENDED, BACK])
    run_wizard(current, OPTIONS, prompter, Console(record=True, width=100))
    menu = next(c for c in prompter.calls if c.message == "Extended settings")
    assert "IPv6 (unknown)" in [label for _, label in menu.choices]


def test_extended_dns_item_automatic_and_manual() -> None:
    result, prompter, _ = _run([*MAIN, EXTENDED, DNS, "static", "192.168.1.9", "", BACK, True])
    assert result is not None
    menu = next(c for c in prompter.calls if c.message == "Extended settings")
    assert [value for value, _ in menu.choices] == [NODE_NAME, IPV6, METHOD, DNS, BACK]
    assert "DNS servers (automatic)" in [label for _, label in menu.choices]
    ask = next(c for c in prompter.calls if c.message == "DNS servers")
    assert ask.choices == (("auto", "Automatic"), ("static", "Manual"))
    assert ask.default == "auto"
    assert result.target["ipv4.dns_method"] == "static"
    assert result.target["ipv4.dns1"] == "192.168.1.9"
    assert result.target["ipv4.dns2"] == "0.0.0.0"
    again, _, _ = _run([*MAIN, EXTENDED, DNS, "auto", BACK, True])
    assert again is not None and again.target["ipv4.dns_method"] == "auto"


def test_extended_dns_item_under_static_asks_servers_only() -> None:
    current = _current() | {"ipv4.method": "static"}
    answers = [*STATIC_MAIN, EXTENDED, DNS, "192.168.1.8", "192.168.1.9", BACK, True]
    prompter = ScriptedPrompter(answers)
    result = run_wizard(current, OPTIONS, prompter, Console(record=True, width=100))
    assert result is not None
    assert result.target["ipv4.dns_method"] == "static"
    assert result.target["ipv4.dns1"] == "192.168.1.8"
    assert result.target["ipv4.dns2"] == "192.168.1.9"
    assert all(c.message != "DNS servers" for c in prompter.calls)
    menu = next(c for c in prompter.calls if c.message == "Extended settings")
    assert "DNS servers (manual)" in [label for _, label in menu.choices]
    after_menu = prompter.calls[prompter.calls.index(menu) + 1 :]
    assert [c.message for c in after_menu if c.message.startswith("DNS server")] == [
        "DNS server 1 (optional)",
        "DNS server 2 (optional)",
    ]


def test_extended_method_leaving_static_sets_dns_automatic() -> None:
    current = _current() | {"ipv4.method": "static", "ipv4.dns_method": "static"}
    prompter = ScriptedPrompter([*STATIC_MAIN, EXTENDED, METHOD, "dhcp", BACK, True])
    result = run_wizard(current, OPTIONS, prompter, Console(record=True, width=100))
    assert result is not None
    assert result.target["ipv4.method"] == "dhcp"
    assert result.target["ipv4.dns_method"] == "auto"


def _never_asked_to_cancel(prompter: ScriptedPrompter) -> bool:
    return all(call.message != "Cancel setup?" for call in prompter.calls)


def test_ctrl_c_in_extended_menu_acts_as_back() -> None:
    result, prompter, _ = _run([*MAIN, EXTENDED, NODE_NAME, "LABELS-1", KeyboardInterrupt(), True])
    assert result is not None and prompter.exhausted and _never_asked_to_cancel(prompter)
    assert _keys(result) == ["node_name"]  # what was changed before stays
    assert prompter.calls[-1].message == "Write to printer?"


@pytest.mark.parametrize(
    "item",
    [
        [NODE_NAME, KeyboardInterrupt()],
        [IPV6, KeyboardInterrupt()],
        [IPV6, True, True, True, "fd00::5", KeyboardInterrupt()],
        [METHOD, KeyboardInterrupt()],
        [METHOD, "static", "192.168.1.77", KeyboardInterrupt()],
        [DNS, KeyboardInterrupt()],
        [DNS, "static", "192.168.1.9", KeyboardInterrupt()],
    ],
    ids=[
        "node name",
        "ipv6 switch",
        "ipv6 dns",
        "method",
        "static fields",
        "dns choice",
        "dns servers",
    ],
)
def test_ctrl_c_in_extended_input_returns_to_extended_menu_unchanged(item: list) -> None:
    answers = [*MAIN, EXTENDED, NODE_NAME, "LABELS-1", *item, BACK, True]
    result, prompter, _ = _run(answers)
    assert result is not None and prompter.exhausted and _never_asked_to_cancel(prompter)
    assert _keys(result) == ["node_name"]  # the interrupted item is unchanged
    menus = [call for call in prompter.calls if call.message == "Extended settings"]
    assert len(menus) == 3 and prompter.calls[-2] is menus[-1]
