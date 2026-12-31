"""No log line quotes a malformed message of the Config Service.

These messages hold a whole configuration, with its passwords. Every receiver
of them gets messages with a password and a fault here, and the tests search
the log at DEBUG for the password. The receivers are the Config Editor, a
helper, and mimirheim before and after it has a usable configuration.

What this module does not test:
- The configuration file at the start of a program. ``test_startup_hides_secrets.py``
  does that.
- The pages of the Config Editor. Its own ``test_server.py`` does that.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from config_editor.config import ConfigEditorConfig
from config_editor.mqtt_client import ConfigEditorMqttClient
from config_editor.registry import ConfigOwnerRegistry
from helper_common.config_owner import ConfigOwnerSupport
from pydantic import BaseModel, ConfigDict, field_validator

from mimirheim.config.schema import GridConfig, MimirheimConfig, MqttConfig
from mimirheim.core.readiness import ReadinessState
from mimirheim.io.awaiting_configuration import AwaitingConfigurationClient
from mimirheim.io.mqtt_client import MqttClient
from mimirheim_shared import config_service as protocol
from mimirheim_shared.formspec import FormSpec

_SECRET = "zebra7kiwi"

_MALFORMED = {
    "cut off": f'{{"request_id": "1", "values": {{"mqtt": {{"password": "{_SECRET}"',
    "not JSON": f"mqtt:\n  password: {_SECRET}\n",
    "wrong escape": f'{{"password": "{_SECRET}\\q"}}',
    "only text": f'"{_SECRET}"',
    "the configuration itself": f'{{"mqtt": {{"host": "broker", "password": "{_SECRET}"}}}}',
    "request_id missing": f'{{"values": {{"mqtt": {{"password": "{_SECRET}"}}}}}}',
    "request_id is a list": f'{{"request_id": ["{_SECRET}"], "values": {{}}}}',
    "values is text": f'{{"request_id": "1", "values": "{_SECRET}", "success": "{_SECRET}"}}',
    "values is a list": f'{{"request_id": "1", "values": ["password", "{_SECRET}"]}}',
    "unknown field": f'{{"request_id": "1", "values": {{}}, "success": true, "password": "{_SECRET}"}}',
    "wrong optional field": (
        f'{{"request_id": "1", "values": {{"password": "{_SECRET}"}}, "invalid_file": "{_SECRET}", '
        f'"remove": [{{"path": "{_SECRET}", "shown": "{_SECRET}"}}]}}'
    ),
    "not UTF-8": f'{{"request_id": "1", "password": "{_SECRET}\xe9"}}',
}


class _Refusing(BaseModel):
    """Settings with a validator that has a fault of its own, and quotes the value."""

    model_config = ConfigDict(extra="forbid")

    password: str = ""

    @field_validator("password")
    @classmethod
    def _look_up(cls, value: str) -> str:
        return {"known": value}[value] if value else value


def _editor(tmp_path: Path) -> Callable[[Any], None]:
    config = ConfigEditorConfig.model_validate({"mqtt": {"host": "broker", "client_id": "editor"}})
    client = ConfigEditorMqttClient(config, ConfigOwnerRegistry(), tmp_path / "config.yaml")
    return lambda message: client._on_message(MagicMock(), None, message)


def _helper(tmp_path: Path) -> Callable[[Any], None]:
    owner = ConfigOwnerSupport(
        owner_id="toy",
        display_name="Toy",
        model=_Refusing,
        form_spec=FormSpec(fields={}),
        config_path=tmp_path / "config.yaml",
    )
    return lambda message: owner.handle_message(MagicMock(), message)


def _mimirheim(tmp_path: Path) -> Callable[[Any], None]:
    config = MimirheimConfig(
        mqtt=MqttConfig(host="broker", client_id="mimir"),
        grid=GridConfig(import_limit_kw=10.0, export_limit_kw=5.0),
    )
    client = MqttClient(
        config, MagicMock(spec=ReadinessState), MagicMock(), MagicMock(), tmp_path / "config.yaml"
    )
    return lambda message: client._on_message(MagicMock(), None, message)


def _awaiting_mimirheim(tmp_path: Path) -> Callable[[Any], None]:
    client = AwaitingConfigurationClient(
        paho_client=MagicMock(),
        mqtt=MqttConfig(host="broker", client_id="mimir"),
        config_path=tmp_path / "config.yaml",
        detail="grid: Field required",
        on_restart_requested=MagicMock(),
    )
    return lambda message: client._on_message(MagicMock(), None, message)


_REQUESTS = {
    "validate_and_write": protocol.validate_and_write_request_topic,
    "get_current_values": protocol.get_current_values_request_topic,
    "restart_request": protocol.restart_request_topic,
}
_ANSWERS = {
    "Descriptor": protocol.descriptor_topic,
    "validate_and_write": protocol.validate_and_write_response_topic,
    "get_current_values": protocol.get_current_values_response_topic,
    "restart_request": protocol.restart_response_topic,
}

# Who receives, from or for which program, and the messages that it can get.
_RECEIVERS = {
    "config editor": (_editor, "nordpool", _ANSWERS),
    "config editor as a program": (_editor, "config-editor", _REQUESTS),
    "helper": (_helper, "toy", _REQUESTS),
    "mimirheim": (_mimirheim, "mimirheim-core", _REQUESTS),
    "mimirheim without a configuration": (_awaiting_mimirheim, "mimirheim-core", _REQUESTS),
}


def _message(topic: str, payload: bytes) -> SimpleNamespace:
    return SimpleNamespace(topic=topic, payload=payload, retain=False)


@pytest.mark.parametrize("fault", _MALFORMED)
@pytest.mark.parametrize(
    ("receiver", "kind"),
    [(receiver, kind) for receiver, (_, _, topics) in _RECEIVERS.items() for kind in topics],
)
def test_a_malformed_message_is_logged_without_its_text(
    receiver: str, kind: str, fault: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    make, owner_id, topics = _RECEIVERS[receiver]
    receive = make(tmp_path)

    with caplog.at_level(logging.DEBUG):
        receive(_message(topics[kind](owner_id), _MALFORMED[fault].encode("latin-1")))

    assert _SECRET not in caplog.text
    [record] = [record for record in caplog.records if record.levelno == logging.ERROR]
    line = record.getMessage()
    assert owner_id in line
    assert kind in line
    assert any(
        error in line for error in ("Invalid JSON", "Field required", "Input should be", "Extra inputs")
    )


@pytest.mark.parametrize("kind", ["validate_and_write", "get_current_values", "restart_request"])
def test_an_answer_that_nobody_waits_for_is_not_quoted(
    kind: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    more = {"validate_and_write": ', "success": true', "get_current_values": ', "values": {}'}.get(kind, "")
    payload = f'{{"request_id": "{_SECRET}"{more}}}'.encode()

    with caplog.at_level(logging.DEBUG):
        _editor(tmp_path)(_message(_ANSWERS[kind]("nordpool"), payload))

    assert "nobody waits" in caplog.text
    assert _SECRET not in caplog.text


def test_a_fault_in_a_program_is_logged_with_its_place_and_not_the_value(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    request = protocol.ValidateAndWriteRequest(request_id="1", values={"password": _SECRET})

    _helper(tmp_path)(
        _message(protocol.validate_and_write_request_topic("toy"), request.model_dump_json().encode())
    )

    assert "KeyError" in caplog.text
    assert "in _look_up" in caplog.text
    assert _SECRET not in caplog.text
