"""Tests for the ``status`` command with a faked SNMP query and a simulated printer."""

from pathlib import Path

import pytest
from fakes import SAMPLE_VALUES, FakePrinter, make_sysfs
from test_snmp import FRAME
from typer.testing import CliRunner

from brother_label_wifi import cli, fields, session, snmp

runner = CliRunner()
ENV = {"COLUMNS": "120", "NO_COLOR": "1"}
P750W = {
    "name": "3-1",
    "vendor": "04f9",
    "product_id": "2062",
    "product": "PT-P750W",
    "bus": 3,
    "address": 5,
    "serial": "ABC123",
}


@pytest.fixture
def usb(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakePrinter:
    fake = FakePrinter(SAMPLE_VALUES)
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, [P750W]))
    monkeypatch.setattr(session, "transport_factory", lambda info: fake)
    return fake


def fake_status(monkeypatch: pytest.MonkeyPatch, answer: bytes | None) -> list[str]:
    asked: list[str] = []

    def get(host: str, oids: list[str], **kwargs: object) -> dict[str, bytes]:
        asked.append(host)
        return {snmp.STATUS_OID: answer} if answer is not None else {}

    monkeypatch.setattr(snmp, "get", get)
    return asked


def test_status_command_with_fake_snmp(usb: FakePrinter, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = fake_status(monkeypatch, FRAME)
    result = runner.invoke(cli.app, ["status"], env=ENV)
    assert result.exit_code == 0
    assert "12 mm tape" in result.output and "Ready" in result.output
    assert asked == ["192.168.1.50"]
    assert usb.closed  # USB is released before the network query


def test_status_with_host_never_touches_usb(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(info: object) -> None:
        raise AssertionError("USB opened")

    monkeypatch.setattr(session, "transport_factory", forbidden)
    asked = fake_status(monkeypatch, FRAME)
    result = runner.invoke(cli.app, ["status", "192.0.2.7"], env=ENV)
    assert result.exit_code == 0 and asked == ["192.0.2.7"]


def test_status_without_ip_message(usb: FakePrinter, monkeypatch: pytest.MonkeyPatch) -> None:
    usb.values[fields.field("ipv4.address").number] = "00-00-00-00"
    asked = fake_status(monkeypatch, FRAME)
    result = runner.invoke(cli.app, ["status"], env=ENV)
    assert result.exit_code == 1 and asked == []
    assert "The printer has no network address – is it connected to Wi-Fi?" in result.output


def test_status_without_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_status(monkeypatch, None)
    result = runner.invoke(cli.app, ["status", "192.0.2.7"], env=ENV)
    assert result.exit_code == 1
    assert "No SNMP answer from 192.0.2.7 – is this computer in the same network?" in result.output


def test_status_usb_error_exits_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(session, "sysfs_root", make_sysfs(tmp_path, []))
    result = runner.invoke(cli.app, ["status"], env=ENV)
    assert result.exit_code == 2
