"""What each device type sends over MQTT, besides its planned power.

``DEVICE_OUTPUTS`` has one entry per device type. ``MqttPublisher`` takes the
control messages from it, and ``ha_discovery`` the Home Assistant entities.
Every device also has a setpoint topic and a setpoint sensor. Those are the same
for all types, so they are not in this table.

The table is not part of the device contract, because device classes know
nothing of MQTT. ``tests/unit/test_device_type_lists.py`` checks that it has
every type. ``mimirheim.core.device_inputs`` is its counterpart for inputs.

What this module does not do:
    - Publish. It returns topics, payloads and entities.
    - Describe the status of the periodic full charge. That is a policy of
      batteries only, and ``MqttPublisher.publish_battery_care`` handles it.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, get_args

from mimirheim.config.schema import (
    BatteryConfig,
    CombiHeatPumpConfig,
    DeferrableLoadConfig,
    EvConfig,
    HybridInverterConfig,
    PvConfig,
    SpaceHeatingConfig,
)
from mimirheim.core.bundle import DeviceSetpoint, HeatPumpMode

# Delivered EV charge power above this counts as an active charge.
_EV_ACTIVE_TOLERANCE_KW: float = 1e-3

# A topic and its payload.
type Message = tuple[str, str]


@dataclass(frozen=True)
class Entity:
    """A Home Assistant entity of one device.

    Attributes:
        key: The end of its unique id, after the name of the device.
        platform: The kind of entity, such as ``sensor``.
        description: The other fields of its discovery message.
    """

    key: str
    platform: str
    description: dict[str, Any]


def _no_controls(_config: Any, _setpoint: DeviceSetpoint) -> Iterator[Message]:
    yield from ()


def _no_entities(_name: str, _config: Any) -> Iterator[Entity]:
    yield from ()


def _planned_kw(_config: Any, setpoint: DeviceSetpoint) -> float:
    return setpoint.kw


def _no_topic(_config: Any) -> str | None:
    return None


@dataclass(frozen=True)
class DeviceOutputs:
    """What one device type sends. The defaults are for a type with only a setpoint.

    Attributes:
        has_charge: Whether its setpoints have a state of charge, which the
            forecast in its setpoint sensor then shows.
        modes: The values of ``mode`` in its setpoints. Empty if its setpoints
            have no mode, and then it has no mode sensor either.
        setpoint_kw: Returns the power for the setpoint topic, in kW and
            negative when the device draws power.
        controls: Yields the control messages for the current step.
        recommended_start_topic: Returns the topic for the start that the solver
            chose, or None if there is none.
        entities: Yields the entities besides the setpoint sensor. Entities that
            show a planned value have no ``state_class``: Home Assistant would
            keep long-term statistics of them as if they were measured.
    """

    has_charge: bool = False
    modes: tuple[str, ...] = ()
    setpoint_kw: Callable[[Any, DeviceSetpoint], float] = _planned_kw
    controls: Callable[[Any, DeviceSetpoint], Iterator[Message]] = _no_controls
    recommended_start_topic: Callable[[Any], str | None] = _no_topic
    entities: Callable[[str, Any], Iterator[Entity]] = _no_entities


# --- Control messages ---------------------------------------------------------


def _flag(enabled: bool, topic: str | None, value: bool | None) -> Iterator[Message]:
    """Yield a flag as "true" or "false".

    Nothing is sent if the configuration does not enable it, or if the setpoint
    has no value for it.
    """
    if enabled and topic is not None and value is not None:
        yield topic, "true" if value else "false"


def _exchange_mode(
    config: BatteryConfig | EvConfig | HybridInverterConfig, setpoint: DeviceSetpoint
) -> Iterator[Message]:
    yield from _flag(
        config.has_exchange_mode_output, config.outputs.exchange_mode, setpoint.zero_exchange_active
    )


def _ev_controls(config: EvConfig, setpoint: DeviceSetpoint) -> Iterator[Message]:
    yield from _exchange_mode(config, setpoint)
    yield from _flag(
        config.has_loadbalance_output, config.outputs.loadbalance_cmd, setpoint.loadbalance_active
    )


def _pv_controls(config: PvConfig, setpoint: DeviceSetpoint) -> Iterator[Message]:
    """Yield the control messages of a PV array.

    Each has its own topic, so that the automation of an inverter needs no JSON.
    """
    outputs = config.outputs
    if (
        config.has_power_limit_output
        and outputs.power_limit_kw is not None
        and setpoint.power_limit_kw is not None
    ):
        yield outputs.power_limit_kw, str(setpoint.power_limit_kw)
    yield from _flag(
        config.has_zero_export_output, outputs.zero_export_mode, setpoint.zero_exchange_active
    )
    # "true" means that the inverter is on. The solver variable pv_curtailed has
    # the opposite meaning, and on_off_active has already inverted it.
    yield from _flag(config.has_on_off_output, outputs.on_off_mode, setpoint.on_off_active)
    # "true" means that mimirheim keeps production below the forecast, whichever
    # way it does that. An array without any control has no such topic.
    yield from _flag(config.has_is_curtailed_output, outputs.is_curtailed, setpoint.pv_is_curtailed)


def _ev_setpoint_kw(config: EvConfig, setpoint: DeviceSetpoint) -> float:
    """Return the power to ask of a charger.

    Near a full battery the car may take less than ``min_charge_kw``, and the
    plan then has that lower power. The charger cannot be offered less than its
    minimum, so an active charge is published as at least the minimum.
    """
    delivered_kw = -setpoint.kw
    if (
        config.min_charge_kw is None
        or config.reduce_charge_above_soc_kwh is None
        or delivered_kw <= _EV_ACTIVE_TOLERANCE_KW
    ):
        return setpoint.kw
    return -max(delivered_kw, config.min_charge_kw)


def _recommended_start_topic(config: DeferrableLoadConfig) -> str | None:
    return config.topic_recommended_start_time


# --- Home Assistant entities --------------------------------------------------


def _binary(
    key: str, name: str, topic: str | None, device_class: str = "running"
) -> Entity:
    """Return the entity for a flag."""
    description = {
        "name": name,
        "state_topic": topic,
        "payload_on": "true",
        "payload_off": "false",
        "device_class": device_class,
    }
    return Entity(key, "binary_sensor", description)


def _exchange_mode_entity(
    name: str, config: BatteryConfig | EvConfig | HybridInverterConfig
) -> Iterator[Entity]:
    if config.has_exchange_mode_output:
        yield _binary("exchange_mode", f"{name} exchange mode", config.outputs.exchange_mode)


def _ev_entities(name: str, config: EvConfig) -> Iterator[Entity]:
    yield from _exchange_mode_entity(name, config)
    if config.has_loadbalance_output:
        yield _binary("loadbalance_cmd", f"{name} load balance mode", config.outputs.loadbalance_cmd)


def _pv_entities(name: str, config: PvConfig) -> Iterator[Entity]:
    outputs = config.outputs
    if config.has_power_limit_output:
        yield Entity("power_limit_kw", "sensor", {
            "name": f"{name} power limit",
            "state_topic": outputs.power_limit_kw,
            "unit_of_measurement": "kW",
            "device_class": "power",
        })
    if config.has_zero_export_output:
        yield _binary("zero_export_mode", f"{name} zero export mode", outputs.zero_export_mode)
    if config.has_on_off_output:
        yield _binary("on_off_mode", f"{name} on/off mode", outputs.on_off_mode)
    if config.has_is_curtailed_output:
        yield _binary("is_curtailed", f"{name} is curtailed", outputs.is_curtailed, "problem")


# The inputs below come from a forecast or a calculation, so Home Assistant has
# no entity for them. A measured charge or temperature comes from an entity that
# it already has, and is not repeated.


def _hybrid_entities(name: str, config: HybridInverterConfig) -> Iterator[Entity]:
    yield Entity("input_forecast", "sensor", {
        "name": f"{name} PV forecast",
        "state_topic": config.topic_pv_forecast,
        "entity_category": "diagnostic",
    })
    yield from _exchange_mode_entity(name, config)


def _heating_entities(
    name: str, config: SpaceHeatingConfig | CombiHeatPumpConfig, demand: str
) -> Iterator[Entity]:
    """Yield the entities for the heat demand and the weather of a heat pump."""
    if config.inputs is not None:
        yield Entity("heat_needed_kwh", "sensor", {
            "name": f"{name} {demand}",
            "state_topic": config.inputs.topic_heat_needed_kwh,
            "unit_of_measurement": "kWh",
            "entity_category": "diagnostic",
        })
    if config.building_thermal is not None and config.building_thermal.inputs is not None:
        yield Entity("outdoor_temp_forecast", "sensor", {
            "name": f"{name} outdoor temperature forecast",
            "state_topic": config.building_thermal.inputs.topic_outdoor_temp_forecast_c,
            "entity_category": "diagnostic",
        })


def _space_heating_entities(name: str, config: SpaceHeatingConfig) -> Iterator[Entity]:
    return _heating_entities(name, config, "heat needed")


def _combi_entities(name: str, config: CombiHeatPumpConfig) -> Iterator[Entity]:
    return _heating_entities(name, config, "SH heat needed")


def _time_input(key: str, name: str, topic: str | None) -> Entity:
    """Return an entity with which the user sets a time.

    Home Assistant sends it without a time zone. ``parse_datetime`` reads that
    as UTC.
    """
    description = {
        "name": name,
        "state_topic": topic,
        "command_topic": topic,
        "retain": True,
        "entity_category": "config",
    }
    return Entity(key, "datetime", description)


def _deferrable_entities(name: str, config: DeferrableLoadConfig) -> Iterator[Entity]:
    yield _time_input("window_earliest_input", f"{name} window earliest", config.topic_window_earliest)
    yield _time_input("window_latest_input", f"{name} window latest", config.topic_window_latest)
    if config.topic_committed_start_time is not None:
        yield _time_input(
            "start_time_input", f"{name} committed start time", config.topic_committed_start_time
        )
    if config.topic_recommended_start_time is not None:
        yield Entity("recommended_start", "sensor", {
            "name": f"{name} recommended start",
            "state_topic": config.topic_recommended_start_time,
            # The topic is empty when the schedule has no run. "None" makes the sensor
            # unknown. Without this, Home Assistant logs a warning for each empty message.
            "value_template": "{{ value or none }}",
            "device_class": "timestamp",
        })


# By section of ``MimirheimConfig``. The order is that of the entities in the
# discovery message, after the setpoint sensors.
DEVICE_OUTPUTS: dict[str, DeviceOutputs] = {
    "hybrid_inverters": DeviceOutputs(
        has_charge=True, controls=_exchange_mode, entities=_hybrid_entities
    ),
    "thermal_boilers": DeviceOutputs(),
    "space_heating_hps": DeviceOutputs(entities=_space_heating_entities),
    "combi_heat_pumps": DeviceOutputs(
        modes=get_args(HeatPumpMode), entities=_combi_entities
    ),
    "deferrable_loads": DeviceOutputs(
        recommended_start_topic=_recommended_start_topic, entities=_deferrable_entities
    ),
    "pv_arrays": DeviceOutputs(controls=_pv_controls, entities=_pv_entities),
    "ev_chargers": DeviceOutputs(
        has_charge=True, setpoint_kw=_ev_setpoint_kw, controls=_ev_controls, entities=_ev_entities
    ),
    "batteries": DeviceOutputs(
        has_charge=True, controls=_exchange_mode, entities=_exchange_mode_entity
    ),
    "static_loads": DeviceOutputs(),
}
