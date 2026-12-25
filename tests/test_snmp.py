"""Tests for the minimal SNMP GET: encoding, decoding and the UDP exchange (fake socket)."""

import ipaddress
import socket

import pytest

from brother_label_wifi import snmp

FRAME = b"\x80\x20\x42\x34\x6f" + bytes(3) + bytes([0, 0, 12, 1]) + bytes(32 - 12)


def tlv(tag: int, body: bytes) -> bytes:
    """A TLV with a short or two-byte length."""
    if len(body) < 0x80:
        return bytes([tag, len(body)]) + body
    return bytes([tag, 0x82]) + len(body).to_bytes(2, "big") + body


def response(request_id: int, oid_body: bytes, value: bytes) -> bytes:
    """A GetResponse carrying one OCTET STRING value for one encoded OID."""
    bind = tlv(0x30, tlv(0x06, oid_body) + tlv(0x04, value))
    pdu = tlv(
        0xA2,
        tlv(0x02, request_id.to_bytes(4, "big")) + tlv(0x02, b"\0") * 2 + tlv(0x30, bind),
    )
    return tlv(0x30, tlv(0x02, b"\0") + tlv(0x04, b"public") + pdu)


SYS_DESCR = "1.3.6.1.2.1.1.1.0"
SYS_DESCR_BODY = bytes([0x2B, 6, 1, 2, 1, 1, 1, 0])


def test_encode_get_known_bytes() -> None:
    expected = bytes.fromhex(
        "3026 020100 0406 7075626c6963 a019 020101 020100 020100"
        "300e 300c 0608 2b060102010101 00 0500".replace(" ", "")
    )
    assert snmp.encode_get([SYS_DESCR], request_id=1) == expected


def test_decode_response_roundtrip() -> None:
    decoded = snmp.decode_response(response(77, SYS_DESCR_BODY, b"hello"))
    assert decoded == (77, {SYS_DESCR: b"hello"})


def test_decode_rejects_oversize() -> None:
    assert snmp.decode_response(response(1, SYS_DESCR_BODY, bytes(snmp.MAX_PACKET))) is None


@pytest.mark.parametrize("data", [b"", b"\x30", b"\x30\x05\x02", b"\x04\x01a", b"\x30\x80"])
def test_decode_garbage_is_none(data: bytes) -> None:
    assert snmp.decode_response(data) is None


VALID = response(5, SYS_DESCR_BODY, b"hello")
MALFORMED = {
    "huge long-form length": b"\x30\x84\xff\xff\xff\xff",
    "three length bytes": b"\x30\x83\x00\x00\x05abcde",
    "indefinite length": b"\x30\x80",
    "deep nesting": b"\x30\x82\x02\xbc" + b"\x30\x80" * 700,
    "wrong outer tag": b"\x31" + VALID[1:],
}


@pytest.mark.parametrize("cut", range(len(VALID)))
def test_decode_truncated_response_is_none(cut: int) -> None:
    assert snmp.decode_response(VALID[:cut]) is None


@pytest.mark.parametrize("data", MALFORMED.values(), ids=MALFORMED.keys())
def test_decode_malformed_is_none(data: bytes) -> None:
    assert snmp.decode_response(data) is None


class FakeSocket:
    """A UDP socket that answers from a script; records what was sent."""

    def __init__(self, replies: list[object], sent: list[bytes]) -> None:
        self.replies = replies
        self.sent = sent

    def __enter__(self) -> "FakeSocket":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def settimeout(self, value: float) -> None:
        pass

    def connect(self, address: tuple) -> None:
        pass

    def send(self, data: bytes) -> None:
        self.sent.append(data)

    def recv(self, size: int) -> bytes:
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(self.sent[0]) if callable(reply) else reply


def resolve_literal(host: str, port: int, **kwargs: object) -> list[tuple]:
    """A name lookup for IPv4 address literals only; nothing is asked of a resolver."""
    address = str(ipaddress.IPv4Address(host))
    return [(socket.AF_INET, socket.SOCK_DGRAM, 0, "", (address, port))]


def install(monkeypatch: pytest.MonkeyPatch, *replies: object) -> list[bytes]:
    sent: list[bytes] = []
    monkeypatch.setattr(socket, "getaddrinfo", resolve_literal)
    monkeypatch.setattr(socket, "socket", lambda *a, **k: FakeSocket(list(replies), sent))
    return sent


def request_id_of(packet: bytes) -> int:
    pos = packet.index(b"public") + 6 + 2 + 2  # past community, PDU header, id tag and length
    return int.from_bytes(packet[pos : pos + packet[pos - 1]], "big")


def answer(value: bytes, rid_offset: int = 0):
    return lambda sent: response(request_id_of(sent) + rid_offset, SYS_DESCR_BODY, value)


def test_get_returns_values(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, answer(b"printer"))
    assert snmp.get("192.0.2.1", [SYS_DESCR]) == {SYS_DESCR: b"printer"}


def test_get_ignores_foreign_request_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, answer(b"evil", rid_offset=1), answer(b"good"))
    assert snmp.get("192.0.2.1", [SYS_DESCR]) == {SYS_DESCR: b"good"}


@pytest.mark.parametrize("failure", [TimeoutError(), OSError("down"), b"garbage"])
def test_get_failures_give_empty_dict(monkeypatch: pytest.MonkeyPatch, failure: object) -> None:
    install(monkeypatch, failure, TimeoutError())
    assert snmp.get("192.0.2.1", [SYS_DESCR]) == {}


def test_read_network_status_parses_the_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snmp, "get", lambda host, oids, **kw: {snmp.STATUS_OID: FRAME})
    status = snmp.read_network_status("192.0.2.1")
    assert status is not None and status.media_width_mm == 12


@pytest.mark.parametrize("values", [{}, {snmp.STATUS_OID: b"short"}])
def test_read_network_status_none_without_valid_frame(
    monkeypatch: pytest.MonkeyPatch, values: dict
) -> None:
    monkeypatch.setattr(snmp, "get", lambda host, oids, **kw: values)
    assert snmp.read_network_status("192.0.2.1") is None
