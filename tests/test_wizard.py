"""Tests for the setup wizard, run against a scripted prompter."""

import re

import pytest
from fakes import KEEP, ScriptedPrompter
from rich.console import Console

from brother_label_wifi.codecs import Value
from brother_label_wifi.secret import Secret
from brother_label_wifi.security import LEGACY, Security
from brother_label_wifi.ui.extended import REVIEW
from brother_label_wifi.ui.wizard import WizardOptions, run_wizard
from brother_label_wifi.writeplan import build_assignments

PASSWORD = "correct-horse-battery"
OPTIONS = WizardOptions(securities=[Security.OPEN, Security.WPA2_PSK, Security.WPA_WPA2_PSK])


def _current() -> dict[str, Value]:
    return {
        "wifi.ssid": "MyWifi",
        "wifi.security": "wpa2-psk",
        "ipv4.method": "auto",
        "ipv4.address": "192.168.1.50",
        "ipv4.netmask": "255.255.255.0",
        "ipv4.gateway": "192.168.1.1",
        "ipv4.dns_method": "auto",
        "ipv4.dns1": "192.168.1.2",
        "ipv4.dns2": "192.168.1.3",
    }


def _run(answers: list, current: dict[str, Value] | None = None):
    prompter = ScriptedPrompter(answers)
    console = Console(record=True, width=100)
    result = run_wizard(current or _current(), OPTIONS, prompter, console)
    return result, prompter, console


def test_keep_everything_returns_empty_result_no_changes() -> None:
    # SSID, security, "Change Wi-Fi password?", IPv4 method
    result, prompter, console = _run([KEEP, KEEP, KEEP, KEEP])
    assert result is not None and result.changes == [] and result.password is None
    assert prompter.exhausted
    assert "No changes." in console.export_text()


def test_change_ssid_asks_password_twice() -> None:
    result, prompter, _ = _run(["Other", KEEP, PASSWORD, PASSWORD, KEEP, True])
    assert result is not None
    assert result.password == Secret(PASSWORD)
    assert result.target["wifi.ssid"] == "Other"
    assert [c.key for c in result.changes] == ["wifi.ssid"]
    assert len([c for c in prompter.calls if c.kind == "password"]) == 2


def test_target_is_full_and_keeps_unchanged_values() -> None:
    result, _, _ = _run(["Other", KEEP, PASSWORD, PASSWORD, KEEP, True])
    assert result is not None
    assert result.target == _current() | {"wifi.ssid": "Other"}


def test_password_mismatch_retries() -> None:
    answers = ["Other", KEEP, "aaaaaaaa", "bbbbbbbb", PASSWORD, PASSWORD, KEEP, True]
    result, _, console = _run(answers)
    assert result is not None and result.password == Secret(PASSWORD)
    assert "do not match" in console.export_text()


@pytest.mark.parametrize("bad", ["short", "x" * 64, "pässword-long"])
def test_password_bad_length_or_characters_rejected(bad: str) -> None:
    answers = ["Other", KEEP, bad, PASSWORD, PASSWORD, KEEP, True]
    result, _, console = _run(answers)
    assert result is not None and result.password == Secret(PASSWORD)
    assert "Password" in console.export_text()


def test_password_gives_up_after_three_attempts() -> None:
    answers = ["Other", KEEP, "a", "b", "c"]
    result, prompter, console = _run(answers)
    assert result is None
    assert prompter.exhausted
    assert "Giving up" in console.export_text()


def test_only_offered_securities_shown() -> None:
    _, prompter, _ = _run([KEEP, KEEP, KEEP, KEEP])
    security = next(c for c in prompter.calls if c.message == "Security")
    assert [value for value, _ in security.choices] == ["open", "wpa2-psk", "wpa-wpa2-psk"]
    assert security.choices[1][1] == "WPA2-Personal (WPA2-PSK)"
    assert security.default == "wpa2-psk"


def test_changing_security_asks_password() -> None:
    answers = [KEEP, "wpa-wpa2-psk", PASSWORD, PASSWORD, KEEP, True]
    result, _, _ = _run(answers)
    assert result is not None
    assert result.target["wifi.security"] == "wpa-wpa2-psk"
    assert result.password == Secret(PASSWORD)


def test_open_network_asks_no_password() -> None:
    result, prompter, _ = _run([KEEP, "open", KEEP, True])
    assert result is not None and result.password is None
    assert not [c for c in prompter.calls if c.kind == "password"]


def test_optional_password_change() -> None:
    answers = [KEEP, KEEP, True, PASSWORD, PASSWORD, KEEP, True]
    result, _, _ = _run(answers)
    assert result is not None
    assert result.password == Secret(PASSWORD)
    assert result.changes == []


def test_static_ip_flow_sets_dns_static() -> None:
    ipv4 = ["static", "192.168.1.51", KEEP, KEEP, "192.168.1.53", "192.168.1.54"]
    answers = [KEEP, KEEP, KEEP, *ipv4, True]
    result, _, _ = _run(answers)
    assert result is not None
    assert result.target["ipv4.method"] == "static"
    assert result.target["ipv4.address"] == "192.168.1.51"
    assert result.target["ipv4.netmask"] == "255.255.255.0"
    assert result.target["ipv4.dns_method"] == "static"
    assert result.target["ipv4.dns1"] == "192.168.1.53"
    assert result.target["ipv4.dns2"] == "192.168.1.54"


def test_static_to_automatic_also_sets_dns_automatic() -> None:
    current = _current() | {"ipv4.method": "static", "ipv4.dns_method": "static"}
    result, _, _ = _run([KEEP, KEEP, KEEP, "auto", True], current)
    assert result is not None
    assert result.target["ipv4.method"] == "auto"
    assert result.target["ipv4.dns_method"] == "auto"
    assert {c.key for c in result.changes} == {"ipv4.method", "ipv4.dns_method"}


def test_automatic_stays_and_keeps_manual_dns() -> None:
    current = _current() | {"ipv4.dns_method": "static"}
    result, _, _ = _run([KEEP, KEEP, KEEP, "auto"], current)
    assert result is not None and result.changes == []


def test_static_asks_both_dns_as_optional_prefilled() -> None:
    answers = [KEEP, KEEP, KEEP, "static", KEEP, KEEP, KEEP, KEEP, KEEP, False]
    result, prompter, _ = _run(answers)
    assert result is None  # declined at the confirmation
    asked = [c for c in prompter.calls if c.message.startswith("DNS server")]
    assert [(c.message, c.default) for c in asked] == [
        ("DNS server 1 (optional)", "192.168.1.2"),
        ("DNS server 2 (optional)", "192.168.1.3"),
    ]
    assert not any("empty = automatic" in c.message for c in prompter.calls)


def test_static_with_dns1_empty_and_dns2_set_keeps_dns2() -> None:
    answers = [KEEP, KEEP, KEEP, "static", KEEP, KEEP, KEEP, "", "192.168.1.7", True]
    result, _, _ = _run(answers)
    assert result is not None
    assert result.target["ipv4.dns_method"] == "static"
    assert result.target["ipv4.dns1"] == "0.0.0.0"
    assert result.target["ipv4.dns2"] == "192.168.1.7"


def test_static_with_both_dns_empty_writes_unset() -> None:
    answers = [KEEP, KEEP, KEEP, "static", KEEP, KEEP, KEEP, "", "", True]
    result, _, _ = _run(answers)
    assert result is not None
    assert result.target["ipv4.dns_method"] == "static"
    assert result.target["ipv4.dns1"] == result.target["ipv4.dns2"] == "0.0.0.0"
    build_assignments(_current(), result.target, LEGACY, None)  # must not raise


def test_static_address_default_is_current_and_validated() -> None:
    _, prompter, _ = _run([KEEP, KEEP, KEEP, "static", KEEP, KEEP, KEEP, "", "", False])
    address = next(c for c in prompter.calls if c.message == "IP address")
    assert address.default == "192.168.1.50"
    assert address.validate is not None and address.validate("300.1.1.1") is not None
    assert address.validate("192.168.1.1") is None


def test_automatic_keeps_current_automatic_method() -> None:
    current = _current() | {"ipv4.method": "dhcp"}
    result, _, console = _run([KEEP, KEEP, KEEP, "auto"], current)
    assert result is not None and result.changes == []
    assert "No changes." in console.export_text()


def test_ssid_is_validated() -> None:
    _, prompter, _ = _run([KEEP, KEEP, KEEP, KEEP])
    ssid = prompter.calls[0]
    assert ssid.default == "MyWifi"
    assert ssid.validate is not None
    assert ssid.validate("") is not None
    assert ssid.validate("x" * 33) is not None
    assert ssid.validate("Müller WLAN") is None


def test_decline_confirmation_returns_none() -> None:
    result, prompter, _ = _run(["Other", KEEP, PASSWORD, PASSWORD, KEEP, False])
    assert result is None
    confirm = prompter.calls[-1]
    assert confirm.message == "Write to printer?" and confirm.default is False


def test_summary_does_not_show_password_length() -> None:
    _, _, console = _run(["Other", KEEP, PASSWORD, PASSWORD, KEEP, False])
    text = console.export_text()
    assert "MyWifi → Other" in text and "Password  will be replaced" in text
    assert "characters" not in text
    assert re.search(rf"\b{len(PASSWORD)}\b", text) is None


def test_password_never_in_console_output() -> None:
    answers = ["Other", KEEP, "short", PASSWORD, "different-one", PASSWORD, PASSWORD, KEEP, True]
    _, prompter, console = _run(answers)
    assert PASSWORD not in console.export_text()
    assert all(PASSWORD not in c.message for c in prompter.calls)


def test_ssid_is_kept_verbatim_with_spaces() -> None:
    result, _, _ = _run([" My Wifi ", KEEP, PASSWORD, PASSWORD, KEEP, True])
    assert result is not None and result.target["wifi.ssid"] == " My Wifi "


def test_ssid_with_trailing_space_over_limit_is_rejected() -> None:
    _, prompter, _ = _run([KEEP, KEEP, KEEP, KEEP])
    validate = prompter.calls[0].validate
    assert validate is not None
    assert validate("x" * 32 + " ") is not None
    assert validate("x" * 31 + " ") is None


def test_auto_to_static_with_empty_dns2_unsets_the_old_dns2() -> None:
    answers = [KEEP, KEEP, KEEP, "static", KEEP, KEEP, KEEP, "192.168.1.53", "", True]
    result, _, console = _run(answers)
    assert result is not None
    assert result.target["ipv4.dns2"] == "0.0.0.0"
    assert "DNS server 2" in console.export_text()


def test_static_dns_emptying_dns2_unsets_it() -> None:
    current = _current() | {"ipv4.method": "static", "ipv4.dns_method": "static"}
    result, _, _ = _run([KEEP, KEEP, KEEP, KEEP, KEEP, KEEP, KEEP, KEEP, "", True], current)
    assert result is not None and result.target["ipv4.dns2"] == "0.0.0.0"


def test_empty_dns2_is_written_as_unset_and_unchanged_when_already_so() -> None:
    for unset in (None, "0.0.0.0"):
        current = _current() | {"ipv4.dns2": unset}
        answers = [KEEP, KEEP, KEEP, "static", KEEP, KEEP, KEEP, "192.168.1.53", "", True]
        result, _, _ = _run(answers, current)
        assert result is not None
        assert result.target["ipv4.dns2"] == "0.0.0.0"
        assert ("ipv4.dns2" in [c.key for c in result.changes]) == (unset is None)


def test_giving_up_says_nothing_was_changed() -> None:
    _, _, console = _run(["Other", KEEP, "a", "b", "c"])
    assert "Giving up after 3 attempts." in console.export_text()


def test_password_messages_are_friendly() -> None:
    _, _, console = _run(["Other", KEEP, "short", PASSWORD, PASSWORD, KEEP, True])
    assert "Use 8 to 63 printable ASCII characters." in console.export_text()
    assert "bytes" not in console.export_text()


def test_inline_messages_start_with_a_capital() -> None:
    _, prompter, _ = _run([KEEP, KEEP, KEEP, "static", KEEP, KEEP, KEEP, "", "", True])
    messages = [prompter.calls[0].validate("")]
    messages += [c.validate("bad") for c in prompter.calls if c.message == "IP address"]
    assert all(m is not None and m[0].isupper() for m in messages)


def test_non_contiguous_netmask_rejected() -> None:
    _, prompter, _ = _run([KEEP, KEEP, KEEP, "static", KEEP, KEEP, KEEP, "", "", True])
    mask = next(c for c in prompter.calls if c.message == "Subnet mask")
    assert mask.validate("255.0.255.0") is not None
    assert mask.validate("255.255.255.0") is None


def test_no_offered_securities_is_an_error_before_prompting() -> None:
    prompter = ScriptedPrompter([])
    with pytest.raises(ValueError, match="No security kinds"):
        run_wizard(_current(), WizardOptions(securities=[]), prompter, Console())
    assert prompter.calls == []


def test_result_without_changes_or_password_has_nothing_to_write() -> None:
    result, _, _ = _run([KEEP, KEEP, KEEP, KEEP])
    assert result is not None and result.nothing_to_write
    changed, _, _ = _run(["Other", KEEP, PASSWORD, PASSWORD, KEEP, True])
    assert changed is not None and not changed.nothing_to_write


CANCEL = "Cancel setup?"

# Every question of the linear part (with a password change, a static address and "What next?"),
# then the write confirmation; each with the answer of an uninterrupted run.
LINEAR = [
    ("Network name (SSID)", KEEP),
    ("Security", KEEP),
    ("Change Wi-Fi password?", True),
    ("Wi-Fi password", PASSWORD),
    ("Repeat password", PASSWORD),
    ("IPv4 address", "static"),
    ("IP address", "192.168.1.77"),
    ("Subnet mask", KEEP),
    ("Gateway", KEEP),
    ("DNS server 1 (optional)", "192.168.1.2"),
    ("DNS server 2 (optional)", ""),
    ("What next?", REVIEW),
    ("Write to printer?", True),
]
EXTENDED_OPTIONS = WizardOptions(securities=OPTIONS.securities, extended=True)


def _run_linear(answers: list):
    prompter = ScriptedPrompter(answers)
    result = run_wizard(_current(), EXTENDED_OPTIONS, prompter, Console(record=True, width=100))
    return result, prompter


def _interrupted_at(index: int, then: list) -> list:
    """The answers of `LINEAR`, with Ctrl+C at question ``index`` followed by ``then``."""
    answers = [answer for _, answer in LINEAR]
    return [*answers[:index], KeyboardInterrupt(), *then, *answers[index:]]


def test_linear_script_matches_the_questions() -> None:
    result, prompter = _run_linear([answer for _, answer in LINEAR])
    assert result is not None and prompter.exhausted
    assert [call.message for call in prompter.calls] == [question for question, _ in LINEAR]


@pytest.mark.parametrize(
    "index", range(len(LINEAR) - 1), ids=[question for question, _ in LINEAR[:-1]]
)
def test_ctrl_c_in_linear_question_asks_cancel_then_repeats(index: int) -> None:
    expected, _ = _run_linear([answer for _, answer in LINEAR])
    if LINEAR[index][0] == "Repeat password":  # the pair is asked again from the first prompt
        answers = _interrupted_at(index, [False, PASSWORD])
        again = ["Repeat password", CANCEL, "Wi-Fi password", "Repeat password"]
    else:
        answers = _interrupted_at(index, [False])
        again = [LINEAR[index][0], CANCEL, LINEAR[index][0]]
    result, prompter = _run_linear(answers)
    messages = [call.message for call in prompter.calls]
    assert prompter.exhausted and messages.count(CANCEL) == 1
    start = messages.index(CANCEL) - 1
    assert messages[start : start + len(again)] == again
    cancel = prompter.calls[messages.index(CANCEL)]
    assert cancel.kind == "confirm" and cancel.default is False
    assert result is not None and expected is not None
    assert result.target == expected.target and result.password == expected.password


def test_ctrl_c_in_static_fields_and_what_next_uses_cancel_question() -> None:
    questions = ["IP address", "DNS server 2 (optional)", "What next?"]
    for question in questions:
        index = [q for q, _ in LINEAR].index(question)
        _, prompter = _run_linear(_interrupted_at(index, [False]))
        messages = [call.message for call in prompter.calls]
        assert messages[index : index + 3] == [question, CANCEL, question]


def test_ctrl_c_at_write_confirmation_means_no() -> None:
    answers = [answer for _, answer in LINEAR][:-1]
    result, prompter = _run_linear([*answers, KeyboardInterrupt()])
    assert result is None and prompter.exhausted
    assert all(call.message != CANCEL for call in prompter.calls)
