"""Convert setting values to and from the printer's text format.

Every codec turns a value into a list of text parts (one per line sent to the printer) and back.
Long values are split over several parts: the first ends with ``=``, every following one starts
with ``=-``, and every part except the last ends with ``=``.
"""

import ipaddress
import re
from dataclasses import dataclass
from typing import Protocol

from brother_label_wifi.secret import Secret

type Value = str | bool | None


class CodecError(ValueError):
    """A value cannot be converted. The message never contains the value itself."""


class Codec(Protocol):
    """Two-way conversion between a setting value and the printer's text format."""

    def encode(self, value: Value | Secret) -> list[str]:
        """Return the text parts (one per line) for ``value``; raise CodecError if invalid."""
        ...

    def decode(self, raw: str) -> Value:
        """Convert the joined text read from the printer to a value."""
        ...

    def validate(self, value: Value | Secret) -> str | None:
        """Return an error message, or None if ``value`` is acceptable."""
        ...


def join_parts(parts: list[str]) -> str:
    """Join the lines of a multi-line value read from the printer into one text."""
    if len(parts) == 1:
        return parts[0]
    return "".join(part.removesuffix("=").removeprefix("=") for part in parts)


def _check(codec: Codec, value: Value | Secret) -> None:
    """Raise CodecError with the codec's message if ``value`` is not valid."""
    if (message := codec.validate(value)) is not None:
        raise CodecError(message)


_HEX_PAIR = re.compile(r"[0-9A-Fa-f]{2}")


def _utf8(value: Value | Secret) -> bytes | None:
    """Return the UTF-8 bytes of a string or Secret, or None if it is not encodable text."""
    text = value.reveal() if isinstance(value, Secret) else value
    if not isinstance(text, str):
        return None
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return None


def _require_str(value: Value | Secret) -> str:
    """Return ``value`` if it is a string; raise ValueError otherwise."""
    if not isinstance(value, str):
        raise ValueError("value must be text")
    return value


def _ip_error(value: Value | Secret, family: str) -> str:
    """Error message for an invalid IP address value."""
    return f"not a valid {family} address" if isinstance(value, str) else "value must be text"


def _hex_bytes(data: bytes) -> str:
    """Format bytes as upper-case hex pairs separated by ``-``."""
    return "-".join(f"{b:02X}" for b in data)


def _parse_hex(raw: str) -> bytes:
    """Parse ``-``-separated hex pairs; raise CodecError on malformed text."""
    if not raw:
        return b""
    pairs = raw.split("-")
    if not all(_HEX_PAIR.fullmatch(pair) for pair in pairs):
        raise CodecError("malformed hex text")
    return bytes(int(pair, 16) for pair in pairs)


def split_parts(text: str, chunk_bytes: int) -> list[str]:
    """Split joined hex text into parts of at most ``chunk_bytes`` bytes.

    The inverse of `join_parts`: every part except the last ends with ``=``, every part except
    the first starts with ``=-``. Empty text gives one empty part.
    """
    pairs = text.split("-") if text else []
    chunks = [pairs[i : i + chunk_bytes] for i in range(0, len(pairs), chunk_bytes)] or [[]]
    last = len(chunks) - 1
    return [
        ("=-" if i else "") + "-".join(chunk) + ("=" if i < last else "")
        for i, chunk in enumerate(chunks)
    ]


def _split_hex(data: bytes, chunk_bytes: int) -> list[str]:
    """Encode bytes as hex, split over parts of at most ``chunk_bytes`` bytes."""
    return split_parts(_hex_bytes(data), chunk_bytes)


@dataclass(frozen=True)
class HexText:
    """UTF-8 text sent as hex bytes, split over lines of ``chunk_bytes`` bytes."""

    max_bytes: int
    chunk_bytes: int = 32
    min_bytes: int = 1

    def __post_init__(self) -> None:
        """Reject size settings that cannot work."""
        if self.chunk_bytes < 1 or self.min_bytes < 0 or self.max_bytes < self.min_bytes:
            raise ValueError("inconsistent HexText size settings")

    def validate(self, value: Value | Secret) -> str | None:
        """Check type and UTF-8 length; the message never contains the value."""
        data = _utf8(value)
        if data is None:
            plain = value.reveal() if isinstance(value, Secret) else value
            return "value must be text" if not isinstance(plain, str) else "value is not valid text"
        size = len(data)
        if size < self.min_bytes:
            return f"value is too short (at least {self.min_bytes} bytes in UTF-8)"
        if size > self.max_bytes:
            return f"value is too long (at most {self.max_bytes} bytes in UTF-8)"
        return None

    def encode(self, value: Value | Secret) -> list[str]:
        """Return the hex text parts for a string or Secret."""
        _check(self, value)
        return _split_hex(_utf8(value) or b"", self.chunk_bytes)

    def decode(self, raw: str) -> str:
        """Decode hex text; invalid UTF-8 bytes are replaced."""
        return _parse_hex(raw).decode("utf-8", errors="replace")


@dataclass(frozen=True)
class PlainText:
    """Text sent as is; it must match ``pattern`` completely and not exceed ``max_len``."""

    pattern: str
    max_len: int

    def validate(self, value: Value | Secret) -> str | None:
        """Check type, length and pattern."""
        if not isinstance(value, str):
            return "value must be text"
        if len(value) > self.max_len:
            return f"value is too long (at most {self.max_len} characters)"
        if not re.fullmatch(self.pattern, value):
            return "value contains characters that are not allowed"
        return None

    def encode(self, value: Value | Secret) -> list[str]:
        """Return the value as a single part."""
        _check(self, value)
        return [str(value)]

    def decode(self, raw: str) -> str:
        """Return the text unchanged."""
        return raw


@dataclass(frozen=True)
class IPv4:
    """IPv4 address as a string, sent as four hex bytes."""

    def validate(self, value: Value | Secret) -> str | None:
        """Check for a dotted-quad IPv4 address."""
        try:
            ipaddress.IPv4Address(_require_str(value))
        except ValueError:
            return _ip_error(value, "IPv4")
        return None

    def encode(self, value: Value | Secret) -> list[str]:
        """Return the address as hex bytes."""
        _check(self, value)
        return [_hex_bytes(ipaddress.IPv4Address(str(value)).packed)]

    def decode(self, raw: str) -> str:
        """Return the dotted-quad form of four hex bytes."""
        try:
            return str(ipaddress.IPv4Address(_parse_hex(raw)))
        except ValueError:
            raise CodecError("malformed IPv4 address") from None


@dataclass(frozen=True)
class IPv6:
    """IPv6 address as a string, sent as 16 hex bytes split into ``chunk_bytes`` parts."""

    chunk_bytes: int = 8

    def __post_init__(self) -> None:
        """Reject a part size that cannot work."""
        if self.chunk_bytes < 1:
            raise ValueError("chunk_bytes must be at least 1")

    def validate(self, value: Value | Secret) -> str | None:
        """Check for an IPv6 address."""
        try:
            ipaddress.IPv6Address(_require_str(value))
        except ValueError:
            return _ip_error(value, "IPv6")
        return None

    def encode(self, value: Value | Secret) -> list[str]:
        """Return the address as hex text parts."""
        _check(self, value)
        return _split_hex(ipaddress.IPv6Address(str(value)).packed, self.chunk_bytes)

    def decode(self, raw: str) -> str:
        """Return the compressed text form of 16 hex bytes."""
        try:
            return str(ipaddress.IPv6Address(_parse_hex(raw)))
        except ValueError:
            raise CodecError("malformed IPv6 address") from None


@dataclass(frozen=True)
class Choice:
    """One of several named options; ``codes`` maps the printer's code to the name."""

    codes: dict[str, str]

    def __hash__(self) -> int:
        """Hash independent of insertion order, consistent with dict equality."""
        return hash(frozenset(self.codes.items()))

    def validate(self, value: Value | Secret) -> str | None:
        """Check that ``value`` is one of the known names."""
        if value not in self.codes.values():
            return f"must be one of: {', '.join(self.codes.values())}"
        return None

    def encode(self, value: Value | Secret) -> list[str]:
        """Return the code for the option name."""
        _check(self, value)
        return [next(code for code, name in self.codes.items() if name == value)]

    def decode(self, raw: str) -> str:
        """Return the option name, or ``unknown:<code>`` for an unlisted code."""
        return self.codes.get(raw, f"unknown:{raw}")


@dataclass(frozen=True)
class Flag:
    """On/off switch sent as ``1`` or ``0``."""

    def validate(self, value: Value | Secret) -> str | None:
        """Check for a boolean."""
        return None if isinstance(value, bool) else "must be on or off"

    def encode(self, value: Value | Secret) -> list[str]:
        """Return ``1`` or ``0``."""
        _check(self, value)
        return ["1" if value else "0"]

    def decode(self, raw: str) -> bool:
        """Return True for ``1`` and False for ``0``."""
        if raw not in ("0", "1"):
            raise CodecError("malformed switch value")
        return raw == "1"
