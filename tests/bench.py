"""A simulated printer in a fake sysfs, with the events around a write, for flow tests; also
the answers and runners the setup, restore and menu tests share."""

import re
import shutil
from pathlib import Path

import pytest
from fakes import KEEP, SAMPLE_VALUES, FakeClock, FakePrinter, ScriptedPrompter, make_sysfs
from rich.console import Console

from brother_label_wifi import binary, fields, session
from brother_label_wifi.transport import AccessDenied, DeviceGone, DeviceInfo, TransportError
from brother_label_wifi.ui import access, menu, writeflow
from brother_label_wifi.ui.extended import BACK, EXTENDED, NODE_NAME, REVIEW

P750W = {
    "name": "3-1",
    "vendor": "04f9",
    "product_id": "2062",
    "product": "PT-P750W",
    "bus": 3,
    "address": 5,
    "serial": "ABC123",
}
SECOND = P750W | {"name": "3-2", "address": 6, "serial": "XYZ789"}

IP_NUMBER = fields.field("ipv4.address").number
NODE_NUMBER = fields.field("node_name").number
IP_HEX = "C0-A8-01-32"  # 192.168.1.50
OFFLINE = SAMPLE_VALUES | {IP_NUMBER: "00-00-00-00"}
ONLINE = SAMPLE_VALUES | {IP_NUMBER: IP_HEX}
PASSWORD = "correct horse battery"
SEPARATOR = "\u2013"  # en dash used in the cancel and disconnect messages


NEVER = 10**9  # polls after which a vanished device would reappear: never


class Bench:
    """One or more printers in a fake sysfs, a transport factory and the events around a write.

    All fakes opened one after the other share the printer's stored values, like one device that
    is opened again after it was restarted.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        devices: list[dict] | None = None,
        values: dict[str, str] = OFFLINE,
        *,
        ip_on_apply: bool = True,
        ip_on_restart: bool = True,
        apply_error: BaseException | None = None,
        answer_error: TransportError | None = None,
        state_name: str = "state",
        gone_before_restart: bool = False,
        deny_reopen: bool = False,
        replug_after_polls: int | None = None,
        deny_initially: bool = False,
        node_name_error: BaseException | None = None,
    ) -> None:
        self.values = dict(values)
        self.ip_on_apply, self.ip_on_restart = ip_on_apply, ip_on_restart
        self.apply_error, self.answer_error = apply_error, answer_error
        self.gone_before_restart, self.deny_reopen = gone_before_restart, deny_reopen
        self.replug_after_polls = replug_after_polls
        self.deny_initially = deny_initially
        self.node_name_error = node_name_error  # raised before a node name job is written
        self.granted = False  # set by a test when access is granted
        self.fakes: list[FakePrinter] = []
        self.opened: list[DeviceInfo] = []
        self.backups_at_apply: list[list[Path]] = []
        self.lookups = 0
        self.root = make_sysfs(tmp_path, devices or [P750W])
        self.hidden = tmp_path / "hidden"
        self.state = tmp_path / state_name
        self.clock = FakeClock()
        monkeypatch.setenv("XDG_STATE_HOME", str(self.state))
        monkeypatch.setattr(session, "sysfs_root", self.root)
        monkeypatch.setattr(session, "transport_factory", self.open)
        monkeypatch.setattr(session, "find_printers", self.find)
        monkeypatch.setattr(writeflow, "clock", self.clock)
        monkeypatch.setattr(writeflow, "sleep", self.clock.sleep)
        monkeypatch.setattr(access, "clock", self.clock)
        monkeypatch.setattr(access, "sleep", self.clock.sleep)

    @property
    def current(self) -> FakePrinter:
        """The most recently opened fake."""
        return self.fakes[-1]

    @property
    def jobs(self) -> list[bytes]:
        """Every job sent to any of the fakes, in order."""
        return [job for fake in self.fakes for job in fake.jobs]

    def open(self, info: DeviceInfo) -> FakePrinter:
        """Transport factory: a new fake that continues from the stored values."""
        if self.fakes:
            self.values = self.current.values
        if not self.granted and (self.deny_initially or (self.fakes and self.deny_reopen)):
            raise AccessDenied(info)
        self.opened.append(info)
        fake = FakePrinter(self.values)
        fake.write = lambda data: self._write(fake, data)  # type: ignore[method-assign]
        self.fakes.append(fake)
        return fake

    def find(self, sysfs: Path):
        """Device lookup that brings a replugged device back after the wanted number of polls."""
        from brother_label_wifi.transport import find_printers

        if self.hidden.exists():
            self.lookups += 1
            if self.lookups >= (self.replug_after_polls or 0):
                self._replug()
        return find_printers(sysfs)

    def _write(self, fake: FakePrinter, data: bytes) -> None:
        """Forward a job to the fake, then play what the real printer does after it."""
        applying = f'"{fields.APPLY}:1"' in data.decode("latin-1")
        if applying:
            self.backups_at_apply.append(sorted(self.state.rglob("*.json")))
            if self.apply_error is not None:
                raise self.apply_error
        if self.node_name_error is not None and is_node_name_job(data):
            raise self.node_name_error
        if data == binary.RESTART and self.gone_before_restart:
            self._restart_fails(fake)
        FakePrinter.write(fake, data)
        if applying:
            fake.values[fields.RADIO] = "1"  # applying the settings switches the radio on again
            if self.ip_on_apply:
                fake.values[IP_NUMBER] = IP_HEX
            if self.answer_error is not None:
                self._answer_fails(fake, self.answer_error)
        if data == binary.RESTART:
            self._on_restart(fake)

    def _on_restart(self, fake: FakePrinter) -> None:
        if self.ip_on_restart:
            fake.values[IP_NUMBER] = IP_HEX
        if self.replug_after_polls is not None:
            self._vanish(fake)

    def _restart_fails(self, fake: FakePrinter) -> None:
        """The restart command cannot be sent, yet the printer restarts and may come back."""
        if self.ip_on_restart:
            fake.values[IP_NUMBER] = IP_HEX
        if self.replug_after_polls is not None:
            self._vanish(fake)
        raise DeviceGone("fake printer is gone")

    def _answer_fails(self, fake: FakePrinter, error: TransportError) -> None:
        """The answer to the job cannot be read; the device drops off the bus if it may return."""

        def failing(*args: object, **kwargs: object) -> bytes:
            raise error

        fake.read = failing  # type: ignore[method-assign]
        if self.replug_after_polls is not None:
            self._vanish(fake)

    def _vanish(self, fake: FakePrinter) -> None:
        """The device drops off the USB bus."""
        fake.gone_after_writes = len(fake.jobs)  # dead after this job
        self.hidden.mkdir()
        for entry in self.root.glob("3-1*"):
            shutil.move(entry, self.hidden / entry.name)

    def _replug(self) -> None:
        for entry in self.hidden.iterdir():
            shutil.move(entry, self.root / entry.name)
        self.hidden.rmdir()


def is_node_name_job(job: bytes) -> bool:
    """Whether ``job`` writes the node name and nothing else."""
    assignments = re.findall(r'OBJBRNET="([0-9.]+):', job.decode("latin-1"))
    return assignments == [NODE_NUMBER]


def job_kinds(bench: Bench) -> list[str]:
    """Each frame, node name job and restart sent to the printer, in order."""
    kinds = []
    for job in bench.jobs:
        if job == binary.RESTART:
            kinds.append("restart")
        elif f'"{fields.APPLY}:1"' in job.decode("latin-1"):
            kinds.append("frame")
        elif is_node_name_job(job):
            kinds.append("node name")
    return kinds


def with_node_name(answers: list, name: str = "NEWNAME") -> list:
    """The same answers, with a new node name set in Extended before the confirmation."""
    at = answers.index(REVIEW)
    return [*answers[:at], EXTENDED, NODE_NAME, name, BACK, *answers[at + 1 :]]


def change_ssid(*, then: list | None = None, name: str = "NewNet", password=PASSWORD) -> list:
    """Answers: new network name, keep security, password twice, keep IPv4, write, then more."""
    return [name, KEEP, password, password, KEEP, REVIEW, True, *(then or [])]


def interrupt_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ctrl+C while waiting for the printer after the write."""

    def interrupted(seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(writeflow, "sleep", interrupted)


MENU = "What do you want to do?"


def run_menu(prompter: ScriptedPrompter, *, styles: bool = False) -> tuple[int, str]:
    """Run the main menu with a recording console; return the exit code and what was printed."""
    console = Console(record=True, width=200)
    code = menu.run_menu(console, prompter, None)
    return code, console.export_text(styles=styles)


def menus(prompter: ScriptedPrompter) -> list:
    """Every time the main menu was shown."""
    return [call for call in prompter.calls if call.message == MENU]


def line_start(output: str, title: str) -> int:
    """Position of the line that starts with ``title``, whatever the rule's width."""
    found = re.search(rf"^{re.escape(title)}\b", output, re.M)
    assert found is not None, f"No line starts with {title!r}"
    return found.start()
