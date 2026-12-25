"""A session with one printer: read settings, ask for capabilities, send jobs.

The session only talks to the printer through a `Transport`; it reads only setting numbers
from `fields.READABLE_NUMBERS`.
"""

import ipaddress
from collections.abc import Callable
from datetime import datetime

from brother_label_wifi import binary, fields, pjl
from brother_label_wifi.codecs import CodecError, Value, join_parts
from brother_label_wifi.models import KNOWN, ModelProfile, model_name, resolve_profile
from brother_label_wifi.pjl import Assignment
from brother_label_wifi.security import decode_security
from brother_label_wifi.snapshot import Snapshot
from brother_label_wifi.status import FRAME_LENGTH, parse_status
from brother_label_wifi.transport import DeviceInfo, Transport

_LINK_LOCAL = ipaddress.IPv4Network("169.254.0.0/16")
_SETTING_GROUPS = ("main", "extended", "internal")

ProgressCallback = Callable[[int, int], None]  # called with (values read so far, values to read)

_DISCARD_TIMEOUT_S = 0.2  # how long a discard waits when nothing is left
_DISCARD_QUIET_S = 0.1  # a leftover answer is over once the printer is quiet this long


def discard_pending(transport: Transport) -> None:
    """Drop an answer still waiting from an interrupted query, so the next one gets its own.

    Without it, every later query would read the answer before its own. It takes about
    0.2 s when nothing is waiting; USB problems are raised as for any read.
    """
    transport.read(timeout_s=_DISCARD_TIMEOUT_S, quiet_s=_DISCARD_QUIET_S)


def identify(transport: Transport, info: DeviceInfo) -> ModelProfile:
    """Find the profile of the connected printer.

    The status frame is always read. Only models not in `KNOWN` are also asked whether they
    support WPA3.
    """
    transport.write(binary.STATUS_REQUEST)
    status = parse_status(transport.read(size=FRAME_LENGTH))
    wpa3 = None
    if model_name(info.product) not in KNOWN:
        transport.write(binary.WPA3_QUERY)
        wpa3 = binary.wpa3_flag(transport.read(size=FRAME_LENGTH))
    return resolve_profile(info.product, status, wpa3)


class Printer:
    """One printer behind a transport, as described by its model profile."""

    def __init__(self, transport: Transport, profile: ModelProfile) -> None:
        self.transport = transport
        self.profile = profile

    def query(self, number: str) -> str | None:
        """Read one setting as joined text; None if the printer gave no value.

        Raises ValueError, before anything is sent, for numbers that must not be read.
        """
        if number not in fields.READABLE_NUMBERS:
            raise ValueError(f"setting {number} may not be read")
        self.transport.write(pjl.inquire_job(number))
        parts = pjl.parse_inquire(number, self.transport.read(until=pjl.END_OF_ANSWER))
        return join_parts(parts) if parts else None

    def settings_count(self) -> int:
        """How many values `read_settings` reads: the readable fields plus the security kind."""
        return len(_readable(_SETTING_GROUPS)) + 1

    def info_count(self) -> int:
        """How many values `read_info` reads."""
        return len(_readable(("info",)))

    def read_settings(self, on_progress: ProgressCallback | None = None) -> dict[str, Value]:
        """Read every setting of the main, extended and internal groups, plus the security kind."""
        total = self.settings_count()
        values = self._read_groups(_SETTING_GROUPS, on_progress, total)
        values["wifi.security"] = decode_security(self.profile.table, self.query(fields.AUTH))
        if on_progress:
            on_progress(total, total)
        return values

    def read_info(self, on_progress: ProgressCallback | None = None) -> dict[str, Value]:
        """Read the informational values (MAC address, channel, signal)."""
        return self._read_groups(("info",), on_progress)

    def supports_auth(self, code: int) -> bool | None:
        """Whether the printer supports authentication ``code``; None if it does not say."""
        return _capability(self.query(fields.auth_capability(code)))

    def send(
        self, assignments: list[Assignment], on_delivered: Callable[[], None] | None = None
    ) -> None:
        """Send all assignments as one job and discard the printer's answer.

        ``on_delivered`` is called once the whole job was written, before the answer is read.
        """
        self.transport.write(pjl.write_job(assignments))
        if on_delivered:
            on_delivered()
        self.transport.read()

    def current_ip(self) -> str | None:
        """The IPv4 address in use; None if there is none, or only a link-local or empty one."""
        address = self._read_field("ipv4.address")
        if not isinstance(address, str) or address == fields.UNSET_IP:
            return None
        if ipaddress.IPv4Address(address) in _LINK_LOCAL:
            return None
        return address

    def radio_on(self) -> bool | None:
        """Whether the Wi-Fi radio is on; None if the printer does not say."""
        return _capability(self.query(fields.RADIO))

    def restart(self) -> None:
        """Restart the printer."""
        self.transport.write(binary.RESTART)

    def _read_field(self, key: str) -> Value:
        """Read and decode one field; None for no answer or an undecodable one."""
        item = fields.field(key)
        raw = self.query(item.number)
        if raw is None:
            return None
        try:
            return item.codec.decode(raw)
        except CodecError:
            return None

    def _read_groups(
        self,
        groups: tuple[str, ...],
        on_progress: ProgressCallback | None = None,
        total: int | None = None,
    ) -> dict[str, Value]:
        """Read all readable fields of the given groups, reporting after each one."""
        items = _readable(groups)
        values: dict[str, Value] = {}
        for done, item in enumerate(items, start=1):
            values[item.key] = self._read_field(item.key)
            if on_progress:
                on_progress(done, total or len(items))
        return values


def take_snapshot(
    printer: Printer,
    info: DeviceInfo,
    profile: ModelProfile,
    on_progress: ProgressCallback | None = None,
) -> Snapshot:
    """Read all settings and information of the printer into a snapshot taken now.

    ``on_progress`` sees (done, total) over the whole snapshot after every value.
    """
    first, total = printer.settings_count(), printer.settings_count() + printer.info_count()
    settings = printer.read_settings(on_progress and (lambda done, _: on_progress(done, total)))
    shifted = on_progress and (lambda done, _: on_progress(first + done, total))
    return Snapshot(
        model=profile.name,
        serial=info.serial,
        taken_at=datetime.now().astimezone(),
        settings=settings,
        info=printer.read_info(shifted),
    )


def _readable(groups: tuple[str, ...]) -> list[fields.Field]:
    """The readable fields of the given groups."""
    return [item for item in fields.FIELDS if item.group in groups and item.readable]


def _capability(raw: str | None) -> bool | None:
    """Turn the printer's ``1``/``0`` into a bool; anything else is unknown."""
    return {"1": True, "0": False}.get(raw or "")
