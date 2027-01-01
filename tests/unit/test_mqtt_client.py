"""Unit tests for trigger debouncing in mimirheim.io.mqtt_client.MqttClient.

Tests verify that two triggers arriving within the 5-second debounce window
result in only one solve being queued, and that a trigger arriving after the
window expires is allowed through.
"""
from __future__ import annotations

import logging
import queue
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from ruamel.yaml import YAML

from mimirheim.config.schema import (
    BatteryConfig,
    BatteryInputsConfig,
    EfficiencySegment,
    GridConfig,
    InputsConfig,
    MimirheimConfig,
    MqttConfig,
    OutputsConfig,
    SocTopicConfig,
)
from mimirheim.core.bundle import PriceStep, ScheduleStep, SolveResult
from mimirheim.core.readiness import ReadinessState
from mimirheim.io import config_service
from mimirheim.io.input_parser import parse_price_steps
from mimirheim.io.mqtt_client import MqttClient
from mimirheim.io.mqtt_publisher import MqttPublisher
from mimirheim_shared.config_service import (
    CLEARING_PAYLOAD,
    GetCurrentValuesRequest,
    GetCurrentValuesResult,
    OperationalState,
    RestartRequest,
    RestartResponse,
    ValidateAndWriteRequest,
    ValidateAndWriteResult,
)


def _seg() -> EfficiencySegment:
    return EfficiencySegment(power_max_kw=5.0, efficiency=0.95)


def _make_config() -> MimirheimConfig:
    return MimirheimConfig(
        mqtt=MqttConfig(host="localhost", client_id="test"),
        outputs=OutputsConfig(
            schedule="mimir/schedule",
            current="mimir/current",
            last_solve="mimir/status",
            availability="mimir/status/availability",
        ),
        grid=GridConfig(import_limit_kw=10.0, export_limit_kw=5.0),
        batteries={
            "bat": BatteryConfig(
                capacity_kwh=10.0,
                charge_segments=[_seg()],
                discharge_segments=[_seg()],
                inputs=BatteryInputsConfig(
                    soc=SocTopicConfig(
                        topic="home/bat/soc",
                        unit="kwh",
                    )
                ),
            )
        },
    )


_CONFIG_PATH = Path("unused-mimirheim-config.yaml")
_FIXTURE_CONFIG_PATH = Path(__file__).parent / "fixtures" / "sample_mimirheim_config.yaml"


def _make_trigger_msg(retain: bool = False) -> MagicMock:
    msg = MagicMock()
    msg.retain = retain
    msg.topic = "mimir/input/trigger"
    msg.payload = b""
    return msg


def _make_mqtt_client(
    solve_queue: queue.Queue | None = None,
    on_restart_requested: MagicMock | None = None,
) -> MqttClient:
    config = _make_config()
    readiness = MagicMock(spec=ReadinessState)
    readiness.is_ready.return_value = True
    readiness.snapshot.return_value = MagicMock()
    publisher = MagicMock()
    paho_mock = MagicMock()
    return MqttClient(
        config,
        readiness,
        publisher,
        paho_mock,
        _CONFIG_PATH,
        solve_queue=solve_queue,
        on_restart_requested=on_restart_requested,
    )


class TestTriggerDebounce:
    def test_second_trigger_within_debounce_window_is_dropped(self) -> None:
        """Two triggers 3 s apart must produce only one queued solve."""
        q: queue.Queue = queue.Queue()
        client = _make_mqtt_client(solve_queue=q)
        msg = _make_trigger_msg()

        with patch("mimirheim.io.mqtt_client.time") as mock_time:
            mock_time.monotonic.side_effect = [100.0, 103.0]
            client._on_message(None, None, msg)
            client._on_message(None, None, msg)

        assert q.qsize() == 1

    def test_second_trigger_after_debounce_window_is_allowed(self) -> None:
        """Two triggers 6 s apart must both produce queued solves."""
        q: queue.Queue = queue.Queue()
        client = _make_mqtt_client(solve_queue=q)
        msg = _make_trigger_msg()

        with patch("mimirheim.io.mqtt_client.time") as mock_time:
            mock_time.monotonic.side_effect = [100.0, 106.0]
            client._on_message(None, None, msg)
            client._on_message(None, None, msg)

        assert q.qsize() == 2

    def test_retained_trigger_is_not_debounced_but_still_dropped(self) -> None:
        """A retained message on the trigger topic is dropped before debounce; debounce state unchanged."""
        q: queue.Queue = queue.Queue()
        client = _make_mqtt_client(solve_queue=q)

        retained_msg = _make_trigger_msg(retain=True)
        normal_msg = _make_trigger_msg(retain=False)

        with patch("mimirheim.io.mqtt_client.time") as mock_time:
            # Retained message does not consume a monotonic call.
            mock_time.monotonic.side_effect = [100.0]
            client._on_message(None, None, retained_msg)  # dropped immediately
            client._on_message(None, None, normal_msg)    # should proceed

        assert q.qsize() == 1


class TestMultiTopicPrices:
    def test_every_configured_price_topic_is_subscribed_and_dispatched(self) -> None:
        """Each topic in config.inputs.prices is subscribed and parsed with parse_price_steps."""
        config = _make_config()
        config.inputs = InputsConfig(prices=["a/prices", "b/prices"])
        readiness = MagicMock(spec=ReadinessState)
        publisher = MagicMock()
        paho_mock = MagicMock()
        client = MqttClient(config, readiness, publisher, paho_mock, _CONFIG_PATH)

        assert client._topic_handlers["a/prices"] is parse_price_steps
        assert client._topic_handlers["b/prices"] is parse_price_steps

        reason_code = MagicMock()
        reason_code.is_failure = False
        client._on_connect(paho_mock, None, None, reason_code, None)
        subscribed_topics = {call.args[0] for call in paho_mock.subscribe.call_args_list}
        assert "a/prices" in subscribed_topics
        assert "b/prices" in subscribed_topics


class TestReconnect:
    def test_the_last_result_is_published_again(self) -> None:
        """A broker that restarted has lost its retained messages."""
        config, paho_mock = _make_config(), MagicMock()
        publisher = MqttPublisher(paho_mock, config)
        client = MqttClient(
            config, MagicMock(spec=ReadinessState), publisher, paho_mock, _CONFIG_PATH
        )
        step = ScheduleStep(t=0, grid_import_kw=1.0, grid_export_kw=0.0, devices={})
        result = SolveResult(
            strategy="minimize_cost",
            solve_time_utc=datetime(2026, 6, 1, 12, tzinfo=UTC),
            objective_value=1.0,
            solve_status="optimal",
            schedule=[step],
        )

        def published() -> list[Any]:
            calls = paho_mock.publish.call_args_list
            return [call for call in calls if "mimir/schedule" in call.args]

        publisher.publish_result(result)
        first = published()
        paho_mock.reset_mock()
        client._on_connect(paho_mock, None, None, MagicMock(is_failure=False), None)

        assert len(first) == 1
        assert published() == first


class TestFaultLogging:
    """A failure on the paho network thread must be logged, not propagated."""

    def test_parse_failure_leaves_readiness_untouched_and_logs(self, caplog) -> None:
        """A malformed payload marks one topic stale and nothing more.

        The handler runs on the paho network thread. Letting the exception
        escape would stop mimirheim reading every other topic, so it is caught
        and logged. The message must name the topic and the reason, because
        that is all an operator gets at the default log level.
        """
        client = _make_mqtt_client()
        msg = MagicMock()
        msg.retain = False
        msg.topic = "home/bat/soc"
        msg.payload = b"not-a-number"

        with caplog.at_level(logging.WARNING, logger="mimirheim.mqtt"):
            client._on_message(MagicMock(), None, msg)

        client._readiness.update.assert_not_called()
        assert "home/bat/soc" in caplog.text

    def test_a_retained_message_with_the_removed_strategy_is_ignored(self, caplog) -> None:
        """After an upgrade the broker can still hold ``balanced`` (ADR 0003).

        mimirheim then plans with its default strategy and says why in the log.
        """
        config = _make_config()
        readiness = ReadinessState(config)
        client = MqttClient(config, readiness, MagicMock(), MagicMock(), _CONFIG_PATH)
        topic = "mimir/input/strategy"

        with caplog.at_level(logging.WARNING, logger="mimirheim.mqtt"):
            client._on_message(None, None, MagicMock(retain=True, topic=topic, payload=b"balanced"))

        assert readiness._current_strategy == "minimize_cost"
        assert topic in caplog.text
        assert "Unknown strategy 'balanced'" in caplog.text

    @pytest.mark.parametrize("payload", [b"nan", b"inf", b"-inf", b"NaN", b"1e999"])
    def test_a_measurement_that_is_not_finite_leaves_the_last_valid_value(
        self, payload: bytes, caplog
    ) -> None:
        """The last valid state of charge stays in use, and the next one is read."""
        config = _make_config()
        readiness = ReadinessState(config)
        client = MqttClient(config, readiness, MagicMock(), MagicMock(), _CONFIG_PATH)

        def receive(value: bytes) -> None:
            client._on_message(None, None, MagicMock(retain=True, topic="home/bat/soc", payload=value))

        def soc_kwh() -> float:
            return readiness.snapshot().battery_inputs["bat"].soc_kwh

        now = datetime.now(UTC)
        readiness.update(
            config.inputs.prices[0],
            [
                PriceStep(ts=now + timedelta(hours=h), import_eur_per_kwh=0.2, export_eur_per_kwh=0.1)
                for h in range(-1, 48)
            ],
        )
        receive(b"5.5")
        assert soc_kwh() == 5.5

        with caplog.at_level(logging.WARNING, logger="mimirheim.mqtt"):
            receive(payload)
        assert soc_kwh() == 5.5
        assert "home/bat/soc" in caplog.text

        receive(b"6.5")
        assert soc_kwh() == 6.5

    def test_snapshot_failure_is_logged_with_a_traceback(self, caplog) -> None:
        """A failed bundle assembly must record the traceback.

        snapshot() touches every configured device, so the exception message
        on its own rarely identifies which one is at fault.
        """
        import queue as queue_mod

        q: queue_mod.Queue = queue_mod.Queue()
        client = _make_mqtt_client(solve_queue=q)
        client._readiness.snapshot.side_effect = ValueError("boom")

        with caplog.at_level(logging.ERROR, logger="mimirheim.mqtt"):
            client._on_message(MagicMock(), None, _make_trigger_msg())

        assert q.empty()
        assert "Traceback" in caplog.text
        assert "boom" in caplog.text


class TestConfigServiceDescriptor:
    """The Config Service Descriptor shares this connection; see mqtt_client.py's
    module docstring and mimirheim_shared/docs/adr/0005. It gets no last-will of
    its own — only the pre-existing availability last-will is registered.
    """

    def test_only_the_availability_last_will_is_registered(self) -> None:
        config = _make_config()
        readiness = MagicMock(spec=ReadinessState)
        publisher = MagicMock()
        paho_mock = MagicMock()

        MqttClient(config, readiness, publisher, paho_mock, _CONFIG_PATH)

        paho_mock.will_set.assert_called_once_with(
            config.outputs.availability, payload="offline", qos=1, retain=True
        )

    def _descriptor_publish_calls(self, paho_mock: MagicMock) -> list:
        return [
            call
            for call in paho_mock.publish.call_args_list
            if call.args[0] == config_service.TOPIC
        ]

    def test_descriptor_is_published_retained_on_successful_connect(self) -> None:
        client = _make_mqtt_client()
        reason_code = MagicMock()
        reason_code.is_failure = False

        client._on_connect(client._client, None, None, reason_code, None)

        calls = self._descriptor_publish_calls(client._client)
        assert len(calls) == 1
        _, kwargs = calls[0]
        assert kwargs["payload"] == config_service.payload_bytes()
        assert kwargs["qos"] == 1
        assert kwargs["retain"] is True

    def test_descriptor_is_not_published_on_failed_connect(self) -> None:
        client = _make_mqtt_client()
        reason_code = MagicMock()
        reason_code.is_failure = True

        client._on_connect(client._client, None, None, reason_code, None)

        assert self._descriptor_publish_calls(client._client) == []

    def test_stop_clears_the_descriptor_with_an_empty_retained_publish(self) -> None:
        client = _make_mqtt_client()

        client.stop()

        calls = self._descriptor_publish_calls(client._client)
        assert len(calls) == 1
        _, kwargs = calls[0]
        assert kwargs["payload"] == CLEARING_PAYLOAD
        assert kwargs["qos"] == 1
        assert kwargs["retain"] is True


class TestConfigServiceValidateAndWrite:
    """validate_and_write requests share this connection too; see
    mqtt_client.py's module docstring and io.config_service.handle_validate_and_write.
    """

    def _make_request_msg(self, request: ValidateAndWriteRequest) -> MagicMock:
        msg = MagicMock()
        msg.topic = config_service.REQUEST_TOPIC
        msg.payload = request.model_dump_json().encode("utf-8")
        return msg

    def _response_publish_calls(self, paho_mock: MagicMock) -> list:
        return [
            call
            for call in paho_mock.publish.call_args_list
            if call.args[0] == config_service.RESPONSE_TOPIC
        ]

    def test_request_topic_is_subscribed_on_connect(self) -> None:
        client = _make_mqtt_client()
        reason_code = MagicMock()
        reason_code.is_failure = False

        client._on_connect(client._client, None, None, reason_code, None)

        subscribed_topics = {call.args[0] for call in client._client.subscribe.call_args_list}
        assert config_service.REQUEST_TOPIC in subscribed_topics

    def test_valid_request_is_written_and_success_result_is_published(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / "mimirheim.yaml"
        config_path.write_text(_FIXTURE_CONFIG_PATH.read_text())
        config = _make_config()
        readiness = MagicMock(spec=ReadinessState)
        publisher = MagicMock()
        paho_mock = MagicMock()
        client = MqttClient(config, readiness, publisher, paho_mock, config_path)
        request = ValidateAndWriteRequest(
            request_id="req-1",
            values={"grid": {"import_limit_kw": 12.0, "export_limit_kw": 5.0}},
        )

        client._on_message(paho_mock, None, self._make_request_msg(request))

        calls = self._response_publish_calls(paho_mock)
        assert len(calls) == 1
        _, kwargs = calls[0]
        result = ValidateAndWriteResult.model_validate_json(kwargs["payload"])
        assert result == ValidateAndWriteResult(request_id="req-1", success=True)
        assert kwargs["qos"] == 1
        assert kwargs["retain"] is False

        yaml = YAML()
        with config_path.open() as fh:
            written = yaml.load(fh)
        assert written["grid"]["import_limit_kw"] == 12.0

    def test_invalid_request_publishes_failure_result_and_writes_nothing(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / "mimirheim.yaml"
        config_path.write_text(_FIXTURE_CONFIG_PATH.read_text())
        original = config_path.read_text()
        config = _make_config()
        readiness = MagicMock(spec=ReadinessState)
        publisher = MagicMock()
        paho_mock = MagicMock()
        client = MqttClient(config, readiness, publisher, paho_mock, config_path)
        request = ValidateAndWriteRequest(
            request_id="req-2",
            values={"grid": {"import_limit_kw": -5.0, "export_limit_kw": 5.0}},
        )

        client._on_message(paho_mock, None, self._make_request_msg(request))

        calls = self._response_publish_calls(paho_mock)
        assert len(calls) == 1
        _, kwargs = calls[0]
        result = ValidateAndWriteResult.model_validate_json(kwargs["payload"])
        assert result.request_id == "req-2"
        assert result.success is False
        assert result.errors
        assert config_path.read_text() == original

    def test_malformed_request_envelope_is_logged_and_dropped(self, caplog) -> None:
        client = _make_mqtt_client()
        msg = MagicMock()
        msg.topic = config_service.REQUEST_TOPIC
        msg.payload = b"not json"

        with caplog.at_level(logging.ERROR, logger="mimirheim.mqtt"):
            client._on_message(client._client, None, msg)

        assert self._response_publish_calls(client._client) == []
        assert "Invalid JSON" in caplog.text


class TestConfigServiceGetCurrentValues:
    """get_current_values requests share this connection too; see
    mqtt_client.py's module docstring and mimirheim_shared.config_service.handle_get_current_values.
    """

    def _make_request_msg(self, request: GetCurrentValuesRequest) -> MagicMock:
        msg = MagicMock()
        msg.topic = config_service.GET_CURRENT_VALUES_REQUEST_TOPIC
        msg.payload = request.model_dump_json().encode("utf-8")
        return msg

    def _response_publish_calls(self, paho_mock: MagicMock) -> list:
        return [
            call
            for call in paho_mock.publish.call_args_list
            if call.args[0] == config_service.GET_CURRENT_VALUES_RESPONSE_TOPIC
        ]

    def test_request_topic_is_subscribed_on_connect(self) -> None:
        client = _make_mqtt_client()
        reason_code = MagicMock()
        reason_code.is_failure = False

        client._on_connect(client._client, None, None, reason_code, None)

        subscribed_topics = {call.args[0] for call in client._client.subscribe.call_args_list}
        assert config_service.GET_CURRENT_VALUES_REQUEST_TOPIC in subscribed_topics

    def test_current_on_disk_values_are_published(self, tmp_path: Path) -> None:
        config_path = tmp_path / "mimirheim.yaml"
        config_path.write_text(_FIXTURE_CONFIG_PATH.read_text())
        config = _make_config()
        readiness = MagicMock(spec=ReadinessState)
        publisher = MagicMock()
        paho_mock = MagicMock()
        client = MqttClient(config, readiness, publisher, paho_mock, config_path)
        request = GetCurrentValuesRequest(request_id="req-1")

        client._on_message(paho_mock, None, self._make_request_msg(request))

        calls = self._response_publish_calls(paho_mock)
        assert len(calls) == 1
        _, kwargs = calls[0]
        result = GetCurrentValuesResult.model_validate_json(kwargs["payload"])
        assert result.request_id == "req-1"
        assert result.values["grid"]["import_limit_kw"] == _fixture_import_limit_kw(config_path)
        assert kwargs["qos"] == 1
        assert kwargs["retain"] is False

    def test_malformed_request_envelope_is_logged_and_dropped(self, caplog) -> None:
        client = _make_mqtt_client()
        msg = MagicMock()
        msg.topic = config_service.GET_CURRENT_VALUES_REQUEST_TOPIC
        msg.payload = b"not json"

        with caplog.at_level(logging.ERROR, logger="mimirheim.mqtt"):
            client._on_message(client._client, None, msg)

        assert self._response_publish_calls(client._client) == []
        assert "Invalid JSON" in caplog.text


def _fixture_import_limit_kw(config_path: Path) -> float:
    yaml = YAML()
    with config_path.open() as fh:
        document = yaml.load(fh)
    return document["grid"]["import_limit_kw"]


class TestOperationalState:
    """Operational State is published/cleared in lockstep with the Descriptor
    on this connection; see mimirheim_shared/GLOSSARY.md's Operational State
    entry and ADR-0010.
    """

    def _state_publish_calls(self, paho_mock: MagicMock) -> list:
        return [
            call
            for call in paho_mock.publish.call_args_list
            if call.args[0] == config_service.STATE_TOPIC
        ]

    def test_operational_state_is_published_retained_on_successful_connect(self) -> None:
        client = _make_mqtt_client()
        reason_code = MagicMock()
        reason_code.is_failure = False

        client._on_connect(client._client, None, None, reason_code, None)

        calls = self._state_publish_calls(client._client)
        assert len(calls) == 1
        _, kwargs = calls[0]
        state = OperationalState.model_validate_json(kwargs["payload"])
        assert state.state == "operational"
        assert kwargs["qos"] == 1
        assert kwargs["retain"] is True

    def test_operational_state_is_not_published_on_failed_connect(self) -> None:
        client = _make_mqtt_client()
        reason_code = MagicMock()
        reason_code.is_failure = True

        client._on_connect(client._client, None, None, reason_code, None)

        assert self._state_publish_calls(client._client) == []

    def test_stop_clears_operational_state_with_an_empty_retained_publish(self) -> None:
        client = _make_mqtt_client()

        client.stop()

        calls = self._state_publish_calls(client._client)
        assert len(calls) == 1
        _, kwargs = calls[0]
        assert kwargs["payload"] == CLEARING_PAYLOAD
        assert kwargs["qos"] == 1
        assert kwargs["retain"] is True


class TestConfigServiceRestartRequest:
    """restart_request is served in both Operational and Awaiting
    Configuration; this covers the Operational side (see ADR-0012). The
    Awaiting Configuration side is covered by
    tests/unit/test_awaiting_configuration.py.
    """

    def _make_request_msg(self, request: RestartRequest) -> MagicMock:
        msg = MagicMock()
        msg.topic = config_service.RESTART_REQUEST_TOPIC
        msg.payload = request.model_dump_json().encode("utf-8")
        return msg

    def _response_publish_calls(self, paho_mock: MagicMock) -> list:
        return [
            call
            for call in paho_mock.publish.call_args_list
            if call.args[0] == config_service.RESTART_RESPONSE_TOPIC
        ]

    def test_request_topic_is_subscribed_on_connect(self) -> None:
        client = _make_mqtt_client()
        reason_code = MagicMock()
        reason_code.is_failure = False

        client._on_connect(client._client, None, None, reason_code, None)

        subscribed_topics = {call.args[0] for call in client._client.subscribe.call_args_list}
        assert config_service.RESTART_REQUEST_TOPIC in subscribed_topics

    def test_valid_request_is_acknowledged_and_triggers_the_restart_callback(self) -> None:
        on_restart_requested = MagicMock()
        client = _make_mqtt_client(on_restart_requested=on_restart_requested)
        request = RestartRequest(request_id="req-9")

        client._on_message(client._client, None, self._make_request_msg(request))

        calls = self._response_publish_calls(client._client)
        assert len(calls) == 1
        _, kwargs = calls[0]
        response = RestartResponse.model_validate_json(kwargs["payload"])
        assert response.request_id == "req-9"
        assert kwargs["qos"] == 1
        assert kwargs["retain"] is False
        on_restart_requested.assert_called_once_with()

    def test_malformed_request_envelope_is_logged_and_dropped(self, caplog) -> None:
        on_restart_requested = MagicMock()
        client = _make_mqtt_client(on_restart_requested=on_restart_requested)
        msg = MagicMock()
        msg.topic = config_service.RESTART_REQUEST_TOPIC
        msg.payload = b"not json"

        with caplog.at_level(logging.ERROR, logger="mimirheim.mqtt"):
            client._on_message(client._client, None, msg)

        assert self._response_publish_calls(client._client) == []
        on_restart_requested.assert_not_called()
        assert "Invalid JSON" in caplog.text
