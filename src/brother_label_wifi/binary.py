"""Binary printer commands: status request, restart and WPA3 query."""

STATUS_REQUEST = b"\x1b\x69\x53"  # asks for the 32-byte status frame
RESTART = b"\x1b\x69\x55\x78"  # restarts the printer
WPA3_QUERY = b"\x1b\x69\x46\x53"  # asks whether the printer supports WPA3

_WPA3_BYTE = 12  # index of the WPA3 capability flag in the query response


def wpa3_flag(response: bytes) -> bool | None:
    """Return whether the response to `WPA3_QUERY` reports WPA3 support, or None if too short."""
    if len(response) <= _WPA3_BYTE:
        return None
    return response[_WPA3_BYTE] != 0
