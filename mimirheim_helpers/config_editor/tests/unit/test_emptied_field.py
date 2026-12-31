"""Tests for removing a setting by emptying its field on the owner page.

``_Browser`` sends the form as a browser does, so the hidden inputs, disabled
sections and numbers that a browser cannot show are part of the test. The fake
client passes every request to the real functions of a Config Owner, which
changes a real file. MQTT and JavaScript are left out.
"""

from __future__ import annotations

import html
import re
import urllib.parse
from collections.abc import Iterator, Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

import pytest
import yaml
from config_editor.registry import ConfigOwnerRegistry
from config_editor.server import ConfigEditorServer
from mimirheim_shared.config_service import (
    GetCurrentValuesRequest,
    GetCurrentValuesResult,
    RemovedSetting,
    RestartResponse,
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    build_descriptor,
    handle_get_current_values,
    handle_validate_and_write,
)
from mimirheim_shared.formspec import FieldSpec, FormSpec
from mimirheim_shared.visibility import Comparison, ComparisonOperator
from pydantic import BaseModel, ConfigDict


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str | None = None
    power: float | None = None


class _Quiet(BaseModel):
    """An entry that sends nothing if its only section is switched off."""

    model_config = ConfigDict(extra="forbid")

    extra: _Part | None = None


class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str
    password: str | None = None
    prefix: str = "mimir"
    limit: float | None = None
    mode: Literal["a", "b"] = "a"
    enabled: bool = True
    secret_note: str | None = None
    when_enabled: str | None = None
    section: _Part = _Part()
    spare: _Part | None = None
    devices: dict[str, _Part] = {}
    quiet: dict[str, _Quiet] = {}
    segments: list[_Part] = []
    prices: list[str] = []
    stages: list[float] = []


def _spec(**kwargs: Any) -> FieldSpec:
    return FieldSpec(label="Label", description="Text.", **kwargs)


_PART = FormSpec(fields={"topic": _spec(), "power": _spec()})
_FORM_SPEC = FormSpec(
    fields={name: _spec() for name in ("host", "password", "prefix", "limit", "mode", "enabled", "prices", "stages")}
    | {
        "secret_note": _spec(hidden=True),
        "when_enabled": _spec(
            visible_if=Comparison(field="enabled", operator=ComparisonOperator.EQ, value=True)
        ),
        "quiet": _spec(nested_form_spec=FormSpec(fields={"extra": _spec(nested_form_spec=_PART)})),
    }
    | {name: _spec(nested_form_spec=_PART) for name in ("section", "spare", "devices", "segments")}
)

_FILE = """\
# Mine
host: broker
password: hunter2  # changed in May
# About the prefix
prefix: own
limit: 5
mode: b
enabled: true
secret_note: not on the page
when_enabled: text
section:
  # Our topic
  topic: own/topic
  power: 2.5
spare:
  topic: spare/topic
devices:
  roof:
    topic: roof/topic
    power: 1.0
quiet:
  one: {}
segments:
- topic: seg
  power: 1.0
prices:
- a/b
- c/d
stages:
- 1.0
- 2.0
"""


class _Browser(HTMLParser):
    """The form of a page, as a browser would send it."""

    def __init__(self, page: str) -> None:
        super().__init__()
        self.form: dict[str, str] = {}
        self._in_form = False
        self._templates = 0
        self._fieldsets: list[bool] = []
        self._select: str | None = None
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._in_form = a["id"] == "owner-form"
        elif tag == "template":
            self._templates += 1
        elif tag == "fieldset":
            self._fieldsets.append("disabled" in a)
        elif not self._in_form or self._templates or any(self._fieldsets):
            return
        elif tag == "select":
            self._select = a["name"]
        elif tag == "option" and self._select and ("selected" in a or self._select not in self.form):
            self.form[self._select] = a["value"]
        elif tag == "input" and "name" in a and (a.get("type") != "checkbox" or "checked" in a):
            value = a.get("value", "")
            if a.get("type") == "number" and not re.fullmatch(r"-?\d*\.?\d+(e[-+]?\d+)?", value):
                value = ""
            self.form.setdefault(a["name"], value)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._in_form = False
        elif tag == "template":
            self._templates -= 1
        elif tag == "fieldset":
            self._fieldsets.pop()
        elif tag == "select":
            self._select = None

    def remove_entry(self, name: str) -> None:
        """Do what the Remove button does: everything in the entry goes."""
        self.form = {
            key: value for key, value in self.form.items() if f"{name}." not in f"{key}."
        }


class _DirectClient:
    """Answers as the Config Owner of one file, without a broker."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.silent = False

    def get_current_values(self, owner_id: str, timeout: float = 10.0) -> dict[str, Any]:
        request = GetCurrentValuesRequest(request_id="r").model_dump_json().encode()
        return GetCurrentValuesResult.model_validate_json(
            handle_get_current_values(request, self.path)
        ).values

    def submit_validate_and_write(
        self,
        owner_id: str,
        values: dict[str, Any],
        timeout: float = 10.0,
        keep_invalid_file_as: str | None = None,
        remove: Sequence[RemovedSetting] = (),
    ) -> ValidateAndWriteResult:
        if self.silent:
            raise TimeoutError
        request = ValidateAndWriteRequest(request_id="r", values=values, remove=list(remove))
        payload = request.model_dump_json().encode()
        return ValidateAndWriteResult.model_validate_json(
            handle_validate_and_write(payload, self.path, _Config)
        )

    def submit_restart_request(self, owner_id: str, timeout: float = 10.0) -> RestartResponse:
        return RestartResponse(request_id="r")


@pytest.fixture
def path(tmp_path: Path) -> Path:
    file = tmp_path / "config.yaml"
    file.write_text(_FILE)
    return file


@pytest.fixture
def client(path: Path) -> _DirectClient:
    return _DirectClient(path)


@pytest.fixture
def registry() -> ConfigOwnerRegistry:
    registry = ConfigOwnerRegistry()
    registry.update(build_descriptor("owner", "Owner", _Config, _FORM_SPEC))
    return registry


@pytest.fixture
def server(registry: ConfigOwnerRegistry, client: _DirectClient) -> Iterator[ConfigEditorServer]:
    instance = ConfigEditorServer(registry, client)
    yield instance
    instance._httpd.server_close()


def _open(server: ConfigEditorServer) -> _Browser:
    return _Browser(server.handle_request("GET", "/owners/owner", b"")[2].decode())


def _save(server: ConfigEditorServer, form: dict[str, str]) -> str:
    return server.handle_request("POST", "/owners/owner", urllib.parse.urlencode(form).encode())[2].decode()


def _alerts(page: str) -> str:
    return html.unescape(" ".join(re.findall(r'<div class="alert.*?</div>', page, re.DOTALL)))


def _settings(path: Path) -> dict[str, Any]:
    settings = yaml.safe_load(path.read_text())
    assert isinstance(settings, dict)
    return settings


def test_saving_a_page_without_changes_removes_nothing(server: ConfigEditorServer, path: Path) -> None:
    page = _save(server, _open(server).form)

    assert "Saved." in _alerts(page)
    assert "No longer in the file" not in page
    assert _settings(path) == yaml.safe_load(_FILE)


@pytest.mark.parametrize("name", ["password", "prefix", "limit", "when_enabled", "section.topic", "devices.roof.power"])
def test_an_emptied_field_removes_the_setting(server: ConfigEditorServer, path: Path, name: str) -> None:
    browser = _open(server)
    assert browser.form[name] != ""

    page = _save(server, browser.form | {name: ""})

    assert f"No longer in the file, because the field was empty: {name}." in _alerts(page)
    expected = yaml.safe_load(_FILE)
    section = expected
    *sections, last = name.split(".")
    for part in sections:
        section = section[part]
    del section[last]
    assert _settings(path) == expected
    comments = [line for line in _FILE.split("\n") if line.lstrip().startswith("#")]
    assert [line for line in path.read_text().split("\n") if line.lstrip().startswith("#")] == comments


def test_the_page_shows_the_default_after_the_setting_is_gone(server: ConfigEditorServer) -> None:
    page = _save(server, _open(server).form | {"prefix": ""})

    form = _Browser(page).form
    assert form["prefix"] == "mimir"
    assert "__shown.prefix" not in form


def test_an_emptied_default_that_is_not_in_the_file_removes_nothing(
    server: ConfigEditorServer, path: Path
) -> None:
    path.write_text("host: broker\n")
    form = _open(server).form
    assert form["prefix"] == "mimir"
    path.write_text("host: broker\nprefix: added by hand\n")

    _save(server, form | {"prefix": ""})

    assert _settings(path)["prefix"] == "added by hand"


def test_a_required_field_is_refused_and_stays_empty(server: ConfigEditorServer, path: Path) -> None:
    page = _save(server, _open(server).form | {"host": "", "prefix": "new"})

    assert "host: This setting is required" in _alerts(page)
    assert path.read_text() == _FILE
    form = _Browser(page).form
    assert (form["host"], form["prefix"]) == ("", "new")


def test_a_second_save_after_a_refused_one_still_removes(server: ConfigEditorServer, path: Path) -> None:
    page = _save(server, _open(server).form | {"prefix": "", "section.topic": "", "host": ""})
    form = _Browser(page).form
    assert form["prefix"] == ""

    _save(server, form | {"host": "broker"})

    assert "prefix" not in _settings(path)
    assert "topic" not in _settings(path)["section"]


def test_a_second_save_after_a_timeout_still_removes(
    server: ConfigEditorServer, client: _DirectClient, path: Path
) -> None:
    client.silent = True
    page = _save(server, _open(server).form | {"prefix": ""})
    assert "Timed out" in _alerts(page)
    client.silent = False

    _save(server, _Browser(page).form)

    assert "prefix" not in _settings(path)


def test_a_setting_that_changed_on_disk_stays_and_is_shown(server: ConfigEditorServer, path: Path) -> None:
    form = _open(server).form | {"prefix": "", "password": "", "limit": "7"}
    changed = _FILE.replace("prefix: own", "prefix: by hand")
    path.write_text(changed)

    page = _save(server, form)

    assert "prefix: The file has another value" in _alerts(page)
    assert path.read_text() == changed
    form = _Browser(page).form
    assert (form["prefix"], form["password"], form["limit"]) == ("by hand", "", "7")

    # Now that the user has seen the value, emptying the field removes it.
    _save(server, form | {"prefix": ""})
    assert not {"prefix", "password"} & set(_settings(path))


@pytest.mark.parametrize("name", ["prices", "stages", "segments", "devices", "quiet"])
def test_removing_every_entry_removes_the_setting(server: ConfigEditorServer, path: Path, name: str) -> None:
    browser = _open(server)
    for key in ("0", "1", "roof", "one"):
        browser.remove_entry(f"{name}.{key}")

    _save(server, browser.form)

    assert set(yaml.safe_load(_FILE)) - set(_settings(path)) == {name}


def test_emptying_every_field_of_a_list_removes_it(server: ConfigEditorServer, path: Path) -> None:
    _save(server, _open(server).form | {"prices.0": "", "prices.1": ""})
    assert "prices" not in _settings(path)


def test_an_entry_that_sends_no_field_is_not_a_removed_entry(server: ConfigEditorServer, path: Path) -> None:
    form = _open(server).form
    assert not [name for name in form if name.startswith("quiet.")]

    # Also not when the page comes back after a refused save.
    page = _save(server, form | {"host": ""})
    _save(server, _Browser(page).form | {"host": "broker"})

    assert _settings(path)["quiet"] == {"one": {}}


@pytest.mark.parametrize("name", ["spare", "when_enabled"])
def test_a_section_that_is_switched_off_stays_in_the_file(
    server: ConfigEditorServer, path: Path, name: str
) -> None:
    """A browser sends nothing from a disabled fieldset, also not the hidden inputs."""
    page = server.handle_request("GET", "/owners/owner", b"")[2].decode()
    start = page.index(f'data-field="{name}"')
    if name == "when_enabled":
        start = page.rindex("<fieldset", 0, start)
    page = page[:start] + page[start:].replace("<fieldset", "<fieldset disabled", 1)
    form = _Browser(page).form
    assert not [key for key in form if key.endswith((f"{name}.topic", "when_enabled")) and name in key]

    _save(server, form)

    assert _settings(path)[name] == yaml.safe_load(_FILE)[name]


@pytest.mark.parametrize(
    ("line", "wrong"),
    [
        ("limit: 5", "limit: 5 kW"),
        ("limit: 5", "limit: .inf"),
        ("prefix: own", 'prefix: ""'),
        ("prefix: own", 'prefix: "\\n"'),
        ("prefix: own", "prefix: [a]"),
        ("stages:\n- 1.0\n- 2.0", "stages:\n- one\n- two"),
        ("prices:\n- a/b\n- c/d", "prices: a/b"),
        ("devices:\n  roof:\n    topic: roof/topic\n    power: 1.0", "devices: [roof]"),
    ],
)
def test_a_value_that_the_page_cannot_show_is_not_removed(
    server: ConfigEditorServer, path: Path, line: str, wrong: str
) -> None:
    """The browser shows an empty field, although the user emptied nothing."""
    assert line in _FILE
    path.write_text(_FILE.replace(line, wrong))
    name = wrong.split(":")[0]
    assert f"__shown.{name}" not in _open(server).form

    _save(server, _open(server).form)

    assert name in _settings(path)


def test_a_setting_that_the_page_does_not_show_stays(server: ConfigEditorServer, path: Path) -> None:
    form = _open(server).form
    assert not [name for name in form if "secret_note" in name]

    _save(server, form | {"secret_note": "", "__shown.secret_note": '"not on the page"'})

    assert _settings(path)["secret_note"] == "not on the page"


def test_a_password_survives_a_save_of_another_field(server: ConfigEditorServer, path: Path) -> None:
    form = _open(server).form
    assert form["password"] == "hunter2"

    _save(server, form | {"limit": ""})

    assert "password: hunter2  # changed in May" in path.read_text()


def test_a_page_from_an_older_editor_removes_nothing(server: ConfigEditorServer, path: Path) -> None:
    form = {name: value for name, value in _open(server).form.items() if not name.startswith("__")}

    page = _save(server, form | {"prefix": ""})

    assert _settings(path)["prefix"] == "own"
    assert _Browser(page).form["prefix"] == "own"


def test_a_page_from_before_a_field_became_a_list_removes_nothing(
    server: ConfigEditorServer, path: Path
) -> None:
    form = _open(server).form | {"__shown.prices": '"a/b"', "prices": ""}
    del form["prices.0"], form["prices.1"]

    _save(server, form)

    assert _settings(path)["prices"] == ["a/b", "c/d"]


def test_an_older_program_gets_no_request_that_it_cannot_do(
    server: ConfigEditorServer, registry: ConfigOwnerRegistry, path: Path
) -> None:
    """The page must not say "Saved" while the setting is still in the file."""
    descriptor = registry.get("owner")
    assert descriptor is not None
    del descriptor.json_schema["can_remove_settings"]

    page = _save(server, _open(server).form | {"prefix": "", "limit": "7"})

    assert "These fields cannot be empty: prefix." in _alerts(page)
    assert "Saved." not in page
    assert path.read_text() == _FILE
    form = _Browser(page).form
    assert (form["prefix"], form["limit"]) == ("own", "7")
    # The field has its value again, so the other changes can be saved now.
    assert "Saved." in _save(server, form)
    assert (_settings(path)["prefix"], _settings(path)["limit"]) == ("own", 7)
