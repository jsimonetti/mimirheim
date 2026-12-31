"""Tests for the Config Service protocol's pure building blocks.

mimirheim_shared never touches an MQTT client (see config_service.py's module
docstring): these tests only exercise the pure topic-naming, Descriptor/
OperationalState/RestartRequest/RestartResponse construction, payload
serialisation, and the generic ``handle_validate_and_write``/
``handle_get_current_values`` sequences. Each Config Owner's own test suite
covers wiring these onto an actual (faked) MQTT client.
"""

from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from ruamel.yaml import YAML

from mimirheim_shared.config_service import (
    CLEARING_PAYLOAD,
    Descriptor,
    GetCurrentValuesRequest,
    GetCurrentValuesResult,
    InvalidConfigFile,
    OperationalState,
    RestartRequest,
    RestartResponse,
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
    build_descriptor,
    descriptor_payload,
    descriptor_topic,
    get_current_values_request_topic,
    get_current_values_response_topic,
    get_current_values_result_payload,
    handle_get_current_values,
    handle_validate_and_write,
    operational_state_payload,
    restart_request_topic,
    restart_response_payload,
    restart_response_topic,
    state_topic,
    validate_and_write_request_topic,
    validate_and_write_response_topic,
    validate_and_write_result_payload,
)
from mimirheim_shared.field_shape import FieldShape
from mimirheim_shared.formspec import FieldSpec, FormSpec, resolve_field_shapes

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "sample_config.yaml"


class _ToyModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capacity_kwh: float


_TOY_FORM_SPEC = FormSpec(
    fields={"capacity_kwh": FieldSpec(label="Capacity", description="Usable capacity in kWh.")}
)


class _ToyMqtt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str
    port: int = 1883


class _ToyBattery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capacity_kwh: float


class _ToyConfig(BaseModel):
    """Shaped to match tests/unit/fixtures/sample_config.yaml."""

    model_config = ConfigDict(extra="forbid")

    mqtt: _ToyMqtt
    battery: _ToyBattery


class _ToyConfigWithNamedCollection(BaseModel):
    """Adds a Named Collection (``batteries``) alongside the plain nested
    ``mqtt`` object, for the collection-resize round-trip tests below."""

    model_config = ConfigDict(extra="forbid")

    mqtt: _ToyMqtt
    batteries: dict[str, _ToyBattery]


def test_descriptor_topic_is_well_known_and_owner_scoped() -> None:
    assert descriptor_topic("mimirheim-core") == "mimir/config-service/mimirheim-core/descriptor"
    assert descriptor_topic("nordpool") == "mimir/config-service/nordpool/descriptor"


def test_topic_root_prefix_defaults_to_mimir_when_mqtt_prefix_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MQTT_PREFIX", raising=False)
    assert descriptor_topic("nordpool") == "mimir/config-service/nordpool/descriptor"


def test_topic_root_prefix_uses_mqtt_prefix_override_when_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MQTT_PREFIX", "custom-prefix")
    assert descriptor_topic("nordpool") == "custom-prefix/config-service/nordpool/descriptor"


def test_clearing_payload_is_empty() -> None:
    assert CLEARING_PAYLOAD == b""


def test_build_descriptor_carries_schema_and_form_spec() -> None:
    descriptor = build_descriptor("toy-owner", "Toy Owner", _ToyModel, _TOY_FORM_SPEC)

    assert isinstance(descriptor, Descriptor)
    assert descriptor.owner_id == "toy-owner"
    assert descriptor.display_name == "Toy Owner"
    assert descriptor.json_schema == _ToyModel.model_json_schema() | {
        "can_remove_settings": True,
        "can_rename_entries": True,
    }
    # build_descriptor resolves each field's effective Field Shape onto the
    # FormSpec it publishes (see resolve_field_shapes); the raw, unresolved
    # _TOY_FORM_SPEC no longer compares equal to what crosses the wire.
    assert descriptor.form_spec == resolve_field_shapes(_ToyModel, _TOY_FORM_SPEC)
    assert descriptor.form_spec.fields["capacity_kwh"].shape is FieldShape.SCALAR


def test_descriptor_payload_round_trips_as_json() -> None:
    descriptor = build_descriptor("toy-owner", "Toy Owner", _ToyModel, _TOY_FORM_SPEC)

    payload = descriptor_payload(descriptor)

    assert isinstance(payload, bytes)
    assert Descriptor.model_validate_json(payload) == descriptor


def test_validate_and_write_request_topic_is_well_known_and_owner_scoped() -> None:
    assert (
        validate_and_write_request_topic("mimirheim-core")
        == "mimir/config-service/mimirheim-core/validate_and_write/request"
    )
    assert (
        validate_and_write_request_topic("nordpool")
        == "mimir/config-service/nordpool/validate_and_write/request"
    )


def test_validate_and_write_response_topic_is_well_known_and_owner_scoped() -> None:
    assert (
        validate_and_write_response_topic("mimirheim-core")
        == "mimir/config-service/mimirheim-core/validate_and_write/response"
    )
    assert (
        validate_and_write_response_topic("nordpool")
        == "mimir/config-service/nordpool/validate_and_write/response"
    )


def test_validate_and_write_request_round_trips_as_json() -> None:
    request = ValidateAndWriteRequest(request_id="req-1", values={"capacity_kwh": 12.0})

    payload = request.model_dump_json().encode("utf-8")

    assert ValidateAndWriteRequest.model_validate_json(payload) == request


def test_validate_and_write_result_payload_round_trips_as_json_on_success() -> None:
    result = ValidateAndWriteResult(request_id="req-1", success=True)

    payload = validate_and_write_result_payload(result)

    assert isinstance(payload, bytes)
    assert ValidateAndWriteResult.model_validate_json(payload) == result
    assert ValidateAndWriteResult.model_validate_json(payload).errors == []


def test_validate_and_write_result_payload_round_trips_as_json_on_failure() -> None:
    result = ValidateAndWriteResult(
        request_id="req-1", success=False, errors=["capacity_kwh: field required"]
    )

    payload = validate_and_write_result_payload(result)

    assert ValidateAndWriteResult.model_validate_json(payload) == result


class TestHandleValidateAndWrite:
    def test_valid_candidate_values_are_written_and_success_is_published(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(FIXTURE_PATH.read_text())
        request = ValidateAndWriteRequest(
            request_id="req-1", values={"battery": {"capacity_kwh": 15.0}}
        )

        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, _ToyConfig
        )

        result = ValidateAndWriteResult.model_validate_json(response)
        assert result == ValidateAndWriteResult(request_id="req-1", success=True)

        yaml = YAML()
        with config_path.open() as fh:
            written = yaml.load(fh)
        assert written["battery"]["capacity_kwh"] == 15.0
        # Sibling values and comments untouched by this request survive.
        assert written["mqtt"]["host"] == "localhost"
        raw = config_path.read_text()
        assert "# Top-level system configuration" in raw
        assert "# broker address" in raw

    def test_partial_candidate_values_are_merged_with_on_disk_values_before_validation(
        self, tmp_path: Path
    ) -> None:
        """A submission touching only one section must validate against the
        merged result, not against the submission in isolation: the fixture's
        on-disk mqtt section (required by _ToyConfig but absent here) must
        still count."""
        config_path = tmp_path / "config.yaml"
        config_path.write_text(FIXTURE_PATH.read_text())
        request = ValidateAndWriteRequest(
            request_id="req-3", values={"battery": {"capacity_kwh": 15.0}}
        )

        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, _ToyConfig
        )

        result = ValidateAndWriteResult.model_validate_json(response)
        assert result == ValidateAndWriteResult(request_id="req-3", success=True)

    def test_written_values_are_pydantic_coerced_not_the_raw_submission(
        self, tmp_path: Path
    ) -> None:
        """A Config Editor submits JSON-compatible values (e.g. a string from
        an HTML form field), not necessarily the type the model stores. The
        write-through must use the model's coerced value, not the raw string,
        or the on-disk YAML ends up with the wrong type."""
        config_path = tmp_path / "config.yaml"
        config_path.write_text(FIXTURE_PATH.read_text())
        request = ValidateAndWriteRequest(
            request_id="req-4", values={"battery": {"capacity_kwh": "15.0"}}
        )

        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, _ToyConfig
        )

        result = ValidateAndWriteResult.model_validate_json(response)
        assert result == ValidateAndWriteResult(request_id="req-4", success=True)

        yaml = YAML()
        with config_path.open() as fh:
            written = yaml.load(fh)
        assert written["battery"]["capacity_kwh"] == 15.0
        assert isinstance(written["battery"]["capacity_kwh"], float)

    def test_invalid_candidate_values_are_rejected_and_nothing_is_written(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(FIXTURE_PATH.read_text())
        original = config_path.read_text()
        request = ValidateAndWriteRequest(
            request_id="req-2", values={"battery": {"capacity_kwh": "not-a-number"}}
        )

        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, _ToyConfig
        )

        result = ValidateAndWriteResult.model_validate_json(response)
        assert result.request_id == "req-2"
        assert result.success is False
        assert result.errors
        assert config_path.read_text() == original

    def test_malformed_request_envelope_raises(self, tmp_path: Path) -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(FIXTURE_PATH.read_text())

        with pytest.raises(ValidationError):
            handle_validate_and_write(b"not json", config_path, _ToyConfig)

    def test_a_named_collection_submitted_with_a_different_key_set_replaces_the_whole_field(
        self, tmp_path: Path
    ) -> None:
        """Ticket 06's own round-trip criterion: an entry removed, added, or
        renamed leaves the Named Collection resized on disk, not just merged
        on top of the stale on-disk keys (ADR-0008)."""
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            "mqtt:\n  host: localhost\n"
            "batteries:\n"
            "  battery_main:\n    capacity_kwh: 10.0\n"
            "  battery_old:\n    capacity_kwh: 1.0\n"
        )
        request = ValidateAndWriteRequest(
            request_id="req-5",
            values={
                "batteries": {
                    "battery_main": {"capacity_kwh": 12.0},
                    "battery_new": {"capacity_kwh": 5.0},
                }
            },
        )

        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, _ToyConfigWithNamedCollection
        )

        result = ValidateAndWriteResult.model_validate_json(response)
        assert result == ValidateAndWriteResult(request_id="req-5", success=True)

        yaml = YAML()
        with config_path.open() as fh:
            written = yaml.load(fh)
        assert written["batteries"] == {
            "battery_main": {"capacity_kwh": 12.0},
            "battery_new": {"capacity_kwh": 5.0},
        }
        assert "battery_old" not in written["batteries"]
        # Unrelated sibling field survives untouched.
        assert written["mqtt"]["host"] == "localhost"


class TestHandleValidateAndWriteWithEnvOverrides:
    """Reproduces the reported bug: a Config Owner started with a required
    field (e.g. mqtt.host) supplied only by the environment runs fine, but
    saving an unrelated field via the Config Service previously failed with
    "mqtt.host: Field required" because handle_validate_and_write merged
    Candidate Values onto the raw on-disk file, which never carries a value
    the environment supplies instead. apply_env_overrides lets validation see
    the same effective configuration the Config Owner's own daemon runs on."""

    @staticmethod
    def _inject_host(raw: dict) -> dict:
        raw["mqtt"] = {**raw.get("mqtt", {}), "host": "broker.local"}
        return raw

    def test_env_supplied_required_field_satisfies_validation_without_being_in_the_submission(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text("battery:\n  capacity_kwh: 5.0\n")
        request = ValidateAndWriteRequest(
            request_id="req-6", values={"battery": {"capacity_kwh": 7.0}}
        )

        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"),
            config_path,
            _ToyConfig,
            self._inject_host,
        )

        result = ValidateAndWriteResult.model_validate_json(response)
        assert result == ValidateAndWriteResult(request_id="req-6", success=True)

        yaml = YAML()
        with config_path.open() as fh:
            written = yaml.load(fh)
        assert written["battery"]["capacity_kwh"] == 7.0
        # The env-supplied host is used only to satisfy validation; it must
        # not leak into the file, or a plain Docker deployment without that
        # environment variable would silently gain a broker credential.
        assert "mqtt" not in written

    def test_missing_config_file_still_validates_via_env_overrides(self, tmp_path: Path) -> None:
        config_path = tmp_path / "config.yaml"
        request = ValidateAndWriteRequest(
            request_id="req-7", values={"battery": {"capacity_kwh": 3.0}}
        )

        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"),
            config_path,
            _ToyConfig,
            self._inject_host,
        )

        result = ValidateAndWriteResult.model_validate_json(response)
        assert result == ValidateAndWriteResult(request_id="req-7", success=True)

    def test_explicitly_submitted_value_takes_precedence_over_env_override(
        self, tmp_path: Path
    ) -> None:
        """A Candidate Value the user actively submits for a field the
        environment also supplies must win and be written: they are choosing
        that value right now, in this request."""
        config_path = tmp_path / "config.yaml"
        config_path.write_text("battery:\n  capacity_kwh: 5.0\n")
        request = ValidateAndWriteRequest(
            request_id="req-8",
            values={"mqtt": {"host": "explicit.example"}, "battery": {"capacity_kwh": 5.0}},
        )

        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"),
            config_path,
            _ToyConfig,
            self._inject_host,
        )

        result = ValidateAndWriteResult.model_validate_json(response)
        assert result == ValidateAndWriteResult(request_id="req-8", success=True)

        yaml = YAML()
        with config_path.open() as fh:
            written = yaml.load(fh)
        assert written["mqtt"]["host"] == "explicit.example"

    def test_without_apply_env_overrides_the_same_submission_still_fails(
        self, tmp_path: Path
    ) -> None:
        """Confirms the default (``apply_env_overrides=None``) is unchanged:
        every existing caller that does not pass it keeps today's behaviour."""
        config_path = tmp_path / "config.yaml"
        config_path.write_text("battery:\n  capacity_kwh: 5.0\n")
        request = ValidateAndWriteRequest(
            request_id="req-9", values={"battery": {"capacity_kwh": 7.0}}
        )

        response = handle_validate_and_write(
            request.model_dump_json().encode("utf-8"), config_path, _ToyConfig
        )

        result = ValidateAndWriteResult.model_validate_json(response)
        assert result.success is False
        assert any("mqtt" in error for error in result.errors)


def test_get_current_values_request_topic_is_well_known_and_owner_scoped() -> None:
    assert (
        get_current_values_request_topic("mimirheim-core")
        == "mimir/config-service/mimirheim-core/get_current_values/request"
    )
    assert (
        get_current_values_request_topic("nordpool")
        == "mimir/config-service/nordpool/get_current_values/request"
    )


def test_get_current_values_response_topic_is_well_known_and_owner_scoped() -> None:
    assert (
        get_current_values_response_topic("mimirheim-core")
        == "mimir/config-service/mimirheim-core/get_current_values/response"
    )
    assert (
        get_current_values_response_topic("nordpool")
        == "mimir/config-service/nordpool/get_current_values/response"
    )


def test_get_current_values_request_round_trips_as_json() -> None:
    request = GetCurrentValuesRequest(request_id="req-1")

    payload = request.model_dump_json().encode("utf-8")

    assert GetCurrentValuesRequest.model_validate_json(payload) == request


def test_get_current_values_result_payload_round_trips_as_json() -> None:
    result = GetCurrentValuesResult(request_id="req-1", values={"battery": {"capacity_kwh": 15.0}})

    payload = get_current_values_result_payload(result)

    assert isinstance(payload, bytes)
    assert GetCurrentValuesResult.model_validate_json(payload) == result


class TestHandleGetCurrentValues:
    def test_returns_the_current_on_disk_values(self, tmp_path: Path) -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(FIXTURE_PATH.read_text())
        request = GetCurrentValuesRequest(request_id="req-1")

        response = handle_get_current_values(request.model_dump_json().encode("utf-8"), config_path)

        result = GetCurrentValuesResult.model_validate_json(response)
        assert result.request_id == "req-1"
        assert result.values["mqtt"]["host"] == "localhost"
        assert result.values["battery"]["capacity_kwh"] == 10.0

    def test_returns_empty_values_when_config_file_does_not_exist(self, tmp_path: Path) -> None:
        config_path = tmp_path / "does-not-exist.yaml"
        request = GetCurrentValuesRequest(request_id="req-2")

        response = handle_get_current_values(request.model_dump_json().encode("utf-8"), config_path)

        result = GetCurrentValuesResult.model_validate_json(response)
        assert result == GetCurrentValuesResult(request_id="req-2", values={})

    def test_malformed_request_envelope_raises(self, tmp_path: Path) -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text(FIXTURE_PATH.read_text())

        with pytest.raises(ValidationError):
            handle_get_current_values(b"not json", config_path)


class TestInvalidConfigFile:
    """A file that is not valid YAML is reported, and replaced only on request (ADR-0016)."""

    _BROKEN = "mqtt:\n  host: broker  # my note\n  password: hunter2\n  b: }\n"
    _KEPT = "config.yaml.invalid-1"
    _VALUES = {"mqtt": {"host": "new"}, "battery": {"capacity_kwh": "5"}}

    @pytest.fixture
    def config_path(self, tmp_path: Path) -> Path:
        path = tmp_path / "config.yaml"
        path.write_text(self._BROKEN)
        return path

    def _save(self, config_path: Path, keep_as: str | None, values: dict | None = None) -> ValidateAndWriteResult:
        request = ValidateAndWriteRequest(
            request_id="req-1",
            values=self._VALUES if values is None else values,
            keep_invalid_file_as=keep_as,
        )
        response = handle_validate_and_write(request.model_dump_json().encode(), config_path, _ToyConfig)
        return ValidateAndWriteResult.model_validate_json(response)

    def test_the_error_and_the_name_for_the_old_file_are_reported(self, config_path: Path) -> None:
        response = handle_get_current_values(b'{"request_id": "req-1"}', config_path)

        result = GetCurrentValuesResult.model_validate_json(response)
        assert result.values == {}
        assert result.invalid_file is not None
        assert "line 4, column 6" in result.invalid_file.error
        assert result.invalid_file.keep_as == self._KEPT
        assert b"hunter2" not in response

    def test_an_older_program_or_editor_sees_the_same_messages_while_the_file_is_valid(
        self, config_path: Path
    ) -> None:
        """Both sides refuse unknown fields, so a new field is sent only when it is needed."""
        config_path.write_text("a: null\n")
        response = handle_get_current_values(b'{"request_id": "req-1"}', config_path)
        assert response == b'{"request_id":"req-1","values":{"a":null}}'
        request = ValidateAndWriteRequest(request_id="req-1", values={"a": None})
        assert request.model_dump_json() == '{"request_id":"req-1","values":{"a":null}}'

    def test_a_save_without_the_choice_is_refused_with_the_error(self, config_path: Path) -> None:
        """This is what an older editor sends: it cannot show the warning."""
        result = self._save(config_path, None)

        assert not result.success
        assert "line 4, column 6" in result.errors[0]
        assert "Nothing was saved" in result.errors[0]
        assert config_path.read_text() == self._BROKEN
        assert len(list(config_path.parent.iterdir())) == 1

    def test_a_save_with_the_choice_writes_only_the_new_values_and_keeps_the_file(
        self, config_path: Path
    ) -> None:
        assert self._save(config_path, self._KEPT).success

        assert YAML(typ="safe").load(config_path) == {
            "mqtt": {"host": "new"},
            "battery": {"capacity_kwh": 5.0},
        }
        assert (config_path.parent / self._KEPT).read_text() == self._BROKEN

    def test_invalid_values_change_nothing(self, config_path: Path) -> None:
        result = self._save(config_path, self._KEPT, {"mqtt": {"host": "new"}})

        assert not result.success
        assert config_path.read_text() == self._BROKEN
        assert len(list(config_path.parent.iterdir())) == 1

    @pytest.mark.parametrize("name", ["config.yaml.invalid-2", "config.yaml", "../elsewhere", ""])
    def test_only_the_reported_name_is_accepted(self, config_path: Path, name: str) -> None:
        result = self._save(config_path, name)

        assert not result.success
        assert "Reload" in result.errors[0]
        assert config_path.read_text() == self._BROKEN
        assert len(list(config_path.parent.iterdir())) == 1

    def test_a_file_that_was_repaired_meanwhile_is_not_replaced(self, config_path: Path) -> None:
        config_path.write_text("mqtt:\n  host: repaired\n")

        result = self._save(config_path, self._KEPT)

        assert not result.success
        assert "Reload" in result.errors[0]
        assert config_path.read_text() == "mqtt:\n  host: repaired\n"

    def test_a_failure_to_write_is_answered(self, config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*_args: object) -> None:
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("os.replace", fail)
        result = self._save(config_path, self._KEPT)

        assert not result.success
        assert "No space left on device" in result.errors[0]
        assert config_path.read_text() == self._BROKEN

    def test_a_repeated_setting_is_answered_without_a_quote(self, config_path: Path) -> None:
        """PyYAML reads the last of the two, but ruamel.yaml refuses to change such a file."""
        text = "mqtt:\n  host: hunter1\n  host: hunter2\n"
        config_path.write_text(text)
        result = self._save(config_path, None)

        assert not result.success
        assert "line 3" in result.errors[0]
        assert "hunter" not in result.errors[0]
        assert config_path.read_text() == text

    def test_the_reported_error_round_trips(self) -> None:
        result = GetCurrentValuesResult(
            request_id="r", values={}, invalid_file=InvalidConfigFile(error="e", keep_as="k")
        )
        assert GetCurrentValuesResult.model_validate_json(get_current_values_result_payload(result)) == result


def test_state_topic_is_well_known_and_owner_scoped() -> None:
    assert state_topic("mimirheim-core") == "mimir/config-service/mimirheim-core/state"
    assert state_topic("nordpool") == "mimir/config-service/nordpool/state"


def test_operational_state_payload_round_trips_as_json_when_awaiting_configuration() -> None:
    state = OperationalState(state="awaiting_configuration", detail="no configuration file found")

    payload = operational_state_payload(state)

    assert isinstance(payload, bytes)
    assert OperationalState.model_validate_json(payload) == state


def test_operational_state_payload_round_trips_as_json_when_operational() -> None:
    state = OperationalState(state="operational")

    payload = operational_state_payload(state)

    assert OperationalState.model_validate_json(payload) == state
    assert OperationalState.model_validate_json(payload).detail is None


def test_operational_state_rejects_an_unknown_state_literal() -> None:
    with pytest.raises(ValidationError):
        OperationalState(state="degraded")


def test_restart_request_topic_is_well_known_and_owner_scoped() -> None:
    assert restart_request_topic("mimirheim-core") == "mimir/config-service/mimirheim-core/restart/request"
    assert restart_request_topic("nordpool") == "mimir/config-service/nordpool/restart/request"


def test_restart_response_topic_is_well_known_and_owner_scoped() -> None:
    assert (
        restart_response_topic("mimirheim-core") == "mimir/config-service/mimirheim-core/restart/response"
    )
    assert restart_response_topic("nordpool") == "mimir/config-service/nordpool/restart/response"


def test_restart_request_round_trips_as_json() -> None:
    request = RestartRequest(request_id="req-1")

    payload = request.model_dump_json().encode("utf-8")

    assert RestartRequest.model_validate_json(payload) == request


def test_restart_response_payload_round_trips_as_json() -> None:
    response = RestartResponse(request_id="req-1")

    payload = restart_response_payload(response)

    assert isinstance(payload, bytes)
    assert RestartResponse.model_validate_json(payload) == response
