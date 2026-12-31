"""Tests for the owner page of a program that cannot give its settings.

Its configuration file is not usable, or it does not answer in time.

The fake client passes every request to the real functions of a Config Owner, so
these tests cover the page and the file together. MQTT is left out.
"""

import html
import re
import urllib.parse
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_editor.config import ConfigEditorConfig
from config_editor.formspec import CONFIG_EDITOR_CONFIG_FORM_SPEC
from config_editor.registry import ConfigOwnerRegistry
from config_editor.server import ConfigEditorServer, InvalidConfigFileError, UnreadableConfigFileError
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

_BROKEN = "mqtt:\n  host: broker  # my note\n  password: hunter2\n  b: }\n"
_KEPT = "editor.yaml.invalid-1"
_FORM = {"mqtt.host": "new-broker"}


class _DirectClient:
    """Answers as the Config Owner of one file, without a broker."""

    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.silent: set[str] = set()  # the requests that get no answer

    def get_current_values(self, owner_id: str, timeout: float = 10.0) -> dict[str, Any]:
        if "read" in self.silent:
            raise TimeoutError
        request = GetCurrentValuesRequest(request_id="r").model_dump_json().encode()
        result = GetCurrentValuesResult.model_validate_json(
            handle_get_current_values(request, self.config_path)
        )
        if result.invalid_file is not None:
            raise InvalidConfigFileError(result.invalid_file)
        if result.read_error is not None:
            raise UnreadableConfigFileError(result.read_error)
        return result.values

    def submit_validate_and_write(
        self,
        owner_id: str,
        values: dict[str, Any],
        timeout: float = 10.0,
        keep_invalid_file_as: str | None = None,
        remove: Sequence[RemovedSetting] = (),
        renamed: Sequence[RenamedEntry] = (),
    ) -> ValidateAndWriteResult:
        if "save" in self.silent:
            raise TimeoutError
        request = ValidateAndWriteRequest(
            request_id="r", values=values, keep_invalid_file_as=keep_invalid_file_as, remove=list(remove), renamed=list(renamed)
        )
        response = handle_validate_and_write(
            request.model_dump_json().encode(), self.config_path, ConfigEditorConfig
        )
        return ValidateAndWriteResult.model_validate_json(response)

    def submit_restart_request(self, owner_id: str, timeout: float = 10.0) -> RestartResponse:
        if "restart" in self.silent:
            raise TimeoutError
        return RestartResponse(request_id="r")


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "editor.yaml"
    path.write_text(_BROKEN)
    return path


@pytest.fixture
def client(config_path: Path) -> _DirectClient:
    return _DirectClient(config_path)


@pytest.fixture
def server(client: _DirectClient) -> Iterator[ConfigEditorServer]:
    registry = ConfigOwnerRegistry()
    for owner_id in ("editor", "reporter"):
        registry.update(
            build_descriptor(owner_id, "Editor", ConfigEditorConfig, CONFIG_EDITOR_CONFIG_FORM_SPEC)
        )
    instance = ConfigEditorServer(registry, client)
    yield instance
    instance._httpd.server_close()


def _open(server: ConfigEditorServer) -> str:
    return server.handle_request("GET", "/owners/editor", b"")[2].decode()


def _save(server: ConfigEditorServer, form: dict[str, str]) -> str:
    body = urllib.parse.urlencode(form).encode()
    return server.handle_request("POST", "/owners/editor", body)[2].decode()


def _choice(page: str) -> dict[str, str]:
    """Return the form field that the user sends by ticking the choice."""
    tag = re.search(r"<input[^>]*data-replace-invalid-file[^>]*>", page)
    assert tag is not None, "The page has no choice to replace the file."
    assert "required" in tag[0]
    assert 'form="owner-form"' in tag[0]
    name, value = (re.search(rf'{key}="([^"]*)"', tag[0]) for key in ("name", "value"))
    assert name is not None and value is not None
    return {name[1]: value[1]}


def test_the_page_shows_the_error_and_what_a_new_file_loses(server: ConfigEditorServer) -> None:
    page = _open(server)
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())

    assert "line 4, column 6" in text
    assert "Comments" in text
    assert "settings that you do not enter again" in text
    assert _KEPT in text
    assert "hunter2" not in page
    assert _choice(page)


def test_a_valid_file_gives_no_warning(server: ConfigEditorServer, config_path: Path) -> None:
    config_path.write_text("mqtt:\n  host: broker\n")
    assert "data-replace-invalid-file" not in _open(server)


def test_saving_without_the_choice_keeps_the_file_and_the_entered_values(
    server: ConfigEditorServer, config_path: Path
) -> None:
    page = _save(server, _FORM)

    assert "Nothing was saved" in page
    assert 'value="new-broker"' in page
    assert _choice(page)
    assert config_path.read_text() == _BROKEN


def test_saving_with_the_choice_writes_a_new_file_and_names_the_old_one(
    server: ConfigEditorServer, config_path: Path
) -> None:
    page = _save(server, _FORM | _choice(_open(server)))

    assert "Saved." in page
    assert _KEPT in page
    assert "data-replace-invalid-file" not in page
    assert yaml.safe_load(config_path.read_text())["mqtt"]["host"] == "new-broker"
    assert (config_path.parent / _KEPT).read_text() == _BROKEN


def test_invalid_values_ask_for_the_choice_again(server: ConfigEditorServer, config_path: Path) -> None:
    page = _save(server, {"mqtt.host": "new-broker", "mqtt.port": "many"} | _choice(_open(server)))

    assert "mqtt.port" in page
    assert 'value="new-broker"' in page
    assert _choice(page)
    assert config_path.read_text() == _BROKEN


def test_a_file_repaired_by_hand_is_shown_instead_of_replaced(
    server: ConfigEditorServer, config_path: Path
) -> None:
    """The next save must not put the defaults of the old page over the repaired settings."""
    choice = _choice(_open(server))
    repaired = "mqtt:\n  host: repaired\n"
    config_path.write_text(repaired)

    page = _save(server, _FORM | choice)

    assert "Nothing was saved" in page
    assert 'value="repaired"' in page
    assert 'value="new-broker"' not in page
    assert config_path.read_text() == repaired


def test_other_pages_work_while_a_file_is_invalid(server: ConfigEditorServer) -> None:
    assert server.handle_request("GET", "/reports", b"")[0] == 404
    status, _headers, body = server.handle_request("POST", "/owners/editor/restart", b"")
    assert status == 200
    assert "Restart requested" in body.decode()


def test_a_refused_save_does_not_switch_on_what_was_off(server: ConfigEditorServer) -> None:
    """A browser submits "false" for a box that is not ticked. The page must not tick it."""
    page = _save(server, {"mqtt.tls": "false"})
    assert "checked" not in _box(page, "mqtt.tls")

    page = _save(server, {"mqtt.tls": "on"})
    assert "checked" in _box(page, "mqtt.tls")


def _box(page: str, name: str) -> str:
    tag = re.search(rf'<input[^>]*id="field-{re.escape(name)}"[^>]*>', page)
    assert tag is not None
    return tag[0]


@pytest.fixture
def unreadable(config_path: Path) -> str:
    """A directory in the place of the file. Unlike a mode, this also stops root."""
    config_path.unlink()
    config_path.mkdir()
    return f"The program could not read {config_path}: Is a directory."


def test_the_page_says_why_the_file_cannot_be_read_and_offers_no_save(
    server: ConfigEditorServer, unreadable: str
) -> None:
    page = _open(server)

    assert unreadable in html.unescape(page)
    assert "Save</button>" not in page
    assert 'id="owner-form"' not in page
    assert "data-replace-invalid-file" not in page
    # The defaults on the page would look like the settings of the user.
    assert 'name="mqtt.host"' not in page
    assert "data-restart-trigger>" in page


def test_a_save_after_the_file_became_unreadable_keeps_the_entered_values(
    server: ConfigEditorServer, unreadable: str
) -> None:
    page = _save(server, _FORM)

    assert "Nothing was saved" in page
    assert unreadable in html.unescape(page)
    assert 'value="new-broker"' in page
    assert "Save</button>" not in page
    assert 'id="owner-form"' not in page


def test_the_page_works_again_when_the_file_can_be_read(
    server: ConfigEditorServer, config_path: Path, unreadable: str
) -> None:
    config_path.rmdir()
    config_path.write_text("mqtt:\n  host: broker\n")

    page = _open(server)

    assert "could not read" not in page
    assert "Save</button>" in page
    assert 'id="owner-form"' in page


@pytest.mark.usefixtures("unreadable")
def test_other_pages_work_while_a_file_cannot_be_read(server: ConfigEditorServer) -> None:
    assert server.handle_request("GET", "/reports", b"")[0] == 404
    body = server.handle_request("POST", "/owners/editor/restart", b"")[2].decode()
    assert "Restart requested" in body
    assert "Save</button>" not in body


_MINE = "mqtt:\n  host: broker\n  port: 8883\n"


def _assert_only_a_message(page: str) -> None:
    """The defaults on the page would look like the settings of the user, and a save would write them."""
    assert "The program did not answer in time" in page
    assert "Save</button>" not in page
    assert 'id="owner-form"' not in page
    assert 'name="mqtt.host"' not in page


def test_a_program_that_does_not_answer_gets_a_page_without_fields(
    server: ConfigEditorServer, config_path: Path, client: _DirectClient
) -> None:
    config_path.write_text(_MINE)
    client.silent = {"read"}
    _assert_only_a_message(_open(server))

    client.silent = set()
    page = _open(server)
    assert "did not answer" not in page
    assert 'value="8883"' in page
    assert "Save</button>" in page


def test_a_new_program_without_a_file_can_be_configured(
    server: ConfigEditorServer, config_path: Path
) -> None:
    """It answers that it has no settings, which is not the same as no answer."""
    config_path.unlink()
    page = _open(server)
    assert 'name="mqtt.host"' in page
    assert "Save</button>" in page

    assert "Saved." in _save(server, _FORM)

    assert yaml.safe_load(config_path.read_text()) == {"mqtt": {"host": "new-broker"}}


@pytest.mark.parametrize("silent", [{"read"}, {"restart"}])
def test_after_a_restart_the_page_shows_no_defaults(
    server: ConfigEditorServer, config_path: Path, client: _DirectClient, silent: set[str]
) -> None:
    config_path.write_text(_MINE)
    client.silent = silent

    page = server.handle_request("POST", "/owners/editor/restart", b"")[2].decode()

    _assert_only_a_message(page)
    assert ("Restart requested." in page) == ("restart" not in silent)


def test_a_saved_page_without_the_new_settings_offers_no_save(
    server: ConfigEditorServer, config_path: Path, client: _DirectClient
) -> None:
    """The page does not know what is in the file, so a next save could lose a setting."""
    config_path.write_text(_MINE)
    client.silent = {"read"}

    page = _save(server, _FORM)

    assert "Saved." in page
    _assert_only_a_message(page)
    assert yaml.safe_load(config_path.read_text())["mqtt"] == {"host": "new-broker", "port": 8883}


@pytest.mark.parametrize("silent", [{"read"}, {"save"}, {"read", "save"}])
def test_after_a_refused_save_the_entered_values_stay_and_can_be_saved(
    server: ConfigEditorServer, config_path: Path, client: _DirectClient, silent: set[str]
) -> None:
    """These values come from a page with the settings from the file, so a save is safe."""
    config_path.write_text(_MINE)
    client.silent = silent

    page = _save(server, {"mqtt.host": "new-broker", "mqtt.port": "many"})

    assert 'value="new-broker"' in page
    assert "Save</button>" in page
    assert config_path.read_text() == _MINE


def test_a_page_with_defaults_is_not_saved_again_after_a_timeout(
    server: ConfigEditorServer, config_path: Path, client: _DirectClient
) -> None:
    """The user can repair the file in the meantime. The page would put its defaults over the repair."""
    choice = _choice(_open(server))
    client.silent = {"save"}

    page = _save(server, _FORM | choice)

    assert "did not answer in time" in page
    assert 'value="new-broker"' in page
    assert "Save</button>" not in page
    assert 'id="owner-form"' not in page
