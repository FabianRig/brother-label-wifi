"""Description of every network setting of a printer.

Reading, writing, display, backup, diff and the wizard all work from this one description.
"""

from dataclasses import dataclass
from typing import Literal

from brother_label_wifi.codecs import Choice, Codec, Flag, HexText, IPv4, IPv6, PlainText

type Group = Literal["main", "extended", "info", "internal"]


@dataclass(frozen=True)
class Field:
    """One setting: where it lives on the printer and how its value is converted."""

    key: str
    number: str  # setting number on the printer
    codec: Codec
    label: str  # short English label for display
    group: Group
    readable: bool = True  # False if the value must never be read back
    secret: bool = False  # True if the value is a secret


# Setting numbers that are never read: the Wi-Fi password and the hotspot keys.
FORBIDDEN_NUMBERS = frozenset({"458890", "458887.1", "458888.1", "458889.1"})

UNSET_IP = "0.0.0.0"  # what the printer stores for an address that is not set
UNSET_IPV6 = "::"  # what the printer stores for an IPv6 address that is not set

# Settings that frame every write.
RADIO = "458867"  # Wi-Fi radio: set to 0 before the changes are written
APPLY = "458865"  # set to 1 to apply the changes
WIFI_INTERFACE = "459138.2"  # Wi-Fi interface settings group
COMM_MODE = "458878"  # communication mode, always "1" (infrastructure)
INNER_AUTH = "459337"  # inner authentication, always "0"
AUTH = "458881"  # authentication code; combined with the encryption code into the security kind

_IPV4_METHODS = {"0": "auto", "3": "dhcp", "5": "bootp", "6": "rarp", "7": "static"}
_ENCRYPTION = {"1": "none", "2": "wep", "3": "tkip", "4": "aes", "5": "ckip", "8": "tkip-aes"}
_INFO_TEXT = PlainText(r"[ -~]*", 64)  # printable ASCII, shown as is

FIELDS: tuple[Field, ...] = (
    Field("wifi.ssid", "458877", HexText(32), "Network name (SSID)", "main"),
    Field("wifi.encryption", "458880", Choice(_ENCRYPTION), "Encryption", "internal"),
    Field(
        "wifi.password",
        "458890",
        HexText(63, 32, min_bytes=8),
        "Password",
        "main",
        readable=False,
        secret=True,
    ),
    Field("ipv4.method", "458970.2", Choice(_IPV4_METHODS), "IPv4 method", "main"),
    Field("ipv4.address", "458967.2", IPv4(), "IP address", "main"),
    Field("ipv4.netmask", "458968.2", IPv4(), "Subnet mask", "main"),
    Field("ipv4.gateway", "458969.2", IPv4(), "Gateway", "main"),
    Field(
        "ipv4.dns_method",
        "458950.2",
        Choice({"1": "static", "2": "auto"}),
        "DNS method",
        "main",
    ),
    Field("ipv4.dns1", "458951.2", IPv4(), "DNS server 1", "main"),
    Field("ipv4.dns2", "458952.2", IPv4(), "DNS server 2", "main"),
    Field("node_name", "458961.2", PlainText(r"[A-Za-z0-9-]+", 15), "Node name", "extended"),
    Field("ipv6.enabled", "458949", Flag(), "IPv6", "extended"),
    Field("ipv6.preferred", "459010", Flag(), "Prefer IPv6", "extended"),
    Field("ipv6.static_enabled", "458988.2.1", Flag(), "Static IPv6 address enabled", "extended"),
    Field("ipv6.static_address", "458989.2.1", IPv6(), "Static IPv6 address", "extended"),
    Field("ipv6.dns1", "458991.2", IPv6(), "IPv6 DNS server 1", "extended"),
    Field("ipv6.dns2", "458992.2", IPv6(), "IPv6 DNS server 2", "extended"),
    Field("info.mac", "458971.2", _INFO_TEXT, "MAC address", "info"),
    Field("info.channel", "458920", _INFO_TEXT, "Channel", "info"),
    Field("info.signal", "458898", _INFO_TEXT, "Signal", "info"),
)

_BY_KEY = {f.key: f for f in FIELDS}


def field(key: str) -> Field:
    """Return the field with this key; raise KeyError if there is none."""
    return _BY_KEY[key]


def auth_capability(code: int) -> str:
    """Setting number that tells whether authentication code ``code`` is supported."""
    return f"458939.{code}"


def encryption_capability(code: int) -> str:
    """Setting number that tells whether encryption code ``code`` is supported."""
    return f"458934.{code}"


def _readable_numbers() -> frozenset[str]:
    """All setting numbers that may be read from the printer."""
    numbers = {f.number for f in FIELDS if f.readable}
    numbers |= {auth_capability(code) for code in (3, 18, 19)}
    numbers |= {encryption_capability(code) for code in (1, 2, 3, 4, 5, 8)}
    numbers |= {RADIO, WIFI_INTERFACE, AUTH}
    return frozenset(numbers)


READABLE_NUMBERS = _readable_numbers()

if not READABLE_NUMBERS.isdisjoint(FORBIDDEN_NUMBERS):
    raise RuntimeError("a forbidden setting number is in the readable list")
