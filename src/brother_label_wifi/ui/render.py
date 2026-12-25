"""Rich renderings: settings table, change list, printer status and hex dumps.

Values and labels are wrapped in `Text` so that characters such as ``[`` in a network name are
shown as they are and never read as markup.
"""

from collections.abc import Iterator
from pathlib import Path

from rich.console import Console, Group
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from brother_label_wifi.codecs import Value
from brother_label_wifi.fields import UNSET_IP, UNSET_IPV6, field
from brother_label_wifi.sanitize import safe
from brother_label_wifi.security import Security
from brother_label_wifi.snapshot import ORDERED_KEYS, SECURITY_KEY, Change, key_label
from brother_label_wifi.status import PrinterStatus, describe_media, status_messages

_NONE = "–"
DASH = "–"  # separates a statement from what it means
CHECK = "✓"  # marks a step that succeeded
ENCRYPTION_KEY = "wifi.encryption"
_DHCP_ADDRESS_KEYS = frozenset({"ipv4.address", "ipv4.netmask", "ipv4.gateway"})
_DHCP_DNS_KEYS = frozenset({"ipv4.dns1", "ipv4.dns2"})
_IPV6_ADDRESS_KEYS = frozenset({"ipv6.static_address", "ipv6.dns1", "ipv6.dns2"})
_ADDRESS_KEYS = _DHCP_ADDRESS_KEYS | _DHCP_DNS_KEYS | _IPV6_ADDRESS_KEYS
_DHCP_METHODS = ("auto", "dhcp")
_FROM_DHCP = " (from DHCP)"


def found_on_usb(name: str) -> str:
    """The line that says the printer ``name`` was found and opened over USB."""
    return f"{CHECK} {name} found on USB"


def say(console: Console, text: str, style: str | None = None) -> None:
    """Print one line that is never wrapped or read as markup."""
    console.print(Text(text, style=style or ""), soft_wrap=True)


def section(console: Console, title: str) -> None:
    """Start a titled section of the dialog: an empty line, then the title in a dim rule."""
    console.print()
    console.print(Rule(Text(title), align="left", style="dim"))


def home_relative(path: Path) -> str:
    """``path`` as text, with the home folder shortened to ``~``; other paths stay as they are."""
    try:
        relative = path.relative_to(Path.home())
    except (ValueError, RuntimeError):  # outside home, or home cannot be determined
        return str(path)
    return "~" if relative == Path() else f"~/{relative}"


def backed_up(console: Console, path: Path) -> None:
    """Say that the printer's settings were saved to ``path``."""
    say(console, f"{CHECK} Current settings backed up  {home_relative(path)}", "green")


def exported(console: Console, path: Path) -> None:
    """Say that the settings were exported to ``path``."""
    say(console, f"Exported to {home_relative(path)}")


def format_value(key: str, value: Value) -> str:
    """Display text of a value: ``on``/``off`` for switches, ``–`` for none, labels for security.

    An address that is not set (``0.0.0.0`` or ``::``) shows as ``none``.
    """
    if value is None:
        return _NONE
    if key in _ADDRESS_KEYS and value in (UNSET_IP, UNSET_IPV6):
        return "none"
    if isinstance(value, bool):
        return "on" if value else "off"
    if key == ENCRYPTION_KEY:
        return value.upper()
    if key == SECURITY_KEY:
        try:
            return Security(value).label
        except ValueError:
            return value  # a kind this tool does not know is shown as the printer reported it
    return value


def _section(key: str) -> str:
    """Name of the table section a settings key is shown under."""
    prefixes = {"wifi.": "Wi-Fi", "ipv4.": "IPv4", "info.": "Device"}
    return next((name for prefix, name in prefixes.items() if key.startswith(prefix)), "Extended")


def _shown_keys(values: dict[str, Value]) -> Iterator[str]:
    """Keys present in ``values`` in display order; secrets are never shown."""
    for key in ORDERED_KEYS:
        if key in values and (key == SECURITY_KEY or not field(key).secret):
            yield key


def _from_dhcp(key: str, values: dict[str, Value]) -> bool:
    """Whether the printer got this address or DNS value from DHCP, judged by the methods."""
    if values[key] in (None, UNSET_IP, UNSET_IPV6):
        return False  # a value that is not set is not marked
    if key in _DHCP_ADDRESS_KEYS:
        return values.get("ipv4.method") in _DHCP_METHODS
    return key in _DHCP_DNS_KEYS and values.get("ipv4.dns_method") == "auto"


def settings_table(settings: dict[str, Value], info: dict[str, Value]) -> Table:
    """A two-column table of all settings and device information, grouped into sections."""
    table = Table("Setting", "Value", show_header=True)
    values = settings | info
    section = None
    for key in _shown_keys(values):
        if _section(key) != section:
            section = _section(key)
            table.add_section()
            table.add_row(Text(section, style="bold"), "")
        shown = safe(format_value(key, values[key]))
        if _from_dhcp(key, values):
            shown += _FROM_DHCP
        table.add_row(Text(key_label(key)), Text(shown))
    return table


def changes_panel(changes: list[Change], password_set: bool) -> Panel:
    """A panel listing ``label  old → new`` per change, and that the password will be replaced."""
    lines = [
        Text(safe(f"{c.label}  {format_value(c.key, c.old)} → {format_value(c.key, c.new)}"))
        for c in changes
    ]
    if password_set:
        lines.append(Text("Password  will be replaced"))
    if not lines:
        lines.append(Text("No changes"))
    return Panel(Group(*lines), title="Changes", title_align="left")


def status_panel(status: PrinterStatus, host: str) -> Panel:
    """A panel with the media in the printer and its error messages, or "Ready".

    Without media there is no media line; the messages say "No tape cassette".
    """
    media = describe_media(status)
    lines = [Text(f"Media: {media}")] if media is not None else []
    messages = status_messages(status)
    lines += [Text(message, style="red") for message in messages]
    if not messages:
        lines.append(Text("Ready", style="green"))
    return Panel(Group(*lines), title=f"Printer status ({host})", title_align="left")
