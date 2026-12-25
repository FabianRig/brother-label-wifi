"""Tests for the write plan: which assignments are sent, and in which order."""

import pytest
from fakes import SAMPLE_VALUES, FakePrinter

from brother_label_wifi import fields
from brother_label_wifi.codecs import Value
from brother_label_wifi.models import KNOWN
from brother_label_wifi.pjl import write_job
from brother_label_wifi.printer import Printer
from brother_label_wifi.secret import Secret
from brother_label_wifi.security import LEGACY
from brother_label_wifi.snapshot import Change
from brother_label_wifi.writeplan import (
    NODE_NAME_KEY,
    PasswordRequired,
    build_assignments,
    node_name_assignments,
    planned_changes,
    restart_advised,
)

PASSWORD = Secret("hunter2-hunter2")
SSID = fields.field("wifi.ssid").number
PASSWORD_NUMBER = fields.field("wifi.password").number


def _current() -> dict[str, Value]:
    return {
        "wifi.ssid": "MyWifi",
        "wifi.security": "wpa2-psk",
        "wifi.encryption": "aes",
        "ipv4.method": "auto",
        "ipv4.address": "192.168.1.50",
        "ipv4.netmask": "255.255.255.0",
        "ipv4.gateway": "192.168.1.1",
        "ipv4.dns_method": "auto",
        "ipv4.dns1": "192.168.1.2",
        "ipv4.dns2": "192.168.1.3",
        "node_name": "BRW0080AABBCCDD",
        "ipv6.enabled": False,
    }


def _plan(target_changes: dict[str, Value], password: Secret | None = None, current=None):
    current = _current() if current is None else current
    return build_assignments(current, current | target_changes, LEGACY, password)


def _numbers(plan) -> list[str]:
    return [number for number, _ in plan]


def test_no_change_sends_nothing() -> None:
    assert _plan({}) == []


def test_frame_order() -> None:
    plan = _plan({"ipv6.enabled": True})
    assert plan[0] == (fields.RADIO, "0")
    assert plan[-1] == (fields.APPLY, "1")


def test_ssid_change_writes_wifi_block_in_order() -> None:
    plan = _plan({"wifi.ssid": "Other"}, PASSWORD)
    assert _numbers(plan)[:8] == [
        fields.RADIO,
        fields.WIFI_INTERFACE,
        SSID,
        fields.COMM_MODE,
        fields.AUTH,
        fields.INNER_AUTH,
        fields.field("wifi.encryption").number,
        PASSWORD_NUMBER,
    ]
    assert plan[1] == (fields.WIFI_INTERFACE, "1")
    assert plan[2] == (SSID, "4F-74-68-65-72")
    assert plan[3] == (fields.COMM_MODE, "1")
    assert plan[4] == (fields.AUTH, "19")
    assert plan[5] == (fields.INNER_AUTH, "0")
    assert plan[6] == (fields.field("wifi.encryption").number, "4")


def test_security_change_uses_codes_of_the_table_not_the_encryption_field() -> None:
    plan = _plan({"wifi.security": "wpa-psk", "wifi.encryption": "aes"}, PASSWORD)
    assert (fields.AUTH, "18") in plan
    assert (fields.field("wifi.encryption").number, "3") in plan


def test_unknown_security_for_table_raises_without_values() -> None:
    with pytest.raises(ValueError) as error:
        _plan({"wifi.security": "wpa3-sae"}, PASSWORD)
    assert "wpa3-sae" not in str(error.value)


def test_error_messages_start_with_a_capital() -> None:
    with pytest.raises(PasswordRequired, match="^A password is needed for this network$"):
        _plan({"wifi.ssid": "Other"})
    with pytest.raises(ValueError, match="^This security kind is not supported by the printer$"):
        _plan({"wifi.security": "wpa3-sae"}, PASSWORD)
    with pytest.raises(ValueError, match="^Static settings need a value for: ipv4.dns1$"):
        _plan({"ipv4.dns_method": "static", "ipv4.dns1": None})


def test_password_last_before_apply() -> None:
    plan = _plan({"wifi.ssid": "Other", "ipv6.enabled": True}, PASSWORD)
    assert plan[-1] == (fields.APPLY, "1")
    assert plan[-2][0] == PASSWORD_NUMBER
    assert _numbers(plan).index(PASSWORD_NUMBER) > _numbers(plan).index(
        fields.field("ipv6.enabled").number
    )
    assert all(isinstance(value, Secret) for number, value in plan if number == PASSWORD_NUMBER)


def test_long_password_is_split_into_parts() -> None:
    plan = _plan({"wifi.ssid": "Other"}, Secret("p" * 63))
    parts = [value for number, value in plan if number == PASSWORD_NUMBER]
    assert len(parts) == 2
    assert parts[0].reveal().endswith("=")
    assert parts[1].reveal().startswith("=-")


def test_ssid_change_without_password_raises() -> None:
    with pytest.raises(PasswordRequired):
        _plan({"wifi.ssid": "Other"})


def test_security_change_without_password_raises() -> None:
    with pytest.raises(PasswordRequired):
        _plan({"wifi.security": "wpa-psk"})


def test_open_network_needs_no_password() -> None:
    plan = _plan({"wifi.security": "open"})
    assert PASSWORD_NUMBER not in _numbers(plan)
    assert (fields.AUTH, "1") in plan
    assert (fields.field("wifi.encryption").number, "1") in plan


def test_password_alone_rewrites_wifi_block() -> None:
    plan = _plan({}, PASSWORD)
    assert fields.WIFI_INTERFACE in _numbers(plan)
    assert PASSWORD_NUMBER in _numbers(plan)


def test_static_ipv4_writes_address_mask_gateway() -> None:
    plan = _plan(
        {
            "ipv4.method": "static",
            "ipv4.address": "192.168.1.5",
            "ipv4.netmask": "255.255.255.0",
            "ipv4.gateway": "192.168.1.1",
        }
    )
    assert _numbers(plan)[1:-1] == [
        fields.field(key).number
        for key in ("ipv4.method", "ipv4.address", "ipv4.netmask", "ipv4.gateway")
    ]
    assert plan[1] == (fields.field("ipv4.method").number, "7")


def test_dhcp_does_not_write_address() -> None:
    current = _current() | {"ipv4.method": "static"}
    plan = _plan({"ipv4.method": "dhcp", "ipv4.address": "192.168.1.77"}, current=current)
    assert _numbers(plan) == [fields.RADIO, fields.field("ipv4.method").number, fields.APPLY]


def test_static_dns_writes_both_servers() -> None:
    plan = _plan(
        {"ipv4.dns_method": "static", "ipv4.dns1": "192.168.1.53", "ipv4.dns2": "192.168.1.54"}
    )
    assert _numbers(plan)[1:-1] == [
        fields.field(key).number for key in ("ipv4.dns_method", "ipv4.dns1", "ipv4.dns2")
    ]


def test_ip_only_change_leaves_password_untouched() -> None:
    plan = _plan({"ipv4.method": "dhcp"})
    assert PASSWORD_NUMBER not in _numbers(plan)
    assert fields.WIFI_INTERFACE not in _numbers(plan)


def test_other_fields_written_only_when_changed() -> None:
    plan = _plan({"ipv6.enabled": True, "ipv4.method": "auto"})  # the method is unchanged
    assert _numbers(plan)[1:-1] == [fields.field("ipv6.enabled").number]


def test_node_name_is_never_in_the_frame() -> None:
    plan = _plan({"node_name": "NEWNAME", "ipv6.enabled": True})
    assert fields.field("node_name").number not in _numbers(plan)
    assert _numbers(plan)[1:-1] == [fields.field("ipv6.enabled").number]


def test_the_node_name_key_names_the_node_name_field() -> None:
    assert fields.field(NODE_NAME_KEY).label == "Node name"


def test_only_a_new_node_name_needs_no_frame() -> None:
    assert _plan({"node_name": "NEWNAME"}) == []


def test_a_new_node_name_is_sent_on_its_own() -> None:
    current = _current()
    target = current | {"node_name": "NEWNAME"}
    assert node_name_assignments(current, target) == [(fields.field("node_name").number, "NEWNAME")]


@pytest.mark.parametrize("name", ["BRW0080AABBCCDD", None, "unknown", "unknown:BRWX"])
def test_no_node_name_job_without_a_writable_change(name: str | None) -> None:
    current = _current()
    assert node_name_assignments(current, current | {"node_name": name}) == []


def test_unknown_or_missing_target_values_are_never_written() -> None:
    plan = _plan({"node_name": None, "ipv6.enabled": "unknown", "ipv4.method": "unknown:9"})
    assert plan == []


def test_unknown_current_value_with_known_target_is_a_change() -> None:
    current = _current() | {"node_name": "unknown", "ipv6.enabled": "unknown"}
    plan = build_assignments(current, _current(), LEGACY, None)
    assert fields.field("ipv6.enabled").number in _numbers(plan)
    assert node_name_assignments(current, _current()) == [
        (fields.field("node_name").number, "BRW0080AABBCCDD")
    ]


def test_plan_never_shows_the_password() -> None:
    plan = _plan({"wifi.ssid": "Other"}, PASSWORD)
    assert "hunter2" not in repr(plan) + str(plan)
    assert "68-75-6E" not in repr(plan)  # its hex form either


def test_plan_reaches_the_printer_in_one_job_with_the_password_in_hex() -> None:
    fake = FakePrinter(SAMPLE_VALUES)
    printer = Printer(fake, KNOWN["PT-P750W"])
    plan = _plan({"wifi.ssid": "Other"}, PASSWORD)
    printer.send(plan)
    assert len(fake.jobs) == 1
    assert fake.values[PASSWORD_NUMBER] == "68-75-6E-74-65-72-32-2D-68-75-6E-74-65-72-32"
    assert fake.values[SSID] == "4F-74-68-65-72"
    assert write_job(plan) == fake.jobs[0]


def test_auto_method_with_only_a_changed_address_sends_nothing() -> None:
    assert _plan({"ipv4.address": "192.168.1.99", "ipv4.gateway": "192.168.1.1"}) == []


def test_auto_dns_with_only_a_changed_server_sends_nothing() -> None:
    assert _plan({"ipv4.dns1": "192.168.1.53"}) == []


@pytest.mark.parametrize("missing", [None, "unknown"])
def test_password_without_any_network_name_raises_clear_error(missing) -> None:
    current = _current() | {"wifi.ssid": missing}
    with pytest.raises(ValueError, match="The network name is unknown"):
        build_assignments(current, current, LEGACY, PASSWORD)


@pytest.mark.parametrize("missing", [None, "unknown"])
def test_static_ipv4_with_missing_detail_raises_naming_keys(missing) -> None:
    with pytest.raises(ValueError) as error:
        _plan(
            {
                "ipv4.method": "static",
                "ipv4.address": "192.168.1.77",
                "ipv4.gateway": missing,
                "ipv4.netmask": missing,
            }
        )
    assert "ipv4.gateway" in str(error.value) and "ipv4.netmask" in str(error.value)
    assert "192.168.1.77" not in str(error.value)


def test_static_dns_without_first_server_raises() -> None:
    with pytest.raises(ValueError, match="ipv4.dns1"):
        _plan({"ipv4.dns_method": "static", "ipv4.dns1": None})


def test_password_with_open_security_writes_open_block_without_password() -> None:
    plan = _plan({"wifi.security": "open"}, PASSWORD)
    assert (fields.AUTH, "1") in plan
    assert (fields.field("wifi.encryption").number, "1") in plan
    assert PASSWORD_NUMBER not in _numbers(plan)


def test_planned_changes_leave_out_what_the_plan_never_writes() -> None:
    current = _current()
    target = current | {
        "ipv4.address": "192.168.1.99",  # supplied by DHCP under method auto
        "ipv4.dns1": "192.168.1.98",  # supplied by DHCP under DNS auto
        "wifi.encryption": "tkip",  # derived from the security kind
        "node_name": "BRWNEW",
    }
    assert [change.key for change in planned_changes(current, target)] == ["node_name"]


def test_planned_changes_keep_static_details_and_the_method() -> None:
    current = _current()
    target = current | {"ipv4.method": "static", "ipv4.address": "192.168.1.99"}
    keys = [change.key for change in planned_changes(current, target)]
    assert keys == ["ipv4.method", "ipv4.address"]


def test_planned_changes_agree_with_the_assignments() -> None:
    current = _current()
    target = current | {"ipv4.address": "192.168.1.99"}
    assert planned_changes(current, target) == []
    assert build_assignments(current, target, LEGACY, None) == []


def test_planned_changes_with_a_new_network_name() -> None:
    current = _current()
    keys = [c.key for c in planned_changes(current, current | {"wifi.ssid": "Other"})]
    assert keys == ["wifi.ssid"]


def test_planned_changes_never_raise_for_missing_static_details() -> None:
    current = _current() | {"ipv4.gateway": None}
    target = current | {"ipv4.method": "static"}
    assert [c.key for c in planned_changes(current, target)] == ["ipv4.method"]


def test_planned_changes_ignore_the_encryption_even_with_a_new_network() -> None:
    current = _current()
    target = current | {"wifi.ssid": "Other", "wifi.encryption": "tkip"}
    assert [c.key for c in planned_changes(current, target)] == ["wifi.ssid"]


@pytest.mark.parametrize("method", ["dhcp", "bootp", "rarp"])
def test_non_static_address_method_is_written_alone(method: str) -> None:
    target = _current() | {"ipv4.method": method}
    plan = build_assignments(_current(), target, LEGACY, None)
    assert _numbers(plan) == [
        fields.RADIO,
        fields.field("ipv4.method").number,
        fields.APPLY,
    ]
    assert [c.key for c in planned_changes(_current(), target)] == ["ipv4.method"]


def test_ipv6_extended_keys_are_written_and_listed() -> None:
    target = _current() | {
        "ipv6.enabled": True,
        "ipv6.preferred": True,
        "ipv6.static_address": "fd00::5",
        "ipv6.dns1": "fd00::1",
    }
    numbers = _numbers(build_assignments(_current(), target, LEGACY, None))
    for key in ("ipv6.enabled", "ipv6.preferred", "ipv6.static_address", "ipv6.dns1"):
        assert fields.field(key).number in numbers
    assert {c.key for c in planned_changes(_current(), target)} == {
        "ipv6.enabled",
        "ipv6.preferred",
        "ipv6.static_address",
        "ipv6.dns1",
    }


@pytest.mark.parametrize(
    ("keys", "advised"),
    [
        (["ipv4.method"], True),
        (["wifi.ssid", "ipv4.dns_method"], True),
        (["wifi.ssid", "ipv4.dns2"], False),
        ([], False),
    ],
)
def test_restart_advised(keys: list[str], advised: bool) -> None:
    changes = [Change(key, key, "old", "new") for key in keys]
    assert restart_advised(changes) is advised
