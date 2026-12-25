"""Tests for model profiles."""

import pytest

from brother_label_wifi.models import UnsupportedModel, resolve_profile
from brother_label_wifi.security import COMMON, LEGACY, WPA3
from brother_label_wifi.status import PrinterStatus


def _status(series: int) -> PrinterStatus:
    return PrinterStatus(
        series=series, model=0, error1=0, error2=0, media_width_mm=12, media_type=1
    )


def test_resolve_p750w() -> None:
    profile = resolve_profile("Brother PT-P750W", None, None)
    assert (profile.name, profile.tested, profile.table) == ("PT-P750W", True, LEGACY)
    assert resolve_profile("PT-P750W", _status(0x30), True).tested


def test_resolve_rejects_series_0x36() -> None:
    with pytest.raises(UnsupportedModel, match="PT-XYZ"):
        resolve_profile("PT-XYZ", _status(0x36), None)


def test_resolve_unknown_with_wpa3() -> None:
    profile = resolve_profile("Brother QL-820NWB", _status(0x30), True)
    assert (profile.name, profile.tested, profile.table) == ("QL-820NWB", False, WPA3)


def test_resolve_unknown_without_wpa3() -> None:
    assert resolve_profile("QL-820NWB", _status(0x30), False).table == COMMON
    assert resolve_profile("QL-820NWB", _status(0x30), None).table == COMMON


def test_resolve_unknown_without_status_refused() -> None:
    with pytest.raises(UnsupportedModel, match="Cannot identify"):
        resolve_profile("QL-820NWB", None, True)


def test_unsupported_message_neutralises_control_characters() -> None:
    with pytest.raises(UnsupportedModel) as caught:
        resolve_profile("PT-X\x1b[31m9", None, None)
    assert "\x1b" not in str(caught.value)
