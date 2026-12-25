"""Making device-provided text safe to print."""

import re

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")  # incl. ESC, which would start terminal sequences


def safe(text: str) -> str:
    """Replace control characters in device-provided text so it cannot drive the terminal."""
    return _CONTROL.sub("\ufffd", text)
