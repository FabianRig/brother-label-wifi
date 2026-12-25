import dataclasses

import pytest

from brother_label_wifi.status import (
    PrinterStatus,
    describe_media,
    parse_status,
    status_messages,
)


def make_frame(fields: dict[int, int] | None = None) -> bytes:
    """Build a valid 32-byte frame with the given {byte index: value} set."""
    frame = bytearray(32)
    frame[0:3] = b"\x80\x20\x42"
    for index, value in (fields or {}).items():
        frame[index] = value
    return bytes(frame)


def test_parse_status_p750w():
    status = parse_status(make_frame({3: 0x30, 4: 0x68, 10: 12, 11: 0x01}))
    assert status is not None
    assert (status.series, status.model, status.media_width_mm) == (0x30, 0x68, 12)
    assert describe_media(status) == "12 mm tape"


@pytest.mark.parametrize(
    ("width", "media_type", "expected"),
    [
        (24, 0x01, "24 mm tape"),
        (24, 0x03, "24 mm tape"),
        (12, 0x11, "12 mm heat-shrink tube"),
        (12, 0x17, "12 mm heat-shrink tube"),
        (24, 0x04, "24 mm"),
        (0, 0x00, None),
    ],
)
def test_describe_media(width: int, media_type: int, expected: str | None) -> None:
    assert describe_media(PrinterStatus(0x30, 0x68, 0, 0, width, media_type)) == expected


def test_parse_status_rejects_garbage():
    assert parse_status(b"") is None
    assert parse_status(bytes(32)) is None
    assert parse_status(make_frame()[:31]) is None


def test_status_messages_cover_open():
    status = parse_status(make_frame({9: 0x10, 10: 12}))
    assert status_messages(status) == ["Cover open"]


def test_status_messages_bit_order_byte8_first():
    status = parse_status(make_frame({8: 0x03, 9: 0x08, 10: 12}))
    assert status_messages(status) == ["No tape cassette", "Tape end", "Buffer full"]


def test_status_messages_no_tape_when_width_zero():
    status = parse_status(make_frame())
    assert status_messages(status) == ["No tape cassette"]
    assert describe_media(status) is None


def test_status_is_frozen():
    status = PrinterStatus(0, 0, 0, 0, 0, 0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        status.series = 1
