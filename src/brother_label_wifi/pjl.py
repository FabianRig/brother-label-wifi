"""Build the byte jobs sent to the printer and extract values from its answers.

Pure functions, no I/O. Every job is wrapped in the universal exit language
command (``UEL``) so the printer treats it as one self-contained job.
"""

import re
from collections.abc import Sequence

from brother_label_wifi.secret import Secret

type Assignment = tuple[str, str | Secret]  # (setting number, one line of its value)

UEL = b"\x1b%-12345X"
END_OF_ANSWER = b"\x0c"  # form feed: the last byte of every answer to a query

_NUMBER = re.compile(r"[0-9]+(\.[0-9]+)*")
# Characters that would break out of the quoted value or the job: quote, any control
# character (including CR, LF and ESC, which starts the job-ending UEL) and non-ASCII.
_UNSAFE_PART = re.compile(r'["\x00-\x1f\x7f]|[^\x00-\x7f]')


def _check_number(number: str) -> str:
    """Return ``number`` if it is a setting number such as ``458877`` or ``458877.1``."""
    if not _NUMBER.fullmatch(number):
        raise ValueError("invalid setting number")
    return number


def _check_part(part: str) -> str:
    """Return ``part`` if it can sit inside a quoted value.

    The message never includes the part: it may be a chunk of a password.
    """
    if _UNSAFE_PART.search(part):
        raise ValueError("value part contains a quote, control or non-ASCII character")
    return part


def _job(*lines: str) -> bytes:
    """Wrap command lines in a job: UEL, bare ``@PJL`` line, commands, UEL."""
    body = "".join(f"{line}\r\n" for line in ("@PJL", *lines))
    return UEL + body.encode("ascii") + UEL


def inquire_job(number: str) -> bytes:
    """Build the job that asks the printer for the value of setting ``number``."""
    _check_number(number)
    return _job(f'@PJL DEFAULT OBJBRNET="{number}"', "@PJL INQUIRE OBJBRNET")


def write_job(assignments: Sequence[Assignment]) -> bytes:
    """Build one job that assigns each ``(number, part)`` pair, in the given order.

    A `Secret` part is revealed only here, while its line is built; no error shows a value.
    """
    if not assignments:
        raise ValueError("nothing to write")
    return _job(
        *(
            f'@PJL DEFAULT OBJBRNET="{_check_number(number)}:{_check_part(_plain(part))}"'
            for number, part in assignments
        )
    )


def _plain(part: str | Secret) -> str:
    """The text of a part; reveals a `Secret`."""
    return part.reveal() if isinstance(part, Secret) else part


def parse_inquire(number: str, response: bytes) -> list[str] | None:
    """Return all value parts the answer holds for exactly ``number``, in order.

    A part starts at a line start or an opening quote and runs up to the next
    quote or line break. ``None`` means the answer has no value for ``number``.
    """
    pattern = re.compile(rf'(?:^|")(?:{re.escape(number)}):([^"\r\n]*)', re.MULTILINE)
    parts = [match.group(1) for match in pattern.finditer(response.decode("latin-1"))]
    return parts or None
