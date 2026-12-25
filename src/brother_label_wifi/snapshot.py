"""Snapshots of a printer's settings: JSON files, automatic backups and diffs.

A snapshot never contains a secret. Loading is strict, because a backup can be restored later:
an unexpected key or a value of the wrong type is rejected with a clear message.
"""

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from brother_label_wifi import __version__
from brother_label_wifi.codecs import Flag, Value
from brother_label_wifi.fields import FIELDS, field
from brother_label_wifi.security import Security

FORMAT_VERSION = 1

SECURITY_KEY = "wifi.security"  # kind of Wi-Fi security; derived from two codes, so not a Field
_SECURITY_LABEL = "Security"
_UNKNOWN = "unknown"  # prefix of a value the printer reported but this tool does not know
_SECRET_MARKERS = ("password", "key")  # parts of a key name that mark a secret
_STAMP_FORMAT = "%Y-%m-%d_%H%M%S"  # local time a backup was taken, as it starts its file name
_STAMP_PATTERN = r"[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9]{6}"  # what such a time looks like
_NUMBER_PATTERN = r"[2-9]|[1-9][0-9]+"  # a later backup in the same second: 2, 3, … (no zeros)

# Keys allowed in "settings": every non-secret field that is not read-only information.
_SETTING_KEYS = frozenset(
    f.key for f in FIELDS if f.group in ("main", "extended", "internal") and not f.secret
) | {SECURITY_KEY}
_INFO_KEYS = frozenset(f.key for f in FIELDS if f.group == "info")

# Keys in display and diff order (including info keys): wifi.security directly after wifi.ssid.
_TOP_LEVEL_KEYS = frozenset({"format", "tool", "model", "serial", "taken_at", "settings", "info"})
ORDERED_KEYS = tuple(
    key for f in FIELDS for key in ((f.key, SECURITY_KEY) if f.key == "wifi.ssid" else (f.key,))
)


class SnapshotError(ValueError):
    """A snapshot file is unusable. The message never contains a secret."""


@dataclass(frozen=True)
class Snapshot:
    """The settings and read-only information of one printer at one moment."""

    model: str
    serial: str | None
    taken_at: datetime  # timezone-aware
    settings: dict[str, Value]
    info: dict[str, Value]


@dataclass(frozen=True)
class Change:
    """One setting that differs between the current state and a target."""

    key: str
    label: str
    old: Value
    new: Value


def to_json(s: Snapshot) -> str:
    """Serialize a snapshot to sorted, indented JSON."""
    document = {
        "format": FORMAT_VERSION,
        "tool": f"brother-label-wifi {__version__}",
        "model": s.model,
        "serial": s.serial,
        "taken_at": s.taken_at.isoformat(),
        "settings": s.settings,
        "info": s.info,
    }
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def _check_keys(section: str, values: object, allowed: frozenset[str]) -> dict[str, Value]:
    """Return ``values`` as a dict if every key is allowed and not a secret."""
    if not isinstance(values, dict):
        raise SnapshotError(f'Section "{section}" must be an object')
    for key in values:
        if any(marker in key.lower() for marker in _SECRET_MARKERS):
            raise SnapshotError(f'Backup files never contain secrets (found "{key}")')
    for key in values:
        if key not in allowed:
            raise SnapshotError(f'Unknown key "{key}" in "{section}"')
    return values


def _value_error(key: str, value: object) -> str | None:
    """Return why ``value`` is not of the type the setting ``key`` holds, or None if it is.

    Only the type is checked: values read from a printer need not meet the rules for writing
    them (an empty network name, for instance). Whether a value can be written back is decided
    when it is restored.
    """
    if value is None or (isinstance(value, str) and value.startswith(_UNKNOWN)):
        return None
    if key == SECURITY_KEY:
        valid = isinstance(value, str) and value in {kind.value for kind in Security}
        return None if valid else "not a known security kind"
    if isinstance(field(key).codec, Flag):
        return None if isinstance(value, bool) else "must be on or off"
    return None if isinstance(value, str) else "value must be text"


def _check_values(values: dict[str, Value]) -> None:
    """Raise SnapshotError for the first value that does not fit its setting."""
    for key, value in values.items():
        if (message := _value_error(key, value)) is not None:
            raise SnapshotError(f'Invalid value for "{key}": {message}')


def _text(document: dict, name: str, *, optional: bool = False) -> str | None:
    """Return a string entry of the document; raise SnapshotError if it is missing or not text."""
    value = document.get(name)
    if isinstance(value, str) or (optional and value is None):
        return value
    raise SnapshotError(f'Field "{name}" is missing or not text')


def _timestamp(document: dict) -> datetime:
    """Return the timezone-aware ``taken_at`` of the document."""
    text = _text(document, "taken_at")
    try:
        taken_at = datetime.fromisoformat(str(text))
    except ValueError as error:
        raise SnapshotError('Field "taken_at" is not a valid timestamp') from error
    if taken_at.tzinfo is None:
        raise SnapshotError('Field "taken_at" must include a time zone')
    return taken_at


def from_json(text: str) -> Snapshot:
    """Parse and strictly validate a snapshot; raise SnapshotError if anything is off."""
    try:
        document = json.loads(text)
    except ValueError as error:
        raise SnapshotError("Not valid JSON") from error
    if not isinstance(document, dict):
        raise SnapshotError("Not a snapshot: expected a JSON object")
    version = document.get("format")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise SnapshotError('Field "format" is missing or not a positive integer')
    if version > FORMAT_VERSION:
        raise SnapshotError(
            f"Backup format {version} is newer than this tool understands ({FORMAT_VERSION})"
        )
    if extra := sorted(set(document) - _TOP_LEVEL_KEYS):
        raise SnapshotError(f'Unknown key "{extra[0]}" in the backup file')
    settings = _check_keys("settings", document.get("settings"), _SETTING_KEYS)
    info = _check_keys("info", document.get("info"), _INFO_KEYS)
    _check_values(settings)
    _check_values(info)
    return Snapshot(
        model=str(_text(document, "model")),
        serial=_text(document, "serial", optional=True),
        taken_at=_timestamp(document),
        settings=dict(settings),
        info=dict(info),
    )


def backup_dir() -> Path:
    """Directory for automatic backups, following the XDG state directory convention."""
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else Path.home() / ".local" / "state"
    return base / "brother-label-wifi"


def _make_private_dir(directory: Path) -> None:
    """Create ``directory`` and any missing parents, each with mode 0o700."""
    for missing in reversed([d for d in (directory, *directory.parents) if not d.exists()]):
        missing.mkdir(mode=0o700, exist_ok=True)


def _write_private(path: Path, text: str, flags: int) -> None:
    """Create ``path`` with mode 0o600 using ``flags`` and write ``text``; never leaks the fd."""
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_WRONLY | flags, 0o600), "w", encoding="utf-8"
    ) as handle:
        os.fchmod(handle.fileno(), 0o600)  # also tightens a pre-existing file
        handle.write(text)


def file_model_name(model: str) -> str:
    """The model name as it appears in file names: letters, digits and hyphens only."""
    return re.sub(r"[^A-Za-z0-9-]", "", model)


def save_backup(s: Snapshot, directory: Path | None = None) -> Path:
    """Write a backup that never replaces an existing file; return its path."""
    text = to_json(s)  # serialize first: a failure must not leave an empty file
    directory = directory if directory is not None else backup_dir()
    _make_private_dir(directory)
    stem = f"{s.taken_at.astimezone().strftime(_STAMP_FORMAT)}_{file_model_name(s.model)}"
    attempt = 1
    while True:
        name = f"{stem}.json" if attempt == 1 else f"{stem}-{attempt}.json"
        try:
            _write_private(directory / name, text, os.O_EXCL)
        except FileExistsError:
            attempt += 1
            continue
        return directory / name


def parse_backup_name(name: str, model: str) -> tuple[datetime, int] | None:
    """When the backup file ``name`` of ``model`` was taken, and its number among backups taken
    in the same second (1 for the first); None if ``name`` is no backup name of this model.

    The model is compared as a whole, so a model ending in "-<digits>" is not read as a number.
    """
    model_part = re.escape(file_model_name(model))
    pattern = rf"({_STAMP_PATTERN})_{model_part}(?:-({_NUMBER_PATTERN}))?\.json"
    if (match := re.fullmatch(pattern, name)) is None:
        return None
    try:
        taken = datetime.strptime(match[1], _STAMP_FORMAT)
    except ValueError:
        return None
    return taken, int(match[2] or 1)


def recent_backups(model: str, directory: Path | None = None, limit: int = 5) -> list[Path]:
    """The newest ``limit`` backup files of ``model`` in the backup folder, the newest first.

    Other files, folders and symbolic links are ignored; a missing folder has none.
    """
    directory = directory if directory is not None else backup_dir()
    try:
        entries = list(directory.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return []
    found = [
        (order, path)
        for path in entries
        if (order := parse_backup_name(path.name, model)) is not None
        and path.is_file()
        and not path.is_symlink()
    ]
    found.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in found[:limit]]


def export_snapshot(s: Snapshot, path: Path, overwrite: bool = False) -> None:
    """Write a snapshot to ``path`` (mode 0o600); FileExistsError if it exists and not overwrite."""
    text = to_json(s)  # serialize first: a failure must not truncate an existing file
    _write_private(path, text, os.O_TRUNC if overwrite else os.O_EXCL)


def key_label(key: str) -> str:
    """Short English label of a settings key, for display."""
    return _SECURITY_LABEL if key == SECURITY_KEY else field(key).label


def diff(current: dict[str, Value], target: dict[str, Value]) -> list[Change]:
    """Settings in ``target`` whose value differs from ``current``, in display order."""
    changes = []
    for key in ORDERED_KEYS:
        if key not in target:
            continue
        old = current.get(key)
        if old != target[key]:
            changes.append(Change(key, key_label(key), old, target[key]))
    return changes


class ExportError(Exception):
    """An export file could not be written for a reason other than already existing."""


def write_export(snapshot: Snapshot, file: Path, force: bool) -> None:
    """Write the export file; a failure other than "exists" names the file."""
    try:
        export_snapshot(snapshot, file, overwrite=force)
    except FileExistsError:
        raise
    except OSError as error:
        raise ExportError(f"Cannot write {file}: {error.strerror or error}") from error
