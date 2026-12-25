"""Wait for the printer to join the network after a write, and ping it."""

import ipaddress
import math
import subprocess
import time
from collections.abc import Callable

from brother_label_wifi.printer import Printer
from brother_label_wifi.transport import TransportError


def _poll(printer: Printer) -> str | None:
    """The printer's IP if the radio is on and it has an address; None otherwise."""
    return printer.current_ip() if printer.radio_on() else None


class _Countdown:
    """Sleeps in slices of at most a second and reports the whole seconds left to a callback."""

    def __init__(
        self,
        total_s: float,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
        on_remaining: Callable[[int], None] | None,
    ) -> None:
        self._clock, self._sleep, self._on_remaining = clock, sleep, on_remaining
        self._end = clock() + total_s
        self._last: int | None = None
        self.report()

    @property
    def over(self) -> bool:
        """Whether the whole time is used up."""
        return self._clock() >= self._end

    def report(self) -> None:
        """Tell the seconds left (never negative), unless that is what was told last."""
        left = max(0, math.ceil(self._end - self._clock()))
        if self._on_remaining and left != self._last:
            self._on_remaining(left)
        self._last = left

    def sleep(self, seconds: float) -> None:
        """Sleep ``seconds``, but never past the end of the countdown, in slices of at most one
        second, reporting after each."""
        end = min(self._clock() + seconds, self._end)
        while (rest := end - self._clock()) > 0:
            self._sleep(min(rest, 1))
            self.report()


def wait_for_connection(
    printer: Printer,
    timeout_s: float = 30,
    settle_s: float = 10,
    interval_s: float = 3,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    on_tick: Callable[[str | None], None] | None = None,
    reopen: Callable[[], Printer | None] | None = None,
    on_remaining: Callable[[int], None] | None = None,
) -> str | None:
    """Wait ``settle_s``, then poll every ``interval_s`` for up to ``timeout_s``.

    Returns the IP address once the radio is on and the printer has one, else None.
    ``on_tick`` sees the result of every poll. A USB problem counts as "no answer yet", as
    the printer may be restarting; then ``reopen`` is asked for the printer again, and returns
    None while the device is not back. ``on_remaining`` gets the whole seconds left of the
    entire wait (settling included) at least once a second, ending with 0 if there was no address.
    """
    countdown = _Countdown(settle_s + timeout_s, clock, sleep, on_remaining)
    countdown.sleep(settle_s)
    while True:
        try:
            address = _poll(printer)
        except TransportError:
            address = None
            printer = (reopen() if reopen else None) or printer
        if on_tick:
            on_tick(address)
        if address is not None:
            return address
        if countdown.over:
            countdown.report()  # the last poll may have ended after the final slice
            return None
        countdown.sleep(interval_s)


def ping(ip: str, timeout_s: int = 2) -> bool:
    """Whether ``ip`` answers one ping within ``timeout_s`` seconds.

    Raises ValueError for anything but an IPv4 address; False if ``ping`` is not installed.
    """
    address = str(ipaddress.IPv4Address(ip))
    try:
        result = subprocess.run(
            ["ping", "-c", "1", "-W", str(timeout_s), address],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:  # ping is missing or not allowed to run
        return False
    return result.returncode == 0
