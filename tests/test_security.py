"""Tests for the security tables."""

import pytest

from brother_label_wifi.security import COMMON, LEGACY, WPA3, Security, decode_security, offered


def test_legacy_wpa2() -> None:
    assert LEGACY.encode[Security.WPA2_PSK] == (19, 4)
    assert decode_security(LEGACY, "19") == "wpa2-psk"
    assert decode_security(LEGACY, "12") == "wpa-wpa2-psk"


def test_wpa3_table() -> None:
    assert WPA3.encode[Security.WPA3_SAE] == (18, 4)
    assert decode_security(WPA3, "19") == "wpa2-wpa3"


def test_common_table_has_no_18_19() -> None:
    codes = {auth for auth, _ in COMMON.encode.values()}
    assert codes == {1, 3}


def test_decode_unknown_auth() -> None:
    assert decode_security(LEGACY, "77") == "unknown:77"
    assert decode_security(LEGACY, "x") == "unknown:x"
    assert decode_security(LEGACY, None) == "unknown"


def test_offered_filters_by_capability() -> None:
    result = offered(LEGACY, lambda code: {19: True, 18: False}.get(code), None)
    assert result == [Security.OPEN, Security.WPA2_PSK]


def test_offered_keeps_current() -> None:
    result = offered(LEGACY, lambda code: False, "wpa-psk")
    assert result == [Security.OPEN, Security.WPA_PSK]


def test_offered_ignores_current_outside_table() -> None:
    assert offered(COMMON, lambda code: False, "wpa3-sae") == [Security.OPEN]
    assert offered(COMMON, lambda code: False, "unknown:5") == [Security.OPEN]
    assert offered(COMMON, lambda code: False, None) == [Security.OPEN]


def test_labels_and_password_need() -> None:
    assert Security.OPEN.label == "Open (no password)"
    assert Security.WPA3_SAE.label == "WPA3-Personal (SAE)"
    assert not Security.OPEN.needs_password
    assert all(s.needs_password for s in Security if s is not Security.OPEN)
    assert all(s.label for s in Security)


def test_tables_are_read_only() -> None:
    with pytest.raises(TypeError):
        LEGACY.encode[Security.OPEN] = (9, 9)  # type: ignore[index]
    with pytest.raises(TypeError):
        LEGACY.decode[1] = Security.OPEN  # type: ignore[index]
