"""Tests for removing a setting from a configuration file on request of the Config Editor.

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
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    build_descriptor,
    handle_validate_and_write,
)
from mimirheim_shared.formspec import FieldSpec, FormSpec
from pydantic import BaseModel, ConfigDict


class _Device(BaseModel):
    model_config = ConfigDict(extra="forbid")

    power: float = 1.0
    topic: str | None = None


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str = "default/topic"
    password: str | None = None


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    section: _Section = _Section()
    spare: _Section | None = None
    devices: dict[str, _Device] = {}
    prices: list[str] = []
    note: str | None = None


_FILE = """\
# Head of the file
name: house  # required

# About the section
section:
  # Our own topic
  topic: own/topic  # end of line
  # The broker needs this
  password: hunter2

devices:
  # The one on the roof
  roof:
    topic: roof/topic
    # Measured
    power: 3.0
prices:
- a/b  # first
# between
- c/d
# About the note
note: hello
"""


@pytest.fixture
def path(tmp_path: Path) -> Path:
    file = tmp_path / "config.yaml"
    file.write_text(_FILE)
    return file


def _save(
    path: Path, removed: dict[str, Any], values: dict[str, Any] | None = None, **kwargs: Any
) -> ValidateAndWriteResult:
    request = ValidateAndWriteRequest(
        request_id="r",
        values=values or {},
        remove=[RemovedSetting(path=name.split("."), shown=shown) for name, shown in removed.items()],
    )
    payload = request.model_dump_json().encode()
    return ValidateAndWriteResult.model_validate_json(
        handle_validate_and_write(payload, path, _Config, **kwargs)
    )


def _without(*lines: str) -> str:
    text = _FILE
    for line in lines:
        assert line in text
        text = text.replace(line, "", 1)
    return text


@pytest.mark.parametrize(
    ("name", "shown", "lines"),
    [
        ("section.topic", "own/topic", ["  topic: own/topic  # end of line\n"]),
        ("section.password", "hunter2", ["  password: hunter2\n"]),
        ("devices.roof.topic", "roof/topic", ["    topic: roof/topic\n"]),
        ("prices", ["a/b", "c/d"], ["prices:\n- a/b  # first\n# between\n- c/d\n"]),
        ("note", "hello", ["note: hello\n"]),
    ],
)
def test_only_the_lines_of_the_setting_go(path: Path, name: str, shown: Any, lines: list[str]) -> None:
    assert _save(path, {name: shown}).success
    assert path.read_text() == _without(*lines)


def test_a_whole_collection_can_go(path: Path) -> None:
    assert _save(path, {"devices": {"roof": {"topic": "roof/topic", "power": 3.0}}}).success
    assert "devices" not in yaml.safe_load(path.read_text())
    assert "# About the note\nnote: hello" in path.read_text()


def test_a_section_stays_when_its_last_setting_goes(path: Path) -> None:
    """Without the braces the section would have no value, which is not valid."""
    path.write_text("name: house\nspare:  # keep me\n  # mine\n  topic: x\nnote: hello\n")

    assert _save(path, {"spare.topic": "x"}).success

    assert yaml.safe_load(path.read_text()) == {"name": "house", "spare": {}, "note": "hello"}
    assert "# keep me" in path.read_text()
    assert "# mine" in path.read_text()


def test_other_values_are_saved_in_the_same_request(path: Path) -> None:
    result = _save(path, {"section.topic": "own/topic"}, {"note": "bye", "section": {"password": "new"}})

    assert result.success
    settings = yaml.safe_load(path.read_text())
    assert settings["section"] == {"password": "new"}
    assert settings["note"] == "bye"


@pytest.mark.parametrize(
    ("text", "left"),
    [
        ("name: house\nsection: {topic: x, password: p}\n", {"password": "p"}),
        ("name: house\nsection: {topic: x}\n", {}),
        ("name: house\nsection:\n  topic: |\n    x\n  password: p\n", {"password": "p"}),
        ("name: &n x\nsection:\n  topic: *n\n  password: p\n", {"password": "p"}),
    ],
)
def test_other_ways_to_write_yaml(path: Path, text: str, left: dict[str, str]) -> None:
    path.write_text(text)
    shown = yaml.safe_load(text)["section"]["topic"]

    assert _save(path, {"section.topic": shown}).success
    assert yaml.safe_load(path.read_text())["section"] == left


@pytest.mark.parametrize(
    "text",
    [
        # The value is also that of another section.
        "name: house\nsection: &s\n  topic: x\n  password: p\nspare: *s\n",
        # The value comes from another section.
        "name: house\nspare: &s\n  topic: x\nsection:\n  <<: *s\n  password: p\n",
        # Another setting refers to the value.
        "name: house\nsection:\n  topic: &t x\n  # About the password\n  password: *t\n",
    ],
)
def test_a_setting_that_cannot_be_removed_cleanly_is_refused(path: Path, text: str) -> None:
    path.write_text(text)

    result = _save(path, {"section.topic": "x"}, {"note": "bye"})

    assert not result.success
    assert "section.topic" in result.errors[0]
    assert "by hand" in result.errors[0]
    assert path.read_text() == text


def test_a_setting_that_changed_since_the_page_was_opened_stays(path: Path) -> None:
    result = _save(path, {"section.password": "what the page showed"}, {"note": "bye"})

    assert not result.success
    assert "section.password" in result.errors[0]
    assert "hunter2" not in result.errors[0]
    assert "what the page showed" not in result.errors[0]
    assert path.read_text() == _FILE


@pytest.mark.parametrize(("in_file", "shown"), [("1", True), ("1", "1"), ("yes", 1)])
def test_values_of_different_types_are_different(path: Path, in_file: str, shown: Any) -> None:
    path.write_text(f"name: house\nnote: {in_file}\n")
    assert not _save(path, {"note": shown}).success


def test_a_date_is_compared_as_the_page_got_it(path: Path) -> None:
    path.write_text("name: house\nnote: 2026-01-01\n")
    assert _save(path, {"note": "2026-01-01"}).success
    assert yaml.safe_load(path.read_text()) == {"name": "house"}


@pytest.mark.parametrize("name", ["spare.topic", "spare", "devices.shed.topic", "name.deeper", "prices.0"])
def test_a_setting_that_is_not_in_the_file_changes_nothing(path: Path, name: str) -> None:
    assert _save(path, {name: "x"}).success
    assert path.read_text() == _FILE


def test_a_required_setting_cannot_go(path: Path) -> None:
    result = _save(path, {"name": "house"}, {"note": "bye"})

    assert not result.success
    assert result.errors == ["name: This setting is required, so it cannot be left out. Nothing was saved."]
    assert path.read_text() == _FILE


def test_a_required_section_cannot_go(path: Path) -> None:
    """Its switch is on the page if the section may be `null` but not absent."""

    class _Strict(_Config):
        spare: _Section | None

    text = _FILE + "spare:\n  password: zebra7kiwi\n"
    path.write_text(text)
    request = ValidateAndWriteRequest(
        request_id="r",
        values={},
        remove=[RemovedSetting(path=["spare"], shown={"password": "zebra7kiwi"})],
    )

    answer = handle_validate_and_write(request.model_dump_json().encode(), path, _Strict)

    errors = ValidateAndWriteResult.model_validate_json(answer).errors
    assert errors == ["spare: This setting is required, so it cannot be left out. Nothing was saved."]
    assert path.read_text() == text


def test_a_required_setting_from_the_environment_can_go(path: Path) -> None:
    assert _save(path, {"name": "house"}, apply_env_overrides=lambda raw: raw | {"name": "env"}).success
    assert "name:" not in path.read_text()


def test_a_request_that_sets_and_removes_the_same_setting_is_refused(path: Path) -> None:
    result = _save(path, {"note": "hello"}, {"note": "bye"})

    assert not result.success
    assert path.read_text() == _FILE


def test_a_request_without_removals_is_the_same_as_before() -> None:
    """An older program refuses a message with a field that it does not know."""
    payload = ValidateAndWriteRequest(request_id="r", values={}).model_dump_json()
    assert json.loads(payload) == {"request_id": "r", "values": {}}


def test_the_descriptor_says_that_the_program_can_remove_settings() -> None:
    form_spec = FormSpec(fields={"name": FieldSpec(label="Name", description="Name.")})
    descriptor = build_descriptor("owner", "Owner", _Config, form_spec)
    assert descriptor.json_schema["can_remove_settings"] is True
