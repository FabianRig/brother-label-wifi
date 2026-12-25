"""Tests for snapshots, backups, export and diff."""

import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

from brother_label_wifi import __version__
from brother_label_wifi.snapshot import (
    FORMAT_VERSION,
    Change,
    Snapshot,
    SnapshotError,
    backup_dir,
    diff,
    export_snapshot,
    from_json,
    parse_backup_name,
    recent_backups,
    save_backup,
    to_json,
)

TAKEN = datetime(2026, 12, 24, 10, 30, 5, tzinfo=UTC)


def make(**overrides: object) -> Snapshot:
    """A valid snapshot with a few settings."""
    data: dict = {
        "model": "PT-P750W",
        "serial": "ABC123",
        "taken_at": TAKEN,
        "settings": {
            "wifi.ssid": "Home",
            "wifi.security": "wpa2-psk",
            "ipv4.address": "192.168.1.5",
        },
        "info": {"info.mac": "00:11:22:33:44:55"},
    }
    data.update(overrides)
    return Snapshot(**data)


def doc(**overrides: object) -> str:
    """A valid JSON document, with top-level keys replaced by ``overrides``."""
    data = json.loads(to_json(make()))
    data.update(overrides)
    return json.dumps(data)


def test_roundtrip() -> None:
    snap = make(settings={"wifi.ssid": None, "ipv6.enabled": True, "wifi.security": "unknown:7"})
    text = to_json(snap)
    assert from_json(text) == snap
    data = json.loads(text)
    assert data["format"] == FORMAT_VERSION
    assert data["tool"] == f"brother-label-wifi {__version__}"
    assert data["taken_at"] == TAKEN.isoformat()


def test_backup_never_overwrites(tmp_path: Path) -> None:
    first = save_backup(make(), tmp_path)
    second = save_backup(make(), tmp_path)
    third = save_backup(make(), tmp_path)
    assert len({first, second, third}) == 3
    assert second.name.endswith("-2.json")
    assert third.name.endswith("-3.json")
    assert first.read_text() == second.read_text()


def test_backup_name_uses_local_time_and_clean_model(tmp_path: Path) -> None:
    path = save_backup(make(model="PT-P 750W!/"), tmp_path)
    local = TAKEN.astimezone()
    assert path.name == local.strftime("%Y-%m-%d_%H%M%S") + "_PT-P750W.json"


def test_backup_permissions(tmp_path: Path) -> None:
    path = save_backup(make(), tmp_path / "a" / "b")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_export_permissions_and_overwrite(tmp_path: Path) -> None:
    target = tmp_path / "out.json"
    export_snapshot(make(), target)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        export_snapshot(make(model="X"), target)
    export_snapshot(make(model="X"), target, overwrite=True)
    assert from_json(target.read_text()).model == "X"


def test_rejects_newer_format() -> None:
    with pytest.raises(SnapshotError, match="format"):
        from_json(doc(format=2))


def test_rejects_missing_format() -> None:
    data = json.loads(doc())
    del data["format"]
    with pytest.raises(SnapshotError, match="format"):
        from_json(json.dumps(data))


@pytest.mark.parametrize("key", ["wifi.password", "hotspot.KEY", "Passwort.password"])
def test_rejects_password_key(key: str) -> None:
    with pytest.raises(SnapshotError, match="never contain secrets"):
        from_json(doc(settings={key: "x"}))
    with pytest.raises(SnapshotError, match="never contain secrets"):
        from_json(doc(info={key: "x"}))


def test_rejects_unknown_key() -> None:
    with pytest.raises(SnapshotError, match="bogus.setting"):
        from_json(doc(settings={"bogus.setting": "1"}))
    with pytest.raises(SnapshotError, match="info.nope"):
        from_json(doc(info={"info.nope": "1"}))


def test_rejects_key_of_wrong_group() -> None:
    with pytest.raises(SnapshotError, match="info.mac"):
        from_json(doc(settings={"info.mac": "x"}))


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("settings", "wifi.ssid", ""),  # a factory-fresh printer has no network name
        ("settings", "node_name", "BRW_LABEL"),  # other models allow more characters
        ("settings", "node_name", "BRW-A-VERY-LONG-NAME"),
        ("settings", "ipv4.address", "999.1.1.1"),
        ("info", "info.channel", "Kanal \u00fc"),  # read-only information is never written
    ],
)
def test_loading_checks_types_not_write_rules(section: str, key: str, value: str) -> None:
    snap = from_json(doc(**{section: {key: value}}))
    assert getattr(snap, section)[key] == value


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("settings", "wifi.ssid", True),
        ("settings", "ipv6.enabled", "yes"),
        ("settings", "ipv6.enabled", 1),
        ("info", "info.mac", 5),
    ],
)
def test_rejects_values_of_the_wrong_type(section: str, key: str, value: object) -> None:
    with pytest.raises(SnapshotError, match=key):
        from_json(doc(**{section: {key: value}}))


def test_accepts_unknown_code_text() -> None:
    snap = from_json(doc(settings={"ipv4.method": "unknown:9"}))
    assert snap.settings["ipv4.method"] == "unknown:9"


def test_rejects_bad_security() -> None:
    with pytest.raises(SnapshotError, match="wifi.security"):
        from_json(doc(settings={"wifi.security": "wep-ish"}))


def test_rejects_non_json() -> None:
    with pytest.raises(SnapshotError, match="JSON"):
        from_json("not json {")
    with pytest.raises(SnapshotError):
        from_json("[1, 2]")


def test_rejects_naive_timestamp() -> None:
    with pytest.raises(SnapshotError, match="taken_at"):
        from_json(doc(taken_at="2026-12-24T10:30:05"))


def test_rejects_missing_or_bad_fields() -> None:
    data = json.loads(doc())
    del data["model"]
    with pytest.raises(SnapshotError, match="model"):
        from_json(json.dumps(data))
    with pytest.raises(SnapshotError, match="taken_at"):
        from_json(doc(taken_at="yesterday"))


def test_diff_only_changes_in_field_order() -> None:
    current = {"ipv4.address": "192.168.1.5", "wifi.ssid": "Old", "node_name": "same"}
    target = {
        "node_name": "same",
        "ipv4.address": "192.168.1.9",
        "wifi.security": "wpa2-psk",
        "wifi.ssid": "New",
        "ipv4.gateway": None,
    }
    changes = diff(current, target)
    assert [c.key for c in changes] == ["wifi.ssid", "wifi.security", "ipv4.address"]
    assert changes[0] == Change("wifi.ssid", "Network name (SSID)", "Old", "New")
    assert changes[1] == Change("wifi.security", "Security", None, "wpa2-psk")


def test_diff_does_not_mutate() -> None:
    current = {"wifi.ssid": "a"}
    target = {"wifi.ssid": "b"}
    diff(current, target)
    assert current == {"wifi.ssid": "a"} and target == {"wifi.ssid": "b"}


def test_xdg_state_home_respected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert backup_dir() == tmp_path / "brother-label-wifi"
    monkeypatch.delenv("XDG_STATE_HOME")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert backup_dir() == tmp_path / ".local" / "state" / "brother-label-wifi"


def test_default_directory_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    path = save_backup(make())
    assert path.parent == tmp_path / "brother-label-wifi"
    assert os.path.exists(path)


@pytest.mark.parametrize("value", [5, ["a"], {"a": 1}])
def test_rejects_non_string_values(value: object) -> None:
    with pytest.raises(SnapshotError, match="wifi.ssid"):
        from_json(doc(settings={"wifi.ssid": value}))


@pytest.mark.parametrize("version", [True, 0, -1, "1", 1.5])
def test_rejects_bad_format_values(version: object) -> None:
    with pytest.raises(SnapshotError, match="format"):
        from_json(doc(format=version))


def test_rejects_unknown_top_level_key() -> None:
    with pytest.raises(SnapshotError, match="extra"):
        from_json(doc(extra=1))


def test_no_file_left_if_serialization_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def boom(_: Snapshot) -> str:
        raise TypeError("boom")

    monkeypatch.setattr("brother_label_wifi.snapshot.to_json", boom)
    with pytest.raises(TypeError):
        save_backup(make(), tmp_path)
    with pytest.raises(TypeError):
        export_snapshot(make(), tmp_path / "out.json", overwrite=True)
    assert list(tmp_path.iterdir()) == []


def test_failed_serialization_leaves_existing_export_intact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "out.json"
    export_snapshot(make(), target)
    before = target.read_bytes()

    def boom(_: Snapshot) -> str:
        raise TypeError("boom")

    monkeypatch.setattr("brother_label_wifi.snapshot.to_json", boom)
    with pytest.raises(TypeError):
        export_snapshot(make(), target, overwrite=True)
    assert target.read_bytes() == before


def test_export_is_written_as_utf_8(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("brother_label_wifi.snapshot.to_json", lambda _: "Müller\n")
    monkeypatch.setattr("locale.getencoding", lambda: "ascii")
    monkeypatch.setattr("locale.getpreferredencoding", lambda *_: "ascii")
    target = tmp_path / "out.json"
    export_snapshot(make(), target)
    assert target.read_bytes().decode("utf-8") == "Müller\n"


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        doc(format="x"),
        doc(format=99),
        doc(extra=1),
        doc(settings=5),
        doc(settings={"wifi.password": "x"}),
        doc(settings={"bogus": "x"}),
        doc(settings={"ipv4.address": 5}),
        doc(taken_at=5),
        doc(taken_at="yesterday"),
        doc(taken_at="2026-12-24T10:00:00"),
        doc(model=None),
    ],
)
def test_error_messages_start_with_a_capital_letter(text: str) -> None:
    with pytest.raises(SnapshotError) as error:
        from_json(text)
    assert str(error.value)[0].isupper(), str(error.value)


@pytest.mark.parametrize("value", [5, None])
def test_missing_or_non_text_timestamp_is_reported_as_such(value) -> None:
    with pytest.raises(SnapshotError, match="missing or not text"):
        from_json(doc(taken_at=value))


def _touch(folder: Path, *names: str) -> None:
    """Create ``folder`` if needed and an empty JSON object file for each of ``names`` in it."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_text("{}")


def test_recent_backups_lists_model_newest_first(tmp_path: Path) -> None:
    _touch(
        tmp_path,
        "2026-12-25_081211_PT-P750W.json",
        "2026-12-25_081622_PT-P750W.json",
        "2026-12-25_081622_PT-P750W-2.json",
        "2026-12-25_090000_QL-820NWB.json",
        "2026-12-25_091500_PT-P750W.txt",
        "notes.txt",
    )
    (tmp_path / "2026-12-25_093000_PT-P750W.json").mkdir()  # a folder is no backup
    assert [path.name for path in recent_backups("PT-P750W", tmp_path)] == [
        "2026-12-25_081622_PT-P750W-2.json",
        "2026-12-25_081622_PT-P750W.json",
        "2026-12-25_081211_PT-P750W.json",
    ]


def test_recent_backups_of_a_missing_folder_is_empty(tmp_path: Path) -> None:
    assert recent_backups("PT-P750W", tmp_path / "nowhere") == []


def test_recent_backups_of_an_empty_folder_is_empty(tmp_path: Path) -> None:
    (tmp_path / "backups").mkdir()
    assert recent_backups("PT-P750W", tmp_path / "backups") == []


def test_recent_backups_skip_symbolic_links(tmp_path: Path) -> None:
    _touch(tmp_path / "elsewhere", "real.json")
    _touch(tmp_path / "backups", "2026-12-25_080000_PT-P750W.json")
    link = tmp_path / "backups" / "2026-12-25_090000_PT-P750W.json"
    link.symlink_to(tmp_path / "elsewhere" / "real.json")
    assert [path.name for path in recent_backups("PT-P750W", tmp_path / "backups")] == [
        "2026-12-25_080000_PT-P750W.json"
    ]


def test_recent_backups_keeps_only_the_newest(tmp_path: Path) -> None:
    _touch(tmp_path, *(f"2026-12-2{day}_080000_PT-P750W.json" for day in range(1, 8)))
    names = [path.name for path in recent_backups("PT-P750W", tmp_path, limit=5)]
    assert names == [f"2026-12-2{day}_080000_PT-P750W.json" for day in range(7, 2, -1)]


def test_recent_backups_tell_a_model_ending_in_digits_from_a_suffix(tmp_path: Path) -> None:
    _touch(
        tmp_path,
        "2026-12-25_080000_QL-820.json",
        "2026-12-25_080000_QL-820-2.json",
        "2026-12-25_080000_QL-8202.json",
    )
    names = [path.name for path in recent_backups("QL-820", tmp_path)]
    assert names == ["2026-12-25_080000_QL-820-2.json", "2026-12-25_080000_QL-820.json"]


def test_recent_backups_use_the_file_name_of_the_model(tmp_path: Path) -> None:
    _touch(tmp_path, "2026-12-25_080000_PTP750W.json")
    assert [path.name for path in recent_backups("PT P750W/", tmp_path)] == [
        "2026-12-25_080000_PTP750W.json"
    ]


def test_recent_backups_finds_what_save_backup_wrote(tmp_path: Path) -> None:
    first, second = save_backup(make(), tmp_path), save_backup(make(), tmp_path)
    assert recent_backups("PT-P750W", tmp_path) == [second, first]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("2026-12-25_081622_PT-P750W.json", (datetime(2026, 12, 25, 8, 16, 22), 1)),
        ("2026-12-25_081622_PT-P750W-3.json", (datetime(2026, 12, 25, 8, 16, 22), 3)),
        ("2026-13-25_081622_PT-P750W.json", None),  # no such month
        ("2026-12-25_081622_PT-P750W-10.json", (datetime(2026, 12, 25, 8, 16, 22), 10)),
        ("2026-12-25_081622_PT-P750W-.json", None),
        ("2026-12-25_081622_PT-P750W-1.json", None),  # the first backup has no number
        ("2026-12-25_081622_PT-P750W-0.json", None),
        ("2026-12-25_081622_PT-P750W-02.json", None),
        ("x2026-12-25_081622_PT-P750W.json", None),
    ],
)
def test_parse_backup_name(name: str, expected: tuple[datetime, int] | None) -> None:
    assert parse_backup_name(name, "PT-P750W") == expected
