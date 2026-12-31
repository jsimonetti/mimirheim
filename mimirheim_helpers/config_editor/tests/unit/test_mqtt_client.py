"""Unit tests for config_editor.mqtt_client.ConfigEditorMqttClient.

Fakes the paho message per the pattern in `tests/unit/test_mqtt_client.py`
(mimirheim core): constructs `MagicMock` messages directly and asserts on the
resulting `ConfigOwnerRegistry` state, with no real broker connection.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from helper_common.config import MqttConfig
from mimirheim_shared.config_service import (
    CLEARING_PAYLOAD,
    GetCurrentValuesRequest,
    GetCurrentValuesResult,
    InvalidConfigFile,
    RemovedSetting,
    RenamedEntry,
    RestartRequest,
    RestartResponse,
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    build_descriptor,
    descriptor_payload,
    get_current_values_response_topic,
    get_current_values_result_payload,
    restart_response_payload,
    restart_response_topic,
    validate_and_write_response_topic,
    validate_and_write_result_payload,
)
from mimirheim_shared.formspec import FieldSpec, FormSpec
from pydantic import BaseModel, ConfigDict

from config_editor.mqtt_client import ConfigEditorMqttClient
from config_editor.registry import ConfigOwnerRegistry
from config_editor.server import InvalidConfigFileError, UnreadableConfigFileError

# Never actually read in these tests: none of them exercise the Config
# Editor's own Config Owner behaviour (config_editor as a Config Owner of
# itself, see test_config_owner_wiring.py), only its role discovering and
# proxying requests to other helpers' owners.
_CONFIG_PATH = Path("config-editor-test.yaml")


class _FakeOwnerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False


_FAKE_FORM_SPEC = FormSpec(fields={"enabled": FieldSpec(label="Enabled", description="Enabled.")})


def _make_config() -> object:
    class _Config:
        mqtt = MqttConfig(host="localhost", client_id="test-config-editor")

    return _Config()


def _message(topic: str, payload: bytes) -> MagicMock:
    message = MagicMock()
    message.topic = topic
    message.payload = payload
    return message


def test_on_message_registers_a_valid_descriptor() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    descriptor = build_descriptor("nordpool", "Nordpool prices", _FakeOwnerConfig, _FAKE_FORM_SPEC)
    payload = descriptor_payload(descriptor)

    client._on_message(MagicMock(), None, _message("mimirheim/config-service/nordpool/descriptor", payload))

    assert registry.get("nordpool") == descriptor


def test_on_message_removes_owner_on_clearing_payload() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    descriptor = build_descriptor("nordpool", "Nordpool prices", _FakeOwnerConfig, _FAKE_FORM_SPEC)
    registry.update(descriptor)

    client._on_message(
        MagicMock(), None, _message("mimirheim/config-service/nordpool/descriptor", CLEARING_PAYLOAD)
    )

    assert registry.get("nordpool") is None


def test_on_message_discards_malformed_payload_without_raising() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)

    client._on_message(
        MagicMock(), None, _message("mimirheim/config-service/nordpool/descriptor", b"not json")
    )

    assert registry.get("nordpool") is None


def _fake_publish_replying_with(
    client: ConfigEditorMqttClient, success: bool, errors: list[str] | None = None
) -> Callable[[str, bytes, int], None]:
    """Builds a publish side_effect that immediately delivers a canned response.

    Registering the pending request happens before `submit_validate_and_write`
    calls `publish` (see its implementation), so by the time this side_effect
    runs, `client._on_message` can already find and set it — no real thread or
    broker required to exercise the full request/response round trip.
    """

    def _publish(topic: str, payload: bytes, qos: int = 0) -> None:
        request = ValidateAndWriteRequest.model_validate_json(payload)
        response = ValidateAndWriteResult(request_id=request.request_id, success=success, errors=errors or [])
        client._on_message(
            MagicMock(),
            None,
            _message(validate_and_write_response_topic("mimirheim-core"), validate_and_write_result_payload(response)),
        )

    return _publish


def test_submit_validate_and_write_returns_the_owners_result() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    client._client.publish = MagicMock(side_effect=_fake_publish_replying_with(client, success=True))

    result = client.submit_validate_and_write("mimirheim-core", {"grid": {"import_limit_kw": 17}})

    assert result.success is True
    assert client._pending == {}


def test_submit_validate_and_write_surfaces_validation_errors() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    client._client.publish = MagicMock(
        side_effect=_fake_publish_replying_with(client, success=False, errors=["grid: field required"])
    )

    result = client.submit_validate_and_write("mimirheim-core", {})

    assert result.success is False
    assert result.errors == ["grid: field required"]


def test_submit_validate_and_write_times_out_when_no_response_arrives() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    client._client.publish = MagicMock()

    with pytest.raises(TimeoutError):
        client.submit_validate_and_write("mimirheim-core", {}, timeout=0.05)

    assert client._pending == {}


def test_on_message_discards_malformed_validate_and_write_response_without_raising() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)

    client._on_message(
        MagicMock(),
        None,
        _message(validate_and_write_response_topic("mimirheim-core"), b"not json"),
    )

    assert client._pending == {}


def test_on_message_ignores_response_for_unknown_request_id() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    response = ValidateAndWriteResult(request_id="unknown-request-id", success=True)

    client._on_message(
        MagicMock(),
        None,
        _message(validate_and_write_response_topic("mimirheim-core"), validate_and_write_result_payload(response)),
    )

    assert client._pending == {}


def _fake_publish_replying_with_current_values(
    client: ConfigEditorMqttClient, values: dict
) -> Callable[[str, bytes, int], None]:
    def _publish(topic: str, payload: bytes, qos: int = 0) -> None:
        request = GetCurrentValuesRequest.model_validate_json(payload)
        response = GetCurrentValuesResult(request_id=request.request_id, values=values)
        client._on_message(
            MagicMock(),
            None,
            _message(
                get_current_values_response_topic("mimirheim-core"),
                get_current_values_result_payload(response),
            ),
        )

    return _publish


def test_get_current_values_returns_the_owners_current_values() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    client._client.publish = MagicMock(
        side_effect=_fake_publish_replying_with_current_values(client, {"grid": {"import_limit_kw": 17}})
    )

    values = client.get_current_values("mimirheim-core")

    assert values == {"grid": {"import_limit_kw": 17}}
    assert client._pending == {}


def test_get_current_values_raises_when_the_owners_file_is_not_valid_yaml() -> None:
    client = ConfigEditorMqttClient(_make_config(), ConfigOwnerRegistry(), _CONFIG_PATH)
    invalid_file = InvalidConfigFile(error="error at line 3", keep_as="nordpool.yaml.invalid-1")

    def _publish(topic: str, payload: bytes, qos: int = 0) -> None:
        request = GetCurrentValuesRequest.model_validate_json(payload)
        response = GetCurrentValuesResult(request_id=request.request_id, values={}, invalid_file=invalid_file)
        client._on_message(
            MagicMock(),
            None,
            _message(get_current_values_response_topic("nordpool"), get_current_values_result_payload(response)),
        )

    client._client.publish = MagicMock(side_effect=_publish)

    with pytest.raises(InvalidConfigFileError) as caught:
        client.get_current_values("nordpool")

    assert caught.value.invalid_file == invalid_file
    assert client._pending == {}


def test_get_current_values_raises_when_the_owner_cannot_read_its_file() -> None:
    client = ConfigEditorMqttClient(_make_config(), ConfigOwnerRegistry(), _CONFIG_PATH)

    def _publish(topic: str, payload: bytes, qos: int = 0) -> None:
        request = GetCurrentValuesRequest.model_validate_json(payload)
        response = GetCurrentValuesResult(request_id=request.request_id, values={}, read_error="No access.")
        client._on_message(
            MagicMock(),
            None,
            _message(get_current_values_response_topic("nordpool"), get_current_values_result_payload(response)),
        )

    client._client.publish = MagicMock(side_effect=_publish)

    with pytest.raises(UnreadableConfigFileError, match="No access."):
        client.get_current_values("nordpool")


def test_the_choice_to_replace_a_file_is_sent_only_when_it_is_made() -> None:
    """An older Config Owner refuses a request with a field that it does not know."""
    client = ConfigEditorMqttClient(_make_config(), ConfigOwnerRegistry(), _CONFIG_PATH)
    client._client.publish = MagicMock()

    for keep_as in (None, "nordpool.yaml.invalid-1"):
        with pytest.raises(TimeoutError):
            client.submit_validate_and_write("nordpool", {}, timeout=0.01, keep_invalid_file_as=keep_as)

    plain, replacing = (json.loads(call.args[1]) for call in client._client.publish.call_args_list)
    assert set(plain) == {"request_id", "values"}
    assert replacing["keep_invalid_file_as"] == "nordpool.yaml.invalid-1"


def test_settings_to_remove_are_sent_with_the_value_that_the_user_saw() -> None:
    client = ConfigEditorMqttClient(_make_config(), ConfigOwnerRegistry(), _CONFIG_PATH)
    client._client.publish = MagicMock()

    with pytest.raises(TimeoutError):
        client.submit_validate_and_write(
            "nordpool", {}, timeout=0.01, remove=[RemovedSetting(path=["mqtt", "port"], shown=1883)]
        )

    request = json.loads(client._client.publish.call_args.args[1])
    assert request["remove"] == [{"path": ["mqtt", "port"], "shown": 1883}]


def test_renamed_entries_are_sent_with_their_old_name() -> None:
    client = ConfigEditorMqttClient(_make_config(), ConfigOwnerRegistry(), _CONFIG_PATH)
    client._client.publish = MagicMock()

    with pytest.raises(TimeoutError):
        client.submit_validate_and_write(
            "nordpool", {}, timeout=0.01, renamed=[RenamedEntry(path=["devices", "roof"], was="shed")]
        )

    request = json.loads(client._client.publish.call_args.args[1])
    assert request["renamed"] == [{"path": ["devices", "roof"], "was": "shed"}]


def test_get_current_values_times_out_when_no_response_arrives() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    client._client.publish = MagicMock()

    with pytest.raises(TimeoutError):
        client.get_current_values("mimirheim-core", timeout=0.05)

    assert client._pending == {}


def test_on_message_discards_malformed_get_current_values_response_without_raising() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)

    client._on_message(
        MagicMock(),
        None,
        _message(get_current_values_response_topic("mimirheim-core"), b"not json"),
    )

    assert client._pending == {}


def test_on_message_ignores_get_current_values_response_for_unknown_request_id() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    response = GetCurrentValuesResult(request_id="unknown-request-id", values={})

    client._on_message(
        MagicMock(),
        None,
        _message(
            get_current_values_response_topic("mimirheim-core"),
            get_current_values_result_payload(response),
        ),
    )

    assert client._pending == {}


def _fake_publish_replying_to_restart_request(
    client: ConfigEditorMqttClient,
) -> Callable[[str, bytes, int], None]:
    def _publish(topic: str, payload: bytes, qos: int = 0) -> None:
        request = RestartRequest.model_validate_json(payload)
        response = RestartResponse(request_id=request.request_id)
        client._on_message(
            MagicMock(),
            None,
            _message(restart_response_topic("nordpool"), restart_response_payload(response)),
        )

    return _publish


def test_submit_restart_request_returns_the_owners_acknowledgement() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    client._client.publish = MagicMock(side_effect=_fake_publish_replying_to_restart_request(client))

    result = client.submit_restart_request("nordpool")

    assert isinstance(result, RestartResponse)
    assert client._pending == {}


def test_submit_restart_request_times_out_when_no_response_arrives() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    client._client.publish = MagicMock()

    with pytest.raises(TimeoutError):
        client.submit_restart_request("nordpool", timeout=0.05)

    assert client._pending == {}


def test_on_message_discards_malformed_restart_response_without_raising() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)

    client._on_message(
        MagicMock(),
        None,
        _message(restart_response_topic("nordpool"), b"not json"),
    )

    assert client._pending == {}


def test_on_message_ignores_restart_response_for_unknown_request_id() -> None:
    registry = ConfigOwnerRegistry()
    client = ConfigEditorMqttClient(_make_config(), registry, _CONFIG_PATH)
    response = RestartResponse(request_id="unknown-request-id")

    client._on_message(
        MagicMock(),
        None,
        _message(restart_response_topic("nordpool"), restart_response_payload(response)),
    )

    assert client._pending == {}
