"""Tests for waiting until the printer is back on the network, and for ping."""

import subprocess

import pytest
from fakes import SAMPLE_VALUES, FakeClock, FakePrinter

from brother_label_wifi import connection, fields
from brother_label_wifi.models import KNOWN
from brother_label_wifi.printer import Printer
from brother_label_wifi.transport import DeviceGone

IP_NUMBER = fields.field("ipv4.address").number


def _printer(values: dict[str, str] | None = None, **kwargs) -> tuple[Printer, FakePrinter]:
    fake = FakePrinter(SAMPLE_VALUES if values is None else values, **kwargs)
    return Printer(fake, KNOWN["PT-P750W"]), fake


def _wait(printer: Printer, clock: FakeClock, **kwargs):
    return connection.wait_for_connection(printer, clock=clock, sleep=clock.sleep, **kwargs)


def test_wait_success() -> None:
    clock = FakeClock()
    printer, _ = _printer()
    assert _wait(printer, clock) == "192.168.1.50"
    assert sum(clock.sleeps) == 10  # only the settle time; the first poll succeeded


def test_wait_timeout_returns_none() -> None:
    clock = FakeClock()
    printer, _ = _printer(SAMPLE_VALUES | {IP_NUMBER: "00-00-00-00"})
    ticks: list[str | None] = []
    assert _wait(printer, clock, on_tick=ticks.append) is None
    assert clock.now >= 10 + 30
    assert clock.now < 10 + 30 + 3 + 0.001
    assert ticks and set(ticks) == {None}


def test_wait_never_sleeps_past_the_deadline() -> None:
    clock = FakeClock()
    printer, _ = _printer(SAMPLE_VALUES | {IP_NUMBER: "00-00-00-00"})
    polled_at: list[float] = []

    def on_tick(address: str | None) -> None:
        polled_at.append(clock.now)

    assert _wait(printer, clock, interval_s=4, on_tick=on_tick) is None
    assert clock.now == 10 + 30  # 30 s is no multiple of 4: the last sleep is shorter
    assert polled_at[-2:] == [38, 40]  # one last poll right at the deadline


def test_wait_reports_remaining_seconds() -> None:
    clock = FakeClock()
    printer, _ = _printer(SAMPLE_VALUES | {IP_NUMBER: "00-00-00-00"})
    seen: list[int] = []
    assert _wait(printer, clock, on_remaining=seen.append) is None
    assert seen[0] == 40 and seen[-1] == 0
    assert all(value >= 0 for value in seen)
    assert all(0 <= before - after <= 1 for before, after in zip(seen, seen[1:], strict=False))


def test_wait_reports_zero_when_the_last_poll_ends_after_the_deadline() -> None:
    clock = FakeClock()
    printer, _ = _printer(SAMPLE_VALUES | {IP_NUMBER: "00-00-00-00"})
    seen: list[int] = []

    def slow_poll(address: str | None) -> None:
        clock.now += 7  # a poll that takes long, like a USB timeout

    assert _wait(printer, clock, timeout_s=5, on_tick=slow_poll, on_remaining=seen.append) is None
    assert seen[-1] == 0 and all(value >= 0 for value in seen)


def test_default_timeout_is_30_seconds() -> None:
    clock = FakeClock()
    printer, _ = _printer(SAMPLE_VALUES | {IP_NUMBER: "00-00-00-00"})
    assert _wait(printer, clock) is None
    assert 40 <= clock.now < 40 + 3 + 0.001


def test_wait_with_an_early_address_reports_no_zero() -> None:
    clock = FakeClock()
    printer, _ = _printer()
    seen: list[int] = []
    assert _wait(printer, clock, on_remaining=seen.append) == "192.168.1.50"
    assert seen[0] == 40 and 0 not in seen


def test_wait_needs_radio_on() -> None:
    clock = FakeClock()
    printer, _ = _printer(SAMPLE_VALUES | {fields.RADIO: "0"})
    assert _wait(printer, clock, timeout_s=6) is None


def test_wait_survives_usb_errors() -> None:
    clock = FakeClock()
    printer, fake = _printer()
    real_write = fake.write
    attempts = {"count": 0}

    def flaky_write(data: bytes) -> None:
        attempts["count"] += 1
        if attempts["count"] <= 2:
            raise DeviceGone("fake printer is gone")
        real_write(data)

    fake.write = flaky_write
    ticks: list[str | None] = []
    assert _wait(printer, clock, on_tick=ticks.append) == "192.168.1.50"
    assert ticks[0] is None and ticks[-1] == "192.168.1.50"


def test_wait_gives_up_when_the_device_stays_gone() -> None:
    clock = FakeClock()
    printer, _ = _printer(gone_after_writes=0)
    assert _wait(printer, clock, timeout_s=9) is None


def test_wait_reopens_the_printer_after_a_usb_error() -> None:
    clock = FakeClock()
    old, _ = _printer(gone_after_writes=0)
    new, _ = _printer()
    attempts: list[int] = []

    def reopen() -> Printer | None:
        attempts.append(1)
        return new if len(attempts) == 3 else None  # not back yet for the first two tries

    assert _wait(old, clock, reopen=reopen) == "192.168.1.50"
    assert len(attempts) == 3


def test_wait_without_reopen_keeps_polling_the_old_printer() -> None:
    clock = FakeClock()
    old, _ = _printer(gone_after_writes=0)
    assert _wait(old, clock, timeout_s=6) is None


def test_ping_runs_without_shell_and_reports_success(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert connection.ping("192.168.1.50", 3) is True
    command, kwargs = calls[0]
    assert command == ["ping", "-c", "1", "-W", "3", "192.168.1.50"]
    assert not kwargs.get("shell")
    assert kwargs["stdout"] == subprocess.DEVNULL and kwargs["stderr"] == subprocess.DEVNULL


def test_ping_failure_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        subprocess, "run", lambda command, **kw: subprocess.CompletedProcess(command, 1)
    )
    assert connection.ping("192.168.1.50") is False


def test_ping_missing_binary_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command, **kwargs):
        raise FileNotFoundError("ping")

    monkeypatch.setattr(subprocess, "run", run)
    assert connection.ping("192.168.1.50") is False


@pytest.mark.parametrize("bad", ["-c 5", "192.168.1.50; rm", "example.com", "", "::1"])
def test_ping_rejects_non_ipv4_before_running(bad: str, monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command, **kwargs):
        raise AssertionError("ping must not run")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError):
        connection.ping(bad)


def test_ping_not_allowed_to_run_is_false(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(command, **kwargs):
        raise PermissionError("ping")

    monkeypatch.setattr(subprocess, "run", run)
    assert connection.ping("192.168.1.50") is False
