"""Minimal SNMPv1 GET (community "public") and the printer status read over the network.

Only what is needed is implemented: encode a GET for a list of OIDs and decode the response
into ``{oid: bytes}``. Nothing here raises on network or decoding problems; callers get an
empty result instead.
"""

import random
import socket
import time

from brother_label_wifi.status import PrinterStatus, parse_status

STATUS_OID = "1.3.6.1.4.1.2435.3.3.9.1.6.1.0"  # the 32-byte status frame as an octet string
COMMUNITY = "public"
MAX_PACKET = 1500  # larger responses are rejected (one Ethernet packet)
MAX_OID_BYTES = 64
_MAX_REQUEST_ID = 0x7FFFFFFF

_TAG_INTEGER = 0x02
_TAG_OCTET_STRING = 0x04
_TAG_NULL = 0x05
_TAG_OID = 0x06
_TAG_SEQUENCE = 0x30
_TAG_GET_REQUEST = 0xA0
_TAG_GET_RESPONSE = 0xA2


def _length(n: int) -> bytes:
    """BER length: short form below 128, otherwise the byte count followed by the bytes."""
    if n < 0x80:
        return bytes([n])
    body = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(body)]) + body


def _tlv(tag: int, body: bytes) -> bytes:
    """One BER element: tag, length, content."""
    return bytes([tag]) + _length(len(body)) + body


def _integer(value: int) -> bytes:
    """A BER INTEGER (signed, minimal length)."""
    return _tlv(
        _TAG_INTEGER, value.to_bytes(max(1, (value.bit_length() + 8) // 8), "big", signed=True)
    )


def _encode_oid(oid: str) -> bytes:
    """A BER OBJECT IDENTIFIER from its dotted form."""
    parts = [int(p) for p in oid.split(".")]
    body = bytearray([40 * parts[0] + parts[1]])
    for part in parts[2:]:
        chunk = [part & 0x7F]
        rest = part >> 7
        while rest:
            chunk.append(0x80 | (rest & 0x7F))
            rest >>= 7
        body += bytes(reversed(chunk))
    return _tlv(_TAG_OID, bytes(body))


def encode_get(oids: list[str], community: str = COMMUNITY, request_id: int = 1) -> bytes:
    """An SNMPv1 GetRequest for the given dotted OIDs."""
    binds = b"".join(_tlv(_TAG_SEQUENCE, _encode_oid(o) + _tlv(_TAG_NULL, b"")) for o in oids)
    pdu = _tlv(
        _TAG_GET_REQUEST,
        _integer(request_id) + _integer(0) + _integer(0) + _tlv(_TAG_SEQUENCE, binds),
    )
    return _tlv(_TAG_SEQUENCE, _integer(0) + _tlv(_TAG_OCTET_STRING, community.encode()) + pdu)


def _read_tlv(data: bytes, pos: int) -> tuple[int, bytes, int]:
    """Read the element at ``pos``: (tag, content, next position).

    Raises ValueError for truncated data and for lengths that are indefinite or need more
    than two bytes.
    """
    if pos + 2 > len(data):
        raise ValueError("truncated")
    tag, length = data[pos], data[pos + 1]
    pos += 2
    if length & 0x80:
        count = length & 0x7F
        if count == 0 or count > 2 or pos + count > len(data):
            raise ValueError("invalid length")
        length = int.from_bytes(data[pos : pos + count], "big")
        pos += count
    if length > len(data) - pos:
        raise ValueError("truncated")
    return tag, data[pos : pos + length], pos + length


def _decode_oid(body: bytes) -> str:
    """The dotted form of a BER OBJECT IDENTIFIER's content."""
    if not body or len(body) > MAX_OID_BYTES:
        raise ValueError("invalid OID")
    parts = [body[0] // 40, body[0] % 40]
    value = 0
    for byte in body[1:]:
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            parts.append(value)
            value = 0
    return ".".join(map(str, parts))


def _decode_bindings(binds: bytes) -> dict[str, bytes]:
    """The octet-string values of a variable binding list, keyed by dotted OID."""
    values: dict[str, bytes] = {}
    pos = 0
    while pos < len(binds):
        _, bind, pos = _read_tlv(binds, pos)
        oid_tag, oid, after_oid = _read_tlv(bind, 0)
        value_tag, value, _ = _read_tlv(bind, after_oid)
        if oid_tag == _TAG_OID and value_tag == _TAG_OCTET_STRING:
            values[_decode_oid(oid)] = value
    return values


def decode_response(data: bytes) -> tuple[int, dict[str, bytes]] | None:
    """The request id and values of a GetResponse; None if unreadable or larger than
    `MAX_PACKET`. The values are unchecked."""
    if len(data) > MAX_PACKET:
        return None
    try:
        tag, message, _ = _read_tlv(data, 0)
        if tag != _TAG_SEQUENCE:
            return None
        _, _, pos = _read_tlv(message, 0)  # version
        _, _, pos = _read_tlv(message, pos)  # community
        tag, pdu, _ = _read_tlv(message, pos)
        if tag != _TAG_GET_RESPONSE:
            return None
        _, request_id, pos = _read_tlv(pdu, 0)
        if not 0 < len(request_id) <= 8:
            return None
        _, _, pos = _read_tlv(pdu, pos)  # error status
        _, _, pos = _read_tlv(pdu, pos)  # error index
        _, binds, _ = _read_tlv(pdu, pos)
        return int.from_bytes(request_id, "big", signed=True), _decode_bindings(binds)
    except (IndexError, ValueError):
        return None


def get(host: str, oids: list[str], port: int = 161, timeout_s: float = 1.0) -> dict[str, bytes]:
    """The values of the OIDs; an empty dict without a valid answer within ``timeout_s``.

    Datagrams whose request id differs are skipped. Network and decoding problems never
    raise.
    """
    request_id = random.randint(1, _MAX_REQUEST_ID)
    deadline = time.monotonic() + timeout_s
    try:
        family, _, _, _, address = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)[0]
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.connect(address)
            sock.send(encode_get(oids, request_id=request_id))
            while (remaining := deadline - time.monotonic()) > 0:
                sock.settimeout(remaining)
                decoded = decode_response(sock.recv(MAX_PACKET + 1))
                if decoded and decoded[0] == request_id:
                    return decoded[1]
    except (OSError, UnicodeError, IndexError):  # includes timeouts
        pass
    return {}


def read_network_status(host: str) -> PrinterStatus | None:
    """The printer's status read over the network; None without a valid answer."""
    frame = get(host, [STATUS_OID]).get(STATUS_OID)
    return parse_status(frame) if frame else None
