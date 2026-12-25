"""Test doubles: a fake sysfs tree (more fakes are added by later tasks)."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from brother_label_wifi import binary, fields
from brother_label_wifi.codecs import join_parts, split_parts
from brother_label_wifi.secret import Secret
from brother_label_wifi.transport import DeviceGone
from brother_label_wifi.ui.prompter import Prompter


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content + "\n")


def make_sysfs(tmp_path: Path, devices: list[dict]) -> Path:
    """Build a sysfs USB tree below ``tmp_path`` and return its root.

    Each dict needs ``name`` (e.g. ``"3-1"``), ``vendor``, ``product_id``, ``product``, ``bus``
    and ``address``; ``serial`` is optional and ``interface_class`` defaults to ``"07"``.
    """
    root = tmp_path / "devices"
    root.mkdir()
    for dev in devices:
        folder = root / dev["name"]
        _write(folder / "idVendor", dev["vendor"])
        _write(folder / "idProduct", dev["product_id"])
        _write(folder / "product", dev["product"])
        _write(folder / "busnum", str(dev["bus"]))
        _write(folder / "devnum", str(dev["address"]))
        if "serial" in dev:
            _write(folder / "serial", dev["serial"])
        interface = root / f"{dev['name']}:1.0"
        _write(interface / "bInterfaceClass", dev.get("interface_class", "07"))
    return root


class FakeClock:
    """A clock whose sleep advances it; nothing really sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


# ---------------------------------------------------------------------------------------------
# FakePrinter: a simulated printer behind the Transport protocol.
# ---------------------------------------------------------------------------------------------

_DEFAULT_PART_BYTES = 32  # line size for numbers that belong to no field


def _chunk_bytes(number: str) -> int:
    """Bytes per line the printer uses for the value of setting ``number``."""
    for item in fields.FIELDS:
        if item.number == number:
            return getattr(item.codec, "chunk_bytes", _DEFAULT_PART_BYTES)
    return _DEFAULT_PART_BYTES


def _status_frame(series: int, model: int, width_mm: int) -> bytes:
    """Build a valid 32-byte status frame."""
    frame = bytearray(32)
    frame[0:3] = b"\x80\x20\x42"
    frame[3], frame[4], frame[10] = series, model, width_mm
    return bytes(frame)


SAMPLE_STATUS = _status_frame(0x30, 0x68, 12)


def _sample_values() -> dict[str, str]:
    """The settings of a printer joined to a Wi-Fi network, as the printer stores them."""
    values = {
        fields.field("wifi.ssid").number: "4D-79-57-69-66-69",  # "MyWifi"
        fields.AUTH: "19",
        fields.field("wifi.encryption").number: "4",
        fields.field("ipv4.method").number: "0",
        fields.field("ipv4.address").number: "C0-A8-01-32",  # 192.168.1.50
        fields.field("ipv4.netmask").number: "FF-FF-FF-00",
        fields.field("ipv4.gateway").number: "C0-A8-01-01",
        fields.field("ipv4.dns_method").number: "2",
        fields.field("node_name").number: "BRW0080AABBCCDD",
        fields.field("ipv6.enabled").number: "0",
        fields.field("ipv6.preferred").number: "0",
        fields.RADIO: "1",
        fields.WIFI_INTERFACE: "1",
        fields.field("info.mac").number: "00-80-AA-BB-CC-DD",
    }
    for code in (3, 18, 19):
        values[fields.auth_capability(code)] = "1"
    for code in (1, 3, 4):
        values[fields.encryption_capability(code)] = "1"
    return values


SAMPLE_VALUES = _sample_values()

_ASSIGNMENT = re.compile(r'@PJL DEFAULT OBJBRNET="([0-9.]+):([^"]*)"')
_INQUIRED = re.compile(r'@PJL DEFAULT OBJBRNET="([0-9.]+)"')


class FakePrinter:
    """A Transport that behaves like a printer: stores settings, answers inquiries.

    ``values`` maps setting numbers to the joined text the printer stores. Every write is
    recorded in ``jobs``; ``on_write`` sees each one before it is processed. Inquiring a
    number that must never be read fails the test with an AssertionError.

    Answers wait in ``pending``, oldest first, until they are read, like data in the USB IN
    endpoint: a read that stops at ``until`` or ``size`` takes the oldest one, a read without
    either (until the printer is quiet) takes all of them.
    """

    def __init__(
        self,
        values: dict[str, str],
        status: bytes | None = SAMPLE_STATUS,
        wpa3_answer: bytes | None = None,
        gone_after_writes: int | None = None,
        on_write: Callable[[bytes], None] | None = None,
    ) -> None:
        self.values = dict(values)
        self.status = status
        self.wpa3_answer = wpa3_answer
        self.gone_after_writes = gone_after_writes
        self.on_write = on_write
        self.jobs: list[bytes] = []
        self.restarts = 0
        self.closed = False
        self.reads: list[dict] = []  # keyword arguments of every read call
        self.pending: list[bytes] = []

    def write(self, data: bytes) -> None:
        """Receive one job: record it, then process it and prepare the answer."""
        if self.gone_after_writes is not None and len(self.jobs) >= self.gone_after_writes:
            raise DeviceGone("fake printer is gone")
        self.jobs.append(data)
        if self.on_write is not None:
            self.on_write(data)
        if answer := self._process(data):
            self.pending.append(answer)

    def read(
        self,
        timeout_s: float = 2.0,
        quiet_s: float = 0.8,
        until: bytes | None = None,
        size: int | None = None,
    ) -> bytes:
        """Return the oldest waiting answer, or all of them for a read until quiet.

        The stop conditions are recorded; the timeouts are ignored.
        """
        self.reads.append({"until": until, "size": size})
        if until is None and size is None:
            answer, self.pending = b"".join(self.pending), []
            return answer
        return self.pending.pop(0) if self.pending else b""

    def close(self) -> None:
        """Mark the connection as closed."""
        self.closed = True

    def _process(self, data: bytes) -> bytes:
        """Act on one job and return the answer bytes."""
        if data == binary.STATUS_REQUEST:
            return self.status or b""
        if data == binary.WPA3_QUERY:
            return self.wpa3_answer or b""
        if data == binary.RESTART:
            self.restarts += 1
            return b""
        text = data.decode("latin-1")
        if "@PJL INQUIRE OBJBRNET" in text:
            return self._answer_inquiry(text)
        self._store_assignments(text)
        return b""

    def _answer_inquiry(self, text: str) -> bytes:
        """Answer an inquiry with one line per part of each inquired value."""
        numbers = _INQUIRED.findall(text)
        assert numbers, "inquiry without a setting number"
        lines = ""
        for number in numbers:
            assert number not in fields.FORBIDDEN_NUMBERS, f"forbidden number {number} inquired"
            lines += "".join(f'"{number}:{part}"\r\n' for part in self._parts(number))
        return f"@PJL INQUIRE OBJBRNET\r\n{lines}\x0c".encode("latin-1")

    def _parts(self, number: str) -> list[str]:
        """The stored value as lines, split like the field's codec splits it."""
        stored = self.values.get(number)
        if stored is None:
            return []
        return split_parts(stored, _chunk_bytes(number))

    def _store_assignments(self, text: str) -> None:
        """Store every assigned value; the parts of a multi-line value are joined."""
        parts: dict[str, list[str]] = {}
        for number, part in _ASSIGNMENT.findall(text):
            parts.setdefault(number, []).append(part)
        for number, number_parts in parts.items():
            self.values[number] = join_parts(number_parts)


# ---------------------------------------------------------------------------------------------
# ScriptedPrompter: a Prompter that answers from a list.
# ---------------------------------------------------------------------------------------------

KEEP = object()  # answer meaning "just press Enter": the default is returned


@dataclass(frozen=True)
class Call:
    """One question the wizard asked."""

    kind: str
    message: str
    choices: tuple[tuple[str, str], ...] = ()
    default: object = None
    validate: Callable[[str], str | None] | None = None


class ScriptedPrompter(Prompter):
    """Answer questions in order; record every question in ``calls``.

    An answer of ``KEEP`` returns the default. Text answers must pass the question's own
    validation, and select answers must be one of the offered values; otherwise the test fails.
    """

    def __init__(self, answers: list) -> None:
        self._answers = list(answers)
        self.calls: list[Call] = []

    def _next(self, call: Call):
        self.calls.append(call)
        assert self._answers, f"unexpected question: {call.message}"
        answer = self._answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer  # lets a script simulate Ctrl+C
        return answer

    def select(self, message, choices, default=None):
        """Return the scripted value; it must be one of the offered values."""
        answer = self._next(Call("select", message, tuple(choices), default))
        if answer is KEEP:
            return default
        assert answer in [value for value, _ in choices], f"not offered: {answer}"
        return answer

    def text(self, message, default="", validate=None):
        """Return the scripted text; it must pass the validation."""
        answer = self._next(Call("text", message, (), default, validate))
        if answer is KEEP:
            answer = default
        if validate is not None:
            assert validate(answer) is None, f"scripted answer rejected: {validate(answer)}"
        return answer

    def password(self, message):
        """Return the scripted password as a Secret."""
        answer = self._next(Call("password", message))
        return answer if isinstance(answer, Secret) else Secret(answer)

    def confirm(self, message, default=False):
        """Return the scripted truth value."""
        answer = self._next(Call("confirm", message, (), default))
        return default if answer is KEEP else answer

    @property
    def exhausted(self) -> bool:
        """Whether every scripted answer was used."""
        return not self._answers
