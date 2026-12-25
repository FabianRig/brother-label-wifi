"""Tests for the PJL job builders and the response parser."""

import pytest

from brother_label_wifi.pjl import UEL, inquire_job, parse_inquire, write_job


def test_inquire_job_bytes() -> None:
    assert inquire_job("458877") == (
        UEL
        + b"@PJL\r\n"
        + b'@PJL DEFAULT OBJBRNET="458877"\r\n'
        + b"@PJL INQUIRE OBJBRNET\r\n"
        + UEL
    )


def test_write_job_two_lines() -> None:
    assert write_job([("458867", "0"), ("458865", "1")]) == (
        UEL
        + b"@PJL\r\n"
        + b'@PJL DEFAULT OBJBRNET="458867:0"\r\n'
        + b'@PJL DEFAULT OBJBRNET="458865:1"\r\n'
        + UEL
    )


@pytest.mark.parametrize("bad", ['a"b', "a\rb", "a\nb", "café"])
def test_write_job_rejects_unsafe_part_without_leaking_it(bad: str) -> None:
    with pytest.raises(ValueError) as error:
        write_job([("458867", bad)])
    assert bad not in str(error.value)


@pytest.mark.parametrize("bad", ["", "45.", "4x", '4"', "4\n"])
def test_write_job_rejects_bad_number(bad: str) -> None:
    with pytest.raises(ValueError):
        write_job([(bad, "0")])


def test_write_job_accepts_dotted_number() -> None:
    assert b'"458877.1:x"' in write_job([("458877.1", "x")])


@pytest.mark.parametrize("bad", ["", "4x", '4"'])
def test_inquire_job_rejects_bad_number(bad: str) -> None:
    with pytest.raises(ValueError):
        inquire_job(bad)


def test_parse_inquire_single() -> None:
    response = b'@PJL INQUIRE OBJBRNET\r\n"458877:4D-79"\r\n\x0c'
    assert parse_inquire("458877", response) == ["4D-79"]


def test_parse_inquire_multiline() -> None:
    response = b'@PJL INQUIRE OBJBRNET\r\n"458877:AA"\r\n458877:BB"\r\n\x0c'
    assert parse_inquire("458877", response) == ["AA", "BB"]


def test_parse_inquire_ignores_other_numbers() -> None:
    response = b'"458877.1:xx"\r\n"4588770:yy"\r\n"1458877:zz"\r\n'
    assert parse_inquire("458877", response) is None


def test_parse_inquire_no_answer() -> None:
    assert parse_inquire("458877", b"") is None


def test_write_job_rejects_control_characters_including_escape() -> None:
    for bad in ["a\x1b%-12345Xb", "a\x00b", "a\x7fb", "a\tb"]:
        with pytest.raises(ValueError) as error:
            write_job([("458867", bad)])
        assert bad not in str(error.value)


def test_write_job_rejects_empty_assignments() -> None:
    with pytest.raises(ValueError):
        write_job([])


def test_parse_inquire_empty_value() -> None:
    assert parse_inquire("458877", b'"458877:"\r\n') == [""]


def test_parse_inquire_tolerates_non_ascii_bytes_elsewhere() -> None:
    assert parse_inquire("458877", b'junk \xe9\xff\r\n"458877:ok"\r\n') == ["ok"]


def test_write_job_accepts_secret_values_and_reveals_only_into_the_bytes() -> None:
    from brother_label_wifi.secret import Secret

    job = write_job([("458890", Secret("68-75"))])
    assert b'"458890:68-75"' in job


def test_write_job_error_for_a_bad_secret_part_does_not_leak_it() -> None:
    from brother_label_wifi.secret import Secret

    with pytest.raises(ValueError) as error:
        write_job([("458890", Secret('s3cr"et'))])
    assert "s3cr" not in str(error.value)
    assert "s3cr" not in repr(error.value.args)
