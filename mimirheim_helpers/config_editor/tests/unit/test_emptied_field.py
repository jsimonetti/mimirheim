"""Tests for removing settings and renaming entries on the owner page.

``_Browser`` sends the form as a browser does, so the hidden inputs, disabled
sections and numbers that a browser cannot show are part of the test. The fake
client passes every request to the real functions of a Config Owner, which
changes a real file. MQTT and JavaScript are left out.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from collections.abc import Collection, Iterator, Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

import pytest
import yaml
from config_editor.field_name import encode_part
from config_editor.registry import ConfigOwnerRegistry
from config_editor.server import ConfigEditorServer
from mimirheim_shared.config_service import (
    GetCurrentValuesRequest,
    GetCurrentValuesResult,
    RemovedSetting,
    RenamedEntry,
    RestartResponse,
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    build_descriptor,
    handle_get_current_values,
    handle_validate_and_write,
)
from mimirheim_shared.formspec import FieldSpec, FormSpec
from mimirheim_shared.visibility import Comparison, ComparisonOperator
from markupsafe import escape
from pydantic import BaseModel, ConfigDict


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic: str | None = None
    power: float | None = None


class _Quiet(BaseModel):
    """An entry that sends nothing if its only section is switched off."""

    model_config = ConfigDict(extra="forbid")

    extra: _Part | None = None


class _Large(BaseModel):
    """A section with every kind of field that can be off, and a section of its own."""

    model_config = ConfigDict(extra="forbid")

    password: str | None = None
    secret_note: str | None = None
    active: bool = True
    mode: Literal["a", "b"] = "a"
    inner: _Part | None = None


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
    large: _Large | None = None
    gated: _Part | None = None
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
        "gated": _spec(
            nested_form_spec=_PART,
            visible_if=Comparison(field="enabled", operator=ComparisonOperator.EQ, value=True),
        ),
        "large": _spec(
            nested_form_spec=FormSpec(
                fields={name: _spec() for name in ("password", "active", "mode")}
                | {"secret_note": _spec(hidden=True), "inner": _spec(nested_form_spec=_PART)}
            )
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
    """The form of a page, as a browser would send it.

    ``switched`` names the sections of which the user clicks the Presence Toggle.
    As in the script of the page, that turns the fieldset of the section on or off.
    """

    def __init__(self, page: str, switched: Collection[str] = ()) -> None:
        super().__init__()
        self._switched = switched
        self._section_on: bool | None = None
        self.form: dict[str, str] = {}
        self._in_form = False
        self._templates = 0
        self._fieldsets: list[bool] = []
        self._select: str | None = None
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {name: value or "" for name, value in attrs}
        if "data-presence-toggle" in a and a["name"] in self._switched:
            if "checked" in a:
                del a["checked"]
            else:
                a["checked"] = ""
            self._section_on = "checked" in a
        if tag == "form":
            self._in_form = a["id"] == "owner-form"
        elif tag == "template":
            self._templates += 1
        elif tag == "fieldset":
            on = "disabled" not in a if self._section_on is None else self._section_on
            self._section_on = None
            self._fieldsets.append(not on)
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


    def rename_entry(self, name: str, new_name: str) -> None:
        """Do what a change of the Name field does: the path changes in every name."""
        assert not [key for key in self.form if f"{new_name}." in f"{key}."]
        self.form = {
            f"{key}.".replace(f"{name}.", f"{new_name}.").removesuffix("."): value
            for key, value in self.form.items()
        }

    def add_entry(self, page: str, collection: str, name: str) -> None:
        """Do what the Add button does: copy the template and fill in the name."""
        template = page.split("<template data-entry-template>")
        [text] = [part.split("</template>")[0] for part in template if f"{collection}.__new__" in part]
        text = text.replace(f"{collection}.__new__", f"{collection}.{name}")
        self.form |= _Browser(f'<form id="owner-form">{text}</form>').form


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
        renamed: Sequence[RenamedEntry] = (),
    ) -> ValidateAndWriteResult:
        if self.silent:
            raise TimeoutError
        request = ValidateAndWriteRequest(
            request_id="r", values=values, remove=list(remove), renamed=list(renamed)
        )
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


@pytest.mark.parametrize("name", ["when_enabled", "gated"])
def test_a_field_that_the_page_hides_stays_in_the_file(
    server: ConfigEditorServer, path: Path, name: str
) -> None:
    """A browser sends nothing from a disabled fieldset, also not the hidden inputs."""
    path.write_text(_FILE + "gated:\n  topic: x\n")
    before = _settings(path)
    page = server.handle_request("GET", "/owners/owner", b"")[2].decode()
    start = page.rindex("<fieldset", 0, page.index(f'data-field="{name}"'))
    page = page[:start] + page[start:].replace("<fieldset", "<fieldset disabled", 1)
    form = _Browser(page).form
    assert not [key for key in form if name in key]

    _save(server, form)

    assert _settings(path)[name] == before[name]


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


# What a save makes of the file, because `limit` is a decimal number.
_SAVED = _FILE.replace("limit: 5\n", "limit: 5.0\n")

_LARGE = """\
# About the large one
large:
  # The key of the cabinet
  password: zebra7kiwi
  secret_note: not on the page
  active: true
  mode: b
  inner:
    topic: inner/topic
# About the spare one
"""


def _with_large(text: str, large: str = _LARGE) -> str:
    return text.replace("spare:\n", large + "spare:\n")


def _switch(server: ConfigEditorServer, *names: str) -> dict[str, str]:
    """Open the page and click the switch of sections. Return the form."""
    return _Browser(server.handle_request("GET", "/owners/owner", b"")[2].decode(), names).form


def test_switching_off_a_section_removes_it(server: ConfigEditorServer, path: Path) -> None:
    page = _save(server, _switch(server, "spare"))

    assert "No longer in the file, because the section was switched off: spare." in _alerts(page)
    assert path.read_text() == _SAVED.replace("spare:\n  topic: spare/topic\n", "")
    form = _Browser(page).form
    assert not [name for name in form if "spare" in name]


def test_a_section_with_a_password_and_a_section_of_its_own_goes_as_a_whole(
    server: ConfigEditorServer, path: Path
) -> None:
    path.write_text(_with_large(_FILE))

    page = _save(server, _switch(server, "large"))

    assert path.read_text() == _with_large(_SAVED, "# About the large one\n# About the spare one\n")
    assert "switched off: large." in _alerts(page)
    assert "zebra7kiwi" not in page


def test_a_section_inside_a_section_goes_alone(server: ConfigEditorServer, path: Path) -> None:
    path.write_text(_with_large(_FILE))
    _save(server, _switch(server, "large.inner"))
    assert path.read_text() == _with_large(
        _SAVED, _LARGE.replace("  inner:\n    topic: inner/topic\n", "")
    )


def test_a_section_in_an_entry_goes_and_the_entry_stays(server: ConfigEditorServer, path: Path) -> None:
    path.write_text(_FILE.replace("one: {}", "one:\n    extra:\n      topic: x"))

    _save(server, _switch(server, "quiet.one.extra"))

    assert _settings(path) == yaml.safe_load(_FILE)


def test_a_section_that_was_already_off_changes_nothing(server: ConfigEditorServer, path: Path) -> None:
    form = _open(server).form
    assert not [name for name in form if "large" in name]
    path.write_text(_with_large(_FILE))

    page = _save(server, form)

    assert "Saved." in _alerts(page)
    assert _settings(path)["large"] == yaml.safe_load(_LARGE)["large"]


def test_a_section_with_only_null_is_already_off(server: ConfigEditorServer, path: Path) -> None:
    """For some sections `null` means something else than the default."""
    path.write_text(_FILE + "large: null\n")
    _save(server, _open(server).form)
    assert _settings(path)["large"] is None


def test_a_section_that_changed_in_the_file_is_not_removed(server: ConfigEditorServer, path: Path) -> None:
    form = _switch(server, "spare")
    changed = _FILE.replace("spare/topic", "by/hand")
    path.write_text(changed)

    page = _save(server, form | {"limit": "7"})

    assert "spare: The file has another value" in _alerts(page)
    assert path.read_text() == changed
    # The section is on again, with the value that the file has now.
    form = _Browser(page).form
    assert (form["spare.topic"], form["limit"]) == ("by/hand", "7")
    _save(server, _Browser(page, ["spare"]).form)
    assert "spare" not in _settings(path)


def test_a_second_save_after_a_refused_one_still_removes_the_section(
    server: ConfigEditorServer, path: Path
) -> None:
    page = _save(server, _switch(server, "spare") | {"host": ""})
    assert "spare" not in _Browser(page).form

    _save(server, _Browser(page).form | {"host": "broker"})

    assert "spare" not in _settings(path)


def test_a_section_that_is_switched_on_again_after_a_refused_save_keeps_its_settings(
    server: ConfigEditorServer, path: Path
) -> None:
    path.write_text(_with_large(_FILE))
    page = _save(server, _switch(server, "large") | {"host": ""})

    form = _Browser(page, ["large"]).form
    assert (form["large.password"], form["large.active"], form["large.mode"]) == ("zebra7kiwi", "on", "b")
    _save(server, form | {"host": "broker"})

    assert _settings(path)["large"] == yaml.safe_load(_LARGE)["large"]


@pytest.mark.parametrize("spare", ["{}", "{power: 5 kW}"])
def test_a_section_that_is_on_without_a_value_on_the_page_is_not_switched_off(
    server: ConfigEditorServer, path: Path, spare: str
) -> None:
    """Also not when the page comes back after a refused save."""
    text = _FILE.replace("spare:\n  topic: spare/topic", f"spare: {spare}")
    path.write_text(text)

    page = _save(server, _open(server).form | {"host": ""})
    form = _Browser(page).form
    assert form["spare"] == "on"
    _save(server, form | {"host": "broker"})

    assert _settings(path)["spare"] == yaml.safe_load(text)["spare"]


def test_a_section_that_is_switched_on_is_saved_without_a_value(server: ConfigEditorServer, path: Path) -> None:
    path.write_text("host: broker\n")
    page = _save(server, _switch(server, "spare"))
    assert _settings(path)["spare"] == {}
    assert _Browser(page).form["spare"] == "on"


def test_a_page_from_an_older_editor_does_not_remove_a_section(
    server: ConfigEditorServer, path: Path
) -> None:
    form = {name: value for name, value in _switch(server, "spare").items() if not name.startswith("__")}
    _save(server, form)
    assert _settings(path)["spare"] == {"topic": "spare/topic"}


def test_an_older_program_gets_no_request_to_remove_a_section(
    server: ConfigEditorServer, registry: ConfigOwnerRegistry, path: Path
) -> None:
    descriptor = registry.get("owner")
    assert descriptor is not None
    del descriptor.json_schema["can_remove_settings"]

    page = _save(server, _switch(server, "spare") | {"limit": "7"})

    assert "These sections cannot be switched off: spare." in _alerts(page)
    assert "cannot be empty" not in _alerts(page)
    assert "Saved." not in page
    assert path.read_text() == _FILE
    form = _Browser(page).form
    assert (form["spare.topic"], form["limit"]) == ("spare/topic", "7")


_SHED = """\
  # Behind the house
  shed:
    # Measured
    power: 5 # small
    topic: null
quiet:
"""


@pytest.fixture
def two_devices(path: Path) -> Path:
    """The page does not send the topic of the shed, because its field is empty."""
    path.write_text(_FILE.replace("quiet:\n", _SHED))
    return path


def _get(server: ConfigEditorServer) -> tuple[_Browser, str]:
    page = server.handle_request("GET", "/owners/owner", b"")[2].decode()
    return _Browser(page), page


def test_a_renamed_entry_keeps_what_the_page_does_not_send(
    server: ConfigEditorServer, two_devices: Path
) -> None:
    browser, _ = _get(server)
    browser.rename_entry("devices.shed", "devices.barn")

    page = _save(server, browser.form)

    assert "Saved." in _alerts(page)
    assert _settings(two_devices)["devices"]["barn"] == {"power": 5.0, "topic": None}
    assert "  # Behind the house\n  barn:\n    # Measured\n" in two_devices.read_text()
    # The next save starts from the new name.
    assert "Saved." in _alerts(_save(server, _Browser(page).form))


def test_an_entry_with_the_name_of_a_removed_one_starts_clean(
    server: ConfigEditorServer, two_devices: Path
) -> None:
    browser, _ = _get(server)
    browser.remove_entry("devices.roof")
    browser.rename_entry("devices.shed", "devices.roof")

    _save(server, browser.form)

    assert _settings(two_devices)["devices"] == {"roof": {"power": 5.0, "topic": None}}


def test_a_new_entry_with_the_name_of_a_removed_one_starts_clean(
    server: ConfigEditorServer, two_devices: Path
) -> None:
    browser, page = _get(server)
    browser.remove_entry("devices.roof")
    browser.add_entry(page, "devices", "roof")

    _save(server, browser.form | {"devices.roof.power": "9"})

    assert _settings(two_devices)["devices"]["roof"] == {"power": 9.0}


def test_two_entries_swap_names_and_one_loses_a_setting(
    server: ConfigEditorServer, two_devices: Path
) -> None:
    browser, _ = _get(server)
    browser.rename_entry("devices.roof", "devices.x")
    browser.rename_entry("devices.shed", "devices.roof")
    browser.rename_entry("devices.x", "devices.shed")

    page = _save(server, browser.form | {"devices.shed.topic": ""})

    assert "Saved." in _alerts(page)
    assert _settings(two_devices)["devices"] == {
        "shed": {"power": 1.0},
        "roof": {"power": 5.0, "topic": None},
    }


def test_a_rename_survives_a_refused_save(server: ConfigEditorServer, two_devices: Path) -> None:
    before = two_devices.read_text()
    browser, _ = _get(server)
    browser.remove_entry("devices.roof")
    browser.rename_entry("devices.shed", "devices.roof")

    page = _save(server, browser.form | {"host": ""})
    assert two_devices.read_text() == before
    _save(server, _Browser(page).form | {"host": "broker"})

    assert _settings(two_devices)["devices"] == {"roof": {"power": 5.0, "topic": None}}


def test_an_entry_that_gets_its_own_name_back_is_not_renamed(
    server: ConfigEditorServer, client: _DirectClient, monkeypatch: pytest.MonkeyPatch, two_devices: Path
) -> None:
    sent: list[Sequence[RenamedEntry]] = []
    submit = client.submit_validate_and_write

    def record(*args: Any, **kwargs: Any) -> ValidateAndWriteResult:
        sent.append(kwargs["renamed"])
        return submit(*args, **kwargs)

    monkeypatch.setattr(client, "submit_validate_and_write", record)
    browser, page = _get(server)
    browser.rename_entry("devices.shed", "devices.x")
    browser.rename_entry("devices.x", "devices.shed")
    browser.add_entry(page, "devices", "device_1")

    _save(server, browser.form)

    assert sent == [[]]


def test_a_page_from_an_editor_that_did_not_know_renames_saves_as_before(
    server: ConfigEditorServer, two_devices: Path
) -> None:
    browser, _ = _get(server)
    browser.rename_entry("devices.shed", "devices.barn")
    form = {name: "" if name.startswith("__entry.") else value for name, value in browser.form.items()}

    assert "Saved." in _alerts(_save(server, form))

    assert _settings(two_devices)["devices"]["barn"] == {"power": 5.0}


@pytest.fixture
def old_program(registry: ConfigOwnerRegistry) -> None:
    descriptor = registry.get("owner")
    assert descriptor is not None
    del descriptor.json_schema["can_rename_entries"]


@pytest.mark.usefixtures("old_program")
def test_an_older_program_gets_a_rename_that_loses_nothing(server: ConfigEditorServer, path: Path) -> None:
    browser, _ = _get(server)
    browser.rename_entry("devices.roof", "devices.barn")

    page = _save(server, browser.form | {"devices.barn.topic": ""})

    assert "Saved." in _alerts(page)
    assert _settings(path)["devices"] == {"barn": {"power": 1.0}}


@pytest.mark.usefixtures("old_program")
@pytest.mark.parametrize("action", ["unseen", "taken", "new"])
def test_an_older_program_does_not_lose_or_mix_settings(
    server: ConfigEditorServer, two_devices: Path, action: str
) -> None:
    before = two_devices.read_text()
    browser, page = _get(server)
    if action == "unseen":
        browser.rename_entry("devices.shed", "devices.barn")
    elif action == "taken":
        browser.remove_entry("devices.shed")
        browser.rename_entry("devices.roof", "devices.shed")
    else:
        browser.remove_entry("devices.roof")
        browser.add_entry(page, "devices", "roof")
    name = {"unseen": "barn", "taken": "shed", "new": "roof"}[action]

    page = _save(server, browser.form)

    assert f"These entries cannot have this name: devices.{name}." in _alerts(page)
    assert "Saved." not in _alerts(page)
    assert two_devices.read_text() == before
    assert f"devices.{name}.power" in _Browser(page).form


# Names that a file can have. A dot separates the parts of a path in the form,
# and "%" starts an escaped character there.
_NAMES = [
    "rest.a",
    "roof.topic",
    ".",
    "a%2Eb",
    "50%",
    "a b",
    'q"x',
    "o'x",
    "back\\slash",
    "a/b",
    "a#b",
    "a=b&c",
    "<b>",
    "[x]{y}",
    "zolder_é",
    "\u5bb6",
    "",
    "1",
    "true",
    "__new__",
    "__shown.host",
]


def _named(name: str) -> str:
    """Return the name of an entry as it is in the names of the form, and check that it is plain."""
    part = encode_part(name)
    assert re.fullmatch(r"[\w%-]*", part, re.ASCII)
    return part


def _write_devices(path: Path, *names: str) -> None:
    """Give every device a comment, and settings that tell it from the others."""
    text = "host: broker\ndevices:\n"
    for number, name in enumerate(names):
        key = json.dumps(name, ensure_ascii=False)
        text += f"  # About {number}\n  {key}:\n    topic: topic/{number}\n    power: {number}.5\n"
    path.write_text(text)


@pytest.mark.parametrize("name", _NAMES)
def test_an_entry_keeps_its_name_and_settings(server: ConfigEditorServer, path: Path, name: str) -> None:
    _write_devices(path, name, "rest")
    before = path.read_text()
    form = _open(server).form

    page = _save(server, form)

    assert "Saved." in _alerts(page)
    # All other settings on the page are added with their defaults.
    assert path.read_text().startswith(before)
    assert f'value="{escape(name)}" data-entry-name-input' in page

    _save(server, _Browser(page).form | {f"devices.{_named(name)}.topic": ""})
    assert _settings(path)["devices"] == {name: {"power": 0.5}, "rest": {"topic": "topic/1", "power": 1.5}}


def test_entries_with_almost_the_same_name_are_not_mixed_up(server: ConfigEditorServer, path: Path) -> None:
    names = ["rest", "rest.a", "rest.b", "rest%2Ea"]
    _write_devices(path, *names)
    form = _open(server).form
    for name in names:
        form[f"devices.{_named(name)}.topic"] = f"new {name}"

    _save(server, form)

    assert {name: entry["topic"] for name, entry in _settings(path)["devices"].items()} == {
        name: f"new {name}" for name in names
    }


@pytest.mark.parametrize("name", [name for name in _NAMES if "#" not in name])
def test_an_entry_is_renamed_to_and_from_any_name(server: ConfigEditorServer, path: Path, name: str) -> None:
    _write_devices(path, "roof", "rest")
    entry = {"topic": "topic/0", "power": 0.5}
    browser = _open(server)
    browser.rename_entry("devices.roof", f"devices.{_named(name)}")

    page = _save(server, browser.form)

    assert "Saved." in _alerts(page)
    assert _settings(path)["devices"] == {name: entry, "rest": {"topic": "topic/1", "power": 1.5}}
    assert "# About 0" in path.read_text()

    browser = _Browser(page)
    browser.rename_entry(f"devices.{_named(name)}", "devices.barn")
    _save(server, browser.form)
    assert _settings(path)["devices"]["barn"] == entry
    assert name not in _settings(path)["devices"]


def test_an_entry_with_a_dot_is_added_and_removed(server: ConfigEditorServer, path: Path) -> None:
    _write_devices(path, "rest", "rest.a")
    browser, page = _get(server)
    browser.remove_entry("devices.rest%2Ea")
    browser.add_entry(page, "devices", "rest%2Eb")

    _save(server, browser.form | {"devices.rest%2Eb.power": "9"})

    assert _settings(path)["devices"] == {"rest": {"topic": "topic/0", "power": 0.5}, "rest.b": {"power": 9.0}}


def test_a_section_in_an_entry_with_a_dot_is_switched_off(server: ConfigEditorServer, path: Path) -> None:
    path.write_text("host: broker\nquiet:\n  a.b:\n    extra:\n      topic: x\n")
    page = _save(server, _switch(server, "quiet.a%2Eb.extra") | {"host": ""})
    assert "quiet.a%2Eb.extra" not in _Browser(page).form

    page = _save(server, _Browser(page).form | {"host": "broker"})

    assert "switched off: quiet.a.b.extra." in _alerts(page)
    assert _settings(path)["quiet"] == {"a.b": {}}


@pytest.mark.parametrize("name", ["a#b", "+"])
def test_a_new_name_that_no_topic_can_have_is_refused(
    server: ConfigEditorServer, path: Path, name: str
) -> None:
    before = path.read_text()
    renamed, page = _get(server)
    renamed.rename_entry("devices.roof", f"devices.{_named(name)}")
    added, page = _get(server)
    added.add_entry(page, "devices", _named(name))

    for browser in (renamed, added):
        page = _save(server, browser.form | {"limit": "7"})

        assert f"These names cannot be used: devices.{name}." in _alerts(page)
        assert "Saved." not in page
        assert path.read_text() == before
        assert _Browser(page).form["limit"] == "7"


def _as_older_page(form: dict[str, str]) -> dict[str, str]:
    """Return the form of a page from an editor that did not escape names."""
    return {urllib.parse.unquote(name): value for name, value in form.items() if name != "__names"}


def test_an_older_page_with_a_dot_in_a_name_saves_nothing(server: ConfigEditorServer, path: Path) -> None:
    _write_devices(path, "rest.a", "roof")
    before = path.read_text()

    page = _save(server, _as_older_page(_open(server).form) | {"host": "other"})

    assert "loaded before the config editor was updated" in _alerts(page)
    assert "Nothing was saved" in _alerts(page)
    assert path.read_text() == before
    # The page is a new one, with the settings from the file.
    form = _Browser(page).form
    assert form["host"] == "broker"
    assert "Saved." in _alerts(_save(server, form | {"host": "other"}))
    assert _settings(path)["devices"]["rest.a"] == {"topic": "topic/0", "power": 0.5}


def test_an_older_page_with_other_characters_is_saved(server: ConfigEditorServer, path: Path) -> None:
    names = ["a%2Eb", "50%", "a b"]
    _write_devices(path, *names)

    page = _save(server, _as_older_page(_open(server).form) | {"devices.a%2Eb.power": "8"})

    assert "Saved." in _alerts(page)
    assert list(_settings(path)["devices"]) == names
    assert _settings(path)["devices"]["a%2Eb"] == {"topic": "topic/0", "power": 8.0}
