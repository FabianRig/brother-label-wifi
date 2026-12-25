"""Parsing of the 32-byte printer status frame and its human-readable messages."""

from dataclasses import dataclass

FRAME_LENGTH = 32
_FRAME_PREFIX = b"\x80\x20\x42"  # fixed start of every valid status frame

_TAPE_TYPES = frozenset({0x01, 0x03})  # media type codes: laminated and non-laminated tape
_TUBE_TYPES = frozenset({0x11, 0x17})  # media type codes: heat-shrink tube

# Error bits per byte, listed in bit order.
_ERROR1_MESSAGES = (
    (0x01, "No tape cassette"),
    (0x02, "Tape end"),
    (0x04, "Cutter jam"),
    (0x08, "Battery weak"),
)
_ERROR2_MESSAGES = (
    (0x01, "Wrong or unknown cassette"),
    (0x04, "Communication error"),
    (0x08, "Buffer full"),
    (0x10, "Cover open"),
    (0x20, "Overheated"),
    (0x80, "System error"),
)


@dataclass(frozen=True)
class PrinterStatus:
    """The fields of a status frame that identify the printer and its state."""

    series: int  # printer series code (byte 3)
    model: int  # model code within the series (byte 4)
    error1: int  # first error bit field (byte 8)
    error2: int  # second error bit field (byte 9)
    media_width_mm: int  # tape width in millimetres, 0 without tape (byte 10)
    media_type: int  # tape type code (byte 11)


def parse_status(frame: bytes) -> PrinterStatus | None:
    """Parse a status frame; return None if it is too short or does not start correctly."""
    if len(frame) < FRAME_LENGTH or not frame.startswith(_FRAME_PREFIX):
        return None
    return PrinterStatus(
        series=frame[3],
        model=frame[4],
        error1=frame[8],
        error2=frame[9],
        media_width_mm=frame[10],
        media_type=frame[11],
    )


def status_messages(status: PrinterStatus) -> list[str]:
    """List the English messages for all set error bits, byte 8 first, in bit order."""
    messages = [text for bit, text in _ERROR1_MESSAGES if status.error1 & bit]
    messages += [text for bit, text in _ERROR2_MESSAGES if status.error2 & bit]
    if not messages and status.media_width_mm == 0:
        messages.append("No tape cassette")
    return messages


def describe_media(status: PrinterStatus) -> str | None:
    """Describe the inserted media, e.g. "12 mm tape" or "12 mm heat-shrink tube".

    None without media (`status_messages` names that); with a media type this tool does not
    know, only the width.
    """
    if status.media_width_mm == 0:
        return None
    width = f"{status.media_width_mm} mm"
    if status.media_type in _TAPE_TYPES:
        return f"{width} tape"
    if status.media_type in _TUBE_TYPES:
        return f"{width} heat-shrink tube"
    return width
