from brother_label_wifi.binary import (
    RESTART,
    STATUS_REQUEST,
    WPA3_QUERY,
    wpa3_flag,
)


def test_constants():
    assert STATUS_REQUEST == b"\x1b\x69\x53"
    assert RESTART == b"\x1b\x69\x55\x78"
    assert WPA3_QUERY == b"\x1b\x69\x46\x53"


def test_wpa3_flag():
    assert wpa3_flag(bytes(12) + b"\x01") is True
    assert wpa3_flag(bytes(13)) is False
    assert wpa3_flag(bytes(12)) is None
