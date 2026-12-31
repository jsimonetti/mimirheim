"""Every list of device types in the code is complete.

``DEVICE_CLASSES`` is the full set. Some lists are tables, which are compared
with it directly. Other lists are a series of loops or branches in a function.
For those, one household with a device of every type goes through the function,
and each type must come out.

A table that leaves out types on purpose has the reason for each here. So a new
device type fails until somebody has decided about it.

Not repeated here, because another test derives the full set by itself:

- the config editor (``test_config_formspec.py``)
- the golden scenarios (``tests/scenarios/test_coverage.py``)
- the contract snapshot (``_check_households`` in ``scripts/contract_snapshot.py``)
- the generated households (``tests/generated/test_generated_households.py``)
- the table of sections in the README (``test_readme_config_reference.py``)
- the costs that the validator recomputes (``test_validator_costs.py``)

``model_builder`` has no list: it creates the devices from the registry.
"""

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, get_args
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from reporter import _render_helpers, baseline, household, metrics

from mimirheim.__main__ import solve_steps
from mimirheim.config.schema import MimirheimConfig
from mimirheim.core.bundle import (
    DeviceSetpoint,
    DeviceType,
    EvInputs,
    ScheduleStep,
    SolveBundle,
    SolveResult,
)
from mimirheim.core.control_arbitration import assign_control_authority
from mimirheim.core.device_inputs import DEVICE_INPUTS, InputKind
from mimirheim.core.enforcement import Enforcer, LoadBalancer
from mimirheim.core.model_builder import create_devices
from mimirheim.core.post_process import StoresCharge
from mimirheim.core.readiness import ReadinessState
from mimirheim.devices.contract import (
    ChargesFully,
    ChoosesStart,
    SharesDirection,
    SuggestsStart,
)
from mimirheim.devices.registry import DEVICE_CLASSES
from mimirheim.io.device_outputs import DEVICE_OUTPUTS, DeviceOutputs
from mimirheim.io.ha_discovery import publish_discovery
from mimirheim.io.input_parser import PARSERS
from mimirheim.io.mqtt_client import MqttClient
from tests.solver_internals import _QUANTITIES
from tests.validator.rules.balance import DEVICE_SECTIONS

TYPES = {section: cls.setpoint_type for section, cls in DEVICE_CLASSES.items()}
ALL_TYPES = set(TYPES.values())

SEGMENTS = [{"power_max_kw": 5.0, "efficiency": 0.95}]
STORAGE = {"capacity_kwh": 10.0, "charge_segments": SEGMENTS, "discharge_segments": SEGMENTS}
TANK = {"volume_liters": 200.0, "setpoint_c": 60.0, "cooling_rate_k_per_hour": 0.1}
BUILDING = {"building_thermal": {"thermal_capacity_kwh_per_k": 10.0, "heat_loss_coeff_kw_per_k": 0.1}}
ZERO_EXCHANGE = {"capabilities": {"zero_exchange": True}}

# One device of every type, named after its section, with each optional input.
HOUSEHOLD: dict[str, dict[str, Any]] = {
    "batteries": STORAGE | ZERO_EXCHANGE,
    "pv_arrays": {"max_power_kw": 5.0, "capabilities": {"zero_export": True}},
    "ev_chargers": STORAGE | {"capabilities": {"v2h": True, "zero_exchange": True}},
    "deferrable_loads": {"power_profile": [1.0, 1.0]},
    "static_loads": {},
    "hybrid_inverters": {
        "capacity_kwh": 10.0, "max_charge_kw": 5.0, "max_discharge_kw": 5.0, "max_pv_kw": 5.0,
        "outputs": {"exchange_mode": "hybrid/exchange_mode"},
    } | ZERO_EXCHANGE,
    "thermal_boilers": {"elec_power_kw": 2.0, "cop": 1.0} | TANK,
    "space_heating_hps": {"elec_power_kw": 2.0, "cop": 4.0} | BUILDING,
    "combi_heat_pumps": {"elec_power_kw": 2.0, "cop_dhw": 3.0, "cop_sh": 4.0} | TANK | BUILDING,
}  # fmt: skip


def configure(sections: dict[str, str]) -> MimirheimConfig:
    """Return a configuration with a device in each section, under the given name."""
    base = {
        "mqtt": {"host": "localhost", "client_id": "test", "topic_prefix": "test"},
        "grid": {"import_limit_kw": 40.0, "export_limit_kw": 40.0},
    }
    devices = {section: {name: HOUSEHOLD[section]} for section, name in sections.items()}
    return MimirheimConfig.model_validate(base | devices)


@pytest.fixture(scope="module")
def config() -> MimirheimConfig:
    return configure({section: section for section in DEVICE_CLASSES})


def _payload(topic: str) -> str:
    """Return a payload for an input topic, by the end of its name."""

    def at(hours: float) -> str:
        return (datetime.now(UTC) + timedelta(hours=hours)).isoformat()

    forecast = [{"ts": at(hour), "kw": 1.0} for hour in range(-1, 4)]
    price = {"import_eur_per_kwh": 0.3, "export_eur_per_kwh": 0.1}
    payloads = {
        "outdoor_forecast_c": json.dumps([10.0] * 96),
        "indoor_temp_c": "21",
        "prices": json.dumps([{"ts": at(hour)} | price for hour in range(-1, 4)]),
        "forecast": json.dumps(forecast),
        "strategy": "minimize_cost",
        "soc": "5",
        "plugged_in": "true",
        "window_earliest": at(0),
        "window_latest": at(2),
        "temp_c": "55",
        "heat_needed_kwh": "1",
    }
    return next(payload for ending, payload in payloads.items() if topic.endswith(ending))


def received(config: MimirheimConfig, without: str | None = None) -> ReadinessState:
    """Return the input state after a message on every subscribed topic.

    Args:
        config: The configuration.
        without: A device whose own topics get no message.
    """
    readiness = ReadinessState(config)
    client = MqttClient(config, readiness, MagicMock(), MagicMock(), Path("unused.yaml"))
    for topic in client._topic_handlers:
        # A device can start at any moment, so a run in progress is no input here.
        if topic.endswith("committed_start") or f"/{without}/" in topic:
            continue
        message = SimpleNamespace(topic=topic, payload=_payload(topic).encode(), retain=False)
        client._on_message(None, None, message)
    return readiness


@pytest.fixture(scope="module")
def bundle(config: MimirheimConfig) -> SolveBundle:
    return received(config).snapshot()


@pytest.fixture(scope="module")
def result(bundle: SolveBundle, config: MimirheimConfig) -> SolveResult:
    *_, (_, published) = solve_steps(bundle, config)
    return published


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


def test_registry_covers_the_configuration() -> None:
    sections = {
        name
        for name, field in MimirheimConfig.model_fields.items()
        if str(field.annotation).startswith("dict[")
    }
    assert set(DEVICE_CLASSES) == sections


def test_input_and_output_tables_have_every_type() -> None:
    """These are tables of their own, because a device class knows nothing of MQTT."""
    assert set(DEVICE_INPUTS) == set(DEVICE_CLASSES)
    assert set(DEVICE_OUTPUTS) == set(DEVICE_CLASSES)


def test_every_kind_of_input_has_a_parser() -> None:
    assert set(PARSERS) == set(get_args(InputKind))


def test_each_section_has_its_own_setpoint_type() -> None:
    assert sorted(TYPES.values()) == sorted(get_args(DeviceType))


def test_a_setpoint_rejects_an_unknown_type() -> None:
    with pytest.raises(ValidationError):
        DeviceSetpoint.model_validate({"kw": 0.0, "type": "toaster"})


def test_validator_sections() -> None:
    assert {section: kind for section, (kind, _) in DEVICE_SECTIONS.items()} == TYPES


FORECAST = "it follows its forecast"
MANDATORY = "it serves a heat demand, which stays mandatory when the gain is small"
NO_REGISTER = "it has no control topic"
STORAGE_NOT_LOAD = "it is storage"
PRODUCES = "it produces"
PUBLISHED = "the validator needs only published values"
OWN_DIRECTION = "several hybrid inverters may move in opposite directions"
ONE_WAY = "it does not both charge and discharge"
NO_SINGLE_RUN = "it does not have one run with a start"
NO_CHARGE = "its setpoints carry no state of charge"
NO_SUCH_POLICY = "its configuration has no such policy"
MAY_STAY_IDLE = "nothing goes wrong when it does nothing"
PRODUCES_OR_FIXED = "it follows a forecast, and needs no plan"
IDLE_STORAGE = "it is storage that can return its energy, which the baseline leaves idle"
PRICED_APART = "the report adds its forecast to the baseline itself"
OWN_RULE = "a car charges by a rule of its own, which test_household_against_solver.py checks"
NOT_A_CHARGER = "it is not a charger for a car"
NOT_DRAWN = "the energy flow chart does not draw it"
HEAT_PUMPS = ("thermal_boiler", "space_heating_hp", "combi_heat_pump")

LOADS = {cls.setpoint_type for cls in DEVICE_CLASSES.values() if cls.is_load}


def _implementing(contract: type) -> set[str]:
    """Return the types whose devices ``isinstance`` accepts for a contract."""
    config = configure({section: section for section in DEVICE_CLASSES})
    return {
        cls.setpoint_type
        for section, cls in DEVICE_CLASSES.items()
        if isinstance(cls(section, getattr(config, section)[section]), contract)
    }


def _reporter_baseline_kw(kind: str) -> float:
    """Return what the reporter's baseline draws for a device that the plan runs at 1 kW."""
    step = {"devices": {"x": {"type": kind, "kw": -1.0}}}
    return sum(baseline.naive_flexible_kw({}, [step], 0.25, {}))


# Per table: its device types, and the reason for each type that it leaves out.
# Name those types one by one. With ``ALL_TYPES - {...}`` a new type would get
# the reason by itself, and nobody would have to decide.
PARTIAL_TABLES: dict[str, tuple[set[str], dict[str, str]]] = {
    "devices that can enforce zero exchange": (
        _implementing(Enforcer),
        dict.fromkeys(("static_load", "deferrable_load", *HEAT_PUMPS), NO_REGISTER),
    ),
    "devices that can balance the load": (
        _implementing(LoadBalancer),
        dict.fromkeys(
            (
                "battery",
                "pv",
                "deferrable_load",
                "static_load",
                "hybrid_inverter",
                *HEAT_PUMPS,
            ),
            NOT_A_CHARGER,
        ),
    ),
    "control topics": (
        {
            TYPES[section]
            for section, outputs in DEVICE_OUTPUTS.items()
            if outputs.controls is not DeviceOutputs().controls
        },
        dict.fromkeys(("static_load", "deferrable_load", *HEAT_PUMPS), NO_REGISTER),
    ),
    "house load": (
        LOADS,
        {"pv": PRODUCES} | dict.fromkeys(("battery", "hybrid_inverter"), STORAGE_NOT_LOAD),
    ),
    "flexible loads in the reporter's baseline": (
        {kind for kind in ALL_TYPES if _reporter_baseline_kw(kind) > 0},
        {"ev_charger": OWN_RULE}
        | dict.fromkeys(("pv", "static_load"), PRICED_APART)
        | dict.fromkeys(("battery", "hybrid_inverter"), IDLE_STORAGE),
    ),
    "household page": (
        {
            *household._PV_TYPES,
            *household._BATTERY_TYPES,
            *household._HYBRID_TYPES,
            *household._EV_TYPES,
            *household._LOAD_TYPES,
        },
        {},
    ),
    "devices that share a direction": (
        _implementing(SharesDirection),
        {"hybrid_inverter": OWN_DIRECTION}
        | dict.fromkeys(("pv", "deferrable_load", "static_load", *HEAT_PUMPS), ONE_WAY),
    ),
    "devices with a state of charge": (
        _implementing(StoresCharge),
        dict.fromkeys(("pv", "deferrable_load", "static_load", *HEAT_PUMPS), NO_CHARGE),
    ),
    "devices with a planned start": (
        _implementing(ChoosesStart),
        dict.fromkeys(
            ("battery", "pv", "ev_charger", "static_load", "hybrid_inverter", *HEAT_PUMPS),
            NO_SINGLE_RUN,
        ),
    ),
    "devices with a simple plan as a start": (
        _implementing(SuggestsStart),
        dict.fromkeys(("battery", "hybrid_inverter"), MAY_STAY_IDLE)
        | dict.fromkeys(("pv", "static_load"), PRODUCES_OR_FIXED),
    ),
    "devices with a periodic full charge": (
        _implementing(ChargesFully),
        dict.fromkeys(
            (
                "pv",
                "ev_charger",
                "deferrable_load",
                "static_load",
                "hybrid_inverter",
                *HEAT_PUMPS,
            ),
            NO_SUCH_POLICY,
        ),
    ),
    "unpublished solver values": (
        {cls.setpoint_type for cls in DEVICE_CLASSES.values() if cls in _QUANTITIES},
        dict.fromkeys(
            (
                "battery",
                "pv",
                "ev_charger",
                "deferrable_load",
                "static_load",
                "thermal_boiler",
                "space_heating_hp",
            ),
            PUBLISHED,
        ),
    ),
}


@pytest.mark.parametrize("table", PARTIAL_TABLES)
def test_table_has_every_type_or_a_reason(table: str) -> None:
    listed, left_out = PARTIAL_TABLES[table]
    assert not listed & left_out.keys()
    assert listed | left_out.keys() == ALL_TYPES


# The reporter must not import mimirheim, so it cannot take these from the registry.
@pytest.mark.parametrize(
    "listed",
    [
        pytest.param(metrics._LOAD_TYPES, id="report"),
        # This page also shows what a car gives back, so it has a list for cars.
        pytest.param(household._LOAD_TYPES | household._EV_TYPES, id="household page"),
    ],
)
def test_everyone_counts_the_same_house_load(listed: frozenset[str]) -> None:
    assert listed == LOADS


def test_idling_changes_a_type_or_there_is_a_reason(
    bundle: SolveBundle, config: MimirheimConfig
) -> None:
    left_out = {"pv": FORECAST, "static_load": FORECAST} | dict.fromkeys(HEAT_PUMPS, MANDATORY)
    changed = {
        device.setpoint_type
        for device in create_devices(config)
        if device.idle_power_kw(bundle) is not None
    }
    assert not changed & left_out.keys()
    assert changed | left_out.keys() == ALL_TYPES


def test_the_types_with_a_charge_are_those_of_home_assistant() -> None:
    """The forecast of an entity shows ``soc_kwh``, also for an idle schedule."""
    shown = {TYPES[section] for section, outputs in DEVICE_OUTPUTS.items() if outputs.has_charge}
    assert _implementing(StoresCharge) == shown


# ---------------------------------------------------------------------------
# Lists that are code
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("section", DEVICE_CLASSES)
def test_a_name_cannot_be_used_in_two_sections(section: str) -> None:
    other = "batteries" if section != "batteries" else "pv_arrays"
    with pytest.raises(ValidationError, match="must be unique"):
        configure({section: "same", other: "same"})


def _topic_fields(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    """Yield the path and value of each topic field below a dumped configuration."""
    for key, child in value.items():
        if isinstance(child, dict):
            yield from _topic_fields(child, f"{path}.{key}")
        elif "topic" in key or path.endswith(".outputs"):
            yield f"{path}.{key}", child


@pytest.mark.parametrize("section", DEVICE_CLASSES)
def test_every_topic_has_a_default(config: MimirheimConfig, section: str) -> None:
    fields = dict(_topic_fields(config.model_dump()[section], section))
    assert fields
    assert None not in fields.values(), fields


@pytest.mark.parametrize("section", DEVICE_CLASSES)
def test_a_solve_waits_for_the_inputs_of_a_device(config: MimirheimConfig, section: str) -> None:
    assert received(config).is_ready()
    # A deferrable load without a window is a load that need not run.
    assert received(config, without=section).is_ready() == (section == "deferrable_loads")


@pytest.mark.parametrize("section", DEVICE_CLASSES)
def test_received_inputs_lead_to_a_setpoint(
    bundle: SolveBundle, result: SolveResult, section: str
) -> None:
    received_for = {
        name for value in bundle.model_dump().values() if isinstance(value, dict) for name in value
    }
    assert section in received_for
    assert result.schedule
    assert all(step.devices[section].type == TYPES[section] for step in result.schedule)


def test_a_received_start_time_belongs_to_its_deferrable_load(config: MimirheimConfig) -> None:
    readiness = received(config)
    [topic] = [
        load.topic_committed_start_time for load in config.deferrable_loads.values()
    ]
    start = datetime(2026, 1, 1, tzinfo=UTC)
    readiness.update(topic, start)
    assert readiness.snapshot().deferrable_start_times == {"deferrable_loads": start}


def _series(value: Any, path: str = "bundle") -> Iterator[tuple[str, list[Any]]]:
    """Yield the path and value of each list in a dumped bundle."""
    if isinstance(value, list):
        yield path, value
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _series(child, f"{path}.{key}")


def test_every_series_is_cut_to_the_longest_horizon(
    bundle: SolveBundle, config: MimirheimConfig
) -> None:
    solver = config.solver.model_copy(update={"max_horizon_steps": 2})
    clipped, _ = next(solve_steps(bundle, config.model_copy(update={"solver": solver})))
    lengths = {path: len(series) for path, series in _series(clipped.model_dump())}
    assert set(lengths.values()) == {2}, lengths
    # All of the lists that the models define were filled in above.
    assert lengths.keys() == dict(_series(bundle.model_dump())).keys()
    assert "bundle.space_heating_inputs.space_heating_hps.outdoor_temp_forecast_c" in lengths
    assert "bundle.combi_hp_inputs.combi_heat_pumps.outdoor_temp_forecast_c" in lengths


@pytest.mark.parametrize("section", DEVICE_CLASSES)
def test_home_assistant_gets_a_setpoint_sensor(
    config: MimirheimConfig, result: SolveResult, section: str
) -> None:
    client = MagicMock()
    enabled = config.homeassistant.model_copy(update={"enabled": True})
    publish_discovery(client, config.model_copy(update={"homeassistant": enabled}))
    components = json.loads(client.publish.call_args.args[1])["components"]
    [sensor] = [c for c in components.values() if c.get("name") == f"{section} setpoint"]
    # The forecast in the attributes has a charge if the schedule has one.
    has_charge = result.schedule[0].devices[section].soc_kwh is not None
    assert ("soc_kwh" in sensor["json_attributes_template"]) == has_charge


CLOSED_LOOP = [s for s in DEVICE_CLASSES if "capabilities" in HOUSEHOLD[s]]


def test_each_type_with_a_zero_exchange_register_can_enforce() -> None:
    assert {TYPES[section] for section in CLOSED_LOOP} == _implementing(Enforcer)


@pytest.mark.parametrize("section", CLOSED_LOOP)
def test_a_device_can_be_the_enforcer(bundle: SolveBundle, section: str) -> None:
    """It is the only candidate, on a step with no grid exchange."""
    kind = TYPES[section]
    config = configure({section: section, "static_loads": "load"})
    setpoints = {
        section: DeviceSetpoint(kw=1.0, type=kind, soc_kwh=5.0, zero_exchange_active=False),
        "load": DeviceSetpoint(kw=-1.0, type="static_load"),
    }
    step = ScheduleStep(t=0, grid_import_kw=0.0, grid_export_kw=0.0, devices=setpoints)
    solved = SolveResult(
        strategy="minimize_cost", objective_value=0.0, solve_status="optimal", schedule=[step]
    )
    assigned = assign_control_authority(solved, bundle, config)
    assert assigned.schedule[0].devices[section].zero_exchange_active is True


@pytest.mark.parametrize("section", [s for s in CLOSED_LOOP if s in ("batteries", "hybrid_inverters")])
def test_full_storage_is_no_enforcer(bundle: SolveBundle, section: str) -> None:
    config = configure({section: section})
    full = DeviceSetpoint(kw=0.0, type=TYPES[section], soc_kwh=10.0, zero_exchange_active=False)
    step = ScheduleStep(t=0, grid_import_kw=0.0, grid_export_kw=0.0, devices={section: full})
    solved = SolveResult(
        strategy="minimize_cost", objective_value=0.0, solve_status="optimal", schedule=[step]
    )
    unknown_start = bundle.model_copy(update={"battery_inputs": {}, "hybrid_inverter_inputs": {}})
    assigned = assign_control_authority(solved, unknown_start, config)
    assert assigned.schedule[0].devices[section].zero_exchange_active is False


def test_a_car_that_is_not_connected_is_no_enforcer(bundle: SolveBundle) -> None:
    config = configure({"ev_chargers": "car"})
    idle = DeviceSetpoint(kw=0.0, type="ev_charger", zero_exchange_active=False)
    step = ScheduleStep(t=0, grid_import_kw=0.0, grid_export_kw=0.0, devices={"car": idle})
    solved = SolveResult(
        strategy="minimize_cost", objective_value=0.0, solve_status="optimal", schedule=[step]
    )
    for available in (True, False):
        inputs = {"car": EvInputs(soc_kwh=5.0, available=available)}
        assigned = assign_control_authority(
            solved, bundle.model_copy(update={"ev_inputs": inputs}), config
        )
        assert assigned.schedule[0].devices["car"].zero_exchange_active is available


def test_production_in_the_report() -> None:
    """A hybrid inverter also produces; ``test_hybrid_split.py`` covers its split."""

    def produced(kind: str) -> float:
        step = {"devices": {"x": {"type": kind, "kw": 1.0}}}
        return metrics.compute_schedule_metrics([step]).pv_total_kwh

    counted = {kind for kind in ALL_TYPES - {"hybrid_inverter"} if produced(kind) > 0}
    assert counted == {"pv"}


def test_energy_flow_chart_of_the_report() -> None:
    inputs = {"horizon_prices": [0.3], "pv_forecast": [0.0], "base_load_forecast": [0.0]}

    def drawn(devices: dict[str, Any]) -> list[Any]:
        step = {"grid_import_kw": 0.0, "grid_export_kw": 0.0, "devices": devices}
        _, traces = _render_helpers._build_energy_flows_traces(inputs, {"schedule": [step]}, ["t"])
        return [trace.to_plotly_json() for trace in traces]

    listed = {kind for kind in ALL_TYPES if drawn({"x": {"type": kind, "kw": -1.0}}) != drawn({})}
    left_out = dict.fromkeys(("hybrid_inverter", *HEAT_PUMPS), NOT_DRAWN)
    assert not listed & left_out.keys()
    assert listed | left_out.keys() == ALL_TYPES


def test_charge_charts_of_the_report(bundle: SolveBundle, config: MimirheimConfig) -> None:
    dump = bundle.model_dump() | {"config": config.model_dump()}
    # A hybrid inverter has a charge as well, but the report has no chart for it.
    assert set(_render_helpers._build_device_meta(dump)) == {"batteries", "ev_chargers"}
