"""Tests that the programs read back the values that were saved, with the same types.

The programs read with PyYAML (YAML 1.1), and the file is written with ruamel.yaml
(YAML 1.2). The two do not agree about texts such as ``yes`` and ``1:30``.
"""

import random
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml
from mimirheim_shared import atomic_write
from mimirheim_shared.config_repair import replace_keeping_original
from mimirheim_shared.config_service import (
    RenamedEntry,
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    handle_validate_and_write,
)
from pydantic import BaseModel, ConfigDict

# Texts that YAML 1.1 or 1.2 reads as something else, or that need care in a layout.
_TEXTS = [
    "yes", "NO", "on", "off", "True", "1:30", "190:20:30", "1_000", "0o7", "012", "0x1F", "0b1",
    "1e5", "1E5", "1e-05", "1.5e+3", ".5", "+1", ".inf", ".NaN", "=", "<<", "~", "null", "",
    "2026-01-01", "2026-01-01 10:00:00", "a: b", "a #b", "- a", "?", "? a", "?a", ":a", "a?b",
    "http://host/?q=1", "a,b", "[a", "---", "...", " a", "a ", "a\nb", "a\n", "a \n b", "\t",
    "a\x85b", "\u2028", "\ufeff", "\x00", "\x7f", "'", '"', "it's", "!x", "&a", "*a", "%a", "@a",
]  # fmt: skip

# Texts without quotes in the files of users.
_PLAIN = ["abc", "a b", "a:b", "mimir/input/soc", "y", "/data/dumps", "192.168.1.10", "5 kW", "a,b", "caf\u00e9"]


class _Device(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = "x"
    names: list[str] = []
    limit: float = 1.0


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = "x"
    enabled: bool = True
    names: list[str] = []
    devices: dict[str, _Device] = {}


def _save(path: Path, before: str, values: dict[str, Any], renamed: list[RenamedEntry] | None = None) -> list[str]:
    path.write_text(before, encoding="utf-8")
    request = ValidateAndWriteRequest(request_id="1", values=values, renamed=renamed or [])
    payload = handle_validate_and_write(request.model_dump_json().encode(), path, _Config)
    return ValidateAndWriteResult.model_validate_json(payload).errors


@pytest.fixture
def file(tmp_path: Path) -> Path:
    return tmp_path / "config.yaml"


_LAYOUTS = {
    "new": "enabled: true\n",
    "plain": "password: abc\nnames:\n- abc\ndevices:\n  a:\n    name: abc\n",
    "quoted": "password: \"abc\"\nnames: ['abc']\ndevices: {a: {name: 'abc'}}\n",
    "anchored": "password: &p abc\nnames: [*p, *p]\ndevices: {a: {name: *p}}\n",
    "block": "password: |-\n  abc\nnames:\n- >-\n  abc\ndevices:\n  a:\n    name: |-\n      abc\n",
}


def _random_texts(count: int) -> list[str]:
    source = random.Random(111)
    pieces = [*"0123456789", *"+-.:_eExobynYN~=<?!&*#,[]{}|>'\"%@` \t\n\\/", "yes", "no", "on", "0x", "inf", "\x85", "\u00e9"]
    return ["".join(source.choices(pieces, k=source.randint(1, 6))) for _ in range(count)]


@pytest.mark.parametrize("before", _LAYOUTS.values(), ids=_LAYOUTS)
def test_every_text_is_read_back_as_the_same_text(file: Path, before: str) -> None:
    texts = [*_TEXTS, *_PLAIN, *_random_texts(100)]
    for start in range(0, len(texts), 5):
        group = texts[start : start + 5]
        for text in group[:1] if before != _LAYOUTS["new"] else group:
            values = {"password": text, "names": group, "devices": {"a": {"name": text, "names": group}}}
            assert _save(file, before, values) == [], ascii(text)
            settings = yaml.safe_load(file.read_text(encoding="utf-8"))
            settings.pop("enabled", None)
            assert settings == values


def test_every_name_of_an_entry_is_read_back_as_the_same_name(file: Path) -> None:
    for name in [*_TEXTS, *_PLAIN, *_random_texts(40)]:
        before = "devices:\n  a:\n    name: abc  # mine\n"
        assert _save(file, before, {"devices": {"a": {"name": "abc"}, name: {"name": "b"}}}) == []
        assert yaml.safe_load(file.read_text(encoding="utf-8"))["devices"][name] == {"name": "b"}

        renamed = [RenamedEntry(path=["devices", name], was="a")]
        assert _save(file, before, {"devices": {name: {"name": "abc"}}}, renamed) == []
        assert yaml.safe_load(file.read_text(encoding="utf-8")) == {"devices": {name: {"name": "abc"}}}
        assert "# mine" in file.read_text(encoding="utf-8")


def test_a_text_that_was_in_quotes_stays_as_it_was(file: Path) -> None:
    before = """\
password: "yes"  # not a boolean
names:
- 'on'
- "abc"
devices:
  'no':
    name: '1:30'
  0o7:
    name: 1e5  # a text for the programs
"""
    values = {
        "password": "yes",
        "names": ["on", "abc"],
        "devices": {"no": {"name": "1:30"}, "0o7": {"name": "1e5"}},
    }
    assert _save(file, before, values) == []
    assert file.read_text() == before


def test_a_text_that_needs_no_quotes_gets_none(file: Path) -> None:
    for text in _PLAIN:
        assert _save(file, "enabled: true\n", {"password": text}) == []
        assert file.read_text(encoding="utf-8") == f"enabled: true\npassword: {text}\n"


def test_a_setting_that_is_not_submitted_does_not_change(file: Path) -> None:
    # `yes` is True for the programs here. Quotes would make it a text.
    before = """\
enabled: yes  # always
devices:
  a:
    limit: 1:30
  b: {limit: 012}
  c:
    limit: 1_000.50
  d:
    limit: +1.50
  e: &e
    limit: 0x1F
  f: *e
"""
    assert _save(file, before, {"password": "on"}) == []
    assert file.read_text() == before + "password: 'on'\n"


@pytest.mark.parametrize(
    "number", [1e-05, 1.5e-07, 1e6, 1e16, 1e22, -1e-05, -0.0, float("inf"), float("-inf"), float("nan"), 10**30, None]
)
def test_a_number_is_read_back_as_the_same_number(file: Path, number: float | None) -> None:
    for before in ["a: 1\n", "a: 1\nb: 2.0\nlist: [1]\nsection:\n  x: 1e5\n"]:
        file.write_text(before)
        atomic_write.write_yaml_preserving_comments(file, {"b": number, "list": [number], "section": {"x": number}})
        settings = yaml.safe_load(file.read_text())
        for value in (settings["b"], *settings["list"], settings["section"]["x"]):
            assert repr(value) == repr(number)


_LINKED = """\
devices:
  a: &a
    name: abc
    limit: 5.0
  b:
    <<: *a
    name: def
  c: *a
"""


def test_a_file_with_linked_settings_can_be_saved(file: Path) -> None:
    device = {"name": "abc", "limit": 5.0}
    values = {"password": "yes", "devices": {"a": device, "b": {"name": "b", "limit": 7.0}, "c": device}}
    assert _save(file, _LINKED, values) == []
    assert yaml.safe_load(file.read_text()) == values
    assert "<<: *a" in file.read_text()


def test_a_save_that_would_change_another_setting_is_refused(file: Path) -> None:
    # `a` and `c` are one text in the file, so a change to `c` would change `a` as well.
    device = {"name": "abc", "limit": 5.0}
    errors = _save(file, _LINKED, {"devices": {"a": device, "b": {"name": "def"}, "c": {"name": "my-secret"}}})
    assert len(errors) == 1
    assert errors[0].startswith("devices.")
    assert "Nothing was saved." in errors[0]
    assert "my-secret" not in errors[0] and "abc" not in errors[0]
    assert file.read_text() == _LINKED
    assert list(file.parent.iterdir()) == [file]


def test_a_text_that_would_be_read_differently_is_not_saved(file: Path) -> None:
    # Whatever the cause: here the writer forgets the quotes.
    def forget_quotes(document: Any, round_trip: Any) -> str:
        return "password: yes\n"

    with patch.object(atomic_write, "dump_text", forget_quotes):
        errors = _save(file, "password: abc\n", {"password": "yes"})
        assert len(errors) == 1 and errors[0].startswith("password: ") and "yes" not in errors[0]
        assert file.read_text() == "password: abc\n"

        file.write_text("a: [\n")
        request = ValidateAndWriteRequest(
            request_id="1", values={"password": "yes"}, keep_invalid_file_as="config.yaml.invalid-1"
        )
        payload = handle_validate_and_write(request.model_dump_json().encode(), file, _Config)
        errors = ValidateAndWriteResult.model_validate_json(payload).errors
        assert len(errors) == 1 and errors[0].startswith("password: ")
        assert file.read_text() == "a: [\n"
        assert list(file.parent.iterdir()) == [file]


def test_a_new_file_for_an_invalid_one_is_read_back_too(file: Path) -> None:
    file.write_text("a: [\n")
    values = {"password": "yes", "names": ["1:30", "abc"]}
    replace_keeping_original(file, values, "old")
    assert file.read_text() == "password: 'yes'\nnames:\n- '1:30'\n- abc\n"
