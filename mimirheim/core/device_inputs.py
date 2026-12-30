"""What each device type receives over MQTT, and where that goes in the bundle.

``DEVICE_INPUTS`` has one entry per device type. ``MqttClient`` subscribes to
the topics in it, and ``ReadinessState`` waits for them and builds the bundle
from them. Both use this one table, so a topic cannot be subscribed to and then
be forgotten, or be waited for without a subscription.

The table is not part of the device contract, because device classes know
nothing of MQTT. It is not in ``mimirheim.io`` either, because
``ReadinessState`` needs it and core code does not import from there.
``tests/unit/test_device_type_lists.py`` checks that it has every type.

What this module does not do:
    - Parse payloads. An ``InputTopic`` names the kind of value, and
      ``mimirheim.io.input_parser`` has the parser for each kind.
    - Decide whether the inputs suffice for a solve, or apply a policy to them.
      ``mimirheim.core.readiness`` does.
"""

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from mimirheim.config.schema import (
    BatteryConfig,
    CombiHeatPumpConfig,
    DeferrableLoadConfig,
    EvConfig,
    HybridInverterConfig,
    MimirheimConfig,
    PvConfig,
    SpaceHeatingConfig,
    StaticLoadConfig,
    ThermalBoilerConfig,
)
from mimirheim.core.bundle import (
    BatteryInputs,
    CombiHeatPumpInputs,
    DeferrableWindow,
    EvInputs,
    HybridInverterInputs,
    SpaceHeatingInputs,
    ThermalBoilerInputs,
)
from mimirheim.core.forecast import resample_power

# The kinds of value that a device can receive. Some kinds have the same format
# and differ in the text of the error message.
InputKind = Literal[
    "battery_soc",
    "hybrid_inverter_soc",
    "ev_state",
    "plug_state",
    "full_charge_history",
    "power_forecast",
    "time",
    "boiler_temperature",
    "combi_temperature",
    "space_heating_demand",
    "combi_heating_demand",
    "indoor_temperature",
    "outdoor_forecast",
]

# What a solve needs of a topic: at least one message ever, a forecast that
# covers the horizon, or nothing.
Need = Literal["value", "coverage", "optional"]


@dataclass(frozen=True)
class InputTopic:
    """One topic that a device receives.

    Attributes:
        topic: The MQTT topic.
        kind: The kind of value, which decides the parser.
        need: What a solve needs of this topic.
        percent_of_kwh: The capacity in kWh if the charge arrives as a
            percentage. None if it arrives in kWh, or is not a charge.
    """

    topic: str
    kind: InputKind
    need: Need = "value"
    percent_of_kwh: float | None = None


@dataclass(frozen=True)
class Received:
    """The latest input per topic, for one solve.

    Attributes:
        entries: The parsed value and the time of receipt, by topic.
        solve_start: The start of the first step.
        steps: The number of steps in the horizon.
    """

    entries: Mapping[str, tuple[Any, datetime]]
    solve_start: datetime
    steps: int

    def value(self, topic: str | None) -> Any:
        """Return the latest value on a topic, or None if there is none."""
        entry = None if topic is None else self.entries.get(topic)
        return None if entry is None else entry[0]

    def power(self, topic: str | None) -> list[float] | None:
        """Return the forecast on a topic in kW per step, or None if there is none."""
        forecast = self.value(topic)
        return None if forecast is None else resample_power(forecast, self.solve_start, self.steps)


@dataclass(frozen=True)
class DeviceInputs:
    """How one device type receives its inputs.

    Attributes:
        topics: Yields the topics of one device, given its configuration.
        read: Returns the inputs of one device, by the field of ``SolveBundle``
            that holds them. A field is left out while its input is missing.
    """

    topics: Callable[[Any], Iterator[InputTopic]]
    read: Callable[[Any, Received], dict[str, Any]]


def _topic(
    topic: str | None,
    kind: InputKind,
    need: Need = "value",
    percent_of_kwh: float | None = None,
) -> Iterator[InputTopic]:
    """Yield the topic if it is configured."""
    if topic is not None:
        yield InputTopic(topic, kind, need, percent_of_kwh)


def _soc_topic(config: BatteryConfig | EvConfig | HybridInverterConfig, kind: InputKind) -> Iterator[InputTopic]:
    """Yield the topic of a state of charge, with the capacity if it is in percent."""
    if config.inputs is not None:
        soc = config.inputs.soc
        capacity = config.capacity_kwh if soc.unit == "percent" else None
        yield from _topic(soc.topic, kind, percent_of_kwh=capacity)


def _battery_topics(config: BatteryConfig) -> Iterator[InputTopic]:
    yield from _soc_topic(config, "battery_soc")
    # mimirheim publishes this topic itself, retained, and reads it back after a
    # restart. That is the only store of the last measured full charge: without
    # it the policy would start again on every restart and never finish. It is
    # optional, because a new installation has no message on it yet.
    if config.soc_ratchet.enabled:
        yield from _topic(config.outputs.soc_ratchet, "full_charge_history", "optional")


def _read_battery(config: BatteryConfig, received: Received) -> dict[str, Any]:
    soc_kwh = received.value(config.inputs.soc.topic) if config.inputs is not None else None
    return {} if soc_kwh is None else {"battery_inputs": BatteryInputs(soc_kwh=soc_kwh)}


def _ev_topics(config: EvConfig) -> Iterator[InputTopic]:
    yield from _soc_topic(config, "ev_state")
    if config.inputs is not None:
        yield from _topic(config.inputs.plugged_in_topic, "plug_state")


def _read_ev(config: EvConfig, received: Received) -> dict[str, Any]:
    if config.inputs is None:
        return {}
    state = received.value(config.inputs.soc.topic)
    available = received.value(config.inputs.plugged_in_topic)
    if state is None or available is None:
        return {}
    inputs = EvInputs(
        soc_kwh=state.soc,
        available=available,
        target_soc_kwh=state.target_soc_kwh,
        window_earliest=state.window_earliest,
        window_latest=state.window_latest,
    )
    return {"ev_inputs": inputs}


def _forecast_topics(config: PvConfig | StaticLoadConfig) -> Iterator[InputTopic]:
    yield from _topic(config.topic_forecast, "power_forecast", "coverage")


def _read_pv(config: PvConfig, received: Received) -> dict[str, Any]:
    forecast = received.power(config.topic_forecast)
    return {} if forecast is None else {"pv_forecasts": forecast}


def _read_static_load(config: StaticLoadConfig, received: Received) -> dict[str, Any]:
    forecast = received.power(config.topic_forecast)
    return {} if forecast is None else {"static_load_forecasts": forecast}


def _deferrable_topics(config: DeferrableLoadConfig) -> Iterator[InputTopic]:
    # All optional: a load without a window need not run.
    yield from _topic(config.topic_window_earliest, "time", "optional")
    yield from _topic(config.topic_window_latest, "time", "optional")
    yield from _topic(config.topic_committed_start_time, "time", "optional")


def _read_deferrable(config: DeferrableLoadConfig, received: Received) -> dict[str, Any]:
    inputs: dict[str, Any] = {}
    earliest = received.value(config.topic_window_earliest)
    latest = received.value(config.topic_window_latest)
    if earliest is not None and latest is not None:
        inputs["deferrable_windows"] = DeferrableWindow(earliest=earliest, latest=latest)
    # The automation publishes this when the load has really started.
    start = received.value(config.topic_committed_start_time)
    if start is not None:
        inputs["deferrable_start_times"] = start
    return inputs


def _hybrid_topics(config: HybridInverterConfig) -> Iterator[InputTopic]:
    yield from _soc_topic(config, "hybrid_inverter_soc")
    # Unlike the forecast of a PV array, this one only needs to be present. It
    # does not limit the horizon.
    yield from _topic(config.topic_pv_forecast, "power_forecast")


def _read_hybrid(config: HybridInverterConfig, received: Received) -> dict[str, Any]:
    forecast = received.power(config.topic_pv_forecast)
    if forecast is None:
        return {}
    soc_kwh = received.value(config.inputs.soc.topic) if config.inputs is not None else None
    inputs = HybridInverterInputs(
        soc_kwh=0.0 if soc_kwh is None else soc_kwh, pv_forecast_kw=forecast
    )
    return {"hybrid_inverter_inputs": inputs}


def _boiler_topics(config: ThermalBoilerConfig) -> Iterator[InputTopic]:
    if config.inputs is not None:
        yield from _topic(config.inputs.topic_current_temp, "boiler_temperature")


def _read_boiler(config: ThermalBoilerConfig, received: Received) -> dict[str, Any]:
    if config.inputs is None:
        return {}
    temperature = received.value(config.inputs.topic_current_temp)
    if temperature is None:
        return {}
    return {"thermal_boiler_inputs": ThermalBoilerInputs(current_temp_c=temperature)}


def _building_topics(config: SpaceHeatingConfig | CombiHeatPumpConfig) -> Iterator[InputTopic]:
    """Yield the topics of the building that a heat pump heats, if it is modelled."""
    if config.building_thermal is not None and config.building_thermal.inputs is not None:
        inputs = config.building_thermal.inputs
        yield from _topic(inputs.topic_current_indoor_temp_c, "indoor_temperature")
        yield from _topic(inputs.topic_outdoor_temp_forecast_c, "outdoor_forecast")


def _read_building(
    config: SpaceHeatingConfig | CombiHeatPumpConfig, received: Received
) -> dict[str, Any]:
    """Return the input fields that both types of heat pump have for the building."""
    if config.building_thermal is None or config.building_thermal.inputs is None:
        return {}
    inputs = config.building_thermal.inputs
    return {
        "current_indoor_temp_c": received.value(inputs.topic_current_indoor_temp_c),
        "outdoor_temp_forecast_c": received.value(inputs.topic_outdoor_temp_forecast_c),
    }


def _space_heating_topics(config: SpaceHeatingConfig) -> Iterator[InputTopic]:
    if config.inputs is not None:
        yield from _topic(config.inputs.topic_heat_needed_kwh, "space_heating_demand")
    yield from _building_topics(config)


def _read_space_heating(config: SpaceHeatingConfig, received: Received) -> dict[str, Any]:
    if config.inputs is None:
        return {}
    demand_kwh = received.value(config.inputs.topic_heat_needed_kwh)
    if demand_kwh is None:
        return {}
    inputs = SpaceHeatingInputs(heat_needed_kwh=demand_kwh, **_read_building(config, received))
    return {"space_heating_inputs": inputs}


def _combi_topics(config: CombiHeatPumpConfig) -> Iterator[InputTopic]:
    if config.inputs is not None:
        yield from _topic(config.inputs.topic_current_temp, "combi_temperature")
        yield from _topic(config.inputs.topic_heat_needed_kwh, "combi_heating_demand")
    yield from _building_topics(config)


def _read_combi(config: CombiHeatPumpConfig, received: Received) -> dict[str, Any]:
    if config.inputs is None:
        return {}
    temperature = received.value(config.inputs.topic_current_temp)
    demand_kwh = received.value(config.inputs.topic_heat_needed_kwh)
    if temperature is None or demand_kwh is None:
        return {}
    inputs = CombiHeatPumpInputs(
        current_temp_c=temperature, heat_needed_kwh=demand_kwh, **_read_building(config, received)
    )
    return {"combi_hp_inputs": inputs}


# By section of ``MimirheimConfig``. The order is that of the subscriptions, in
# which a broker sends its retained messages.
DEVICE_INPUTS: dict[str, DeviceInputs] = {
    "batteries": DeviceInputs(_battery_topics, _read_battery),
    "ev_chargers": DeviceInputs(_ev_topics, _read_ev),
    "pv_arrays": DeviceInputs(_forecast_topics, _read_pv),
    "static_loads": DeviceInputs(_forecast_topics, _read_static_load),
    "deferrable_loads": DeviceInputs(_deferrable_topics, _read_deferrable),
    "hybrid_inverters": DeviceInputs(_hybrid_topics, _read_hybrid),
    "thermal_boilers": DeviceInputs(_boiler_topics, _read_boiler),
    "space_heating_hps": DeviceInputs(_space_heating_topics, _read_space_heating),
    "combi_heat_pumps": DeviceInputs(_combi_topics, _read_combi),
}


def input_topics(config: MimirheimConfig) -> Iterator[InputTopic]:
    """Yield every topic that the configured devices receive."""
    for section, inputs in DEVICE_INPUTS.items():
        for device in getattr(config, section).values():
            yield from inputs.topics(device)


def read_inputs(config: MimirheimConfig, received: Received) -> dict[str, dict[str, Any]]:
    """Return the inputs of all devices, by bundle field and then by device name."""
    fields: dict[str, dict[str, Any]] = {}
    for section, inputs in DEVICE_INPUTS.items():
        for name, device in getattr(config, section).items():
            for field, value in inputs.read(device, received).items():
                fields.setdefault(field, {})[name] = value
    return fields
