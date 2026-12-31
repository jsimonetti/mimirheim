"""Tests for the topic that a page shows under a topic field.

The server puts the template and the saved topic into the page.
``static/default-topic.js`` fills in the template. No JavaScript runs here, so
these tests stop at what the script gets. That the templates are right is tested
in ``tests/unit/test_default_topics.py``.
"""

from __future__ import annotations

import html
import re
import urllib.parse
from collections.abc import Iterator
from unittest.mock import MagicMock

import pytest
from config_editor.registry import ConfigOwnerRegistry
from config_editor.server import ConfigEditorServer, InvalidConfigFileError
from mimirheim_shared.config_service import InvalidConfigFile, ValidateAndWriteResult, build_descriptor

from mimirheim.config.formspec import MIMIRHEIM_CONFIG_FORM_SPEC
from mimirheim.config.schema import MimirheimConfig

_FORECAST = "{mqtt.topic_prefix}/input/pv/{pv_arrays.*}/forecast"


@pytest.fixture
def client() -> MagicMock:
    fake = MagicMock()
    fake.get_current_values.return_value = {"pv_arrays": {"roof": {"topic_forecast": "own/topic"}, "shed": {}}}
    fake.submit_validate_and_write.return_value = ValidateAndWriteResult(request_id="r", success=True)
    return fake


@pytest.fixture
def registry() -> ConfigOwnerRegistry:
    registry = ConfigOwnerRegistry()
    registry.update(build_descriptor("core", "Core", MimirheimConfig, MIMIRHEIM_CONFIG_FORM_SPEC))
    return registry


@pytest.fixture
def server(registry: ConfigOwnerRegistry, client: MagicMock) -> Iterator[ConfigEditorServer]:
    instance = ConfigEditorServer(registry, client)
    yield instance
    instance._httpd.server_close()


def _hint(page: str, field_name: str) -> dict[str, str]:
    """Return the attributes of the hint that belongs to ``field_name``."""
    tag = re.search(rf'<p[^>]*data-topic-field="{re.escape(field_name)}"[^>]*>', page)
    assert tag is not None, f"No hint for {field_name}."
    return {name: html.unescape(value) for name, value in re.findall(r'([\w-]+)="([^"]*)"', tag[0])}


def _open(server: ConfigEditorServer) -> str:
    return server.handle_request("GET", "/owners/core", b"")[2].decode()


def _save(server: ConfigEditorServer, form: dict[str, str]) -> str:
    return server.handle_request("POST", "/owners/core", urllib.parse.urlencode(form).encode())[2].decode()


def test_a_topic_field_gets_its_template(server: ConfigEditorServer) -> None:
    page = _open(server)

    assert "/static/default-topic.js" in page
    assert _hint(page, "outputs.schedule")["data-default-topic"] == "{mqtt.topic_prefix}/strategy/schedule"
    shed = _hint(page, "pv_arrays.shed.topic_forecast")
    assert shed["data-default-topic"] == _FORECAST
    assert "data-saved-topic" not in shed


def test_the_template_for_a_new_entry_has_a_hint_as_well(server: ConfigEditorServer) -> None:
    assert _hint(_open(server), "pv_arrays.__new__.topic_forecast")["data-default-topic"] == _FORECAST


def test_a_list_of_topics_gets_a_hint(server: ConfigEditorServer) -> None:
    assert _hint(_open(server), "inputs.prices")["data-default-topic"] == "{mqtt.topic_prefix}/input/prices"


def test_other_fields_get_no_hint(server: ConfigEditorServer) -> None:
    assert 'data-topic-field="mqtt.host"' not in _open(server)


def test_an_emptied_field_means_the_default_topic(server: ConfigEditorServer) -> None:
    """A save removes the topic, so the hint does not mention the one in the file."""
    assert "data-saved-topic" not in _hint(_open(server), "pv_arrays.roof.topic_forecast")


def test_an_emptied_setting_in_a_topic_means_its_default(server: ConfigEditorServer) -> None:
    tag = re.search(r'<input[^>]*name="mqtt.topic_prefix"[^>]*>', _open(server))
    assert tag is not None
    assert 'data-when-empty="mimir"' in tag[0]


def test_an_older_program_keeps_the_saved_topic(
    server: ConfigEditorServer, registry: ConfigOwnerRegistry
) -> None:
    _make_older(registry)
    page = _open(server)

    assert _hint(page, "pv_arrays.roof.topic_forecast")["data-saved-topic"] == "own/topic"
    assert "data-when-empty" not in page


def _make_older(registry: ConfigOwnerRegistry) -> None:
    """Make the program one that cannot remove settings."""
    descriptor = registry.get("core")
    assert descriptor is not None
    del descriptor.json_schema["can_remove_settings"]


@pytest.mark.parametrize("success", [True, False])
def test_after_a_save_the_saved_topic_of_an_older_program_comes_from_the_file(
    server: ConfigEditorServer, registry: ConfigOwnerRegistry, client: MagicMock, success: bool
) -> None:
    """The form holds what was entered, which is not what the program has."""
    _make_older(registry)
    client.submit_validate_and_write.return_value = ValidateAndWriteResult(
        request_id="r", success=success, errors=[] if success else ["wrong"]
    )
    page = _save(server, {"pv_arrays.roof.max_power_kw": "5", "pv_arrays.roof.topic_forecast": ""})

    assert _hint(page, "pv_arrays.roof.topic_forecast")["data-saved-topic"] == "own/topic"


def test_an_unreadable_file_has_no_saved_topic(server: ConfigEditorServer, client: MagicMock) -> None:
    client.get_current_values.side_effect = InvalidConfigFileError(InvalidConfigFile(error="e", keep_as="k"))
    assert "data-saved-topic" not in _open(server)


def test_an_older_program_without_templates_gets_no_hints(
    server: ConfigEditorServer, registry: ConfigOwnerRegistry
) -> None:
    descriptor = registry.get("core")
    assert descriptor is not None
    del descriptor.json_schema["default_topics"]

    page = _open(server)

    assert "data-topic-field" not in page
    assert 'name="outputs.schedule"' in page
