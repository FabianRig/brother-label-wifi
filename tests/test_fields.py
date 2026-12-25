"""Tests for the field descriptions."""

import pytest

from brother_label_wifi import fields
from brother_label_wifi.codecs import Flag, PlainText


def test_forbidden_numbers_not_readable() -> None:
    assert fields.READABLE_NUMBERS.isdisjoint(fields.FORBIDDEN_NUMBERS)
    assert not any(f.readable for f in fields.FIELDS if f.secret)
    assert all(not f.readable for f in fields.FIELDS if f.number in fields.FORBIDDEN_NUMBERS)


def test_keys_unique() -> None:
    keys = [f.key for f in fields.FIELDS]
    numbers = [f.number for f in fields.FIELDS]
    assert len(keys) == len(set(keys))
    assert len(numbers) == len(set(numbers))


def test_field_lookup() -> None:
    assert fields.field("wifi.ssid").number == "458877"
    assert isinstance(fields.field("ipv6.enabled").codec, Flag)
    with pytest.raises(KeyError):
        fields.field("nope")


def test_password_is_secret_and_unreadable() -> None:
    password = fields.field("wifi.password")
    assert password.secret and not password.readable
    assert password.number not in fields.READABLE_NUMBERS


def test_info_fields_are_raw_text_and_not_writable_group() -> None:
    info = [f for f in fields.FIELDS if f.group == "info"]
    assert {f.key for f in info} == {"info.mac", "info.channel", "info.signal"}
    assert all(isinstance(f.codec, PlainText) for f in info)


def test_every_field_has_a_label() -> None:
    assert all(f.label for f in fields.FIELDS)


def test_readable_numbers_include_capabilities_and_frame() -> None:
    numbers = fields.READABLE_NUMBERS
    assert {fields.auth_capability(c) for c in (3, 18, 19)} <= numbers
    assert {fields.encryption_capability(c) for c in (1, 2, 3, 4, 5, 8)} <= numbers
    assert {fields.RADIO, fields.WIFI_INTERFACE, fields.AUTH} <= numbers
    assert fields.auth_capability(18) == "458939.18"
    assert fields.encryption_capability(4) == "458934.4"
