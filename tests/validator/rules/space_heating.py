"""Rules for space heating heat pumps, SH, and for the building model, BTM.

The rules and their IDs are those of ``mimirheim/docs/specs/space-heating.md``.
Some rules there are not about a schedule, and have only a test.

The BTM rules cover combined heat pumps too, because the building does not
depend on what heats it.
"""

from collections.abc import Iterator

from mimirheim.config.schema import BuildingThermalConfig, CombiHeatPumpConfig, SpaceHeatingConfig
from mimirheim.core.bundle import CombiHeatPumpInputs, SpaceHeatingInputs
from tests.validator.engine import STEP_HOURS, TOLERANCE, Case, Finding, rule
from tests.validator.thermal import (
    KWH_PER_LITRE_K,
    off_or_rated,
    possible_power,
    room_findings,
    short_runs,
    staged_heat_kw,
    starts_outside,
)


def _heat_pumps(
    case: Case,
) -> Iterator[tuple[str, SpaceHeatingConfig, SpaceHeatingInputs, list[float]]]:
    """Yield name, configuration, inputs and drawn power per step of each heat pump."""
    for name, config in case.config.space_heating_hps.items():
        if name in case.bundle.space_heating_inputs:
            power = [-setpoint.kw for _, setpoint in case.setpoints(name)]
            yield name, config, case.bundle.space_heating_inputs[name], power


def _heat_kw(config: SpaceHeatingConfig, power: list[float]) -> list[float]:
    """Return the heat that a heat pump gives in each step."""
    if config.stages is not None:
        return [staged_heat_kw(config.stages, kw) for kw in power]
    assert config.cop is not None
    return [kw * config.cop for kw in power]


def _possible_heat_kw(case: Case, config: SpaceHeatingConfig, power: list[float]) -> list[float]:
    """Return the most heat that a heat pump could give in each step.

    That is not always at the top stage, because a higher stage is less efficient.
    """
    if config.stages is not None:
        most_kw = max(config.stages, key=lambda stage: stage.elec_kw * stage.cop).elec_kw
    else:
        assert config.elec_power_kw is not None
        most_kw = config.elec_power_kw
    return _heat_kw(config, possible_power(case, power, most_kw))


def _possible_space_heat_kw(
    case: Case, name: str, config: CombiHeatPumpConfig, inputs: CombiHeatPumpInputs
) -> list[float]:
    """Return the most heat that a combined heat pump could give the house in each step.

    Hot water comes first: in a step in which the tank would get too cold
    without heat, the house gets none.
    """
    water = case.internal(name, "hot_water_kw")
    space = case.internal(name, "space_heating_kw")
    total = [w + s for w, s in zip(water, space, strict=True)]
    possible = []
    temperature = inputs.current_temp_c
    for t, kw in enumerate(possible_power(case, total, config.elec_power_kw)):
        temperature -= config.cooling_rate_k_per_hour * STEP_HOURS
        water_is_needed = temperature < config.min_temp_c
        possible.append(0.0 if water_is_needed else kw * config.cop_sh)
        kwh_per_k = config.volume_liters * KWH_PER_LITRE_K
        temperature += water[t] * config.cop_dhw * STEP_HOURS / kwh_per_k
    return possible


def _degree_days(
    case: Case,
) -> Iterator[tuple[str, SpaceHeatingConfig, SpaceHeatingInputs, list[float]]]:
    """Yield the heat pumps without a building model. With one, the demand is ignored."""
    return (found for found in _heat_pumps(case) if found[1].building_thermal is None)


def _out_of_reach(needed_kwh: float, at_best_kw: list[float]) -> bool:
    """Return whether the heat pump cannot meet a demand, even at its best in every step."""
    return needed_kwh > len(at_best_kw) * max(at_best_kw) * STEP_HOURS


@rule("SH-01")
def heat_demand_is_met(case: Case) -> Iterator[Finding]:
    """The heat over the horizon is at least ``heat_needed_kwh``."""
    for name, config, inputs, power in _degree_days(case):
        heat = sum(_heat_kw(config, power)) * STEP_HOURS
        needed = inputs.heat_needed_kwh
        if _out_of_reach(needed, _possible_heat_kw(case, config, power)):
            continue  # SH-05
        if heat < needed - TOLERANCE:
            yield Finding(f"gives {heat:.4f} kWh of heat, but needs {needed:.4f} kWh", device=name)


@rule("SH-04")
def heat_pump_is_off_without_demand(case: Case) -> Iterator[Finding]:
    """A demand of zero means that the heat pump stays off (``SpaceHeatingInputs``)."""
    for name, _, inputs, power in _degree_days(case):
        for t, kw in enumerate(power):
            if inputs.heat_needed_kwh == 0 and kw > TOLERANCE:
                yield Finding(f"runs at {kw:.4f} kW without heat demand", t, name)


@rule("SH-05")
def demand_out_of_reach_gets_all_heat(case: Case) -> Iterator[Finding]:
    """When the demand is more than the heat pump can give, it gives all that it can."""
    for name, config, inputs, power in _degree_days(case):
        heat = sum(_heat_kw(config, power)) * STEP_HOURS
        at_best = _possible_heat_kw(case, config, power)
        possible = sum(at_best) * STEP_HOURS
        if _out_of_reach(inputs.heat_needed_kwh, at_best) and heat < possible - TOLERANCE:
            yield Finding(f"gives {heat:.4f} kWh of heat, but can give {possible:.4f} kWh", device=name)


@rule("SH-02")
def heat_pump_has_the_power(case: Case) -> Iterator[Finding]:
    """An on/off heat pump is off or at rated power, a staged one off or within its stages.

    The lowest stage above zero is the minimum of the compressor, so between off
    and that stage there is nothing. ``HeatingStage`` lists the stages as "off,
    minimum, half, or full power".
    """
    for name, config, _, power in _heat_pumps(case):
        if config.stages is None:
            assert config.elec_power_kw is not None
            yield from off_or_rated(name, power, config.elec_power_kw)
            continue
        lowest, top = config.stages[1].elec_kw, config.stages[-1].elec_kw
        for t, kw in enumerate(power):
            if abs(kw) > TOLERANCE and not lowest - TOLERANCE <= kw <= top + TOLERANCE:
                yield Finding(
                    f"power of {kw:.4f} kW is neither zero nor from {lowest} to {top} kW", t, name
                )


@rule("SH-03")
def heat_pump_runs_for_its_minimum(case: Case) -> Iterator[Finding]:
    """A heat pump that starts keeps running for ``min_run_steps``."""
    for name, config, _, power in _heat_pumps(case):
        yield from short_runs(name, power, config.min_run_steps)


def _rooms(
    case: Case,
) -> Iterator[tuple[str, BuildingThermalConfig, float | None, list[float] | None, list[float], list[float]]]:
    """Yield what ``room_findings`` needs for each room, whatever heats it."""
    for name, config, inputs, power in _heat_pumps(case):
        if config.building_thermal is not None:
            yield (
                name,
                config.building_thermal,
                inputs.current_indoor_temp_c,
                inputs.outdoor_temp_forecast_c,
                _heat_kw(config, power),
                _possible_heat_kw(case, config, power),
            )
    for name, combi in case.config.combi_heat_pumps.items():
        if combi.building_thermal is not None and name in case.bundle.combi_hp_inputs:
            state = case.bundle.combi_hp_inputs[name]
            yield (
                name,
                combi.building_thermal,
                state.current_indoor_temp_c,
                state.outdoor_temp_forecast_c,
                [kw * combi.cop_sh for kw in case.internal(name, "space_heating_kw")],
                _possible_space_heat_kw(case, name, combi, state),
            )


@rule("BTM-01")
def room_stays_comfortable(case: Case) -> Iterator[Finding]:
    """A room that starts between ``comfort_min_c`` and ``comfort_max_c`` stays there."""
    for name, building, start_c, outdoor_c, heat_kw, possible_kw in _rooms(case):
        if start_c is None or not starts_outside(building, start_c):
            yield from room_findings(building, name, start_c, outdoor_c, heat_kw, possible_kw)


@rule("BTM-02")
def room_returns_to_comfort(case: Case) -> Iterator[Finding]:
    """A room that starts outside its comfort band returns as fast as it can, and stays there."""
    for name, building, start_c, outdoor_c, heat_kw, possible_kw in _rooms(case):
        if start_c is not None and starts_outside(building, start_c):
            yield from room_findings(building, name, start_c, outdoor_c, heat_kw, possible_kw)
