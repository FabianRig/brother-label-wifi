"""Tests for the printer session (reading) against the simulated printer."""

from datetime import datetime

import pytest
from fakes import SAMPLE_VALUES, FakePrinter

from brother_label_wifi import binary, fields
from brother_label_wifi.models import KNOWN, UnsupportedModel
from brother_label_wifi.pjl import UEL, inquire_job
from brother_label_wifi.printer import Printer, discard_pending, identify, take_snapshot
from brother_label_wifi.transport import DeviceGone, DeviceInfo

INFO = DeviceInfo(bus=1, address=2, product_id=0x2062, product="Brother PT-P750W", serial=None)


def _printer(values: dict[str, str] | None = None, **kwargs) -> tuple[Printer, FakePrinter]:
    fake = FakePrinter(SAMPLE_VALUES if values is None else values, **kwargs)
    return Printer(fake, KNOWN["PT-P750W"]), fake


def test_read_settings_p750w() -> None:
    printer, _ = _printer()
    result = printer.read_settings()
    assert result["wifi.ssid"] == "MyWifi"
    assert result["wifi.security"] == "wpa2-psk"
    assert result["ipv4.method"] == "auto"
    assert result["ipv4.address"] == "192.168.1.50"
    assert result["ipv6.enabled"] is False
    assert "wifi.password" not in result


def test_read_info_p750w() -> None:
    printer, _ = _printer()
    assert printer.read_info()["info.mac"] == "00-80-AA-BB-CC-DD"


def test_query_refuses_unlisted_number() -> None:
    printer, fake = _printer()
    with pytest.raises(ValueError):
        printer.query("458890")
    assert fake.jobs == []


def test_read_never_touches_forbidden_numbers() -> None:
    printer, fake = _printer()
    printer.read_settings()
    printer.read_info()
    text = b"".join(fake.jobs).decode("latin-1")
    assert fake.jobs
    assert not any(number in text for number in fields.FORBIDDEN_NUMBERS)


def test_missing_answer_is_none() -> None:
    values = {k: v for k, v in SAMPLE_VALUES.items() if k != fields.field("wifi.ssid").number}
    printer, _ = _printer(values)
    assert printer.read_settings()["wifi.ssid"] is None


def test_undecodable_answer_is_none() -> None:
    values = SAMPLE_VALUES | {fields.field("ipv4.address").number: "zz"}
    printer, _ = _printer(values)
    assert printer.read_settings()["ipv4.address"] is None


def test_query_joins_multi_part_values() -> None:
    ssid = fields.field("wifi.ssid").number
    long_hex = "-".join(["41"] * 40)
    printer, _ = _printer(SAMPLE_VALUES | {ssid: long_hex})
    assert printer.query(ssid) == long_hex


@pytest.mark.parametrize(("raw", "expected"), [("1", True), ("0", False), ("5", None)])
def test_supports_auth(raw: str, expected: bool | None) -> None:
    printer, _ = _printer(SAMPLE_VALUES | {fields.auth_capability(19): raw})
    assert printer.supports_auth(19) is expected


def test_supports_auth_without_answer_is_none() -> None:
    printer, _ = _printer({})
    assert printer.supports_auth(19) is None


@pytest.mark.parametrize(
    ("hex_ip", "expected"),
    [("C0-A8-01-32", "192.168.1.50"), ("A9-FE-01-02", None), ("00-00-00-00", None)],
)
def test_current_ip(hex_ip: str, expected: str | None) -> None:
    printer, _ = _printer(SAMPLE_VALUES | {fields.field("ipv4.address").number: hex_ip})
    assert printer.current_ip() == expected


def test_current_ip_without_answer_is_none() -> None:
    printer, _ = _printer({})
    assert printer.current_ip() is None


@pytest.mark.parametrize(("raw", "expected"), [("1", True), ("0", False), ("7", None)])
def test_radio_on(raw: str, expected: bool | None) -> None:
    printer, _ = _printer(SAMPLE_VALUES | {fields.RADIO: raw})
    assert printer.radio_on() is expected


def test_send_writes_one_job_and_restart_sends_command() -> None:
    printer, fake = _printer()
    printer.send([("458877", "41-42"), ("458880", "4")])
    assert fake.values["458877"] == "41-42"
    assert len(fake.jobs) == 1
    printer.restart()
    assert fake.restarts == 1


def test_identify_known_model_skips_wpa3_query() -> None:
    fake = FakePrinter(SAMPLE_VALUES)
    assert identify(fake, INFO) is KNOWN["PT-P750W"]
    assert fake.jobs == [binary.STATUS_REQUEST]


def test_identify_unknown_model_queries_wpa3() -> None:
    answer = bytes(12) + b"\x01" + bytes(4)
    fake = FakePrinter(SAMPLE_VALUES, wpa3_answer=answer)
    info = DeviceInfo(1, 2, 0x1, "Brother QL-820NWB", None)
    profile = identify(fake, info)
    assert (profile.name, profile.table.name) == ("QL-820NWB", "wpa3")
    assert fake.jobs == [binary.STATUS_REQUEST, binary.WPA3_QUERY]


def test_identify_without_status_is_unsupported() -> None:
    info = DeviceInfo(1, 2, 0x1, "Brother QL-820NWB", None)
    with pytest.raises(UnsupportedModel):
        identify(FakePrinter(SAMPLE_VALUES, status=None), info)


def test_fake_gone_after_writes_and_hook() -> None:
    seen: list[bytes] = []
    fake = FakePrinter(SAMPLE_VALUES, gone_after_writes=1, on_write=seen.append)
    fake.write(binary.RESTART)
    with pytest.raises(DeviceGone):
        fake.write(binary.RESTART)
    assert seen == [binary.RESTART]


def test_fake_rejects_forbidden_inquiry() -> None:
    with pytest.raises(AssertionError):
        FakePrinter({}).write(inquire_job("458890"))


def test_fake_checks_every_inquired_number() -> None:
    job = (
        UEL
        + b'@PJL\r\n@PJL DEFAULT OBJBRNET="458877"\r\n@PJL DEFAULT OBJBRNET="458890"\r\n'
        + b"@PJL INQUIRE OBJBRNET\r\n"
        + UEL
    )
    with pytest.raises(AssertionError, match="458890"):
        FakePrinter(SAMPLE_VALUES).write(job)


def test_fake_inquiry_without_number_fails() -> None:
    with pytest.raises(AssertionError, match="without a setting number"):
        FakePrinter({}).write(UEL + b"@PJL\r\n@PJL INQUIRE OBJBRNET\r\n" + UEL)


def test_fake_splits_values_like_the_codec() -> None:
    number = fields.field("ipv6.dns1").number
    fake = FakePrinter({number: "-".join(["20"] * 16)})
    fake.write(inquire_job(number))
    lines = fake.read().decode("latin-1").splitlines()
    assert [line.startswith('"') for line in lines].count(True) == 2


def test_read_settings_without_auth_answer_is_unknown() -> None:
    values = {k: v for k, v in SAMPLE_VALUES.items() if k != fields.AUTH}
    printer, _ = _printer(values)
    assert printer.read_settings()["wifi.security"] == "unknown"


def test_take_snapshot_collects_identity_settings_and_info() -> None:
    printer, _ = _printer()
    before = datetime.now().astimezone()
    snap = take_snapshot(printer, INFO, printer.profile)
    assert (snap.model, snap.serial) == ("PT-P750W", None)
    assert snap.taken_at.tzinfo is not None and snap.taken_at >= before
    assert snap.settings["wifi.ssid"] == "MyWifi"
    assert snap.info["info.mac"] == "00-80-AA-BB-CC-DD"


def test_pjl_queries_stop_at_the_form_feed() -> None:
    printer, fake = _printer()
    printer.query(fields.field("wifi.ssid").number)
    assert fake.reads == [{"until": b"\x0c", "size": None}]


def test_identify_stops_binary_answers_at_the_frame_length() -> None:
    fake = FakePrinter(SAMPLE_VALUES)
    info = DeviceInfo(3, 5, 0x2062, "PT-X999", None)
    identify(fake, info)
    assert fake.reads == [{"until": None, "size": 32}, {"until": None, "size": 32}]


def test_take_snapshot_reports_increasing_progress_ending_at_the_total() -> None:
    printer, _ = _printer()
    info = DeviceInfo(3, 5, 0x2062, "PT-P750W", "ABC123")
    calls: list[tuple[int, int]] = []
    take_snapshot(printer, info, printer.profile, on_progress=lambda d, t: calls.append((d, t)))
    done = [d for d, _ in calls]
    assert done == list(range(1, len(calls) + 1))
    assert {t for _, t in calls} == {len(calls)}


def test_read_settings_reports_a_constant_total_ending_at_it() -> None:
    printer, _ = _printer()
    calls: list[tuple[int, int]] = []
    printer.read_settings(on_progress=lambda d, t: calls.append((d, t)))
    total = printer.settings_count()
    assert [d for d, _ in calls] == list(range(1, total + 1))
    assert {t for _, t in calls} == {total}


def _leave_stale_answer(fake: FakePrinter) -> None:
    """Send a query whose answer is never read, as when Ctrl+C interrupts it."""
    fake.write(inquire_job(fields.field("wifi.ssid").number))


def test_discard_pending_drops_a_stale_answer() -> None:
    printer, fake = _printer()
    _leave_stale_answer(fake)
    discard_pending(fake)
    assert fake.pending == []
    assert printer.current_ip() == "192.168.1.50"


def test_discard_pending_is_short_and_quiet_when_nothing_waits() -> None:
    printer, fake = _printer()
    calls: list[dict] = []
    read = fake.read

    def spy(**kwargs) -> bytes:
        calls.append(kwargs)
        return read(**kwargs)

    fake.read = spy  # type: ignore[method-assign]
    discard_pending(fake)
    (kwargs,) = calls
    assert kwargs.get("until") is None and kwargs.get("size") is None
    assert kwargs["timeout_s"] <= 0.2 and kwargs["quiet_s"] <= 0.1
    assert fake.jobs == []  # nothing is sent
