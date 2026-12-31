"""Tests for renaming an entry of a Named Collection on request of the Config Editor.

They go through ``handle_validate_and_write``, as a request does, and look at
the text of the file, because comments and layout must survive.
"""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from mimirheim_shared.config_service import (
    RemovedSetting,
    RenamedEntry,
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    build_descriptor,
    handle_validate_and_write,
)
from mimirheim_shared.formspec import FieldSpec, FormSpec
from pydantic import BaseModel, ConfigDict


class _Zone(BaseModel):
    model_config = ConfigDict(extra="forbid")

    area: float = 1.0
    note: str | None = None


class _Device(BaseModel):
    model_config = ConfigDict(extra="forbid")

    power: float
    topic: str | None = None
    zones: dict[str, _Zone] = {}


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "house"
    devices: dict[str, _Device] = {}


_FILE = """\
# Head of the file
name: house
devices:
  # South
  roof:
    power: 5.0
    topic: roof/topic  # of the roof
  # Behind the house
  shed:  # wooden
    # Measured
    power: 2.0  # small
    zones:
      left:
        area: 3.0
        note: dry  # mostly
# The end
"""


@pytest.fixture
def path(tmp_path: Path) -> Path:
    file = tmp_path / "config.yaml"
    file.write_text(_FILE)
    return file


def _save(
    path: Path,
    devices: dict[str, Any],
    renamed: dict[str, str | None],
    removed: dict[str, Any] | None = None,
) -> ValidateAndWriteResult:
    """Save the complete set of devices. ``renamed`` has the old name for each path."""
    request = ValidateAndWriteRequest(
        request_id="r",
        values={"devices": devices},
        renamed=[RenamedEntry(path=name.split("."), was=was) for name, was in renamed.items()],
        remove=[RemovedSetting(path=name.split("."), shown=shown) for name, shown in (removed or {}).items()],
    )
    answer = handle_validate_and_write(request.model_dump_json().encode(), path, _Config)
    return ValidateAndWriteResult.model_validate_json(answer)


def _devices(path: Path) -> Any:
    return yaml.safe_load(path.read_text())["devices"]


def test_a_renamed_entry_keeps_its_settings_and_comments(path: Path) -> None:
    result = _save(path, {"roof": {"power": 5}, "barn": {"power": 2}}, {"devices.barn": "shed"})

    assert result.success
    assert path.read_text() == _FILE.replace("shed:", "barn:")


def test_an_entry_with_the_name_of_a_removed_one_gets_none_of_its_settings(path: Path) -> None:
    assert _save(path, {"roof": {"power": 2}}, {"devices.roof": "shed"}).success

    own = _FILE[_FILE.index("  # Behind") :].replace("shed:", "roof:")
    assert path.read_text() == "# Head of the file\nname: house\ndevices:\n  # South\n" + own


def test_a_new_entry_with_the_name_of_a_removed_one_gets_none_of_its_settings(path: Path) -> None:
    assert _save(path, {"roof": {"power": 9}, "shed": {"power": 2}}, {"devices.roof": None}).success

    assert _devices(path)["roof"] == {"power": 9.0}
    assert "of the roof" not in path.read_text()
    assert _FILE[_FILE.index("  shed:") : _FILE.index("# The end")] in path.read_text()


def test_a_new_entry_that_replaces_the_only_one_is_written_in_the_normal_layout(path: Path) -> None:
    path.write_text("devices:\n  roof:\n    power: 1.0\n    topic: x\n")
    assert _save(path, {"roof": {"power": 9}}, {"devices.roof": None}).success
    assert path.read_text() == "devices:\n  roof:\n    power: 9.0\n"


def test_two_entries_can_swap_names(path: Path) -> None:
    result = _save(
        path,
        {"shed": {"power": 5}, "roof": {"power": 2}},
        {"devices.shed": "roof", "devices.roof": "shed"},
    )

    assert result.success
    swapped = _FILE.replace("  roof:", "  x:").replace("  shed:", "  roof:").replace("  x:", "  shed:")
    assert path.read_text() == swapped


def test_a_name_can_move_on_while_a_new_entry_takes_it(path: Path) -> None:
    result = _save(
        path,
        {"roof": {"power": 2}, "shed": {"power": 7}},
        {"devices.roof": "shed", "devices.shed": None},
    )

    assert result.success
    assert _devices(path) == {
        "roof": {"power": 2.0, "zones": {"left": {"area": 3.0, "note": "dry"}}},
        "shed": {"power": 7.0},
    }


def test_an_entry_in_a_renamed_entry_can_be_renamed(path: Path) -> None:
    result = _save(
        path,
        {"roof": {"power": 5}, "barn": {"power": 2, "zones": {"right": {"area": 3}}}},
        {"devices.barn.zones.right": "left", "devices.barn": "shed"},
    )

    assert result.success
    assert path.read_text() == _FILE.replace("shed:", "barn:").replace("left:", "right:")


def test_a_setting_of_a_renamed_entry_can_be_removed(path: Path) -> None:
    """Its path has the new name. The value to compare is that of the entry itself."""
    path.write_text(_FILE.replace("    zones:", "    topic: shed/topic\n    zones:"))

    result = _save(
        path, {"roof": {"power": 2}}, {"devices.roof": "shed"}, removed={"devices.roof.topic": "shed/topic"}
    )

    assert result.errors == []
    assert "topic" not in path.read_text()
    assert "note: dry" in path.read_text()


@pytest.mark.parametrize("name", ["on", "1", "a: b", "a, b", "#x", 'say "x"', "dépôt", "with space", "-"])
def test_a_name_that_needs_quotes(path: Path, name: str) -> None:
    result = _save(path, {"roof": {"power": 5}}, {})
    path.write_text(_FILE)
    request = ValidateAndWriteRequest(
        request_id="r",
        values={"devices": {"roof": {"power": 5}, name: {"power": 2}}},
        renamed=[RenamedEntry(path=["devices", name], was="shed")],
    )

    answer = handle_validate_and_write(request.model_dump_json().encode(), path, _Config)

    result = ValidateAndWriteResult.model_validate_json(answer)
    assert result.success, result.errors
    assert _devices(path)[name]["zones"] == {"left": {"area": 3.0, "note": "dry"}}
    assert "# wooden" in path.read_text()


def test_entries_on_one_line(path: Path) -> None:
    path.write_text("devices: {roof: {power: 1, topic: r}, shed: {power: 2, topic: s}}\n")
    assert _save(path, {"roof": {"power": 2}}, {"devices.roof": "shed"}).success
    assert _devices(path) == {"roof": {"power": 2.0, "topic": "s"}}


@pytest.mark.parametrize(
    "text",
    [
        # Both entries are the same text.
        "devices:\n  roof: &r\n    power: 1.0\n  shed: *r\n",
        # The entry gets a setting from the one that goes.
        "devices:\n  roof: &r\n    power: 1.0\n  shed:\n    <<: *r\n    topic: x\n",
    ],
)
def test_entries_that_are_linked_are_refused(path: Path, text: str) -> None:
    path.write_text(text)

    result = _save(path, {"roof": {"power": 2}}, {"devices.roof": "shed"})

    assert not result.success
    assert "devices.roof" in result.errors[0]
    assert "by hand" in result.errors[0]
    assert path.read_text() == text


@pytest.mark.parametrize("was", ["gone", "devices"])
def test_an_entry_that_is_no_longer_in_the_file_is_refused(path: Path, was: str) -> None:
    result = _save(path, {"roof": {"power": 5}, "barn": {"power": 2}}, {"devices.barn": was})

    assert not result.success
    assert f"devices.barn: The file no longer has the entry {was}" in result.errors[0]
    assert path.read_text() == _FILE


@pytest.mark.parametrize(
    ("devices", "renamed"),
    [
        # Two entries that were the same one.
        ({"a": {"power": 1}, "b": {"power": 1}}, {"devices.a": "shed", "devices.b": "shed"}),
        # A new name without an entry would remove the old entry.
        ({"roof": {"power": 5}}, {"devices.barn": "shed"}),
        # The entry is there under both names.
        ({"shed": {"power": 5}, "barn": {"power": 5}}, {"devices.barn": "shed"}),
    ],
)
def test_a_request_that_contradicts_itself_is_refused(
    path: Path, devices: dict[str, Any], renamed: dict[str, str | None]
) -> None:
    result = _save(path, devices, renamed)
    assert not result.success
    assert path.read_text() == _FILE


def test_a_request_that_does_not_validate_changes_nothing(path: Path) -> None:
    assert not _save(path, {"roof": {"power": "much"}}, {"devices.roof": "shed"}).success
    assert path.read_text() == _FILE


def test_removing_an_entry_keeps_the_comments_of_the_others(path: Path) -> None:
    assert _save(path, {"shed": {"power": 2}}, {}).success
    assert "  # Behind the house\n  shed:  # wooden\n    # Measured\n" in path.read_text()
    assert "of the roof" not in path.read_text()


def test_removing_a_linked_entry_still_works(path: Path) -> None:
    path.write_text("devices:\n  roof: &r\n    power: 1.0\n  shed: *r\n")
    assert _save(path, {"shed": {"power": 1}}, {}).success
    assert _devices(path) == {"shed": {"power": 1.0}}


def test_a_request_without_renames_is_the_same_as_before() -> None:
    """An older program refuses a message with a field that it does not know."""
    payload = ValidateAndWriteRequest(request_id="r", values={}).model_dump_json()
    assert json.loads(payload) == {"request_id": "r", "values": {}}


def test_an_older_editor_removes_and_adds_as_before(path: Path) -> None:
    """It does not say that the entry is the same one."""
    assert _save(path, {"roof": {"power": 5}, "barn": {"power": 2}}, {}).success
    assert _devices(path)["barn"] == {"power": 2.0}


def test_the_descriptor_says_that_the_program_can_rename_entries() -> None:
    form_spec = FormSpec(fields={"name": FieldSpec(label="Name", description="Name.")})
    descriptor = build_descriptor("owner", "Owner", _Config, form_spec)
    assert descriptor.json_schema["can_rename_entries"] is True
