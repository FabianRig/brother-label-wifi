import pytest

from brother_label_wifi.codecs import (
    Choice,
    CodecError,
    Flag,
    HexText,
    IPv4,
    IPv6,
    PlainText,
    join_parts,
    split_parts,
)
from brother_label_wifi.secret import Secret


def test_hex_text_short():
    assert HexText(32).encode("My") == ["4D-79"]


def test_hex_text_utf8_ssid():
    assert HexText(32).encode("Mü") == ["4D-C3-BC"]
    assert HexText(32).decode("4D-C3-BC") == "Mü"


def test_hex_text_invalid_utf8_is_replaced():
    assert HexText(32).decode("4D-FF") == "M�"


def test_hex_text_rejects_33_bytes():
    assert HexText(32).validate("ü" * 17) is not None  # 34 bytes
    with pytest.raises(CodecError):
        HexText(32).encode("ü" * 17)


def test_hex_text_splits_long_values():
    parts = HexText(63, chunk_bytes=32).encode("A" * 40)
    assert parts == ["-".join(["41"] * 32) + "=", "=-" + "-".join(["41"] * 8)]
    assert join_parts(parts) == "-".join(["41"] * 40)


def test_hex_text_three_parts():
    parts = HexText(100, chunk_bytes=2).encode("ABCDE")
    assert parts == ["41-42=", "=-43-44=", "=-45"]
    assert HexText(100).decode(join_parts(parts)) == "ABCDE"


def test_password_63_chars_with_special_characters():
    pw = '"\\=' * 21
    parts = HexText(63, chunk_bytes=32, min_bytes=8).encode(Secret(pw))
    assert len(parts) == 2 and HexText(63).decode(join_parts(parts)) == pw


def test_secret_never_in_error_message():
    codec = HexText(63, min_bytes=8)
    for bad in ("Zq7", "Zq7" * 25):
        message = codec.validate(Secret(bad))
        assert message is not None and bad not in message
        with pytest.raises(CodecError) as info:
            codec.encode(Secret(bad))
        assert bad not in str(info.value)


def test_hex_text_malformed_hex():
    with pytest.raises(CodecError):
        HexText(32).decode("4D-ZZ")


def test_join_parts_single_part_unchanged():
    assert join_parts(["4D-79"]) == "4D-79"


def test_ipv4_roundtrip():
    assert IPv4().encode("192.168.1.50") == ["C0-A8-01-32"]
    assert IPv4().decode("A9-FE-0C-22") == "169.254.12.34"
    assert IPv4().validate("192.168.1") is not None


def test_ipv6_two_parts():
    parts = IPv6().encode("fd00::1")
    assert len(parts) == 2 and IPv6().decode(join_parts(parts)) == "fd00::1"
    assert IPv6().validate("nope") is not None


def test_choice_and_flag():
    c = Choice({"0": "auto", "7": "static"})
    assert c.encode("static") == ["7"] and c.decode("0") == "auto" and c.decode("9") == "unknown:9"
    assert c.validate("other") is not None
    assert Flag().encode(True) == ["1"] and Flag().decode("0") is False
    assert Flag().validate("yes") is not None


def test_plain_text_node_name():
    p = PlainText(r"[A-Za-z0-9-]+", max_len=15)
    assert p.encode("BRW-1") == ["BRW-1"] and p.validate("bad name") is not None
    assert p.validate("a" * 16) is not None
    assert p.decode("BRW-1") == "BRW-1"


@pytest.mark.parametrize("codec", [IPv4(), IPv6()])
@pytest.mark.parametrize("bad", [True, 167772160, 1, b"\x0a\x0a\x66\x2e", None])
def test_ip_codecs_reject_non_strings(codec, bad):
    assert codec.validate(bad) == "value must be text"
    with pytest.raises(CodecError):
        codec.encode(bad)


def test_hex_text_rejects_unencodable_text():
    for bad in ("a\ud800", Secret("a\ud800")):
        assert HexText(32).validate(bad) == "value is not valid text"
        with pytest.raises(CodecError):
            HexText(32).encode(bad)


def test_hex_text_length_boundaries():
    assert HexText(32).validate("ü" * 16) is None
    assert HexText(32).encode("😀") == ["F0-9F-98-80"]
    assert HexText(32).decode("F0-9F-98-80") == "😀"
    assert HexText(32, min_bytes=8).validate("a" * 7) is not None
    assert HexText(32, min_bytes=8).validate("a" * 8) is None


@pytest.mark.parametrize("raw", ["+4", "4_1", " 4", "041", "4", "4D-"])
def test_hex_text_rejects_lenient_hex(raw):
    with pytest.raises(CodecError):
        HexText(32).decode(raw)


@pytest.mark.parametrize(
    "kwargs", [{"chunk_bytes": 0}, {"chunk_bytes": -1}, {"min_bytes": 40}, {"min_bytes": -1}]
)
def test_hex_text_rejects_inconsistent_settings(kwargs):
    with pytest.raises(ValueError):
        HexText(32, **kwargs)


def test_choice_is_hashable():
    assert hash(Choice({"0": "auto"})) == hash(Choice({"0": "auto"}))
    assert Choice({"0": "auto"}) == Choice({"0": "auto"})


def test_choice_hash_ignores_order():
    a = Choice({"0": "a", "1": "b"})
    b = Choice({"1": "b", "0": "a"})
    assert a == b and hash(a) == hash(b)


@pytest.mark.parametrize("chunk", [0, -1])
def test_ipv6_rejects_bad_chunk_size(chunk):
    with pytest.raises(ValueError):
        IPv6(chunk_bytes=chunk)


def test_split_parts_follows_the_multi_line_convention() -> None:
    text = "-".join(f"{i:02X}" for i in range(5))
    parts = split_parts(text, 2)
    assert parts == ["00-01=", "=-02-03=", "=-04"]
    assert join_parts(parts) == text
    assert split_parts("", 2) == [""]
