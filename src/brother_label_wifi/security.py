"""Wi-Fi security kinds and how each printer generation encodes them.

The printer stores the security kind as two codes: an authentication code and an encryption code.
Which pair means what differs between printer generations, so each generation has a table.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class Security(StrEnum):
    """A Wi-Fi security kind."""

    OPEN = "open"
    WPA_PSK = "wpa-psk"
    WPA2_PSK = "wpa2-psk"
    WPA_WPA2_PSK = "wpa-wpa2-psk"
    WPA3_SAE = "wpa3-sae"
    WPA2_WPA3 = "wpa2-wpa3"

    @property
    def label(self) -> str:
        """English display name."""
        return _LABELS[self]

    @property
    def needs_password(self) -> bool:
        """Whether a password is required (everything except an open network)."""
        return self is not Security.OPEN


_LABELS = {
    Security.OPEN: "Open (no password)",
    Security.WPA_PSK: "WPA-Personal (WPA-PSK)",
    Security.WPA2_PSK: "WPA2-Personal (WPA2-PSK)",
    Security.WPA_WPA2_PSK: "WPA/WPA2-Personal",
    Security.WPA3_SAE: "WPA3-Personal (SAE)",
    Security.WPA2_WPA3: "WPA2/WPA3-Personal",
}


@dataclass(frozen=True)
class SecurityTable:
    """Mapping between security kinds and the printer's codes for one printer generation."""

    name: str
    encode: Mapping[Security, tuple[int, int]]  # kind -> (authentication code, encryption code)
    decode: Mapping[int, Security]  # authentication code -> kind

    def __hash__(self) -> int:
        """Hash by name; tables are module constants."""
        return hash(self.name)


def _table(
    name: str,
    encode: dict[Security, tuple[int, int]],
    extra_decode: dict[int, Security] | None = None,
) -> SecurityTable:
    """Build a table whose decoding is the reverse of ``encode`` plus extra authentication codes."""
    decode = {auth: kind for kind, (auth, _) in encode.items()}
    return SecurityTable(
        name,
        MappingProxyType(dict(encode)),
        MappingProxyType(decode | (extra_decode or {})),
    )


# Older generation: 18 means WPA, 19 means WPA2.
LEGACY = _table(
    "legacy",
    {
        Security.OPEN: (1, 1),
        Security.WPA_PSK: (18, 3),
        Security.WPA2_PSK: (19, 4),
        Security.WPA_WPA2_PSK: (3, 4),
    },
    {12: Security.WPA_WPA2_PSK},  # alternative code the printer reports for mixed WPA/WPA2
)

# Newer generation: 18 means WPA3, 19 means WPA2/WPA3 mixed.
WPA3 = _table(
    "wpa3",
    {
        Security.OPEN: (1, 1),
        Security.WPA_WPA2_PSK: (3, 4),
        Security.WPA3_SAE: (18, 4),
        Security.WPA2_WPA3: (19, 4),
    },
)

# Only the codes that mean the same in every generation; used for unknown models.
COMMON = _table("common", {Security.OPEN: (1, 1), Security.WPA_WPA2_PSK: (3, 4)})


def decode_security(table: SecurityTable, auth: str | None) -> str:
    """Return the kind for an auth code; `unknown` if none, `unknown:<code>` if unlisted."""
    if auth is None:
        return "unknown"
    try:
        kind = table.decode.get(int(auth))
    except ValueError:
        kind = None
    return kind.value if kind is not None else f"unknown:{auth}"


def offered(
    table: SecurityTable, supported: Callable[[int], bool | None], current: str | None
) -> list[Security]:
    """Security kinds to offer, in table order.

    Open is always offered; any other kind only if the printer reports its authentication code
    as supported. The kind currently set stays in the list if the table knows it.
    """
    return [
        kind
        for kind, (auth, _) in table.encode.items()
        if kind is Security.OPEN or kind == current or supported(auth) is True
    ]
