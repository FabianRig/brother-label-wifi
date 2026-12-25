"""A value that never shows itself (the Wi-Fi password)."""

from typing import NoReturn


class Secret:
    """Hold a sensitive string; it is only readable through :meth:`reveal`.

    ``repr``, ``str`` and formatting give a fixed mask, equality works only against another
    ``Secret``, and pickling is refused so the value cannot leak into files by accident.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Return the wrapped value. Call only where it is sent to the device."""
        return self._value

    def __len__(self) -> int:
        return len(self._value)

    def __repr__(self) -> str:
        return "Secret(****)"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Secret):
            return NotImplemented
        return self._value == other._value

    def __hash__(self) -> int:
        return hash(self._value)

    def __reduce__(self) -> NoReturn:
        raise TypeError("Secret cannot be pickled")
