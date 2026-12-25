"""Tests for the rich renderings (tables and panels)."""

import re
from pathlib import Path

import pytest
from rich.console import Console

from brother_label_wifi.codecs import Value
from brother_label_wifi.snapshot import Change
from brother_label_wifi.status import PrinterStatus
from brother_label_wifi.ui.render import (
    changes_panel,
    format_value,
    home_relative,
    section,
    settings_table,
    status_panel,
)

SETTINGS = {
    "wifi.ssid": "MyWifi",
    "wifi.security": "wpa2-psk",
    "wifi.encryption": "aes",
    "ipv4.address": "192.168.1.5",
    "ipv6.enabled": False,
    "ipv6.preferred": True,
    "ipv4.dns2": None,
    "node_name": "BRW1",
}
INFO = {"info.mac": "00-80-AA-BB-CC-DD"}


def show(renderable: object) -> str:
    """Render without color on a wide terminal."""
    console = Console(width=100, color_system=None, force_terminal=False, record=True)
    console.print(renderable)
    return console.export_text()


def test_settings_table_sections_in_order() -> None:
    text = show(settings_table(SETTINGS, INFO))
    positions = [text.index(s) for s in ("Wi-Fi", "IPv4", "Extended", "Device")]
    assert positions == sorted(positions)
    assert text.index("MyWifi") < text.index("192.168.1.5") < text.index("BRW1")


def test_settings_table_formats_values() -> None:
    text = show(settings_table(SETTINGS, INFO))
    assert "WPA2-Personal (WPA2-PSK)" in text
    assert "AES" in text and "aes" not in text
    assert "–" in text  # None
    assert re.search(r"IPv6\s+│ off", text)
    assert re.search(r"Prefer IPv6\s+│ on", text)


def test_settings_table_keeps_unknown_security_and_never_shows_password() -> None:
    text = show(
        settings_table(SETTINGS | {"wifi.security": "unknown:7", "wifi.password": "S3cr3tPw"}, {})
    )
    assert "unknown:7" in text
    assert "S3cr3tPw" not in text and "Password" not in text


def test_settings_table_does_not_interpret_markup() -> None:
    assert "[red]x[/red]" in show(settings_table({"wifi.ssid": "[red]x[/red]"}, {}))


def test_changes_panel_lines_and_password() -> None:
    changes = [
        Change("wifi.ssid", "Network name (SSID)", "Old", "New"),
        Change("ipv6.enabled", "IPv6", False, True),
        Change("ipv4.dns2", "DNS server 2", None, "192.168.1.53"),
    ]
    text = show(changes_panel(changes, password_set=True))
    assert "Network name (SSID)  Old → New" in text
    assert "IPv6  off → on" in text
    assert "DNS server 2  – → 192.168.1.53" in text
    assert "Password  will be replaced" in text


def test_changes_panel_without_changes() -> None:
    assert "No changes" in show(changes_panel([], password_set=False))


def test_status_panel_ready_and_problems() -> None:
    ok = PrinterStatus(0x30, 0x68, 0, 0, 12, 1)
    assert "Ready" in show(status_panel(ok, "192.168.1.50"))
    bad = PrinterStatus(0x30, 0x68, 0, 0x10, 12, 1)
    text = show(status_panel(bad, "192.168.1.50"))
    assert "Cover open" in text and "Ready" not in text


def test_status_panel_title_names_host_and_media_line() -> None:
    text = show(status_panel(PrinterStatus(0x30, 0x68, 0, 0, 24, 1), "192.168.1.50"))
    assert "Printer status (192.168.1.50)" in text
    assert "Media: 24 mm tape" in text and "Ready" in text


def test_status_panel_without_tape_has_no_media_line() -> None:
    text = show(status_panel(PrinterStatus(0x30, 0x68, 0, 0, 0, 0), "192.168.1.50"))
    assert "No tape cassette" in text
    assert "Media" not in text and "no tape" not in text


def test_unset_addresses_show_as_none() -> None:
    assert format_value("ipv4.dns2", "0.0.0.0") == "none"
    assert format_value("ipv6.dns1", "::") == "none"
    assert format_value("ipv4.dns2", "192.168.1.3") == "192.168.1.3"
    assert format_value("node_name", "0.0.0.0") == "0.0.0.0"
    changes = [Change("ipv4.dns2", "DNS server 2", "192.168.1.3", "0.0.0.0")]
    assert "DNS server 2  192.168.1.3 → none" in show(changes_panel(changes, password_set=False))


def _network(
    method: str | None, dns_method: str | None, dns2: Value = "192.168.1.5"
) -> dict[str, Value]:
    """IPv4 settings with a distinct value per key; a method of None leaves that key out."""
    values: dict[str, Value] = {
        "ipv4.address": "192.168.1.50",
        "ipv4.netmask": "255.255.255.0",
        "ipv4.gateway": "192.168.1.1",
        "ipv4.dns1": "192.168.1.4",
        "ipv4.dns2": dns2,
    }
    if method is not None:
        values["ipv4.method"] = method
    if dns_method is not None:
        values["ipv4.dns_method"] = dns_method
    return values


def _marked(values: dict[str, Value]) -> set[str]:
    """The distinct table values that carry the DHCP marker."""
    text = show(settings_table(values, {}))
    return {v for v in map(str, values.values()) if f"{v} (from DHCP)" in text}


ADDRESS_GROUP = {"192.168.1.50", "255.255.255.0", "192.168.1.1"}
DNS_GROUP = {"192.168.1.4", "192.168.1.5"}


@pytest.mark.parametrize("method", ["auto", "dhcp"])
def test_show_marks_values_from_dhcp(method: str) -> None:
    assert _marked(_network(method, "auto")) == ADDRESS_GROUP | DNS_GROUP


def test_show_static_values_have_no_dhcp_marker() -> None:
    assert _marked(_network("static", "static")) == set()
    assert _marked(_network("bootp", "static")) == set()


def test_show_marks_dns_only_when_address_is_static() -> None:
    assert _marked(_network("static", "auto")) == DNS_GROUP


def test_show_marks_address_only_when_dns_is_static() -> None:
    assert _marked(_network("auto", "static")) == ADDRESS_GROUP


def test_show_without_methods_has_no_dhcp_marker() -> None:
    assert _marked(_network(None, None)) == set()


def test_unset_dns_under_dhcp_is_none_without_marker() -> None:
    text = show(settings_table(_network("auto", "auto", dns2="0.0.0.0"), {}))
    assert "none" in text and "none (from DHCP)" not in text


def test_missing_dns_under_dhcp_has_no_marker() -> None:
    text = show(settings_table(_network("auto", "auto", dns2=None), {}))
    assert "–" in text and "– (from DHCP)" not in text


def test_control_characters_are_replaced_in_every_value() -> None:
    evil = "A\x1b[31mB\x07"
    changes = [Change("wifi.ssid", "Network name (SSID)", evil, "ok")]
    for rendered in (
        settings_table({"wifi.ssid": evil, "node_name": evil}, {"info.mac": evil}),
        changes_panel(changes, password_set=False),
    ):
        text = show(rendered)
        assert "\x1b" not in text and "\x07" not in text
        assert "A\ufffd[31mB\ufffd" in text


def test_settings_table_section_rows_are_bold() -> None:
    console = Console(width=100, force_terminal=True, color_system="standard", record=True)
    console.print(settings_table(SETTINGS, INFO))
    styled = console.export_text(styles=True)
    for title in ("Wi-Fi", "IPv4", "Extended", "Device"):
        assert f"\x1b[1m{title}" in styled


def test_section_prints_blank_line_and_titled_rule() -> None:
    console = Console(width=40, color_system=None, force_terminal=False, record=True)
    section(console, "Wi-Fi")
    lines = console.export_text().split("\n")
    assert lines[0] == "" and lines[1].startswith("Wi-Fi \u2500")


def test_section_title_is_never_markup() -> None:
    console = Console(width=40, color_system=None, force_terminal=False, record=True)
    section(console, "[bold]x[/bold]")
    assert "[bold]x[/bold]" in console.export_text()


def test_home_relative(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert home_relative(tmp_path / ".local/state/x.json") == "~/.local/state/x.json"
    assert home_relative(Path("/tmp/x.json")) == "/tmp/x.json"


def test_home_relative_of_home_itself_and_a_relative_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert home_relative(tmp_path) == "~"
    assert home_relative(Path("rel/x.json")) == "rel/x.json"


def test_home_relative_without_a_known_home(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_home() -> Path:
        raise RuntimeError("no home")

    monkeypatch.setattr(Path, "home", no_home)
    assert home_relative(Path("/tmp/x.json")) == "/tmp/x.json"
